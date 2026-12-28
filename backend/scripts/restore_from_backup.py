"""Restore drill (Doc 03 sec 8/9: "a backup you've never restored is a
hope, not a backup"). Downloads one backup object and pg_restores it into
a TARGET database.

This overwrites whatever --target-database-url points at. It refuses the
database the app itself uses (DATABASE_URL) unless --replace-live is given,
but it cannot recognise any other database someone depends on: restore into
a fresh one, then swap (infra/db/RUNBOOK.md).
"""

import argparse
import logging
import subprocess

from psycopg.conninfo import conninfo_to_dict

from core.config import get_settings
from scripts.backup_db import s3_client, to_libpq_url

logger = logging.getLogger(__name__)


def is_live_database(target_database_url: str, live_database_url: str) -> bool:
    """Whether both name the same database on the same server."""
    if not live_database_url:
        return False

    def identity(url: str) -> tuple[str, str, str]:
        params = conninfo_to_dict(to_libpq_url(url))
        host = str(params.get("host") or "localhost").lower().rstrip(".")
        # libpq names the database after the user when the URL leaves it out.
        name = params.get("dbname") or params.get("user") or ""
        return host, str(params.get("port") or "5432"), str(name)

    return identity(target_database_url) == identity(live_database_url)


def download_backup(client, bucket: str, key: str, local_path: str) -> None:
    client.download_file(bucket, key, local_path)


def restore_database(target_database_url: str, dump_path: str, *, strict: bool = False) -> bool:
    flags = ["--exit-on-error", "--no-acl"] if strict else []
    result = subprocess.run(
        [
            "pg_restore",
            "--clean",
            "--if-exists",
            "--no-owner",
            *flags,
            "--dbname",
            to_libpq_url(target_database_url),
            dump_path,
        ],
        capture_output=True,
        text=True,
    )
    if not strict:
        logger.info("pg_restore exit=%d stderr=%s", result.returncode, result.stderr)
    # A strict drill omits production role grants and uses the exit status.
    # Its captured diagnostics may include row data, so never log them.
    return result.returncode == 0


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", required=True, help="S3 object key of the backup to restore")
    parser.add_argument(
        "--target-database-url",
        required=True,
        help="Connection string of the SCRATCH database to restore into - never production",
    )
    parser.add_argument(
        "--replace-live",
        action="store_true",
        help="allow overwriting the database DATABASE_URL points at",
    )
    args = parser.parse_args()

    settings = get_settings()
    if not args.replace_live and is_live_database(args.target_database_url, settings.database_url):
        parser.error(
            "the target is the database in DATABASE_URL. Restore into a fresh database "
            "and swap, or pass --replace-live to overwrite it."
        )
    local_path = "/tmp/aspirova-restore.dump"
    client = s3_client(settings)
    download_backup(client, settings.backup_s3_bucket, args.key, local_path)
    restore_database(args.target_database_url, local_path)


if __name__ == "__main__":
    main()
