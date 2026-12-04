import hmac
import json
import time
from urllib.parse import parse_qs

import httpx2
import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.models import BillingAccount, User
from app.stripe_billing import valid_signature

from .test_auth import CREDS

CONFIG = {
    "stripe_secret_key": "sk_test_genai",
    "stripe_webhook_secret": "whsec_genai",
    "stripe_pro_price_id": "price_Pro",
    "billing_return_url": "http://127.0.0.1:8122/",
}
IDENTITY = {"X-User-Id": "1"}
CUSTOMER = "cus_Sample"
CHECKOUT_URL = "https://checkout.stripe.com/c/pay/cs_test_genai"
PORTAL_URL = "https://billing.stripe.com/p/session/test_genai"


class StripeDouble:
    def __init__(self):
        self.calls = []
        self.subscriptions = []
        self.session = None
        self.fail_path = None
        self.next_subscriptions = None
        self.portal = PORTAL_URL

    def handle(self, request):
        self.calls.append(request)
        path = request.url.path
        if path == self.fail_path:
            return httpx2.Response(500, text="private provider error")
        if path == "/v1/subscriptions":
            return self.list_subscriptions(request)
        if path == "/v1/checkout/sessions":
            return self.checkout(request)
        response = {
            "/v1/customers": {"id": CUSTOMER},
            "/v1/billing_portal/sessions": {"url": self.portal},
        }
        assert path in response, f"Unexpected network request: {request.method} {path}"
        return httpx2.Response(200, json=response[path])

    def list_subscriptions(self, request):
        if self.next_subscriptions is not None and "starting_after" in request.url.params:
            return httpx2.Response(200, json={"data": self.next_subscriptions, "has_more": False})
        return httpx2.Response(
            200, json={"data": self.subscriptions, "has_more": self.next_subscriptions is not None}
        )

    def checkout(self, request):
        if request.method == "GET":
            return httpx2.Response(
                200, json={"data": [self.session] if self.session else [], "has_more": False}
            )
        self.session = {
            "id": "cs_test_GenAI",
            "status": "open",
            "url": CHECKOUT_URL,
            "client_reference_id": form(request)["client_reference_id"][0],
            "metadata": {"app_price": form(request)["metadata[app_price]"][0]},
        }
        return httpx2.Response(200, json=self.session)


@pytest.fixture
def stripe_double(client, monkeypatch):
    for name, value in CONFIG.items():
        monkeypatch.setattr(settings, name, value)
    double = StripeDouble()
    transport = httpx2.MockTransport(double.handle)
    original_client = httpx2.Client

    def stripe_http_client(**kwargs):
        return original_client(transport=transport, **kwargs)

    monkeypatch.setattr(httpx2, "Client", stripe_http_client)
    return double


def form(request):
    return parse_qs(request.content.decode())


def signed(body, timestamp=None):
    stamp = str(int(time.time()) if timestamp is None else timestamp)
    digest = hmac.digest(
        CONFIG["stripe_webhook_secret"].encode(), stamp.encode() + b"." + body, "sha256"
    ).hex()
    return f"t={stamp},v1={digest}"


def event(event_id, event_type, customer=CUSTOMER, **extra):
    return json.dumps(
        {
            "id": event_id,
            "type": event_type,
            "livemode": False,
            "data": {"object": {"customer": customer}},
            **extra,
        }
    ).encode()


def send_event(client, body, signature=None):
    return client.post(
        "/billing/webhook",
        content=body,
        headers={"Content-Type": "application/json", "Stripe-Signature": signature or signed(body)},
    )


def subscription(subscription_status, price="price_Pro"):
    return {
        "id": "sub_sample",
        "status": subscription_status,
        "items": {"data": [{"price": {"id": price}}]},
    }


def plan(client):
    return client.get("/users/entitlement", headers=IDENTITY).json()["plan"]


def test_disabled_billing_does_not_require_stripe(client):
    assert client.post("/auth/signup", json=CREDS).status_code == 201
    assert client.get("/billing/status", headers=IDENTITY).json() == {
        "plan": "free",
        "enabled": False,
        "can_upgrade": False,
        "can_manage": False,
    }
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 503
    assert client.post("/billing/portal", headers=IDENTITY).status_code == 503
    assert client.post("/billing/webhook").status_code == 503
    assert client.get("/users/entitlement", headers={"X-User-Id": "99"}).status_code == 404
    assert plan(client) == "free"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"stripe_secret_key": ""}, "Set all four"),
        ({"stripe_secret_key": "pk_test_invalid"}, "server key"),
        ({"stripe_webhook_secret": "not-stripe"}, "signing secret"),
        ({"stripe_pro_price_id": "product_invalid"}, "Price ID"),
        ({"billing_return_url": "http://public.example/"}, "HTTPS"),
        ({"billing_return_url": "https://username:secret@public.example/"}, "HTTPS"),
    ],
)
def test_rejects_bad_billing_configuration(changes, message):
    jwt_secret = "test-only-" + "x" * 32
    with pytest.raises(ValidationError, match=message) as error:
        Settings(jwt_secret=jwt_secret, **{**CONFIG, **changes})
    assert jwt_secret not in str(error.value)
    assert CONFIG["stripe_secret_key"] not in str(error.value)
    assert CONFIG["stripe_webhook_secret"] not in str(error.value)


def test_allows_test_and_live_keys():
    config = Settings(jwt_secret="test-only-" + "x" * 32, **CONFIG)
    assert config.billing_enabled
    assert not config.stripe_live_mode
    live = Settings(
        jwt_secret="test-only-" + "x" * 32, **{**CONFIG, "stripe_secret_key": "rk_live_app"}
    )
    assert live.stripe_live_mode


def test_checkout_reuses_one_open_session_for_an_account(client, stripe_double):
    assert client.post("/auth/signup", json=CREDS).status_code == 201
    assert client.post("/billing/checkout", headers=IDENTITY).json() == {"url": CHECKOUT_URL}
    assert client.post("/billing/checkout", headers=IDENTITY).json() == {"url": CHECKOUT_URL}
    assert plan(client) == "free"
    status = client.get("/billing/status", headers=IDENTITY).json()
    assert status == {"plan": "free", "enabled": True, "can_upgrade": True, "can_manage": True}

    customer, checkout = [request for request in stripe_double.calls if request.method == "POST"]
    assert form(customer)["email"] == ["dev@example.com"]
    reference = form(customer)["metadata[app_account]"][0]
    assert customer.headers["Idempotency-Key"] == f"genai-saas-customer-{reference}"
    assert checkout.headers["Idempotency-Key"] == f"genai-saas-checkout-{reference}-first"
    assert checkout.headers["Stripe-Version"] == "2026-11-18.endive"
    assert checkout.headers["Authorization"].startswith("Basic ")
    assert dict(form(checkout)) == {
        "mode": ["subscription"],
        "customer": [CUSTOMER],
        "client_reference_id": [reference],
        "line_items[0][price]": ["price_Pro"],
        "line_items[0][quantity]": ["1"],
        "metadata[app_price]": ["price_Pro"],
        "success_url": [CONFIG["billing_return_url"]],
        "cancel_url": [CONFIG["billing_return_url"]],
    }


def test_expired_checkout_is_replaced_and_portal_uses_only_linked_customer(client, stripe_double):
    assert client.post("/auth/signup", json=CREDS).status_code == 201
    assert client.post("/billing/portal", headers=IDENTITY).status_code == 409
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 200
    stripe_double.session.update({"status": "expired", "url": None})
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 200
    assert stripe_double.calls[-1].headers["Idempotency-Key"].endswith("-cs_test_GenAI")
    assert client.post("/billing/portal", headers=IDENTITY).json() == {"url": PORTAL_URL}
    assert form(stripe_double.calls[-1]) == {
        "customer": [CUSTOMER],
        "return_url": [CONFIG["billing_return_url"]],
    }


@pytest.mark.parametrize(
    "subscription_status", ["active", "trialing", "past_due", "unpaid", "incomplete", "paused"]
)
def test_existing_subscription_goes_to_portal(client, stripe_double, subscription_status):
    assert client.post("/auth/signup", json=CREDS).status_code == 201
    stripe_double.subscriptions = [subscription(subscription_status)]
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 409
    assert plan(client) == ("pro" if subscription_status in {"active", "trialing"} else "free")
    assert client.post("/billing/portal", headers=IDENTITY).status_code == 200


def test_preexisting_pro_account_remains_pro_without_a_stripe_customer(
    client, stripe_double, core_sessions
):
    assert client.post("/auth/signup", json=CREDS).status_code == 201
    with core_sessions() as session:
        session.get(User, 1).plan = "pro"
        session.commit()
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 409
    assert plan(client) == "pro"
    assert not stripe_double.calls


def test_webhooks_reconcile_current_price_and_status_idempotently(client, stripe_double):
    assert client.post("/auth/signup", json=CREDS).status_code == 201
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 200
    stripe_double.subscriptions = [subscription("active")]
    paid = event("evt_paid", "checkout.session.completed")
    assert send_event(client, paid).status_code == 204
    assert plan(client) == "pro"

    stripe_double.subscriptions = [
        subscription("canceled"),
        subscription("active", "price_different"),
    ]
    calls_before = len(stripe_double.calls)
    assert send_event(client, paid).status_code == 204
    assert plan(client) == "pro"
    assert len(stripe_double.calls) == calls_before

    older = event("evt_older", "customer.subscription.created", created=100)
    assert send_event(client, older).status_code == 204
    assert plan(client) == "free"
    assert client.get("/users/me", headers=IDENTITY).json()["plan"] == "free"


def test_retries_after_provider_error_and_walks_subscription_pages(client, stripe_double):
    assert client.post("/auth/signup", json=CREDS).status_code == 201
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 200
    changed = event("evt_changed", "customer.subscription.updated")
    stripe_double.fail_path = "/v1/subscriptions"
    error = send_event(client, changed)
    assert error.status_code == 502
    assert "private provider" not in error.text
    assert plan(client) == "free"
    stripe_double.fail_path = None
    stripe_double.subscriptions = [subscription("active", "price_wrong")]
    stripe_double.next_subscriptions = [subscription("active")]
    assert send_event(client, changed).status_code == 204
    assert plan(client) == "pro"
    assert stripe_double.calls[-1].url.params["starting_after"] == "sub_sample"


def test_does_not_downgrade_for_an_incomplete_provider_page(client, stripe_double):
    assert client.post("/auth/signup", json=CREDS).status_code == 201
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 200
    stripe_double.subscriptions = [subscription("active")]
    activated = event("evt_active", "customer.subscription.created")
    assert send_event(client, activated).status_code == 204
    stripe_double.subscriptions = []
    stripe_double.next_subscriptions = []
    updated = event("evt_next", "customer.subscription.updated")
    assert send_event(client, updated).status_code == 502
    assert plan(client) == "pro"


def test_webhook_rejects_tampering_and_ignores_unrelated_events(client, stripe_double):
    good = event("evt_test", "customer.subscription.updated")
    assert send_event(client, good + b" ", signature=signed(good)).status_code == 400
    assert (
        send_event(client, good, signature=signed(good, int(time.time()) - 301)).status_code == 400
    )
    assert send_event(client, good, signature="v1=invalid").status_code == 400
    assert send_event(client, good, signature=f"{signed(good)},t=0").status_code == 400
    assert send_event(client, b"{bad-json").status_code == 400
    wrong_mode = event("evt_live", "customer.subscription.updated", livemode=True)
    assert send_event(client, wrong_mode).status_code == 400
    missing = event("evt_missing", "customer.subscription.deleted", customer=None)
    assert send_event(client, missing).status_code == 400
    assert send_event(client, event("evt_unused", "customer.created")).status_code == 204
    assert send_event(client, good).status_code == 204  # unknown Stripe customer
    assert not stripe_double.calls


def test_signature_check_accepts_a_rotated_key_and_bounds_header_size():
    body = b"{}"
    secret = CONFIG["stripe_webhook_secret"]
    assert valid_signature(body, signed(body) + ",v1=another", secret)
    assert not valid_signature(body, "x" * 8193, secret)
    assert not valid_signature(body, "t=\uff12,v1=invalid", secret)


def test_provider_redirects_and_missing_accounts_fail_closed(client, stripe_double):
    assert client.get("/billing/status", headers=IDENTITY).status_code == 404
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 404
    assert client.post("/billing/portal", headers=IDENTITY).status_code == 404
    assert client.post("/auth/signup", json=CREDS).status_code == 201
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 200
    stripe_double.portal = "https://billing.stripe.com.other.example/redirect"
    assert client.post("/billing/portal", headers=IDENTITY).status_code == 502
    stripe_double.session["url"] = None
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 502
    stripe_double.session["metadata"]["app_price"] = "price_Retired"
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 409


def test_customer_creation_retry_uses_the_same_persisted_key(client, stripe_double, core_sessions):
    assert client.post("/auth/signup", json=CREDS).status_code == 201
    stripe_double.fail_path = "/v1/customers"
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 502
    failed = stripe_double.calls[-1]
    with core_sessions() as session:
        account = session.get(BillingAccount, 1)
        assert account.stripe_customer_id is None
        assert account.reference in failed.headers["Idempotency-Key"]
    stripe_double.fail_path = None
    assert client.post("/billing/checkout", headers=IDENTITY).status_code == 200
    retry = stripe_double.calls[1]
    assert retry.url.path == failed.url.path
    assert retry.headers["Idempotency-Key"] == failed.headers["Idempotency-Key"]
