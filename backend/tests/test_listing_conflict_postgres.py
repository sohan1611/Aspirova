"""The trigger's conflict flag must agree with core.listing_quality.findings."""

import uuid

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from core import models
from core.listing_quality import CONFLICT_CODES, OVERRIDE_KEY, findings
from core.opportunity_filters import exclude_listing_conflicts


def _issue(code: str, severity: str = "conflict") -> dict:
    return {"code": code, "severity": severity, "evidence": "Listing evidence"}


def _decision(state: str, finding: dict) -> dict:
    return {"state": state, "reason": "Checked", "finding": finding}


PAST, SENIOR, PAY = (
    _issue("past_year_title"),
    _issue("seniority_conflict"),
    _issue("pay_conflict", "review"),
)
CASES = [
    ([], None),
    ([PAY], None),
    ([PAST], None),
    ([PAST], {"tags": ["python"]}),
    ([PAST], {OVERRIDE_KEY: "not an object"}),
    ([PAST], {OVERRIDE_KEY: {"past_year_title": _decision("clear", PAST)}}),
    ([PAST, SENIOR], {OVERRIDE_KEY: {"past_year_title": _decision("clear", PAST)}}),
    ([], {OVERRIDE_KEY: {"seniority_conflict": _decision("confirmed", SENIOR)}}),
    ([], {OVERRIDE_KEY: {"past_year_title": _decision("confirmed", _issue("x", "review"))}}),
    *[([_issue(code)], None) for code in CONFLICT_CODES],
]


@pytest.mark.parametrize("issues,meta", CASES)
def test_conflict_flag_matches_python(engine, issues, meta) -> None:
    quality = {"v": 1, "issues": issues, "experience": {}, "experienced_role": None}
    row = models.Opportunity
    with engine.connect() as connection, connection.begin() as transaction:
        session = Session(bind=connection)
        slug = f"conflict-flag-{uuid.uuid4().hex}"
        session.add(row(slug=slug, title="Developer", apply_url="https://example.com/apply"))
        session.flush()
        read = select(row.listing_conflict).where(row.slug == slug)
        assert session.scalar(read) is False
        session.execute(
            update(row).where(row.slug == slug).values(listing_quality=quality, meta=meta)
        )
        expected = bool(findings(quality, meta, severity="conflict"))
        assert session.scalar(read) is expected
        visible = session.scalar(
            select(row.id).where(row.slug == slug, exclude_listing_conflicts())
        )
        assert (visible is None) is expected
        session.close()
        transaction.rollback()
