"""Every answer a student sees must be rateable with /rate (US-12)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import db
import main

STUDENT = {"id": 9877001, "type": "private", "first_name": "Student"}
BASE_UPDATE_ID = 987000


@pytest.fixture()
def bot(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_use_db", False)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    db.init_schema()
    sent: list[tuple[str, str]] = []

    def fake_send(chat_id, text):
        sent.append((str(chat_id), text))
        return {"success": True}

    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "_send_photo", lambda chat_id, path: {"success": True})
    monkeypatch.setattr(main, "_send_document", lambda chat_id, path: {"success": True})
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")
    return TestClient(main.app), sent


def ask(client, step: int, text: str):
    update_id = BASE_UPDATE_ID + step
    response = client.post(
        "/webhook",
        json={
            "update_id": update_id,
            "message": {"message_id": update_id, "chat": STUDENT, "text": text},
        },
    )
    assert response.status_code == 200


def test_document_link_answer_can_be_rated(bot):
    client, sent = bot

    ask(client, 1, "What is the academic calendar for the spring semester?")
    assert "Link:" in sent[-1][1]

    ask(client, 2, "/rate up")
    assert "Thank you for your feedback" in sent[-1][1]


def test_menu_topic_answer_can_be_rated(bot):
    client, sent = bot

    ask(client, 101, "1")
    ask(client, 102, "/rate up")

    assert "Thank you for your feedback" in sent[-1][1]


def test_rating_without_an_answer_still_asks_for_a_question(bot):
    client, sent = bot

    ask(client, 201, "/rate up")

    assert "No recent answer to rate" in sent[-1][1]
