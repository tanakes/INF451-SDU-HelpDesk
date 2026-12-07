# -*- coding: utf-8 -*-
"""The Kazakh reply guard: detection, validation, repair, fallback."""
import pytest

import llm


REPORTED_BAD_REPLY = """Сәлем! 👋

Құзыртықтан тыс көмектесу үшін рахмет. Сіздің Sorularыңızдың жауаптары SDU білім беру жүйеміндегі мәліметтерде табылмады.

Сіз Computer Science мәжорында 3 сыныпта білім аласыз."""

GOOD_REPLY = """Сәлеметсіз бе! 👋

Сіз Computer Science мамандығында, 3 курста оқисыз. Транскрипт алу үшін Registrar Office-ке студенттік билетіңізбен барыңыз.

Source: Academic Policy 2024"""


class FakeDoc:
    def __init__(self, title="Transcript rules", body="Take your student ID to the Registrar Office.", source_url="https://sdu.edu.kz/academic-policy"):
        self.title = title
        self.body = body
        self.category = "transcripts"
        self.source_url = source_url
        self.source_label = "Academic Policy 2024"


def test_detect_language_kazakh():
    assert llm.detect_language("сәлем") == "kk"
    assert llm.detect_language("Сәлем! Транскрипт қалай аламын?") == "kk"


def test_detect_language_russian_and_english():
    assert llm.detect_language("Здравствуйте, как получить транскрипт?") == "ru"
    assert llm.detect_language("How do I get a transcript?") == "en"


def test_reported_reply_is_rejected():
    problems = llm.kazakh_issues(REPORTED_BAD_REPLY)
    assert problems
    joined = " ".join(problems).lower()
    assert "mixed latin and cyrillic" in joined or "мәжор" in joined or "сынып" in joined


def test_good_kazakh_reply_passes():
    assert llm.kazakh_issues(GOOD_REPLY) == []


def test_turkish_letters_are_rejected():
    assert llm.kazakh_issues("Бұл сұраққа жауап беру үшін рахмет. Lütfen күте тұрыңыз.")


def test_russian_sentences_are_rejected():
    text = "Кешіріңіз, пожалуйста, это нужно сделать в офисе. Транскрипт алу үшін барыңыз."
    assert llm.kazakh_issues(text)


def test_fallback_is_clean_kazakh():
    text = llm.kazakh_fallback([FakeDoc()], {"major": "Computer Science", "year": 3})
    assert "мамандығында" in text
    assert "курста" in text
    assert llm.kazakh_issues(text) == []


@pytest.mark.asyncio
async def test_answer_retries_and_accepts_repaired_kazakh(monkeypatch):
    calls = []

    async def fake_complete(api_key, payload):
        calls.append(payload["messages"][-1]["content"][-200:])
        if len(calls) == 1:
            return REPORTED_BAD_REPLY
        return GOOD_REPLY

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    reply = await llm.answer("Транскрипт қалай аламын?", "test-key")
    assert len(calls) == 2
    assert "мамандығында" in reply
    assert not llm.kazakh_issues(reply)


@pytest.mark.asyncio
async def test_answer_falls_back_when_repair_fails(monkeypatch):
    async def fake_complete(api_key, payload):
        return REPORTED_BAD_REPLY

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [FakeDoc()])

    reply = await llm.answer("Транскрипт қалай аламын?", "test-key")
    assert "Student Support Center" in reply
    assert llm.kazakh_issues(reply) == []


@pytest.mark.asyncio
async def test_russian_reply_is_not_guarded(monkeypatch):
    async def fake_complete(api_key, payload):
        return "Здравствуйте! Транскрипт можно получить в Registrar Office."

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    reply = await llm.answer("Здравствуйте, как получить транскрипт?", "test-key")
    assert "Registrar" in reply


@pytest.mark.asyncio
async def test_empty_reply_is_retried(monkeypatch):
    calls = []

    async def fake_complete(api_key, payload):
        calls.append(1)
        return "" if len(calls) == 1 else GOOD_REPLY

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    reply = await llm.answer("Транскрипт қалай аламын?", "test-key")
    assert len(calls) == 2
    assert "мамандығында" in reply


@pytest.mark.asyncio
async def test_empty_reply_twice_gives_kazakh_fallback(monkeypatch):
    async def fake_complete(api_key, payload):
        return ""

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    reply = await llm.answer("Транскрипт қалай аламын?", "test-key")
    assert "Student Support Center" in reply
    assert llm.kazakh_issues(reply) == []


def test_english_question_with_kazakh_reply_is_flagged():
    issues = llm.language_issues("en", "Сәлеметсіз бе! Транскрипт алу үшін SSC-ке барыңыз.")
    assert issues


def test_english_reply_passes_english_check():
    assert llm.language_issues("en", "Go to the Registrar Office with your student ID.") == []


def test_greeting_is_detected():
    assert llm.is_kazakh_greeting("сәлем")
    assert llm.is_kazakh_greeting("Сәлем!")
    assert llm.is_kazakh_greeting("сәлеметсіз бе")
    assert not llm.is_kazakh_greeting("сәлем, транскрипт қалай аламын")


def test_greeting_template_is_clean_kazakh():
    text = llm.kazakh_greeting({"major": "Computer Science", "year": 2})
    assert "2 курста оқисыз" in text
    assert llm.kazakh_issues(text) == []


def test_normalize_fixes_known_slips():
    assert llm.kazakh_normalize("2 курсты оқитынасыз") == "2 курста оқисыз"
    assert llm.kazakh_normalize("Сіз CS мәжорында 3 сыныпта") == "Сіз CS мамандығында 3 курста"


@pytest.mark.asyncio
async def test_greeting_skips_the_model(monkeypatch):
    async def boom(*args, **kwargs):
        raise AssertionError("model must not be called for a greeting")

    monkeypatch.setattr(llm, "_complete", boom)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    reply = await llm.answer("сәлем", "test-key")
    assert reply.startswith("Сәлеметсіз бе!")
    assert llm.kazakh_issues(reply) == []



@pytest.mark.asyncio
async def test_english_question_gets_english_repair(monkeypatch):
    calls = []

    async def fake_complete(api_key, payload):
        calls.append(payload)
        if len(calls) == 1:
            return "Сәлеметсіз бе! Транскрипт алу үшін SSC-ке барыңыз."
        return "Go to the Registrar Office with your student ID."

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    reply = await llm.answer("How do I get a transcript?", "test-key")
    assert reply.startswith("Go to the Registrar")
    assert len(calls) == 2

