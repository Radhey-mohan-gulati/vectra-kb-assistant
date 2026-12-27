"""Turns text into vectors ("meaning fingerprints") with Pinecone's hosted model.

The same free Pinecone key pays for the vector database and the embeddings, and
nothing heavy runs on our own server (important on a 512 MB free instance).
"""

from typing import Literal

from app.config import Settings
from app.pinecone_client import pinecone_client


class PineconeEmbedder:
    def __init__(self, settings: Settings, client=None):
        self.model = settings.embedding_model
        self.batch_size = settings.embedding_batch_size
        self.client = client or pinecone_client(settings)

    def embed(self, texts: list[str], kind: Literal["passage", "query"] = "passage") -> list[list[float]]:
        """Embed in batches. The model treats stored articles ("passage") and questions ("query")
        slightly differently, which makes short questions match long articles better."""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            resp = self.client.inference.embed(
                model=self.model,
                inputs=texts[start : start + self.batch_size],
                parameters={"input_type": kind, "truncate": "END"},
            )
            vectors.extend(list(item["values"]) for item in resp.data)
        return vectors
