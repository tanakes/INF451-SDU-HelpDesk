"""Tests for Sprint 7 features: US-13 (Scheduled Deadlines) and US-14 (Analytics & Reports)."""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import db
import main


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    """Use an isolated temporary DATA_DIR with JSON fallback."""
    monkeypatch.setattr(db, "_use_db", False)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    db.init_schema()
    return tmp_path


def test_default_timezone_is_kazakhstan(isolated_db):
    assert db.get_setting("timezone", "+05:00") == "+05:00"
    assert main._parse_due_date_utc("2026-12-20 18:00") == "2026-12-20T13:00:00Z"
    assert main._parse_due_date_utc("2026-12-20T13:00:00Z") == "2026-12-20T13:00:00Z"
    assert main._format_local_time("2026-12-20T13:00:00Z") == "2026-12-20 18:00 (UTC+05:00)"


def test_set_timezone_command_and_local_display(isolated_db, monkeypatch):
    sent_messages = []

    def fake_send(chat_id, text):
        sent_messages.append((str(chat_id), text))
        return {"success": True}

    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")
    monkeypatch.setattr(main, "STAFF_GROUP_CHAT_ID", "-1001234567890")

    client = TestClient(main.app)
    staff_chat = {"id": -1001234567890, "type": "supergroup", "title": "Staff"}
    dm_chat = {"id": 99999, "type": "private", "first_name": "Student"}

    def post(update_id, chat, text):
        return client.post("/webhook", json={
            "update_id": update_id,
            "message": {"message_id": update_id, "chat": chat, "text": text},
        })

    r = post(2001, dm_chat, "/set_timezone +03:00")
    assert r.status_code == 200
    assert "Access Restricted" in sent_messages[-1][1]

    r = post(2002, staff_chat, "/set_timezone nonsense")
    assert r.status_code == 200
    assert "Invalid timezone" in sent_messages[-1][1]
    assert db.get_setting("timezone", "+05:00") == "+05:00"

    r = post(2003, staff_chat, "/set_timezone +03:00")
    assert r.status_code == 200
    assert "Timezone set" in sent_messages[-1][1]
    assert db.get_setting("timezone", "+05:00") == "+03:00"

    r = post(2004, staff_chat, "/deadline_add Local test | 2026-12-20 18:00")
    assert r.status_code == 200
    assert "2026-12-20 18:00 (UTC+03:00)" in sent_messages[-1][1]
    assert db.list_deadlines(user_id=None)[0]["due_date_utc"] == "2026-12-20T15:00:00Z"

    r = post(2005, dm_chat, "/my_deadlines")
    assert r.status_code == 200
    assert "2026-12-20 18:00 (UTC+03:00)" in sent_messages[-1][1]

    r = post(2006, staff_chat, "/deadline_list")
    assert r.status_code == 200
    assert "2026-12-20 18:00 (UTC+03:00)" in sent_messages[-1][1]

    post(2007, staff_chat, "/set_timezone +05:00")


def test_deadline_crud_and_due_filter(isolated_db):
    future_due = (datetime.now(timezone.utc) + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    far_due = (datetime.now(timezone.utc) + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")

    d1 = db.create_deadline("Tuition Payment", future_due, user_id="all", created_by="123456789", description="Fall deadline")
    d2 = db.create_deadline("Final Exams", far_due, user_id="12345", created_by="123456789")

    assert d1["id"] == 1
    assert d2["id"] == 2

    all_items = db.list_deadlines(user_id=None)
    assert len(all_items) == 2

    student_999 = db.list_deadlines(user_id="99999")
    assert [x["title"] for x in student_999] == ["Tuition Payment"]

    student_12345 = db.list_deadlines(user_id="12345")
    assert [x["title"] for x in student_12345] == ["Tuition Payment", "Final Exams"]

    horizon = (datetime.now(timezone.utc) + timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    due = db.get_due_unnotified_deadlines(horizon)
    assert [x["id"] for x in due] == [1]

    db.mark_deadline_notified(1, "2026-11-28T00:00:00Z")
    assert db.get_due_unnotified_deadlines(horizon) == []

    assert db.delete_deadline(1) is True
    assert db.delete_deadline(999) is False
    assert [x["id"] for x in db.list_deadlines(user_id=None)] == [2]


def test_reminder_window_ignores_past_and_far_deadlines(isolated_db):
    now = datetime.now(timezone.utc)
    past = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    soon = (now + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    far = (now + timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

    db.create_deadline("Past", past, user_id="all", created_by="-1001234567890")
    db.create_deadline("Soon", soon, user_id="all", created_by="-1001234567890")
    db.create_deadline("Far", far, user_id="all", created_by="-1001234567890")

    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    horizon = (now + timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    due = db.get_due_unnotified_deadlines(horizon, now_str)

    assert [d["title"] for d in due] == ["Soon"]


def test_full_analytics(isolated_db):
    db.log_query("2026-11-27T10:00:00Z", "Tuition", "English", "answered", "How much is tuition?")
    db.log_query("2026-11-27T10:05:00Z", "Tuition", "Russian", "answered", "Стоимость обучения?")
    db.log_query("2026-11-27T10:10:00Z", "Dormitory", "Kazakh", "not covered", "Жатақхана бағасы?")
    db.create_ticket("T-1", "111", "Student A", "Need help", "2026-11-27T10:00:00Z", "tg-111")
    db.create_ticket("T-2", "222", "Student B", "Transcript issue", "2026-11-27T10:01:00Z", "tg-222")
    db.resolve_ticket("T-1", "Resolved by advisor")
    db.save_rating("111", "Q1", "A1", "up", "2026-11-27T10:02:00Z")
    db.save_rating("222", "Q2", "A2", "down", "2026-11-27T10:03:00Z", "unclear")

    analytics = db.get_full_analytics()
    assert analytics["queries"]["total"] == 3
    assert analytics["queries"]["answered"] == 2
    assert analytics["queries"]["answered_rate"] == 66.7
    assert analytics["queries"]["top_categories"][0] == ("Tuition", 2)
    assert analytics["tickets"] == {"total": 2, "open": 1, "resolved": 1, "resolution_rate": 50.0}
    assert analytics["ratings"] == {"total": 2, "up": 1, "down": 1, "positive_rate": 50.0}


def test_parse_due_date_utc(isolated_db):
    assert main._parse_due_date_utc("2026-12-15") == "2026-12-15T18:59:00Z"
    assert main._parse_due_date_utc("2026-12-15 18:30") == "2026-12-15T13:30:00Z"
    assert main._parse_due_date_utc("2026-12-15T09:00:00Z") == "2026-12-15T09:00:00Z"
    assert main._parse_due_date_utc("2026-13-45T99:99:99Z") is None
    assert main._parse_due_date_utc("not-a-date") is None


def test_dst_gap_and_ambiguity_are_rejected(isolated_db, monkeypatch):
    try:
        from zoneinfo import ZoneInfo

        new_york = ZoneInfo("America/New_York")
    except Exception:
        pytest.skip("IANA timezone data unavailable")
    monkeypatch.setattr(main, "_get_timezone", lambda: (new_york, "America/New_York"))

    assert main._parse_due_date_utc("2026-11-01 01:30") is None
    assert main._parse_due_date_utc("2026-03-08 02:30") is None
    assert main._parse_due_date_utc("2026-11-01T05:30:00Z") == "2026-11-01T05:30:00Z"


def test_setting_mirrored_locally_for_db_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_use_db", True)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))

    def fake_exec(query, params=(), fetch=None):
        if query.startswith("INSERT INTO bot_settings"):
            return None
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(db, "_db_exec", fake_exec)
    db.set_setting("timezone", "+03:00")
    assert db.get_setting("timezone", "+05:00") == "+03:00"


def test_format_time_until_accepts_offset_timestamps():
    now = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)

    assert main._format_time_until("2026-12-01T00:00:00+00:00", now) == "in 2d 0h"
    assert main._format_time_until("2026-12-01T00:00:00Z", now) == "in 2d 0h"
    assert main._format_time_until("2026-11-28T00:00:00+00:00", now) == "overdue"
    sub_second_past = (now - timedelta(microseconds=500000)).isoformat().replace("+00:00", "Z")
    assert main._format_time_until(sub_second_past, now) == "overdue"


def test_webhook_deadlines_and_stats(isolated_db, monkeypatch):
    sent_messages = []

    def fake_send(chat_id, text):
        sent_messages.append((str(chat_id), text))
        return {"success": True}

    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")
    monkeypatch.setattr(main, "STAFF_GROUP_CHAT_ID", "-1001234567890")

    client = TestClient(main.app)
    staff_chat = {"id": -1001234567890, "type": "supergroup", "title": "Staff"}
    dm_chat = {"id": 99999, "type": "private", "first_name": "Student"}
    old_advisor_dm = {"id": 123456789, "type": "private", "first_name": "Old advisor"}

    def post(update_id, chat, text):
        return client.post("/webhook", json={
            "update_id": update_id,
            "message": {"message_id": update_id, "chat": chat, "text": text},
        })

    r = post(1001, dm_chat, "/deadline_add Test | 2026-12-20")
    assert r.status_code == 200
    assert "Access Restricted" in sent_messages[-1][1]

    r = post(1002, old_advisor_dm, "/deadline_add Test | 2026-12-20")
    assert r.status_code == 200
    assert "Access Restricted" in sent_messages[-1][1]

    r = post(1003, staff_chat, "/deadline-add Course Add/Drop | 2026-12-20 18:00")
    assert r.status_code == 200
    assert "Use /deadline_add" in sent_messages[-1][1]
    assert db.list_deadlines(user_id=None) == []

    r = post(1004, staff_chat, "/deadline_add Course Add/Drop | 2026-12-20 18:00 | Portal closes")
    assert r.status_code == 200
    assert "Deadline #1 scheduled" in sent_messages[-1][1]
    assert "Course Add/Drop" in sent_messages[-1][1]

    r = post(1005, staff_chat, "/deadline_list")
    assert r.status_code == 200
    assert "#1 Course Add/Drop" in sent_messages[-1][1]

    r = post(1006, dm_chat, "/my_deadlines")
    assert r.status_code == 200
    assert "Course Add/Drop" in sent_messages[-1][1]

    r = post(1007, dm_chat, "/stats")
    assert r.status_code == 200
    assert "Access Restricted" in sent_messages[-1][1]

    r = post(1008, staff_chat, "/stats")
    assert r.status_code == 200
    assert "SDU Help Desk Analytics & Report" in sent_messages[-1][1]
    assert "Scheduled Deadlines: 1 upcoming" in sent_messages[-1][1]

    r = post(1010, staff_chat, "/deadline_add")
    assert r.status_code == 200
    assert "UTC" in sent_messages[-1][1]

    r = post(1011, staff_chat, "/summary")
    assert r.status_code == 200
    assert "Use /stats" in sent_messages[-1][1]

    r = post(1009, staff_chat, "/deadline_remove 1")
    assert r.status_code == 200
    assert "Deadline #1 removed" in sent_messages[-1][1]
    assert db.list_deadlines(user_id=None) == []


def test_due_deadline_dispatch_notifies_students_only_once(isolated_db, monkeypatch):
    due = (datetime.now(timezone.utc) + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.create_deadline("Reminder test", due, user_id="all", created_by="-1001234567890")

    sent = []

    def fake_send(chat_id, text):
        sent.append(str(chat_id))
        return {"success": True}

    monkeypatch.setattr(main, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(main, "STAFF_GROUP_CHAT_ID", "-1001234567890")
    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(
        main,
        "list_known_student_chat_ids",
        lambda exclude_ids=None: [
            chat for chat in ("111", "222", "-1001234567890")
            if chat not in (exclude_ids or set())
        ],
    )

    count = main._dispatch_due_deadlines(24)

    assert count == 2
    assert sent == ["111", "222"]
    assert db.get_due_unnotified_deadlines(
        (datetime.now(timezone.utc) + timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ) == []


def test_dispatch_skips_overdue_deadline(isolated_db, monkeypatch):
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.create_deadline("Old", past, user_id="all", created_by="-1001234567890")

    sent = []

    def fake_send(chat_id, text):
        sent.append(str(chat_id))
        return {"success": True}

    monkeypatch.setattr(main, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "list_known_student_chat_ids", lambda exclude_ids=None: ["111"])

    assert main._dispatch_due_deadlines(24) == 0
    assert sent == []


def test_reminder_targets_only_specific_student(isolated_db, monkeypatch):
    due = (datetime.now(timezone.utc) + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.create_deadline("Personal", due, user_id="111", created_by="-1001234567890")

    sent = []

    def fake_send(chat_id, text):
        sent.append(str(chat_id))
        return {"success": True}

    monkeypatch.setattr(main, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "list_known_student_chat_ids", lambda exclude_ids=None: ["111", "222"])

    count = main._dispatch_due_deadlines(24)

    assert count == 1
    assert sent == ["111"]


def test_reminder_not_marked_when_no_recipients(isolated_db, monkeypatch):
    due = (datetime.now(timezone.utc) + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.create_deadline("No recipients", due, user_id="all", created_by="-1001234567890")

    monkeypatch.setattr(main, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(main, "_send_message", lambda chat_id, text: {"success": True})
    monkeypatch.setattr(main, "list_known_student_chat_ids", lambda exclude_ids=None: [])

    count = main._dispatch_due_deadlines(24)
    horizon = (datetime.now(timezone.utc) + timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")

    assert count == 0
    assert [d["title"] for d in db.get_due_unnotified_deadlines(horizon)] == ["No recipients"]


def test_concurrent_dispatch_does_not_duplicate_reminders(isolated_db, monkeypatch):
    due = (datetime.now(timezone.utc) + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.create_deadline("Concurrent test", due, user_id="111", created_by="-1001234567890")

    sent = []
    errors = []
    first_read = True
    read_event = threading.Event()
    real_get_due = main.get_due_unnotified_deadlines

    def fake_send(chat_id, text):
        sent.append(str(chat_id))
        return {"success": True}

    def fake_get_due(horizon, now_utc=None):
        nonlocal first_read
        if first_read:
            first_read = False
            read_event.set()
            time.sleep(0.1)
        else:
            read_event.wait(1)
        return real_get_due(horizon)

    monkeypatch.setattr(main, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "get_due_unnotified_deadlines", fake_get_due)

    def run():
        try:
            main._dispatch_due_deadlines(24)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(3)

    assert errors == []
    assert sent == ["111"]
