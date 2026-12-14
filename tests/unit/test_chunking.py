import pytest
from fpdf import FPDF

from app.services.chunking import TextExtractionError, chunk_text, extract_text


def test_extract_txt() -> None:
    raw_bytes = b"some bytes"
    file_type = "text/plain"
    result = extract_text(raw_bytes, file_type)
    assert result == raw_bytes.decode("utf-8")


def test_exctract_md() -> None:
    raw_bytes = b"some bytes"
    file_type = "text/markdown"
    result = extract_text(raw_bytes, file_type)
    assert result == raw_bytes.decode("utf-8")


def test_broken_utf8_bytes() -> None:
    raw_bytes = b"\xff\xfe"
    file_type = "text/plain"
    with pytest.raises(TextExtractionError) as exc:
        extract_text(raw_bytes, file_type)

    assert str(exc.value) == "File is broken."


def test_extract_pdf() -> None:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    text = "Page one text"
    pdf.cell(text=text)

    file_type = "application/pdf"
    result = extract_text(bytes(pdf.output()), file_type)
    assert result == text


def test_extracxt_many_pages_pdf() -> None:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    page_one_text = "Page one text"
    pdf.cell(text=page_one_text)
    pdf.add_page()
    pdf.add_page()
    page_two_text = "Page two text"
    pdf.cell(text=page_two_text)
    file_type = "application/pdf"
    result = extract_text(bytes(pdf.output()), file_type)
    assert result == f"{page_one_text}\n{page_two_text}"


def test_broken_pdf() -> None:
    raw_bytes = b"some bytes"
    file_type = "application/pdf"
    with pytest.raises(TextExtractionError) as exc:
        extract_text(raw_bytes, file_type)

    assert str(exc.value) == "File is broken."


def test_unknown_file_type() -> None:
    raw_bytes = b"some bytes"
    file_type = "unknown file type"
    with pytest.raises(TextExtractionError) as exc:
        extract_text(raw_bytes, file_type)

    assert str(exc.value) == "File type is invalid."


def test_invalid_chunk_size() -> None:
    text = "some text"
    chunk_size = 0
    chunk_overlap = 200

    with pytest.raises(ValueError) as exc:
        chunk_text(text, chunk_size, chunk_overlap)

    assert str(exc.value) == "Chunk size must be greater than 0."


def test_overlap_greater_chunk_size() -> None:
    text = "some text"
    chunk_size = 1000
    chunk_overlap = 1200

    with pytest.raises(ValueError) as exc:
        chunk_text(text, chunk_size, chunk_overlap)

    assert str(exc.value) == "Chunk overlap must be lower than chunk size."


def test_negative_overlap() -> None:
    text = "some text"
    chunk_size = 1000
    chunk_overlap = -1

    with pytest.raises(ValueError) as exc:
        chunk_text(text, chunk_size, chunk_overlap)

    assert str(exc.value) == "Chunk overlap must be non-negative."


def test_empty_text() -> None:
    text = ""
    chunk_size = 1000
    chunk_overlap = 200

    chunks = chunk_text(text, chunk_size, chunk_overlap)
    assert chunks == []


def test_space_text() -> None:
    text = "    \n\t"
    chunk_size = 1000
    chunk_overlap = 200

    chunks = chunk_text(text, chunk_size, chunk_overlap)
    assert chunks == []


def test_len_text_shorter_chunk_size() -> None:
    text = "some text"
    chunk_size = 1000
    chunk_overlap = 200

    chunks = chunk_text(text, chunk_size, chunk_overlap)
    assert len(chunks) == 1


def test_len_text_equal_chunk_size() -> None:
    text = "a" * 1000
    chunk_size = 1000
    chunk_overlap = 200

    chunks = chunk_text(text, chunk_size, chunk_overlap)
    assert len(chunks) == 1


def test_overlap() -> None:
    text = "abcdefghij"
    chunk_size = 5
    chunk_overlap = 2

    chunks = chunk_text(text, chunk_size, chunk_overlap)
    assert chunks == ["abcde", "defgh", "ghij"]


def test_without_overlap() -> None:
    text = "abcdefghij"
    chunk_size = 5
    chunk_overlap = 0

    chunks = chunk_text(text, chunk_size, chunk_overlap)
    assert chunks == ["abcde", "fghij"]
