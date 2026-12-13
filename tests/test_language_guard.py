# -*- coding: utf-8 -*-
"""The Kazakh reply guard: detection, validation, translation, fallback."""
import pytest

import llm


REPORTED_BAD_REPLY = """Сәлем! 👋

Құзыртықтан тыс көмектесу үшін рахмет. Сіздің Sorularыңızдың жауаптары SDU білім беру жүйеміндегі мәліметтерде табылмады.

Сіз Computer Science мәжорында 3 сыныпта білім аласыз."""

GOOD_REPLY = """Сәлеметсіз бе! 👋

Сіз Computer Science мамандығында, 3 курста оқисыз. Транскрипт алу үшін Registrar Office-ке студенттік билетіңізбен барыңыз.

Source: Academic Policy 2024"""

ENGLISH_ANSWER = "Take your student ID to the Registrar Office in Block B."


class FakeDoc:
    def __init__(self, title="Transcript rules", body="Take your student ID to the Registrar Office.", source_url="https://sdu.edu.kz/academic-policy"):
        self.title = title
        self.body = body
        self.category = "transcripts"
        self.source_url = source_url
        self.source_label = "Academic Policy 2024"


def is_translate_call(payload):
    return "Translate the text" in payload["messages"][0]["content"]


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


def test_wrong_year_phrase_is_flagged():
    assert llm.kazakh_issues("Сіз 2 курсты оқитынасыз.")


def test_fallback_is_clean_kazakh():
    text = llm.kazakh_fallback([FakeDoc()], {"major": "Computer Science", "year": 3})
    assert "мамандығында" in text
    assert "курста" in text
    assert "https://sdu.edu.kz/academic-policy" in text
    assert llm.kazakh_issues(text) == []


@pytest.mark.asyncio
async def test_kazakh_transcript_question_uses_fixed_answer(monkeypatch):
    async def boom(*args, **kwargs):
        raise AssertionError("model must not be called for a listed Kazakh question")

    monkeypatch.setattr(llm, "_complete", boom)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [FakeDoc()])

    reply = await llm.answer("Транскрипт қалай аламын?", "test-key")
    assert "Student Service Center" in reply
    assert "48" in reply
    assert "http" in reply.lower()
    assert llm.kazakh_issues(reply) == []


def test_fixed_kazakh_answers_cover_main_intents():
    for question in (
        "Транскрипт қалай аламын?",
        "Оқу ақысын қалай төлеймін?",
        "Жатақхана туралы айтып беріңіз",
        "Пәнді қалай тастаймын?",
        "Куратор керек",
        "Емтихан кестесі қайда?",
    ):
        reply = llm.kazakh_answer_for(question)
        assert reply, question
        assert llm.kazakh_issues(reply) == [], question


def test_unlisted_kazakh_question_has_no_fixed_answer():
    assert llm.kazakh_answer_for("Студенттік билетті жоғалтсам не болады?") == ""


@pytest.mark.asyncio
async def test_kazakh_question_is_answered_in_english_then_translated(monkeypatch):
    calls = []

    async def fake_complete(api_key, payload, timeout=35.0):
        calls.append(payload)
        return GOOD_REPLY if is_translate_call(payload) else ENGLISH_ANSWER

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [FakeDoc()])

    reply = await llm.answer("Кітапхана қайда орналасқан?", "test-key")

    assert len(calls) == 2
    assert not is_translate_call(calls[0])
    assert is_translate_call(calls[1])
    assert "Write this answer in English" in calls[0]["messages"][-1]["content"]
    assert reply == GOOD_REPLY
    assert llm.kazakh_issues(reply) == []


@pytest.mark.asyncio
async def test_empty_reply_is_retried(monkeypatch):
    calls = []

    async def fake_complete(api_key, payload, timeout=35.0):
        calls.append(payload)
        if is_translate_call(payload):
            return GOOD_REPLY
        return "" if len(calls) == 1 else ENGLISH_ANSWER

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [FakeDoc()])

    reply = await llm.answer("Кітапхана қайда орналасқан?", "test-key")
    assert len(calls) == 3
    assert reply == GOOD_REPLY


@pytest.mark.asyncio
async def test_empty_reply_twice_gives_kazakh_fallback(monkeypatch):
    async def fake_complete(api_key, payload, timeout=35.0):
        return ""

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [FakeDoc()])

    reply = await llm.answer("Кітапхана қайда орналасқан?", "test-key")
    assert "Student Support Center" in reply
    assert llm.kazakh_issues(reply) == []


@pytest.mark.asyncio
async def test_bad_translation_is_retried_once(monkeypatch):
    calls = []

    async def fake_complete(api_key, payload, timeout=35.0):
        calls.append(payload)
        if not is_translate_call(payload):
            return ENGLISH_ANSWER
        return REPORTED_BAD_REPLY if len(calls) == 2 else GOOD_REPLY

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [FakeDoc()])

    reply = await llm.answer("Кітапхана қайда орналасқан?", "test-key")
    assert len(calls) == 3
    assert reply == GOOD_REPLY
    assert not llm.kazakh_issues(reply)


@pytest.mark.asyncio
async def test_bad_translation_twice_uses_fallback(monkeypatch):
    async def fake_complete(api_key, payload, timeout=35.0):
        return REPORTED_BAD_REPLY if is_translate_call(payload) else ENGLISH_ANSWER

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [FakeDoc()])

    reply = await llm.answer("Кітапхана қайда орналасқан?", "test-key")
    assert "Student Support Center" in reply
    assert "Сіз Computer Science мамандығында" not in reply
    assert llm.kazakh_issues(reply) == []


@pytest.mark.asyncio
async def test_russian_reply_is_not_guarded(monkeypatch):
    async def fake_complete(api_key, payload, timeout=35.0):
        return "Здравствуйте! Транскрипт можно получить в Registrar Office."

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    reply = await llm.answer("Здравствуйте, как получить транскрипт?", "test-key")
    assert "Registrar" in reply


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

    async def fake_complete(api_key, payload, timeout=35.0):
        calls.append(payload)
        if len(calls) == 1:
            return "Сәлеметсіз бе! Транскрипт алу үшін SSC-ке барыңыз."
        return "Go to the Registrar Office with your student ID."

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    reply = await llm.answer("How do I get a transcript?", "test-key")
    assert reply.startswith("Go to the Registrar")
    assert len(calls) == 2


def test_analytics_language_label_matches_the_question():
    import main

    assert main._language_label("Как получить справку?") == "Russian"
    assert main._language_label("Жатақхана туралы айтыңыз") == "Kazakh"
    assert main._language_label("Where is the library?") == "English"


def test_reply_in_another_script_is_rejected():
    assert llm.language_issues("ru", "Справка готова. 军事服务 нужно указать.") == [
        "the reply contains text in another script"
    ]
    assert llm.kazakh_issues("Жауап дайын. 军事服务") == ["text in another script"]


def test_russian_reply_written_in_kazakh_is_rejected():
    reply = "Сәлеметсіз бе! Жауап үшін сізге қажет."

    assert llm.language_issues("ru", reply) == ["the reply is in Kazakh, not Russian"]


def test_clean_russian_reply_passes():
    reply = "Справка готова в течение 48 часов. Обратитесь в SSC в Block B."

    assert llm.language_issues("ru", reply) == []


@pytest.mark.asyncio
async def test_russian_question_asks_the_model_for_russian(monkeypatch):
    prompts = []

    async def fake_complete(api_key, payload, timeout=35.0):
        prompts.append(payload["messages"][-1]["content"])
        return "Справка выдаётся в SSC в Block B."

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    await llm.answer("Как получить справку?", "test-key")

    assert "in Russian" in prompts[0]
    assert "Do not use Kazakh" in prompts[0]
