"""Regression tests for academic profile parsing.

Locks in the behavior verified in E2E testing:
- Degree detection: Bachelor / Master / PhD
- Year extraction: digits and ordinals
- Major extraction from various phrasings
"""

import pytest

from main import _parse_profile_text


# --- Degree detection ---

def test_bachelor_degree():
    result = _parse_profile_text("I am a Bachelor student")
    assert result["degree"] == "Bachelor"


def test_master_degree():
    result = _parse_profile_text("I am a Master student")
    assert result["degree"] == "Master"


def test_phd_degree():
    result = _parse_profile_text("I am a PhD student")
    assert result["degree"] == "PhD"


def test_doctoral_degree():
    result = _parse_profile_text("I am a doctoral student")
    assert result["degree"] == "PhD"


def test_default_degree_bachelor():
    result = _parse_profile_text("I am a student")
    assert result["degree"] == "Bachelor"


# --- Year extraction ---

def test_year_digit():
    result = _parse_profile_text("I am a 3rd year Master Data Science student")
    assert result["year"] == 3


def test_year_word():
    result = _parse_profile_text("I am a second year Master student")
    assert result["year"] == 2


def test_year_phrase():
    result = _parse_profile_text("I am a year 4 Bachelor student")
    assert result["year"] == 4


def test_no_year():
    result = _parse_profile_text("I am a Master student")
    assert result["year"] is None


# --- Major extraction ---

def test_major_from_major_in_phrase():
    result = _parse_profile_text("I am a Master student majoring in Data Science")
    assert result["major"] == "Data Science"


def test_major_from_student_of_phrase():
    result = _parse_profile_text("I am a student of Computer Science, 2nd year")
    assert result["major"] == "Computer Science"


def test_major_from_degree_of_phrase():
    result = _parse_profile_text("I am a Bachelor of Economics student")
    assert result["major"] == "Economics"


def test_major_defaults_to_general():
    result = _parse_profile_text("I am a 3rd year student")
    assert result["major"] == "General"


# --- Combined profile (E2E verified case) ---

def test_e2e_combined_profile():
    result = _parse_profile_text("I am a 3rd year Master Data Science student")
    assert result["degree"] == "Master"
    assert result["year"] == 3
    assert result["major"] == "Data Science"
