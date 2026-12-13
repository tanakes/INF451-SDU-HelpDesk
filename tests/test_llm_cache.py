"""Repeated questions must not hit the model twice, and timeouts must fall back."""
import httpx
import pytest

import llm


@pytest.fixture(autouse=True)
def clear_cache():
    llm._CACHE.clear()
    yield
    llm._CACHE.clear()


@pytest.mark.asyncio
async def test_identical_question_is_answered_from_cache(monkeypatch):
    calls = []

    async def fake_complete(api_key, payload, timeout=35.0):
        calls.append(payload)
        return "The Student Service Center issues transcripts in Block B."

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    first = await llm.answer("How do I get a transcript?", "test-key")
    second = await llm.answer("how do I get A transcript?", "test-key")

    assert first == second
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_different_profile_does_not_reuse_the_cache(monkeypatch):
    calls = []

    async def fake_complete(api_key, payload, timeout=35.0):
        calls.append(payload)
        return "Tailored answer."

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    await llm.answer("How do I get a transcript?", "test-key", profile={"major": "Computer Science", "year": 2})
    await llm.answer("How do I get a transcript?", "test-key", profile={"major": "Biology", "year": 1})

    assert len(calls) == 2


@pytest.mark.asyncio
async def test_timeout_returns_the_graceful_fallback(monkeypatch):
    async def slow_complete(api_key, payload, timeout=35.0):
        raise httpx.TimeoutException("too slow")

    monkeypatch.setattr(llm, "_complete", slow_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    reply = await llm.answer("How do I change my study group?", "test-key")

    assert "Sorry, I could not prepare a reliable answer" in reply


@pytest.mark.asyncio
async def test_payload_keeps_the_token_budget_small(monkeypatch):
    seen = []

    async def fake_complete(api_key, payload, timeout=35.0):
        seen.append((payload.get("max_tokens"), timeout))
        return "Short answer."

    monkeypatch.setattr(llm, "_complete", fake_complete)
    monkeypatch.setattr(llm, "find_relevant_docs", lambda text: [])

    await llm.answer("Where is the library?", "test-key")

    assert seen[0][0] == 900
    assert seen[0][1] == 30.0
