# couple-backend/app/vector_store.py
import os
from pinecone import Pinecone

PINECONE_API_KEY = os.getenv("PINECONE_API_KEY")
PINECONE_INDEX_NAME = os.getenv("PINECONE_INDEX_NAME", "couple-agreements")
NAMESPACE = "agreements"

_pc: Pinecone | None = None
_index = None


def _get_index():
    global _pc, _index
    if _index is not None:
        return _index
    if not PINECONE_API_KEY:
        raise RuntimeError("PINECONE_API_KEY environment variable is not set.")

    _pc = Pinecone(api_key=PINECONE_API_KEY)
    if not _pc.has_index(PINECONE_INDEX_NAME):
        _pc.create_index_for_model(
            name=PINECONE_INDEX_NAME,
            cloud="aws",
            region="us-east-1",
            embed={
                "model": "llama-text-embed-v2",
                "field_map": {"text": "chunk_text"},
            },
        )
    _index = _pc.Index(PINECONE_INDEX_NAME)
    return _index


def upsert_agreement_clause(
    clause_id: str,
    title: str,
    description: str,
    proposed_by: str,
    approved_by: str,
) -> None:
    index = _get_index()
    index.upsert_records(
        namespace=NAMESPACE,
        records=[
            {
                "_id": clause_id,
                "chunk_text": (
                    f"Clause Title: {title}. Details: {description} "
                    f"(Proposed by {proposed_by}, ratified by {approved_by})."
                ),
                "title": title,
                "proposed_by": proposed_by,
                "approved_by": approved_by,
            }
        ],
    )


def search_agreement_clauses(query: str, top_k: int = 4) -> list[str]:
    index = _get_index()
    results = index.search(
        namespace=NAMESPACE,
        query={"inputs": {"text": query}, "top_k": top_k},
        fields=["title", "chunk_text"],
    )
    hits = results.get("result", {}).get("hits", [])
    return [hit["fields"]["chunk_text"] for hit in hits if "fields" in hit]