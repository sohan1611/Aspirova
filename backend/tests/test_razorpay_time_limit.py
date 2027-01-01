"""Razorpay calls give up in time, and a missing answer is never read as a result.

Uses the real Razorpay library against a stand-in: nothing here reaches Razorpay.
"""

import json
import re
import socket
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from api.auth import get_current_user
from api.deps import get_db
from api.main import app
from api.payments import PROVIDER_NOT_CONFIRMED_DETAIL, _apply_annual_switch
from core import models, razorpay_client
from core.config import get_settings
from core.razorpay_client import make_razorpay_client
from scripts.reconcile_upgrades import reconcile_upgrades

BACKEND = Path(__file__).resolve().parents[1]
CALLS = {
    "checkout": lambda client: client.subscription.create({"plan_id": "plan_1"}),
    "cancel": lambda client: client.subscription.cancel("sub_1", {"cancel_at_cycle_end": 1}),
    "upgrade": lambda client: client.subscription.edit("sub_1", {"plan_id": "plan_1"}),
    "plan setup": lambda client: client.plan.create({"period": "monthly"}),
    "read": lambda client: client.subscription.fetch("sub_1"),
}


def _reply(status: int, body: str) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body.encode()
    return response


class StandIn:
    """Answers in place of the network, below the Razorpay library."""

    def __init__(self) -> None:
        self.answer: Exception | requests.Response = _reply(200, '{"id": "sub_new"}')
        self.sent: list[tuple[str, str, object]] = []

    def send(self, _adapter, request, timeout=None, **_kwargs):
        self.sent.append((request.method, request.path_url, timeout))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def razorpay_api(monkeypatch) -> StandIn:
    stand_in = StandIn()
    monkeypatch.setattr(
        requests.adapters.HTTPAdapter,
        "send",
        lambda adapter, request, **kwargs: stand_in.send(adapter, request, **kwargs),
    )
    monkeypatch.setattr(get_settings(), "razorpay_key_id", "rzp_test_stand_in")
    monkeypatch.setattr(get_settings(), "razorpay_key_secret", "stand-in-secret")
    return stand_in


@pytest.fixture
def db_session(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
            yield session
        transaction.rollback()


@pytest.fixture
def user(db_session) -> models.User:
    row = models.User(email=f"razorpay-limit-{uuid.uuid4()}@example.com")
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def plan(db_session) -> models.Plan:
    row = models.Plan(
        key=f"razorpay-limit-{uuid.uuid4()}",
        price_paise=4900,
        billing="monthly",
        features={},
        razorpay_plan_id="plan_stand_in",
    )
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def subscription(db_session, user, plan) -> models.Subscription:
    row = models.Subscription(
        user_id=user.id,
        plan_id=plan.id,
        status="active",
        razorpay_sub_id=f"sub_{uuid.uuid4().hex[:12]}",
        current_period_end=datetime.now(UTC) + timedelta(days=10),
    )
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def client(db_session, user):
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        # An unhandled error must show as the 500 a visitor would get.
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


NO_ANSWER = [
    pytest.param(requests.exceptions.ReadTimeout("too slow"), id="no answer in time"),
    pytest.param(requests.exceptions.ConnectTimeout("too slow"), id="no connection in time"),
    pytest.param(requests.exceptions.ConnectionError("reset"), id="connection dropped"),
    pytest.param(_reply(502, "<html>Bad gateway</html>"), id="a web page, not an answer"),
]


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
def test_every_call_is_time_limited(razorpay_api, call) -> None:
    call(make_razorpay_client("rzp_test_stand_in", "secret"))

    assert [timeout for _, _, timeout in razorpay_api.sent] == [(5, 20)]


def test_a_silent_server_is_given_up_on(monkeypatch) -> None:
    monkeypatch.setattr(razorpay_client, "RAZORPAY_TIMEOUT", (0.5, 0.5))
    with socket.create_server(("127.0.0.1", 0)) as server:
        client = make_razorpay_client("rzp_test_stand_in", "secret")
        client.base_url = f"http://127.0.0.1:{server.getsockname()[1]}"
        failures = []

        def call() -> None:
            try:
                CALLS["cancel"](client)
            except Exception as exc:
                failures.append(exc)

        caller = threading.Thread(target=call, daemon=True)
        started = time.monotonic()
        caller.start()
        caller.join(timeout=10)

    assert [type(failure) for failure in failures] == [requests.exceptions.ReadTimeout]
    assert time.monotonic() - started < 5


def test_no_other_code_builds_a_razorpay_client() -> None:
    builders = {
        path.relative_to(BACKEND).as_posix()
        for folder in ("api", "core", "crawlers", "pipeline", "scripts")
        for path in (BACKEND / folder).rglob("*.py")
        if re.search(r"razorpay\.Client\(|from razorpay import", path.read_text(encoding="utf-8"))
    }

    assert builders == {"core/razorpay_client.py"}


@pytest.mark.parametrize("answer", NO_ANSWER)
def test_checkout_without_an_answer_asks_to_try_again(
    client, db_session, user, plan, razorpay_api, answer
) -> None:
    razorpay_api.answer = answer

    response = client.post(f"/payments/checkout/{plan.key}")

    assert response.status_code == 502
    assert response.json() == {"detail": PROVIDER_NOT_CONFIRMED_DETAIL}
    saved = select(models.Subscription).where(models.Subscription.user_id == user.id)
    assert db_session.scalars(saved).all() == []

    razorpay_api.answer = _reply(200, json.dumps({"id": f"sub_{uuid.uuid4().hex[:12]}"}))
    assert client.post(f"/payments/checkout/{plan.key}").status_code == 200
    assert [row.status for row in db_session.scalars(saved)] == ["created"]


@pytest.mark.parametrize("answer", NO_ANSWER)
def test_cancel_without_an_answer_is_not_recorded(
    client, db_session, subscription, razorpay_api, answer
) -> None:
    period_end = subscription.current_period_end
    razorpay_api.answer = answer

    response = client.post("/subscription/cancel")

    assert response.status_code == 502
    assert response.json() == {"detail": PROVIDER_NOT_CONFIRMED_DETAIL}
    db_session.expire_all()
    assert subscription.status == "active"
    assert subscription.cancel_at_period_end is False
    assert subscription.current_period_end == period_end

    # Nothing was remembered, so trying again really asks Razorpay again.
    razorpay_api.answer = _reply(200, "{}")
    assert client.post("/subscription/cancel").status_code == 200
    db_session.expire_all()
    assert subscription.cancel_at_period_end is True
    assert len(razorpay_api.sent) == 2


def test_a_slow_annual_switch_keeps_the_paid_access(
    db_session, subscription, plan, razorpay_api, monkeypatch
) -> None:
    monkeypatch.setattr(get_settings(), "waitlist_notify_email", "")
    annual = models.Plan(
        key=f"razorpay-limit-annual-{uuid.uuid4()}",
        price_paise=49900,
        billing="annual",
        features={},
    )
    db_session.add(annual)
    db_session.flush()
    upgrade = models.SubscriptionUpgrade(
        user_id=subscription.user_id,
        subscription_id=subscription.id,
        from_plan_id=plan.id,
        to_plan_id=annual.id,
        kind="monthly_to_annual_switch",
        amount_paise=49900,
        razorpay_order_id=f"order_{uuid.uuid4().hex}",
        status="paid",
    )
    db_session.add(upgrade)
    db_session.flush()
    old_id = subscription.razorpay_sub_id
    razorpay_api.answer = requests.exceptions.ReadTimeout("too slow")

    _apply_annual_switch(
        db_session, make_razorpay_client("rzp_test_stand_in", "s"), subscription, annual, upgrade
    )

    db_session.expire_all()
    assert (subscription.status, subscription.plan_id) == ("active", annual.id)
    assert (upgrade.status, subscription.razorpay_sub_id) == ("applied_with_error", old_id)


def test_repair_script_ends_its_transaction_between_slow_failures() -> None:
    events = []
    rows = [
        (
            SimpleNamespace(id=number, status="applied_with_error", kind="same_period_upgrade"),
            SimpleNamespace(razorpay_sub_id=f"sub_{number}"),
            SimpleNamespace(key="pro", razorpay_plan_id="plan_1"),
        )
        for number in range(3)
    ]

    def edit(*_args) -> None:
        events.append("call")
        raise requests.exceptions.ReadTimeout("too slow")

    session = SimpleNamespace(
        execute=lambda _statement: SimpleNamespace(all=lambda: rows),
        rollback=lambda: events.append("rollback"),
    )

    result = reconcile_upgrades(session, SimpleNamespace(subscription=SimpleNamespace(edit=edit)))

    assert result == (3, 0, 3)
    assert events == ["call", "rollback"] * 3
