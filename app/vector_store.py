"""Where the vectors live.

Two interchangeable stores with the same methods:
- PineconeStore: the real cloud vector database (used in the demo).
- LocalStore:   a small JSON file + numpy, for offline tests and running
                without a Pinecone key.

Every vector carries metadata (doc_id, title, section, status, ...), and every
search filters on status, so a deprecated or unverified article can never be
returned even if it was loaded by mistake.
"""

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from app.config import Settings


@dataclass
class Match:
    id: str
    score: float
    metadata: dict


class VectorStore(Protocol):
    name: str

    def ensure_ready(self, dimension: int) -> None: ...
    def upsert(self, items: list[tuple[str, list[float], dict]]) -> None: ...
    def query(
        self, vector: list[float], top_k: int, statuses: list[str], doc_ids: list[str] | None = None
    ) -> list[Match]: ...
    def list_ids(self) -> set[str]: ...
    def delete(self, ids: list[str]) -> None: ...
    def count(self) -> int: ...


class LocalStore:
    name = "local"

    def __init__(self, path: Path):
        self.path = path
        self._items: dict[str, tuple[list[float], dict]] = {}
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            self._items = {k: (v["vector"], v["metadata"]) for k, v in raw.items()}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {k: {"vector": v, "metadata": m} for k, (v, m) in self._items.items()}
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def ensure_ready(self, dimension: int) -> None:
        return None

    def upsert(self, items):
        for chunk_id, vector, metadata in items:
            self._items[chunk_id] = (list(vector), dict(metadata))
        self._save()

    def query(self, vector, top_k, statuses, doc_ids=None):
        candidates = [
            (k, v, m)
            for k, (v, m) in self._items.items()
            if m.get("status") in statuses and (doc_ids is None or m.get("doc_id") in doc_ids)
        ]
        if not candidates:
            return []
        matrix = np.array([v for _, v, _ in candidates], dtype=float)
        q = np.array(vector, dtype=float)
        sims = matrix @ q / (np.linalg.norm(matrix, axis=1) * np.linalg.norm(q) + 1e-12)
        order = np.argsort(-sims)[:top_k]
        return [Match(candidates[i][0], float(sims[i]), candidates[i][2]) for i in order]

    def list_ids(self):
        return set(self._items)

    def delete(self, ids):
        for i in ids:
            self._items.pop(i, None)
        self._save()

    def count(self):
        return len(self._items)


class PineconeStore:
    name = "pinecone"

    def __init__(self, settings: Settings):
        from pinecone import Pinecone  # imported here so offline tests don't need it

        if not settings.pinecone_api_key:
            raise RuntimeError("PINECONE_API_KEY is empty. Add it to .env or set VECTOR_STORE=local.")
        self.settings = settings
        self.pc = Pinecone(api_key=settings.pinecone_api_key)
        self.namespace = settings.pinecone_namespace
        self._index = None

    @property
    def index(self):
        if self._index is None:
            if not self.pc.has_index(self.settings.pinecone_index):
                raise RuntimeError(
                    f"Pinecone index '{self.settings.pinecone_index}' does not exist yet. "
                    "Run: python -m app.ingest"
                )
            self._index = self.pc.Index(self.settings.pinecone_index)
        return self._index

    def ensure_ready(self, dimension: int) -> None:
        from pinecone import ServerlessSpec

        name = self.settings.pinecone_index
        if not self.pc.has_index(name):
            self.pc.create_index(
                name=name,
                dimension=dimension,
                metric="cosine",
                spec=ServerlessSpec(cloud=self.settings.pinecone_cloud, region=self.settings.pinecone_region),
            )
            for _ in range(60):  # wait up to ~60s for the new index
                if self._is_ready(name):
                    break
                time.sleep(1)
        existing = self.pc.describe_index(name).dimension
        if existing != dimension:
            raise RuntimeError(
                f"Index '{name}' has dimension {existing} but embeddings have {dimension}. "
                "Use a new PINECONE_INDEX name."
            )

    def _is_ready(self, name: str) -> bool:
        status = self.pc.describe_index(name).status
        ready = status.get("ready") if isinstance(status, dict) else getattr(status, "ready", False)
        return bool(ready)

    def upsert(self, items):
        vectors = [{"id": i, "values": v, "metadata": m} for i, v, m in items]
        self.index.upsert(vectors=vectors, namespace=self.namespace, batch_size=100, show_progress=False)

    def query(self, vector, top_k, statuses, doc_ids=None):
        flt = {"status": {"$in": statuses}}
        if doc_ids:
            flt["doc_id"] = {"$in": doc_ids}
        res = self.index.query(
            vector=vector,
            top_k=top_k,
            namespace=self.namespace,
            filter=flt,
            include_metadata=True,
        )
        return [Match(m.id, float(m.score), dict(m.metadata or {})) for m in res.matches]

    def list_ids(self):
        ids: set[str] = set()
        for page in self.index.list(namespace=self.namespace):
            for v in getattr(page, "vectors", None) or []:
                ids.add(v.id if hasattr(v, "id") else v["id"])
        return ids

    def delete(self, ids):
        if ids:
            self.index.delete(ids=list(ids), namespace=self.namespace)

    def count(self):
        stats = self.index.describe_index_stats()
        ns = (stats.namespaces or {}).get(self.namespace)
        return int(ns.vector_count) if ns else 0


def get_vector_store(settings: Settings) -> VectorStore:
    kind = settings.vector_store.lower()
    if kind == "pinecone":
        return PineconeStore(settings)
    if kind == "local":
        return LocalStore(settings.path(settings.local_index_path))
    raise ValueError(f"VECTOR_STORE must be 'pinecone' or 'local', got {settings.vector_store!r}")
