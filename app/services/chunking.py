from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import PyPdfError


class TextExtractionError(Exception):
    pass


def extract_text(data: bytes, file_type: str) -> str:
    if file_type == "text/plain" or file_type == "text/markdown":
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise TextExtractionError("File is broken.") from exc
        return text

    elif file_type == "application/pdf":
        strings: list[str] = []
        try:
            reader = PdfReader(BytesIO(data))
            for page in reader.pages:
                page_text = page.extract_text()
                if page_text.strip():
                    strings.append(page_text)
        except PyPdfError as exc:
            raise TextExtractionError("File is broken.") from exc
        text = "\n".join(strings)
        return text
    else:
        raise TextExtractionError("File type is invalid.")


def chunk_text(text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
    if chunk_size <= 0:
        raise ValueError("Chunk size must be greater than 0.")
    if chunk_overlap >= chunk_size:
        raise ValueError("Chunk overlap must be lower than chunk size.")
    if chunk_overlap < 0:
        raise ValueError("Chunk overlap must be non-negative.")
    if not text.strip():
        return []

    chunks: list[str] = []
    start = 0
    step = chunk_size - chunk_overlap
    while True:
        end = start + chunk_size
        chunk = text[start:end]
        chunks.append(chunk)
        if end >= len(text):
            break
        else:
            start += step

    return chunks
