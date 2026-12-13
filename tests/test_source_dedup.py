"""A reply must cite its source exactly once, and never twice."""
import pytest
from fastapi.testclient import TestClient

import db
import main


class Doc:
    def __init__(self):
        self.path = "dormitory/dormitory.md"
        self.title = "Dormitory"
        self.category = "dormitory"
        self.keywords = []
        self.menu_number = 3
        self.menu_summary = "SDU Student House."
        self.source_url = "https://sdu.edu.kz/en/accomodation/"
        self.source_label = "https://sdu.edu.kz/en/accomodation/"
        self.body = "SDU Student House."


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_use_db", False)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    db.init_schema()
    return tmp_path


def test_fallback_source_is_not_duplicated(isolated_db, monkeypatch):
    sent = []

    def fake_send(chat_id, text):
        sent.append((str(chat_id), text))
        return {"success": True}

    async def fake_answer(message, api_key, profile=None):
        return (
            "Sorry, I could not prepare a reliable answer to that question.\n\n"
            "The Student Support Center (SSC) in Block B can help.\n\n"
            "Official source: https://sdu.edu.kz/en/accomodation/\n\n"
            "Source: https://sdu.edu.kz/en/accomodation/"
        )

    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "answer", fake_answer)
    monkeypatch.setattr(main, "find_relevant_docs", lambda text: [Doc()])
    monkeypatch.setattr(main, "_build_location_answer_if_known", lambda text, docs: None)
    monkeypatch.setattr(main, "NVIDIA_API_KEY", "test-key")
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")

    client = TestClient(main.app)
    response = client.post("/webhook", json={
        "update_id": 881001,
        "message": {
            "message_id": 881001,
            "chat": {"id": 616161, "type": "private", "first_name": "Student"},
            "text": "how does dormitory payment work?",
        },
    })

    assert response.status_code == 200
    reply = sent[-1][1]
    assert reply.lower().count("source:") == 1
    assert "official source" not in reply.lower()
    assert reply.rstrip().endswith("https://sdu.edu.kz/en/accomodation/")
