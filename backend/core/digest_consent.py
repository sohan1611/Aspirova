"""Whether a reader has agreed to the opportunity digest.

``notification_prefs["daily_digest"]`` holds the answer. True is yes, False is no,
and a missing value means the reader has never answered. Until 24 December 2026
nobody was asked, and a missing value was treated as yes.

Now a missing value depends on the account's age:

* An account created before ``ASK_FROM`` keeps its digest for ``REPLY_WINDOW``. Each
  digest carries a "Keep sending me this" button, and stops when the window ends.
* A newer account gets no digest until it says yes on the site.

Other emails keep their own preferences and are not affected.
"""

from datetime import UTC, date, datetime, timedelta
from html import escape

from core import models
from core.email_components import BORDER, INK, NEUTRAL, TABLE, button
from core.timeutil import as_utc
from core.unsubscribe import signed_url

PREFERENCE = "daily_digest"
ASK_FROM = datetime(2026, 12, 24, tzinfo=UTC)
REPLY_WINDOW = timedelta(days=30)

# Signed separately from the unsubscribe key, so neither link can do the other's job.
KEEP_TOKEN_KEY = "keep_daily_digest"
KEEP_PATH = "/notifications/keep-digest"

# The digest's only <h1> is the layout's title. Everything crawled is escaped.
_AFTER_TITLE = "</h1>"


def digest_answer(user: models.User) -> bool | None:
    """True for yes, False for no, None if the reader has never answered."""
    prefs = user.notification_prefs
    answer = prefs.get(PREFERENCE) if isinstance(prefs, dict) else None
    return answer if isinstance(answer, bool) else None


def _joined_before_asking(user: models.User) -> bool:
    return user.created_at is None or as_utc(user.created_at) < ASK_FROM


def wants_digest(user: models.User, now: datetime) -> bool:
    answer = digest_answer(user)
    if answer is not None:
        return answer
    return _joined_before_asking(user) and as_utc(now) < ASK_FROM + REPLY_WINDOW


def answer_by(user: models.User, now: datetime) -> date | None:
    """The last day an unanswered digest is sent, or None if no date applies."""
    if digest_answer(user) is not None or not wants_digest(user, now):
        return None
    return (ASK_FROM + REPLY_WINDOW - timedelta(days=1)).date()


def with_keep_question(html: str, text: str, user: models.User, now: datetime) -> tuple[str, str]:
    """Ask a reader who never answered, at the top of the digest they already get."""
    last_day = answer_by(user, now)
    url = signed_url(KEEP_PATH, user.id, KEEP_TOKEN_KEY) if last_day else ""
    if not url:
        return html, text
    question = "Do you still want this email?"
    detail = (
        "We now ask before sending the digest. To keep it, press the button by "
        f"{last_day.day} {last_day:%B}. If you do nothing, it will stop after that."
    )
    label = "Keep sending me this"
    panel_bg, _ = NEUTRAL
    panel = (
        f'<table {TABLE} width="100%" style="margin:0 0 20px"><tr>'
        f'<td class="em-card" bgcolor="{panel_bg}" style="background-color:{panel_bg};'
        f'border:1px solid {BORDER};border-radius:12px;padding:16px">'
        f'<p class="em-ink" style="color:{INK};font-size:16px;font-weight:700;'
        f'line-height:24px;margin:0 0 4px">{escape(question)}</p>'
        f'<p class="em-ink" style="color:{INK};font-size:14px;line-height:21px;'
        f'margin:0 0 14px">{escape(detail)}</p>'
        f"{button(label, url)}</td></tr></table>"
    )
    return (
        html.replace(_AFTER_TITLE, _AFTER_TITLE + panel, 1),
        f"{question} {detail}\n{label}: {url}\n\n{text}",
    )
