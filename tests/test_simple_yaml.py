"""The dependency-free YAML subset must read block scalars, not just '>'."""
import knowledge_base


def test_folded_summary_is_joined_into_one_line():
    text = (
        "category: dormitory\n"
        'menu_title: "Dormitory"\n'
        "menu_number: 3\n"
        "menu_summary: >\n"
        "  SDU Student House offers on-campus accommodation\n"
        "  in separate boys' and girls' buildings.\n"
        "source_url: https://sdu.edu.kz/en/accomodation/\n"
    )
    fm = knowledge_base._simple_yaml(text)

    assert fm["menu_summary"] == (
        "SDU Student House offers on-campus accommodation "
        "in separate boys' and girls' buildings."
    )
    assert fm["menu_number"] == "3"
    assert fm["source_url"] == "https://sdu.edu.kz/en/accomodation/"


def test_literal_block_keeps_line_breaks():
    text = "body: |\n  first line\n  second line\nafter: value\n"
    fm = knowledge_base._simple_yaml(text)

    assert fm["body"] == "first line\nsecond line"
    assert fm["after"] == "value"


def test_live_dormitory_doc_has_a_real_summary():
    docs = knowledge_base.load_docs()
    dorm = [d for d in docs if d.menu_number == 3]

    assert dorm, "dormitory document with menu_number 3 is missing"
    assert len(dorm[0].menu_summary) > 40
    assert dorm[0].menu_summary.startswith("SDU Student House")
