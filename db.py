"""Database layer - persistent storage.

Uses Postgres/Neon when DATABASE_URL is set; otherwise falls back to JSON files
under DATA_DIR (default: ./data). On Render, local files are ephemeral unless a
persistent disk is mounted and DATA_DIR points to it.
"""
from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Optional

DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DATABASE_URL = (os.environ.get("DATABASE_URL") or "").strip()

_use_db = False
_psycopg = None
if DATABASE_URL:
    try:
        import psycopg as _psycopg_mod  # type: ignore

        _psycopg = _psycopg_mod
        _use_db = True
    except Exception:
        _psycopg = None
        _use_db = False

_THREAD = threading.local()


def _path(name: str) -> str:
    os.makedirs(DATA_DIR, exist_ok=True)
    return os.path.join(DATA_DIR, name)


def _load(name: str) -> list:
    p = _path(name)
    if not os.path.exists(p):
        return []
    try:
        with open(p, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return []


def _save(name: str, rows: list) -> None:
    p = _path(name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, indent=2, ensure_ascii=False)


def _load_settings() -> dict:
    p = _path("settings.json")
    if not os.path.exists(p):
        return {}
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_settings(data: dict) -> None:
    p = _path("settings.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)


def get_setting(key: str, default: str = "") -> str:
    if _use_db:
        try:
            row = _db_exec("SELECT value FROM bot_settings WHERE key=%s", (key,), fetch="one")
            if row and row[0]:
                return str(row[0])
        except Exception:
            pass
    return str(_load_settings().get(key, default))


def set_setting(key: str, value: str) -> None:
    if _use_db:
        _db_exec(
            "INSERT INTO bot_settings (key, value) VALUES (%s, %s) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (str(key), str(value)),
        )
    # Mirror locally so a transient DB read failure cannot reset the setting.
    data = _load_settings()
    data[str(key)] = str(value)
    try:
        _save_settings(data)
    except Exception:
        pass


@contextmanager
def tx():
    yield None


def _reset_connection() -> None:
    """Drop the thread-local connection so the next query reconnects cleanly."""
    conn = getattr(_THREAD, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
    _THREAD.conn = None


def _get_connection():
    """Reuse one connection per worker thread instead of connecting per query."""
    conn = getattr(_THREAD, "conn", None)
    if conn is not None and not getattr(conn, "closed", False):
        return conn
    try:
        conn = _psycopg.connect(DATABASE_URL, connect_timeout=10)
    except TypeError:
        conn = _psycopg.connect(DATABASE_URL)
    _THREAD.conn = conn
    return conn


def _db_exec(query: str, params: tuple = (), fetch: str | None = None):
    if not _use_db or _psycopg is None:
        raise RuntimeError("database not configured")
    conn = _get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(query, params)
                if fetch == "one":
                    return cur.fetchone()
                if fetch == "all":
                    return cur.fetchall()
                return None
    except Exception:
        _reset_connection()
        raise


def init_schema() -> None:
    if _use_db and _psycopg is not None:
        statements = (
            """
            CREATE TABLE IF NOT EXISTS query_log (
                id BIGSERIAL PRIMARY KEY,
                timestamp_utc TEXT,
                category TEXT,
                language TEXT,
                outcome TEXT,
                summary TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS student_profiles (
                user_id TEXT PRIMARY KEY,
                degree TEXT,
                year INTEGER,
                major TEXT,
                raw_text TEXT,
                updated_at_utc TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS tickets (
                ticket_id TEXT PRIMARY KEY,
                user_id TEXT,
                sender TEXT,
                context TEXT,
                created_at TEXT,
                session_id TEXT,
                status TEXT,
                resolution_message TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                sender TEXT,
                channel TEXT,
                last_active_utc TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS session_transcripts (
                id BIGSERIAL PRIMARY KEY,
                session_id TEXT,
                timestamp_utc TEXT,
                user_msg TEXT,
                bot_reply TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS user_state (
                user_id TEXT PRIMARY KEY,
                state_json TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ratings (
                id SERIAL PRIMARY KEY,
                user_id TEXT,
                question TEXT,
                answer TEXT,
                rating TEXT,
                feedback TEXT,
                timestamp_utc TEXT
            )
            """,
            "ALTER TABLE ratings ADD COLUMN IF NOT EXISTS feedback TEXT",
            "ALTER TABLE ratings DROP CONSTRAINT IF EXISTS ratings_pkey",
            "ALTER TABLE ratings ADD COLUMN IF NOT EXISTS id SERIAL PRIMARY KEY",
            """
            CREATE TABLE IF NOT EXISTS kb_documents (
                id BIGSERIAL PRIMARY KEY,
                rel_path TEXT UNIQUE,
                title TEXT,
                category TEXT,
                keywords TEXT,
                menu_summary TEXT,
                source_label TEXT,
                body TEXT,
                raw TEXT,
                created_at TIMESTAMP DEFAULT NOW(),
                updated_at TIMESTAMP DEFAULT NOW()
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS deadlines (
                id SERIAL PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT,
                due_date_utc TEXT NOT NULL,
                user_id TEXT NOT NULL,
                created_by TEXT NOT NULL,
                notified INTEGER DEFAULT 0,
                notified_at TEXT,
                created_at TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS bot_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
            "ALTER TABLE deadlines ADD COLUMN IF NOT EXISTS source TEXT DEFAULT 'advisor'",
            "ALTER TABLE deadlines ADD COLUMN IF NOT EXISTS source_key TEXT",
            "ALTER TABLE deadlines ADD COLUMN IF NOT EXISTS semester TEXT",
            "ALTER TABLE deadlines ADD COLUMN IF NOT EXISTS start_date_utc TEXT",
            "ALTER TABLE deadlines ADD COLUMN IF NOT EXISTS end_date_utc TEXT",
            "ALTER TABLE deadlines ADD COLUMN IF NOT EXISTS reminder_kind TEXT DEFAULT 'single'",
        )
        conn = None
        try:
            # One connection with autocommit keeps statement failures isolated
            # without paying a new connection round trip for every DDL call.
            try:
                conn = _psycopg.connect(DATABASE_URL, connect_timeout=10)
            except TypeError:
                conn = _psycopg.connect(DATABASE_URL)
            conn.autocommit = True
            with conn.cursor() as cur:
                for statement in statements:
                    try:
                        cur.execute(statement)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        return

    os.makedirs(DATA_DIR, exist_ok=True)
    for name in ["query_log.json", "student_profiles.json", "tickets.json", "sessions.json", "user_state.json", "deadlines.json"]:
        if not os.path.exists(_path(name)):
            _save(name, [])
    if not os.path.exists(_path("settings.json")):
        _save_settings({})


def log_query(timestamp_utc: str, category: str, language: str, outcome: str, summary: str):
    if _use_db:
        try:
            _db_exec(
                "INSERT INTO query_log (timestamp_utc, category, language, outcome, summary) VALUES (%s,%s,%s,%s,%s)",
                (timestamp_utc, category, language, outcome, summary),
            )
            return
        except Exception:
            pass
    rows = _load("query_log.json")
    rows.append({
        "timestamp_utc": timestamp_utc,
        "category": category,
        "language": language,
        "outcome": outcome,
        "summary": summary,
    })
    _save("query_log.json", rows)


def get_profile(user_id: str) -> Optional[dict]:
    if _use_db:
        try:
            row = _db_exec(
                "SELECT user_id, degree, year, major, raw_text, updated_at_utc FROM student_profiles WHERE user_id=%s",
                (str(user_id),),
                fetch="one",
            )
            if not row:
                return None
            return {
                "user_id": row[0], "degree": row[1], "year": row[2], "major": row[3],
                "raw_text": row[4], "updated_at_utc": row[5],
            }
        except Exception:
            pass
    rows = _load("student_profiles.json")
    for r in rows:
        if str(r.get("user_id")) == str(user_id):
            return r
    return None


def save_profile(user_id: str, degree: str, year, major: str, raw_text: str, updated_at_utc: str):
    if _use_db:
        try:
            _db_exec(
                """
                INSERT INTO student_profiles (user_id, degree, year, major, raw_text, updated_at_utc)
                VALUES (%s,%s,%s,%s,%s,%s)
                ON CONFLICT (user_id) DO UPDATE SET
                    degree=EXCLUDED.degree, year=EXCLUDED.year, major=EXCLUDED.major,
                    raw_text=EXCLUDED.raw_text, updated_at_utc=EXCLUDED.updated_at_utc
                """,
                (str(user_id), degree, year, major, raw_text, updated_at_utc),
            )
            return
        except Exception:
            pass
    rows = _load("student_profiles.json")
    rows = [r for r in rows if str(r.get("user_id")) != str(user_id)]
    rows.append({
        "user_id": str(user_id),
        "degree": degree,
        "year": year,
        "major": major,
        "raw_text": raw_text,
        "updated_at_utc": updated_at_utc,
    })
    _save("student_profiles.json", rows)


def create_ticket(ticket_id: str, user_id: str, sender: str, context: str, created_at: str, session_id: Optional[str]):
    if _use_db:
        try:
            _db_exec(
                """
                INSERT INTO tickets (ticket_id, user_id, sender, context, created_at, session_id, status, resolution_message)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                """,
                (ticket_id, str(user_id), sender, context, created_at, session_id, "pending", None),
            )
            return
        except Exception:
            pass
    rows = _load("tickets.json")
    rows.append({
        "ticket_id": ticket_id,
        "user_id": str(user_id),
        "sender": sender,
        "context": context,
        "created_at": created_at,
        "session_id": session_id,
        "status": "pending",
        "resolution_message": None,
    })
    _save("tickets.json", rows)


def list_open_tickets() -> list[dict]:
    if _use_db:
        try:
            rows = _db_exec(
                "SELECT ticket_id, user_id, sender, context, created_at, session_id, status, resolution_message FROM tickets WHERE status=%s ORDER BY created_at DESC",
                ("pending",),
                fetch="all",
            ) or []
            return [{
                "ticket_id": r[0], "user_id": r[1], "sender": r[2], "context": r[3],
                "created_at": r[4], "session_id": r[5], "status": r[6], "resolution_message": r[7],
            } for r in rows]
        except Exception:
            pass
    rows = _load("tickets.json")
    return [r for r in rows if r.get("status") == "pending"]


def get_ticket(ticket_id: str) -> Optional[dict]:
    if _use_db:
        try:
            row = _db_exec(
                "SELECT ticket_id, user_id, sender, context, created_at, session_id, status, resolution_message FROM tickets WHERE ticket_id=%s",
                (ticket_id,),
                fetch="one",
            )
            if not row:
                return None
            return {
                "ticket_id": row[0], "user_id": row[1], "sender": row[2], "context": row[3],
                "created_at": row[4], "session_id": row[5], "status": row[6], "resolution_message": row[7],
            }
        except Exception:
            pass
    rows = _load("tickets.json")
    for r in rows:
        if r.get("ticket_id") == ticket_id:
            return r
    return None


def resolve_ticket(ticket_id: str, resolution_message: str) -> bool:
    if _use_db:
        try:
            row = _db_exec(
                "UPDATE tickets SET status=%s, resolution_message=%s WHERE ticket_id=%s AND status=%s RETURNING ticket_id",
                ("resolved", resolution_message, ticket_id, "pending"),
                fetch="one",
            )
            return bool(row)
        except Exception:
            pass
    rows = _load("tickets.json")
    updated = False
    for r in rows:
        if r.get("ticket_id") == ticket_id and r.get("status") == "pending":
            r["status"] = "resolved"
            r["resolution_message"] = resolution_message
            updated = True
            break
    if updated:
        _save("tickets.json", rows)
    return updated


def get_user_state(user_id: str) -> dict:
    if _use_db:
        try:
            row = _db_exec("SELECT state_json FROM user_state WHERE user_id=%s", (str(user_id),), fetch="one")
            if not row or not row[0]:
                return {}
            return json.loads(row[0])
        except Exception:
            pass
    rows = _load("user_state.json")
    for r in rows:
        if str(r.get("user_id")) == str(user_id):
            return r.get("state") or {}
    return {}


def set_user_state(user_id: str, state: dict):
    if _use_db:
        try:
            payload = json.dumps(state, ensure_ascii=False)
            _db_exec(
                """
                INSERT INTO user_state (user_id, state_json) VALUES (%s,%s)
                ON CONFLICT (user_id) DO UPDATE SET state_json=EXCLUDED.state_json
                """,
                (str(user_id), payload),
            )
            return
        except Exception:
            pass
    rows = _load("user_state.json")
    rows = [r for r in rows if str(r.get("user_id")) != str(user_id)]
    rows.append({"user_id": str(user_id), "state": state})
    _save("user_state.json", rows)


def clear_user_state(user_id: str):
    if _use_db:
        try:
            _db_exec("DELETE FROM user_state WHERE user_id=%s", (str(user_id),))
            return
        except Exception:
            pass
    rows = _load("user_state.json")
    rows = [r for r in rows if str(r.get("user_id")) != str(user_id)]
    _save("user_state.json", rows)


def save_session(session_id: str, sender: str, channel: str):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if _use_db:
        try:
            _db_exec(
                """
                INSERT INTO sessions (session_id, sender, channel, last_active_utc)
                VALUES (%s,%s,%s,%s)
                ON CONFLICT (session_id) DO UPDATE SET
                    sender=EXCLUDED.sender, channel=EXCLUDED.channel, last_active_utc=EXCLUDED.last_active_utc
                """,
                (session_id, sender, channel, ts),
            )
            return
        except Exception:
            pass
    rows = _load("sessions.json")
    rows = [r for r in rows if r.get("session_id") != session_id]
    rows.append({
        "session_id": session_id,
        "sender": sender,
        "channel": channel,
        "last_active_utc": ts,
    })
    _save("sessions.json", rows)


def append_session_transcript(session_id: str, user_msg: str, bot_reply: str):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if _use_db:
        try:
            _db_exec(
                "INSERT INTO session_transcripts (session_id, timestamp_utc, user_msg, bot_reply) VALUES (%s,%s,%s,%s)",
                (session_id, ts, user_msg, bot_reply),
            )
            return
        except Exception:
            pass
    rows = _load(f"session_{session_id}.json")
    rows.append({
        "timestamp_utc": ts,
        "user": user_msg,
        "bot": bot_reply,
    })
    _save(f"session_{session_id}.json", rows)


def get_query_log_summary(limit_recent: int = 5) -> dict:
    summary = {
        "total": 0,
        "by_outcome": {},
        "by_category": {},
        "by_language": {},
        "recent": [],
        "unanswered": [],
    }
    rows = []
    if _use_db:
        try:
            all_rows = _db_exec(
                "SELECT timestamp_utc, category, language, outcome, summary FROM query_log ORDER BY id DESC",
                fetch="all",
            ) or []
            rows = [{
                "timestamp_utc": r[0], "category": r[1], "language": r[2], "outcome": r[3], "summary": r[4],
            } for r in all_rows]
        except Exception:
            rows = []
    if not rows:
        rows = list(reversed(_load("query_log.json")))

    # Keep only actual student questions in helpdesk summary (exclude system/operational logs)
    filtered = []
    for r in rows:
        category = (r.get("category") or "").strip()
        text = " ".join(str(r.get("summary") or "").split()).strip()
        if not text:
            continue
        low = text.lower()
        if category == "System":
            continue
        if low.startswith("user started bot") or low.startswith("user started a new session"):
            continue
        if low.startswith("staff requested") or low.startswith("staff resolved ticket"):
            continue
        r = dict(r)
        r["summary"] = text
        filtered.append(r)

    summary["total"] = len(filtered)
    unanswered = []
    for r in filtered:
        outcome = (r.get("outcome") or "unknown").strip().lower()
        category = r.get("category") or "Unknown"
        language = r.get("language") or "Unknown"
        summary["by_outcome"][outcome] = summary["by_outcome"].get(outcome, 0) + 1
        summary["by_category"][category] = summary["by_category"].get(category, 0) + 1
        summary["by_language"][language] = summary["by_language"].get(language, 0) + 1
        if outcome in ("not covered", "not_covered", "unanswered", "failed", "error"):
            unanswered.append(r)
    summary["recent"] = filtered[: max(0, int(limit_recent))]
    summary["unanswered"] = unanswered[:5]
    return summary


def get_current_session_id(chat_id: str) -> str:
    state = get_user_state(chat_id)
    sid = state.get("current_session_id")
    if isinstance(sid, str) and sid.strip():
        return sid
    return f"tg-{chat_id}"


def start_new_session(chat_id: str) -> str:
    state = get_user_state(chat_id)
    new_sid = f"tg-{chat_id}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
    state["current_session_id"] = new_sid
    state.pop("awaiting_advisor_question", None)
    set_user_state(chat_id, state)
    return new_sid


# ---------------------------------------------------------------------------
# US-12: Student Feedback & Rating
# ---------------------------------------------------------------------------
def save_rating(user_id: str, question: str, answer: str, rating: str, timestamp_utc: str, feedback: str = ""):
    """Save a student rating for a bot answer. rating is 'up' or 'down'."""
    if _use_db:
        try:
            _db_exec(
                """
                INSERT INTO ratings (user_id, question, answer, rating, feedback, timestamp_utc)
                VALUES (%s,%s,%s,%s,%s,%s)
                """,
                (str(user_id), question[:200], answer[:500], rating, feedback[:500], timestamp_utc),
            )
            return
        except Exception:
            pass
    rows = _load("ratings.json")
    rows = [r for r in rows if not (str(r.get("user_id")) == str(user_id) and r.get("question") == question[:200])]
    rows.append({
        "user_id": str(user_id),
        "question": question[:200],
        "answer": answer[:500],
        "rating": rating,
        "feedback": feedback[:500],
        "timestamp_utc": timestamp_utc,
    })
    _save("ratings.json", rows)


def has_rated(user_id: str, question: str) -> bool:
    """Return True if the student already rated this question."""
    if _use_db:
        try:
            row = _db_exec(
                "SELECT 1 FROM ratings WHERE user_id=%s AND question=%s LIMIT 1",
                (str(user_id), question[:200]),
                fetch="one",
            )
            return bool(row)
        except Exception:
            pass
    rows = _load("ratings.json")
    return any(
        str(r.get("user_id")) == str(user_id) and r.get("question") == question[:200]
        for r in rows
    )


def get_ratings() -> list[dict]:
    """Return all ratings, newest first."""
    if _use_db:
        try:
            rows = _db_exec(
                "SELECT user_id, question, answer, rating, feedback, timestamp_utc FROM ratings ORDER BY timestamp_utc DESC",
                fetch="all",
            ) or []
            return [{
                "user_id": r[0], "question": r[1], "answer": r[2], "rating": r[3], "feedback": r[4] or "", "timestamp_utc": r[5],
            } for r in rows]
        except Exception:
            pass
    rows = _load("ratings.json")
    return list(reversed(rows))


def get_rating_summary() -> dict:
    """Return aggregate rating statistics."""
    rows = get_ratings()
    total = len(rows)
    up = sum(1 for r in rows if r.get("rating") == "up")
    down = sum(1 for r in rows if r.get("rating") == "down")
    return {"total": total, "up": up, "down": down}


def get_rating_details(limit: int = 10) -> list[dict]:
    """Return recent rating details (question, answer, rating, feedback, timestamp) newest first."""
    rows = get_ratings()
    details = []
    for r in rows[:limit]:
        q = r.get("question", "")[:120]
        a = r.get("answer", "")[:2000]
        rating = r.get("rating", "unknown")
        feedback = r.get("feedback", "")
        ts = r.get("timestamp_utc", "")
        details.append({
            "question": q,
            "answer": a,
            "rating": rating,
            "feedback": feedback,
            "timestamp_utc": ts,
        })
    return details


# ---------------------------------------------------------------------------
# KB document persistence (Neon/Postgres) for advisor-defined docs
# ---------------------------------------------------------------------------
def kb_save(rel_path: str, title: str, category: str, keywords: list,
            menu_summary: str, source_label: str, body: str, raw: str) -> bool:
    """Upsert a KB document into Neon/Postgres. Returns True on success."""
    if not _use_db or _psycopg is None:
        return False
    try:
        _db_exec(
            """
            INSERT INTO kb_documents (rel_path, title, category, keywords, menu_summary,
                                      source_label, body, raw, updated_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s, NOW())
            ON CONFLICT (rel_path) DO UPDATE SET
                title=EXCLUDED.title, category=EXCLUDED.category,
                keywords=EXCLUDED.keywords, menu_summary=EXCLUDED.menu_summary,
                source_label=EXCLUDED.source_label, body=EXCLUDED.body,
                raw=EXCLUDED.raw, updated_at=NOW()
            """,
            (rel_path, title, category, json.dumps(keywords, ensure_ascii=False),
             menu_summary, source_label, body, raw),
        )
        return True
    except Exception:
        pass
    return False


def kb_delete(rel_path: str) -> bool:
    """Delete a KB document from Neon/Postgres. Returns True on success."""
    if not _use_db or _psycopg is None:
        return False
    try:
        _db_exec("DELETE FROM kb_documents WHERE rel_path=%s", (rel_path,))
        return True
    except Exception:
        pass
    return False


def kb_load_all() -> list[dict]:
    """Load all KB documents from Neon/Postgres. Returns list of dicts."""
    if not _use_db or _psycopg is None:
        return []
    try:
        rows = _db_exec(
            """
            SELECT rel_path, title, category, keywords, menu_summary,
                   source_label, body, raw
            FROM kb_documents ORDER BY rel_path
            """,
            fetch="all",
        ) or []
        docs = []
        for r in rows:
            docs.append({
                "rel_path": r[0],
                "title": r[1],
                "category": r[2],
                "keywords": json.loads(r[3]) if r[3] else [],
                "menu_summary": r[4] or "",
                "source_label": r[5] or "advisors",
                "body": r[6] or "",
                "raw": r[7] or "",
            })
        return docs
    except Exception:
        pass
    return []


# ---------------------------------------------------------------------------
# US-13: Scheduled Deadline Reminders
# ---------------------------------------------------------------------------
def create_deadline(
    title: str,
    due_date_utc: str,
    user_id: str = "all",
    created_by: str = "system",
    description: str = "",
    source: str = "advisor",
    source_key: str = "",
    semester: str = "",
    start_date_utc: str = "",
    end_date_utc: str = "",
    reminder_kind: str = "single",
) -> dict:
    """Create a deadline reminder and return the saved record."""
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    start_date_utc = start_date_utc or due_date_utc
    end_date_utc = end_date_utc or due_date_utc
    if _use_db:
        try:
            row = _db_exec(
                """
                INSERT INTO deadlines (title, description, due_date_utc, user_id, created_by, notified, created_at,
                                       source, source_key, semester, start_date_utc, end_date_utc, reminder_kind)
                VALUES (%s, %s, %s, %s, %s, 0, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (title, description, due_date_utc, str(user_id), str(created_by), now_utc,
                 source, source_key, semester, start_date_utc, end_date_utc, reminder_kind),
                fetch="one",
            )
            dl_id = row[0] if row else None
            return {
                "id": dl_id,
                "title": title,
                "description": description,
                "due_date_utc": due_date_utc,
                "user_id": str(user_id),
                "created_by": str(created_by),
                "notified": 0,
                "notified_at": None,
                "created_at": now_utc,
                "source": source,
                "source_key": source_key,
                "semester": semester,
                "start_date_utc": start_date_utc,
                "end_date_utc": end_date_utc,
                "reminder_kind": reminder_kind,
            }
        except Exception:
            pass
    rows = _load("deadlines.json")
    next_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
    record = {
        "id": next_id,
        "title": title,
        "description": description,
        "due_date_utc": due_date_utc,
        "user_id": str(user_id),
        "created_by": str(created_by),
        "notified": 0,
        "notified_at": None,
        "created_at": now_utc,
        "source": source,
        "source_key": source_key,
        "semester": semester,
        "start_date_utc": start_date_utc,
        "end_date_utc": end_date_utc,
        "reminder_kind": reminder_kind,
    }
    rows.append(record)
    _save("deadlines.json", rows)
    return record


def list_deadlines(user_id: str | None = None, include_past: bool = False) -> list[dict]:
    """List deadlines sorted by due_date_utc.

    When user_id is None, returns all deadlines (advisor view).
    When user_id is provided, returns deadlines targeting that user_id or 'all'.
    """
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows: list[dict] = []
    if _use_db:
        try:
            raw = _db_exec(
                """
                SELECT id, title, description, due_date_utc, user_id, created_by, notified, notified_at, created_at,
                       source, source_key, semester, start_date_utc, end_date_utc, reminder_kind
                FROM deadlines
                ORDER BY id ASC
                """,
                fetch="all",
            ) or []
            rows = [
                {
                    "id": r[0],
                    "title": r[1],
                    "description": r[2] or "",
                    "due_date_utc": r[3],
                    "user_id": str(r[4]),
                    "created_by": str(r[5]),
                    "notified": int(r[6] or 0),
                    "notified_at": r[7],
                    "created_at": r[8],
                    "source": r[9] or "advisor",
                    "source_key": r[10] or "",
                    "semester": r[11] or "",
                    "start_date_utc": r[12] or r[3],
                    "end_date_utc": r[13] or r[3],
                    "reminder_kind": r[14] or "single",
                }
                for r in raw
            ]
        except Exception:
            rows = []
    if not rows and not _use_db:
        rows = sorted(_load("deadlines.json"), key=lambda r: int(r.get("id", 0)))

    result = []
    for r in rows:
        if user_id is not None and str(r.get("user_id")) not in (str(user_id), "all"):
            continue
        if not include_past and (r.get("due_date_utc") or "") < now_utc:
            continue
        r.setdefault("source", "advisor")
        r.setdefault("source_key", "")
        r.setdefault("semester", "")
        r.setdefault("start_date_utc", r.get("due_date_utc", ""))
        r.setdefault("end_date_utc", r.get("due_date_utc", ""))
        r.setdefault("reminder_kind", "single")
        result.append(r)
    return result


def delete_deadline(deadline_id: int) -> bool:
    """Delete a deadline by id. Returns True if a row was removed."""
    if _use_db:
        try:
            row = _db_exec("DELETE FROM deadlines WHERE id=%s RETURNING id", (int(deadline_id),), fetch="one")
            return bool(row)
        except Exception:
            pass
    rows = _load("deadlines.json")
    new_rows = [r for r in rows if int(r.get("id", -1)) != int(deadline_id)]
    if len(new_rows) == len(rows):
        return False
    _save("deadlines.json", new_rows)
    return True


def delete_deadlines_by_source(source: str) -> int:
    """Delete all deadlines from one source. Returns the number removed."""
    if _use_db:
        try:
            rows = _db_exec(
                "DELETE FROM deadlines WHERE source=%s RETURNING id", (str(source),), fetch="all"
            ) or []
            return len(rows)
        except Exception:
            return 0
    rows = _load("deadlines.json")
    kept = [r for r in rows if str(r.get("source") or "advisor") != str(source)]
    removed = len(rows) - len(kept)
    if removed:
        _save("deadlines.json", kept)
    return removed


def delete_all_deadlines() -> int:
    """Delete every deadline and restart IDs at 1. Returns the number removed."""
    if _use_db:
        try:
            rows = _db_exec("DELETE FROM deadlines RETURNING id", fetch="all") or []
        except Exception:
            return 0
        # Reset the SERIAL generator so a reset reload starts numbering at #1.
        try:
            _db_exec("SELECT setval(pg_get_serial_sequence('deadlines', 'id'), 1, false)")
        except Exception:
            pass
        return len(rows)
    rows = _load("deadlines.json")
    if rows:
        _save("deadlines.json", [])
    return len(rows)


def get_due_unnotified_deadlines(horizon_utc: str, now_utc: str | None = None) -> list[dict]:
    """Return unnotified deadlines due between now_utc and horizon_utc."""
    all_items = list_deadlines(user_id=None, include_past=True)
    lower = (now_utc or "").strip()
    return [
        d for d in all_items
        if int(d.get("notified", 0)) == 0
        and (not lower or (d.get("due_date_utc") or "") >= lower)
        and (d.get("due_date_utc") or "") <= horizon_utc
    ]


def mark_deadline_notified(deadline_id: int, notified_at: str) -> None:
    """Mark a deadline as notified."""
    if _use_db:
        try:
            _db_exec(
                "UPDATE deadlines SET notified=1, notified_at=%s WHERE id=%s",
                (notified_at, int(deadline_id)),
            )
            return
        except Exception:
            pass
    rows = _load("deadlines.json")
    for r in rows:
        if int(r.get("id", -1)) == int(deadline_id):
            r["notified"] = 1
            r["notified_at"] = notified_at
    _save("deadlines.json", rows)


def list_known_student_chat_ids(exclude_ids: set[str] | None = None) -> list[str]:
    """Return distinct numeric Telegram chat IDs for known students."""
    excluded = {str(x) for x in (exclude_ids or set())}
    ids: set[str] = set()
    if _use_db:
        try:
            for table, col in (("student_profiles", "user_id"), ("user_state", "user_id")):
                rows = _db_exec(f"SELECT DISTINCT {col} FROM {table}", fetch="all") or []
                for r in rows:
                    cid = str(r[0] or "").strip()
                    if cid and cid not in excluded and not cid.startswith("-"):
                        ids.add(cid)
        except Exception:
            pass
    else:
        for fname in ("student_profiles.json", "user_state.json"):
            for r in _load(fname):
                cid = str(r.get("user_id") or "").strip()
                if cid and cid not in excluded and not cid.startswith("-"):
                    ids.add(cid)
    return sorted(ids)


# ---------------------------------------------------------------------------
# US-14: Help Desk Analytics & Reports
# ---------------------------------------------------------------------------
def get_ticket_analytics() -> dict:
    """Return ticket volume and resolution rate statistics."""
    rows: list[dict] = []
    if _use_db:
        try:
            raw = _db_exec("SELECT status FROM tickets", fetch="all") or []
            rows = [{"status": r[0]} for r in raw]
        except Exception:
            rows = []
    if not rows and not _use_db:
        rows = _load("tickets.json")

    total = len(rows)
    resolved = sum(1 for r in rows if str(r.get("status", "")).lower() == "resolved")
    open_count = total - resolved
    rate = round((resolved / total) * 100.0, 1) if total > 0 else 0.0
    return {
        "total": total,
        "open": open_count,
        "resolved": resolved,
        "resolution_rate": rate,
    }


def get_full_analytics() -> dict:
    """Return combined query, ticket, rating, and deadline analytics for US-14."""
    q_stats = get_query_log_summary(limit_recent=5)
    t_stats = get_ticket_analytics()
    r_stats = get_rating_summary()
    upcoming = list_deadlines(user_id=None, include_past=False)

    q_total = q_stats.get("total", 0)
    by_outcome = q_stats.get("by_outcome", {})
    answered = by_outcome.get("answered", 0)
    answered_rate = round((answered / q_total) * 100.0, 1) if q_total > 0 else 0.0

    r_total = r_stats.get("total", 0)
    r_up = r_stats.get("up", 0)
    positive_rate = round((r_up / r_total) * 100.0, 1) if r_total > 0 else 0.0

    top_categories = sorted(
        q_stats.get("by_category", {}).items(),
        key=lambda x: (-x[1], str(x[0])),
    )

    return {
        "queries": {
            "total": q_total,
            "answered": answered,
            "answered_rate": answered_rate,
            "by_outcome": by_outcome,
            "top_categories": top_categories,
            "by_language": q_stats.get("by_language", {}),
            "unanswered": q_stats.get("unanswered", []),
        },
        "tickets": t_stats,
        "ratings": {
            "total": r_total,
            "up": r_up,
            "down": r_stats.get("down", 0),
            "positive_rate": positive_rate,
        },
        "upcoming_deadlines": len(upcoming),
    }
