"""After a paid annual switch, the old monthly plan must not touch the annual one."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from api.payments import _apply_annual_switch, _apply_razorpay_webhook
from core import models
from core.config import get_settings
from core.gating import active_subscription_filters
from scripts.reconcile_upgrades import reconcile_upgrades


class FakeRazorpay:
    """Stands in for the client and its ``subscription`` resource."""

    def __init__(self, on_cancel=lambda: None) -> None:
        self.subscription = self
        self.calls: list[tuple] = []
        self.on_cancel = on_cancel

    def cancel(self, subscription_id, options) -> None:
        self.calls.append(("cancel", subscription_id, options))
        self.on_cancel()

    def edit(self, subscription_id, options) -> None:
        self.calls.append(("edit", subscription_id, options))


def no_answer() -> None:
    raise TimeoutError("no answer from Razorpay")


@pytest.fixture
def db_session(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
            yield session
        transaction.rollback()


@pytest.fixture
def alerts(monkeypatch) -> list[str]:
    sent: list[str] = []
    monkeypatch.setattr(get_settings(), "waitlist_notify_email", "founder@example.com")
    monkeypatch.setattr("api.payments.send_email", lambda **email: sent.append(email["kind"]))
    return sent


def paid_switch(db_session: Session):
    """A monthly subscriber whose payment for the annual plan was just confirmed."""
    user = models.User(email=f"old-monthly-{uuid.uuid4()}@example.com")
    monthly, annual = (
        models.Plan(
            key=f"old-monthly-{billing}-{uuid.uuid4()}",
            price_paise=price,
            billing=billing,
            features={},
            razorpay_plan_id=f"plan_{billing}",
        )
        for billing, price in (("monthly", 4900), ("annual", 49900))
    )
    db_session.add_all([user, monthly, annual])
    db_session.flush()
    subscription = models.Subscription(
        user_id=user.id,
        plan_id=monthly.id,
        status="active",
        razorpay_sub_id=f"sub_{uuid.uuid4().hex[:12]}",
        current_period_end=datetime.now(UTC) + timedelta(days=10),
    )
    db_session.add(subscription)
    db_session.flush()
    upgrade = models.SubscriptionUpgrade(
        user_id=user.id,
        subscription_id=subscription.id,
        from_plan_id=monthly.id,
        to_plan_id=annual.id,
        kind="monthly_to_annual_switch",
        amount_paise=45000,
        razorpay_order_id=f"order_{uuid.uuid4().hex}",
        status="paid",
    )
    db_session.add(upgrade)
    db_session.commit()
    return subscription, annual, upgrade


@pytest.fixture
def switch(db_session, alerts):
    return paid_switch(db_session)


def send(db: Session, razorpay_sub_id: str, event: str) -> dict:
    entity = {"id": razorpay_sub_id, "current_end": int(datetime.now(UTC).timestamp()) + 864000}
    payload = {
        "event": f"subscription.{event}",
        "created_at": int(datetime.now(UTC).timestamp()),
        "payload": {"subscription": {"entity": entity}},
    }
    return _apply_razorpay_webhook(db, payload)


def assert_annual_access(db: Session, subscription, annual) -> None:
    db.expire_all()
    current = db.scalar(
        select(models.Subscription).where(
            models.Subscription.user_id == subscription.user_id, *active_subscription_filters()
        )
    )
    assert current is not None, "the customer lost the annual access they paid for"
    assert current.plan_id == annual.id
    assert current.current_period_end > datetime.now(UTC) + timedelta(days=360)


@pytest.mark.parametrize("event", ["cancelled", "completed"])
def test_the_old_plan_ending_keeps_annual_access(db_session, switch, event) -> None:
    subscription, annual, upgrade = switch
    old_id = subscription.razorpay_sub_id
    _apply_annual_switch(db_session, FakeRazorpay(no_answer), subscription, annual, upgrade)
    assert upgrade.status == "applied_with_error"

    send(db_session, old_id, event)

    assert_annual_access(db_session, subscription, annual)
    # Razorpay has confirmed the old plan is over, so there is nothing to repair.
    assert (subscription.razorpay_sub_id, upgrade.status) == (None, "applied")
    assert send(db_session, old_id, event)["status"] == "no_matching_subscription"


def test_the_old_plan_failing_to_renew_keeps_annual_access(db_session, switch) -> None:
    subscription, annual, upgrade = switch
    old_id = subscription.razorpay_sub_id
    _apply_annual_switch(db_session, FakeRazorpay(no_answer), subscription, annual, upgrade)

    send(db_session, old_id, "halted")

    assert_annual_access(db_session, subscription, annual)
    # The old plan still exists at Razorpay, so it still has to be cancelled.
    assert (subscription.razorpay_sub_id, upgrade.status) == (old_id, "applied_with_error")


@pytest.mark.parametrize("answered", [True, False], ids=["answered", "no answer"])
def test_the_message_arriving_before_the_answer(db_session, switch, alerts, answered) -> None:
    subscription, annual, upgrade = switch
    old_id = subscription.razorpay_sub_id

    def cancelled_first() -> None:
        send(db_session, old_id, "cancelled")
        if not answered:
            no_answer()

    _apply_annual_switch(db_session, FakeRazorpay(cancelled_first), subscription, annual, upgrade)

    assert_annual_access(db_session, subscription, annual)
    assert (subscription.razorpay_sub_id, upgrade.status) == (None, "applied")
    assert alerts == []


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        ("same_period_upgrade", "applied_with_error"),
        ("monthly_to_annual_switch", "pending"),
        ("monthly_to_annual_switch", "failed"),
    ],
)
def test_other_subscriptions_still_end(db_session, switch, kind, status) -> None:
    subscription, _annual, upgrade = switch
    upgrade.kind, upgrade.status = kind, status
    db_session.commit()

    assert send(db_session, subscription.razorpay_sub_id, "cancelled")["status"] == "ok"

    db_session.expire_all()
    assert (subscription.status, upgrade.status) == ("canceled", status)


def test_another_customers_switch_does_not_keep_this_plan_alive(db_session, switch) -> None:
    subscription, _annual, upgrade = switch
    upgrade.status = "applied"
    other, other_annual, other_upgrade = paid_switch(db_session)
    _apply_annual_switch(db_session, FakeRazorpay(no_answer), other, other_annual, other_upgrade)

    assert send(db_session, subscription.razorpay_sub_id, "cancelled")["status"] == "ok"

    db_session.expire_all()
    assert subscription.status == "canceled"
    assert (other.status, other_upgrade.status) == ("active", "applied_with_error")


def test_repair_cancels_the_old_plan_instead_of_editing_it(db_session, switch) -> None:
    subscription, annual, upgrade = switch
    old_id = subscription.razorpay_sub_id
    _apply_annual_switch(db_session, FakeRazorpay(no_answer), subscription, annual, upgrade)
    razorpay = FakeRazorpay()

    reconcile_upgrades(db_session, razorpay)

    assert razorpay.calls == [("cancel", old_id, {"cancel_at_cycle_end": 0})]
    assert_annual_access(db_session, subscription, annual)
    assert (subscription.razorpay_sub_id, upgrade.status) == (None, "applied")


def test_repair_that_fails_again_keeps_the_old_plan_on_the_list(db_session, switch) -> None:
    subscription, annual, upgrade = switch
    old_id = subscription.razorpay_sub_id
    _apply_annual_switch(db_session, FakeRazorpay(no_answer), subscription, annual, upgrade)

    reconcile_upgrades(db_session, FakeRazorpay(no_answer))

    assert_annual_access(db_session, subscription, annual)
    assert (subscription.razorpay_sub_id, upgrade.status) == (old_id, "applied_with_error")


def test_a_message_still_being_saved_when_the_call_fails(engine, alerts) -> None:
    """On two real connections: wait for the message instead of raising a false alarm."""
    with Session(engine) as db, Session(engine) as webhook:
        subscription, annual, upgrade = paid_switch(db)
        user_id, plan_ids = subscription.user_id, [upgrade.from_plan_id, annual.id]
        saving = threading.Timer(0.5, webhook.commit)

        def message_half_saved() -> None:
            row = webhook.get(models.Subscription, subscription_id, with_for_update=True)
            row.razorpay_sub_id = None
            webhook.flush()
            saving.start()
            no_answer()

        subscription_id = subscription.id
        try:
            _apply_annual_switch(
                db, FakeRazorpay(message_half_saved), subscription, annual, upgrade
            )

            assert_annual_access(db, subscription, annual)
            assert (subscription.razorpay_sub_id, upgrade.status) == (None, "applied")
            assert alerts == []
        finally:
            saving.join()
            db.rollback()
            for model in (models.SubscriptionUpgrade, models.Subscription):
                db.execute(delete(model).where(model.user_id == user_id))
            db.execute(delete(models.User).where(models.User.id == user_id))
            db.execute(delete(models.Plan).where(models.Plan.id.in_(plan_ids)))
            db.commit()
