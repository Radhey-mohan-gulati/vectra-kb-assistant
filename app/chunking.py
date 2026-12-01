"""STEP 2: split each article into chunks.

Rule: one chunk per "## " section. Tables and lists are never cut in half,
because we only cut at headings. If a section is ever very long we split it
by paragraph, but a table always stays inside one piece.

Each chunk carries the article title + section name, so a chunk still makes
sense when it is read on its own.
"""

import re
from dataclasses import dataclass

from app.documents import Article

MAX_CHUNK_CHARS = 1800


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    doc_id: str
    title: str
    section: str
    text: str
    status: str
    effective_date: str

    def embedding_text(self) -> str:
        """What we turn into a vector: title + section + text."""
        return f"{self.title} - {self.section}\n\n{self.text}"

    def metadata(self) -> dict:
        """Stored next to the vector in the database (Pinecone metadata)."""
        return {
            "doc_id": self.doc_id,
            "title": self.title,
            "section": self.section,
            "status": self.status,
            "effective_date": self.effective_date,
            "text": self.text,
        }


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "section"


def _split_sections(body: str) -> list[tuple[str, str]]:
    """Return [(section_name, text)] split on '## ' headings."""
    sections: list[tuple[str, str]] = []
    name, buf = "Overview", []
    for line in body.split("\n"):
        if line.startswith("## "):
            sections.append((name, "\n".join(buf).strip()))
            name, buf = line[3:].strip(), []
        elif line.startswith("# "):
            continue  # the H1 is the title; we already add the title to every chunk
        else:
            buf.append(line)
    sections.append((name, "\n".join(buf).strip()))
    return [(n, t) for n, t in sections if t]


def _blocks(text: str) -> list[str]:
    """Paragraph blocks; consecutive table rows (lines starting with '|') stay together."""
    blocks, buf = [], []
    for line in text.split("\n"):
        if not line.strip():
            if buf:
                blocks.append("\n".join(buf))
                buf = []
        else:
            buf.append(line)
    if buf:
        blocks.append("\n".join(buf))
    return blocks


def _split_long(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    parts, current = [], ""
    for block in _blocks(text):
        if current and len(current) + len(block) + 2 > max_chars:
            parts.append(current)
            current = block
        else:
            current = f"{current}\n\n{block}" if current else block
    if current:
        parts.append(current)
    return parts


def chunk_article(article: Article, max_chars: int = MAX_CHUNK_CHARS) -> list[Chunk]:
    chunks: list[Chunk] = []
    for section, text in _split_sections(article.body):
        pieces = _split_long(text, max_chars)
        for i, piece in enumerate(pieces):
            label = section if len(pieces) == 1 else f"{section} (part {i + 1})"
            chunks.append(
                Chunk(
                    chunk_id=f"{article.doc_id}#{len(chunks):02d}-{_slug(section)}",
                    doc_id=article.doc_id,
                    title=article.title,
                    section=label,
                    text=piece,
                    status=article.status,
                    effective_date=article.effective_date,
                )
            )
    return chunks
