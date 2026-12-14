from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings are read from environment variables (12-factor style).
    Bounds make a bad value fail at startup (JPL rule 5)."""

    model_config = SettingsConfigDict(hide_input_in_errors=True)

    database_url: str = "postgresql+psycopg2://app:app@localhost:5432/app"
    # Required, with no default: a service must never run with a secret that is
    # printed in its own source code. Generate one with: openssl rand -hex 32
    jwt_secret: str = Field(min_length=32, repr=False)
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_ttl_minutes: int = Field(default=60, gt=0, le=24 * 60)
    stripe_secret_key: str = Field(default="", repr=False)
    stripe_webhook_secret: str = Field(default="", repr=False)
    stripe_pro_price_id: str = ""
    billing_return_url: str = ""

    @field_validator("database_url")
    @classmethod
    def use_psycopg2_driver(cls, value: str) -> str:
        """Hosts such as Render hand out postgres:// or postgresql:// URLs.
        SQLAlchemy needs the driver in the scheme, so name it."""
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+psycopg2://" + value.removeprefix(prefix)
        return value

    @model_validator(mode="after")
    def validate_billing(self) -> Self:
        config = (
            self.stripe_secret_key,
            self.stripe_webhook_secret,
            self.stripe_pro_price_id,
            self.billing_return_url,
        )
        if not any(config):
            return self
        if not all(config):
            raise ValueError("Set all four billing settings, or leave them all empty")
        if not self.stripe_secret_key.startswith(("sk_test_", "rk_test_", "sk_live_", "rk_live_")):
            raise ValueError("Billing requires a Stripe secret or restricted server key")
        if not self.stripe_webhook_secret.startswith("whsec_"):
            raise ValueError("Billing requires a Stripe webhook signing secret")
        if not self.stripe_pro_price_id.startswith("price_"):
            raise ValueError("Billing requires a Stripe Price ID for Pro")
        url = urlsplit(self.billing_return_url)
        loopback_http = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
        has_credentials = url.username is not None or url.password is not None
        if not (url.scheme == "https" or loopback_http) or not url.hostname or has_credentials:
            raise ValueError("BILLING_RETURN_URL must be HTTPS or loopback HTTP")
        return self

    @property
    def billing_enabled(self) -> bool:
        return bool(self.stripe_secret_key)

    @property
    def stripe_live_mode(self) -> bool:
        return self.stripe_secret_key.startswith(("sk_live_", "rk_live_"))


settings = Settings()
