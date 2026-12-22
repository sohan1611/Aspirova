"""Hackathon picks for the single daily digest.

Selected once per run and appended after each user's opportunity sections.
This preserves a dedicated competition selection pool even when jobs dominate
the corpus. A legacy hackathon opt-out suppresses the appended picks, while
the daily-digest preference and UTC calendar-day cap control the one email.
Merged on 2026-11-08 to stay within Resend's 100-emails/day free limit.

Only still-enterable listings qualify, with the minimum lead and freshness
window below. Reputed organisers retain reserved slots, and the existing
source caps, deadline-day diversity and date-seeded shuffle remain in use.

The daily digest in pipeline/notifications.py appends these picks.
"""

import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, joinedload

from core import models
from core.alert_identity import (
    collapse_duplicates,
    exclude_sent_ids,
    role_candidate_filter,
    role_key,
)
from core.opportunity_filters import (
    exclude_school_only_opportunities,
    exclude_listing_conflicts,
    exclude_stale_opportunities,
)
from core.organisers import REPUTED_ORGANISER_REGEX

HACKATHON_DIGEST_SIZE = 5
HACKATHON_DIGEST_REPUTED_RESERVE = 2
HACKATHON_DIGEST_MAX_PER_SOURCE = 3

# Minimum runway for a listing to be worth emailing about. Sorting purely by
# soonest deadline looked right and was not: with ~760 live competitions, dozens
# expire every day, so every slot filled with something closing within hours -
# measured, the first five picks all closed the same day. A digest telling you
# about a hackathon you can no longer enter is worse than not sending one.
HACKATHON_DIGEST_MIN_LEAD = timedelta(days=2)

# The daily crawl lands around 07:00 UTC. Thirty-six hours tolerates one missed
# crawl but not two; measured stale Unstop rows last seen 2-3 days earlier were
# still being emailed with countdowns after the source had stopped listing them.
HACKATHON_DIGEST_MAX_STALENESS = timedelta(hours=36)

# Aspirova's audience is college students. Unstop carries school-level quizzes
# ("The Pi Quiz Juniors: 6th to 8th") that are real, active and entirely wrong
# for this list. Matches an explicit grade range or an explicit school framing -
# deliberately narrow, because a false positive silently drops a real event.
_SCHOOL_LEVEL_REGEX = (
    r"[0-9]+(st|nd|rd|th)[[:space:]]+to[[:space:]]+[0-9]+(st|nd|rd|th)"
    r"|(^|[^a-z])(class|classes|grade|grades)[[:space:]]+[0-9]"
    r"|school[[:space:]]+students"
)


@dataclass(frozen=True)
class _DigestCandidate:
    opportunity: models.Opportunity
    reputed: bool


def _reputed_organiser_expression():
    """1 for a top-tier organiser or a national-level event, else 0.

    Matches against title and organiser name together, because the signal lives
    in either one: "Agentic AI Hackathon" carries nothing, while its company
    "Indian Institute of Technology Bhubaneswar" does - and conversely
    "Brand Phoenix - National Level Marketing Challenge" carries it in the title.
    """
    haystack = func.concat(
        func.coalesce(models.Opportunity.title, ""),
        " ",
        func.coalesce(models.Company.name, ""),
    )
    return case((haystack.op("~*")(REPUTED_ORGANISER_REGEX), 1), else_=0)


def hackathon_digest_opportunities(
    session: Session,
    now: datetime,
    limit: int = HACKATHON_DIGEST_SIZE,
    exclude_ids: frozenset[int] = frozenset(),
) -> list[models.Opportunity]:
    """Pick the day's hackathons across deadlines, organisers and sources.

    Deliberately NOT ranked purely by reputation. Sorting everything by tier
    would bury a hackathon closing tomorrow behind a well-branded one closing in
    a month, and a digest exists to catch deadlines. Reserving slots gets both.

    Three steps: filter to listings a reader can still enter and rank each
    organiser's listings (_ranked_subquery), load each organiser's best one,
    strongest first (_load_candidates), then choose `limit` of them spread
    across deadline days, sources and reputed organisers
    (_deadline_diverse_selection).
    """
    ranked = _ranked_subquery(now, exclude_ids)
    candidates = _load_candidates(session, ranked)
    return _deadline_diverse_selection(candidates, limit, now)


def _eligibility_filters(now: datetime, exclude_ids: frozenset[int]) -> list:
    """WHERE clauses for a hackathon a reader can still enter, with runway."""
    return [
        models.Opportunity.status == "active",
        models.Opportunity.is_hidden.is_not(True),
        # Closed on absence keeps status "active" during the grace window.
        models.Opportunity.closed_at.is_(None),
        *exclude_sent_ids(exclude_ids),
        models.Opportunity.category.in_(["hackathon", "competition"]),
        exclude_stale_opportunities(now),
        exclude_listing_conflicts(),
        models.Opportunity.last_seen_at >= now - HACKATHON_DIGEST_MAX_STALENESS,
        # A printed countdown needs an explicit source date. No-deadline rows are
        # still allowed, because they render honestly as "no stated deadline".
        or_(
            models.Opportunity.deadline.is_(None),
            models.Opportunity.deadline_confidence == "explicit",
        ),
        # Stricter than exclude_closed_competitions(): that keeps a 14-day grace
        # so a closed page stays readable. An email must only carry things the
        # reader can still enter, with enough runway to act.
        or_(
            models.Opportunity.deadline.is_(None),
            models.Opportunity.deadline >= now + HACKATHON_DIGEST_MIN_LEAD,
        ),
        exclude_school_only_opportunities(),
        func.coalesce(models.Opportunity.title, "").op("!~*")(_SCHOOL_LEVEL_REGEX),
    ]


def _ranked_subquery(now: datetime, exclude_ids: frozenset[int]):
    """Eligible rows, each numbered within its organiser (organiser_row 1 = best)."""
    reputed = _reputed_organiser_expression()
    base_filters = _eligibility_filters(now, exclude_ids)

    # One per organiser, so a single institution posting five events cannot take
    # the whole digest - the same reasoning as the generic digest's per-company
    # row_number, and the reason /competitions interleaves sources. Rows with no
    # company partition on their own negated id, so each stays its own group
    # instead of every orphan collapsing into one bucket under NULL.

    return (
        select(
            models.Opportunity.id.label("id"),
            reputed.label("reputed"),
            models.Opportunity.deadline.label("deadline"),
            models.Opportunity.first_seen_at.label("first_seen_at"),
            models.Opportunity.primary_source.label("primary_source"),
            func.row_number()
            .over(
                partition_by=func.coalesce(models.Opportunity.company_id, -models.Opportunity.id),
                order_by=[
                    reputed.desc(),
                    models.Opportunity.deadline.asc().nullslast(),
                    models.Opportunity.first_seen_at.desc(),
                    models.Opportunity.id.desc(),
                ],
            )
            .label("organiser_row"),
        )
        .select_from(models.Opportunity)
        .outerjoin(models.Company, models.Company.id == models.Opportunity.company_id)
        .where(*base_filters)
        .subquery()
    )


def _load_candidates(session: Session, ranked) -> list[_DigestCandidate]:
    """Each organiser's best row, strongest first, as the copy readers should see.

    When the same role is listed more than once (an aggregator copy and the
    employer's own page), collapse_duplicates picks the preferred copy.
    """
    # Strongest first inside a chosen deadline-day bucket: reputed organiser,
    # then soonest deadline, newest first_seen_at, and finally highest id. The
    # bucket picker decides WHICH days appear; this order decides which row best
    # represents any chosen day.
    quality_order = [
        ranked.c.reputed.desc(),
        ranked.c.deadline.asc().nullslast(),
        ranked.c.first_seen_at.desc(),
        ranked.c.id.desc(),
    ]
    query = (
        select(ranked.c.id, ranked.c.reputed)
        .where(ranked.c.organiser_row == 1)
        .order_by(*quality_order)
    )
    rows = session.execute(query).all()
    ids = [row.id for row in rows]
    if not ids:
        return []
    reputed_by_id = {row.id: bool(row.reputed) for row in rows}
    found = session.scalars(
        select(models.Opportunity)
        .options(joinedload(models.Opportunity.company))
        .where(models.Opportunity.id.in_(ids), models.Opportunity.status == "active")
    ).all()
    by_id = {opportunity.id: opportunity for opportunity in found}
    copies = session.scalars(
        select(models.Opportunity)
        .options(joinedload(models.Opportunity.company))
        .join(ranked, ranked.c.id == models.Opportunity.id)
        .where(role_candidate_filter(found))
    ).all()
    roles = {role_key(o) for o in found}
    preferred = {
        role_key(o): o
        for o in collapse_duplicates([*found, *(o for o in copies if role_key(o) in roles)])
    }
    by_id = {identity: preferred[role_key(o)] for identity, o in by_id.items()}
    return [_DigestCandidate(by_id[i], reputed_by_id[i]) for i in ids if i in by_id]


# --- Choosing the picks -------------------------------------------------------
# Everything below is plain Python over the loaded candidates; no queries.


def _deadline_day(opportunity: models.Opportunity, now: datetime) -> int | None:
    """Whole days from `now` to the deadline, or None when there is none."""
    if opportunity.deadline is None:
        return None
    deadline = opportunity.deadline
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return (deadline - now).days


def _candidate_day(candidate: _DigestCandidate, now: datetime) -> int | None:
    return _deadline_day(candidate.opportunity, now)


def _source_key(candidate: _DigestCandidate) -> str:
    return candidate.opportunity.primary_source or "__unknown__"


def _day_sort_key(day: int | None) -> tuple[int, int]:
    """Sort deadline days soonest first, with "no deadline" last."""
    return (1, 0) if day is None else (0, day)


def _ordered_days(candidates: list[_DigestCandidate], now: datetime) -> list[int | None]:
    return sorted({_candidate_day(candidate, now) for candidate in candidates}, key=_day_sort_key)


def _spread_days(candidates: list[_DigestCandidate], count: int, now: datetime) -> list[int | None]:
    """Choose deadline buckets across the whole range, not the next N days.

    The first deadline-diversity fix walked candidates already ordered by
    urgency. With ~440 eligible rows spanning every upcoming day, that made
    the digest read as 2, 3, 4, 5, 6 days - as machine-made as five same-day
    deadlines. Anchor on the closest real deadline, then sample the full
    available range so the remaining buckets have visible breathing room.
    """
    if count <= 0:
        return []

    days = _ordered_days(candidates, now)
    dated_days = [day for day in days if day is not None]
    selected: list[int | None] = []
    if dated_days:
        target = min(count, len(dated_days))
        indexes = (
            [0]
            if target == 1
            else [round(i * (len(dated_days) - 1) / (target - 1)) for i in range(target)]
        )
        for index in indexes:
            day = dated_days[index]
            if day not in selected:
                selected.append(day)
        for day in dated_days:
            if len(selected) >= target:
                break
            if day not in selected:
                selected.append(day)

    if len(selected) < count and None in days:
        selected.append(None)
    return selected


def _deadline_diverse_selection(
    candidates: list[_DigestCandidate], limit: int, now: datetime
) -> list[models.Opportunity]:
    """Select digest rows with distinct deadline-days before any repeat fill."""
    cap = min(limit, len(candidates))
    if cap <= 0:
        return []

    picker = _DigestPicker(candidates, cap, now)
    picker.pick()
    return [candidate.opportunity for candidate in _date_seeded_shuffle(picker.selected, now)]


class _DigestPicker:
    """Fills up to `cap` slots from candidates that arrive strongest first.

    The order of picks, each step only filling slots the earlier ones left:
    1. the best row of the closest deadline day;
    2. reputed organisers, up to HACKATHON_DIGEST_REPUTED_RESERVE;
    3. one row per deadline day, in _spread_days order;
    4. repeated deadline days, only when there are fewer days than slots.
    A source may hold at most HACKATHON_DIGEST_MAX_PER_SOURCE slots, and after
    the first pick the biggest source must leave room for up to two rows from
    the others. Steps 3 and 4 relax those source rules as a last resort.
    """

    def __init__(self, candidates: list[_DigestCandidate], cap: int, now: datetime) -> None:
        self.candidates = candidates
        self.cap = cap
        self.now = now

        self.buckets: dict[int | None, list[_DigestCandidate]] = defaultdict(list)
        for candidate in candidates:
            self.buckets[self._day(candidate)].append(candidate)

        self.day_order = _spread_days(candidates, cap, now)
        self.day_order.extend(
            day for day in _ordered_days(candidates, now) if day not in self.day_order
        )
        self.distinct_day_count = len(self.buckets)

        source_totals = Counter(_source_key(candidate) for candidate in candidates)
        self.dominant_source = None
        self.required_other_source_slots = 0
        if len(source_totals) > 1:
            self.dominant_source = max(
                source_totals, key=lambda source: (source_totals[source], source)
            )
            other_source_candidates = sum(
                count for source, count in source_totals.items() if source != self.dominant_source
            )
            self.required_other_source_slots = min(2, cap, other_source_candidates)

        self.selected: list[_DigestCandidate] = []
        self.selected_ids: set[int] = set()
        self.selected_days: set[int | None] = set()
        self.selected_source_counts: Counter[str] = Counter()

    def pick(self) -> None:
        # Always spend the first logical slot on the closest deadline bucket.
        # The final email is shuffled later, so this affects inclusion, not
        # rendered order.
        if self.day_order:
            urgent = self._best_candidate(
                self.buckets[self.day_order[0]],
                unique_days=True,
                enforce_source=True,
                protect_other_sources=False,
            )
            if urgent is not None:
                self._add(urgent)

        # Reputed organisers get a reserve, but not at the cost of source
        # diversity. That complaint was measured separately: 360 Unstop rows vs
        # 79 other aggregator rows let Unstop sweep all five slots unless source
        # balance is protected before the reserve spends another dominant-source
        # pick.
        reputed_target = min(
            HACKATHON_DIGEST_REPUTED_RESERVE,
            self.cap,
            sum(1 for candidate in self.candidates if candidate.reputed),
        )
        while sum(1 for candidate in self.selected if candidate.reputed) < reputed_target:
            candidate = self._best_candidate(
                self.candidates,
                unique_days=True,
                enforce_source=True,
                protect_other_sources=True,
                require_reputed=True,
            )
            if candidate is None:
                break
            self._add(candidate)

        self._fill_unique_days(enforce_source=True, protect_other_sources=True)
        if len(self.selected) < self.cap and self.distinct_day_count >= self.cap:
            # If source balance and deadline uniqueness conflict, keep the
            # no-two-deadline-days guarantee and relax source balance before
            # allowing repeated dates.
            self._fill_unique_days(enforce_source=False, protect_other_sources=False)

        if len(self.selected) < self.cap and self.distinct_day_count < self.cap:
            # Existing deferred-repeat behaviour: only repeat a deadline-day
            # once the available distinct buckets genuinely cannot fill the
            # digest. Try the source cap first, then ship a full digest if the
            # dominant source is the only remaining way to fill the last slot.
            self._fill_repeated_days(enforce_source=True)
            self._fill_repeated_days(enforce_source=False)

    def _day(self, candidate: _DigestCandidate) -> int | None:
        return _candidate_day(candidate, self.now)

    def _source_allowed(
        self,
        candidate: _DigestCandidate,
        *,
        enforce_source: bool,
        protect_other_sources: bool,
    ) -> bool:
        if not enforce_source:
            return True

        source = _source_key(candidate)
        if self.selected_source_counts[source] >= HACKATHON_DIGEST_MAX_PER_SOURCE:
            return False

        if (
            protect_other_sources
            and self.dominant_source is not None
            and source == self.dominant_source
        ):
            other_selected = len(self.selected) - self.selected_source_counts[self.dominant_source]
            remaining_after_pick = self.cap - (len(self.selected) + 1)
            if other_selected + remaining_after_pick < self.required_other_source_slots:
                return False

        return True

    def _best_candidate(
        self,
        candidates_to_scan: list[_DigestCandidate],
        *,
        unique_days: bool,
        enforce_source: bool,
        protect_other_sources: bool,
        require_reputed: bool = False,
    ) -> _DigestCandidate | None:
        for candidate in candidates_to_scan:
            opportunity = candidate.opportunity
            if opportunity.id in self.selected_ids:
                continue
            if require_reputed and not candidate.reputed:
                continue
            day = self._day(candidate)
            if unique_days and day in self.selected_days:
                continue
            if not self._source_allowed(
                candidate,
                enforce_source=enforce_source,
                protect_other_sources=protect_other_sources,
            ):
                continue
            return candidate
        return None

    def _add(self, candidate: _DigestCandidate) -> None:
        self.selected.append(candidate)
        self.selected_ids.add(candidate.opportunity.id)
        self.selected_days.add(self._day(candidate))
        self.selected_source_counts[_source_key(candidate)] += 1

    def _fill_unique_days(self, *, enforce_source: bool, protect_other_sources: bool) -> None:
        for day in self.day_order:
            if len(self.selected) >= self.cap:
                break
            if day in self.selected_days:
                continue
            candidate = self._best_candidate(
                self.buckets[day],
                unique_days=True,
                enforce_source=enforce_source,
                protect_other_sources=protect_other_sources,
            )
            if candidate is not None:
                self._add(candidate)

    def _fill_repeated_days(self, *, enforce_source: bool) -> None:
        for candidate in self.candidates:
            if len(self.selected) >= self.cap:
                break
            if candidate.opportunity.id in self.selected_ids:
                continue
            if not self._source_allowed(
                candidate,
                enforce_source=enforce_source,
                protect_other_sources=enforce_source,
            ):
                continue
            self._add(candidate)


def _date_seeded_shuffle(selected: list[_DigestCandidate], now: datetime) -> list[_DigestCandidate]:
    """Shuffle the picks with a seed from the UTC date of `now`.

    The same day always gives the same order. If the shuffle leaves picks with
    more than one deadline day in deadline order, the list is rotated by one so
    it never reads as sorted by deadline.
    """
    rng = random.Random(
        (now if now.tzinfo else now.replace(tzinfo=timezone.utc))
        .astimezone(timezone.utc)
        .date()
        .toordinal()
    )
    rng.shuffle(selected)
    if len({_candidate_day(candidate, now) for candidate in selected}) > 1 and [
        _candidate_day(candidate, now) for candidate in selected
    ] == sorted((_candidate_day(candidate, now) for candidate in selected), key=_day_sort_key):
        selected = selected[1:] + selected[:1]
    return selected
