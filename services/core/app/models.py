from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(128))
    # The gateway reads this current entitlement before it applies a rate limit.
    plan: Mapped[str] = mapped_column(String(20), default="free")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class BillingAccount(Base):
    __tablename__ = "billing_accounts"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # Preserve the same Stripe idempotency key across retries and transaction rollbacks.
    reference: Mapped[str] = mapped_column(String(32), unique=True, default=lambda: uuid4().hex)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)


class StripeEventReceipt(Base):
    __tablename__ = "stripe_event_receipts"

    id: Mapped[str] = mapped_column(String(255), primary_key=True)
