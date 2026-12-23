"""Cloudflare Email transport: local Postgres and fake HTTP only."""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import cloudflare_email_events as events, email_client, email_outbox as outbox, models
from core.config import Settings
from core.email_events import apply_event
from core.email_health import provider_health
from core.email_policy import provider_group
from scripts import delivery_health, email_events, notification_worker, send_test_email
from scripts.delivery_outage_drill import FakeCloudflare, fake_settings, run_cloudflare_drill
from tests.test_delivery_health import NOW, delivery_db, row, send  # noqa: F401

KINDS = [("transactional", "account"), ("instant_alert", "alerts"), ("digest", "digest")]


@pytest.fixture
def cloudflare(delivery_db, monkeypatch):  # noqa: F811
    db, user, _, settings = delivery_db
    settings.email_cloudflare_groups = "account,alerts,digest"
    fake = FakeCloudflare()
    monkeypatch.setattr(email_client.httpx, "post", fake)
    return db, user, fake, settings


def suppressed(db):
    return set(db.scalars(select(models.EmailSuppression.address)))


def event(kind, message_id, to, *, id="event-1", subject="Private subject", at=NOW, **payload):
    return {
        "type": f"cf.email.sending.message.{kind}",
        "source": {"type": "email.sending"},
        "payload": {
            "eventId": id,
            "messageId": message_id,
            "recipient": to,
            "subject": subject,
            **payload,
        },
        "metadata": {"eventTimestamp": at.isoformat().replace("+00:00", "Z")},
    }


def deliver(db, monkeypatch, settings, *bodies, encode=lambda body: {"body": body}):
    """Serve the bodies as one queue batch and return (counts, acknowledged, retried)."""
    batches = [[{"lease_id": f"lease-{i}", **encode(b)} for i, b in enumerate(bodies)]]
    done = {"acks": [], "retries": []}

    def post(url, *, headers, json, timeout):
        assert "/queues/fake-queue/messages/" in url
        assert headers == {"Authorization": "Bearer fake-cloudflare-token"}
        if url.endswith("/pull"):
            messages = batches.pop(0) if batches else []
            return httpx.Response(200, json={"success": True, "result": {"messages": messages}})
        for name in done:
            done[name] += [item["lease_id"] for item in json[name]]
        return httpx.Response(200, json={"success": True, "result": {}})

    monkeypatch.setattr(events, "get_settings", lambda: settings)
    with monkeypatch.context() as patch:
        patch.setattr(events.httpx, "post", post)
        counts = events.pull_events(db)
    return counts, done["acks"], done["retries"]


def test_settings_are_off_by_default_and_ignore_unknown_groups(monkeypatch, caplog):
    monkeypatch.setenv("EMAIL_CLOUDFLARE_GROUPS", " digest, alerts , acount, acount, tyop")
    settings = Settings(_env_file=None)
    assert settings.email_cloudflare_groups == "alerts,digest"
    assert settings.unknown_cloudflare_groups == ("acount", "tyop")
    assert Settings.model_fields["email_cloudflare_groups"].default == ""
    assert len(caplog.records) == 1
    assert "EMAIL_CLOUDFLARE_GROUPS" in caplog.text and "acount" in caplog.text


def test_numeric_email_settings_accept_spaces_and_blanks():
    blank = Settings(
        _env_file=None,
        email_daily_budget=" ",
        email_digest_reserve="\t",
        email_alert_reserve="",
        email_max_attempts=" ",
        email_lease_seconds=" ",
    )
    assert blank.email_daily_budget == 85
    assert (blank.email_digest_reserve, blank.email_alert_reserve) == (10, 3)
    assert (blank.email_max_attempts, blank.email_lease_seconds) == (6, 300)
    configured = Settings(
        _env_file=None,
        email_daily_budget=" 90 ",
        email_digest_reserve=" 11 ",
        email_alert_reserve=" 4 ",
        email_max_attempts=" 5 ",
        email_lease_seconds=" 600 ",
    )
    assert (configured.email_daily_budget, configured.email_digest_reserve) == (90, 11)
    assert (configured.email_alert_reserve, configured.email_max_attempts) == (4, 5)
    assert configured.email_lease_seconds == 600


def test_delivery_health_surfaces_unknown_groups(monkeypatch, capsys):
    from api import delivery

    settings = Settings(_env_file=None, email_cloudflare_groups="alerts,acount")
    db = MagicMock()
    monkeypatch.setattr(delivery, "get_settings", lambda: settings)
    monkeypatch.setattr(delivery, "provider_health", lambda *args: {})
    monkeypatch.setattr(delivery, "sent_today", lambda *args: 0)
    assert delivery.delivery_health(db)["unknown_cloudflare_groups"] == ("acount",)
    assert b"unknown_cloudflare_groups" in delivery.delivery_page().body

    monkeypatch.setattr(delivery_health, "get_settings", lambda: settings)
    monkeypatch.setattr(delivery_health, "provider_health", lambda *args: {})
    monkeypatch.setattr(delivery_health, "make_engine", lambda: None)
    monkeypatch.setattr(delivery_health, "Session", lambda engine: db)
    monkeypatch.setattr("sys.argv", ["delivery_health", "counts"])
    delivery_health.main()
    assert json.loads(capsys.readouterr().out)["unknown_cloudflare_groups"] == ["acount"]


@pytest.mark.parametrize(("kind", "group"), KINDS)
def test_each_group_moves_on_its_own(delivery_db, monkeypatch, kind, group):  # noqa: F811
    db, user, resend, settings = delivery_db
    cloudflare_api = FakeCloudflare()

    def post(url, **kwargs):
        return (resend if "resend.com" in url else cloudflare_api)(url, **kwargs)

    monkeypatch.setattr(email_client.httpx, "post", post)
    assert provider_group(kind) == group
    assert send(db, user, kind=kind, identity="before")
    assert (len(resend.calls), len(cloudflare_api.calls)) == (1, 0)
    settings.email_cloudflare_groups = ",".join({"account", "alerts", "digest"} - {group})
    assert send(db, user, kind=kind, identity="others moved")
    assert (len(resend.calls), len(cloudflare_api.calls)) == (2, 0)
    settings.email_cloudflare_groups = group
    assert send(db, user, kind=kind, identity="this one moved")
    assert (len(resend.calls), len(cloudflare_api.calls)) == (2, 1)
    # Resend's request is the same one it always received.
    key, body = resend.calls[0]
    assert key.startswith("email/")
    assert set(body) == {"from", "to", "subject", "text", "html", "tags"}


@pytest.mark.parametrize("kind", ["digest", "weekly_report"])
def test_digests_use_cloudflare_only_for_readers_who_said_yes(
    delivery_db,  # noqa: F811
    monkeypatch,
    kind,
):
    db, user, resend, settings = delivery_db
    cloudflare_api = FakeCloudflare()

    def post(url, **kwargs):
        return (resend if "resend.com" in url else cloudflare_api)(url, **kwargs)

    monkeypatch.setattr(email_client.httpx, "post", post)
    settings.email_cloudflare_groups = "account,alerts,digest"
    assert send(db, user, kind=kind, identity="never answered", agreed=False)
    assert (len(resend.calls), len(cloudflare_api.calls)) == (1, 0)
    assert send(db, user, kind=kind, identity="said yes")
    assert (len(resend.calls), len(cloudflare_api.calls)) == (1, 1)
    # Alerts are asked for one by one, so they do not need this answer.
    assert send(db, user, kind="instant_alert", identity="alert", agreed=False)
    assert (len(resend.calls), len(cloudflare_api.calls)) == (1, 2)


def test_payload_is_converted_at_the_seam(cloudflare):
    db, user, fake, settings = cloudflare
    headers = {
        "List-Unsubscribe": "<https://example.test/u>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        "Reply-To": "not-allowed@example.test",
    }
    settings.email_from_address = "hello@example.test"
    settings.email_from_name = "Aspirova"
    settings.email_digest_from_address = "digest@example.test"
    for kind in ("digest", "transactional"):
        assert outbox.send(
            db, email_client.send_email, user.email, "s", "<p>h</p>", "t",
            kind=kind, identity=kind, headers=headers, now=NOW, effects={outbox.READER_AGREED: True},
        )  # fmt: skip
    digest, account = fake.calls
    assert digest == {
        "to": [user.email],
        "subject": "s",
        "html": "<p>h</p>",
        "text": "t",
        "from": {"address": "digest@example.test", "name": "Aspirova"},
        "reply_to": "hello@example.test",
        "headers": {k: v for k, v in headers.items() if k != "Reply-To"},
    }
    assert account["from"] == {"address": "hello@example.test", "name": "Aspirova"}
    assert "reply_to" not in account
    assert "tags" in row(db).payload


@pytest.mark.parametrize("missing", ["token", "account", "sender", "digest_reply_to"])
def test_missing_configuration_does_not_reserve_or_attempt(cloudflare, capsys, missing):
    db, user, fake, settings = cloudflare
    if missing == "token":
        settings.cloudflare_email_api_token = " "
    elif missing == "account":
        settings.cloudflare_email_account_id = ""
    else:
        settings.resend_from_email = ""
        if missing == "digest_reply_to":
            settings.email_digest_from_address = "digest@example.test"
    kind = "digest" if missing == "digest_reply_to" else "transactional"
    assert not send(db, user, kind=kind)
    item = row(db)
    assert fake.calls == []
    assert (item.status, item.attempts, item.uncertain_since) == ("queued", 0, None)
    assert item.last_error == outbox.CLOUDFLARE_CONFIGURATION_ERROR
    assert db.scalar(select(func.count()).select_from(models.EmailBudgetDay)) == 0
    assert db.scalar(select(func.count()).select_from(models.EmailAttempt)) == 0
    metrics = outbox.DeliveryMetrics()
    summary = outbox.drain(db, now=NOW, metrics=metrics)
    assert (summary["attempted"], summary["cloudflare_configuration_errors"]) == (0, 1)
    delivery_health.print_run(metrics)
    assert "::error::Cloudflare email configuration errors=1" in capsys.readouterr().out
    settings.cloudflare_email_api_token = "fake-cloudflare-token"
    settings.cloudflare_email_account_id = "fake-account"
    settings.email_from_address = "mail@example.test"
    assert outbox.attempt_delivery(db, item.id, now=NOW)


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (400, 10001, "failed"),
        (400, 10200, "failed"),
        (400, 10201, "failed"),
        (400, 10202, "failed"),
        (400, 10205, "suppressed"),
        (401, 10101, "dead"),
        (401, 10103, "dead"),
        (403, 10102, "dead"),
        (403, 10105, "dead"),
        (403, 10203, "dead"),
        (403, 10204, "dead"),
        (403, 10207, "dead"),
        (403, 10208, "dead"),
        (404, 10000, "dead"),
        (409, 10206, "queued"),
        (429, 10004, "queued"),
    ],
)
def test_error_codes(cloudflare, capsys, status, code, expected):
    db, user, fake, _ = cloudflare
    fake.failures = [(status, code)]
    assert not send(db, user, kind="instant_alert")
    item = row(db)
    assert (item.status, item.last_code) == (expected, code)
    assert item.uncertain_since is None
    assert item.last_error == email_client.CLOUDFLARE_ERRORS[code]
    assert user.email not in suppressed(db)
    if expected == "dead":
        # Nothing was wrong with the message, so it goes out once the setup is fixed.
        assert outbox.requeue_dead(db, apply=True, now=NOW)["eligible"] == 1
        db.commit()
        assert outbox.attempt_delivery(db, item.id, now=NOW)
    assert "example.test" not in capsys.readouterr().out


@pytest.mark.parametrize("kind", ["instant_alert", "digest"])
@pytest.mark.parametrize(
    "failure", [{"lost": True}, (500, 10002), (503, 10100), httpx.WriteTimeout("fake")]
)
def test_uncertain_alerts_and_digests_are_never_resubmitted(cloudflare, kind, failure):
    db, user, fake, _ = cloudflare
    fake.failures = [failure]
    assert not send(db, user, kind=kind)
    item = row(db)
    assert (item.status, item.retryable) == ("failed", False)
    assert "uncertain" in item.last_error
    for later in (timedelta(minutes=20), timedelta(hours=3)):
        outbox.attempt_delivery(db, item.id, now=NOW + later)
        outbox.drain(db, now=NOW + later)
    assert outbox.requeue_dead(db, apply=True, now=NOW) == {"eligible": 0, "blocked": 0}
    assert len(fake.calls) == 1


def test_a_worker_crash_is_uncertain_too(cloudflare):
    db, user, fake, _ = cloudflare

    def crash(*args, **kwargs):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        outbox.send(
            db, crash, user.email, "s", "", "t", kind="instant_alert", identity="crash", now=NOW
        )
    db.rollback()
    assert row(db).status == "sending"
    outbox.drain(db, now=NOW + timedelta(hours=1))
    assert row(db).status == "failed"
    assert fake.calls == []


@pytest.mark.parametrize("recovery", [{"lost": True}, (408, 10003)])
def test_account_mail_is_resubmitted_once_after_fifteen_minutes(cloudflare, recovery):
    db, user, fake, _ = cloudflare
    fake.failures = [{"lost": True}, recovery, {"lost": True}]
    assert not send(db, user, kind="transactional")
    id_ = row(db).id
    outbox.attempt_delivery(db, id_, now=NOW + timedelta(minutes=14))
    assert len(fake.calls) == 1
    outbox.attempt_delivery(db, id_, now=NOW + timedelta(minutes=16))
    assert len(fake.calls) == 2
    for hours in (1, 5, 30):
        outbox.attempt_delivery(db, id_, now=NOW + timedelta(hours=hours))
    assert len(fake.calls) == 2
    assert row(db).status == "failed"


@pytest.mark.parametrize("refusal", [(429, 10004), (409, 10206), httpx.ConnectTimeout("fake")])
def test_definite_refusal_does_not_use_account_recovery(cloudflare, refusal):
    db, user, fake, _ = cloudflare
    fake.failures = [{"lost": True}, refusal, {"lost": True}]
    assert not send(db, user, kind="transactional")
    item = row(db)
    assert not outbox.attempt_delivery(db, item.id, now=NOW + timedelta(minutes=16))
    item = row(db)
    assert (item.status, item.uncertain_since) == ("queued", NOW)
    assert not item.effects["cloudflare_recovery_used"]
    assert not outbox.attempt_delivery(db, item.id, now=item.next_attempt_at)
    item = row(db)
    assert (item.attempts, item.status) == (3, "failed")
    assert item.effects["cloudflare_recovery_used"]
    assert not outbox.attempt_delivery(db, item.id, now=NOW + timedelta(hours=4))
    assert len(fake.calls) == 3


def test_abandoned_account_recovery_stays_used(cloudflare):
    db, user, fake, _ = cloudflare
    fake.failures = [{"lost": True}]
    assert not send(db, user, kind="transactional")
    item = row(db)

    def crash(*args, **kwargs):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        outbox.attempt_delivery(db, item.id, sender=crash, now=NOW + timedelta(minutes=16))
    db.rollback()
    outbox.drain(db, now=NOW + timedelta(hours=1))
    item = row(db)
    assert (item.attempts, item.status, item.effects["cloudflare_recovery_used"]) == (
        2,
        "failed",
        True,
    )
    assert len(fake.calls) == 1


def test_an_event_stops_the_account_resubmission(cloudflare, monkeypatch):
    db, user, fake, settings = cloudflare
    fake.failures = [{"lost": True}]
    send(db, user, kind="transactional")
    message_id = fake.accepted[0][0]
    body = event("delivered", message_id, user.email, at=NOW + timedelta(minutes=1))
    counts, _, _ = deliver(db, monkeypatch, settings, body)
    assert counts.matched == 1
    item = row(db)
    assert (item.status, item.delivery_status) == ("sent", "delivered")
    assert item.uncertain_since is None
    outbox.drain(db, now=NOW + timedelta(hours=1))
    assert len(fake.calls) == 1


def test_an_ambiguous_event_reconciles_nothing(cloudflare, monkeypatch):
    db, user, fake, settings = cloudflare
    fake.failures = [{"lost": True}] * 2
    send(db, user, kind="digest", identity="one")
    send(db, user, kind="instant_alert", identity="two")
    counts, acks, _ = deliver(
        db, monkeypatch, settings, event("delivered", "unknown", user.email, at=NOW)
    )
    assert (counts.unmatched, acks) == (1, ["lease-0"])
    sent = select(func.count()).where(models.EmailOutbox.status == "sent")
    assert db.scalar(sent) == 0


@pytest.mark.parametrize(("hours", "matches"), [(23, 1), (24, 1), (25, 0)])
def test_address_and_subject_fallback_uses_a_24_hour_window(
    cloudflare, monkeypatch, hours, matches
):
    db, user, fake, settings = cloudflare
    fake.failures = [{"lost": True}]
    send(db, user, kind="instant_alert")
    body = event("delivered", "unknown", user.email, at=NOW + timedelta(hours=hours))
    counts, acks, _ = deliver(db, monkeypatch, settings, body)
    assert (counts.matched, counts.unmatched, acks) == (matches, 1 - matches, ["lease-0"])
    assert (row(db).provider_id is not None) == bool(matches)


@pytest.mark.parametrize(("event_minute", "second"), [(17, {"lost": True}), (1, (429, 10004))])
def test_fallback_refuses_two_attempts_on_one_intent(cloudflare, monkeypatch, event_minute, second):
    db, user, fake, settings = cloudflare
    fake.failures = [{"lost": True}, second]
    send(db, user, kind="transactional")
    outbox.attempt_delivery(db, row(db).id, now=NOW + timedelta(minutes=16))
    body = event("delivered", "unknown", user.email, at=NOW + timedelta(minutes=event_minute))
    counts, acks, _ = deliver(db, monkeypatch, settings, body)
    assert (counts.unmatched, acks) == (1, ["lease-0"])
    assert row(db).provider_id is None
    assert db.get(models.EmailWebhookEvent, "cloudflare/event-1") is not None


def test_a_resend_row_stays_on_resend_after_the_switch(delivery_db):  # noqa: F811
    db, user, resend, settings = delivery_db
    resend.failures = ["lost"]
    assert not send(db, user, kind="transactional")
    settings.email_cloudflare_groups = "account"
    assert outbox.attempt_delivery(db, row(db).id, now=NOW + timedelta(minutes=30))
    assert len(resend.calls) == 2
    assert len({key for key, _ in resend.calls}) == len(resend.accepted) == 1


def test_throttling_stops_digests_for_the_run_but_not_alerts(cloudflare):
    db, user, fake, _ = cloudflare
    metrics = outbox.DeliveryMetrics()
    fake.failures = [(429, 10004)]

    def one(kind, i):
        return outbox.send(
            db, email_client.send_email, f"r{i}@example.test", "s", "", "t",
            kind=kind, identity=i, now=NOW, metrics=metrics, effects={outbox.READER_AGREED: True},
        )  # fmt: skip

    assert not one("digest", 1)
    assert not one("digest", 2)
    assert one("instant_alert", 3)
    assert len(fake.calls) == 2
    assert (metrics.cloudflare_throttled, metrics.deferred_budget) == (1, 2)
    waiting = db.scalars(select(models.EmailOutbox).where(models.EmailOutbox.kind == "digest"))
    tomorrow = NOW.replace(hour=0) + timedelta(days=1)
    assert {(r.status, r.next_attempt_at) for r in waiting} == {("queued", tomorrow)}


def test_throttled_attempts_do_not_use_up_the_retry_limit(cloudflare):
    db, user, fake, settings = cloudflare
    fake.failures = [(429, 10004)] * (settings.email_max_attempts + 2)
    send(db, user, kind="transactional")
    id_ = row(db).id
    for hour in range(2, settings.email_max_attempts + 4):
        outbox.attempt_delivery(db, id_, now=NOW + timedelta(hours=2 * hour))
    assert row(db).status == "sent"


@pytest.mark.parametrize(("seconds", "use_http_date"), [(60, True), (900, False)])
def test_short_retry_after_pauses_digest_only_until_due(
    cloudflare, monkeypatch, seconds, use_http_date
):
    db, user, fake, _ = cloudflare
    metrics = outbox.DeliveryMetrics()
    retry_at = NOW + timedelta(seconds=seconds)
    retry_after = format_datetime(retry_at, usegmt=True) if use_http_date else str(seconds)

    def post(*args, **kwargs):
        if not fake.calls:
            fake.calls.append(kwargs["json"])
            return httpx.Response(429, headers={"Retry-After": retry_after})
        return fake(*args, **kwargs)

    monkeypatch.setattr(email_client.httpx, "post", post)
    for address in (user.email, "another@example.test"):
        assert not outbox.send(
            db, email_client.send_email, address, "s", "", "t",
            kind="digest", identity="retry-after", now=NOW, metrics=metrics,
            effects={outbox.READER_AGREED: True},
        )  # fmt: skip
    items = list(db.scalars(select(models.EmailOutbox).order_by(models.EmailOutbox.id)))
    assert [item.next_attempt_at for item in items] == [retry_at, retry_at]
    assert len(fake.calls) == 1
    assert not outbox.attempt_delivery(db, items[0].id, now=retry_at - timedelta(seconds=1))
    for item in items:
        assert outbox.attempt_delivery(db, item.id, now=retry_at, metrics=metrics)
    assert len(fake.calls) == 3


@pytest.mark.parametrize(
    ("result", "accepted"),
    [
        ({}, False),
        ({"delivered": [], "queued": []}, False),
        ({"queued": ["other@example.test"]}, False),
        ({"queued": "reader@example.test"}, False),
        ({"delivered": ["READER@example.test"]}, True),
        ({"queued": ["READER@example.test"]}, True),
    ],
)
def test_cloudflare_200_requires_recipient_evidence(monkeypatch, caplog, result, accepted):
    monkeypatch.setattr(
        email_client.httpx,
        "post",
        lambda *args, **kwargs: httpx.Response(
            200, json={"success": True, "result": {"message_id": "private-id", **result}}
        ),
    )
    response = email_client._send_cloudflare(
        {"to": ["reader@example.test"], "subject": "s", "text": "t"},
        fake_settings(),
        "transactional",
    )
    assert (response.provider_id, response.uncertain) == (
        "private-id" if accepted else None,
        not accepted,
    )
    if not accepted:
        assert "Response type=dict" in caplog.text and "queued" in caplog.text
    assert "@example.test" not in caplog.text and "private-id" not in caplog.text


def test_accepted_response_can_already_report_a_bounce(cloudflare):
    db, user, fake, _ = cloudflare
    fake.failures = [{"queued": [], "permanent_bounces": [user.email]}]
    assert not send(db, user, kind="instant_alert")
    item = row(db)
    assert item.provider_id
    assert (item.status, item.delivery_status, item.sent_at) == ("failed", "bounced", None)
    assert user.email in suppressed(db)


def test_accepted_response_can_report_a_suppressed_reader(cloudflare):
    db, user, fake, _ = cloudflare
    fake.failures = [{"suppressed_recipients": [user.email]}]
    assert not send(db, user, kind="instant_alert")
    item = row(db)
    assert (item.status, item.provider_id, item.sent_at) == ("suppressed", None, None)
    assert user.email not in suppressed(db)
    assert send(db, user, kind="instant_alert", identity="next")
    assert len(fake.calls) == 2


@pytest.mark.parametrize("suppression", ["10205", "event"])
def test_cloudflare_suppression_does_not_block_resend_account_mail(
    cloudflare, monkeypatch, suppression
):
    db, user, fake, settings = cloudflare
    if suppression == "10205":
        fake.failures = [(400, 10205)]
        assert not send(db, user, kind="instant_alert")
    else:
        fake.failures = [{"lost": True}]
        assert not send(db, user, kind="instant_alert")
        body = event(
            "rejected", fake.accepted[0][0], user.email, rejection={"reason": "suppressed"}
        )
        counts, _, _ = deliver(db, monkeypatch, settings, body)
        assert counts.matched == 1
    item = row(db)
    assert (item.delivery_status, item.sent_at) == ("suppressed", None)
    assert user.email not in suppressed(db)
    settings.email_cloudflare_groups = "alerts"
    resend = MagicMock(return_value=httpx.Response(200, json={"id": "resend-new"}))
    monkeypatch.setattr(email_client.httpx, "post", resend)
    assert send(db, user, kind="transactional", identity="resend")
    assert resend.call_args.args[0] == "https://api.resend.com/emails"


@pytest.mark.parametrize(
    ("kind", "extra", "status", "delivery", "suppress"),
    [
        ("delivered", {}, "sent", "delivered", False),
        ("deferred", {}, "sent", "sent", False),
        ("bounced", {"bounce": {"type": "hard"}}, "failed", "bounced", True),
        ("bounced", {"bounce": {"type": "soft"}}, "failed", "bounced", False),
        ("failed", {}, "failed", "failed", False),
        ("rejected", {"rejection": {"reason": "suppressed"}}, "failed", "suppressed", False),
        ("rejected", {"rejection": {"reason": "spam"}}, "failed", "failed", False),
        ("complained", {"subject": None}, "failed", "complained", True),
    ],
)
def test_event_types(cloudflare, monkeypatch, kind, extra, status, delivery, suppress):
    db, user, fake, settings = cloudflare
    send(db, user, kind="instant_alert")
    # The docs show event ids without the brackets and domain the send reply has.
    message_id = fake.accepted[0][0].strip("<>").partition("@")[0]
    body = event(kind, message_id, user.email, **extra)
    counts, acks, retries = deliver(db, monkeypatch, settings, body)
    assert (counts.matched, acks, retries) == (1, ["lease-0"], [])
    item = row(db)
    assert (item.status, item.delivery_status) == (status, delivery) or (
        kind == "deferred" and item.status == "sent" and item.effects["cloudflare_deferred"]
    )
    assert (user.email in suppressed(db)) == suppress
    replay, _, _ = deliver(db, monkeypatch, settings, body)
    assert (replay.matched, replay.replayed) == (0, 1)


def test_a_late_deferral_does_not_undo_delivery(cloudflare, monkeypatch):
    db, user, fake, settings = cloudflare
    send(db, user, kind="instant_alert")
    message_id = fake.accepted[0][0]
    deliver(
        db,
        monkeypatch,
        settings,
        event("delivered", message_id, user.email, id="1"),
        event("deferred", message_id, user.email, id="2"),
    )
    assert row(db).delivery_status == "delivered"


@pytest.mark.parametrize(
    "encode",
    [
        lambda body: {"body": json.dumps(body)},
        lambda body: {
            "body": base64.b64encode(json.dumps(body).encode()).decode(),
            "metadata": {"CF-Content-Type": "json"},
        },
    ],
)
def test_sign_in_mail_events_still_suppress(cloudflare, monkeypatch, encode):
    """Supabase's own emails are not in the outbox, but their bounces count."""
    db, _, _, settings = cloudflare
    bounce = event("bounced", "x", "Auth@example.test", id="1", bounce={"type": "hard"})
    fine = event("delivered", "y", "other@example.test", id="2")
    counts, acks, _ = deliver(db, monkeypatch, settings, bounce, fine, encode=encode)
    assert (counts.unmatched, len(acks)) == (2, 2)
    assert suppressed(db) == {"auth@example.test"}


def test_malformed_events_are_acknowledged_and_counted(cloudflare, monkeypatch):
    db, user, _, settings = cloudflare
    good = event("delivered", "x", user.email)
    bad = [
        "not json",
        {},
        [],
        {**good, "type": "other"},
        {**good, "metadata": {"eventTimestamp": "soon"}},
        {**good, "payload": {**good["payload"], "recipient": None}},
    ]
    counts, acks, retries = deliver(db, monkeypatch, settings, *bad)
    assert (counts.malformed, len(acks), retries) == (len(bad), len(bad), [])


def test_out_of_range_timestamp_does_not_abort_batch(monkeypatch):
    db = MagicMock()
    apply_event = MagicMock(return_value="matched")
    monkeypatch.setattr(events, "apply_cloudflare_event", apply_event)
    good = event("delivered", "example", "reader@example.test")
    bad = [
        {**good, "metadata": {"eventTimestamp": timestamp}}
        for timestamp in (
            "0001-01-01T00:00:00Z",
            "0001-01-01T00:00:00+01:00",
            "9999-12-31T23:59:59-01:00",
        )
    ]
    counts, acks, retries = deliver(db, monkeypatch, fake_settings(), *bad, good)
    assert (counts.malformed, counts.matched, counts.errors) == (3, 1, 0)
    assert acks == ["lease-0", "lease-1", "lease-2", "lease-3"]
    assert retries == []
    apply_event.assert_called_once()


def test_event_application_failure_keeps_processing_batch(monkeypatch):
    db = MagicMock()
    apply_event = MagicMock(side_effect=[RuntimeError("event failed"), "matched"])
    monkeypatch.setattr(events, "apply_cloudflare_event", apply_event)
    first = event("delivered", "example", "reader@example.test")
    second = event("delivered", "example-2", "reader@example.test", id="event-2")
    counts, acks, retries = deliver(db, monkeypatch, fake_settings(), first, second)
    assert (counts.errors, counts.matched, acks, retries) == (1, 1, ["lease-1"], ["lease-0"])
    db.rollback.assert_called_once()


def test_reports_workflow_collects_events_before_sending():
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/notifications-digest.yml"
    earlier_jobs, reports = workflow.read_text(encoding="utf-8").split("\n  reports-remind:\n")
    setup, collect = reports.split("      - name: Collect waiting email events\n")
    collect, remind = collect.split("      - name: Remind founder about overdue reports\n")
    token = "CLOUDFLARE_EMAIL_API_TOKEN:"
    assert token not in setup
    assert "if: ${{ vars.CLOUDFLARE_EMAIL_QUEUE_ID != '' }}" in collect
    assert "scripts.email_events --pull" in collect and token in collect
    assert "scripts.reports remind" in remind and token in remind
    assert "CLOUDFLARE_EMAIL_QUEUE_ID:" not in remind
    assert earlier_jobs.count("scripts.notification_worker") == earlier_jobs.count(token)


def test_event_cli_skips_blank_queue_without_opening_a_session(monkeypatch, capsys):
    settings = Settings(_env_file=None, cloudflare_email_queue_id=" ")
    monkeypatch.setattr(email_events, "get_settings", lambda: settings)
    make_engine = MagicMock()
    monkeypatch.setattr(email_events, "make_engine", make_engine)
    monkeypatch.setattr("sys.argv", ["email_events", "--pull"])
    email_events.main()
    make_engine.assert_not_called()
    assert capsys.readouterr().out == ""


def test_resend_receipts_never_touch_cloudflare_rows(cloudflare):
    db, user, fake, _ = cloudflare
    send(db, user, kind="instant_alert")
    payload = {
        "type": "email.failed",
        "data": {"email_id": fake.accepted[0][0], "to": [user.email]},
    }
    apply_event(db, "resend-1", payload, now=NOW)
    db.commit()
    assert row(db).status == "sent"


@pytest.mark.parametrize("failure", ["http", "crash"])
def test_queue_outage_does_not_stop_sending(cloudflare, monkeypatch, capsys, failure):
    db, user, fake, settings = cloudflare
    outbox.enqueue(
        db, to=user.email, kind="transactional", identity="due",
        payload={"to": [user.email], "subject": "s", "text": "t"}, now=NOW,
    )  # fmt: skip
    db.commit()

    def broken(url, **kwargs):
        if "/queues/" not in url:
            return fake(url, **kwargs)
        if failure == "http":
            raise httpx.ConnectError("private detail")
        raise RuntimeError("private detail")

    monkeypatch.setattr(events, "get_settings", lambda: settings)
    monkeypatch.setattr(notification_worker, "get_settings", lambda: settings)
    monkeypatch.setattr(events.httpx, "post", broken)
    monkeypatch.setattr(notification_worker, "make_engine", db.get_bind)
    monkeypatch.setattr(notification_worker, "send_company_alerts", lambda *a, **kw: {})
    monkeypatch.setattr(outbox, "utcnow", lambda: NOW)
    monkeypatch.setattr("sys.argv", ["notification_worker", "--company-alerts"])
    notification_worker.main()
    output = capsys.readouterr().out
    assert len(fake.calls) == 1
    assert "::warning::Email events" in output
    assert "private detail" not in output


def test_two_workers_do_not_double_send(cloudflare):
    db, user, fake, _ = cloudflare
    id_ = outbox.enqueue(
        db, to=user.email, kind="digest", identity="overlap",
        payload={"to": [user.email], "subject": "s", "text": "t"}, now=NOW,
        effects={outbox.READER_AGREED: True},
    ).id  # fmt: skip
    db.commit()

    def worker(_):
        with Session(db.get_bind()) as other:
            return outbox.attempt_delivery(other, id_, now=NOW)

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(worker, range(2)))
    assert len(fake.calls) == 1


def test_health_counts_each_provider(cloudflare, monkeypatch):
    db, user, fake, settings = cloudflare
    send(db, user, kind="instant_alert")
    deliver(db, monkeypatch, settings, event("delivered", fake.accepted[0][0], user.email))
    fake.failures = [{"lost": True}]
    send(db, user, kind="digest", identity="lost")
    settings.email_cloudflare_groups = ""
    health = provider_health(db, NOW)
    assert health["cloudflare"]["sent"] == health["cloudflare"]["delivered"] == 1
    assert health["cloudflare"]["uncertain"] == 1
    assert health["cloudflare"]["last_event_at"].startswith("2035-01-02T12:00")
    assert health["resend"]["sent"] == 0
    assert user.email not in json.dumps(health)


def test_outage_drill(delivery_db):  # noqa: F811
    db, *_ = delivery_db
    results = run_cloudflare_drill(db.get_bind())
    assert [r["sent"] for r in results] == [0, 10, 20]
    assert results[-1]["attempts"] == 30


def test_founder_test_email_is_a_dry_run_unless_asked(cloudflare, monkeypatch, capsys):
    db, user, fake, settings = cloudflare
    settings.email_cloudflare_groups = ""
    monkeypatch.setattr(send_test_email, "make_engine", db.get_bind)
    command = ["send_test_email", "--to", user.email, "--provider", "cloudflare"]
    monkeypatch.setattr("sys.argv", command)
    send_test_email.main()
    assert fake.calls == []
    monkeypatch.setattr("sys.argv", [*command, "--send"])
    send_test_email.main()
    assert len(fake.calls) == 1
    assert fake.calls[0]["html"]
    assert user.email not in capsys.readouterr().out
    assert fake_settings().email_cloudflare_groups == ""
