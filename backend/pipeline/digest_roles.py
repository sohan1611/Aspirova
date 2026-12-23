"""The jobs and internships a digest may suggest, read once per run and ranked in memory.

Ranking them in SQL took five scans of every open listing for each reader: about
15 seconds a digest on the production database, so one run could reach only 75
readers. The rows kept here are slim and few (the last three days of listings);
only the chosen roles, and their copies from other sources, are loaded in full.
"""

from datetime import datetime
from operator import itemgetter

from sqlalchemy import DateTime, cast, or_, select
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session, joinedload

from core import models
from core.alert_identity import collapse_duplicates, listing_window, role_key
from core.normalize import normalize_title
from core.opportunity_filters import (
    exclude_listing_conflicts,
    exclude_stale_opportunities,
    student_rank_expression,
)

RANKED_COMPANY_RESERVE_SIZE = 2


def digest_open_filters(now: datetime) -> list:
    """An email may only carry listings the reader can still act on.

    status == "active" alone is not enough: a listing closed on absence keeps
    status "active" with closed_at set for its 14-day grace (pipeline/expire.py),
    and hidden rows are moderated out of every public surface.
    """
    return [
        models.Opportunity.is_hidden.is_not(True),
        models.Opportunity.closed_at.is_(None),
        or_(models.Opportunity.deadline.is_(None), models.Opportunity.deadline > now),
    ]


class RolePool:
    """Every role first seen or reopened since ``since``, for one run or preview."""

    def __init__(self, session: Session, now: datetime, since: datetime) -> None:
        self._session = session
        self._since = since
        self._rows: list[Row] | None = None
        self._sendable = [
            models.Opportunity.status == "active",
            exclude_stale_opportunities(now),
            exclude_listing_conflicts(),
            *digest_open_filters(now),
        ]

    def _window(self, since: datetime, exclude_ids: frozenset[int]) -> list[Row]:
        """Rows new since then. A reopened listing may be suggested a second time."""
        if self._rows is None or since < self._since:
            self._since = min(since, self._since)
            self._rows = self._load()
        return [
            row
            for row in self._rows
            if (row.first_seen_at >= since or (row.reopened_at and row.reopened_at >= since))
            and (row.id not in exclude_ids or row.reopened_at)
        ]

    def _load(self) -> list[Row]:
        student_rank = student_rank_expression()
        reopened_at = models.Opportunity.meta["alert_reopened_at"].astext
        return list(
            self._session.execute(
                select(
                    models.Opportunity.id,
                    models.Opportunity.company_id,
                    models.Opportunity.title,
                    models.Opportunity.title_normalized,
                    models.Opportunity.country,
                    models.Opportunity.is_remote,
                    models.Opportunity.first_seen_at,
                    cast(reopened_at, DateTime(timezone=True)).label("reopened_at"),
                    student_rank.label("student_rank"),
                    models.Company.prestige_rank,
                )
                .outerjoin(models.Company, models.Company.id == models.Opportunity.company_id)
                .where(
                    listing_window(self._since),
                    *self._sendable,
                    models.Opportunity.category.in_(["internship", "job"]),
                    student_rank < 2,
                )
            )
        )

    def pick(
        self, since: datetime, limit: int, exclude_ids: frozenset[int], country: str
    ) -> list[models.Opportunity]:
        """The best role of each company: well-known companies first, then the rest."""
        while limit > 0:
            rows = self._window(since, exclude_ids)
            picked = _best_per_company(rows, limit, country)
            if not picked:
                break
            # The ranking chooses roles, not their crawler copy: load every copy
            # in the same pool, then keep the best source for each role.
            roles = {_role(row) for row in picked}
            companies = {row.company_id for row in picked}
            ids = {row.id for row in rows if row.company_id in companies and _role(row) in roles}
            copies = {
                o.id: o
                for o in self._session.scalars(
                    select(models.Opportunity)
                    .options(joinedload(models.Opportunity.company))
                    .where(models.Opportunity.id.in_(ids), *self._sendable)
                    .order_by(models.Opportunity.id)
                )
            }
            # The pool is as old as the run, so a listing may have closed since.
            gone = ids - copies.keys()
            if gone:
                self._rows = [row for row in self._rows if row.id not in gone]
            if all(row.id in copies for row in picked):
                selected = [copies[row.id] for row in picked]
                keys = {role_key(o) for o in selected}
                return collapse_duplicates(
                    [*selected, *(o for o in copies.values() if role_key(o) in keys)]
                )
        return []


def _role(row: Row) -> tuple:
    return row.company_id, normalize_title(row.title_normalized or row.title)


def _best_per_company(rows: list[Row], limit: int, country: str) -> list[Row]:
    ranked = []
    for row in rows:
        if row.country == country.upper():
            country_rank = 0  # the same order as preferred_country_rank()
        else:
            country_rank = 1 if row.is_remote and not (row.country or "").strip(" ") else 2
        prestige = float("inf") if row.prestige_rank is None else row.prestige_rank
        newest = (-row.first_seen_at.timestamp(), -row.id)
        ranked.append((country_rank, row.student_rank, prestige, *newest, row))
    ranked.sort(key=itemgetter(slice(0, 5)))
    best = {}
    for entry in ranked:
        best.setdefault(entry[-1].company_id, entry)
    if not best:
        return []

    # The reserve for well-known companies draws only from roles open to the
    # reader's country (local, or remote with no country) whenever any such role
    # exists, so a famous company's role abroad cannot take a slot ahead of local
    # roles. With no open roles at all, it draws from every country.
    furthest = 1 if ranked[0][0] <= 1 else 2
    known = [e for e in best.values() if e[-1].prestige_rank is not None and e[0] <= furthest]
    known.sort(key=lambda e: (e[0], e[2], e[1], *e[3:5]))
    reserved = known[: min(RANKED_COMPANY_RESERVE_SIZE, limit)]
    taken = {e[-1].id for e in reserved}
    rest = [e for e in best.values() if e[-1].id not in taken]
    chosen = [*reserved, *rest[: limit - len(reserved)]]
    chosen.sort(key=itemgetter(slice(0, 5)))
    return [entry[-1] for entry in chosen]
