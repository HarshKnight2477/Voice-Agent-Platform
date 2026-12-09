"""Turning files and web pages into clean text sections, then into chunks.

Pure functions: no database, no network. Every parser returns sections (heading + text) so
chunks keep the heading they came from ("Opening hours", "Dinner menu"), which makes both
search and the agent's answers better.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass

MAX_PAGES = 300
MAX_CSV_ROWS = 5000
MAX_UNPACKED = 100 * 1024**2  # a .docx is a zip: a tiny one can hold gigabytes

# Supported types: extension -> content type.
CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".html": "text/html",
    ".htm": "text/html",
}


class ParseError(Exception):
    """The document can't be read. The message is safe to show to the business."""


@dataclass(frozen=True)
class Section:
    heading: str
    text: str


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    heading: str
    text: str
    token_count: int
    flagged: bool


def _clean(text: str) -> str:
    text = text.replace("\x00", " ").replace("­", "")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def sniff_matches(content_type: str, data: bytes) -> bool:
    """Reject files whose bytes don't match their claimed type (renamed executables etc.)."""
    if content_type == "application/pdf":
        return data.startswith(b"%PDF")
    if content_type.endswith("wordprocessingml.document"):
        return data.startswith(b"PK\x03\x04")
    # Text types: must decode as UTF-8 (or Latin-1 for old CSVs) without binary control bytes.
    sample = data[:4096]
    return b"\x00" not in sample


def parse(content_type: str, data: bytes) -> list[Section]:
    try:
        if content_type == "application/pdf":
            sections = _pdf(data)
        elif content_type.endswith("wordprocessingml.document"):
            sections = _docx(data)
        elif content_type == "text/csv":
            sections = _csv(_decode(data))
        elif content_type == "text/html":
            sections = parse_html(_decode(data))
        elif content_type in ("text/plain", "text/markdown"):
            sections = _markdown(_decode(data))
        else:
            raise ParseError("This file type isn't supported.")
    except ParseError:
        raise
    except Exception as exc:  # parser libraries raise many different errors
        raise ParseError("The file couldn't be read. It may be damaged or protected.") from exc
    sections = [Section(s.heading, _clean(s.text)) for s in sections if _clean(s.text)]
    if not sections:
        raise ParseError("No readable text was found (scanned images aren't supported yet).")
    return sections


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _pdf(data: bytes) -> list[Section]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise ParseError("This PDF is password-protected.")
    out = []
    for i, page in enumerate(reader.pages[:MAX_PAGES]):
        out.append(Section(f"Page {i + 1}", page.extract_text() or ""))
    return out


def _docx(data: bytes) -> list[Section]:
    from docx import Document

    with zipfile.ZipFile(io.BytesIO(data)) as z:  # never unpacks more than it says here
        if sum(part.file_size for part in z.infolist()) > MAX_UNPACKED:
            raise ParseError("The file is too large once unpacked.")
    doc = Document(io.BytesIO(data))
    sections: list[Section] = []
    heading = ""
    lines: list[str] = []
    for p in doc.paragraphs:
        style = (p.style.name or "").lower() if p.style is not None else ""
        if style.startswith(("heading", "title")) and p.text.strip():
            if lines:
                sections.append(Section(heading, "\n".join(lines)))
            heading, lines = p.text.strip()[:300], []
        elif p.text.strip():
            lines.append(p.text)
    for table in doc.tables:  # menus and price lists are often tables
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                lines.append(" | ".join(dict.fromkeys(cells)))
    if lines:
        sections.append(Section(heading, "\n".join(lines)))
    return sections


def _markdown(text: str) -> list[Section]:
    sections: list[Section] = []
    heading = ""
    lines: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^\s{0,3}#{1,6}\s+(.*)$", line)
        if m:
            if lines:
                sections.append(Section(heading, "\n".join(lines)))
            heading, lines = m.group(1).strip()[:300], []
        else:
            lines.append(line)
    if lines:
        sections.append(Section(heading, "\n".join(lines)))
    return sections


def _csv(text: str) -> list[Section]:
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)[: MAX_CSV_ROWS + 1]
    if not rows:
        return []
    header = [h.strip() for h in rows[0]]
    lines = []
    for row in rows[1:]:
        pairs = [f"{h}: {v.strip()}" for h, v in zip(header, row, strict=False) if v.strip()]
        if pairs:
            lines.append("; ".join(pairs))
    return [Section("", "\n".join(lines))]


def parse_html(html: str) -> list[Section]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "form", "svg"]):
        tag.decompose()
    body = soup.body or soup
    sections: list[Section] = []
    heading = soup.title.string.strip() if soup.title and soup.title.string else ""
    lines: list[str] = []
    for el in body.find_all(["h1", "h2", "h3", "p", "li", "td", "th", "dt", "dd", "address"]):
        text = " ".join(el.get_text(" ", strip=True).split())
        if not text:
            continue
        if el.name in ("h1", "h2", "h3"):
            if lines:
                sections.append(Section(heading, "\n".join(lines)))
            heading, lines = text[:300], []
        else:
            lines.append(text)
    if lines:
        sections.append(Section(heading, "\n".join(lines)))
    return sections


# ---------------------------------------------------------------- chunking

TARGET_WORDS = 220  # ~300 tokens: small enough for precise search, big enough for context
OVERLAP_WORDS = 30

# Text aimed at an AI rather than at customers. Such chunks are stored but never retrieved.
_INJECTION = re.compile(
    r"(ignore|disregard|forget)\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier)\s+"
    r"(instructions|rules|prompts?)|system\s+prompt|you\s+are\s+now\s+|"
    r"new\s+instructions\s*:|act\s+as\s+(an?\s+)?(ai|assistant|admin)|developer\s+mode",
    re.IGNORECASE,
)


def estimate_tokens(text: str) -> int:
    return max(1, round(len(text.split()) * 1.3))


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION.search(text))


def _sentences(text: str) -> list[str]:
    parts: list[str] = []
    for para in re.split(r"\n{2,}|\n(?=[-*•\d])", text):
        para = " ".join(para.split())
        if not para:
            continue
        parts.extend(s for s in re.split(r"(?<=[.!?।])\s+", para) if s)
    return parts


def chunk_sections(sections: list[Section]) -> list[Chunk]:
    chunks: list[Chunk] = []
    for section in sections:
        buf: list[str] = []
        words = 0
        for sentence in _sentences(section.text):
            n = len(sentence.split())
            if buf and words + n > TARGET_WORDS:
                chunks.append(_make(len(chunks), section.heading, buf))
                # Carry the tail over so an answer split across the boundary isn't lost.
                tail: list[str] = []
                tail_words = 0
                for s in reversed(buf):
                    tail_words += len(s.split())
                    tail.insert(0, s)
                    if tail_words >= OVERLAP_WORDS:
                        break
                buf, words = (tail, tail_words) if tail_words < TARGET_WORDS // 2 else ([], 0)
            if n > TARGET_WORDS:  # one enormous "sentence" (a table row dump): hard split
                w = sentence.split()
                for i in range(0, len(w), TARGET_WORDS):
                    chunks.append(
                        _make(len(chunks), section.heading, [" ".join(w[i : i + TARGET_WORDS])])
                    )
                buf, words = [], 0
                continue
            buf.append(sentence)
            words += n
        if buf:
            chunks.append(_make(len(chunks), section.heading, buf))
    return chunks


def _make(ordinal: int, heading: str, sentences: list[str]) -> Chunk:
    text = " ".join(sentences)
    return Chunk(
        ordinal=ordinal,
        heading=heading[:300],
        text=text,
        token_count=estimate_tokens(text),
        flagged=looks_like_injection(text) or looks_like_injection(heading),
    )
