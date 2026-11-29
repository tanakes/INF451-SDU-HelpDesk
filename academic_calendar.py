"""SDU academic calendar defaults for deadline reminders.

The live page is the primary source. A bundled snapshot keeps the bot usable when
sdu.edu.kz is unreachable or its markup changes. Only the student timetable
(headings that include a year) is parsed; staff-only tables are ignored.
"""
from __future__ import annotations

import hashlib
import html as html_mod
import json
import os
import re
from datetime import date, datetime, timezone

import httpx

CALENDAR_URL = "https://sdu.edu.kz/en/academic-calendar/"
SNAPSHOT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "academic_calendar_defaults.json")

_SEMESTER_HEADING_RE = re.compile(
    r"<h[1-4][^>]*>\s*((?:Fall|Spring|Summer)\s+semester\s+\d{4})\s*</h[1-4]>",
    re.IGNORECASE,
)
# The summer semester is rendered as an Elementor toggle title, not a heading.
_TOGGLE_SEMESTER_HEADING_RE = re.compile(
    r"<a[^>]*class=[\"'][^\"']*elementor-toggle-title[^\"']*[\"'][^>]*>\s*"
    r"((?:Fall|Spring|Summer)\s+semester\s+\d{4})\s*</a>",
    re.IGNORECASE,
)
_ANY_H2_RE = re.compile(r"<h2[^>]*>([\s\S]*?)</h2>", re.IGNORECASE)
_EVENT_RE = re.compile(
    r"<p[^>]*>\s*<strong>\s*([^<]+?)\s*</strong>\s*<\s*br\s*/?\s*>\s*([\s\S]*?)</p>",
    re.IGNORECASE,
)
_NUM_DATE_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
_MONTHS = {
    name: number
    for number, name in enumerate(
        [
            "january", "february", "march", "april", "may", "june",
            "july", "august", "september", "october", "november", "december",
        ],
        start=1,
    )
}
_MONTH_DATE_RE = re.compile(
    r"\b([A-Za-z]+)\s+(\d{1,2})(?:\s*[-–—]\s*(\d{1,2}))?,?\s*(\d{4})\b",
    re.IGNORECASE,
)


def _clean(value: str) -> str:
    return " ".join(html_mod.unescape(re.sub(r"<[^>]+>", " ", value)).split()).strip()


def _parse_dates(raw: str) -> list[date]:
    """Extract dates from a calendar date cell and return them in document order."""
    text = re.sub(r"\([^)]*\)", " ", raw)
    found: list[tuple[int, date]] = []
    for match in _NUM_DATE_RE.finditer(text):
        try:
            found.append((match.start(), date(int(match.group(3)), int(match.group(2)), int(match.group(1)))))
        except ValueError:
            continue
    for match in _MONTH_DATE_RE.finditer(text):
        month = _MONTHS.get(match.group(1).lower())
        if not month:
            continue
        year = int(match.group(4))
        try:
            found.append((match.start(2), date(year, month, int(match.group(2)))))
            if match.group(3):
                found.append((match.start(3), date(year, month, int(match.group(3)))))
        except ValueError:
            continue
    return [value for _, value in sorted(found, key=lambda item: item[0])]


def _source_key(semester: str, start_date: str, due_date: str, title: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
    seed = f"{semester}|{start_date}|{due_date}|{normalized}".encode("utf-8")
    return hashlib.sha1(seed).hexdigest()[:12]


def parse_calendar(html_text: str) -> dict:
    """Parse the calendar HTML into semester-labelled deadline defaults."""
    text = re.sub(r"<script[\s\S]*?</script>", " ", html_text or "", flags=re.IGNORECASE)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.IGNORECASE)

    headings = [(m.start(), _clean(m.group(1))) for m in _SEMESTER_HEADING_RE.finditer(text)]
    headings.extend(
        (m.start(), _clean(m.group(1)))
        for m in _TOGGLE_SEMESTER_HEADING_RE.finditer(text)
    )
    headings.sort(key=lambda item: item[0])
    if not headings:
        return {"semesters": [], "events": []}

    # The staff tables start at the next h2 after the year-labelled student tables.
    student_end = len(text)
    for heading in _ANY_H2_RE.finditer(text):
        if heading.start() > headings[-1][0]:
            student_end = heading.start()
            break
    headings = [(start, name) for start, name in headings if start < student_end]

    events: list[dict] = []
    seen: set[tuple[str, str, str]] = set()

    for index, (start, semester) in enumerate(headings):
        end = headings[index + 1][0] if index + 1 < len(headings) else student_end
        section = text[start:end]
        for date_cell, title_cell in _EVENT_RE.findall(section):
            date_text = _clean(date_cell)
            title = _clean(title_cell)
            dates = _parse_dates(date_text)
            if not title or not dates:
                continue
            start_date = dates[0].isoformat()
            due_date = dates[-1].isoformat()
            normalized = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
            dedupe_key = (start_date, due_date, normalized)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            events.append({
                "title": title,
                "date_text": date_text,
                "start_date": start_date,
                "due_date": due_date,
                "semester": semester,
                "source_key": _source_key(semester, start_date, due_date, title),
            })

    events.sort(key=lambda event: (
        event.get("start_date", ""),
        event.get("due_date", ""),
        event.get("semester", ""),
        event.get("title", ""),
    ))
    return {
        "semesters": [name for _, name in headings],
        "events": events,
    }


def load_snapshot() -> dict:
    """Load the bundled fallback snapshot."""
    try:
        with open(SNAPSHOT_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {"source": "snapshot", "semesters": [], "events": []}
    if not isinstance(data, dict):
        return {"source": "snapshot", "semesters": [], "events": []}
    return {
        "source": "snapshot",
        "semesters": list(data.get("semesters") or []),
        "events": list(data.get("events") or []),
    }


def load_defaults(timeout: float = 12.0) -> dict:
    """Fetch the live calendar, falling back to the bundled snapshot."""
    try:
        response = httpx.get(CALENDAR_URL, timeout=timeout, follow_redirects=True)
        response.raise_for_status()
        parsed = parse_calendar(response.text)
        if parsed["events"]:
            return {"source": "live", **parsed}
    except Exception:
        pass
    return load_snapshot()


def current_semester(events: list[dict], now: datetime | None = None) -> str:
    """Return the semester around today, otherwise the next upcoming one."""
    if not events:
        return ""
    now_date = (now or datetime.now(timezone.utc)).date()
    semesters: dict[str, list[date]] = {}
    for event in events:
        try:
            due = date.fromisoformat(str(event.get("start_date") or event["due_date"]))
        except (KeyError, ValueError, TypeError):
            continue
        semesters.setdefault(event.get("semester", ""), []).append(due)
    ranked = []
    for name, dates in semesters.items():
        ranked.append((min(dates), max(dates), name))
    for first, last, name in ranked:
        if first <= now_date <= last:
            return name
    future = [(first, name) for first, _, name in ranked if first >= now_date]
    if future:
        return min(future)[1]
    return max(ranked)[2]
