"""Create hosted sessions and reconcile Stripe subscriptions with app entitlements."""

from typing import Annotated, Final

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .models import BillingAccount, StripeEventReceipt, User
from .schemas import Plan, plan_for
from .stripe_billing import (
    MANAGED_STATUSES,
    PRO_STATUSES,
    StripeClient,
    StripeEvent,
    get_stripe,
    valid_signature,
)

BILLING_EVENTS: Final = frozenset(
    {
        "checkout.session.completed",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
        "customer.subscription.paused",
        "customer.subscription.resumed",
    }
)

router = APIRouter(prefix="/billing")
DbSession = Annotated[Session, Depends(get_db)]
Stripe = Annotated[StripeClient, Depends(get_stripe)]
UserId = Annotated[int, Header(alias="X-User-Id", gt=0)]


class BillingStatus(BaseModel):
    plan: Plan
    enabled: bool
    can_upgrade: bool
    can_manage: bool


class SessionLink(BaseModel):
    url: str


def user_or_404(db: Session, user_id: int, *, lock: bool = False) -> User:
    user = db.get(User, user_id, with_for_update=lock)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    return user


def ensure_account(db: Session, user_id: int) -> None:
    """Persist a stable customer-creation key before making a Stripe request."""
    user = user_or_404(db, user_id, lock=True)
    if db.get(BillingAccount, user_id) is not None:
        return
    if plan_for(user.plan) == "pro":
        raise HTTPException(status.HTTP_409_CONFLICT, "This account already has Pro access")
    db.add(BillingAccount(user_id=user_id))
    db.commit()


@router.get("/status")
def billing_status(x_user_id: UserId, db: DbSession) -> BillingStatus:
    plan = plan_for(user_or_404(db, x_user_id).plan)
    account = db.get(BillingAccount, x_user_id)
    enabled = settings.billing_enabled
    return BillingStatus(
        plan=plan,
        enabled=enabled,
        can_upgrade=enabled and plan == "free",
        can_manage=enabled and account is not None and account.stripe_customer_id is not None,
    )


@router.post("/checkout")
def checkout(x_user_id: UserId, db: DbSession, stripe: Stripe) -> SessionLink:
    ensure_account(db, x_user_id)
    user = user_or_404(db, x_user_id, lock=True)
    account = db.scalars(select(BillingAccount).where(BillingAccount.user_id == x_user_id)).one()
    customer = account.stripe_customer_id
    if customer is None:
        customer = stripe.create_customer(user.email, account.reference)
        account.stripe_customer_id = customer
        # The webhook can arrive as soon as Checkout opens, so save the link now.
        db.commit()
        user = user_or_404(db, x_user_id, lock=True)
    # Read Checkout before subscriptions. A session completed while the
    # subscription list was being read can still be reused, never duplicated.
    latest = stripe.latest_checkout(customer)
    current = stripe.pro_subscription_statuses(customer)
    user.plan = "pro" if current & PRO_STATUSES else "free"
    if current & MANAGED_STATUSES:
        db.commit()
        raise HTTPException(status.HTTP_409_CONFLICT, "Manage the existing subscription in Stripe")
    url = stripe.checkout_url(customer, account.reference, latest)
    db.commit()
    return SessionLink(url=url)


@router.post("/portal")
def portal(x_user_id: UserId, db: DbSession, stripe: Stripe) -> SessionLink:
    user_or_404(db, x_user_id)
    account = db.get(BillingAccount, x_user_id)
    if account is None or account.stripe_customer_id is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "No Stripe customer for this account")
    return SessionLink(url=stripe.portal_url(account.stripe_customer_id))


async def signed_event(request: Request) -> StripeEvent:
    if not settings.billing_enabled:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Billing is disabled")
    body = await request.body()
    signature = request.headers.get("stripe-signature", "")
    if not valid_signature(body, signature, settings.stripe_webhook_secret):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid Stripe signature")
    try:
        event = StripeEvent.model_validate_json(body)
    except ValidationError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid Stripe event") from None
    if event.livemode != settings.stripe_live_mode:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Stripe event mode does not match billing")
    return event


@router.post("/webhook", status_code=status.HTTP_204_NO_CONTENT)
def webhook(
    event: Annotated[StripeEvent, Depends(signed_event)], db: DbSession, stripe: Stripe
) -> None:
    if event.type not in BILLING_EVENTS:
        return
    customer = event.data.object.customer
    if not customer:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Stripe event is missing the customer")
    account = db.scalar(select(BillingAccount).where(BillingAccount.stripe_customer_id == customer))
    if account is None:
        return
    user = user_or_404(db, account.user_id, lock=True)
    if db.get(StripeEventReceipt, event.id) is not None:
        return
    current = stripe.pro_subscription_statuses(customer)
    user.plan = "pro" if current & PRO_STATUSES else "free"
    db.add(StripeEventReceipt(id=event.id))
    db.commit()
