"""The model must not invent contacts or keep masked placeholders."""
import llm


CONTEXT = "Student Service Center: Block B, 1st floor. Phone: +7 727 297 1234."


def test_masked_placeholder_line_is_removed():
    text = (
        "Bring your student ID to the Student Service Center.\n\n"
        "📞 Contact: +7 (727) 297-xxxxx\n\n"
        "Source: https://sdu.edu.kz/en/student-service-center/services/"
    )
    cleaned = llm._strip_unverified_contacts(text, CONTEXT)

    assert "xxxxx" not in cleaned
    assert "Contact" not in cleaned
    assert "Bring your student ID" in cleaned
    assert "Source: https://sdu.edu.kz" in cleaned


def test_phone_number_missing_from_the_knowledge_base_is_removed():
    text = "📞 Contact: +7 (727) 111-2222\n\nThe office is in Block B."

    cleaned = llm._strip_unverified_contacts(text, CONTEXT)

    assert "111-2222" not in cleaned
    assert "Block B" in cleaned


def test_phone_number_from_the_knowledge_base_is_kept():
    text = "📞 Contact: +7 727 297 1234"

    cleaned = llm._strip_unverified_contacts(text, CONTEXT)

    assert cleaned.strip() == text
