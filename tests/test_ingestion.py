"""Steps 1-3: reading, splitting and loading the KB."""

import shutil

import pytest
from pydantic import ValidationError

from app.chunking import chunk_article
from app.config import ROOT, Settings
from app.documents import Article, load_article, load_articles, parse_front_matter
from app.ingest import build_plan, run_ingest
from app.vector_store import LocalStore
from tests.conftest import FakeEmbedder

KB = ROOT / "kb"


def by_id():
    return {a.doc_id: a for a in load_articles(KB)}


def copy_kb(tmp_path):
    kb = tmp_path / "kb"
    shutil.copytree(KB, kb)
    return kb


# ---------- step 1: read ----------
def test_all_nine_articles_parse_with_status():
    arts = by_id()
    assert len(arts) == 9
    assert arts["KB-002"].status == "deprecated"
    assert arts["KB-002"].superseded_by == "KB-007"
    assert arts["KB-099"].status == "unverified"
    assert arts["KB-007"].status == "current"


def test_missing_front_matter_is_rejected():
    with pytest.raises(ValueError):
        parse_front_matter("# no header here")


def test_file_saved_with_bom_still_parses(tmp_path):
    src = KB / "KB-001_password_reset.md"
    bom_file = tmp_path / src.name
    bom_file.write_bytes(b"\xef\xbb\xbf" + src.read_bytes())  # how Windows Notepad saves
    assert load_article(bom_file).doc_id == "KB-001"


# ---------- step 2: split ----------
def test_priority_table_is_never_split():
    chunks = chunk_article(by_id()["KB-003"])
    holding = [c for c in chunks if "| P1 |" in c.text]
    assert len(holding) == 1
    for row in ("| P1 |", "| P2 |", "| P3 |", "| P4 |"):
        assert row in holding[0].text


def test_error_code_table_is_never_split():
    chunks = chunk_article(by_id()["KB-007"])
    holding = [c for c in chunks if "ZT-401" in c.text]
    assert len(holding) == 1
    assert "ZT-503" in holding[0].text and "Refresh profile" in holding[0].text


def test_long_section_split_keeps_table_whole():
    table = "\n".join(["| a | b |", "| --- | --- |"] + [f"| row{i} | value{i} |" for i in range(30)])
    body = "## Big\n" + "\n\n".join(["filler text " * 20] * 4) + "\n\n" + table
    art = Article("KB-900", "Big", "current", "", "", "", "", body, "x.md")
    chunks = chunk_article(art, max_chars=400)
    assert len(chunks) > 1
    assert sum("| row0 |" in c.text for c in chunks) == 1
    table_chunk = next(c for c in chunks if "| row0 |" in c.text)
    assert "| row29 |" in table_chunk.text


def test_chunks_have_unique_ids_and_title_context():
    chunks = [c for a in load_articles(KB) for c in chunk_article(a)]
    assert len({c.chunk_id for c in chunks}) == len(chunks)
    for c in chunks:
        assert c.embedding_text().startswith(c.title)
        assert c.metadata()["status"] == c.status


# ---------- step 3: ingest ----------
def test_plan_skips_deprecated_and_unverified_with_reason():
    plan = build_plan(load_articles(KB), ["current"])
    skipped = {a.doc_id: reason for a, reason in plan.skipped}
    assert set(skipped) == {"KB-002", "KB-099"}
    assert "KB-007" in skipped["KB-002"]
    assert "unverified" in skipped["KB-099"]
    assert len(plan.included) == 7
    assert len(plan.chunks) == 13


def test_store_only_holds_current_vectors(store):
    statuses = {m["status"] for _, m in store._items.values()}
    assert statuses == {"current"}
    assert not any(i.startswith(("KB-002", "KB-099")) for i in store.list_ids())


def test_reingest_removes_retired_articles(settings, tmp_path):
    kb = copy_kb(tmp_path)
    s = settings.model_copy(update={"kb_dir": str(kb)})
    store = LocalStore(tmp_path / "idx.json")
    run_ingest(s, store, FakeEmbedder())
    assert any(i.startswith("KB-004") for i in store.list_ids())

    p = kb / "KB-004_email_mobile.md"  # retire KB-004
    text = p.read_text(encoding="utf-8")
    p.write_text(text.replace("status: current", "status: deprecated"), encoding="utf-8")
    report = run_ingest(s, store, FakeEmbedder())
    assert not any(i.startswith("KB-004") for i in store.list_ids())
    assert any(d.startswith("KB-004") for d in report.deleted)


def test_ingest_with_nothing_allowed_does_not_crash(settings, store):
    s = settings.model_copy(update={"allowed_statuses": "approved"})  # no article has this status
    report = run_ingest(s, store, FakeEmbedder())
    assert report.upserted == 0
    assert store.count() == 0  # everything old was cleaned out


def test_bad_settings_fail_at_startup():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, vector_store="pincone")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, min_score=3)
