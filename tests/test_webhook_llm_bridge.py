"""The async LLM call must still work after webhook processing moves to a thread."""
import pytest
from fastapi.testclient import TestClient

import db
import main


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_use_db", False)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    db.init_schema()
    return tmp_path


def test_qa_path_uses_async_bridge(isolated_db, monkeypatch):
    sent = []
    called = []

    def fake_send(chat_id, text):
        sent.append((str(chat_id), text))
        return {"success": True}

    async def fake_answer(message, api_key, profile=None):
        called.append((message, api_key, profile))
        return "mocked LLM answer"

    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "answer", fake_answer)
    monkeypatch.setattr(main, "find_relevant_docs", lambda text: [])
    monkeypatch.setattr(main, "NVIDIA_API_KEY", "test-key")
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")

    client = TestClient(main.app)
    response = client.post("/webhook", json={
        "update_id": 77001,
        "message": {
            "message_id": 77001,
            "chat": {"id": 424242, "type": "private", "first_name": "Student"},
            "text": "hello there",
        },
    })

    assert response.status_code == 200
    assert called
    assert sent[-1][1] == "mocked LLM answer"
