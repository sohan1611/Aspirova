"""Similar ranking against diverse candidates, without a database."""

from datetime import UTC, datetime, timedelta

from core.listing_quality import derive_listing_quality
from core.similar_opportunities import rank_similar
from tests.test_listing_quality_unit import DATABRICKS, listing

NOW = datetime(2026, 12, 23, tzinfo=UTC)


def test_old_micropyramid_role_does_not_suggest_unrelated_internships():
    target = listing("Free Internship 2021", skills=["Django", "React"])
    seeds = [
        listing("Executive Referral Requisition Internship", id=2),
        listing("Talent Acquisition Internship", id=3, company_id=2),
        listing("Customer Success Associate Internship", id=4, company_id=3),
        listing("Backend Developer Intern", id=5, skills=["Django", "React"], company_id=4),
        listing("Backend Developer Intern", id=6, skills=["Django"], company_id=4),
        listing("Frontend Developer Intern", id=7, skills=["React"], company_id=5),
        listing("Software Engineer Intern 2021", id=8, skills=["Django", "React"], company_id=6),
        listing("Director, Engineering", id=9, category="job", skills=["Django"]),
        listing("Machine Learning Intern", id=10, skills=["Python"]),
        listing("Hardware Engineering Intern", id=11, location="Mumbai"),
        listing("Graphic Design Internship", id=12, skills=["Figma"]),
        listing(
            "Web Developer Intern",
            id=13,
            skills=["Django"],
            company_id=8,
            location="Delhi",
            last_seen_at=NOW - timedelta(hours=30),
        ),
        listing("Software Developer", id=14, category="job", skills=["Django"]),
        listing("Marketing Intern", id=15, skills=["Excel"]),
    ]
    results = rank_similar(target, seeds, now=NOW, limit=12)
    assert [row.id for row, _ in results] == [5, 7, 13]
    assert not any(fallback for _, fallback in results)


def test_databricks_manager_similar_respects_role_and_level():
    target = listing(
        "Manager, Technical Solutions Spark",
        category="job",
        description_raw=DATABRICKS,
        skills=["Apache Spark", "Databricks"],
    )
    sales = listing("Director, Enterprise Sales", id=2, category="job")
    junior = listing("Graduate Data Engineer", id=3, category="job", skills=["Apache Spark"])
    manager = listing(
        "Manager, Data Engineering",
        id=4,
        category="job",
        company_id=2,
        skills=["Apache Spark"],
        description_raw="Minimum 5 years of experience.",
    )
    assert rank_similar(target, [sales, junior, manager], now=NOW, limit=6) == [(manager, False)]


def test_hiring_team_name_is_not_the_role():
    target = listing(
        "Area Manager Intern - Summer 2027 (Texas), University Recruiting", skills=[], company_id=1
    )
    same = listing(
        "Area Manager Intern - Summer 2027 (Ohio), University Recruiting",
        id=2,
        skills=[],
        company_id=1,
    )
    recruiter = listing("Talent Acquisition Intern", id=3, skills=[], company_id=2)
    assert rank_similar(target, [recruiter, same], now=NOW, limit=5) == [(same, False)]


def test_campus_conflict_is_excluded_and_broader_match_is_marked():
    target = listing("IIT Delhi - Software Engineering Intern, 2027 Intern India", skills=["React"])
    bits = listing(
        "BITS Pilani - Software Engineering Intern, 2027 Intern India",
        id=2,
        skills=["React"],
    )
    tight = listing("Frontend Developer Intern", id=3, skills=["React"], company_id=2)
    broad = listing("Backend Developer Intern", id=4, skills=["Rust"], company_id=3)
    reviewed = listing("Software Intern 2021", id=5, skills=["React"], company_id=4)
    for row in [reviewed, broad]:
        row.listing_quality = derive_listing_quality(row)
    assert rank_similar(target, [bits, tight, broad, reviewed], now=NOW, limit=6) == [
        (tight, False),
        (broad, True),
    ]


def test_similar_query_uses_four_bounded_candidate_pools():
    from sqlalchemy.dialects import postgresql

    from api.opportunity import SIMILAR_POOL_SIZE, get_similar_opportunities

    class Capture:
        target = listing("Backend Developer Intern", skills=["Django"])

        def __init__(self):
            self.statements = []

        def scalar(self, statement):
            self.statements.append(statement)
            return self.target

        def scalars(self, statement):
            self.statements.append(statement)
            return self

        def all(self):
            return []

    db = Capture()
    assert get_similar_opportunities("backend-developer", 6, db) == []
    assert len(db.statements) == 2
    compiled = db.statements[1].compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert sql.count(" LIMIT ") == 4
    assert sum(value == SIMILAR_POOL_SIZE for value in compiled.params.values()) == 4
    assert "skills ?|" in sql
    assert "to_tsvector(" in sql
    assert "search_tsv" not in sql
    assert "listing_quality" in sql
