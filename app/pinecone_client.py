"""One shared Pinecone connection for the embeddings and the vector database."""

from functools import lru_cache

from app.config import Settings


@lru_cache(maxsize=4)
def _connect(api_key: str, timeout: float):
    from pinecone import Pinecone, RetryConfig  # imported here so offline tests don't need it

    # Without a short timeout, a connection that went stale while idle hangs for 20+ seconds.
    return Pinecone(api_key=api_key, timeout=timeout, retry_config=RetryConfig(max_retries=2, max_wait=2.0))


def pinecone_client(settings: Settings):
    if not settings.pinecone_api_key:
        raise RuntimeError("PINECONE_API_KEY is empty. Add it to .env.")
    return _connect(settings.pinecone_api_key, settings.pinecone_timeout_seconds)
