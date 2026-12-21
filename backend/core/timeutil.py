"""Small datetime helpers shared across layers."""

from datetime import UTC, datetime


def as_utc(value: datetime) -> datetime:
    """Return ``value`` in UTC. A naive datetime is taken to already be UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
