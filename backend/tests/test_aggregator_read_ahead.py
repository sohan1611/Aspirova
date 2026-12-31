"""An aggregator crawl reads companies ahead in batches, with unchanged results.

Looking up each listing's company on its own cost Unstop two to three round
trips a listing from GitHub's machines. Real local PostgreSQL only.
"""

import threading
import uuid
from collections import Counter

import pytest
from sqlalchemy import delete, event, func, select, text
from sqlalchemy.orm import Session

from core import models
from core.adapters import NormalizedListing, RawListing
from crawlers import runner
from pipeline import ingest
from pipeline.company_resolution import resolve_company


@pytest.fixture
def db_session(engine):
    connection = engine.connect()
    transaction = connection.begin()
    # The crawl's own sessions keep loaded rows after a commit.
    session = Session(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    yield session
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def source(db_session):
    row = models.Source(
        slug=uuid.uuid4().hex, adapter_key="unstop", type="aggregator", crawl_tier=1
    )
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture
def selects(db_session):
    """Tables read by every plain SELECT, in order."""
    tables = []

    def record(_conn, _cursor, statement, *_):
        if statement.startswith("SELECT") and "FOR UPDATE" not in statement:
            tables.append(statement.split("FROM ")[-1 if "count(*)" in statement else 1].split()[0])

    event.listen(db_session.bind, "before_cursor_execute", record)
    yield tables
    event.remove(db_session.bind, "before_cursor_execute", record)


def _crawl(session, source, items, before_parse=lambda item: None):
    """items: dicts with id, company, and optionally version, hint or fails."""

    class Adapter:
        def fetch(self):
            return [
                RawListing(
                    source_slug="unstop",
                    external_id=item["id"],
                    source_url=f"https://listings.example/{item['id']}",
                    # Postgres refuses this character, so the row fails when it is written.
                    content_hash=(
                        "\x00" if item.get("fails") else f"{item['id']}-{item.get('version', 1)}"
                    ),
                    raw_payload=item,
                )
                for item in items
            ]

        def parse(self, raw):
            item = raw.raw_payload
            before_parse(item)
            return NormalizedListing(
                source_slug="unstop",
                external_id=item["id"],
                source_url=raw.source_url,
                title=f"Design Challenge {item['id']}",
                company_name=item["company"],
                company_logo_url=item.get("hint"),
                category="competition",
                description_raw="Same text",
                apply_url=raw.source_url,
            )

        def health(self):
            return "ok"

    return runner.crawl_aggregator(session, source, Adapter)


def _names(count):
    return [f"Organiser {uuid.uuid4().hex}" for _ in range(count)]


def test_known_companies_are_read_once_per_batch(db_session, source, selects):
    names = _names(20)
    items = [{"id": f"item-{n}", "company": names[n % 20]} for n in range(60)]
    assert _crawl(db_session, source, items)["new_opps"] == 60
    db_session.expunge_all()
    source = db_session.get(models.Source, source.id)

    selects.clear()
    result = _crawl(db_session, source, [item | {"version": 2} for item in items])

    assert (result["listings_found"], result["errors"], result["new_opps"]) == (60, 0, 0)
    counts = Counter(selects)
    # Three batches of 25. All 20 companies are in the first one.
    assert counts["companies"] <= 3
    assert counts["opportunity_sources"] == 1
    assert counts["opportunities"] <= 4  # one read-ahead, the rest after the last batch


def test_companies_over_the_size_limit_are_read_on_their_own(db_session, source, monkeypatch):
    big, medium, small = _names(3)
    items = [{"id": f"big-{n}", "company": big} for n in range(5)]
    items += [{"id": f"medium-{n}", "company": medium} for n in range(3)]
    items += [{"id": f"small-{n}", "company": small} for n in range(2)]
    _crawl(db_session, source, items)
    monkeypatch.setattr(ingest, "PRELOAD_MAX_LISTINGS", 4)
    loaded = []
    original = ingest._load_company_states

    def load(session, company_ids, raws):
        loaded.append(len(company_ids))
        states = original(session, company_ids, raws)
        loaded.append(sorted(len(state.opportunities_by_id) for state in states.values()))
        return states

    monkeypatch.setattr(ingest, "_load_company_states", load)
    result = _crawl(db_session, source, [item | {"version": 2} for item in items])
    assert result["errors"] == 0
    # Only medium is read ahead: big is over the limit, small no longer fits.
    assert loaded == [1, [3], 1, [5], 1, [2]]


def test_a_logo_saved_during_the_crawl_is_kept(db_session, source):
    name = _names(1)[0]
    items = [{"id": f"item-{n}", "company": name, "hint": "https://x.test/1.png"} for n in range(3)]
    _crawl(db_session, source, items)
    company = db_session.scalar(select(models.Company).where(models.Company.name == name))
    company_id = company.id

    def logo_worker(item):
        if item["id"] == "item-2":
            # Another connection's write: this session's objects don't see it.
            db_session.connection().execute(
                text(
                    "UPDATE companies SET logo_url = 'https://logos.test/a.png',"
                    " logo_status = 'found' WHERE id = :id"
                ),
                {"id": company_id},
            )

    changed = [item | {"version": 2} for item in items]
    changed[2]["hint"] = "https://x.test/2.png"
    assert _crawl(db_session, source, changed, logo_worker)["errors"] == 0

    db_session.expire_all()
    assert company.logo_url == "https://logos.test/a.png"
    assert company.logo_status == "found"
    assert company.logo_hint_url == "https://x.test/1.png"


def test_companies_sharing_a_name_are_not_read_ahead(db_session, source):
    name = _names(1)[0]
    items = [{"id": "item-0", "company": name}, {"id": "item-1", "company": _names(1)[0]}]
    _crawl(db_session, source, items)
    first = db_session.scalar(select(models.Company).where(models.Company.name == name))
    twin = models.Company(slug=uuid.uuid4().hex, name=name, name_normalized=first.name_normalized)
    db_session.add(twin)
    db_session.commit()

    known, states = {}, {}
    raws = ingest.load_source_raw_listings(db_session, source.id)
    ingest.preload_companies(db_session, list(raws.values()), raws, known, states)
    assert first.name_normalized not in known
    assert len(known) == len(states) == 1


def test_a_failed_batch_forgets_the_companies_it_created(db_session, source):
    known, created = _names(2)
    _crawl(db_session, source, [{"id": "item-0", "company": known}])
    items = [
        {"id": "item-0", "company": known, "version": 2, "hint": "https://x.test/new.png"},
        {"id": "item-1", "company": created, "fails": True},
        {"id": "item-2", "company": created},
        {"id": "item-3", "company": known},
    ]
    result = _crawl(db_session, source, items)
    assert (result["errors"], result["new_opps"]) == (1, 2)
    companies = db_session.execute(
        select(models.Company.name, func.count(models.Opportunity.id))
        .join(models.Opportunity, models.Opportunity.company_id == models.Company.id)
        .where(models.Company.name.in_([known, created]))
        .group_by(models.Company.name)
    ).all()
    assert dict(companies) == {known: 2, created: 1}
    # What the undone batch wrote was written again.
    db_session.expire_all()
    company = db_session.scalar(select(models.Company).where(models.Company.name == known))
    assert company.logo_hint_url == "https://x.test/new.png"
    links = db_session.scalars(
        select(models.OpportunitySource).where(models.OpportunitySource.source_id == source.id)
    ).all()
    assert len(links) == len({link.opportunity_id for link in links}) == 3


def test_an_edit_by_another_worker_is_seen_in_the_next_batch(db_session, source):
    """Listings read the company's domain and job board to judge their apply links."""
    name = _names(1)[0]
    items = [{"id": f"item-{n:02}", "company": name} for n in range(30)]
    _crawl(db_session, source, items)
    seen = []
    original = runner.resolve_company

    def resolve(*args, **kwargs):
        company = original(*args, **kwargs)
        seen.append(company.ats_board_id)
        return company

    def board_worker(item):
        if item["id"] == "item-10":
            db_session.connection().execute(
                text("UPDATE companies SET ats_board_id = 'moved' WHERE name = :name"),
                {"name": name},
            )

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runner, "resolve_company", resolve)
        changed = [item | {"version": 2} for item in items]
        # Not linked to the company yet, so the read-ahead can't find it for them.
        changed += [{"id": f"new-{n:02}", "company": name} for n in range(25)]
        _crawl(db_session, source, changed, board_worker)
    assert len(seen) == 55
    assert set(seen[25:]) == {"moved"}


def test_new_listings_see_an_edit_by_another_worker(db_session, source):
    name = _names(1)[0]
    _crawl(db_session, source, [{"id": f"item-{n:02}", "company": name} for n in range(25)])
    seen = []
    original = runner.resolve_company

    def resolve(*args, **kwargs):
        company = original(*args, **kwargs)
        seen.append((company, company.ats_board_id))  # kept, so not read afresh by chance
        return company

    def board_worker(item):
        if item["id"] == "new-10":
            db_session.connection().execute(
                text("UPDATE companies SET ats_board_id = 'moved' WHERE name = :name"),
                {"name": name},
            )

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runner, "resolve_company", resolve)
        items = [{"id": f"new-{n:02}", "company": name} for n in range(30)]
        assert _crawl(db_session, source, items, board_worker)["new_opps"] == 30
    assert [board for _, board in seen[25:]] == ["moved"] * 5


@pytest.fixture
def two_workers(engine):
    """A committed source, for tests where a second connection writes too."""
    names = []
    with Session(engine, expire_on_commit=False) as session:
        source = models.Source(
            slug=uuid.uuid4().hex, adapter_key="unstop", type="aggregator", crawl_tier=1
        )
        session.add(source)
        session.commit()
    try:
        yield source, names
    finally:
        with Session(engine) as session:
            companies = select(models.Company.id).where(models.Company.name.in_(names))
            listings = select(models.Opportunity.id).where(
                models.Opportunity.company_id.in_(companies)
            )
            for model in (models.OpportunityTag, models.OpportunitySource):
                session.execute(delete(model).where(model.opportunity_id.in_(listings)))
            for model in (models.RawListing, models.CrawlRun, models.SourceState):
                session.execute(delete(model).where(model.source_id == source.id))
            session.execute(
                delete(models.Opportunity).where(models.Opportunity.company_id.in_(companies))
            )
            session.execute(delete(models.Company).where(models.Company.name.in_(names)))
            session.execute(delete(models.Source).where(models.Source.id == source.id))
            session.commit()


@pytest.mark.parametrize("still_open", [False, True], ids=["already saved", "still saving"])
def test_a_board_worker_creates_the_same_company_at_the_same_time(engine, two_workers, still_open):
    source, names = two_workers
    names += _names(2)
    known, contested = names
    with Session(engine, expire_on_commit=False) as session:
        _crawl(session, source, [{"id": "item-0", "company": known}])

    other = Session(engine)
    created = []
    saver = threading.Timer(0.5, other.commit)

    def board_worker(_conn, _cursor, statement, *_):
        # Our crawl looked the company up, found nothing, and is about to add it.
        if statement.startswith("INSERT INTO companies") and not created:
            created.append(None)
            created[0] = resolve_company(other, contested).id
            if still_open:
                saver.start()  # our insert waits for this commit
            else:
                other.commit()

    event.listen(engine, "before_cursor_execute", board_worker)
    try:
        with Session(engine, expire_on_commit=False) as session:
            result = _crawl(
                session,
                source,
                [
                    {"id": "item-0", "company": known, "version": 2},
                    {"id": "item-1", "company": contested},
                    {"id": "item-2", "company": known},
                    {"id": "item-3", "company": contested},
                ],
            )
    finally:
        event.remove(engine, "before_cursor_execute", board_worker)
        if still_open and created:
            saver.join()
        other.close()

    assert (result["errors"], result["new_opps"]) == (0, 3)
    with Session(engine) as session:
        companies = session.scalars(
            select(models.Company).where(models.Company.name == contested)
        ).all()
        assert [company.id for company in companies] == created
        listings = session.scalars(
            select(models.Opportunity).where(models.Opportunity.company_id == created[0])
        ).all()
        assert len(listings) == 2
        links = session.scalars(
            select(models.OpportunitySource.opportunity_id).where(
                models.OpportunitySource.source_id == source.id
            )
        ).all()
        assert len(links) == len(set(links)) == 4


def test_a_link_added_after_the_read_ahead_is_not_added_twice(engine, two_workers):
    source, names = two_workers
    names += _names(1)
    items = [{"id": f"item-{n}", "company": names[0]} for n in range(3)]
    with Session(engine, expire_on_commit=False) as session:
        _crawl(session, source, items)
    with Session(engine) as session:
        session.execute(
            delete(models.OpportunitySource).where(models.OpportunitySource.source_id == source.id)
        )
        session.commit()

    def other_worker(item):
        if item["id"] == "item-2":  # item-0 read all three listings' links ahead
            with Session(engine) as other:
                raw = other.scalar(
                    select(models.RawListing).where(
                        models.RawListing.source_id == source.id,
                        models.RawListing.external_id == "item-2",
                    )
                )
                other.add(
                    models.OpportunitySource(
                        opportunity_id=raw.opportunity_id,
                        source_id=source.id,
                        source_url=raw.source_url,
                        raw_listing_id=raw.id,
                        is_primary=False,
                    )
                )
                other.commit()

    changed = [item | {"version": 2} for item in items]
    with Session(engine, expire_on_commit=False) as session:
        assert _crawl(session, source, changed, other_worker)["errors"] == 0
    with Session(engine) as session:
        links = session.scalars(
            select(models.OpportunitySource.opportunity_id).where(
                models.OpportunitySource.source_id == source.id
            )
        ).all()
        assert len(links) == len(set(links)) == 3
