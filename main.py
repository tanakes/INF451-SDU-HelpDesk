"""SDU Help Desk Bot — Telegram webhook server for Render.

Endpoints:
  GET  /               health check
  GET/HEAD /health     readiness check for Render and uptime monitors
  GET  /debug          admin-only env status
  GET  /test_send      admin-only test of _send_message
  GET  /check_deadlines admin-only deadline dispatch
  POST /webhook        Telegram webhook entry point

Env vars:
  BOT_TOKEN, NVIDIA_API_KEY, DATABASE_URL, STAFF_GROUP_CHAT_ID,
  WEBHOOK_SECRET, ADMIN_TOKEN (optional), PORT (set by Render)
"""
from __future__ import annotations

import asyncio
import anyio
import hashlib
import json
import os
import re
import time
from collections import OrderedDict
from functools import partial
from datetime import date, datetime, timedelta, timezone
from threading import Lock

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse
import httpx

import academic_calendar
import knowledge_base
from llm import answer, detect_language
from knowledge_base import (
    find_relevant_docs,
    DOCS,
    write_kb_doc,
    remove_kb_doc,
    list_kb_docs,
    reload_docs,
    resolve_kb_path,
    create_advisor_kb_fact,
    _parse_front_matter,
)
from db import (
    _db_exec,
    _use_db,
    init_schema,
    log_query,
    create_ticket,
    get_profile,
    save_profile,
    list_open_tickets,
    get_ticket,
    resolve_ticket,
    save_session,
    append_session_transcript,
    get_user_state,
    set_user_state,
    clear_user_state,
    get_current_session_id,
    start_new_session,
    save_rating,
    get_ratings,
    get_rating_summary,
    get_rating_details,
    create_deadline,
    list_deadlines,
    delete_deadline,
    delete_deadlines_by_source,
    delete_all_deadlines,
    get_due_unnotified_deadlines,
    mark_deadline_notified,
    list_known_student_chat_ids,
    get_full_analytics,
    get_setting,
    set_setting,
)

app = FastAPI(title="SDU Help Desk Bot")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
STAFF_GROUP_CHAT_ID = os.environ.get("STAFF_GROUP_CHAT_ID", "")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "rnd_sdu_help_desk_bot").lstrip("@")
NVIDIA_API_KEY = os.environ.get("NVIDIA_API_KEY", "")
PORT = int(os.environ.get("PORT", "8000"))
PUBLIC_BASE_URL = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/") or "https://inf451-sdu-helpdesk.onrender.com"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"

TIMEZONE_SETTING_KEY = "timezone"
DEFAULT_TIMEZONE = "+05:00"  # Kazakhstan

CALENDAR_SOURCE = "academic_calendar"
CALENDAR_FINGERPRINT_KEY = "calendar_fingerprint"
CALENDAR_SEMESTER_KEY = "calendar_semester"
CALENDAR_FEED_KEY = "calendar_feed"

PUBLIC_COMMANDS = [
    {"command": "start", "description": "Start the bot and show welcome menu"},
    {"command": "menu", "description": "Show topic menu"},
    {"command": "new", "description": "Start a new chat session"},
    {"command": "profile", "description": "View or set your academic profile"},
    {"command": "advisor", "description": "Escalate to a human advisor"},
    {"command": "rate", "description": "Rate the last bot answer (up/down)"},
    {"command": "my_deadlines", "description": "View upcoming academic deadlines"},
    {"command": "help", "description": "Show help information"},
]
STAFF_COMMANDS = [
    {"command": "tickets", "description": "Show open tickets (staff group only)"},
    {"command": "resolve", "description": "Resolve/answer a ticket (staff group only)"},
    {"command": "kb_edit", "description": "Edit a KB document (staff group only)"},
    {"command": "kb_add", "description": "Add a new KB document/fact (staff group only)"},
    {"command": "kb_remove", "description": "Remove a KB document (staff group only)"},
    {"command": "kb_list", "description": "List KB documents (staff group only)"},
    {"command": "kb_read", "description": "Read a KB document (staff group only)"},
    {"command": "ratings", "description": "Show feedback ratings (staff group only)"},
    {"command": "deadline_add", "description": "Add a deadline reminder in local time (staff group only)"},
    {"command": "set_timezone", "description": "Set the bot timezone (staff group only)"},
    {"command": "deadline_list", "description": "List upcoming deadlines (staff group only)"},
    {"command": "deadline_remove", "description": "Remove a deadline (staff group only)"},
    {"command": "reset_deadlines", "description": "Restore calendar default deadlines (staff group only)"},
    {"command": "stats", "description": "Help desk analytics & reports (staff group only)"},
]
BOT_COMMANDS = PUBLIC_COMMANDS + STAFF_COMMANDS
# The staff group menu should only show commands staff need there.
# Students still keep /my_deadlines in their private-chat menu.
STAFF_GROUP_COMMANDS = [
    command for command in BOT_COMMANDS if command["command"] != "my_deadlines"
]
PAGE_SIZE = 10

_SEEN_UPDATE_IDS: "OrderedDict[int, bool]" = OrderedDict()
_SEEN_MESSAGE_KEYS: "OrderedDict[str, bool]" = OrderedDict()
_SEEN_LOCK = Lock()
_DISPATCH_LOCK = Lock()
_MAX_SEEN = 5000


def _mark_seen(store: "OrderedDict", key, max_size: int = _MAX_SEEN) -> bool:
    with _SEEN_LOCK:
        if key in store:
            return True
        store[key] = True
        while len(store) > max_size:
            store.popitem(last=False)
    return False


def _require_admin(request: Request) -> None:
    expected = ADMIN_TOKEN or WEBHOOK_SECRET
    if not expected:
        raise HTTPException(status_code=503, detail="admin endpoints disabled")
    if request.headers.get("x-admin-token") != expected:
        raise HTTPException(status_code=401, detail="unauthorized")


def register_telegram_commands() -> dict:
    """Register public commands globally and staff commands in the staff group.

    Telegram caches command menus per chat scope, so staff commands must be
    registered with an explicit chat scope to appear in the staff group UI.
    The student-only /my_deadlines command is left out of that scoped menu.
    """
    if not BOT_TOKEN:
        return {"global": "skipped", "staff": "skipped"}

    url = TELEGRAM_API.format(token=BOT_TOKEN, method="setMyCommands")
    result: dict[str, object] = {}

    try:
        resp = httpx.post(url, json={"commands": PUBLIC_COMMANDS}, timeout=15)
        result["global"] = resp.status_code
    except Exception as exc:
        result["global"] = f"error: {type(exc).__name__}"

    try:
        chat_id = int(STAFF_GROUP_CHAT_ID) if STAFF_GROUP_CHAT_ID else None
    except (TypeError, ValueError):
        chat_id = None
    if chat_id is None:
        result["staff"] = "skipped"
    else:
        try:
            resp = httpx.post(
                url,
                json={
                    "commands": STAFF_GROUP_COMMANDS,
                    "scope": {"type": "chat", "chat_id": chat_id},
                },
                timeout=15,
            )
            result["staff"] = resp.status_code
        except Exception as exc:
            result["staff"] = f"error: {type(exc).__name__}"

    return result


# ---------------------------------------------------------------------------
# US-04 Document dispatch manifest
# ---------------------------------------------------------------------------
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "documents", "manifest.json"), "r", encoding="utf-8") as _f:
    _DISPATCH_MANIFEST = json.load(_f)["resources"]

_DISPATCH_BY_ID = {r["id"]: r for r in _DISPATCH_MANIFEST}
_DISPATCH_BY_CATEGORY: dict[str, list[dict]] = {}
for _r in _DISPATCH_MANIFEST:
    _DISPATCH_BY_CATEGORY.setdefault(_r["category"], []).append(_r)


def get_dispatch_resources(category: str | None = None) -> list[dict]:
    if category:
        return _DISPATCH_BY_CATEGORY.get(category, [])
    return list(_DISPATCH_MANIFEST)


def get_dispatch_resource(resource_id: str) -> dict | None:
    return _DISPATCH_BY_ID.get(resource_id)


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------
@app.on_event("startup")
async def _startup():
    """Become ready fast; do slow network work after the server is already up."""
    started = time.monotonic()
    try:
        init_schema()
        print(f"STARTUP: schema ready in {time.monotonic() - started:.1f}s")
    except Exception as exc:
        print(f"STARTUP WARNING: schema init failed: {exc}")

    missing = []
    if not BOT_TOKEN:
        missing.append("BOT_TOKEN")
    if not NVIDIA_API_KEY:
        missing.append("NVIDIA_API_KEY")
    if missing:
        print(f"STARTUP WARNING: Missing env vars: {', '.join(missing)}")
    else:
        print("STARTUP: All required env vars are set")

    try:
        asyncio.create_task(_deadline_scheduler_loop())
    except Exception as exc:
        print(f"STARTUP WARNING: Failed to start deadline scheduler: {exc}")

    try:
        asyncio.create_task(_post_startup_setup())
    except Exception as exc:
        print(f"STARTUP WARNING: Failed to start background setup: {exc}")

    try:
        asyncio.create_task(_webhook_watchdog_loop())
    except Exception as exc:
        print(f"STARTUP WARNING: Failed to start webhook watchdog: {exc}")

    print(f"STARTUP: ready in {time.monotonic() - started:.1f}s")


async def _post_startup_setup() -> None:
    """Calendar import and Telegram setup must never delay request handling."""
    started = time.monotonic()
    try:
        result = await asyncio.to_thread(ensure_calendar_defaults)
        print(
            f"STARTUP BG: calendar defaults {result} "
            f"({time.monotonic() - started:.1f}s)"
        )
    except Exception as exc:
        print(f"STARTUP BG WARNING: calendar defaults failed: {exc}")

    if not BOT_TOKEN:
        print("STARTUP BG WARNING: BOT_TOKEN missing; skipping Telegram setup")
        return

    try:
        result = await asyncio.to_thread(register_telegram_commands)
        print(
            f"STARTUP BG: command registration {result} "
            f"({time.monotonic() - started:.1f}s)"
        )
    except Exception as exc:
        print(f"STARTUP BG WARNING: command registration failed: {exc}")

    try:
        webhook_url = f"{PUBLIC_BASE_URL}/webhook"
        payload = {
            "url": webhook_url,
            "allowed_updates": ["message"],
            "drop_pending_updates": False,
        }
        if WEBHOOK_SECRET:
            payload["secret_token"] = WEBHOOK_SECRET
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                TELEGRAM_API.format(token=BOT_TOKEN, method="setWebhook"),
                json=payload,
            )
        print(
            f"STARTUP BG: setWebhook {response.status_code} "
            f"({time.monotonic() - started:.1f}s)"
        )
    except Exception as exc:
        print(f"STARTUP BG WARNING: Failed to set webhook: {exc}")


def _webhook_needs_reset(info: dict) -> bool:
    """True when Telegram's queue is blocked by an update the host refused.

    Cloudflare sits in front of the Render host and answers some message
    bodies with 403 before the request reaches this app. Telegram retries that
    one update for a day, every other update queues behind it, and the bot
    looks dead while it is actually healthy.
    """
    result = info.get("result") or info
    try:
        pending = int(result.get("pending_update_count") or 0)
    except (TypeError, ValueError):
        return False
    error = str(result.get("last_error_message") or "")
    return pending >= 3 and "403" in error


async def _webhook_watchdog_loop() -> None:
    """Drop a blocked update queue so the bot answers again within a minute."""
    if not BOT_TOKEN:
        return
    info_url = TELEGRAM_API.format(token=BOT_TOKEN, method="getWebhookInfo")
    set_url = TELEGRAM_API.format(token=BOT_TOKEN, method="setWebhook")
    while True:
        try:
            await asyncio.sleep(20)
            async with httpx.AsyncClient(timeout=20) as client:
                info = (await client.get(info_url)).json()
            if not _webhook_needs_reset(info):
                continue
            payload = {
                "url": f"{PUBLIC_BASE_URL}/webhook",
                "allowed_updates": ["message"],
                "drop_pending_updates": True,
            }
            if WEBHOOK_SECRET:
                payload["secret_token"] = WEBHOOK_SECRET
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(set_url, json=payload)
            pending = (info.get("result") or {}).get("pending_update_count")
            print(
                f"WEBHOOK WATCHDOG: dropped {pending} blocked updates "
                f"(setWebhook {response.status_code})"
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"WEBHOOK WATCHDOG WARNING: {exc}")


# ---------------------------------------------------------------------------
# US-13: Deadline helpers & scheduler
# ---------------------------------------------------------------------------
_OFFSET_RE = re.compile(r"^(?:UTC|GMT)?([+-])?(\d{1,2})(?::?(\d{2}))?$", re.IGNORECASE)


def _offset_value(delta: timedelta) -> str:
    total = int(delta.total_seconds())
    sign = "-" if total < 0 else "+"
    hours, minutes = divmod(abs(total) // 60, 60)
    return f"{sign}{hours:02d}:{minutes:02d}"


def _offset_label(dt: datetime) -> str:
    return f"UTC{_offset_value(dt.utcoffset() or timedelta(0))}"


def _resolve_timezone(value: str):
    """Return (tzinfo, canonical setting) for an IANA name or UTC offset."""
    value = (value or "").strip()
    if not value:
        raise ValueError("empty timezone")
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(value), value
    except Exception:
        pass
    compact = value.replace(" ", "").upper()
    if compact in {"UTC", "GMT", "Z"}:
        return timezone.utc, "+00:00"
    match = _OFFSET_RE.fullmatch(compact)
    if not match:
        raise ValueError("invalid timezone")
    sign = -1 if match.group(1) == "-" else 1
    hours = int(match.group(2))
    minutes = int(match.group(3) or 0)
    if hours > 14 or minutes > 59 or (hours == 14 and minutes):
        raise ValueError("invalid timezone offset")
    delta = timedelta(hours=hours, minutes=minutes) * sign
    if delta == timedelta(0):
        return timezone.utc, "+00:00"
    return timezone(delta), _offset_value(delta)


_TIMEZONE_CACHE = None
_TZ_CACHE_LOCK = Lock()


def _get_timezone():
    """Read the timezone setting once per process, not once per rendered line."""
    global _TIMEZONE_CACHE
    if _TIMEZONE_CACHE is not None:
        return _TIMEZONE_CACHE
    with _TZ_CACHE_LOCK:
        if _TIMEZONE_CACHE is not None:
            return _TIMEZONE_CACHE
        raw = get_setting(TIMEZONE_SETTING_KEY, DEFAULT_TIMEZONE)
        try:
            resolved = _resolve_timezone(raw)
        except ValueError:
            resolved = _resolve_timezone(DEFAULT_TIMEZONE)
        _TIMEZONE_CACHE = resolved
        return resolved


def _clear_timezone_cache() -> None:
    global _TIMEZONE_CACHE
    with _TZ_CACHE_LOCK:
        _TIMEZONE_CACHE = None


def _format_local_time(due_date_utc: str) -> str:
    try:
        dt = datetime.fromisoformat(str(due_date_utc).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except (ValueError, AttributeError):
        return str(due_date_utc)
    tz, _ = _get_timezone()
    local = dt.astimezone(tz)
    return f"{local.strftime('%Y-%m-%d %H:%M')} ({_offset_label(local)})"


def _local_to_utc(dt: datetime, tz) -> datetime | None:
    """Convert naive local time to UTC, rejecting DST gaps and ambiguity."""
    aware = dt.replace(tzinfo=tz)
    try:
        primary_utc = aware.astimezone(timezone.utc)
        roundtrip = primary_utc.astimezone(tz).replace(tzinfo=None)
    except Exception:
        return None
    if roundtrip != dt:
        return None
    try:
        alternate_utc = dt.replace(tzinfo=tz, fold=1).astimezone(timezone.utc)
    except Exception:
        alternate_utc = primary_utc
    if alternate_utc != primary_utc:
        return None
    return primary_utc


def _parse_due_date_utc(raw: str) -> str | None:
    """Parse local date/time into UTC storage; explicit ...Z values stay UTC."""
    s = (raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        try:
            return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return None
    tz, _ = _get_timezone()
    for fmt, default_end in (
        ("%Y-%m-%dT%H:%M:%S", False),
        ("%Y-%m-%dT%H:%M", False),
        ("%Y-%m-%d %H:%M:%S", False),
        ("%Y-%m-%d %H:%M", False),
        ("%Y-%m-%d", True),
    ):
        try:
            dt = datetime.strptime(s, fmt)
            if default_end:
                dt = dt.replace(hour=23, minute=59, second=0)
        except ValueError:
            continue
        utc_dt = _local_to_utc(dt, tz)
        if utc_dt is None:
            return None
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def ensure_calendar_defaults(defaults: dict | None = None, force: bool = False) -> dict:
    """Seed/refresh deadline reminders from the SDU academic calendar.

    Interval events produce two reminders: one at the start (09:00 local) and
    one at the end (23:59 local). Calendar rows are replaced as a unit;
    advisor-created deadlines are never touched. IDs follow reminder-date order.
    """
    feed = defaults if defaults is not None else academic_calendar.load_defaults()
    events = list(feed.get("events") or [])
    if not events:
        return {"status": "unavailable", "imported": 0}

    semester = academic_calendar.current_semester(events)
    fingerprint = hashlib.sha1(
        "|".join(sorted(str(e.get("source_key", "")) for e in events)).encode("utf-8")
    ).hexdigest()[:16]
    if not force and get_setting(CALENDAR_FINGERPRINT_KEY, "") == fingerprint:
        return {"status": "unchanged", "imported": 0, "semester": semester}

    tz, _ = _get_timezone()
    today_local = datetime.now(tz).date()
    existing = list_deadlines(user_id=None, include_past=True)
    if any(str(item.get("source")) != CALENDAR_SOURCE for item in existing):
        delete_deadlines_by_source(CALENDAR_SOURCE)
    else:
        # No advisor rows to preserve: restart numbering with the refreshed feed.
        delete_all_deadlines()

    reminders: list[dict] = []
    for event in events:
        try:
            start = date.fromisoformat(str(event.get("start_date") or event.get("due_date", "")))
            due = date.fromisoformat(str(event.get("due_date", "")))
        except (ValueError, TypeError):
            continue
        if due < today_local:
            continue

        title = str(event.get("title", "")).strip()[:180]
        if not title:
            continue
        semester_name = str(event.get("semester", ""))
        base_key = str(event.get("source_key", ""))
        if start == due:
            date_text = start.strftime("%d.%m.%Y")
        else:
            date_text = f"{start.strftime('%d.%m.%Y')} – {due.strftime('%d.%m.%Y')}"
        description = f"{semester_name} · {date_text} · SDU Academic Calendar"[:400]
        start_utc = _parse_due_date_utc(f"{start.isoformat()} 09:00")
        end_utc = _parse_due_date_utc(f"{due.isoformat()} 23:59")

        if start != due:
            if start >= today_local and start_utc:
                reminders.append({
                    "title": title,
                    "due_utc": start_utc,
                    "start_utc": start_utc,
                    "end_utc": end_utc or start_utc,
                    "kind": "start",
                    "source_key": f"{base_key}:start",
                    "semester": semester_name,
                    "description": description,
                })
            if end_utc:
                reminders.append({
                    "title": title,
                    "due_utc": end_utc,
                    "start_utc": start_utc or end_utc,
                    "end_utc": end_utc,
                    "kind": "end",
                    "source_key": f"{base_key}:end",
                    "semester": semester_name,
                    "description": description,
                })
        else:
            if end_utc:
                reminders.append({
                    "title": title,
                    "due_utc": end_utc,
                    "start_utc": end_utc,
                    "end_utc": end_utc,
                    "kind": "single",
                    "source_key": f"{base_key}:single",
                    "semester": semester_name,
                    "description": description,
                })

    reminders.sort(key=lambda item: (item["due_utc"], item["title"]))
    for reminder in reminders:
        create_deadline(
            title=reminder["title"],
            due_date_utc=reminder["due_utc"],
            user_id="all",
            created_by=CALENDAR_SOURCE,
            description=reminder["description"],
            source=CALENDAR_SOURCE,
            source_key=reminder["source_key"],
            semester=reminder["semester"],
            start_date_utc=reminder["start_utc"],
            end_date_utc=reminder["end_utc"],
            reminder_kind=reminder["kind"],
        )

    set_setting(CALENDAR_FINGERPRINT_KEY, fingerprint)
    set_setting(CALENDAR_SEMESTER_KEY, semester)
    set_setting(CALENDAR_FEED_KEY, str(feed.get("source", "snapshot")))
    return {
        "status": "updated",
        "imported": len(reminders),
        "semester": semester,
        "source": str(feed.get("source", "snapshot")),
    }


def _requested_page(text: str) -> int:
    """Read an optional positive page number from a deadline list command."""
    parts = text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        return 1
    return max(1, int(parts[1].strip()))


def _page_slice(items: list[dict], page: int) -> tuple[list[dict], int, int]:
    """Return one page, the effective page number, and the total page count."""
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    current = min(max(1, page), pages)
    start = (current - 1) * PAGE_SIZE
    return items[start:start + PAGE_SIZE], current, pages


def _page_footer(command: str, page: int, pages: int) -> str:
    if pages <= 1:
        return ""
    if page < pages:
        return f"\n\nPage {page} of {pages} — next: /{command} {page + 1}"
    return f"\n\nPage {page} of {pages} — no more pages."


def _short_description(description: str, limit: int = 220) -> str:
    text = " ".join((description or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _format_time_until(due_date_utc: str, now_dt: datetime | None = None) -> str:
    now_dt = now_dt or datetime.now(timezone.utc)
    try:
        due_dt = datetime.fromisoformat(due_date_utc.strip().replace("Z", "+00:00"))
        if due_dt.tzinfo is None:
            due_dt = due_dt.replace(tzinfo=timezone.utc)
    except (ValueError, AttributeError):
        return due_date_utc
    diff = due_dt - now_dt
    seconds = diff.total_seconds()
    if seconds < 0:
        return "overdue"
    total_secs = int(seconds)
    days = total_secs // 86400
    hours = (total_secs % 86400) // 3600
    if days > 0:
        return f"in {days}d {hours}h"
    mins = (total_secs % 3600) // 60
    return f"in {hours}h {mins}m"


def _format_local_date(value: str) -> str:
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        tz, _ = _get_timezone()
        return dt.astimezone(tz).strftime("%d.%m.%Y")
    except (ValueError, AttributeError):
        return str(value)[:10]


def _reminder_label(dl: dict) -> str:
    return {
        "start": "Starts",
        "end": "Ends",
    }.get(str(dl.get("reminder_kind") or "single"), "Due")


def _deadline_card(dl: dict, now_dt: datetime) -> str:
    lines = [f"#{dl['id']} {dl['title']}"]
    start = _format_local_date(dl.get("start_date_utc") or dl["due_date_utc"])
    end = _format_local_date(dl.get("end_date_utc") or dl["due_date_utc"])
    lines.append(f"🗓 {start}" if start == end else f"🗓 {start} → {end}")
    remaining = _format_time_until(dl["due_date_utc"], now_dt)
    lines.append(f"⏰ {_reminder_label(dl)}: {_format_local_time(dl['due_date_utc'])} · {remaining}")

    origin = "📚 calendar" if dl.get("source") == CALENDAR_SOURCE else "👤 advisor"
    status = "✅ notified" if dl.get("notified") else "⏳ pending"
    meta = f"{origin} · {status}"
    if dl.get("semester"):
        meta += f" · {dl['semester']}"
    lines.append(meta)
    if dl.get("source") != CALENDAR_SOURCE and dl.get("description"):
        lines.append(f"📝 {_short_description(dl['description'], 120)}")
    return "\n   ".join(lines)


def _dispatch_due_deadlines(window_hours: int = 24) -> int:
    with _DISPATCH_LOCK:
        return _dispatch_due_deadlines_locked(window_hours)


def _dispatch_due_deadlines_locked(window_hours: int) -> int:
    """Send Telegram reminders for unnotified deadlines due within window_hours."""
    if not BOT_TOKEN:
        return 0
    now_dt = datetime.now(timezone.utc)
    now_str = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    horizon_str = (now_dt + timedelta(hours=window_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    due = get_due_unnotified_deadlines(horizon_str, now_str)
    if not due:
        return 0

    exclude = {STAFF_GROUP_CHAT_ID} if STAFF_GROUP_CHAT_ID else set()
    sent_count = 0
    for dl in due:
        desc_line = f"\n\n{dl['description']}" if dl.get("description") else ""
        msg = (
            f"⏰ Academic Deadline Reminder\n\n"
            f"{dl['title']}\n"
            f"{_reminder_label(dl)}: {_format_local_time(dl['due_date_utc'])} "
            f"({_format_time_until(dl['due_date_utc'], now_dt)})"
            f"{desc_line}"
        )
        targets = (
            list_known_student_chat_ids(exclude_ids=exclude)
            if dl.get("user_id") == "all"
            else [dl["user_id"]]
        )
        delivered = 0
        for target in targets:
            res = _send_message(target, msg)
            if res.get("success"):
                sent_count += 1
                delivered += 1
        if delivered:
            mark_deadline_notified(int(dl["id"]), now_str)
    return sent_count


async def _deadline_scheduler_loop():
    """Background loop checking due deadlines every 60 seconds."""
    await asyncio.sleep(5)
    while True:
        try:
            await asyncio.to_thread(_dispatch_due_deadlines, 24)
        except Exception as exc:
            print(f"DEADLINE_SCHEDULER_ERROR: {exc}")
        await asyncio.sleep(60)


@app.get("/check_deadlines")
async def check_deadlines_endpoint(request: Request):
    _require_admin(request)
    sent = await asyncio.to_thread(_dispatch_due_deadlines, 24)
    return {"status": "ok", "reminders_sent": sent}


# ---------------------------------------------------------------------------
# Health / debug
# ---------------------------------------------------------------------------
@app.get("/")
async def health():
    return {"status": "ok", "service": "sdu-helpdesk-bot"}


@app.api_route("/health", methods=["GET", "HEAD"])
async def healthcheck():
    """Readiness endpoint that works for GET browsers and HEAD monitors."""
    return {"status": "ok", "service": "sdu-helpdesk-bot"}


@app.get("/debug")
async def debug(request: Request):
    _require_admin(request)
    return {
        "bot_token_set": bool(BOT_TOKEN),
        "nvidia_api_key_set": bool(NVIDIA_API_KEY),
        "staff_group_chat_id": STAFF_GROUP_CHAT_ID or None,
        "webhook_secret_set": bool(WEBHOOK_SECRET),
        "port": PORT,
        "kb_docs_count": len(DOCS),
        "dispatch_resources": len(_DISPATCH_MANIFEST),
    }


@app.get("/test_send")
async def test_send(request: Request):
    _require_admin(request)
    if not BOT_TOKEN:
        return {"error": "BOT_TOKEN not set"}
    payload = {"chat_id": 987654321, "text": "Test from SDU Help Desk Bot"}
    try:
        resp = httpx.post(
            TELEGRAM_API.format(token=BOT_TOKEN, method="sendMessage"),
            json=payload,
            timeout=15,
        )
        return {"status": resp.status_code, "telegram_response": resp.json()}
    except Exception as exc:
        return {"error": str(exc)}


@app.get("/static/{path:path}")
async def static_file(path: str):
    """Serve static files (e.g. campus map) so Telegram can fetch them via URL."""
    try:
        base = os.path.realpath(BASE_DIR)
        file_path = os.path.realpath(os.path.join(base, path))
        inside_base = os.path.commonpath([base, file_path]) == base
    except (ValueError, OSError):
        raise HTTPException(status_code=404, detail="File not found")
    if not inside_base or not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(file_path)


# ---------------------------------------------------------------------------
# Message sending helpers
# ---------------------------------------------------------------------------
MAX_MESSAGE_CHARS = 4000
SEND_ATTEMPTS = 3
SEND_RETRY_DELAY = 0.8

_TRANSIENT_SEND_MARKERS = (
    "network is unreachable",
    "network is down",
    "connection reset",
    "connection aborted",
    "timed out",
    "timeout",
    "temporary failure",
    "temporarily unavailable",
    " 429",
    " 500",
    " 502",
    " 503",
    " 504",
)


def _is_transient_send_error(error: str) -> bool:
    """True for failures that are worth another attempt a second later."""
    text = f" {(error or '').lower()} "
    return any(marker in text for marker in _TRANSIENT_SEND_MARKERS)


def _chunk_text(text: str, limit: int = MAX_MESSAGE_CHARS) -> list[str]:
    """Split a long reply on paragraph boundaries so Telegram accepts it."""
    text = (text or "").strip()
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    buffer = ""
    for paragraph in text.split("\n\n"):
        candidate = f"{buffer}\n\n{paragraph}" if buffer else paragraph
        if len(candidate) <= limit:
            buffer = candidate
            continue
        if buffer:
            chunks.append(buffer)
            buffer = ""
        while len(paragraph) > limit:
            chunks.append(paragraph[:limit])
            paragraph = paragraph[limit:]
        buffer = paragraph
    if buffer:
        chunks.append(buffer)
    return chunks


def _send_message(chat_id: str | int, text: str) -> dict:
    if not BOT_TOKEN:
        return {"success": False, "error": "BOT_TOKEN not configured"}
    for chunk in _chunk_text(text):
        result = _send_message_chunk(chat_id, chunk)
        if not result["success"]:
            return result
    return {"success": True}


def _send_message_chunk(chat_id: str | int, text: str) -> dict:
    """Send one message, retrying the transient network failures Render hits."""
    last = {"success": False, "error": "send was not attempted"}
    for attempt in range(SEND_ATTEMPTS):
        last = _post_send_message(chat_id, text)
        if last["success"] or not _is_transient_send_error(last["error"]):
            return last
        if attempt + 1 < SEND_ATTEMPTS:
            time.sleep(SEND_RETRY_DELAY * (attempt + 1))
    return last


def _post_send_message(chat_id: str | int, text: str) -> dict:
    payload = {"chat_id": chat_id, "text": text}
    try:
        resp = httpx.post(
            TELEGRAM_API.format(token=BOT_TOKEN, method="sendMessage"),
            json=payload,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("ok"):
            return {"success": True}
        return {"success": False, "error": f"Telegram API: {data}"}
    except httpx.HTTPStatusError as exc:
        return {"success": False, "error": f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"}
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def _send_document(chat_id: str | int, file_path: str) -> dict:
    if not BOT_TOKEN:
        return {"success": False, "error": "BOT_TOKEN not configured"}
    if not os.path.exists(file_path):
        return {"success": False, "error": f"File not found: {file_path}"}
    try:
        with open(file_path, "rb") as fh:
            resp = httpx.post(
                TELEGRAM_API.format(token=BOT_TOKEN, method="sendDocument"),
                data={"chat_id": str(chat_id)},
                files={"document": (os.path.basename(file_path), fh)},
                timeout=120,
            )
        resp.raise_for_status()
        result = resp.json()
        if result.get("ok"):
            return {"success": True}
        return {"success": False, "error": f"Telegram API: {result}"}
    except httpx.HTTPStatusError as exc:
        return {"success": False, "error": f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"}
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def _send_photo(chat_id: str | int, file_path: str) -> dict:
    if not BOT_TOKEN:
        return {"success": False, "error": "BOT_TOKEN not configured"}
    if not os.path.exists(file_path):
        return {"success": False, "error": f"File not found: {file_path}"}
    try:
        with open(file_path, "rb") as fh:
            resp = httpx.post(
                TELEGRAM_API.format(token=BOT_TOKEN, method="sendPhoto"),
                data={"chat_id": str(chat_id)},
                files={"photo": (os.path.basename(file_path), fh)},
                timeout=120,
            )
        resp.raise_for_status()
        result = resp.json()
        if result.get("ok"):
            return {"success": True}
        return {"success": False, "error": f"Telegram API: {result}"}
    except httpx.HTTPStatusError as exc:
        return {"success": False, "error": f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"}
    except Exception as exc:
        return {"success": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# Session persistence
# ---------------------------------------------------------------------------
def _save_session_transcript(session_id: str, sender: str, user_msg: str, bot_reply: str):
    try:
        save_session(session_id, sender, "Telegram")
        append_session_transcript(session_id, user_msg, bot_reply)
    except Exception:
        pass  # never break the webhook on session save failure


# ---------------------------------------------------------------------------
# US-01 / US-02: Commands and menu
# ---------------------------------------------------------------------------
WELCOME_MESSAGE = (
    "🎓 Welcome to the SDU University Help Desk!\n\n"
    "Choose a topic:\n\n"
    "1. Tuition Fees\n"
    "2. Course Add/Drop\n"
    "3. Dormitory\n"
    "4. Transcripts\n\n"
    "Or just ask your question in Kazakh, Russian, or English."
)

MENU_MESSAGE = (
    "📋 SDU Help Desk Menu:\n\n"
    "1. Tuition Fees\n"
    "2. Course Add/Drop\n"
    "3. Dormitory\n"
    "4. Transcripts\n\n"
    "Ask your question in Kazakh, Russian, or English."
)

MENU_TOPICS = {
    "1": "Tuition Fees",
    "2": "Course Add/Drop",
    "3": "Dormitory",
    "4": "Transcripts",
}

# A citation line may start with an emoji badge ("📌 Source: ...") as well.
SOURCE_LINE_PATTERN = (
    r"(?mi)^\s*[^\w\s]{0,3}\s*"
    r"(?:official\s+source|source|официальный\s+источник|источник|ресми\s+дереккөз|дереккөз)"
    r"\s*:\s*.+$"
)


def _menu_topic_doc(number: str):
    """Return the knowledge-base document that belongs to a menu number."""
    for doc in knowledge_base.DOCS:
        if doc.menu_number is not None and str(doc.menu_number) == number:
            return doc
    return None


TOPIC_DOC_PATTERNS = (
    (
        ("boys dormitory", "boys' dormitory", "boy dormitory", "dormitory boys",
         "boys house", "male dormitory"),
        "dormitory/boys_dormitory.md",
    ),
    (
        ("girls dormitory", "girls' dormitory", "girl dormitory", "dormitory girls",
         "girls house", "female dormitory"),
        "dormitory/girls_dormitory.md",
    ),
)


def _doc_by_suffix(suffix: str):
    """Find a knowledge-base document by the end of its relative path."""
    want = suffix.replace("\\", "/").lower()
    for doc in knowledge_base.DOCS:
        if doc.path.replace("\\", "/").lower().endswith(want):
            return doc
    return None


def _kb_path_is_safe(abs_path: str) -> bool:
    """True only when the resolved path stays inside knowledge_base/."""
    base = os.path.abspath(knowledge_base.KB_DIR)
    target = os.path.abspath(abs_path)
    return target == base or target.startswith(base + os.sep)


def _friendly_utc(value: str | None) -> str:
    """Turn 2026-12-14T03:20:11Z into 14 Dec 2026, 03:20 UTC for students."""
    text = (value or "").strip()
    if not text:
        return "N/A"
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    return stamp.strftime("%d %b %Y, %H:%M UTC")


def _remember_answer(chat_id: str, question: str, reply: str) -> None:
    """Keep the last answer so /rate can attach feedback to it."""
    state = get_user_state(chat_id)
    state["last_bot_question"] = question
    state["last_bot_answer"] = reply
    set_user_state(chat_id, state)


def _looks_like_profile_statement(text: str) -> bool:
    """True for a short self-description, false for a question about a course."""
    lower = " ".join((text or "").lower().split())
    intent = any(kw in lower for kw in ("i am a", "i'm a", "my degree", "student year", "my major"))
    detail = any(kw in lower for kw in ("bachelor", "master", "phd", "doctoral", "year", "student"))
    question_words = (
        "?", "how ", "what ", "where ", "when ", "why ", "can i", "could i",
        "do i", "does ", "is there", "are there", "как ", "что ", "где ",
        "қалай ", "ма?", "ме?",
    )
    looks_like_question = any(word in lower for word in question_words)
    return intent and detail and not looks_like_question and len(lower.split()) <= 14


LANGUAGE_LABELS = {"en": "English", "ru": "Russian", "kk": "Kazakh"}


def _language_label(text: str) -> str:
    """Map a detected language code to the label used in analytics."""
    return LANGUAGE_LABELS.get(detect_language(text or ""), "English")


def _source_for_doc(doc) -> str:
    """Return a student-facing source for a document: the official URL first."""
    url = (getattr(doc, "source_url", None) or "").strip()
    if url.startswith("http://") or url.startswith("https://"):
        return url
    label = (getattr(doc, "source_label", None) or "").strip()
    if not label or label.lower().endswith(".md") or "knowledge_base" in label.replace("\\", "/").lower():
        return ""
    return label


def _menu_topic_reply(doc) -> str:
    """Send the knowledge-base summary for a menu topic, without calling the model."""
    summary = " ".join((doc.menu_summary or "").split()).lstrip(">| ").strip()
    if len(summary) < 4:
        summary = " ".join(doc.body.split())[:700]
    reply = f"📌 {doc.title}\n\n{summary}"
    reply += "\n\nAsk a follow-up question, or type /advisor to reach a human advisor."
    source = (doc.source_url or doc.source_label or "").strip()
    if source:
        reply += f"\n\nSource: {source}"
    return reply

HELP_MESSAGE = (
    "🆘 SDU Help Desk Bot Commands:\n\n"
    "/start - Start the bot and show welcome menu\n"
    "/menu - Show topic menu\n"
    "/new - Start a new chat session\n"
    "/profile - View or set your academic profile\n"
    "/advisor - Escalate to a human advisor\n"
    "/tickets - Show open tickets (staff group only)\n"
    "/resolve <ticket_id> <answer> - Resolve a ticket and notify the student (staff group only)\n"
    "/stats - Full help desk report (staff group only)\n"
    "/deadline_list [page] - List upcoming deadlines (staff group only)\n"
    "/my_deadlines [page] - View upcoming academic deadlines (10 per page)\n"
    "/set_timezone <offset or IANA name> - Set bot timezone (staff group only)\n"
    "/reset_deadlines confirm - Restore SDU calendar defaults (staff group only)\n"
    "/help - Show this help\n\n"
    "Or just ask your question in Kazakh, Russian, or English."
)
STAFF_HELP_MESSAGE = HELP_MESSAGE.replace(
    "/my_deadlines [page] - View upcoming academic deadlines (10 per page)\n", ""
)


def _format_dispatch_resource(r: dict) -> str:
    mode = r.get("dispatch_mode", "link")
    title = r.get("title", "Untitled")
    if mode == "file":
        return f"📄 {title} — official PDF available (file dispatch)"
    if mode == "link":
        return f"🔗 {title} — {r.get('url', 'URL not available')}"
    if mode == "unavailable":
        return f"❌ {title} — Not available for download. Please contact the SSC in Block B."
    return f"ℹ️ {title} — {mode}"


def _is_staff_chat(chat_id: str | int) -> bool:
    return bool(STAFF_GROUP_CHAT_ID) and str(chat_id) == str(STAFF_GROUP_CHAT_ID)


def _parse_profile_text(text: str) -> dict:
    lower = text.lower()
    degree = "Bachelor"
    if "phd" in lower or "doctoral" in lower or "doctorate" in lower:
        degree = "PhD"
    elif "master" in lower:
        degree = "Master"
    elif "bachelor" in lower:
        degree = "Bachelor"

    year = None
    year_match = re.search(r"\b([1-6])\s*(?:st|nd|rd|th)?\s*[- ]?\s*year\b", lower)
    if not year_match:
        year_match = re.search(r"\byear\s*([1-6])\b", lower)
    if not year_match:
        ord_map = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6}
        for name, num in ord_map.items():
            if re.search(rf"\b{name}\s+year\b", lower):
                year = num
                break
    if year_match and year is None:
        try:
            year = int(year_match.group(1))
        except Exception:
            year = None

    major = "General"
    major_patterns = [
        r"\b(?:bachelor|master|phd|doctoral)\s+(?:of\s+)?(.+?)\s+student\b",
        r"\b(?:major(?:ing)?\s+in)\s+(.+?)(?:[,.]|$)",
        r"\bstudent(?:\s+of|\s+in)\s+(.+?)(?:[,.]|$)",
    ]
    for pat in major_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            candidate = re.sub(r"\s+", " ", m.group(1)).strip(" .,-")
            candidate = re.sub(r"\b\d+(?:st|nd|rd|th)?\s*year\b", "", candidate, flags=re.IGNORECASE).strip(" .,-")
            if candidate and 2 <= len(candidate) <= 60:
                major = candidate.title()
                break

    return {"degree": degree, "year": year, "major": major}


_CAMPUS_HALLS = {
    "A1": {"code": "A1", "cabinet": "D117", "name": "Bochka A1", "desc": "1st floor, 1st lecture hall from the main entrance."},
    "A2": {"code": "A2", "cabinet": "D218", "name": "Bochka A2", "desc": "2nd floor, 1st lecture hall from the main entrance."},
    "B1": {"code": "B1", "cabinet": "D116", "name": "Bochka B1", "desc": "1st floor, 2nd lecture hall from the main entrance."},
    "B2": {"code": "B2", "cabinet": "D217", "name": "Bochka B2", "desc": "2nd floor, 2nd lecture hall from the main entrance."},
    "C1": {"code": "C1", "cabinet": "D113", "name": "Bochka C1", "desc": "1st floor, 3rd lecture hall from the main entrance, next to the Advisor Desk."},
    "C2": {"code": "C2", "cabinet": "D214", "name": "Bochka C2", "desc": "2nd floor, 3rd lecture hall from the main entrance, next to the Advisor Desk."},
    "D1": {"code": "D1", "cabinet": "E117", "name": "Bochka D1", "desc": "1st floor, 4th lecture hall from the main entrance, next to the Red Canteen (Block E area)."},
    "D2": {"code": "D2", "cabinet": "E221", "name": "Bochka D2", "desc": "2nd floor, 4th lecture hall from the main entrance, next to the Red Canteen (Block E area)."},
}
_CABINET_TO_HALL = {v["cabinet"]: k for k, v in _CAMPUS_HALLS.items()}

_KNOWN_BLOCKS = {"a", "b", "c", "d", "e", "i"}
_PLACE_QUALIFIER_STOPWORDS = {
    "the", "a", "an", "main", "campus", "university", "sdu", "this", "that", "our", "your",
}
_LOCATION_HINTS = (
    "where", "location", "located", "find", "get to", "navigate", "map", "direction",
    "где", "қайда", "как найти", "орналасқан", "локац",
)

_CANTEEN_ANSWER = (
    "📍 Canteen on campus\n\n"
    "The campus guide lists one canteen: the Red Canteen in Block E, next to Bochka D1 (E117) / D2 (E221).\n\n"
    "If you are looking for it on the campus map, find Block E and look for the red serving area next to cabinet D1 or D2.\n\n"
    "For exact navigation, check the SDU campus map or ask the Student Service Center (SSC) in Block B (1st floor).\n\n"
    "Source: Student Community Guide"
)


def _canteen_qualifier(text: str) -> str | None:
    """Return the word attached to 'canteen' ('H canteen' -> 'h', 'red canteen' -> 'red')."""
    for pattern in (r"\b([a-z]{1,3})\s+canteen\b", r"\bcanteen\s+([a-z])\b"):
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return None


def _looks_like_location_question(text: str) -> bool:
    return any(hint in text for hint in _LOCATION_HINTS)


def _unknown_campus_place(text: str) -> tuple[str, str] | None:
    """Name a specific place the campus guide does not list, plus the closest documented match."""
    qualifier = _canteen_qualifier(text)
    if (
        qualifier
        and qualifier != "red"
        and qualifier not in _PLACE_QUALIFIER_STOPWORDS
    ):
        label = f"{qualifier.upper()} canteen" if len(qualifier) == 1 else f"{qualifier.title()} canteen"
        return (
            label,
            "one canteen, the Red Canteen in Block E, next to Bochka D1 (E117) / D2 (E221)",
        )

    for match in re.finditer(r"\bblock\s+([a-z])\b|\b([a-z])\s+block\b", text):
        letter = match.group(1) or match.group(2)
        if letter not in _KNOWN_BLOCKS:
            return (
                f"Block {letter.upper()}",
                "blocks A, B, C, D, E and I. The SSC and Registrar are in Block B (1st floor), "
                "and the Advisor Desk is in Block D, next to Bochka C1/C2 (D113/D214)",
            )

    return None



def _build_location_answer_if_known(text: str, kb_docs: list) -> str | None:
    """Return a deterministic, grounded campus-location answer for known places/codes."""
    has_campus_doc = any(
        ("campus_map_and_cabinets" in (d.path or "").replace("\\", "/")) or ("campus map" in (d.title or "").lower())
        for d in (kb_docs or [])
    )
    if not has_campus_doc:
        return None

    t = text.lower()
    # Normalize common Cyrillic terms
    is_bochka = bool(re.search(r"\bbochki\b|\bbochka\b|бочк", t))
    is_wifi_zone = bool(re.search(r"\bwifi\s*zone\b|\bwi-?fi\s*zone\b|вайфай\s*зон", t))

    found_codes = []
    # hall codes and cabinet codes
    for m in re.finditer(r"\b(A1|A2|B1|B2|C1|C2|D1|D2|D113|D116|D117|D214|D217|D218|E117|E221)\b", text, flags=re.IGNORECASE):
        token = m.group(1).upper()
        code = _CABINET_TO_HALL.get(token, token)
        if code in _CAMPUS_HALLS and code not in found_codes:
            found_codes.append(code)

    # Specific hall/cabinet asked
    if found_codes:
        lines = ["📍 Campus location"]
        for code in found_codes:
            h = _CAMPUS_HALLS[code]
            lines.append("")
            lines.append(f"{h['code']} ({h['name']}) = cabinet {h['cabinet']}, {h['desc']}")
        if len(found_codes) == 1:
            h = _CAMPUS_HALLS[found_codes[0]]
            lines.append("")
            lines.append("Nearby landmarks: Advisor Desk is in Block D next to C1/C2 (D113/D214). Red Canteen is in Block E next to D1/D2 (E117/E221).")
        lines.append("")
        lines.append("Source: Student Community Guide")
        return "\n".join(lines).strip()

    # General bochki question
    if is_bochka:
        lines = [
            "📍 SDU lecture halls (bochki)",
            "",
            "“Bochki” are SDU’s large amphitheater lecture halls. Each has a letter code and a cabinet number:",
            "",
            "• A1 = D117 (Bochka A1): 1st floor, 1st lecture hall from the main entrance.",
            "• A2 = D218 (Bochka A2): 2nd floor, 1st lecture hall from the main entrance.",
            "• B1 = D116 (Bochka B1): 1st floor, 2nd lecture hall from the main entrance.",
            "• B2 = D217 (Bochka B2): 2nd floor, 2nd lecture hall from the main entrance.",
            "• C1 = D113 (Bochka C1): 1st floor, 3rd lecture hall from the main entrance, next to the Advisor Desk.",
            "• C2 = D214 (Bochka C2): 2nd floor, 3rd lecture hall from the main entrance, next to the Advisor Desk.",
            "• D1 = E117 (Bochka D1): 1st floor, 4th lecture hall from the main entrance, next to the Red Canteen (Block E area).",
            "• D2 = E221 (Bochka D2): 2nd floor, 4th lecture hall from the main entrance, next to the Red Canteen (Block E area).",
            "",
            "If you tell me the exact hall code (for example A2 or D1), I can point to its specific location.",
            "",
            "Source: Student Community Guide",
        ]
        return "\n".join(lines).strip()

    # Wi-Fi Zone as a physical place
    if is_wifi_zone:
        lines = [
            "📍 Wi-Fi Zone (physical place)",
            "",
            "Wi-Fi Zone is the name of a physical student area on the SDU campus where students can sit and use campus wireless internet.",
            "",
            "The exact coordinates of Wi-Fi Zone are not specified in the available campus location information. Please refer to the SDU campus map for navigation.",
            "",
            "For in-person directions, visit the Student Service Center (SSC) in Block B (1st floor) or the Advisor Desk in Block D.",
            "",
            "Source: Student Community Guide",
        ]
        return "\n".join(lines).strip()

    # A specific place that is not documented must not be silently replaced by a similar one.
    unknown = _unknown_campus_place(t)
    if unknown and ("canteen" in t or _looks_like_location_question(t)):
        label, hint = unknown
        lines = [
            f'❓ I did not find "{label}" in the available campus information.',
            "",
            f"The campus guide lists {hint}.",
            "",
            "Did you mean that place? If you meant a different place, check the SDU campus map or ask the Student Service Center (SSC) in Block B (1st floor) or the Advisor Desk in Block D.",
            "",
            "Source: Student Community Guide",
        ]
        return "\n".join(lines).strip()

    # Canteen questions: only the Red Canteen is documented.
    if "canteen" in t and _looks_like_location_question(t):
        return _CANTEEN_ANSWER

    return None


# ---------------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------------
@app.post("/webhook")
async def webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    if WEBHOOK_SECRET and x_telegram_bot_api_secret_token != WEBHOOK_SECRET:
        raise HTTPException(status_code=401, detail="invalid secret token")

    try:
        data = await request.json()
    except Exception:
        return Response(status_code=200)

    return await anyio.to_thread.run_sync(_process_webhook, data)


def _process_webhook(data: dict) -> Response:
    update_id = data.get("update_id")
    if isinstance(update_id, int) and _mark_seen(_SEEN_UPDATE_IDS, update_id):
        return Response(status_code=200)

    message = data.get("message")
    if not message:
        return Response(status_code=200)

    chat = message.get("chat", {})
    chat_id = str(chat.get("id", ""))
    message_id = message.get("message_id")
    if chat_id and message_id is not None:
        if _mark_seen(_SEEN_MESSAGE_KEYS, f"{chat_id}:{message_id}"):
            return Response(status_code=200)
    sender = " ".join(filter(None, [chat.get("first_name", ""), chat.get("last_name", "")])).strip() or "Unknown"
    raw_text = (message.get("text") or "").strip()
    if not raw_text:
        return Response(status_code=200)

    # Normalize bot commands: /cmd@BotName -> /cmd (common in group chats)
    text = raw_text
    if text.startswith("/"):
        parts = text.split(None, 1)
        head = parts[0]
        if "@" in head:
            head = head.split("@", 1)[0]
            text = head + ((" " + parts[1]) if len(parts) > 1 else "")
    lower = text.lower()
    command = lower.split()[0] if lower.startswith("/") else ""

    session_id = get_current_session_id(chat_id)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Group privacy: in group/supergroup chats, only respond to commands or @mentions
    chat_type = chat.get("type", "")
    if chat_type in ("group", "supergroup"):
        is_command = lower.startswith("/")
        mentions_bot = f"@{BOT_USERNAME}" in raw_text
        if not is_command and not mentions_bot:
            return Response(status_code=200)

    if command.startswith("/") and "-" in command:
        corrected = command.replace("-", "_")
        if corrected in {
            "/kb_edit", "/kb_add", "/kb_remove", "/kb_list", "/kb_read",
            "/deadline_add", "/deadline_list", "/deadline_remove", "/my_deadlines",
            "/reset_deadlines", "/set_timezone",
        }:
            _send_message(chat_id, f"Use {corrected} — command names use underscores, not hyphens.")
            return Response(status_code=200)

    try:
        # /start command
        if command == "/start":
            result = _send_message(chat_id, WELCOME_MESSAGE)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/start", WELCOME_MESSAGE)
            log_query(now, "System", "English", "answered", "User started bot with /start")
            return Response(status_code=200)

        # /new command - start a fresh conversation session
        if command in ("/new", "/newsession", "/reset"):
            new_session_id = start_new_session(chat_id)
            reply = "✅ Started a new session. Your previous chat context is cleared. How can I help you?"
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(new_session_id, sender, text, reply)
            log_query(now, "System", "English", "answered", "User started a new session")
            return Response(status_code=200)

        # /menu command
        if command == "/menu":
            result = _send_message(chat_id, MENU_MESSAGE)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/menu", MENU_MESSAGE)
            return Response(status_code=200)

        # /help command
        if command == "/help":
            help_message = STAFF_HELP_MESSAGE if _is_staff_chat(chat_id) else HELP_MESSAGE
            result = _send_message(chat_id, help_message)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/help", help_message)
            return Response(status_code=200)

        # /profile command
        if command == "/profile":
            prof = get_profile(chat_id)
            if prof:
                reply = (
                    f"🎓 Your academic profile:\n\n"
                    f"Degree: {prof.get('degree', 'N/A')}\n"
                    f"Major: {prof.get('major', 'N/A')}\n"
                    f"Year: {prof.get('year', 'N/A')}\n"
                    f"Updated: {_friendly_utc(prof.get('updated_at_utc'))}\n\n"
                    f"To update, send: 'I am a [degree] [major] student, year [number]'"
                )
            else:
                reply = (
                    "No academic profile set yet.\n\n"
                    "Tell me your degree, major, and year (e.g. 'I am a 2nd year Bachelor Computer Science student')."
                )
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/profile", reply)
            return Response(status_code=200)

        # Advisor escalation flow
        if command == "/advisor":
            set_user_state(chat_id, {"awaiting_advisor_question": True})
            reply = "Please write your question for the advisor, and I will forward it as a support ticket."
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/advisor", reply)
            return Response(status_code=200)

        state = get_user_state(chat_id)
        if state.get("awaiting_advisor_question"):
            if lower in ("/cancel", "cancel"):
                clear_user_state(chat_id)
                reply = "Advisor request cancelled."
                result = _send_message(chat_id, reply)
                if not result["success"]:
                    print(f"SEND_FAILED: {result['error']}")
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            if not text.startswith("/"):
                clear_user_state(chat_id)
                ticket_id = f"T-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{chat_id[-4:]}"
                escalation_context = text.strip()
                create_ticket(ticket_id, chat_id, sender, escalation_context, now, session_id)
                notify = (
                    "🚨 New Escalation Ticket\n\n"
                    f"Student: {sender}\n"
                    f"Question: {escalation_context}\n\n"
                    f"Ticket ID: {ticket_id}\n"
                    "Staff can use /tickets in the staff group to view open tickets.\n"
                    f"To answer and close: /resolve {ticket_id} <your answer>"
                )
                if STAFF_GROUP_CHAT_ID:
                    _send_message(STAFF_GROUP_CHAT_ID, notify)
                reply = "Your question has been sent to a human advisor. They will follow up with you."
                result = _send_message(chat_id, reply)
                if not result["success"]:
                    print(f"SEND_FAILED: {result['error']}")
                _save_session_transcript(session_id, sender, text, reply)
                log_query(now, "Other / Not covered", _language_label(escalation_context), "answered", escalation_context[:160])
                return Response(status_code=200)
            clear_user_state(chat_id)

        # US-02: a bare menu number opens that topic instead of reaching the model.
        menu_choice = lower.strip().rstrip(".").strip()
        if not text.startswith("/") and menu_choice in MENU_TOPICS:
            topic_doc = _menu_topic_doc(menu_choice)
            if topic_doc is not None:
                reply = _menu_topic_reply(topic_doc)
                result = _send_message(chat_id, reply)
                if not result["success"]:
                    print(f"SEND_FAILED: {result['error']}")
                _remember_answer(chat_id, text, reply)
                _save_session_transcript(session_id, sender, text, reply)
                log_query(
                    now,
                    topic_doc.category,
                    "English",
                    "answered",
                    f"Menu choice {menu_choice}",
                )
                return Response(status_code=200)

        # Building-specific dormitory questions answer from the matching document.
        if not text.startswith("/"):
            for patterns, suffix in TOPIC_DOC_PATTERNS:
                if any(pattern in lower for pattern in patterns):
                    topic_doc = _doc_by_suffix(suffix)
                    if topic_doc is not None:
                        reply = _menu_topic_reply(topic_doc)
                        result = _send_message(chat_id, reply)
                        if not result["success"]:
                            print(f"SEND_FAILED: {result['error']}")
                        _remember_answer(chat_id, text, reply)
                        _save_session_transcript(session_id, sender, text, reply)
                        log_query(now, "Dormitory", "English", "answered", text[:160])
                        return Response(status_code=200)

        if lower in ("advisor", "ticket", "human", "escalate"):
            set_user_state(chat_id, {"awaiting_advisor_question": True})
            reply = "Please write your question for the advisor, and I will forward it as a support ticket."
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, text, reply)
            return Response(status_code=200)

        # /tickets command (staff group only)
        if command == "/tickets":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: This command is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/tickets", reply)
                return Response(status_code=200)
            tickets = list_open_tickets()
            lines = ["📋 Open support tickets:"]
            if not tickets:
                lines.append("None.")
            else:
                for t in tickets:
                    tid = t.get('ticket_id', 'N/A')
                    ctx = " ".join(str(t.get('context', '')).split())
                    if not ctx:
                        ctx = "(no question)"
                    lines.append(f"• {tid}: {t.get('sender','Unknown')} — {ctx[:120]}")
                    lines.append(f"  Reply: /resolve {tid} <your answer>")
            reply = "\n".join(lines).rstrip()
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/tickets", reply)
            return Response(status_code=200)

        # /resolve command (staff group only): answer and close a ticket
        if command in ("/resolve", "/answer", "/close"):
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: This command is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, command, reply)
                return Response(status_code=200)
            parts = text.split(None, 2)
            if len(parts) < 3:
                reply = "Usage: /resolve <ticket_id> <your answer>\nExample: /resolve T-20261116120000-1234 Please visit SSC in Block B with your student ID."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            ticket_id = parts[1].strip()
            answer_text = parts[2].strip()
            ticket = get_ticket(ticket_id)
            if not ticket:
                reply = f"Ticket not found: {ticket_id}"
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            if ticket.get("status") == "resolved":
                reply = f"Ticket {ticket_id} is already resolved."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)

            resolved = resolve_ticket(ticket_id, answer_text)
            if not resolved:
                reply = f"Could not resolve ticket {ticket_id}. It may have been resolved already."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)

            student_id = str(ticket.get("user_id", "")).strip()
            notify_student = (
                f"✅ Reply from SDU Help Desk advisor\n\n"
                f"Ticket: {ticket_id}\n"
                f"Your question: {str(ticket.get('context','')).strip()}\n\n"
                f"Answer:\n{answer_text}"
            )
            delivered = False
            if student_id:
                send_res = _send_message(student_id, notify_student)
                delivered = bool(send_res.get("success"))
                if not delivered:
                    print(f"TICKET_REPLY_SEND_FAILED: {send_res.get('error')}")

            reply = (
                f"✅ Ticket {ticket_id} resolved.\n"
                f"Student notified: {'Yes' if delivered else 'No'}"
            )
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, text, reply)
            log_query(now, "Other / Not covered", "English", "answered", f"Staff resolved ticket {ticket_id}")
            return Response(status_code=200)

        # /summary is deprecated: /stats is the single staff analytics report.
        if command == "/summary":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: This command is only available inside the authorized staff group."
            else:
                reply = "📈 Use /stats — the full help desk report replaced /summary."
            _send_message(chat_id, reply)
            _save_session_transcript(session_id, sender, "/summary", reply)
            return Response(status_code=200)

        # US-11: /kb_edit <path> — advisor edits an existing KB document
        if command == "/kb_edit":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: KB editing is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_edit", reply)
                return Response(status_code=200)
            parts = text.split("|", 2)
            if len(parts) < 2:
                reply = (
                    "Usage: /kb_edit <relative_path> | <new_content> | [new_title]\n"
                    "Example: /kb_edit knowledge_base/tuition/tuition_and_fees.md | New content here... | Updated Title\n"
                    "Provide at least content to update.\n"
                    "Title is optional - keeps existing title if omitted."
                )
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_edit", reply)
                return Response(status_code=200)
            rel_path = parts[0].strip()
            # Strip command name if present (e.g. /kb_edit@botname path | content)
            if rel_path.lower().startswith("/kb_edit"):
                rel_path = rel_path[len("/kb_edit"):].strip()
            abs_path = resolve_kb_path(rel_path)
            if not _kb_path_is_safe(abs_path):
                reply = "❌ Path must be inside knowledge_base/."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_edit", reply)
                return Response(status_code=200)
            if not os.path.exists(abs_path):
                reply = f"KB document not found: {rel_path}\nUse /kb_list to see available documents."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_edit", reply)
                return Response(status_code=200)
            new_content = parts[1].strip() if len(parts) > 1 else None
            new_title = parts[2].strip() if len(parts) > 2 else None
            # Read existing document to preserve title if not provided
            try:
                with open(abs_path, "r", encoding="utf-8") as fh:
                    existing_content = fh.read()
            except Exception as exc:
                reply = f"❌ Failed to read KB document: {exc}"
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_edit", reply)
                return Response(status_code=200)
            # Build new content with front-matter
            if new_content:
                # Extract existing front-matter to preserve fields
                fm, existing_body = _parse_front_matter(existing_content)
                new_title = new_title or str(fm.get("title", rel_path))
                new_category = str(fm.get("category", "advisor_defined"))
                new_menu_title = str(fm.get("menu_title", new_title))
                new_menu_number = fm.get("menu_number")
                new_keywords = fm.get("keywords", [])
                new_menu_summary = str(fm.get("menu_summary", ""))
                new_source_label = str(fm.get("source_label", "advisors"))
                new_content_full = (
                    f"---\n"
                    f"title: \"{new_title}\"\n"
                    f"category: {new_category}\n"
                    f"menu_title: \"{new_menu_title}\"\n"
                    f"menu_number: {new_menu_number}\n"
                    f"keywords: {new_keywords}\n"
                    f"menu_summary: \"{new_menu_summary}\"\n"
                    f"source_label: \"{new_source_label}\"\n"
                    f"---\n\n"
                    f"{new_content}\n"
                )
                success, msg = write_kb_doc(rel_path, new_content_full)
                if success:
                    n_docs = reload_docs()
                    reply = (
                        f"✅ KB document updated: {rel_path}\n"
                        f"Knowledge base reloaded ({n_docs} documents). Changes are live immediately."
                    )
                else:
                    reply = f"❌ Failed to write KB document: {msg}"
            elif new_title:
                # Just rename - update the title in front-matter
                fm, existing_body = _parse_front_matter(existing_content)
                fm["title"] = new_title
                fm["menu_title"] = new_title
                new_content_full = (
                    f"---\n"
                    f"title: \"{new_title}\"\n"
                    f"category: {str(fm.get('category', 'advisor_defined'))}\n"
                    f"menu_title: \"{new_title}\"\n"
                    f"menu_number: {fm.get('menu_number')}\n"
                    f"keywords: {fm.get('keywords', [])}\n"
                    f"menu_summary: \"{str(fm.get('menu_summary', ''))}\"\n"
                    f"source_label: \"{str(fm.get('source_label', 'advisors'))}\"\n"
                    f"---\n\n"
                    f"{existing_body}\n"
                )
                success, msg = write_kb_doc(rel_path, new_content_full)
                if success:
                    n_docs = reload_docs()
                    reply = (
                        f"✅ KB document renamed: {rel_path}\n"
                        f"New title: {new_title}\n"
                        f"Knowledge base reloaded ({n_docs} documents). Changes are live immediately."
                    )
                else:
                    reply = f"❌ Failed to rename KB document: {msg}"
            else:
                reply = "Usage: /kb_edit <relative_path> | <new_title> | <new_content>\nProvide at least a title or content to edit."
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/kb_edit", reply)
            return Response(status_code=200)

        # US-11: /kb_remove <path> — advisor removes a KB document
        if command == "/kb_remove":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: KB removal is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_remove", reply)
                return Response(status_code=200)
            parts = text.split(None, 1)
            if len(parts) < 2:
                reply = (
                    "Usage: /kb_remove <relative_path>\n"
                    "Example: /kb_remove knowledge_base/advisor_defined/kb-fact-you-cannot-change-your-advisor-group.md"
                )
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_remove", reply)
                return Response(status_code=200)
            rel_path = parts[1].strip()
            success, msg = remove_kb_doc(rel_path)
            if success:
                n_docs = reload_docs()
                reply = (
                    f"✅ KB document removed: {rel_path}\n"
                    f"Knowledge base reloaded ({n_docs} documents). Changes are live immediately."
                )
            else:
                reply = f"❌ Failed to remove KB document: {msg}"
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/kb_remove", reply)
            return Response(status_code=200)

        # US-11: /kb_add <path> — advisor adds a new KB document
        # US-11: /kb_add <title> | <content> | [path] — advisor adds a KB fact/doc.
        # If path omitted, saves to advisor_defined/ with slug from title.
        if command == "/kb_add":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: KB editing is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_add", reply)
                return Response(status_code=200)
            parts = text.split("|", 2)
            if len(parts) < 2:
                reply = (
                    "Usage: /kb_add <title> | <content> | [path]\n"
                    "Example: /kb_add You cannot change your advisor group | Students cannot change their assigned advisor group.\n"
                    "Example with path: /kb_add Library hours | Open 24/7 during exams | knowledge_base/campus_services/library.md"
                )
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_add", reply)
                return Response(status_code=200)
            title_hint = parts[0].strip()
            # Strip "/kb_add" prefix if present (when invoked as /kb_add@botname)
            if title_hint.lower().startswith("/kb_add"):
                title_hint = title_hint[len("/kb_add"):].strip()
            # Strip "/kb_add" prefix from title if present
            if title_hint.lower().startswith("/kb_add"):
                title_hint = title_hint[len("/kb_add"):].strip()
            fact_text = parts[1].strip()
            rel_path = parts[2].strip() if len(parts) > 2 else None
            if not title_hint or not fact_text:
                reply = "Both title and content are required. Usage: /kb_add <title> | <content> | [path]"
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_add", reply)
                return Response(status_code=200)
            success, msg = create_advisor_kb_fact(fact_text, title_hint=title_hint, relative_path=rel_path)
            if success:
                n_docs = reload_docs()
                reply = (
                    f"✅ KB document created: {msg}\n"
                    f"Knowledge base reloaded ({n_docs} documents). Changes are live immediately."
                )
            else:
                reply = f"❌ Failed to create KB document: {msg}"
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/kb_add", reply)
            return Response(status_code=200)

        if command == "/kb_list":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: KB listing is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_list", reply)
                return Response(status_code=200)
            docs = list_kb_docs()
            if not docs:
                reply = "No KB documents found."
            else:
                lines = ["📚 Knowledge Base Documents:"]
                for d in docs:
                    lines.append(f"• {d['path']} ({d['category']})")
                reply = "\n".join(lines)
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/kb_list", reply)
            return Response(status_code=200)

        # US-11: /kb_read <path> — advisor reads a KB document
        if command == "/kb_read":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: KB reading is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_read", reply)
                return Response(status_code=200)
            parts = text.split(None, 1)
            if len(parts) < 2:
                reply = (
                    "Usage: /kb_read <relative_path>\n"
                    "Example: /kb_read knowledge_base/advisor_defined/kb-add-changing-advisor-group.md"
                )
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_read", reply)
                return Response(status_code=200)
            rel_path = parts[1].strip()
            abs_path = resolve_kb_path(rel_path)
            if not _kb_path_is_safe(abs_path):
                reply = "❌ Path must be inside knowledge_base/."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_read", reply)
                return Response(status_code=200)
            if not os.path.exists(abs_path):
                reply = f"KB document not found: {rel_path}"
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/kb_read", reply)
                return Response(status_code=200)
            try:
                with open(abs_path, "r", encoding="utf-8") as fh:
                    content = fh.read()
                if len(content) > 3500:
                    content = content[:3500] + "\n\n... (truncated)"
                reply = f"📄 {rel_path}\n\n{content}"
            except Exception as exc:
                reply = f"❌ Failed to read KB document: {exc}"
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/kb_read", reply)
            return Response(status_code=200)

        # US-12: /rate up|down [feedback] — student rates the last bot answer
        if command == "/rate":
            parts = text.split(None, 2)
            if len(parts) < 2 or parts[1].strip().lower() not in ("up", "down"):
                reply = "Usage: /rate up  or  /rate down [optional feedback]\nExample: /rate down the answer was inaccurate"
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/rate", reply)
                return Response(status_code=200)
            rating = parts[1].strip().lower()
            feedback = parts[2].strip() if len(parts) > 2 else ""
            state = get_user_state(chat_id)
            last_q = state.get("last_bot_question", "")
            last_a = state.get("last_bot_answer", "")
            if not last_q or not last_a:
                reply = "No recent answer to rate. Ask a question first, then rate it."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/rate", reply)
                return Response(status_code=200)
            save_rating(chat_id, last_q, last_a, rating, now, feedback)
            emoji = "👍" if rating == "up" else "👎"
            reply = f"{emoji} Thank you for your feedback!"
            if rating == "down" and not feedback:
                state = get_user_state(chat_id)
                state["awaiting_rating_feedback"] = {"question": last_q, "answer": last_a}
                set_user_state(chat_id, state)
                reply += "\n\n💡 Optional: reply with why you didn't like this answer (e.g. 'inaccurate', 'outdated', 'unclear'). I'll record your feedback."
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/rate", reply)
            return Response(status_code=200)

        # US-12: /ratings — staff view rating statistics
        # Subcommands:
        #   /ratings                    - summary with truncated answers
        #   /ratings full <N>           - show full answer for rating #N
        #   /ratings reset              - clear all ratings (confirmation required)
        if command == "/ratings":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: This command is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, "/ratings", reply)
                return Response(status_code=200)

            parts = text.split(None, 2)
            sub = parts[1].strip().lower() if len(parts) > 1 else ""

            # --- /ratings full <N> ---
            if sub == "full":
                if len(parts) < 3:
                    reply = "Usage: /ratings full <N>\nExample: /ratings full 1"
                    _send_message(chat_id, reply)
                    _save_session_transcript(session_id, sender, "/ratings full", reply)
                    return Response(status_code=200)
                try:
                    idx = int(parts[2].strip())
                except ValueError:
                    reply = "Usage: /ratings full <N>\nExample: /ratings full 1"
                    _send_message(chat_id, reply)
                    _save_session_transcript(session_id, sender, "/ratings full", reply)
                    return Response(status_code=200)
                details = get_rating_details(limit=10)
                if idx < 1 or idx > len(details):
                    reply = f"❌ Invalid rating number. Valid range: 1-{len(details)}"
                    _send_message(chat_id, reply)
                    _save_session_transcript(session_id, sender, "/ratings full", reply)
                    return Response(status_code=200)
                d = details[idx - 1]
                emoji = "👍" if d["rating"] == "up" else "👎"
                q = d["question"].replace("\n", " ")
                a = d["answer"].replace("\n", " ")
                fb = d.get("feedback", "")
                fb_text = f"\n\n💬 Feedback: {fb}" if fb else ""
                reply = (
                    f"{emoji} Rating #{idx}\n\n"
                    f"Q: \"{q}\"\n\n"
                    f"A: \"{a}\"{fb_text}"
                )
                result = _send_message(chat_id, reply)
                if not result["success"]:
                    print(f"SEND_FAILED: {result['error']}")
                _save_session_transcript(session_id, sender, "/ratings full", reply)
                return Response(status_code=200)

            # --- /ratings reset ---
            if sub == "reset":
                if len(parts) > 2 and parts[2].strip().lower() == "confirm":
                    # Actually delete all ratings
                    if _use_db:
                        try:
                            _db_exec("DELETE FROM ratings")
                        except Exception as exc:
                            reply = f"❌ Failed to clear ratings: {exc}"
                            _send_message(chat_id, reply)
                            _save_session_transcript(session_id, sender, text, reply)
                            return Response(status_code=200)
                    else:
                        _save("ratings.json", [])
                    reply = "✅ All feedback ratings have been removed."
                else:
                    # Show confirmation prompt
                    reply = (
                        "⚠️ Are you sure you want to remove ALL feedback ratings?\n\n"
                        "This action cannot be undone.\n\n"
                        "Run /ratings reset confirm to confirm."
                    )
                result = _send_message(chat_id, reply)
                if not result["success"]:
                    print(f"SEND_FAILED: {result['error']}")
                _save_session_transcript(session_id, sender, "/ratings reset", reply)
                return Response(status_code=200)

            # --- /ratings (summary) ---
            stats = get_rating_summary()
            total = stats.get("total", 0)
            up = stats.get("up", 0)
            down = stats.get("down", 0)
            pct = (up / total * 100) if total > 0 else 0

            details = get_rating_details(limit=10)
            detail_lines = []
            for i, d in enumerate(details, 1):
                emoji = "👍" if d["rating"] == "up" else "👎"
                q = d["question"].replace("\n", " ")[:70]
                a = d["answer"].replace("\n", " ")
                a_short = (a[:90] + "...") if len(a) > 90 else a
                fb = d.get("feedback", "")
                fb_text = f"\n      Feedback: {fb}" if fb else ""
                detail_lines.append(f"{emoji} #{i} Q: \"{q}\"\n      A: \"{a_short}\"{fb_text}")

            reply = (
                "📊 Student Feedback Summary\n\n"
                f"Total ratings: {total}\n"
                f"👍 Helpful: {up}\n"
                f"👎 Not helpful: {down}\n"
                f"Positive rate: {pct:.0f}%\n"
            )
            if detail_lines:
                reply += "\nRecent ratings:\n" + "\n".join(detail_lines)
                reply += "\n\n💡 Answers are truncated. Use /ratings full <N> to see the full answer."
                reply += "\n💡 Use /ratings reset to clear all ratings (confirmation required)."
            else:
                reply += "\nNo ratings yet."

            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, "/ratings", reply)
            return Response(status_code=200)

        if command == "/set_timezone":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: Changing the timezone is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            arg_str = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
            if not arg_str:
                tz, canonical = _get_timezone()
                label = _offset_label(datetime.now(tz))
                reply = (
                    f"🕒 Current timezone: {canonical} ({label})\n\n"
                    "Usage: /set_timezone <UTC offset or IANA name>\n"
                    "Examples: /set_timezone +05:00 · /set_timezone UTC · /set_timezone Asia/Almaty"
                )
            else:
                try:
                    tz, canonical = _resolve_timezone(arg_str)
                except ValueError:
                    reply = (
                        "❌ Invalid timezone. Use an offset such as +05:00 or an IANA name such as Asia/Almaty.\n"
                        "Example: /set_timezone +05:00"
                    )
                else:
                    set_setting(TIMEZONE_SETTING_KEY, canonical)
                    _clear_timezone_cache()
                    label = _offset_label(datetime.now(tz))
                    reply = (
                        f"✅ Timezone set to {canonical} ({label}).\n"
                        "Deadline times are now entered and displayed in this timezone."
                    )
            _send_message(chat_id, reply)
            _save_session_transcript(session_id, sender, text, reply)
            return Response(status_code=200)

        if command == "/deadline_add":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: Adding deadlines is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            tz, tz_name = _get_timezone()
            tz_label = _offset_label(datetime.now(tz))
            if "/" in tz_name:
                tz_label = f"{tz_name} ({tz_label})"
            arg_str = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
            parts = [p.strip() for p in arg_str.split("|", 2)]
            if len(parts) < 2 or not parts[0] or not parts[1]:
                reply = (
                    "Usage: /deadline_add <title> | <YYYY-MM-DD [HH:MM]> | [description]\n"
                    f"Times are entered in {tz_label}. Date only means 23:59 local.\n"
                    "Use /set_timezone to change it.\n\n"
                    "Example: /deadline_add Tuition Payment | 2026-12-15 18:00 | Fall semester final deadline"
                )
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            title = parts[0]
            due_utc = _parse_due_date_utc(parts[1])
            if not due_utc:
                reply = (
                    f"❌ Invalid date format. Use YYYY-MM-DD or YYYY-MM-DD HH:MM ({tz_label}).\n"
                    "For DST-ambiguous or nonexistent local times, use explicit UTC: 2026-12-15T13:00:00Z.\n\n"
                    "Example: 2026-12-15 or 2026-12-15 18:00"
                )
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            desc = parts[2] if len(parts) > 2 else ""
            rec = create_deadline(title=title, due_date_utc=due_utc, user_id="all", created_by=chat_id, description=desc)
            reply = (
                f"✅ Deadline #{rec['id']} scheduled\n\n"
                f"Title: {rec['title']}\n"
                f"Due: {_format_local_time(rec['due_date_utc'])}\n"
                "Students can view it with /my_deadlines."
            )
            if desc:
                reply += f"\nDetails: {desc}"
            _send_message(chat_id, reply)
            _save_session_transcript(session_id, sender, text, reply)
            return Response(status_code=200)

        if command == "/deadline_list":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: Listing all deadlines is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            items = list_deadlines(user_id=None, include_past=False)
            if not items:
                reply = "📅 No upcoming deadlines scheduled."
            else:
                ordered = sorted(
                    items,
                    key=lambda d: (
                        d.get("due_date_utc") or "",
                        int(d.get("id") or 0),
                    ),
                )
                shown, page, pages = _page_slice(ordered, _requested_page(text))
                now_dt = datetime.now(timezone.utc)
                header = (
                    f"📅 Upcoming Scheduled Deadlines · {len(shown)} of {len(items)}\n"
                    f"Ordered by reminder date · page {page} of {pages}"
                )
                cards = [_deadline_card(d, now_dt) for d in shown]
                reply = header + "\n\n" + "\n\n".join(cards) + _page_footer("deadline_list", page, pages)
            _send_message(chat_id, reply)
            _save_session_transcript(session_id, sender, text, reply)
            return Response(status_code=200)

        if command == "/deadline_remove":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: Removing deadlines is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            parts = text.split(None, 1)
            if len(parts) < 2 or not parts[1].strip().isdigit():
                reply = "Usage: /deadline_remove <id>\nExample: /deadline_remove 1"
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            dl_id = int(parts[1].strip())
            removed = delete_deadline(dl_id)
            reply = f"✅ Deadline #{dl_id} removed." if removed else f"❌ Deadline #{dl_id} not found."
            _send_message(chat_id, reply)
            _save_session_transcript(session_id, sender, text, reply)
            return Response(status_code=200)

        if command == "/reset_deadlines":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: Resetting deadlines is only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            parts = text.split(None, 1)
            arg_str = parts[1].strip().lower() if len(parts) > 1 else ""
            if arg_str != "confirm":
                reply = (
                    "⚠️ Reset all deadlines to the SDU academic calendar defaults?\n"
                    "This also removes advisor-added deadlines.\n"
                    "Send /reset_deadlines confirm to proceed."
                )
            else:
                defaults = academic_calendar.load_defaults()
                if not defaults.get("events"):
                    reply = "❌ Could not load calendar defaults (site and fallback unavailable). Nothing was reset."
                else:
                    removed = delete_all_deadlines()
                    result = ensure_calendar_defaults(defaults=defaults, force=True)
                    reply = (
                        "✅ Deadlines reset to SDU calendar defaults.\n"
                        f"Removed previous: {removed}\n"
                        f"Loaded: {result['imported']}\n"
                        f"Semester: {result['semester'] or 'unknown'}\n"
                        f"Source: {result['source']}\n\n"
                        "Advisors can still use /deadline_add and /deadline_remove."
                    )
            _send_message(chat_id, reply)
            _save_session_transcript(session_id, sender, text, reply)
            return Response(status_code=200)

        # US-13: /my_deadlines (all users)
        if command == "/my_deadlines":
            items = list_deadlines(user_id=chat_id, include_past=False)
            if not items:
                reply = "📅 No upcoming academic deadlines right now."
            else:
                now_dt = datetime.now(timezone.utc)
                ordered = sorted(
                    items,
                    key=lambda d: (
                        d.get("due_date_utc") or "",
                        int(d.get("id") or 0),
                    ),
                )
                shown, page, pages = _page_slice(ordered, _requested_page(text))
                header = (
                    f"📅 Upcoming Academic Deadlines · {len(shown)} of {len(items)}\n"
                    f"Ordered by reminder date · page {page} of {pages}"
                )
                cards = [_deadline_card(d, now_dt) for d in shown]
                reply = header + "\n\n" + "\n\n".join(cards) + _page_footer("my_deadlines", page, pages)
            _send_message(chat_id, reply)
            _save_session_transcript(session_id, sender, text, reply)
            return Response(status_code=200)

        if command == "/stats":
            if not _is_staff_chat(chat_id):
                reply = "🔒 Access Restricted: Help desk analytics are only available inside the authorized staff group."
                _send_message(chat_id, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)
            data = get_full_analytics()
            q = data["queries"]
            t = data["tickets"]
            r = data["ratings"]

            merged_categories: dict[str, int] = {}
            for key, value in q["top_categories"]:
                name = str(key).strip().lower() or "other / not covered"
                merged_categories[name] = merged_categories.get(name, 0) + int(value)
            top_categories = sorted(merged_categories.items(), key=lambda kv: kv[1], reverse=True)[:6]
            cat_lines = [f"• {name.capitalize()}: {value}" for name, value in top_categories] or ["• None"]
            lang_lines = [
                f"• {k}: {v}"
                for k, v in sorted(q["by_language"].items(), key=lambda x: (-x[1], str(x[0])))
            ] or ["• None"]
            unans_lines = [
                f"• {' '.join(str(u.get('summary', '')).split())[:90]}"
                for u in q["unanswered"][:3]
            ] or ["• None"]

            reply = (
                "📈 SDU Help Desk Analytics & Report\n\n"
                f"Inquiries: {q['total']} total ({q['answered']} answered, {q['answered_rate']}% coverage)\n\n"
                "Top inquiry categories:\n"
                + "\n".join(cat_lines)
                + "\n\nLanguages:\n"
                + "\n".join(lang_lines)
                + f"\n\nEscalations & Tickets:\n"
                f"• Total tickets: {t['total']}\n"
                f"• Open: {t['open']}\n"
                f"• Resolved: {t['resolved']}\n"
                f"• Resolution rate: {t['resolution_rate']}%\n\n"
                f"Student Feedback:\n"
                f"• Total ratings: {r['total']} (👍 {r['up']} / 👎 {r['down']}, {r['positive_rate']}% positive)\n\n"
                f"Scheduled Deadlines: {data['upcoming_deadlines']} upcoming\n\n"
                "Recent unanswered inquiries:\n"
                + "\n".join(unans_lines)
            )
            _send_message(chat_id, reply)
            _save_session_transcript(session_id, sender, text, reply)
            return Response(status_code=200)
        state = get_user_state(chat_id)
        awaiting_feedback = state.get("awaiting_rating_feedback")
        if awaiting_feedback:
            last_q = awaiting_feedback.get("question", "")
            last_a = awaiting_feedback.get("answer", "")
            feedback_text = text.strip()
            looks_like_new_question = "?" in feedback_text or len(feedback_text) > 160
            if feedback_text.startswith("/") or looks_like_new_question:
                # A command or a new question cancels the optional feedback prompt.
                state.pop("awaiting_rating_feedback", None)
                set_user_state(chat_id, state)
            else:
                if feedback_text:
                    save_rating(chat_id, last_q, last_a, "down", now, feedback_text)
                    reply = f"📝 Feedback recorded: \"{feedback_text}\""
                else:
                    reply = "Feedback not recorded (empty message)."
                state.pop("awaiting_rating_feedback", None)
                set_user_state(chat_id, state)
                result = _send_message(chat_id, reply)
                if not result["success"]:
                    print(f"SEND_FAILED: {result['error']}")
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)

        # US-12: /ratings reset uses an explicit "confirm" argument, handled above.

        if command:
            reply = (
                f"Unknown command: {command}\n\n"
                "Send /help to see the available commands, or write your question in plain text."
            )
            _send_message(chat_id, reply)
            _save_session_transcript(session_id, sender, text, reply)
            return Response(status_code=200)

        # в”Ђв”Ђ US-04: Document dispatch commands в”Ђв”Ђ
        # Handle requests for specific documents like "send me the campus map"
        doc_keywords = {
            "campus map": "campus_map_image",
            "tuition regulation": "tuition_fees_regulation_pdf",
            "tuition fees regulation": "tuition_fees_regulation_pdf",
            "academic calendar": "academic_calendar",
            "dormitory boys": "dormitory_boys_house",
            "dormitory girls": "dormitory_girls_house",
            "student service center": "student_service_center_services",
            "petition forms": "petition_forms",
            "campus wifi": "campus_wifi_info",
            "academic regulations": "academic_regulations_all",
        }

        doc_requested = None
        for keyword, resource_id in doc_keywords.items():
            if keyword in lower:
                doc_requested = resource_id
                break

        if doc_requested:
            resource = get_dispatch_resource(doc_requested)
            if not resource:
                reply = "❌ I couldn't find that document. Please contact the SSC in Block B."
                result = _send_message(chat_id, reply)
                if not result["success"]:
                    print(f"SEND_FAILED: {result['error']}")
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)

            mode = resource.get("dispatch_mode", "link")

            if mode == "unavailable":
                reply = (
                    f"❌ {resource.get('title', 'Document')} is not available for download.\n\n"
                    f"Reason: {resource.get('reason', 'No reason provided.')}\n\n"
                    f"Please contact the SSC in Block B for assistance."
                )
                result = _send_message(chat_id, reply)
                if not result["success"]:
                    print(f"SEND_FAILED: {result['error']}")
                _remember_answer(chat_id, text, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)

            if mode == "link":
                url = resource.get("url", "")
                reply = (
                    f"🔗 {resource.get('title', 'Document')}\n\n"
                    f"Link: {url}\n\n"
                    f"This is the official source. Please visit the link for the full document."
                )
                result = _send_message(chat_id, reply)
                if not result["success"]:
                    print(f"SEND_FAILED: {result['error']}")
                _remember_answer(chat_id, text, reply)
                _save_session_transcript(session_id, sender, text, reply)
                return Response(status_code=200)

            if mode == "file":
                file_path = resource.get("file", "")
                if not file_path:
                    reply = f"❌ File path not configured for {resource.get('title', 'Document')}."
                    result = _send_message(chat_id, reply)
                    if not result["success"]:
                        print(f"SEND_FAILED: {result['error']}")
                    _save_session_transcript(session_id, sender, text, reply)
                    return Response(status_code=200)

                # Resolve relative path
                base_dir = os.path.dirname(os.path.abspath(__file__))
                abs_path = os.path.join(base_dir, file_path)

                if file_path.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp")):
                    result = _send_photo(chat_id, abs_path)
                else:
                    result = _send_document(chat_id, abs_path)

                if not result["success"]:
                    print(f"DOC_SEND_FAILED: {result.get('error')}")
                    reply = (
                        f"❌ I could not send {resource.get('title', 'that document')} right now. "
                        "Please try again later or contact the SSC in Block B."
                    )
                    _send_message(chat_id, reply)
                else:
                    reply = f"📎 Here is your document: {resource.get('title', 'Document')}"
                    _send_message(chat_id, reply)

                _remember_answer(chat_id, text, reply)
                _save_session_transcript(session_id, sender, text, reply if result["success"] else f"Document dispatch failed: {result.get('error', 'unknown')}")
                return Response(status_code=200)

        # US-08: Profile setting from natural language (a short statement, not a question)
        if _looks_like_profile_statement(text):
            prof = _parse_profile_text(text)
            save_profile(chat_id, prof["degree"], prof["year"], prof["major"], text[:200], now)
            reply = (
                "✅ Profile updated!\n\n"
                f"Degree: {prof['degree']}\n"
                f"Major: {prof['major']}\n"
                f"Year: {prof['year'] if prof['year'] is not None else 'N/A'}\n\n"
                "Use /profile to view it anytime."
            )
            result = _send_message(chat_id, reply)
            if not result["success"]:
                print(f"SEND_FAILED: {result['error']}")
            _save_session_transcript(session_id, sender, text, reply)
            return Response(status_code=200)

        # Normal Q&A path — grounded LLM answer with profile context
        profile = get_profile(chat_id)
        kb_docs = find_relevant_docs(text)
        location_reply = _build_location_answer_if_known(text, kb_docs)
        if location_reply:
            reply = location_reply
        else:
            reply = anyio.from_thread.run(partial(answer, profile=profile), text, NVIDIA_API_KEY)

        # Handle source citation — use the official URL of each KB doc
        import re as _re
        if kb_docs:
            # Remove any existing source lines (the handler adds exactly one below)
            reply = _re.sub(SOURCE_LINE_PATTERN, "", reply)
            reply = _re.sub(r"(?i)\[\s*Source\s*:[^\]]*\]", "", reply)
            reply = _re.sub(r"(?m)^\s*📖\s*Student Community Guide\s*$", "", reply, flags=_re.IGNORECASE)
            reply = _re.sub(r"(?m)^\s*Student Community Guide\s*$", "", reply, flags=_re.IGNORECASE)
            # Cite the document that actually drove the answer (top match).
            labels = []
            primary = _source_for_doc(kb_docs[0]) if kb_docs else ""
            if primary:
                labels.append(primary)
            source_labels = set(labels) or {"Student Community Guide"}
            # Remove "official" claims only when source is advisor-defined (not official)
            source_labels_str = ", ".join(labels) or "Student Community Guide"
            is_official_source = any(
                lbl and lbl.lower() not in ("advisors", "student community guide")
                for lbl in source_labels
            )
            if not is_official_source:
                reply = _re.sub(r"(?i)\baccording to official (?:sdu |university )?(?:policy|regulations?|knowledge base)\b", "according to advisors", reply)
                reply = _re.sub(r"(?i)\bthe official (?:sdu |university )?(?:policy|regulations?|knowledge base)\b", "advisors", reply)
                reply = _re.sub(r"(?i)\bofficial sdu (?:policy|knowledge base)\b", "advisors", reply)
                reply = _re.sub(r"(?i)\bofficial university regulations\b", "advisors", reply)
            # Add proper source line
            reply = reply.rstrip() + f"\n\nSource: {source_labels_str}"
        else:
            # No KB docs found — remove any source references
            reply = _re.sub(SOURCE_LINE_PATTERN, "", reply)
            reply = _re.sub(r"(?m)^\s*📖\s*Student Community Guide\s*$", "", reply, flags=_re.IGNORECASE)
            reply = _re.sub(r"(?m)^\s*Student Community Guide\s*$", "", reply, flags=_re.IGNORECASE)
            reply = reply.rstrip()

        base_dir = os.path.dirname(os.path.abspath(__file__))

        # Handle send markers emitted by model (e.g. [send:documents/assets/SDU_map.jpg])
        send_markers = re.findall(r"\[send:([^\]\n]+)\]", reply)
        if send_markers:
            reply = re.sub(r"\n?\[send:[^\]\n]+\]\n?", "\n", reply).strip()
        for marker in send_markers:
            rel = marker.strip()
            rel = rel.replace("\\", "/")
            # normalize common prefixes
            for prefix in ("sdu-helpdesk-bot/", "/opt/render/project/src/", "src/"):
                if rel.startswith(prefix):
                    rel = rel[len(prefix):]
            abs_path = os.path.join(base_dir, rel)
            if os.path.exists(abs_path):
                if rel.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp")):
                    result = _send_photo(chat_id, abs_path)
                else:
                    result = _send_document(chat_id, abs_path)
                if not result["success"]:
                    print(f"SEND_MARKER_FAILED: {result['error']}")

        # Auto-dispatch campus map for physical location/navigation queries when relevant
        location_terms = [
            "where is", "location", "located", "navigate", "navigation", "map", "campus map",
            "how to get", "how to find", "direction", "room", "cabinet", "block", "hall",
            "bochka", "bochki", "wifi zone", "wi-fi zone", "canteen", "red canteen",
            "a1", "a2", "b1", "b2", "c1", "c2", "d1", "d2", "d117", "d218", "d116", "d217", "d113", "d214", "e117", "e221",
            "где", "как найти", "локац", "аудитор", "бочка", "бочки", "вайфай зона", "қайда",
        ]
        is_location_query = any(t in lower for t in location_terms)
        has_campus_doc = any(
            ("campus_map_and_cabinets" in (d.path or "").replace("\\", "/")) or ("campus map" in (d.title or "").lower())
            for d in kb_docs
        )
        if is_location_query and has_campus_doc and not send_markers:
            map_path = os.path.join(base_dir, "documents", "assets", "SDU_map.jpg")
            if os.path.exists(map_path):
                result = _send_photo(chat_id, map_path)
                if not result["success"]:
                    print(f"MAP_DISPATCH_FAILED: {result['error']}")

        # Save last Q&A for rating (US-12)
        _remember_answer(chat_id, text, reply)

        result = _send_message(chat_id, reply)
        if not result["success"]:
            print(f"SEND_FAILED: {result['error']}")
        _save_session_transcript(session_id, sender, text, reply)
        category = kb_docs[0].category if kb_docs else "Other / Not covered"
        log_query(now, category, _language_label(text), "answered" if kb_docs else "not covered", text[:160])
        return Response(status_code=200)
    except Exception as exc:
        print(f"WEBHOOK_ERROR: {type(exc).__name__}: {str(exc)[:300]}")
        error_reply = (
            "Something went wrong on my side. Please try again, or type /advisor "
            "to reach a human advisor."
        )
        _send_message(chat_id, error_reply)
        return Response(status_code=200)
