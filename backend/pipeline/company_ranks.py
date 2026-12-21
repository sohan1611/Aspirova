"""Match companies to the rank lists bundled in backend/data/.

Two lists ship with the code:

- ``PRESTIGE``: a curated list, ``prestige_companies.json``, stored in
  ``Company.prestige_rank``. The crawl runner refreshes it after every crawl.
- ``FORBES``: the Forbes Global 2000, ``forbes_global2000.json``, stored in
  ``Company.global_rank``.

A company matches a row by exact domain first, then by normalized name. When
several rows match, the best (lowest) rank wins. ``scripts/match_prestige.py``
and ``scripts/match_forbes.py`` run either list by hand.
"""

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, load_only

from core import models
from core.normalize import normalize_company_name
from pipeline.revalidate import notify_changed

BATCH_SIZE = 500
EXAMPLE_LIMIT = 10
DATA_DIR = Path(__file__).resolve().parents[1] / "data"


@dataclass(frozen=True)
class RankList:
    label: str  # "Prestige" or "Forbes", used in messages
    path: Path  # bundled JSON array of {"name", "domain", <rank_key>} rows
    rank_key: str  # the rank field in each row
    column: str  # the models.Company attribute that stores the rank


PRESTIGE = RankList(
    label="Prestige",
    path=DATA_DIR / "prestige_companies.json",
    rank_key="prestige_rank",
    column="prestige_rank",
)
FORBES = RankList(
    label="Forbes",
    path=DATA_DIR / "forbes_global2000.json",
    rank_key="rank",
    column="global_rank",
)
PRESTIGE_PATH = PRESTIGE.path
FORBES_PATH = FORBES.path


def _best_rank(existing: int | None, candidate: int) -> int:
    if existing is None:
        return candidate
    return min(existing, candidate)


def _load_rows(rank_list: RankList, path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as file:
        rows = json.load(file)
    if not isinstance(rows, list):
        raise ValueError(f"{rank_list.label} data must be a JSON array")
    return [row for row in rows if isinstance(row, dict)]


def build_lookup_maps(
    rows: Iterable[dict[str, Any]], *, rank_key: str
) -> tuple[dict[str, int], dict[str, int]]:
    """Best rank per lower-cased domain and per normalized company name."""
    domain_map: dict[str, int] = {}
    name_map: dict[str, int] = {}

    for row in rows:
        rank = row.get(rank_key)
        if not isinstance(rank, int):
            continue

        domain = row.get("domain")
        if isinstance(domain, str):
            domain_key = domain.strip().lower()
            if domain_key:
                domain_map[domain_key] = _best_rank(domain_map.get(domain_key), rank)

        name = row.get("name")
        if isinstance(name, str):
            name_key = normalize_company_name(name)
            if name_key:
                name_map[name_key] = _best_rank(name_map.get(name_key), rank)

    return domain_map, name_map


def _batches(
    session: Session,
    *,
    column: str,
    batch_size: int = BATCH_SIZE,
) -> Iterator[list[models.Company]]:
    last_id = 0
    while True:
        rows = list(
            session.scalars(
                select(models.Company)
                .options(
                    load_only(
                        models.Company.id,
                        models.Company.name,
                        models.Company.domain,
                        getattr(models.Company, column),
                    )
                )
                .where(models.Company.id > last_id)
                .order_by(models.Company.id)
                .limit(batch_size)
            ).all()
        )
        if not rows:
            return
        last_id = rows[-1].id
        yield rows


def _rank_for_company(
    company: models.Company,
    *,
    domain_map: dict[str, int],
    name_map: dict[str, int],
) -> int | None:
    if company.domain:
        domain_rank = domain_map.get(company.domain.strip().lower())
        if domain_rank is not None:
            return domain_rank

    name_key = normalize_company_name(company.name)
    return name_map.get(name_key)


def match_ranks(
    session: Session,
    rank_list: RankList,
    *,
    path: Path | None = None,
    dry_run: bool = False,
    reset: bool = False,
    batch_size: int = BATCH_SIZE,
) -> dict[str, Any]:
    """Write ``rank_list`` ranks onto matching companies, committing per batch.

    ``dry_run`` only counts and rolls back. ``reset`` first clears the column
    for every company. Returns scanned/ranked/unranked counts and up to
    ``EXAMPLE_LIMIT`` example matches.
    """
    rows = _load_rows(rank_list, path if path is not None else rank_list.path)
    domain_map, name_map = build_lookup_maps(rows, rank_key=rank_list.rank_key)

    if reset and not dry_run:
        session.execute(update(models.Company).values({rank_list.column: None}))
        session.commit()
        notify_changed(())

    scanned = 0
    ranked = 0
    examples: list[str] = []

    for companies in _batches(session, column=rank_list.column, batch_size=batch_size):
        changed = False
        for company in companies:
            scanned += 1
            rank = _rank_for_company(company, domain_map=domain_map, name_map=name_map)
            if rank is None:
                continue

            ranked += 1
            if len(examples) < EXAMPLE_LIMIT:
                examples.append(f"{company.name} -> {rank_list.label} rank {rank}")
            if not dry_run and getattr(company, rank_list.column) != rank:
                setattr(company, rank_list.column, rank)
                changed = True

        if not dry_run:
            session.commit()
            if changed:
                notify_changed(())

    if dry_run:
        session.rollback()

    return {
        "scanned": scanned,
        "ranked": ranked,
        "unranked": scanned - ranked,
        "examples": examples,
    }


def match_prestige(
    session: Session,
    *,
    prestige_path: Path = PRESTIGE_PATH,
    dry_run: bool = False,
    reset: bool = False,
    batch_size: int = BATCH_SIZE,
) -> dict[str, Any]:
    return match_ranks(
        session,
        PRESTIGE,
        path=prestige_path,
        dry_run=dry_run,
        reset=reset,
        batch_size=batch_size,
    )


def match_forbes(
    session: Session,
    *,
    forbes_path: Path = FORBES_PATH,
    dry_run: bool = False,
    reset: bool = False,
    batch_size: int = BATCH_SIZE,
) -> dict[str, Any]:
    return match_ranks(
        session,
        FORBES,
        path=forbes_path,
        dry_run=dry_run,
        reset=reset,
        batch_size=batch_size,
    )
