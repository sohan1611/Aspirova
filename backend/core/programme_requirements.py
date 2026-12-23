"""Preparation tasks that come from a programme's source, never from general knowledge.

``official`` tasks quote the organiser's own page. Text derived from fields the
calendar already publishes is only ever ``suggested`` (N06).
"""

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date
from functools import cache
from pathlib import Path
from typing import Literal

from core.hiring_calendar import calendar_metadata
from core.models import Programme

PATH = Path(__file__).resolve().parents[1] / "data" / "programme_requirements.json"
KINDS = {"document", "skill", "eligibility"}
FIELDS = {
    "slug",
    "key",
    "kind",
    "label",
    "basis",
    "edition_year",
    "source_url",
    "source_quote",
    "reviewed_on",
}
# Derived keys are reserved, so an authored row can never silently replace one.
DERIVED_KEYS = {"check-eligibility", "preparation-tip"}


@dataclass(frozen=True)
class SourceTask:
    key: str
    kind: Literal["document", "skill", "eligibility"]
    label: str
    basis: Literal["official", "suggested"]
    detail: str | None
    source_url: str | None
    reviewed_on: str | None

    @property
    def content_hash(self) -> str:
        """Identity of what the reader saw. A new review date alone is not a change."""
        seen = {key: value for key, value in asdict(self).items() if key != "reviewed_on"}
        return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()[:32]


def validate_requirements(rows: list[dict]) -> list[dict]:
    seen = set()
    for row in rows:
        where = f"{row.get('slug')}/{row.get('key')}"
        if set(row) != FIELDS:
            raise ValueError(f"{where}: fields must be exactly {sorted(FIELDS)}")
        if not row["slug"] or not row["key"] or not row["label"].strip():
            raise ValueError(f"{where}: slug, key and label are required")
        if row["key"] in DERIVED_KEYS or row["kind"] not in KINDS:
            raise ValueError(f"{where}: reserved key or unknown kind")
        if row["basis"] not in {"official", "suggested"}:
            raise ValueError(f"{where}: unknown basis")
        url, quote = row["source_url"] or "", (row["source_quote"] or "").strip()
        if row["basis"] == "official" and not (url.startswith("https://") and quote):
            raise ValueError(f"{where}: an official task needs an https source and a quote")
        if row["edition_year"] is not None and not isinstance(row["edition_year"], int):
            raise ValueError(f"{where}: edition_year must be a year or null")
        date.fromisoformat(row["reviewed_on"])
        identity = (row["slug"], row["key"], row["edition_year"])
        if identity in seen:
            raise ValueError(f"{where}: duplicate requirement")
        seen.add(identity)
    return rows


@cache
def _requirements() -> dict[str, list[dict]]:
    by_slug: dict[str, list[dict]] = {}
    for row in validate_requirements(json.loads(PATH.read_text(encoding="utf-8"))):
        by_slug.setdefault(row["slug"], []).append(row)
    return by_slug


def source_tasks(programme: Programme, edition_year: int) -> list[SourceTask]:
    # A year-specific row replaces the every-cycle row with the same key.
    rows: dict[str, dict] = {}
    for row in _requirements().get(programme.slug, []):
        if row["edition_year"] == edition_year or (
            row["edition_year"] is None and row["key"] not in rows
        ):
            rows[row["key"]] = row
    tasks = [
        SourceTask(
            key=row["key"],
            kind=row["kind"],
            label=row["label"],
            basis=row["basis"],
            detail=row["source_quote"],
            source_url=row["source_url"],
            reviewed_on=row["reviewed_on"],
        )
        for row in rows.values()
    ]
    if programme.eligibility:
        tasks.append(
            SourceTask(
                key="check-eligibility",
                kind="eligibility",
                label="Check the eligibility rules",
                basis="suggested",
                detail=programme.eligibility,
                source_url=programme.url,
                reviewed_on=None,
            )
        )
    tip = calendar_metadata(programme.slug, programme.name, programme.organiser).get("prep_tip")
    if tip:
        tasks.append(
            SourceTask(
                key="preparation-tip",
                kind="skill",
                label=tip,
                basis="suggested",
                detail=None,
                source_url=None,
                reviewed_on=None,
            )
        )
    return tasks
