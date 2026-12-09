from agentd.textutil import split_text


def test_empty_string_returns_empty_list():
    assert split_text("") == []


def test_exact_limit_returns_single_chunk():
    assert split_text("0123456789", limit=10) == ["0123456789"]


def test_whitespace_only_returns_empty_list():
    assert split_text("\n\n\n") == []


def test_chunks_respect_limit_and_preserve_content():
    text = "a" * 25
    parts = split_text(text, limit=10)
    assert all(len(part) <= 10 for part in parts)
    assert "".join(parts) == text
