from datetime import UTC, datetime, timedelta

import pytest

from core import models
from core.adapters import NormalizedListing
from core.posting_dates import posting_date_fields, sanitize_posting_date
from pipeline.ingest import _stamp_posting_date
from scripts.backfill_posted_at_kind import classify_row

NOW = datetime(2026, 12, 4, tzinfo=UTC)


@pytest.mark.parametrize("raw", ["2026-12-05T00:00:01Z", "1999-12-31T23:59:59Z", "bad date"])
def test_ingestion_rejects_invalid_source_date_and_keeps_original_value(raw):
    fields = posting_date_fields("greenhouse", raw)
    dated, meta = sanitize_posting_date(
        fields["posted_at"], fields["source_posted_at"], {"keep": True}, now=NOW
    )
    assert dated is None
    assert meta == {"keep": True, "raw_posted_at": raw}


@pytest.mark.parametrize("value", [datetime(2000, 1, 1, tzinfo=UTC), NOW + timedelta(days=1)])
def test_ingestion_accepts_inclusive_date_bounds(value):
    assert sanitize_posting_date(value, value.isoformat(), None, now=NOW) == (value, None)


def test_unchanged_greenhouse_payload_can_promote_a_date_and_a_restamp_cannot_demote_it():
    row = models.Opportunity(primary_source="greenhouse", posted_at=NOW, posted_at_kind="updated")
    first_published = NOW - timedelta(days=90)
    published = NormalizedListing(
        source_slug="greenhouse",
        external_id="test",
        source_url="https://example.org/job",
        title="Engineering Intern",
        company_name="Acme",
        description_raw="Example",
        apply_url="https://example.org/job",
        posted_at=first_published,
        posted_at_kind="published",
    )
    _stamp_posting_date(row, "greenhouse", published, None, refresh=False)
    assert (row.posted_at, row.posted_at_kind) == (first_published, "published")

    fallback = published.model_copy(update={"posted_at": NOW, "posted_at_kind": "updated"})
    _stamp_posting_date(row, "greenhouse", fallback, None, refresh=True)
    assert (row.posted_at, row.posted_at_kind) == (first_published, "published")

    rejected = published.model_copy(update={"posted_at": None})
    _stamp_posting_date(row, "greenhouse", rejected, {"raw_posted_at": "invalid"}, refresh=True)
    assert (row.posted_at, row.posted_at_kind) == (None, None)
    assert row.meta == {"raw_posted_at": "invalid"}


@pytest.mark.parametrize(
    ("source", "kind"),
    [("greenhouse", "updated"), ("ashby", "published"), ("workday", "unknown")],
)
def test_backfill_classification_is_idempotent(source, kind):
    assert classify_row(source, NOW, None, None, now=NOW) == {"posted_at_kind": kind}
    assert classify_row(source, NOW, kind, None, now=NOW) == {}
    assert classify_row(source, None, None, None, now=NOW) == {}


def test_backfill_does_not_demote_greenhouse_and_moves_bad_dates_to_meta():
    assert classify_row("greenhouse", NOW, "published", None, now=NOW) == {}
    for raw in (NOW + timedelta(days=2), datetime(1999, 1, 1, tzinfo=UTC)):
        assert classify_row("greenhouse", raw, "published", {"keep": True}, now=NOW) == {
            "posted_at": None,
            "posted_at_kind": None,
            "meta": {"keep": True, "raw_posted_at": raw.isoformat()},
        }
