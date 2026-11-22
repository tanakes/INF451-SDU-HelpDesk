"""Shared test fixtures for SDU Help Desk regression tests."""

from types import SimpleNamespace

import pytest


class FakeKBDoc:
    """Minimal mock of a knowledge base document with .path and .title."""

    def __init__(self, path: str, title: str):
        self.path = path
        self.title = title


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
