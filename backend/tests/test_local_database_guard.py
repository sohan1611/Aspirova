"""Made-up rows must never reach production (backend/.env can point at it)."""

from types import SimpleNamespace

import pytest

from core import db
from scripts import seed_ci


def _use(monkeypatch, url):
    monkeypatch.setattr(db, "get_settings", lambda: SimpleNamespace(database_url=url))


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_a_database_on_this_machine_is_allowed(monkeypatch, host):
    _use(monkeypatch, f"postgresql+psycopg://u:p@{host}:5432/aspirova_test")
    db.require_local_database("A test")


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://u:hunter2@db.example.com:5432/aspirova",
        "postgresql+psycopg://u:hunter2@203.0.113.7/aspirova",
        "postgresql+psycopg://u:hunter2@localhost.example.com/aspirova",
        "",
    ],
)
def test_any_other_database_is_refused_without_showing_its_address(monkeypatch, url):
    _use(monkeypatch, url)
    with pytest.raises(RuntimeError) as error:
        db.require_local_database("A test")
    assert "hunter2" not in str(error.value) and "example" not in str(error.value)


def test_the_ci_seed_stops_before_it_connects(monkeypatch):
    _use(monkeypatch, "postgresql+psycopg://u:p@db.example.com/aspirova")
    monkeypatch.setattr(seed_ci, "make_engine", lambda: pytest.fail("connected"))
    with pytest.raises(RuntimeError, match="CI seed"):
        seed_ci.main()
