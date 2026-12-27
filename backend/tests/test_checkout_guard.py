"""Offline regression tests for checkout's active-subscription guard."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from api.auth import get_current_user
from api.deps import get_db
from api.main import app
from core import models
from core.config import get_settings
from core.gating import get_features
from scripts.seed_plans import PRO_LITE_FEATURES


@pytest.fixture
def db_session(engine):
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection)
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def user(db_session: Session):
    user = models.User(email=f"checkout-test-{uuid.uuid4()}@example.com")
    db_session.add(user)
    db_session.flush()
    return user


@pytest.fixture
def client(db_session: Session, user: models.User):
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def paid_plan(db_session: Session):
    plan = models.Plan(
        key=f"checkout-test-plan-{uuid.uuid4()}",
        price_paise=3900,
        billing="monthly",
        features={},
        razorpay_plan_id=f"plan_test_{uuid.uuid4().hex}",
    )
    db_session.add(plan)
    db_session.flush()
    return plan


@pytest.fixture
def razorpay_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    class FakeSubscriptions:
        def create(self, payload: dict[str, Any]) -> dict[str, str]:
            calls.append(payload)
            return {"id": f"sub_checkout_{uuid.uuid4().hex}"}

    class FakeClient:
        subscription = FakeSubscriptions()

    monkeypatch.setattr("api.payments._razorpay_client", lambda: FakeClient())
    return calls


def test_checkout_allows_user_without_active_subscription(
    client: TestClient,
    db_session: Session,
    paid_plan: models.Plan,
    razorpay_calls: list[dict[str, Any]],
    user: models.User,
) -> None:
    response = client.post(
        f"/payments/checkout/{paid_plan.key}",
        json={"price_paise": 1, "plan_id": "plan_supplied_by_client"},
    )

    assert response.status_code == 200
    assert len(razorpay_calls) == 1
    assert razorpay_calls[0]["plan_id"] == paid_plan.razorpay_plan_id
    assert "price_paise" not in razorpay_calls[0]
    created = db_session.scalar(
        select(models.Subscription).where(models.Subscription.user_id == user.id)
    )
    assert created is not None
    assert created.status == "created"


def test_checkout_allows_complimentary_subscription(
    client, db_session, user, paid_plan, razorpay_calls
):
    db_session.add(models.Subscription(user_id=user.id, plan_id=paid_plan.id, status="active"))
    db_session.flush()

    assert client.post(f"/payments/checkout/{paid_plan.key}").status_code == 200
    assert len(razorpay_calls) == 1


def test_checkout_limit_is_five_per_user_per_minute(
    client, db_session, paid_plan, razorpay_calls, monkeypatch
):
    monkeypatch.setattr(get_settings(), "rate_limit_backend", "memory")
    monkeypatch.setattr("core.ratelimit._now", lambda: 120.0)
    path = f"/payments/checkout/{paid_plan.key}"
    for _ in range(5):
        assert client.post(path).status_code == 200
    limited = client.post(path)
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "60"
    assert len(razorpay_calls) == 5

    other = models.User(email=f"checkout-other-{uuid.uuid4()}@example.com")
    db_session.add(other)
    db_session.flush()
    app.dependency_overrides[get_current_user] = lambda: other
    assert client.post(path).status_code == 200


@pytest.mark.parametrize("route", ["upgrade", "switch-to-annual"])
@pytest.mark.parametrize(
    "field,maximum",
    [("razorpay_order_id", 256), ("razorpay_payment_id", 256), ("razorpay_signature", 512)],
)
def test_payment_verification_bounds_provider_fields(client, route, field, maximum):
    body = {
        "razorpay_order_id": "order",
        "razorpay_payment_id": "payment",
        "razorpay_signature": "s",
    }
    body[field] = "x" * (maximum + 1)
    response = client.post(f"/payments/{route}/verify", json=body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]


def test_checkout_rejects_active_subscription_without_calling_razorpay(
    client: TestClient,
    db_session: Session,
    paid_plan: models.Plan,
    razorpay_calls: list[dict[str, Any]],
    user: models.User,
) -> None:
    db_session.add(
        models.Subscription(
            user_id=user.id,
            plan_id=paid_plan.id,
            status="active",
            razorpay_sub_id=f"sub_existing_{uuid.uuid4().hex}",
        )
    )
    db_session.flush()
    count_before = (
        db_session.query(models.Subscription).filter(models.Subscription.user_id == user.id).count()
    )

    response = client.post(f"/payments/checkout/{paid_plan.key}")

    assert response.status_code == 409
    assert response.json()["detail"] == ("Please cancel your current plan before switching plans.")
    assert razorpay_calls == []
    count_after = (
        db_session.query(models.Subscription).filter(models.Subscription.user_id == user.id).count()
    )
    assert count_after == count_before


def test_checkout_allows_subscription_expired_beyond_grace_with_razorpay_id(
    client: TestClient,
    db_session: Session,
    paid_plan: models.Plan,
    razorpay_calls: list[dict[str, Any]],
    user: models.User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "subscription_grace_days", 3)
    db_session.add(
        models.Subscription(
            user_id=user.id,
            plan_id=paid_plan.id,
            status="active",
            razorpay_sub_id=f"sub_expired_{uuid.uuid4().hex}",
            current_period_end=datetime.now(timezone.utc) - timedelta(days=10),
        )
    )
    db_session.flush()

    response = client.post(f"/payments/checkout/{paid_plan.key}")

    assert response.status_code == 200
    assert len(razorpay_calls) == 1


def test_checkout_rejects_scheduled_cancellation_and_includes_period_end(
    client: TestClient,
    db_session: Session,
    paid_plan: models.Plan,
    razorpay_calls: list[dict[str, Any]],
    user: models.User,
) -> None:
    period_end = datetime(2030, 6, 15, tzinfo=timezone.utc)
    db_session.add(
        models.Subscription(
            user_id=user.id,
            plan_id=paid_plan.id,
            status="active",
            razorpay_sub_id=f"sub_ending_{uuid.uuid4().hex}",
            cancel_at_period_end=True,
            current_period_end=period_end,
        )
    )
    db_session.flush()

    response = client.post(f"/payments/checkout/{paid_plan.key}")

    assert response.status_code == 409
    assert period_end.date().isoformat() in response.json()["detail"]
    assert razorpay_calls == []


def test_checkout_unknown_plan_still_returns_404(
    client: TestClient, razorpay_calls: list[dict[str, Any]]
) -> None:
    response = client.post(f"/payments/checkout/missing-{uuid.uuid4().hex}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Unknown plan"}
    assert razorpay_calls == []


def test_checkout_free_plan_still_returns_400(
    client: TestClient,
    db_session: Session,
    razorpay_calls: list[dict[str, Any]],
) -> None:
    free_plan = db_session.scalar(select(models.Plan).where(models.Plan.key == "free"))
    if free_plan is None:
        db_session.add(
            models.Plan(
                key="free",
                price_paise=0,
                billing=None,
                features={},
                razorpay_plan_id=None,
            )
        )
        db_session.flush()

    response = client.post("/payments/checkout/free")

    assert response.status_code == 400
    assert response.json() == {"detail": "The free plan has no checkout"}
    assert razorpay_calls == []


def test_checkout_unprovisioned_paid_plan_still_returns_503(
    client: TestClient,
    db_session: Session,
    razorpay_calls: list[dict[str, Any]],
) -> None:
    plan = models.Plan(
        key=f"unprovisioned-checkout-test-{uuid.uuid4()}",
        price_paise=3900,
        billing="monthly",
        features={},
        razorpay_plan_id=None,
    )
    db_session.add(plan)
    db_session.flush()

    response = client.post(f"/payments/checkout/{plan.key}")

    assert response.status_code == 503
    assert response.json() == {
        "detail": f"Plan '{plan.key}' has not been provisioned on Razorpay yet"
    }
    assert razorpay_calls == []


@pytest.mark.parametrize("key", ["pro_lite_annual", "pro_lite_monthly"])
def test_checkout_retired_plan_returns_410(
    client: TestClient, db_session: Session, razorpay_calls: list[dict[str, Any]], key: str
) -> None:
    retired = db_session.scalar(select(models.Plan).where(models.Plan.key == key))
    assert retired is not None
    retired.razorpay_plan_id = f"plan_retired_{uuid.uuid4().hex}"
    db_session.flush()

    response = client.post(f"/payments/checkout/{retired.key}")

    assert response.status_code == 410
    assert response.json() == {"detail": "This plan is no longer offered."}
    assert razorpay_calls == []


@pytest.mark.parametrize("key", ["pro_lite_annual", "pro_lite_monthly"])
@pytest.mark.parametrize("route", ["upgrade", "switch-to-annual"])
def test_plan_change_cannot_start_into_retired_lite(
    client: TestClient, key: str, route: str
) -> None:
    assert client.post(f"/payments/{route}/{key}").status_code == 410


@pytest.mark.parametrize(
    "route, key, kind",
    [
        ("upgrade", "pro_lite_monthly", "same_period_upgrade"),
        ("switch-to-annual", "pro_lite_annual", "monthly_to_annual_switch"),
    ],
)
def test_pending_plan_change_cannot_apply_retired_lite(
    client: TestClient,
    db_session: Session,
    user: models.User,
    paid_plan: models.Plan,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    key: str,
    kind: str,
) -> None:
    retired = db_session.scalar(select(models.Plan).where(models.Plan.key == key))
    assert retired is not None
    subscription = models.Subscription(user_id=user.id, plan_id=paid_plan.id, status="active")
    db_session.add(subscription)
    db_session.flush()
    order = models.SubscriptionUpgrade(
        user_id=user.id,
        subscription_id=subscription.id,
        from_plan_id=paid_plan.id,
        to_plan_id=retired.id,
        amount_paise=1_000,
        razorpay_order_id=f"order_retired_{uuid.uuid4().hex}",
        status="pending",
        kind=kind,
    )
    db_session.add(order)
    db_session.flush()
    provider = SimpleNamespace(utility=SimpleNamespace(verify_payment_signature=lambda _: None))
    monkeypatch.setattr("api.payments._razorpay_client", lambda: provider)

    response = client.post(
        f"/payments/{route}/verify",
        json={
            "razorpay_order_id": order.razorpay_order_id,
            "razorpay_payment_id": "pay_offline_test",
            "razorpay_signature": "offline_test",
        },
    )

    assert response.status_code == 410
    db_session.refresh(subscription)
    db_session.refresh(order)
    assert subscription.plan_id == paid_plan.id
    assert order.status == "pending"


def test_lite_subscriber_keeps_access_and_can_move_to_pro(
    client: TestClient,
    db_session: Session,
    user: models.User,
    razorpay_calls: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lite = db_session.scalar(select(models.Plan).where(models.Plan.key == "pro_lite_monthly"))
    pro = db_session.scalar(select(models.Plan).where(models.Plan.key == "pro_monthly"))
    assert lite is not None and pro is not None
    assert lite.price_paise == 3900
    pro.razorpay_plan_id = f"plan_pro_{uuid.uuid4().hex}"
    lite_subscription = models.Subscription(
        user_id=user.id,
        plan_id=lite.id,
        status="active",
        razorpay_sub_id=f"sub_lite_{uuid.uuid4().hex}",
        current_period_end=datetime.now(timezone.utc) + timedelta(days=15),
    )
    db_session.add(lite_subscription)
    db_session.flush()

    assert get_features(db_session, user) == PRO_LITE_FEATURES
    assert client.post("/payments/checkout/pro_lite_monthly").status_code == 410

    cancellations = []

    def cancel(subscription_id: str, payload: dict) -> None:
        cancellations.append((subscription_id, payload))

    provider = SimpleNamespace(subscription=SimpleNamespace(cancel=cancel))
    monkeypatch.setattr("api.account._razorpay_client", lambda: provider)
    assert client.post("/subscription/cancel").status_code == 200
    assert cancellations == [(lite_subscription.razorpay_sub_id, {"cancel_at_cycle_end": 1})]
    db_session.refresh(lite_subscription)
    assert lite_subscription.cancel_at_period_end
    assert get_features(db_session, user) == PRO_LITE_FEATURES
    assert client.post("/payments/checkout/pro_monthly").status_code == 409
    assert razorpay_calls == []

    # The existing end-of-cycle webhook moves the old subscription to canceled.
    lite_subscription.status = "canceled"
    db_session.flush()
    assert client.post("/payments/checkout/pro_monthly").status_code == 200
    assert [call["plan_id"] for call in razorpay_calls] == [pro.razorpay_plan_id]
