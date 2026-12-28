"""Anyone can post on a job board we read, so no text may stall the crawl.

Each text below once took minutes, or never finished. The limit is generous for
a slow test machine; the parsers need well under a second."""

import time

import pytest

from core.eligibility_facts import (
    campus_restriction,
    extract_eligibility_facts,
    graduation_batches,
)
from core.listing_quality import experience_evidence, validate_listing
from core.scan_text import SCAN_LIMIT, scan_text
from crawlers.common import extract_text
from pipeline.competition_signals import merge_competition_signals
from pipeline.role_signals import has_foreign_currency_amount, role_signals
from pipeline.skills import extract_opportunity_skills

PARSERS = {
    "eligibility": lambda text: extract_eligibility_facts(text[:300], text, {}),
    "campus": lambda text: campus_restriction(text[:300], text),
    "batches": graduation_batches,
    "experience": experience_evidence,
    "quality": lambda text: validate_listing(
        text[:300], "job", text, {}, None, None, None, "https://jobs.example/1"
    ),
    "pay": lambda text: role_signals(text[:300], text, "internship", "IN"),
    "currency": has_foreign_currency_amount,
    "skills": lambda text: extract_opportunity_skills(text[:300], text),
    "html": extract_text,
}
TEXTS = {
    "blanks": " ",
    "hard blanks": "\u00a0",
    "blank lines": "\n ",
    "label and blanks": "graduation" + " " * 5000,
    "degrees": "bachelor or ",
    "degrees with articles": "master's degree and an ",
    "years": "2027, ",
    "year pairs": "2026 and 2027 ",
    "countries": "India, ",
    "authorization": "India authorized to work in ",
    "amounts": "$5 ",
    "brackets and an amount": "(((( $5 ",
    "excel": "excel at ",
    "open brackets": "<",
    "open tags": "<p ",
    "open scripts": "<script>",
    "nested items": "<li>",
    "nested blocks": "<div>",
}


@pytest.mark.parametrize("name", PARSERS)
def test_hostile_text_is_read_quickly(name):
    slow = {}
    for label, unit in TEXTS.items():
        text = (unit * (SCAN_LIMIT // len(unit) + 1))[: SCAN_LIMIT - 1] + "!"
        started = time.perf_counter()
        PARSERS[name](text)
        if (taken := time.perf_counter() - started) > 5:
            slow[label] = round(taken, 1)
    assert not slow


def test_scan_text_keeps_ordinary_text_and_shortens_the_rest():
    text = "Requirements:\n\n - B.Tech,  2027 batch\r\n"
    assert scan_text(text) == text
    assert scan_text("a" + " " * 9 + "b" + " \n" * 9 + "c") == "a   b\n\nc"
    assert len(scan_text("ab" * SCAN_LIMIT)) == SCAN_LIMIT
    assert scan_text(None) == ""


@pytest.mark.parametrize("cash", ["1e999999999", "1e-999999999", "9" * 5000])
def test_prize_with_an_absurd_number_is_ignored(cash):
    meta = {"prizes": [{"cash": cash, "currency": "fa-rupee", "rank": "Winner"}]}
    assert "prize_inr" not in merge_competition_signals(meta, "hackathon")


def test_long_degree_list_still_gives_every_stage():
    facts = extract_eligibility_facts(
        "Intern", "Open to bachelor's, master's degree and PhD students", {}
    )
    assert facts["stages"]["value"] == ["doctoral", "postgraduate", "undergraduate"]
