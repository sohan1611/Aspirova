"""Work order A's captured listing inputs and evidence-only exceptions."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from core.eligibility_facts import extract_eligibility_facts, student_requirement_conflict
from core.listing_quality import OVERRIDE_KEY, derive_listing_quality, experience_evidence, findings
from core.role_level import classify_role_level

POSTED = datetime(2026, 12, 20, tzinfo=UTC)
FIRST_SEEN = datetime(2026, 9, 22, tzinfo=UTC)
DATABRICKS = (
    "The Manager (Data & AI) for Technical Solutions Engineering will be responsible for "
    "leading and growing a regional team of Data & AI technical experts in India"
)


def listing(title, **kwargs):
    defaults = {
        "title": title,
        "slug": title.lower(),
        "id": 1,
        "company_id": 1,
        "category": "internship",
        "description_raw": "",
        "meta": None,
        "posted_at": POSTED,
        "posted_at_kind": "published",
        "first_seen_at": FIRST_SEEN,
        "last_seen_at": POSTED,
        "deadline": None,
        "apply_url": "https://example.org/careers/1",
        "destination_facts": None,
        "country": "IN",
        "location": "Bengaluru",
        "is_remote": False,
        "skills": [],
        "eligibility_facts": None,
        "listing_quality": None,
        "primary_source": "himalayas",
    }
    return SimpleNamespace(**(defaults | kwargs))


def test_micropyramid_is_an_old_cycle():
    row = listing(
        "Free Internship 2021",
        description_raw="We are offering three months free online internship.",
    )
    assert findings(derive_listing_quality(row), None) == [
        {"code": "past_year_title", "severity": "conflict", "evidence": "Internship 2021"}
    ]


def test_samsung_role_in_description_conflicts_with_internship():
    row = listing(
        "DRAM Security Internship",
        primary_source="unstop",
        meta={"timing": "full_time", "subtype": "internships"},
        description_raw=(
            "Samsung is hiring for the role of DRAM Senior Security Architect! "
            "Responsibilities of the Candidate - Define and drive end-to-end security "
            "architecture for next-generation CXL memory devices"
        ),
    )
    quality = derive_listing_quality(row)
    assert findings(quality, row.meta) == [
        {
            "code": "seniority_conflict",
            "severity": "conflict",
            "evidence": "DRAM Senior Security Architect",
        }
    ]
    assert (
        classify_role_level(row.title, row.category, row.meta, quality=quality)["level"]
        == "experienced"
    )


def test_databricks_experience_requires_description_evidence():
    row = listing("Manager, Technical Solutions Spark", category="job", description_raw=DATABRICKS)
    assert classify_role_level(row.title, row.category)["level"] == "unknown"
    level = classify_role_level(row.title, row.category, quality=derive_listing_quality(row))
    assert level == {
        "level": "experienced",
        "source": "description",
        "evidence": "leading and growing a regional team",
    }


@pytest.mark.parametrize("campus", ["IIT Delhi", "BITS Pilani"])
def test_atlassian_campus_is_a_named_restriction(campus):
    title = f"{campus} - Software Engineering Intern, 2027 Intern India"
    fact = extract_eligibility_facts(title, "", {})["campuses"]
    assert fact["value"] == [campus]
    assert fact["source"] == "title"
    assert fact["evidence"] in title
    assert student_requirement_conflict({"campuses": fact}, campus=campus) is None


@pytest.mark.parametrize(
    "title, category, description, deadline",
    [
        ("Internship 2026-27", "internship", "", None),
        ("Internship 2026–2027", "internship", "", None),
        ("Internship 2025/2026", "internship", "", None),
        ("Summer Internship 2027", "internship", "", None),
        ("Summer Internship 2026", "internship", "", None),
        ("Winter 2025 Internship", "internship", "", None),
        ("Software intern (Class of 2028)", "internship", "", None),
        ("Internship for Class of 2021", "internship", "", None),
        ("Experienced analyst, 2021 batch", "job", "", None),
        ("SQL Server 2019 Internship", "internship", "", None),
        ("Office 2021 Internship", "internship", "", None),
        ("ISO 2021 Internship", "internship", "", None),
        ("IEC 2021 Internship", "internship", "", None),
        ("IEEE 2021 Internship", "internship", "", None),
        ("Studio 2021 - Software Engineering Intern", "internship", "", None),
        ("2021 Labs - Engineering Internship", "internship", "", None),
        ("Summer Internship for 2021 Technologies", "internship", "", None),
        ("Hackathon 2021 batch", "hackathon", "", datetime(2027, 1, 2, tzinfo=UTC)),
        ("Hiring 2021 Challenge", "competition", "", datetime(2027, 1, 2, tzinfo=UTC)),
        ("Software Intern", "internship", "You will work with senior engineers.", None),
        ("Software Intern", "internship", "You will report to the Director.", None),
        ("Software Intern", "internship", "You will be mentored by senior staff.", None),
        ("Software Intern", "internship", "You will be working with senior staff.", None),
        ("Software Intern", "internship", "We are seeking a senior university student.", None),
        (
            "Engineering Intern",
            "internship",
            "We are seeking an intern to work with senior engineers.",
            None,
        ),
        ("Management Trainee", "job", "Help manage team projects.", None),
        ("Staff Accountant Internship", "internship", "We are hiring a Staff Accountant.", None),
        ("Technical Lead Intern", "internship", "", None),
        ("Assistant Manager", "job", "", None),
        ("Executive Associate", "job", "", None),
        ("Architect Intern", "internship", "Minimum 3 years of experience.", None),
        ("Graduate Programme 2027", "job", "", None),
    ],
)
def test_valid_exceptions_remain_in_discovery(title, category, description, deadline):
    row = listing(title, category=category, description_raw=description, deadline=deadline)
    assert not findings(derive_listing_quality(row), None, severity="conflict")


@pytest.mark.parametrize(
    "description, expected",
    [
        ("You need 5+ years of experience.", {"value": 5, "evidence": "5+ years of experience"}),
        ("Minimum 3 years.", {"value": 3, "evidence": "Minimum 3 years"}),
        ("5+ years of experience preferred.", None),
        ("Our team has 5+ years of experience.", None),
        ("Up to 2 years of experience.", None),
        ("A minimum of 3 years or equivalent experience.", None),
    ],
)
def test_minimum_experience_is_a_requirement(description, expected):
    assert experience_evidence(description).get("minimum_years") == expected


@pytest.mark.parametrize(
    "title, description",
    [
        ("Software Intern", "Our office is at IIT Delhi."),
        ("Software Intern", "We work with BITS Pilani on research."),
        ("Software Intern", "Graduates from IITs preferred."),
        ("IIT Delhi Office - Software Intern", ""),
        ("Software Intern", "Meet students at IIT Delhi."),
    ],
)
def test_incidental_campus_does_not_restrict_eligibility(title, description):
    assert "campuses" not in extract_eligibility_facts(title, description, {})


def test_explicit_campus_sentence_supports_alternatives():
    facts = extract_eligibility_facts(
        "Software Intern", "Only for students of IIT Delhi or BITS Pilani.", {}
    )
    assert facts["campuses"]["value"] == ["IIT Delhi", "BITS Pilani"]
    assert (
        student_requirement_conflict(facts, campus="Indian Institute of Technology Delhi") is None
    )
    assert student_requirement_conflict(facts, campus="IIT Bombay") == "campuses"


@pytest.mark.parametrize(
    "key, stated, allowed, mismatch, unknown",
    [
        ("grad_years", [2027], {"grad_year": 2027}, {"grad_year": 2028}, {"campus": "IIT Delhi"}),
        (
            "stages",
            ["undergraduate"],
            {"stage": "undergraduate"},
            {"stage": "doctoral"},
            {"grad_year": 2027},
        ),
        (
            "degree_levels",
            ["master"],
            {"degree": "master"},
            {"degree": "bachelor"},
            {"stage": "postgraduate"},
        ),
        (
            "campuses",
            ["IIT Delhi", "BITS Pilani"],
            {"campus": "bits pilani"},
            {"campus": "IIT Kanpur"},
            {"grad_year": 2027},
        ),
        (
            "remote_regions",
            ["IN", "EMEA"],
            {"country": "GB"},
            {"country": "US"},
            {"campus": "IIT Delhi"},
        ),
        (
            "work_authorization",
            ["US"],
            {"authorization": ["US", "IN"]},
            {"authorization": ["IN"]},
            {"country": "IN"},
        ),
    ],
)
@pytest.mark.parametrize(
    "case", ["matches", "contradicts", "reader_unknown", "listing_unknown", "listing_empty"]
)
def test_student_profiles_keep_unknown_and_exclude_explicit_conflicts(
    key, stated, allowed, mismatch, unknown, case
):
    facts = {key: {"value": stated}}
    if case == "matches":
        profile = allowed
    elif case == "reader_unknown":
        profile = unknown
    else:
        profile = mismatch
    if case == "listing_unknown":
        facts = {}
    if case == "listing_empty":
        facts = {key: {"value": []}}
    assert student_requirement_conflict(facts, **profile) == (
        key if case == "contradicts" else None
    )


@pytest.mark.parametrize(
    "title, category, description, evidence",
    [
        (
            "Winter Coding Contest",
            "job",
            "Register for the Winter Coding Contest.",
            "Register for the Winter Coding Contest",
        ),
        (
            "Engineering Intern",
            "job",
            "This is a full-time internship.",
            "This is a full-time internship",
        ),
        (
            "Software Engineer",
            "internship",
            "This is a permanent full-time role.",
            "This is a permanent full-time role",
        ),
    ],
)
def test_category_conflicts_need_explicit_evidence(title, category, description, evidence):
    row = listing(title, category=category, description_raw=description)
    assert findings(derive_listing_quality(row), None, severity="conflict") == [
        {"code": "category_conflict", "severity": "conflict", "evidence": evidence},
    ]


def test_review_rules_keep_listing_visible():
    row = listing(
        "Software Engineer",
        category="job",
        description_raw="Salary: USD 2,000",
        deadline=datetime(2026, 12, 19, tzinfo=UTC),
        apply_url="https://forms.gle/example",
        meta={"compensation": {"currency": "INR", "min": 12000, "max": 15000}},
    )
    assert findings(derive_listing_quality(row), None) == [
        {"code": "pay_conflict", "severity": "review", "evidence": "USD 2,000"},
        {"code": "date_conflict", "severity": "review", "evidence": row.deadline.isoformat()},
        {"code": "suspicious_destination", "severity": "review", "evidence": "forms.gle"},
    ]


@pytest.mark.parametrize("category", ["internship", "competition"])
def test_clear_override_survives_source_metadata_refresh(category):
    from pipeline.ingest import _listing_meta
    from scripts.review_listings import set_decision

    row = listing("Summer Internship 2021", category=category)
    assert set_decision(row, "past_year_title", "Verified the current edition", confirm=False)
    review = row.meta[OVERRIDE_KEY]
    normalized = SimpleNamespace(
        title=row.title,
        category=row.category,
        description_raw=row.description_raw,
        meta={OVERRIDE_KEY: {"past_year_title": {"state": "confirmed"}}},
    )
    row.meta = _listing_meta(normalized, row.country, row.meta)
    assert row.meta[OVERRIDE_KEY] == review
    assert not findings(derive_listing_quality(row), row.meta, severity="conflict")
