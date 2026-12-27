"""Opt-in reminders for a reader's own tasks and watched programmes (N02).

They travel inside the closing-soon email, so they add no message on a day that
already has one. Each item and date is announced once: the in-app row is the
record, and the outbox checks it again just before delivery. A date that moves
is a new row. Saved listings are left to the closing-soon selection itself.
"""

from datetime import datetime
from html import escape

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from core import models
from core.career_calendar import Entry, reminder_entries, reminders_enabled
from core.config import get_settings
from core.email_components import BODY_FONT, BORDER, BRAND, INK, MUTED, TABLE, section
from core.hiring_calendar import calendar_zone

REMINDER_TYPE = "career_reminder"


def collect_career_reminders(
    session: Session, user: models.User, now: datetime
) -> list[tuple[models.Notification, Entry]]:
    """Record each reminder once and return those whose email is still owed."""
    if not reminders_enabled(user):
        return []
    live = {(entry.uid, entry.date_key): entry for entry in reminder_entries(session, user, now)}
    if not live:
        return []
    existing = {
        ((row.meta or {}).get("uid"), (row.meta or {}).get("date")): row
        for row in session.scalars(
            select(models.Notification).where(
                models.Notification.user_id == user.id,
                models.Notification.type == REMINDER_TYPE,
                tuple_(
                    models.Notification.meta["uid"].as_string(),
                    models.Notification.meta["date"].as_string(),
                ).in_(list(live)),
            )
        )
    }
    pending = []
    for key, entry in live.items():
        row = existing.get(key)
        if row is None:
            row = models.Notification(
                user_id=user.id,
                type=REMINDER_TYPE,
                channel="in_app",
                status="sent",
                sent_at=now,
                meta={
                    "uid": entry.uid,
                    "date": entry.date_key,
                    "kind": entry.kind,
                    "title": entry.title,
                    "when": when_text(entry),
                    "programme_slug": entry.programme_slug,
                    "task_id": entry.task_id,
                    "email_pending": True,
                },
            )
            session.add(row)
        elif not (row.meta or {}).get("emailed_at"):
            # Unticked, watched again or switched back on before any email went out.
            row.meta = {**(row.meta or {}), "email_pending": True}
        if row.meta.get("email_pending"):
            pending.append((row, entry))
    session.flush()
    return pending


def when_text(entry: Entry) -> str:
    day = f"{entry.on.day} {entry.on:%b %Y}"
    if entry.at is None:
        return day
    local = entry.at.astimezone(calendar_zone(entry.timezone))
    zone = {"Asia/Kolkata": "IST", "Etc/GMT+12": "AoE", None: "IST"}.get(
        entry.timezone, local.tzname()
    )
    return f"{day}, {local:%H:%M} {zone}"


def reminder_copy(meta: dict) -> tuple[str, str]:
    """In-app title and body."""
    if meta.get("kind") == "task":
        return "Your task is due soon", f"‘{meta.get('title')}’ is due on {meta.get('when')}."
    return (
        "A programme you watch closes soon",
        f"‘{meta.get('title')}’ closes on {meta.get('when')}.",
    )


def render_career_reminders(entries: list[Entry]) -> tuple[str, str]:
    if not entries:
        return "", ""
    site = get_settings().site_url.rstrip("/")
    cards, plain = [], []
    for entry in entries:
        verb = "Due" if entry.kind == "task" else "Closes"
        detail = f"{verb} {when_text(entry)}"
        context = entry.context or ""
        if context and entry.kind == "task":
            context = f"For {context}"
        url = f"{site}{entry.path}"
        cards.append(
            f'<table {TABLE} width="100%" style="border:1px solid {BORDER};'
            'border-radius:10px;margin:0 0 12px"><tr><td style="padding:18px;'
            f'{BODY_FONT}color:{INK};font-size:14px;line-height:21px">'
            f'<a href="{escape(url, quote=True)}" style="color:{BRAND};font-weight:700">'
            f"{escape(entry.title)}</a>"
            f'<p style="margin:8px 0">{escape(detail)}</p>'
            + (f'<p style="color:{MUTED};margin:8px 0">{escape(context)}</p>' if context else "")
            + "</td></tr></table>"
        )
        plain.append("\n".join(part for part in (entry.title, detail, context, url) if part))
    heading = "On your career calendar"
    return section(heading, len(cards), "".join(cards)), heading + "\n\n" + "\n\n".join(plain)
