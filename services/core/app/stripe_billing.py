"""The Stripe operations used for hosted Checkout and the customer portal."""

import hmac
import time
from collections.abc import Iterator
from typing import Final, Literal
from urllib.parse import urlsplit

import httpx2
from fastapi import HTTPException, status
from pydantic import BaseModel, Field, ValidationError

from .config import settings

STRIPE_API_VERSION: Final = "2026-11-18.endive"
SIGNATURE_TOLERANCE_SECONDS: Final = 300
MAX_SIGNATURE_HEADER_BYTES: Final = 8192
MAX_TIMESTAMP_DIGITS: Final = 20
MAX_SUBSCRIPTION_PAGES: Final = 5
PRO_STATUSES: Final = frozenset({"active", "trialing"})
MANAGED_STATUSES: Final = PRO_STATUSES | {"past_due", "unpaid", "incomplete", "paused"}


class Customer(BaseModel):
    id: str = Field(pattern=r"^cus_[a-zA-Z0-9]+$", max_length=255)


class PortalSession(BaseModel):
    url: str


class CheckoutSession(BaseModel):
    id: str = Field(pattern=r"^cs_[a-zA-Z0-9_]+$", max_length=255)
    status: Literal["open", "expired", "complete"]
    url: str | None
    client_reference_id: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)


class Price(BaseModel):
    id: str


class SubscriptionItem(BaseModel):
    price: Price


class SubscriptionItems(BaseModel):
    data: list[SubscriptionItem]


class Subscription(BaseModel):
    id: str
    status: str
    items: SubscriptionItems


class StripeList[Entry: BaseModel](BaseModel):
    data: list[Entry]
    has_more: bool


class EventObject(BaseModel):
    customer: str | None = None


class EventData(BaseModel):
    object: EventObject


class StripeEvent(BaseModel):
    id: str = Field(pattern=r"^evt_[a-zA-Z0-9_]+$", max_length=255)
    type: str
    livemode: bool
    data: EventData


def stripe_unavailable() -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, "Stripe is unavailable, try again")


def verified_url(url: str | None, hostname: str) -> str:
    if not url:
        raise stripe_unavailable()
    try:
        parts = urlsplit(url)
    except ValueError:
        raise stripe_unavailable() from None
    if parts.scheme != "https" or parts.netloc != hostname:
        raise stripe_unavailable()
    return url


class StripeClient:
    def __init__(self, client: httpx2.Client) -> None:
        self.client = client

    def request[Model: BaseModel](
        self,
        response_model: type[Model],
        method: Literal["GET", "POST"],
        path: str,
        parameters: dict[str, str],
        key: str | None = None,
    ) -> Model:
        headers = {"Idempotency-Key": key} if key else None
        try:
            if method == "GET":
                response = self.client.get(path, params=parameters)
            else:
                response = self.client.post(path, data=parameters, headers=headers)
            response.raise_for_status()
            return response_model.model_validate_json(response.content)
        except (httpx2.HTTPError, ValidationError):
            # Provider responses can contain account, customer and payment details.
            raise stripe_unavailable() from None

    def create_customer(self, email: str, reference: str) -> str:
        customer = self.request(
            Customer,
            "POST",
            "/customers",
            {"email": email, "metadata[app_account]": reference},
            key=f"genai-saas-customer-{reference}",
        )
        return customer.id

    def latest_checkout(self, customer: str) -> CheckoutSession | None:
        recent = self.request(
            StripeList[CheckoutSession],
            "GET",
            "/checkout/sessions",
            {"customer": customer, "limit": "1"},
        )
        return next(iter(recent.data), None)

    def checkout_url(self, customer: str, reference: str, latest: CheckoutSession | None) -> str:
        if latest and latest.status == "open":
            if latest.client_reference_id != reference or latest.metadata.get("app_price") != (
                settings.stripe_pro_price_id
            ):
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "An earlier Stripe Checkout is still open"
                )
            return verified_url(latest.url, "checkout.stripe.com")
        data = {
            "mode": "subscription",
            "customer": customer,
            "client_reference_id": reference,
            "line_items[0][price]": settings.stripe_pro_price_id,
            "line_items[0][quantity]": "1",
            "metadata[app_price]": settings.stripe_pro_price_id,
            "success_url": settings.billing_return_url,
            "cancel_url": settings.billing_return_url,
        }
        previous = latest.id if latest else "first"
        created = self.request(
            CheckoutSession,
            "POST",
            "/checkout/sessions",
            data,
            key=f"genai-saas-checkout-{reference}-{previous}",
        )
        return verified_url(created.url, "checkout.stripe.com")

    def portal_url(self, customer: str) -> str:
        portal = self.request(
            PortalSession,
            "POST",
            "/billing_portal/sessions",
            {"customer": customer, "return_url": settings.billing_return_url},
        )
        return verified_url(portal.url, "billing.stripe.com")

    def pro_subscription_statuses(self, customer: str) -> set[str]:
        """Read current Stripe state so delivery order cannot roll an entitlement back."""
        query = {"customer": customer, "status": "all", "limit": "100"}
        statuses: set[str] = set()
        for _ in range(MAX_SUBSCRIPTION_PAGES):
            page = self.request(StripeList[Subscription], "GET", "/subscriptions", query)
            statuses.update(matching_statuses(page.data))
            if not page.has_more:
                return statuses
            if not page.data:
                break
            query["starting_after"] = page.data[-1].id
        raise stripe_unavailable()


def matching_statuses(subscriptions: list[Subscription]) -> set[str]:
    price_id = settings.stripe_pro_price_id
    return {
        subscription.status
        for subscription in subscriptions
        if any(item.price.id == price_id for item in subscription.items.data)
    }


def get_stripe() -> Iterator[StripeClient]:
    if not settings.billing_enabled:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Billing is disabled")
    with httpx2.Client(
        base_url="https://api.stripe.com/v1",
        auth=(settings.stripe_secret_key, ""),
        headers={"Stripe-Version": STRIPE_API_VERSION},
        timeout=5.0,
    ) as client:
        yield StripeClient(client)


def valid_signature(body: bytes, header: str, secret: str) -> bool:
    if len(header) > MAX_SIGNATURE_HEADER_BYTES:
        return False
    parts = [component.partition("=") for component in header.split(",")]
    times = [value for name, _, value in parts if name == "t"]
    if len(times) != 1:
        return False
    timestamp = times[0]
    if (
        not timestamp.isascii()
        or not timestamp.isdigit()
        or len(timestamp) > MAX_TIMESTAMP_DIGITS
        or abs(time.time() - int(timestamp)) > SIGNATURE_TOLERANCE_SECONDS
    ):
        return False
    signed = timestamp.encode() + b"." + body
    digest = hmac.digest(secret.encode(), signed, "sha256").hex().encode()
    return any(
        hmac.compare_digest(digest, value.encode()) for name, _, value in parts if name == "v1"
    )
