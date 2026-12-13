"""Shared test fixtures for SDU Help Desk regression tests."""

from types import SimpleNamespace

import pytest


class FakeKBDoc:
    """Minimal mock of a knowledge base document with .path and .title."""

    def __init__(self, path: str, title: str):
        self.path = path
        self.title = title


@pytest.fixture(autouse=True)
def reset_runtime_caches():
    """Keep process-level caches from leaking between isolated tests."""
    import db
    import knowledge_base
    import llm
    import main

    saved_docs = knowledge_base.DOCS
    main._clear_timezone_cache()
    llm._CACHE.clear()
    db._reset_connection()
    yield
    knowledge_base.DOCS = saved_docs
    db._reset_connection()
    main._clear_timezone_cache()
    llm._CACHE.clear()


@pytest.fixture
def campus_kb_docs():
    """KB docs that include the campus map document."""
    return [
        FakeKBDoc(
            path="knowledge_base/campus_services/campus_map_and_cabinets.md",
            title="SDU Campus Map and Lecture Halls",
        ),
        FakeKBDoc(
            path="knowledge_base/tuition/tuition_and_fees.md",
            title="Tuition Fees",
        ),
    ]


@pytest.fixture
def no_campus_kb_docs():
    """KB docs without any campus map document."""
    return [
        FakeKBDoc(path="knowledge_base/tuition/tuition_and_fees.md", title="Tuition Fees"),
    ]
