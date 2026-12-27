"""STEP 3: put the KB into the vector database.

    python -m app.ingest            # real run (needs keys in .env)
    python -m app.ingest --dry-run  # only shows the plan, no API calls

What it does:
1. Reads all articles (step 1) and checks each one's status.
2. Only articles with an allowed status (default: "current") are loaded.
   KB-002 (deprecated, replaced by KB-007) and KB-099 (unverified forum tips)
   are skipped, and the reason is printed.
3. Splits the rest into chunks (step 2), turns them into vectors with Pinecone,
   and upserts them with metadata (doc_id, title, section, status, date).
4. Sync: any old vector that is no longer in the plan is deleted. So when an
   article gets retired, the next ingest removes it automatically.
"""

import argparse
import sys
from dataclasses import dataclass, field

from app.chunking import Chunk, chunk_article
from app.config import Settings, get_settings
from app.documents import Article, load_articles


@dataclass
class IngestPlan:
    included: list[Article] = field(default_factory=list)
    skipped: list[tuple[Article, str]] = field(default_factory=list)
    chunks: list[Chunk] = field(default_factory=list)


@dataclass
class IngestReport:
    plan: IngestPlan
    upserted: int = 0
    deleted: list[str] = field(default_factory=list)
    store: str = ""


def skip_reason(article: Article, allowed: list[str]) -> str | None:
    if article.status in allowed:
        return None
    if article.status == "deprecated":
        extra = f", replaced by {article.superseded_by}" if article.superseded_by else ""
        return f"deprecated{extra}"
    if article.status == "unverified":
        return "unverified, not reviewed by IT"
    return f"status '{article.status}' is not allowed"


def build_plan(articles: list[Article], allowed: list[str]) -> IngestPlan:
    plan = IngestPlan()
    for a in articles:
        reason = skip_reason(a, allowed)
        if reason:
            plan.skipped.append((a, reason))
        else:
            plan.included.append(a)
            plan.chunks.extend(chunk_article(a))
    return plan


def run_ingest(settings: Settings, store, embedder, dry_run: bool = False) -> IngestReport:
    articles = load_articles(settings.path(settings.kb_dir))
    plan = build_plan(articles, settings.allowed_status_list)
    report = IngestReport(plan=plan, store=getattr(store, "name", "?") if store else "-")
    if dry_run:
        return report

    if plan.chunks:
        vectors = embedder.embed([c.embedding_text() for c in plan.chunks])
        store.ensure_ready(dimension=len(vectors[0]))
        # strict=True: crash loudly if a vector is missing, never pair a chunk with the wrong vector
        store.upsert([(c.chunk_id, v, c.metadata()) for c, v in zip(plan.chunks, vectors, strict=True)])
        report.upserted = len(plan.chunks)

    wanted = {c.chunk_id for c in plan.chunks}
    stale = sorted(store.list_ids() - wanted)
    store.delete(stale)
    report.deleted = stale
    return report


def print_report(report: IngestReport, dry_run: bool) -> None:
    plan = report.plan
    print("\nKnowledge base ingestion" + (" (DRY RUN, nothing sent)" if dry_run else f" -> {report.store}"))
    print("-" * 72)
    for a in plan.included:
        n = sum(1 for c in plan.chunks if c.doc_id == a.doc_id)
        print(f"  LOADED   {a.doc_id}  {a.title[:42]:42s} {n} chunk(s)")
    for a, reason in plan.skipped:
        print(f"  SKIPPED  {a.doc_id}  {a.title[:42]:42s} ({reason})")
    print("-" * 72)
    print(f"  {len(plan.included)} articles loaded, {len(plan.skipped)} skipped, {len(plan.chunks)} chunks")
    if not dry_run:
        print(f"  upserted {report.upserted} vectors, removed {len(report.deleted)} stale vectors")
        for d in report.deleted:
            print(f"    removed {d}")
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load the KB into the vector database")
    parser.add_argument("--dry-run", action="store_true", help="show the plan only")
    args = parser.parse_args(argv)
    settings = get_settings()

    if args.dry_run:
        report = run_ingest(settings, store=None, embedder=None, dry_run=True)
    else:
        from app.embeddings import PineconeEmbedder
        from app.vector_store import get_vector_store

        report = run_ingest(settings, get_vector_store(settings), PineconeEmbedder(settings))
    print_report(report, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
