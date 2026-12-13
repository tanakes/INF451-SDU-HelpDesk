"""Long replies must be split so Telegram accepts every part."""
import main


def test_short_text_is_one_chunk():
    assert main._chunk_text("Short answer") == ["Short answer"]


def test_long_text_is_split_and_nothing_is_lost():
    text = "\n\n".join(f"Paragraph {i} " + ("word " * 200) for i in range(6))

    chunks = main._chunk_text(text)

    assert len(chunks) > 1
    assert all(len(chunk) <= main.MAX_MESSAGE_CHARS for chunk in chunks)
    assert "".join("".join(chunks).split()) == "".join(text.split())


def test_single_huge_paragraph_is_split():
    text = "x" * 9000

    chunks = main._chunk_text(text)

    assert len(chunks) == 3
    assert all(len(chunk) <= main.MAX_MESSAGE_CHARS for chunk in chunks)
