"""A bare menu number must answer that topic without calling the model."""
import pytest
from fastapi.testclient import TestClient

import db
import knowledge_base
import main


class TopicDoc:
    def __init__(self, number, title, summary, source_url, path="knowledge_base/dormitory/dormitory.md"):
        self.menu_number = number
        self.title = title
        self.menu_summary = summary
        self.keywords = []
        self.source_url = source_url
        self.source_label = None
        self.body = summary
        self.category = "dormitory"
        self.path = path


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_use_db", False)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    db.init_schema()
    return tmp_path


@pytest.fixture()
def client_with_docs(isolated_db, monkeypatch):
    docs = [
        TopicDoc(1, "Tuition Fees", "Tuition is paid per credit.", "https://sdu.edu.kz/en/tuition/"),
        TopicDoc(
            3,
            "Dormitory",
            "SDU Student House has separate boys' and girls' buildings.",
            "https://sdu.edu.kz/en/accomodation/",
        ),
        TopicDoc(
            None,
            "Dormitory - Boys' House",
            "The Boys' Dormitory is in two buildings, 20 rooms per floor.",
            "https://sdu.edu.kz/en/accomodation/boys-house/",
            path="knowledge_base/dormitory/boys_dormitory.md",
        ),
        TopicDoc(
            None,
            "Dormitory - Girls' House",
            "The Girls' Dormitory is in two buildings, 20 rooms per floor.",
            "https://sdu.edu.kz/en/accomodation/girls-house/",
            path="knowledge_base/dormitory/girls_dormitory.md",
        ),
    ]
    sent = []
    called = []

    def fake_send(chat_id, text):
        sent.append((str(chat_id), text))
        return {"success": True}

    async def fake_answer(message, api_key, profile=None):
        called.append(message)
        return "model answer"

    monkeypatch.setattr(knowledge_base, "DOCS", docs)
    monkeypatch.setattr(main, "_send_message", fake_send)
    monkeypatch.setattr(main, "answer", fake_answer)
    monkeypatch.setattr(main, "NVIDIA_API_KEY", "test-key")
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")
    return TestClient(main.app), sent, called


_counter = {"n": 991000}


def post_text(client, text, chat_id=515151):
    _counter["n"] += 1
    uid = _counter["n"]
    return client.post("/webhook", json={
        "update_id": uid,
        "message": {
            "message_id": uid,
            "chat": {"id": chat_id, "type": "private", "first_name": "Student"},
            "text": text,
        },
    })


def test_dormitory_menu_number_answers_from_knowledge_base(client_with_docs):
    client, sent, called = client_with_docs
    response = post_text(client, "3")

    assert response.status_code == 200
    assert called == []
    assert "Dormitory" in sent[-1][1]
    assert "boys' and girls' buildings" in sent[-1][1]
    assert "https://sdu.edu.kz/en/accomodation/" in sent[-1][1]
    assert sent[-1][1].rstrip().endswith("https://sdu.edu.kz/en/accomodation/")


def test_menu_number_with_trailing_dot_still_works(client_with_docs):
    client, sent, called = client_with_docs
    post_text(client, "1.")

    assert called == []
    assert "Tuition Fees" in sent[-1][1]


def test_unrelated_number_still_goes_to_the_model(client_with_docs):
    client, sent, called = client_with_docs
    post_text(client, "9")

    assert called == ["9"]
    assert sent[-1][1] == "model answer"


def test_boys_dormitory_phrase_answers_from_the_boys_document(client_with_docs):
    client, sent, called = client_with_docs
    post_text(client, "boys dormitory")

    assert called == []
    assert "Boys' House" in sent[-1][1]
    assert "20 rooms per floor" in sent[-1][1]
    assert sent[-1][1].rstrip().endswith("https://sdu.edu.kz/en/accomodation/boys-house/")


def test_girls_house_phrase_answers_from_the_girls_document(client_with_docs):
    client, sent, called = client_with_docs
    post_text(client, "Tell me about the girls house")

    assert called == []
    assert "Girls' House" in sent[-1][1]
