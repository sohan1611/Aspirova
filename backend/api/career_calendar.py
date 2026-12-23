"""The reader's private calendar, preparation tasks and calendar link (N02, N06).

Everything here belongs to one signed-in reader except two routes: the public
source tasks of a programme, and the secret-link feed, whose token is the
authorisation. The token is stored only as a hash and is kept out of our logs.
"""

import hashlib
import logging
import re
import secrets
import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, selectinload

from api.auth import get_current_user
from api.deps import get_db
from api.middleware import client_ip
from core import career_calendar, models
from core.config import get_settings
from core.hiring_calendar import IST
from core.programme_requirements import SourceTask, source_tasks
from core.programme_watches import programme_state
from core.ratelimit import check_rate_limit
from core.redis_client import get_redis


class CareerCalendarRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except ProgrammingError as exc:
                if getattr(exc.orig, "sqlstate", None) != "42P01":
                    raise
                raise HTTPException(
                    status_code=503, detail="Calendar temporarily unavailable"
                ) from None

        return handle


router = APIRouter(route_class=CareerCalendarRoute)

MAX_OWN_TASKS_PER_EDITION = 30
MAX_ITEMS_PER_USER = 300
FEED_REQUESTS_PER_TOKEN = 30
FEED_REQUESTS_PER_IP = 300
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_FEED_PATH = re.compile(r"/career-calendar/feed/", re.IGNORECASE)
_LOG_WORD = re.compile(r"[^\s\"']+")


def _redact_feed_path(value: str) -> str:
    # Recognize both the decoded ASGI path and percent-encoded request targets.
    def redact(match: re.Match[str]) -> str:
        word = match[0]
        decoded = unquote(word)
        path = _FEED_PATH.search(decoded)
        return f"{decoded[:path.end()]}[redacted]" if path else word

    return _LOG_WORD.sub(redact, value)


class FeedTokenFilter(logging.Filter):
    """Uvicorn logs the request target, and this address is itself the secret."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _redact_feed_path(value) if isinstance(value, str) else value
                for value in record.args
            )
        if isinstance(record.msg, str):
            record.msg = _redact_feed_path(record.msg)
        return True


for _name in ("uvicorn.access", "uvicorn.error"):
    logging.getLogger(_name).addFilter(FeedTokenFilter())


# --- Schemas ---------------------------------------------------------------

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class CalendarEntry(BaseModel):
    id: str
    kind: Literal["opens", "closes", "listing", "task"]
    title: str
    context: str | None
    date: date
    at: datetime | None
    timezone: str | None
    precision: Literal["day", "minute"]
    past: bool
    path: str
    programme_slug: str | None
    edition_year: int | None
    opportunity_slug: str | None
    task_id: int | None
    source_key: str | None


class UndatedEntry(BaseModel):
    id: str
    kind: Literal["programme", "listing"]
    title: str
    reason: Literal["estimate", "month", "rolling", "not_announced", "no_deadline"]
    month: str | None
    programme_slug: str | None
    opportunity_slug: str | None
    context: str | None


class FeedStatus(BaseModel):
    created_at: datetime | None


class CreatedFeed(BaseModel):
    created_at: datetime
    url: str


class ReplaceFeed(BaseModel):
    created_at: datetime


class CareerCalendarResponse(BaseModel):
    items: list[CalendarEntry]
    undated: list[UndatedEntry]
    reminders_enabled: bool
    feed: FeedStatus


class PreparationTask(BaseModel):
    id: int | None = None
    key: str | None = None
    kind: Literal["document", "skill", "eligibility", "own"]
    label: str
    basis: Literal["official", "suggested", "own"]
    detail: str | None = None
    source_url: str | None = None
    reviewed_on: str | None = None
    note: str | None = None
    due_on: date | None = None
    done: bool = False
    updated_since_done: bool = False
    withdrawn: bool = False


class PreparationList(BaseModel):
    programme_slug: str
    programme_name: str
    edition_year: int
    tasks: list[PreparationTask]


class TaskChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=2000)
    due_on: date | None = Field(default=None, ge=date(2020, 1, 1), le=date(2100, 12, 31))
    done: bool | None = None

    @field_validator("note")
    @classmethod
    def _blank_note(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Note contains a null character")
        return (value or "").strip() or None


class NewTask(TaskChanges):
    title: Title

    @field_validator("title")
    @classmethod
    def _valid_title(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Title contains a null character")
        return value


class OwnTaskChanges(NewTask):
    title: Title | None = None


# --- Helpers ---------------------------------------------------------------


async def enforce_planning_write_limit(
    user: models.User = Depends(get_current_user),
) -> models.User:
    result = await check_rate_limit(
        get_redis(),
        bucket="career_planning_write",
        identifier=str(user.id),
        max_requests=get_settings().rate_limit_user_career_planning_write_per_minute,
        window_seconds=60,
    )
    if not result.allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many requests",
            headers={"Retry-After": str(result.retry_after_seconds)},
        )
    return user


def _lock_user(db: Session, user: models.User) -> None:
    # NO KEY UPDATE serializes writes without conflicting with auth's KEY SHARE.
    locked = db.scalar(
        select(models.User.id)
        .where(models.User.id == user.id, models.User.deleted_at.is_(None))
        .with_for_update(key_share=True)
    )
    if locked is None:
        raise HTTPException(status_code=401, detail="account_deleted")


def _programme_edition(
    db: Session, slug: str, year: int, *, owner_id: uuid.UUID | None = None
) -> models.Programme:
    programme = db.scalar(
        select(models.Programme)
        .options(selectinload(models.Programme.editions))
        .where(models.Programme.slug == slug)
    )
    if programme is None or (not programme.is_active and owner_id is None):
        raise HTTPException(status_code=404, detail="Programme not found")
    if programme.is_active:
        # Standing rules publish cycles that have no stored edition yet.
        state = programme_state(programme, now=datetime.now(IST))
        years = {edition.year for edition in programme.editions}
        if year in years | {window["year"] for window in state["windows"]}:
            return programme
    if owner_id is not None and 2000 <= year <= 2100:
        saved = db.scalar(
            select(models.PreparationItem.id)
            .where(
                models.PreparationItem.user_id == owner_id,
                models.PreparationItem.programme_id == programme.id,
                models.PreparationItem.edition_year == year,
            )
            .limit(1)
        )
        if saved is not None:
            return programme
    raise HTTPException(status_code=404, detail="Programme edition not found")


def _source_task(source: SourceTask | None, item: models.PreparationItem | None) -> PreparationTask:
    done = item is not None and item.done_at is not None
    own_state = {
        "id": item.id if item else None,
        "note": item.note if item else None,
        "due_on": item.due_on if item else None,
        "done": done,
    }
    if source is None:
        # The reader's note outlives the source task it was written on.
        return PreparationTask(
            key=item.source_key,
            kind="document",
            label=item.title,
            basis="suggested",
            withdrawn=True,
            **own_state,
        )
    return PreparationTask(
        key=source.key,
        kind=source.kind,
        label=source.label,
        basis=source.basis,
        detail=source.detail,
        source_url=source.source_url,
        reviewed_on=source.reviewed_on,
        updated_since_done=done and item.seen_source_hash != source.content_hash,
        **own_state,
    )


def _own_task(item: models.PreparationItem) -> PreparationTask:
    return PreparationTask(
        id=item.id,
        kind="own",
        label=item.title,
        basis="own",
        note=item.note,
        due_on=item.due_on,
        done=item.done_at is not None,
    )


def _apply(item: models.PreparationItem, changes: TaskChanges, now: datetime) -> None:
    sent = changes.model_fields_set
    if "note" in sent:
        item.note = changes.note
    if "due_on" in sent:
        item.due_on = changes.due_on
    if "done" in sent and changes.done is not None:
        item.done_at = (item.done_at or now) if changes.done else None
    item.updated_at = now


def _check_total(db: Session, user: models.User) -> None:
    total = db.scalar(
        select(func.count())
        .select_from(models.PreparationItem)
        .where(models.PreparationItem.user_id == user.id)
    )
    if total >= MAX_ITEMS_PER_USER:
        raise HTTPException(
            status_code=409, detail=f"Checklist limit of {MAX_ITEMS_PER_USER} reached"
        )


def _forget_reminders(db: Session, user: models.User, item_id: int) -> None:
    """A deleted task's words must not live on in the notification list."""
    db.execute(
        delete(models.Notification).where(
            models.Notification.user_id == user.id,
            models.Notification.type == "career_reminder",
            models.Notification.meta["task_id"].as_integer() == item_id,
        )
    )


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


# --- Calendar --------------------------------------------------------------


@router.get("/career-calendar", response_model=CareerCalendarResponse)
def get_career_calendar(
    response: Response,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
) -> CareerCalendarResponse:
    _private(response)
    now = datetime.now(UTC)
    calendar = career_calendar.collect(db, user.id, now)
    return CareerCalendarResponse(
        items=[
            CalendarEntry(
                id=entry.uid,
                kind=entry.kind,
                title=entry.title,
                context=entry.context,
                date=entry.on,
                at=entry.at,
                timezone=entry.timezone,
                precision="minute" if entry.at else "day",
                past=career_calendar.is_past(entry, now),
                path=entry.path,
                programme_slug=entry.programme_slug,
                edition_year=entry.edition_year,
                opportunity_slug=entry.opportunity_slug,
                task_id=entry.task_id,
                source_key=entry.source_key,
            )
            for entry in calendar.entries
            # Past windows and deadlines need no action; an overdue task still does.
            if not entry.cancelled
            and (entry.kind == "task" or not career_calendar.is_past(entry, now))
        ],
        undated=[
            UndatedEntry(
                id=item.uid,
                kind=item.kind,
                title=item.title,
                reason=item.reason,
                month=item.month,
                programme_slug=item.programme_slug,
                opportunity_slug=item.opportunity_slug,
                context=item.context,
            )
            for item in calendar.undated
        ],
        reminders_enabled=career_calendar.reminders_enabled(user),
        feed=FeedStatus(
            created_at=db.scalar(
                select(models.CalendarFeed.created_at).where(models.CalendarFeed.user_id == user.id)
            )
        ),
    )


# --- Preparation tasks -----------------------------------------------------


@router.get("/programme/{slug}/preparation", response_model=PreparationList)
def get_source_tasks(
    slug: str, year: int = Query(ge=2000, le=2100), db: Session = Depends(get_db)
) -> PreparationList:
    """Public: only what the source says, with nobody's ticks or notes."""
    programme = _programme_edition(db, slug, year)
    return PreparationList(
        programme_slug=programme.slug,
        programme_name=programme.name,
        edition_year=year,
        tasks=[_source_task(task, None) for task in source_tasks(programme, year)],
    )


@router.get("/career-calendar/programmes/{slug}/{year}", response_model=PreparationList)
def get_preparation(
    slug: str,
    year: int,
    response: Response,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
) -> PreparationList:
    _private(response)
    programme = _programme_edition(db, slug, year, owner_id=user.id)
    items = db.scalars(
        select(models.PreparationItem)
        .where(
            models.PreparationItem.user_id == user.id,
            models.PreparationItem.programme_id == programme.id,
            models.PreparationItem.edition_year == year,
        )
        .order_by(models.PreparationItem.created_at, models.PreparationItem.id)
    ).all()
    by_key = {item.source_key: item for item in items if item.source_key is not None}
    sources = source_tasks(programme, year) if programme.is_active else []
    known = {task.key for task in sources}
    return PreparationList(
        programme_slug=programme.slug,
        programme_name=programme.name,
        edition_year=year,
        tasks=[
            *(_source_task(task, by_key.get(task.key)) for task in sources),
            *(_source_task(None, item) for key, item in by_key.items() if key not in known),
            *(_own_task(item) for item in items if item.source_key is None),
        ],
    )


@router.put("/career-calendar/programmes/{slug}/{year}/{key}", response_model=PreparationTask)
def update_source_task(
    slug: str,
    year: int,
    key: str,
    changes: TaskChanges,
    response: Response,
    db: Session = Depends(get_db),
    user: models.User = Depends(enforce_planning_write_limit),
) -> PreparationTask:
    """Save the reader's tick, note or date on one source task."""
    _private(response)
    _lock_user(db, user)
    programme = _programme_edition(db, slug, year, owner_id=user.id)
    sources = source_tasks(programme, year) if programme.is_active else []
    source = next((task for task in sources if task.key == key), None)
    item = db.scalar(
        select(models.PreparationItem).where(
            models.PreparationItem.user_id == user.id,
            models.PreparationItem.programme_id == programme.id,
            models.PreparationItem.edition_year == year,
            models.PreparationItem.source_key == key,
        )
    )
    if source is None and item is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if item is None:
        _check_total(db, user)
        item = models.PreparationItem(
            user_id=user.id,
            programme_id=programme.id,
            edition_year=year,
            source_key=key,
            title=source.label,
        )
        db.add(item)
    _apply(item, changes, datetime.now(UTC))
    if source is not None:
        item.title = source.label
        if changes.done or item.done_at is None:
            item.seen_source_hash = source.content_hash
    if item.note is None and item.due_on is None and item.done_at is None:
        # Nothing of the reader's is left, so keep no row about them.
        db.flush()
        _forget_reminders(db, user, item.id)
        db.delete(item)
        db.commit()
        if source is None:
            return PreparationTask(
                key=key, kind="document", label=item.title, basis="suggested", withdrawn=True
            )
        return _source_task(source, None)
    db.flush()
    task = _source_task(source, item)
    db.commit()
    return task


@router.post(
    "/career-calendar/programmes/{slug}/{year}", response_model=PreparationTask, status_code=201
)
def add_own_task(
    slug: str,
    year: int,
    task: NewTask,
    response: Response,
    db: Session = Depends(get_db),
    user: models.User = Depends(enforce_planning_write_limit),
) -> PreparationTask:
    _private(response)
    programme = _programme_edition(db, slug, year)
    _lock_user(db, user)
    _check_total(db, user)
    own = db.scalar(
        select(func.count())
        .select_from(models.PreparationItem)
        .where(
            models.PreparationItem.user_id == user.id,
            models.PreparationItem.programme_id == programme.id,
            models.PreparationItem.edition_year == year,
            models.PreparationItem.source_key.is_(None),
        )
    )
    if own >= MAX_OWN_TASKS_PER_EDITION:
        raise HTTPException(
            status_code=409,
            detail=f"Limit of {MAX_OWN_TASKS_PER_EDITION} own tasks for one programme reached",
        )
    item = models.PreparationItem(
        user_id=user.id, programme_id=programme.id, edition_year=year, title=task.title
    )
    _apply(item, task, datetime.now(UTC))
    db.add(item)
    db.flush()
    result = _own_task(item)
    db.commit()
    return result


def _own_item(db: Session, user: models.User, task_id: int) -> models.PreparationItem:
    item = None
    if 0 < task_id < 2**63:
        item = db.scalar(
            select(models.PreparationItem).where(
                models.PreparationItem.id == task_id,
                models.PreparationItem.user_id == user.id,
                models.PreparationItem.source_key.is_(None),
            )
        )
    if item is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return item


@router.patch("/career-calendar/tasks/{task_id}", response_model=PreparationTask)
def update_own_task(
    task_id: int,
    changes: OwnTaskChanges,
    response: Response,
    db: Session = Depends(get_db),
    user: models.User = Depends(enforce_planning_write_limit),
) -> PreparationTask:
    _private(response)
    _lock_user(db, user)
    item = _own_item(db, user, task_id)
    if changes.title is not None:
        item.title = changes.title
    _apply(item, changes, datetime.now(UTC))
    task = _own_task(item)
    db.commit()
    return task


@router.delete("/career-calendar/tasks/{task_id}", status_code=204)
def delete_own_task(
    task_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(enforce_planning_write_limit),
) -> Response:
    _lock_user(db, user)
    item = _own_item(db, user, task_id)
    _forget_reminders(db, user, item.id)
    db.delete(item)
    db.commit()
    return Response(status_code=204)


# --- Private calendar link -------------------------------------------------


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@router.post("/career-calendar/feed", response_model=CreatedFeed)
def create_feed(
    response: Response,
    replace: ReplaceFeed | None = None,
    db: Session = Depends(get_db),
    user: models.User = Depends(enforce_planning_write_limit),
) -> CreatedFeed:
    """Create or replace the link. The full address is returned only this once."""
    _private(response)
    token, now = secrets.token_urlsafe(32), datetime.now(UTC)
    values = {"token_hash": _token_hash(token), "created_at": now}
    if replace is None:
        statement = (
            insert(models.CalendarFeed)
            .values(user_id=user.id, **values)
            .on_conflict_do_nothing(index_elements=["user_id"])
        )
    else:
        statement = (
            update(models.CalendarFeed)
            .where(
                models.CalendarFeed.user_id == user.id,
                models.CalendarFeed.created_at == replace.created_at,
            )
            .values(**values)
        )
    if db.scalar(statement.returning(models.CalendarFeed.user_id)) is None:
        raise HTTPException(status_code=409, detail="Your calendar link changed. Reload the page")
    db.commit()
    base = get_settings().api_base_url.rstrip("/")
    return CreatedFeed(created_at=now, url=f"{base}/career-calendar/feed/{token}.ics")


@router.delete("/career-calendar/feed", status_code=204)
def revoke_feed(
    db: Session = Depends(get_db),
    user: models.User = Depends(enforce_planning_write_limit),
) -> Response:
    db.execute(delete(models.CalendarFeed).where(models.CalendarFeed.user_id == user.id))
    db.commit()
    return Response(status_code=204)


async def enforce_feed_limit(token: str, request: Request) -> None:
    for bucket, identifier, limit in (
        ("career_feed_ip", client_ip(request), FEED_REQUESTS_PER_IP),
        # Calendar services fetch many readers' links from the same addresses.
        ("career_feed_token", _token_hash(token), FEED_REQUESTS_PER_TOKEN),
    ):
        result = await check_rate_limit(
            get_redis(),
            bucket=bucket,
            identifier=identifier,
            max_requests=limit,
            window_seconds=60,
        )
        if not result.allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many requests",
                headers={"Retry-After": str(result.retry_after_seconds)},
            )


@router.get("/career-calendar/feed/{token}.ics", dependencies=[Depends(enforce_feed_limit)])
def read_feed(token: str, request: Request, db: Session = Depends(get_db)) -> Response:
    user_id = None
    if _TOKEN.fullmatch(token):
        user_id = db.scalar(
            select(models.CalendarFeed.user_id)
            .join(models.User, models.User.id == models.CalendarFeed.user_id)
            .where(
                models.CalendarFeed.token_hash == _token_hash(token),
                models.User.deleted_at.is_(None),
            )
            .with_for_update(read=True, key_share=True, of=models.User)
        )
    if user_id is None:
        # One answer for unknown, malformed, replaced and turned-off links.
        raise HTTPException(status_code=404, detail="Not found")
    calendar = career_calendar.collect(db, user_id, datetime.now(UTC))
    body = career_calendar.build_feed(calendar.entries)
    # Revision stamps move on every crawl; only what the reader sees is identity.
    visible = "\r\n".join(
        line for line in body.split("\r\n") if not line.startswith(("DTSTAMP:", "LAST-MODIFIED:"))
    )
    etag = f'W/"{hashlib.sha256(visible.encode()).hexdigest()[:32]}"'
    headers = {
        "Cache-Control": "private, no-store",
        "ETag": etag,
        "X-Robots-Tag": "noindex, nofollow",
        "Referrer-Policy": "no-referrer",
    }
    validators = {
        value.strip().removeprefix("W/")
        for value in request.headers.get("if-none-match", "").split(",")
    }
    if "*" in validators or etag.removeprefix("W/") in validators:
        return Response(status_code=304, headers=headers)
    return Response(
        content=body,
        media_type="text/calendar",
        headers={**headers, "Content-Disposition": 'inline; filename="aspirova.ics"'},
    )


@router.get("/career-calendar/feed/{token:path}", dependencies=[Depends(enforce_feed_limit)])
def invalid_feed() -> None:
    raise HTTPException(status_code=404, detail="Not found")
