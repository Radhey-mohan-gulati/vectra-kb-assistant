"""Check that .env is filled in correctly, without printing any secret.

python -m scripts.check_setup
"""

import sys

from app.config import Settings, get_settings


def _ok(msg: str) -> None:
    print(f"  OK    {msg}")


def _fail(msg: str) -> None:
    print(f"  FAIL  {msg}")


def check_groq(s: Settings) -> bool:
    if not s.groq_api_key:
        _fail("GROQ_API_KEY is empty in .env")
        return False
    try:
        from app.llm import GroqLLM

        reply = GroqLLM(s).generate("Reply with JSON. answer='pong', citations=[], abstained=false.", "ping")
        _ok(f"Groq works ({reply['model']}) -> {reply.get('answer')!r}")
        return True
    except Exception as exc:
        _fail(f"Groq call failed: {type(exc).__name__}: {str(exc)[:200]}")
        return False


def check_pinecone(s: Settings) -> bool:
    if not s.pinecone_api_key:
        _fail("PINECONE_API_KEY is empty in .env")
        return False
    try:
        from app.embeddings import PineconeEmbedder
        from app.pinecone_client import pinecone_client

        dim = len(PineconeEmbedder(s).embed(["test"], "query")[0])
        _ok(f"Pinecone embeddings work ({s.embedding_model}, {dim} dimensions)")
        if s.vector_store == "local":
            _ok(f"VECTOR_STORE=local ({s.local_index_path})")
            return True
        names = [i.name for i in pinecone_client(s).list_indexes()]
        _ok(f"Pinecone database works. Indexes: {names or 'none yet'}")
        if s.pinecone_index not in names:
            print(f"        '{s.pinecone_index}' will be created by: python -m app.ingest")
        return True
    except Exception as exc:
        _fail(f"Pinecone call failed: {type(exc).__name__}: {str(exc)[:200]}")
        return False


def main() -> int:
    print("\nChecking setup (keys are never printed)\n")
    s = get_settings()
    results = [check_groq(s), check_pinecone(s)]
    if all(results):
        print("\nAll good. Next: python -m app.ingest\n")
        return 0
    print(f"\n{results.count(False)} problem(s) above.\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
