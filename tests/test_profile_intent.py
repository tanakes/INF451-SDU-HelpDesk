"""A question that mentions the student's year must still be answered as a question."""
import main


def test_short_profile_statement_is_detected():
    assert main._looks_like_profile_statement("I am a 2nd year Bachelor Computer Science student")
    assert main._looks_like_profile_statement("I am a 2nd year Computer Science student")
    assert main._looks_like_profile_statement("I'm a master student in Finance")


def test_question_with_year_is_not_a_profile_update():
    assert not main._looks_like_profile_statement("I am a first year student, how do I add a course?")
    assert not main._looks_like_profile_statement("Can I change my degree?")
    assert not main._looks_like_profile_statement("What is my major?")
    assert not main._looks_like_profile_statement("Как студенту первого курса добавить курс?")


def test_long_statement_is_not_a_profile_update():
    text = "I am a 2nd year Bachelor Computer Science student and " + "I need help with many things " * 4
    assert not main._looks_like_profile_statement(text)


def test_profile_timestamp_is_written_for_students():
    assert main._friendly_utc("2026-12-14T03:20:11Z") == "14 Dec 2026, 03:20 UTC"
    assert main._friendly_utc("") == "N/A"
    assert main._friendly_utc("not a date") == "not a date"
