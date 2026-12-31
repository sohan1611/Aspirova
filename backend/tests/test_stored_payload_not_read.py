"""A crawl replaces stored raw payloads but must never read them back.

Loading them for all of Unstop passed the 20-second query limit; reading them
one listing at a time would cost a round trip each. Real local PostgreSQL only.
"""

import uuid

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from core import models
from core.adapters import NormalizedListing, RawListing
from crawlers import runner
from pipeline.ingest import load_source_raw_listings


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
def payload_reads(db_session):
    reads = []

    def record(_conn, _cursor, statement, *_):
        before_from = statement.upper().split("FROM RAW_LISTINGS")[0]
        if statement.lstrip().upper().startswith("SELECT") and "RAW_PAYLOAD" in before_from:
            reads.append(statement)

    event.listen(db_session.bind, "before_cursor_execute", record)
    yield reads
    event.remove(db_session.bind, "before_cursor_execute", record)


def _crawl(session, source, versions, refused=()):
    class Adapter:
        def fetch(self):
            return [
                RawListing(
                    source_slug="unstop",
                    external_id=external_id,
                    source_url=f"https://listings.example/{external_id}",
                    content_hash=f"{external_id}-{version}",
                    raw_payload={"id": external_id, "version": version},
                )
                for external_id, version in versions.items()
            ]

        def parse(self, raw):
            if raw.external_id in refused:
                raise ValueError("refused")
            return NormalizedListing(
                source_slug="unstop",
                external_id=raw.external_id,
                source_url=raw.source_url,
                title=f"Design Challenge {raw.external_id}",
                company_name=f"Organiser {source.slug} {raw.external_id[-1]}",
                category="competition",
                description_raw=f"Text {raw.content_hash}",
                apply_url=raw.source_url,
            )

        def health(self):
            return "ok"

    return runner.crawl_aggregator(session, source, Adapter)


def test_an_aggregator_crawl_never_reads_stored_payloads(db_session, payload_reads):
    source = models.Source(
        slug=uuid.uuid4().hex, adapter_key="unstop", type="aggregator", crawl_tier=1
    )
    db_session.add(source)
    db_session.flush()
    # More than one 25-listing batch, so stored rows are used across commits.
    first = {f"item-{number}": 1 for number in range(60)}
    assert _crawl(db_session, source, first)["new_opps"] == 60

    # What the cleanup of ended competitions leaves behind: a row without a listing.
    db_session.execute(
        update(models.RawListing)
        .where(
            models.RawListing.source_id == source.id,
            models.RawListing.external_id.in_(["item-3", "item-30"]),
        )
        .values(opportunity_id=None)
    )
    db_session.commit()
    db_session.expunge_all()
    source = db_session.get(models.Source, source.id)

    # Changed, unchanged, relisted, vanished and new listings, and one refusal
    # that rolls its batch back and reloads the stored rows.
    second = {key: 1 + (index % 2) for index, key in enumerate(first) if index != 7}
    second["item-new"] = 1
    payload_reads.clear()
    result = _crawl(db_session, source, second, refused={"item-40"})
    assert payload_reads == []
    assert (result["listings_found"], result["errors"], result["new_opps"]) == (60, 1, 1)

    db_session.expunge_all()
    stored = {
        row.external_id: row.raw_payload["version"]
        for row in db_session.scalars(
            select(models.RawListing).where(models.RawListing.source_id == source.id)
        )
    }
    assert stored == first | second | {"item-40": 1}
    assert payload_reads  # the recorder does see a payload being read


@pytest.mark.parametrize("external_ids", [None, ["kept"]])
def test_stored_rows_load_without_their_payload(db_session, payload_reads, external_ids):
    source = models.Source(slug=uuid.uuid4().hex, type="aggregator")
    db_session.add(source)
    db_session.flush()
    row = models.RawListing(
        source_id=source.id, external_id="kept", content_hash="old", raw_payload={"version": 1}
    )
    db_session.add(row)
    db_session.commit()
    db_session.expunge_all()

    loaded = load_source_raw_listings(db_session, source.id, external_ids)["kept"]
    assert loaded.content_hash == "old"
    loaded.raw_payload = {"version": 2}
    db_session.commit()
    assert payload_reads == []

    db_session.expunge_all()
    assert db_session.get(models.RawListing, row.id).raw_payload == {"version": 2}
