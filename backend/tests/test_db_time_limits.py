"""Both time limits must outlive a connection's first use. Real local PostgreSQL only."""

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from core.db import IDLE_IN_TRANSACTION_SESSION_TIMEOUT_MS, STATEMENT_TIMEOUT_MS, make_engine

LIMITS = text(
    "SELECT name, setting::int FROM pg_settings"
    " WHERE name IN ('statement_timeout', 'idle_in_transaction_session_timeout')"
)


def _roll_back(engine) -> None:
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
        connection.rollback()


def _only_read(engine) -> None:
    with Session(engine) as session:
        session.execute(text("SELECT 1"))


def _fail(engine) -> None:
    with pytest.raises(DBAPIError), engine.begin() as connection:
        connection.execute(text("SELECT 1/0"))


def _commit(engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("SELECT 1"))


@pytest.mark.parametrize("first_use", [_roll_back, _only_read, _fail, _commit])
def test_time_limits_survive_the_first_use_of_a_connection(engine, first_use) -> None:
    limited = make_engine(pool_size=1, max_overflow=0)
    opened = []
    event.listen(limited, "connect", lambda connection, _record: opened.append(connection))
    try:
        first_use(limited)
        with limited.connect() as connection:
            limits = {name: setting for name, setting in connection.execute(LIMITS)}
    finally:
        limited.dispose()

    assert len(opened) == 1  # the check saw the connection that was used first
    assert limits == {
        "statement_timeout": STATEMENT_TIMEOUT_MS,
        "idle_in_transaction_session_timeout": IDLE_IN_TRANSACTION_SESSION_TIMEOUT_MS,
    }
