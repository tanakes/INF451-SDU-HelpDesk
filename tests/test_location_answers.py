"""Regression tests for deterministic campus location answers.

Locks in the behavior verified in E2E testing:
- A2 -> cabinet D218, Block D, 2nd floor
- Wi-Fi Zone -> physical place description + map dispatch
- Bochki (general) -> full hall list
- Cabinet codes resolve to hall codes (E117 -> D1)
"""

import pytest

from main import _build_location_answer_if_known


class _Doc:
    def __init__(self, path, title):
        self.path = path
        self.title = title


def _campus_docs():
    return [
        _Doc(
            "knowledge_base/campus_services/campus_map_and_cabinets.md",
            "SDU Campus Map and Lecture Halls",
        )
    ]


def _no_campus_docs():
    return [_Doc("knowledge_base/tuition/tuition_and_fees.md", "Tuition Fees")]


# --- Specific hall/cabinet code queries ---

def test_where_is_a2_returns_d218(campus_kb_docs):
    answer = _build_location_answer_if_known("where is A2", campus_kb_docs)
    assert answer is not None
    assert "A2" in answer
    assert "D218" in answer
    assert "2nd floor" in answer
    assert "1st lecture hall from the main entrance" in answer


def test_where_is_e117_resolves_to_d1(campus_kb_docs):
    answer = _build_location_answer_if_known("where is E117", campus_kb_docs)
    assert answer is not None
    assert "D1" in answer
    assert "E117" in answer


def test_case_insensitive_hall_code(campus_kb_docs):
    answer = _build_location_answer_if_known("Where is a2?", campus_kb_docs)
    assert answer is not None
    assert "D218" in answer


def test_cabinet_code_d218_maps_to_a2(campus_kb_docs):
    answer = _build_location_answer_if_known("where is D218", campus_kb_docs)
    assert answer is not None
    assert "A2" in answer
    assert "D218" in answer


def test_multiple_hall_codes(campus_kb_docs):
    answer = _build_location_answer_if_known("A1 and A2", campus_kb_docs)
    assert answer is not None
    assert "A1" in answer and "D117" in answer
    assert "A2" in answer and "D218" in answer


# --- General bochka query ---

def test_bochka_general_returns_full_list(campus_kb_docs):
    answer = _build_location_answer_if_known("where are the bochki", campus_kb_docs)
    assert answer is not None
    assert "Bochki" in answer
    assert "A2 = D218" in answer
    assert "D1 = E117" in answer
    assert "Red Canteen" in answer


def test_bochka_cyrillic_term(campus_kb_docs):
    answer = _build_location_answer_if_known("бочка где", campus_kb_docs)
    assert answer is not None
    assert "Bochki" in answer


# --- Wi-Fi Zone as physical place ---

def test_wifi_zone_returns_physical_place_answer(campus_kb_docs):
    answer = _build_location_answer_if_known("where is wifi zone", campus_kb_docs)
    assert answer is not None
    assert "Wi-Fi Zone" in answer
    assert "physical" in answer.lower()
    assert "Student Service Center" in answer or "SSC" in answer


def test_wifi_zone_variants(campus_kb_docs):
    for query in ["where is wi-fi zone", "wifi zone location"]:
        answer = _build_location_answer_if_known(query, campus_kb_docs)
        assert answer is not None, f"Failed for query: {query}"
        assert "Wi-Fi Zone" in answer


# --- Unknown places must not be silently replaced ---

def test_unknown_canteen_is_named_and_red_canteen_suggested(campus_kb_docs):
    answer = _build_location_answer_if_known("where H canteen?", campus_kb_docs)
    assert answer is not None
    assert 'I did not find "H canteen"' in answer
    assert "Red Canteen" in answer
    assert "Did you mean" in answer


def test_known_red_canteen_returns_block_e(campus_kb_docs):
    answer = _build_location_answer_if_known("where is the red canteen?", campus_kb_docs)
    assert answer is not None
    assert "Block E" in answer
    assert "E117" in answer


def test_generic_canteen_says_only_one_is_documented(campus_kb_docs):
    answer = _build_location_answer_if_known("where is the canteen?", campus_kb_docs)
    assert answer is not None
    assert "one canteen" in answer
    assert "Red Canteen" in answer


def test_unknown_block_is_named_and_known_blocks_listed(campus_kb_docs):
    answer = _build_location_answer_if_known("where is Block H?", campus_kb_docs)
    assert answer is not None
    assert 'I did not find "Block H"' in answer
    assert "blocks A, B, C, D, E and I" in answer


# --- No campus doc -> None ---

def test_no_campus_doc_returns_none(no_campus_kb_docs):
    answer = _build_location_answer_if_known("where is A2", no_campus_kb_docs)
    assert answer is None


def test_none_kb_docs_returns_none():
    answer = _build_location_answer_if_known("where is A2", None)
    assert answer is None


# --- Non-location query returns None ---

def test_non_location_query_returns_none(campus_kb_docs):
    answer = _build_location_answer_if_known("what is tuition", campus_kb_docs)
    assert answer is None
