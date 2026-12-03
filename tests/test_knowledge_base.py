"""Unit tests for advisor-defined knowledge base facts (US-11)."""

import knowledge_base


def test_advisor_kb_fact_is_saved_and_retrieved(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge_base, "KB_DIR", str(tmp_path))
    monkeypatch.setattr(knowledge_base, "kb_save", lambda **kwargs: None)
    monkeypatch.setattr(knowledge_base, "kb_load_all", lambda: [])

    ok, rel_path = knowledge_base.create_advisor_kb_fact(
        "Students can request a transcript at the Student Service Center.",
        title_hint="Transcript request",
        relative_path="knowledge_base/advisor_defined/transcript-request.md",
    )

    assert ok is True
    assert rel_path == "advisor_defined/transcript-request.md"

    saved = tmp_path / "advisor_defined" / "transcript-request.md"
    assert saved.exists()
    assert "Student Service Center" in saved.read_text(encoding="utf-8")

    knowledge_base.reload_docs()
    hits = knowledge_base.find_relevant_docs("Where can I request a transcript?")
    assert any(doc.path == rel_path for doc in hits)
