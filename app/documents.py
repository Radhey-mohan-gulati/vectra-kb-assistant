"""STEP 1: read the KB articles.

Every article starts with a small header (front matter) like:

    ---
    doc_id: KB-002
    status: deprecated
    superseded_by: KB-007
    ---

We read that header so we know which articles are safe to use.
"""

from dataclasses import dataclass
from pathlib import Path

REQUIRED_FIELDS = ("doc_id", "title", "status")


@dataclass(frozen=True)
class Article:
    doc_id: str
    title: str
    status: str
    effective_date: str
    owner: str
    superseded_by: str
    supersedes: str
    body: str
    source_file: str


def parse_front_matter(text: str) -> tuple[dict[str, str], str]:
    """Split '---' header from the markdown body. Returns (metadata, body)."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        raise ValueError("missing front matter (file must start with ---)")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise ValueError("front matter is not closed with ---") from None

    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise ValueError(f"bad front matter line: {line!r}")
        meta[key.strip().lower()] = value.strip().strip("\"'")
    body = "\n".join(lines[end + 1 :]).strip()
    return meta, body


def load_article(path: Path) -> Article:
    # utf-8-sig: files saved by Windows Notepad may start with an invisible BOM
    meta, body = parse_front_matter(path.read_text(encoding="utf-8-sig"))
    missing = [f for f in REQUIRED_FIELDS if not meta.get(f)]
    if missing:
        raise ValueError(f"{path.name}: missing {', '.join(missing)}")
    if not path.name.startswith(meta["doc_id"]):
        raise ValueError(f"{path.name}: doc_id {meta['doc_id']} does not match file name")
    return Article(
        doc_id=meta["doc_id"],
        title=meta["title"],
        status=meta["status"].lower(),
        effective_date=meta.get("effective_date", ""),
        owner=meta.get("owner", ""),
        superseded_by=meta.get("superseded_by", ""),
        supersedes=meta.get("supersedes", ""),
        body=body,
        source_file=path.name,
    )


def load_articles(kb_dir: Path) -> list[Article]:
    files = sorted(kb_dir.glob("*.md"))
    if not files:
        raise FileNotFoundError(f"no .md articles found in {kb_dir}")
    articles = [load_article(f) for f in files]
    ids = [a.doc_id for a in articles]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate doc_id(s): {sorted(dupes)}")
    return articles
