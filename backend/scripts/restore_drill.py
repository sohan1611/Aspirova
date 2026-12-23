"""Restore an app backup into disposable Postgres and report public-safe checks."""

import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import TypedDict

import psycopg
from alembic.script import ScriptDirectory
from alembic.script.revision import RevisionError
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from core.account_deletion import OWNED_MODELS, PERSONAL_COLUMNS
from core.config import Settings
from core.models import Base, User
from scripts.backup_db import DAILY_PREFIX, s3_client, to_libpq_url
from scripts.restore_from_backup import download_backup, restore_database

APP_BACKUP_KEY = re.compile(
    r"(?:daily/aspirova-\d{4}-\d{2}-\d{2}|weekly/aspirova-\d{4}-W\d{2}"
    r"|archive/supabase-final-2026-11-02)\.dump",
    re.ASCII,
)
PUBLIC_COUNT_TABLES = ("opportunities", "companies")
# Any other table may be empty: it depends on use, or a pending migration just added it.
ROWS_REQUIRED = frozenset({"companies", "opportunities", "opportunity_sources", "plans", "sources"})


class BackupObject(TypedDict):
    Key: str
    LastModified: datetime


def newest_daily_backup(objects: Iterable[BackupObject]) -> BackupObject:
    return max(
        (
            obj
            for obj in objects
            if obj["Key"].startswith(DAILY_PREFIX) and APP_BACKUP_KEY.fullmatch(obj["Key"])
        ),
        key=lambda obj: (obj["LastModified"], obj["Key"]),
    )


def local_target(database_url: str) -> str:
    error = "Restore target must use a local Postgres host and explicit database"
    try:
        target = to_libpq_url(database_url)
        if not target.startswith("postgresql://") or "?" in target or "#" in target:
            raise ValueError(error)
        params = conninfo_to_dict(target)
    except (ValueError, psycopg.ProgrammingError):
        raise ValueError(error) from None
    if (
        params.get("host") not in {"localhost", "127.0.0.1", "postgres"}
        or params.keys() - {"host", "port", "user", "password", "dbname"}
        or not params.get("dbname")
    ):
        raise ValueError(error)
    return target


@dataclass
class DrillReport:
    backup: BackupObject | None = None
    age_hours: float | None = None
    download_seconds: float | None = None
    restore_seconds: float | None = None
    migrate_seconds: float | None = None
    total_seconds: float = 0.0
    checks: dict[str, bool] = field(default_factory=dict)
    public_counts: dict[str, int] = field(default_factory=dict)
    error_type: str | None = None
    migrations_behind: int | None = None


def render_summary(report: DrillReport) -> str:
    def metric(value: float | None, unit: str) -> str:
        return "—" if value is None else f"{value:.2f} {unit}"

    lines = ["# Postgres restore drill", ""]
    if report.backup and APP_BACKUP_KEY.fullmatch(report.backup["Key"]):
        modified = report.backup["LastModified"].astimezone(timezone.utc)
        lines.extend(
            [f"- Backup `{report.backup['Key']}`", f"- Last modified {modified.isoformat()}"]
        )
    lines.extend(
        [
            f"- Backup age (RPO evidence) {metric(report.age_hours, 'h')}",
            f"- Download {metric(report.download_seconds, 's')}",
            f"- Restore {metric(report.restore_seconds, 's')}",
            f"- Pending migrations {metric(report.migrate_seconds, 's')}",
            f"- Total (RTO evidence) {metric(report.total_seconds, 's')}",
            *(
                [f"- Migrations behind repo head {report.migrations_behind}"]
                if report.migrations_behind is not None
                else []
            ),
            *([f"- Failed with `{report.error_type}`"] if report.error_type else []),
            "",
            "| Check | Result | Public row count |",
            "| --- | --- | --- |",
        ]
    )
    for check, passed in report.checks.items():
        count = report.public_counts.get(check, "") if check in PUBLIC_COUNT_TABLES else ""
        lines.append(f"| {check} | {'PASS' if passed else 'FAIL'} | {count} |")
    return "\n".join(lines) + "\n"


def pick_backup(client, bucket: str, key: str) -> BackupObject:
    if key:
        if not APP_BACKUP_KEY.fullmatch(key):
            raise ValueError("Invalid app backup key")
        return {
            "Key": key,
            "LastModified": client.head_object(Bucket=bucket, Key=key)["LastModified"],
        }
    pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=DAILY_PREFIX)
    return newest_daily_backup(obj for page in pages for obj in page.get("Contents", []))


MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
ALEMBIC_CHECK = "Alembic revision is in the repo's history"


def migrations_behind(script: ScriptDirectory, version: object) -> int | None:
    """Repo migrations the restored schema trails head by; None if it is not ours.

    A nightly dump taken before a migration ran is still a valid restore point:
    a real recovery runs `alembic upgrade head` afterwards. A revision the repo
    does not know (or a branch off head) is a failure.
    """
    if not isinstance(version, str) or not version:
        return None
    try:
        return len(list(script.iterate_revisions(script.get_current_head(), version)))
    except RevisionError:
        return None


def read_revision(target: str) -> object:
    with psycopg.connect(target) as conn:
        rows = conn.execute("SELECT version_num FROM public.alembic_version").fetchall()
    return rows[0][0] if len(rows) == 1 else None


def apply_pending_migrations(target: str) -> bool:
    """Run the step that follows a real restore. Its output may hold private values."""
    url = target.replace("postgresql://", "postgresql+psycopg://", 1)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=MIGRATIONS.parent,
        env={**os.environ, "DATABASE_URL": url, "DB_POOL_MODE": "session"},
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def check_database(target: str, report: DrillReport) -> None:
    script = ScriptDirectory(str(MIGRATIONS))
    report.migrations_behind = migrations_behind(script, read_revision(target))
    report.checks[ALEMBIC_CHECK] = report.migrations_behind is not None
    if report.migrations_behind:
        migrate_started = monotonic()
        report.checks["Pending migrations applied"] = apply_pending_migrations(target)
        report.migrate_seconds = monotonic() - migrate_started

    with psycopg.connect(target) as conn, conn.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")
        cursor.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        )
        restored_tables = {row[0] for row in cursor}

        expected_tables = {table.name for table in Base.metadata.tables.values()}
        report.checks["All ORM tables exist"] = expected_tables <= restored_tables
        for name in sorted(expected_tables):
            report.checks[name] = False
            if name not in restored_tables:
                continue
            table = sql.Identifier("public", name)
            if name in PUBLIC_COUNT_TABLES:
                cursor.execute(sql.SQL("SELECT count(*) FROM {}").format(table))
                (count,) = cursor.fetchone()
                report.public_counts[name] = count
                report.checks[name] = count > 0
            else:
                cursor.execute(sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(table))
                (has_rows,) = cursor.fetchone()
                report.checks[name] = has_rows or name not in ROWS_REQUIRED

        # A deleted account stays as a users row with deleted_at set. Deletion
        # nulls its personal columns and removes the rows it owns, so a restored
        # tombstone must have neither (core.account_deletion).
        report.checks["Deleted accounts hold no personal data"] = False
        if "users" in restored_tables:
            cursor.execute(tombstone_query())
            (report.checks["Deleted accounts hold no personal data"],) = cursor.fetchone()


def tombstone_query() -> sql.Composed:
    personal = sql.SQL(" OR ").join(
        sql.SQL("u.{} IS NOT NULL").format(sql.Identifier(User.__mapper__.columns[name].name))
        for name in PERSONAL_COLUMNS
    )
    owned = sql.SQL(" OR ").join(
        sql.SQL("EXISTS (SELECT 1 FROM {} AS o WHERE o.user_id = u.id)").format(
            sql.Identifier("public", model.__tablename__)
        )
        for model in OWNED_MODELS
    )
    return sql.SQL(
        "SELECT NOT EXISTS (SELECT 1 FROM public.users AS u "
        "WHERE u.deleted_at IS NOT NULL AND ({} OR {}))"
    ).format(personal, owned)


def run_drill(env: Mapping[str, str]) -> DrillReport:
    started = monotonic()
    report = DrillReport()
    stage = "Local restore target"
    try:
        target = local_target(env["RESTORE_DRILL_URL"])
        report.checks[stage] = True

        stage = "Backup selection"
        settings = Settings(_env_file=None)
        if not all(
            (
                settings.backup_s3_endpoint_url,
                settings.backup_s3_access_key_id,
                settings.backup_s3_secret_access_key,
                settings.backup_s3_bucket,
            )
        ):
            raise ValueError("Missing backup storage configuration")
        client = s3_client(settings)
        # Reading the event file keeps raw dispatch input out of the public
        # environment listing that Actions writes before each step.
        key = ""
        if event_path := env.get("GITHUB_EVENT_PATH"):
            event = json.loads(Path(event_path).read_text(encoding="utf-8"))
            key = (event.get("inputs") or {}).get("key") or ""
        report.backup = pick_backup(client, settings.backup_s3_bucket, key)
        report.age_hours = (
            datetime.now(timezone.utc) - report.backup["LastModified"]
        ).total_seconds() / 3600
        report.checks[stage] = True

        with TemporaryDirectory(prefix="restore-drill-") as directory:
            dump_path = str(Path(directory) / "backup.dump")
            stage = "Download completed"
            download_started = monotonic()
            try:
                download_backup(client, settings.backup_s3_bucket, report.backup["Key"], dump_path)
                report.checks[stage] = True
            finally:
                report.download_seconds = monotonic() - download_started

            stage = "pg_restore completed without errors"
            restore_started = monotonic()
            try:
                report.checks[stage] = restore_database(target, dump_path, strict=True)
            finally:
                report.restore_seconds = monotonic() - restore_started

        if report.checks[stage]:
            stage = "Integrity queries completed"
            check_database(target, report)
            report.checks[stage] = True
    except Exception as exc:
        # Database, subprocess and object-storage exceptions can include private
        # values, so the summary names only the exception class.
        report.checks[stage] = False
        report.error_type = type(exc).__name__
    finally:
        report.total_seconds = monotonic() - started
    return report


def main() -> int:
    logging.disable(logging.CRITICAL)
    # libpq can use PGHOSTADDR and other PG* environment defaults even when
    # the URL contains a host. Use only the validated target's own settings.
    for name in list(os.environ):
        if name.startswith("PG"):
            del os.environ[name]
    report = run_drill(os.environ)
    summary = render_summary(report)
    print(summary, end="")
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as file:
            file.write(summary)
    return 0 if all(report.checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
