"""A restore drops every table first, so it must not hit the live database by mistake."""

import sys
from types import SimpleNamespace

import pytest

from scripts import restore_from_backup as restore

LIVE = "postgresql+psycopg://app:secret@db.example.com:5432/aspirova?sslmode=require"


@pytest.mark.parametrize(
    "target",
    [
        "postgresql://postgres:other@db.example.com/aspirova",
        "postgresql://postgres@DB.example.com:5432/aspirova?sslmode=disable",
    ],
)
def test_the_live_database_is_recognised_under_another_login(target):
    assert restore.is_live_database(target, LIVE)


@pytest.mark.parametrize(
    "target",
    [
        "postgresql://postgres@db.example.com/aspirova_restore",
        "postgresql://postgres@new.example.com/aspirova",
        "postgresql://postgres@localhost:5433/aspirova",
    ],
)
def test_a_fresh_database_is_allowed(target):
    assert not restore.is_live_database(target, LIVE)
    assert not restore.is_live_database(target, "")


@pytest.mark.parametrize("extra, restored", [([], False), (["--replace-live"], True)])
def test_the_live_database_needs_an_explicit_flag(monkeypatch, capsys, extra, restored):
    calls = []
    monkeypatch.setattr(
        restore,
        "get_settings",
        lambda: SimpleNamespace(database_url=LIVE, backup_s3_bucket="b"),
    )
    monkeypatch.setattr(restore, "s3_client", lambda settings: None)
    monkeypatch.setattr(restore, "download_backup", lambda *args: calls.append("download"))
    monkeypatch.setattr(restore, "restore_database", lambda *args: calls.append("restore"))
    monkeypatch.setattr(
        sys, "argv", ["restore", "--key", "k", "--target-database-url", LIVE, *extra]
    )
    if restored:
        restore.main()
        assert calls == ["download", "restore"]
    else:
        with pytest.raises(SystemExit):
            restore.main()
        assert calls == []
        assert "secret" not in capsys.readouterr().err
