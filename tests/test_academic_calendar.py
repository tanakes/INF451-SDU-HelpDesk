"""Tests for academic-calendar deadline defaults and reset-to-defaults command."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import academic_calendar
import db
import main


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_use_db", False)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    db.init_schema()
    return tmp_path


SAMPLE_HTML = """
<html><body>
<h2>Fall semester 2026</h2>
<p><strong>01.09.2026</strong><br>Classes start</p>
<p><strong>02.09.2026 – 07.09.2026</strong><br>Add/drop window</p>
<p><strong>02.09.2026 – 07.09.2026</strong><br>Add/drop window</p>
<h2>Spring semester 2027</h2>
<p><strong>March 8, 2027</strong><br>International Women’s Day</p>
<p><strong>March 21-23, 2027</strong><br>Nauryz</p>
<h2>Fall semester preparation</h2>
<p><strong>01.01.2020</strong><br>Staff-only event</p>
</body></html>
"""


def test_parse_calendar_dedupes_and_parses_dates():
    parsed = academic_calendar.parse_calendar(SAMPLE_HTML)
    assert parsed["semesters"] == ["Fall semester 2026", "Spring semester 2027"]
    events = parsed["events"]
    assert len(events) == 4
    assert all(event["semester"] != "Fall semester preparation" for event in events)
    by_title = {event["title"]: event for event in events}
    assert by_title["Add/drop window"]["due_date"] == "2026-09-07"
    assert by_title["International Women’s Day"]["due_date"] == "2027-03-08"
    assert by_title["Nauryz"]["due_date"] == "2027-03-23"
    assert len({event["source_key"] for event in events}) == 4


def test_load_defaults_uses_snapshot_when_site_fails(tmp_path, monkeypatch):
    snapshot = tmp_path / "calendar.json"
    snapshot.write_text(
        json.dumps({"semesters": ["Fall semester 2026"], "events": [
            {"title": "Snapshot event", "date_text": "01.12.2026", "due_date": "2026-12-01",
             "semester": "Fall semester 2026", "source_key": "abc123"}
        ]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(academic_calendar, "SNAPSHOT_PATH", str(snapshot))

    def fail(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(academic_calendar.httpx, "get", fail)
    feed = academic_calendar.load_defaults()
    assert feed["source"] == "snapshot"
    assert feed["events"][0]["title"] == "Snapshot event"


def test_current_semester_prefers_semester_around_today():
    events = [
        {"due_date": "2026-09-01", "semester": "Fall semester 2026"},
        {"due_date": "2026-12-26", "semester": "Fall semester 2026"},
        {"due_date": "2027-01-18", "semester": "Spring semester 2027"},
        {"due_date": "2027-05-09", "semester": "Spring semester 2027"},
    ]
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    assert academic_calendar.current_semester(events, now) == "Fall semester 2026"
    now = datetime(2027, 2, 1, tzinfo=timezone.utc)
    assert academic_calendar.current_semester(events, now) == "Spring semester 2027"


def _feed(days_ahead: int = 3, title: str = "Calendar event") -> dict:
    due = (date.today() + timedelta(days=days_ahead)).isoformat()
    return {
        "source": "snapshot",
        "semesters": ["Fall semester 2026"],
        "events": [{
            "title": title,
            "date_text": due,
            "due_date": due,
            "semester": "Fall semester 2026",
            "source_key": f"key-{title}",
        }],
    }


def test_calendar_defaults_seed_once_and_keep_advisor_rows(isolated_db, monkeypatch):
    monkeypatch.setattr(main.academic_calendar, "load_defaults", lambda *a, **k: _feed())
    first = main.ensure_calendar_defaults()
    assert first["status"] == "updated"
    assert first["imported"] == 1
    rows = db.list_deadlines(user_id=None, include_past=True)
    assert len(rows) == 1
    assert rows[0]["source"] == "academic_calendar"
    assert rows[0]["semester"] == "Fall semester 2026"

    db.create_deadline("Advisor deadline", "2030-01-01T13:00:00Z", created_by="-1001")
    again = main.ensure_calendar_defaults()
    assert again["status"] == "unchanged"
    assert [row["title"] for row in db.list_deadlines(user_id=None, include_past=True)] == [
        "Calendar event", "Advisor deadline"
    ]

    changed = main.ensure_calendar_defaults(defaults=_feed(title="New calendar event"), force=True)
    assert changed["status"] == "updated"
    titles = [row["title"] for row in db.list_deadlines(user_id=None, include_past=True)]
    assert titles == ["New calendar event", "Advisor deadline"]


def test_reset_deadlines_command(isolated_db, monkeypatch):
    sent: list[tuple[str, str]] = []

    def fake_send(chat_id, text):
        sent.append((str(chat_id), text))
        return {"success": True}

    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "STAFF_GROUP_CHAT_ID", "-1001234567890")
    monkeypatch.setattr(main.academic_calendar, "load_defaults", lambda *a, **k: _feed())

    client = TestClient(main.app)
    staff_chat = {"id": -1001234567890, "type": "supergroup", "title": "Staff"}
    dm_chat = {"id": 99999, "type": "private", "first_name": "Student"}

    def post(update_id, chat, text):
        return client.post("/webhook", json={
            "update_id": update_id,
            "message": {"message_id": update_id, "chat": chat, "text": text},
        })

    db.create_deadline("Advisor deadline", "2030-01-01T13:00:00Z", created_by="-1001")
    assert post(3001, dm_chat, "/reset_deadlines confirm").status_code == 200
    assert "Access Restricted" in sent[-1][1]

    assert post(3002, staff_chat, "/reset-deadlines").status_code == 200
    assert "Use /reset_deadlines" in sent[-1][1]

    assert post(3003, staff_chat, "/reset_deadlines").status_code == 200
    assert "confirm" in sent[-1][1]
    assert len(db.list_deadlines(user_id=None, include_past=True)) == 1

    assert post(3004, staff_chat, "/reset_deadlines confirm").status_code == 200
    assert "Deadlines reset" in sent[-1][1]
    rows = db.list_deadlines(user_id=None, include_past=True)
    assert [row["title"] for row in rows] == ["Calendar event"]
    assert rows[0]["source"] == "academic_calendar"


def test_register_commands_uses_staff_chat_scope(monkeypatch):
    calls = []

    class FakeResponse:
        status_code = 200

    def fake_post(url, json=None, timeout=None):
        calls.append((url, json))
        return FakeResponse()

    monkeypatch.setattr(main, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(main, "STAFF_GROUP_CHAT_ID", "-1001234567890")
    monkeypatch.setattr(main.httpx, "post", fake_post)

    result = main.register_telegram_commands()

    assert result == {"global": 200, "staff": 200}
    assert len(calls) == 2
    assert calls[0][1]["commands"] == main.PUBLIC_COMMANDS
    assert "scope" not in calls[0][1]
    assert calls[1][1]["scope"] == {"type": "chat", "chat_id": -1001234567890}
    assert calls[1][1]["commands"] == main.BOT_COMMANDS
    assert "reset_deadlines" in {c["command"] for c in calls[1][1]["commands"]}


def test_deadline_lists_are_paged_ten_per_message(isolated_db, monkeypatch):
    sent: list[str] = []

    def fake_send(chat_id, text):
        sent.append(text)
        return {"success": True}

    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "STAFF_GROUP_CHAT_ID", "-1001234567890")

    for number in range(12):
        db.create_deadline(
            f"Page deadline {number + 1}",
            f"2030-02-{number + 1:02d}T13:00:00Z",
            created_by="-1001234567890",
        )

    client = TestClient(main.app)
    dm_chat = {"id": 99999, "type": "private", "first_name": "Student"}
    staff_chat = {"id": -1001234567890, "type": "supergroup", "title": "Staff"}

    def post(update_id, chat, text):
        return client.post("/webhook", json={
            "update_id": update_id,
            "message": {"message_id": update_id, "chat": chat, "text": text},
        })

    assert post(4001, dm_chat, "/my_deadlines").status_code == 200
    page_one = sent[-1]
    assert len([line for line in page_one.splitlines() if line.startswith("• ")]) == 10
    assert "Page 1 of 2" in page_one
    assert "next: /my_deadlines 2" in page_one

    assert post(4002, dm_chat, "/my_deadlines 2").status_code == 200
    page_two = sent[-1]
    assert len([line for line in page_two.splitlines() if line.startswith("• ")]) == 2
    assert "Page 2 of 2" in page_two
    assert "no more pages" in page_two

    assert post(4003, staff_chat, "/deadline_list 2").status_code == 200
    staff_page_two = sent[-1]
    assert len([line for line in staff_page_two.splitlines() if line.startswith("• ")]) == 2
    assert "Page 2 of 2" in staff_page_two
    assert "no more pages" in staff_page_two

    assert post(4004, dm_chat, "/my_deadlines nope").status_code == 200
    assert "Page 1 of 2" in sent[-1]


def test_delete_all_deadlines_restarts_postgres_ids(monkeypatch):
    queries: list[str] = []

    def fake_exec(query, params=(), fetch=None):
        queries.append(query)
        if query.startswith("DELETE FROM deadlines"):
            return [(1,), (2,)]
        return None

    monkeypatch.setattr(db, "_use_db", True)
    monkeypatch.setattr(db, "_db_exec", fake_exec)

    assert db.delete_all_deadlines() == 2
    assert queries[0] == "DELETE FROM deadlines RETURNING id"
    assert any("setval" in query and "pg_get_serial_sequence" in query for query in queries)
