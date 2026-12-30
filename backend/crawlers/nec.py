"""North Eastern Council's public internship intake table and any detail pages."""

import re
from datetime import datetime
from typing import Any

from crawlers.government import (
    GovernmentAdapter,
    Node,
    application_dates,
    html_tree,
    iso,
    official_url,
    parse_date,
)

LIST_URL = "https://necouncil.gov.in/nec-internship-applications"
MAX_DETAILS = 6


def _intake_table(tree: Node) -> tuple[Node, int, int, int]:
    """The intake table, its column count, and its title and download columns.

    Columns are found by their headings. The council added a "Sl No." column on
    29 December 2026, which broke the earlier fixed positions.
    """
    found = []
    for table in tree.nodes("table"):
        headings = [th.text().lower() for th in table.one("tr").nodes("th")]
        titles = [i for i, h in enumerate(headings) if "title" in h]
        downloads = [i for i, h in enumerate(headings) if "download" in h]
        if len(titles) == len(downloads) == 1 and titles != downloads:
            found.append((table, len(headings), titles[0], downloads[0]))
    if len(found) != 1:
        raise ValueError("missing NEC intake table")
    return found[0]


class NecInternshipsAdapter(GovernmentAdapter):
    source_slug = "nec_internships"

    def collect(self) -> list[dict[str, Any]]:
        tree = html_tree(self.get(LIST_URL).text)
        table, width, title_column, download_column = _intake_table(tree)
        if any("next" in a.attrs.get("rel", "").split() for a in tree.nodes("a")):
            raise ValueError("unexpected NEC pagination")
        rows = [r for r in table.nodes("tr") if r.one("td").tag != "missing"]
        if not rows or len(rows) > MAX_DETAILS:
            raise ValueError("empty/truncated NEC intake table")
        records = []
        seen: set[str] = set()
        for row in rows:
            cells = list(row.nodes("td"))
            if len(cells) != width:
                raise ValueError("malformed NEC intake")
            link = cells[title_column].one("a")
            linked = link.tag != "missing"
            title = (link if linked else cells[title_column]).text()
            if not title or (linked and not link.attrs.get("href")):
                raise ValueError("malformed NEC intake")
            cutoffs = application_dates(title)
            if len(cutoffs) != 1:
                raise ValueError("missing NEC application deadline/detail")
            due = parse_date(cutoffs[0], end=True)
            session = re.search(r"\b(winter|summer)\b", title, re.I)
            if not session:
                raise ValueError("missing/conflicting NEC intake session")
            # Since 29 December 2026 the title is plain text: the table itself is
            # then the notice, and there is no detail page to check it against.
            url, headings = LIST_URL, []
            if linked:
                url = official_url(link.attrs["href"], LIST_URL)
                headings = self._detail_headings(url, due, session[0])
            attachments = [
                official_url(a.attrs["href"], LIST_URL)
                for a in cells[download_column].nodes("a")
                if a.attrs.get("href")
            ]
            # Use the notice's publication directory, never the cutoff year.
            # This also survives an extension into January or a renamed detail
            # slug. If unavailable, retain the official notice path identity.
            published = next(
                (
                    m
                    for attachment in attachments
                    if (m := re.search(r"/files/(\d{4})-\d{2}/", attachment))
                ),
                None,
            )
            if not published and not linked:
                raise ValueError("missing NEC notice identity")
            key = f"{session[0].lower()}-{published[1]}" if published else url.split("/", 3)[-1]
            if key in seen:
                raise ValueError("ambiguous duplicate NEC intake")
            seen.add(key)
            records.append(
                {
                    "external_id": key,
                    "title": title,
                    "company": "North Eastern Council",
                    "url": url,
                    "deadline": iso(due),
                    "confidence": "explicit",
                    "description": title + ". " + cells[download_column].text(),
                    "meta": {
                        "original_dates": {"application_cutoff": cutoffs[0]},
                        "attachments": attachments,
                        "detail_title": headings,
                        "intake_identity_provenance": (
                            "session and notice publication directory"
                            if published
                            else "notice path"
                        ),
                        "posted_at_provenance": "not stated; footer update ignored",
                    },
                }
            )
        self._expected = len(rows)
        return records

    def _detail_headings(self, url: str, due: datetime | None, session: str) -> list[str]:
        """The linked page's headings, once they agree with the table's title."""
        detail = html_tree(self.get(url).text)
        headings = [
            h.text()
            for h in detail.nodes()
            if h.tag in {"h1", "h2"} and "internship" in h.text().lower()
        ]
        detail_cutoffs = [d for h in headings for d in application_dates(h)]
        if not detail_cutoffs:
            raise ValueError("missing NEC application deadline/detail")
        if any(parse_date(d, end=True) != due for d in detail_cutoffs):
            raise ValueError("NEC table/detail cutoff conflict")
        detail_session = re.search(r"\b(winter|summer)\b", " ".join(headings), re.I)
        if not detail_session or session.lower() != detail_session[0].lower():
            raise ValueError("missing/conflicting NEC intake session")
        return headings
