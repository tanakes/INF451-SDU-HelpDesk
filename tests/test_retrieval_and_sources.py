"""Retrieval must handle Russian questions and never cite the wrong document."""
import re

import knowledge_base
import main


def test_russian_transcript_question_finds_a_document():
    docs = knowledge_base.find_relevant_docs("Как получить справку об обучении?")

    assert docs, "no document matched a Russian transcript question"
    assert any("transcript" in doc.path or "student_service" in doc.path for doc in docs)


def test_russian_library_question_finds_a_document():
    docs = knowledge_base.find_relevant_docs("Где находится библиотека?")

    assert docs


def test_russian_tuition_question_finds_the_tuition_document():
    docs = knowledge_base.find_relevant_docs("Сколько стоит обучение?")

    assert docs
    assert any("tuition" in doc.path for doc in docs)


def test_room_code_does_not_pull_in_the_tuition_document():
    docs = knowledge_base.find_relevant_docs("Where is D117?")

    assert docs
    assert all("tuition" not in doc.path for doc in docs)


def test_english_scoring_is_unchanged():
    docs = knowledge_base.find_relevant_docs("How do I get a transcript?")

    assert docs
    assert any("transcript" in doc.path for doc in docs)


def test_emoji_source_line_is_removed():
    text = "Answer body.\n\n📌 Source: Student Community Guide"

    cleaned = re.sub(main.SOURCE_LINE_PATTERN, "", text).strip()

    assert "Source:" not in cleaned
    assert "Answer body." in cleaned


def test_plain_source_line_is_removed():
    text = "Answer body.\n\nSource: https://sdu.edu.kz/en/tuition-fees/"

    cleaned = re.sub(main.SOURCE_LINE_PATTERN, "", text).strip()

    assert "Source:" not in cleaned


def test_kb_paths_must_stay_inside_the_knowledge_base():
    inside = knowledge_base.resolve_kb_path("dormitory/dormitory.md")
    outside = knowledge_base.resolve_kb_path("../../main.py")

    assert main._kb_path_is_safe(inside)
    assert not main._kb_path_is_safe(outside)


def test_russian_source_line_is_removed():
    text = "Тело ответа.\n\nИсточник: https://sdu.edu.kz/en/tuition-fees/"

    cleaned = re.sub(main.SOURCE_LINE_PATTERN, "", text).strip()

    assert "Источник" not in cleaned
    assert "Тело ответа." in cleaned


def test_kazakh_source_line_is_removed():
    text = "Жауап мәтіні.\n\nДереккөз: https://sdu.edu.kz/en/accomodation/"

    cleaned = re.sub(main.SOURCE_LINE_PATTERN, "", text).strip()

    assert "Дереккөз" not in cleaned
