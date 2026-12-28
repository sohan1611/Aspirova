"""Accented letters in a signature or sign-in token are wrong, never a server error.

Python's constant-time comparison raises a TypeError for such text instead of
answering "not equal", so every check that takes a signature from outside has
to turn it into an ordinary refusal.
"""

import time
import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api.main import app
from api.payments import UpgradeVerificationRequest
from core.config import get_settings
from core.unsubscribe import make_token, verify_token

ODD = "é" * 32


@pytest.fixture
def client(monkeypatch):
    settings = get_settings()
    for name, value in {
        "unsubscribe_secret": "test-only-unsubscribe-key",
        "razorpay_webhook_secret": "test-only-razorpay-key",
        "resend_webhook_secret": "whsec_dGVzdC1vbmx5",
    }.items():
        monkeypatch.setattr(settings, name, value)
    return TestClient(app, raise_server_exceptions=False)


def test_an_unsubscribe_link_with_an_odd_signature_is_invalid(client):
    payload = make_token(uuid.uuid4(), "daily_digest").partition(".")[0]
    token = f"{payload}.{ODD}"
    assert verify_token(token) is None
    for path in ("/notifications/unsubscribe", "/notifications/keep-digest"):
        for method in ("GET", "POST"):
            response = client.request(method, path, params={"token": token})
            assert response.status_code < 500, (method, path)


@pytest.mark.parametrize(
    "signature, body",
    [(ODD.encode("latin-1"), b"{}"), (b"0" * 64, b'{"event": "\xff"}')],
)
def test_a_razorpay_call_with_odd_characters_is_refused(client, signature, body):
    response = client.post(
        "/payments/webhook", content=body, headers={"X-Razorpay-Signature": signature}
    )
    assert response.status_code == 400


def test_a_resend_call_with_an_odd_signature_is_refused(client):
    response = client.post(
        "/email/webhook",
        content=b"{}",
        headers={
            "svix-id": "msg_test",
            "svix-timestamp": str(int(time.time())),
            "svix-signature": b"v1," + ODD.encode("latin-1"),
        },
    )
    assert response.status_code == 400


def test_a_payment_confirmation_takes_only_plain_characters():
    ids = {"razorpay_order_id": "order_1", "razorpay_payment_id": "pay_1"}
    UpgradeVerificationRequest(**ids, razorpay_signature="ab12" * 16)
    with pytest.raises(ValidationError):
        UpgradeVerificationRequest(**ids, razorpay_signature=ODD)


@pytest.mark.parametrize("token", [b"\xe9.\xe9.\xe9", b"a.b.c d", b"a.b.c\x00", b"a.b", b"a..c"])
def test_a_malformed_sign_in_token_is_refused_without_asking_supabase(client, monkeypatch, token):
    monkeypatch.setattr("api.auth._get_supabase_user", lambda *args: pytest.fail("asked Supabase"))
    response = client.get("/account/me", headers={"Authorization": b"Bearer " + token})
    assert response.status_code == 401


def test_an_absurd_declared_length_is_refused(client):
    response = client.post("/waitlist", content=b"{}", headers={"Content-Length": "9" * 5000})
    assert response.status_code == 413
