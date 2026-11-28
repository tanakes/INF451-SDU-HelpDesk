"""Tests for Sprint 7 features: US-13 (Scheduled Deadlines) and US-14 (Analytics & Reports)."""
from __future__ import annotations

import json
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


def test_deadline_crud_and_due_filter(isolated_db):
    future_due = (datetime.now(timezone.utc) + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    far_due = (datetime.now(timezone.utc) + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")

    d1 = db.create_deadline("Tuition Payment", future_due, user_id="all", created_by="7719702798", description="Fall deadline")
    d2 = db.create_deadline("Final Exams", far_due, user_id="12345", created_by="7719702798")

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


def test_parse_due_date_utc():
    assert main._parse_due_date_utc("2026-12-15") == "2026-12-15T23:59:00Z"
    assert main._parse_due_date_utc("2026-12-15 18:30") == "2026-12-15T18:30:00Z"
    assert main._parse_due_date_utc("2026-12-15T09:00:00Z") == "2026-12-15T09:00:00Z"
    assert main._parse_due_date_utc("not-a-date") is None


def test_format_time_until_accepts_offset_timestamps():
    now = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)

    assert main._format_time_until("2026-12-01T00:00:00+00:00", now) == "in 2d 0h"
    assert main._format_time_until("2026-12-01T00:00:00Z", now) == "in 2d 0h"
    assert main._format_time_until("2026-11-28T00:00:00+00:00", now) == "overdue"


def test_webhook_deadlines_and_stats(isolated_db, monkeypatch):
    sent_messages = []

    def fake_send(chat_id, text):
        sent_messages.append((str(chat_id), text))
        return {"success": True}

    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")
    monkeypatch.setattr(main, "STAFF_GROUP_CHAT_ID", "-1004460190785")
    monkeypatch.setattr(main, "ADVISOR_CHAT_IDS", ["7719702798"])

    client = TestClient(main.app)

    # Non-advisor cannot add deadline
    r = client.post("/webhook", json={
        "update_id": 1001,
        "message": {"message_id": 1, "chat": {"id": 99999, "type": "private", "first_name": "Stu"}, "text": "/deadline_add Test | 2026-12-20"},
    })
    assert r.status_code == 200
    assert "Access Restricted" in sent_messages[-1][1]

    # Advisor adds deadline using hyphenated command /deadline-add
    r = client.post("/webhook", json={
        "update_id": 1002,
        "message": {"message_id": 2, "chat": {"id": 7719702798, "type": "private", "first_name": "Adv"}, "text": "/deadline-add Course Add/Drop | 2026-12-20 18:00 | Portal closes"},
    })
    assert r.status_code == 200
    assert "Deadline #1 scheduled" in sent_messages[-1][1]
    assert "Course Add/Drop" in sent_messages[-1][1]

    # Student views /my_deadlines
    r = client.post("/webhook", json={
        "update_id": 1003,
        "message": {"message_id": 3, "chat": {"id": 99999, "type": "private", "first_name": "Stu"}, "text": "/my_deadlines"},
    })
    assert r.status_code == 200
    assert "Course Add/Drop" in sent_messages[-1][1]

    # Student blocked from /stats in DM
    r = client.post("/webhook", json={
        "update_id": 1004,
        "message": {"message_id": 4, "chat": {"id": 99999, "type": "private", "first_name": "Stu"}, "text": "/stats"},
    })
    assert r.status_code == 200
    assert "Access Restricted" in sent_messages[-1][1]

    # Staff runs /stats in staff group
    r = client.post("/webhook", json={
        "update_id": 1005,
        "message": {"message_id": 5, "chat": {"id": -1004460190785, "type": "supergroup", "title": "Staff"}, "text": "/stats"},
    })
    assert r.status_code == 200
    assert "SDU Help Desk Analytics & Report" in sent_messages[-1][1]
    assert "Scheduled Deadlines: 1 upcoming" in sent_messages[-1][1]

    # Advisor removes deadline
    r = client.post("/webhook", json={
        "update_id": 1006,
        "message": {"message_id": 6, "chat": {"id": 7719702798, "type": "private", "first_name": "Adv"}, "text": "/deadline_remove 1"},
    })
    assert r.status_code == 200
    assert "Deadline #1 removed" in sent_messages[-1][1]
