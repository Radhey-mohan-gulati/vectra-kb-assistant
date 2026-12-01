"""Check that .env is filled in correctly, without printing any secret.

python -m scripts.check_setup
"""

import sys

from app.config import Settings, get_settings


def _ok(msg: str) -> None:
    print(f"  OK    {msg}")


def _fail(msg: str) -> None:
    print(f"  FAIL  {msg}")


def check_openai(s: Settings) -> bool:
    if not s.openai_api_key:
        _fail("OPENAI_API_KEY is empty in .env")
        return False
    try:
        from app.openai_client import OpenAIAnswerer, OpenAIEmbedder, make_client

        client = make_client(s)
        dim = len(OpenAIEmbedder(s, client).embed(["test"])[0])
        _ok(f"OpenAI embeddings work ({s.openai_embedding_model}, {dim} dimensions)")
        reply = OpenAIAnswerer(s, client).generate(
            "Reply with JSON. answer='pong', citations=[], abstained=false.", "ping"
        )
        _ok(f"OpenAI chat works ({s.openai_chat_model}) -> {reply.get('answer')!r}")
        return True
    except Exception as exc:
        _fail(f"OpenAI call failed: {type(exc).__name__}: {str(exc)[:200]}")
        return False


def check_vector_store(s: Settings) -> bool:
    if s.vector_store == "local":
        _ok(f"VECTOR_STORE=local ({s.local_index_path})")
        return True
    if not s.pinecone_api_key:
        _fail("PINECONE_API_KEY is empty (or set VECTOR_STORE=local to run without Pinecone)")
        return False
    try:
        from pinecone import Pinecone

        names = [i.name for i in Pinecone(api_key=s.pinecone_api_key).list_indexes()]
        _ok(f"Pinecone key works. Indexes: {names or 'none yet'}")
        if s.pinecone_index not in names:
            print(f"        '{s.pinecone_index}' will be created by: python -m app.ingest")
        return True
    except Exception as exc:
        _fail(f"Pinecone call failed: {type(exc).__name__}: {str(exc)[:200]}")
        return False


def main() -> int:
    print("\nChecking setup (keys are never printed)\n")
    s = get_settings()
    results = [check_openai(s), check_vector_store(s)]
    if all(results):
        print("\nAll good. Next: python -m app.ingest\n")
        return 0
    print(f"\n{results.count(False)} problem(s) above.\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
