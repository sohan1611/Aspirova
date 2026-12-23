import os
import uuid
from datetime import datetime, timezone
from subprocess import CompletedProcess

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy.orm import Session

from core import models
from scripts import restore_drill, restore_from_backup
from scripts.restore_drill import (
    MIGRATIONS,
    DrillReport,
    check_database,
    local_target,
    migrations_behind,
    newest_daily_backup,
    render_summary,
    tombstone_query,
)

NOW = datetime(2026, 12, 4, 4, tzinfo=timezone.utc)


def test_newest_daily_backup_uses_last_modified() -> None:
    newest = {"Key": "daily/aspirova-2026-12-02.dump", "LastModified": NOW}
    objects = [
        newest,
        {"Key": "daily/aspirova-2026-12-03.dump", "LastModified": NOW.replace(day=3)},
        {"Key": "weekly/aspirova-2026-W49.dump", "LastModified": NOW.replace(hour=5)},
        {"Key": "daily/person@example.net.dump", "LastModified": NOW.replace(hour=6)},
    ]

    assert newest_daily_backup(iter(objects)) == newest
    with pytest.raises(ValueError):
        newest_daily_backup(objects[-2:])


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "postgres"])
def test_local_target_accepts_local_postgres(host: str) -> None:
    assert local_target(f"postgresql+psycopg://postgres@{host}/drill") == (
        f"postgresql://postgres@{host}/drill"
    )


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://db.example.net/drill",
        "postgresql://localhost,db.example.net/drill",
        "postgresql://localhost/drill?host=db.example.net",
        "postgresql://localhost/drill?hostaddr=192.0.2.1",
        "postgresql://localhost/drill?service=prod",
        "postgresql:///drill",
    ],
)
def test_local_target_refuses_external_or_overridden_hosts(url: str) -> None:
    with pytest.raises(ValueError, match="local Postgres"):
        local_target(url)


def test_summary_includes_only_public_counts_and_fixed_backup_names() -> None:
    report = DrillReport(
        backup={"Key": "daily/aspirova-2026-12-04.dump", "LastModified": NOW},
        age_hours=8.5,
        download_seconds=2,
        restore_seconds=3,
        total_seconds=6,
        checks={"opportunities": True, "companies": False, "users": True},
        public_counts={"opportunities": 125, "companies": 0, "users": 98765},
    )

    summary = render_summary(report)
    assert "daily/aspirova-2026-12-04.dump" in summary
    assert NOW.isoformat() in summary
    assert "8.50 h" in summary
    assert "Download 2.00 s" in summary
    assert "Restore 3.00 s" in summary
    assert "Total (RTO evidence) 6.00 s" in summary
    assert "| opportunities | PASS | 125 |" in summary
    assert "| companies | FAIL | 0 |" in summary
    assert "| users | PASS |  |" in summary
    assert "98765" not in summary

    report.backup["Key"] = "daily/person@example.net.dump"
    assert "person@example.net" not in render_summary(report)


def test_strict_restore_fails_without_exposing_pg_restore_output(monkeypatch, caplog) -> None:
    def failed_restore(command, *, capture_output, text):
        assert command[0] == "pg_restore"
        assert "--exit-on-error" in command
        assert "--no-acl" in command
        assert capture_output and text
        return CompletedProcess(command, 1, stdout="private output", stderr="private error")

    monkeypatch.setattr(restore_from_backup.subprocess, "run", failed_restore)
    assert not restore_from_backup.restore_database(
        "postgresql://localhost/drill", "backup.dump", strict=True
    )
    assert "private" not in caplog.text


@pytest.fixture
def db_session(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
            yield session
        transaction.rollback()


def test_tombstone_query_flags_a_deleted_account_that_kept_personal_data(db_session) -> None:
    """Runs the drill's real SQL against the real schema (CI Postgres). A
    deleted account that still has its email must fail the check."""
    db_session.add(models.User(email=f"drill-{uuid.uuid4().hex}@example.com", deleted_at=NOW))
    db_session.flush()
    raw = db_session.connection().connection.driver_connection
    with raw.cursor() as cursor:
        cursor.execute(tombstone_query())
        assert cursor.fetchone() == (False,)


def test_migrations_behind_accepts_older_repo_revisions_only() -> None:
    script = ScriptDirectory(str(MIGRATIONS))
    head = script.get_current_head()
    previous = script.get_revision(head).down_revision
    assert migrations_behind(script, head) == 0
    assert migrations_behind(script, previous) == 1
    assert migrations_behind(script, "deadbeef0000") is None
    assert migrations_behind(script, None) is None
    assert migrations_behind(script, "") is None


def test_summary_reports_migration_lag() -> None:
    summary = render_summary(DrillReport(migrations_behind=2))
    assert "- Migrations behind repo head 2" in summary
    assert "Migrations behind" not in render_summary(DrillReport())


@pytest.mark.parametrize("behind", [0, 2])
def test_older_dump_gets_its_pending_migrations(monkeypatch, behind) -> None:
    """A dump that predates a new table is valid; the drill migrates it as a recovery would."""
    target = local_target(os.environ["DATABASE_URL"])
    head = ScriptDirectory(str(MIGRATIONS)).get_current_head()
    runs = []

    def fake_run(command, **kwargs):
        runs.append((command[1:], kwargs["env"]["DATABASE_URL"], kwargs["capture_output"]))
        return CompletedProcess(command, 0)

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://live.example/app")
    monkeypatch.setattr(restore_drill.subprocess, "run", fake_run)
    monkeypatch.setattr(restore_drill, "migrations_behind", lambda _script, _version: behind)
    assert restore_drill.read_revision(target) == head

    report = DrillReport()
    check_database(target, report)
    assert report.checks["All ORM tables exist"]
    assert report.checks["funnel_daily"]
    if behind:
        local_url = target.replace("postgresql://", "postgresql+psycopg://", 1)
        assert runs == [(["-m", "alembic", "upgrade", "head"], local_url, True)]
        assert report.checks["Pending migrations applied"]
    else:
        assert runs == []
        assert "Pending migrations applied" not in report.checks
