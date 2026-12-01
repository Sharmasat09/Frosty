# couple-backend/app/routers/agreements.py
from datetime import datetime, timezone
from bson import ObjectId
from fastapi import APIRouter, HTTPException
from app.database import get_db
from app.models import ClauseApprove, ClauseCreate, ClauseOut
# couple-backend/app/routers/agreements.py (add import at top)
import asyncio
from app.vector_store import upsert_agreement_clause
router = APIRouter(prefix="/api/agreements", tags=["Agreements"])


def _serialize_clause(doc: dict) -> ClauseOut:
    return ClauseOut(
        id=str(doc["_id"]),
        title=doc["title"],
        description=doc.get("description", ""),
        proposed_by=doc["proposed_by"],
        status=doc["status"],
        created_at=doc["created_at"],
        approved_by=doc.get("approved_by"),
        approved_at=doc.get("approved_at"),
    )


def _parse_oid(clause_id: str) -> ObjectId:
    if not ObjectId.is_valid(clause_id):
        raise HTTPException(status_code=400, detail="Invalid clause ID")
    return ObjectId(clause_id)


@router.get("/finalized", response_model=list[ClauseOut])
async def list_finalized_clauses():
    db = get_db()
    cursor = db.agreements.find({"status": "finalized"}).sort("created_at", 1)
    return [_serialize_clause(doc) async for doc in cursor]


@router.get("/pending", response_model=list[ClauseOut])
async def list_pending_clauses():
    db = get_db()
    cursor = db.agreements.find({"status": "pending"}).sort("created_at", 1)
    return [_serialize_clause(doc) async for doc in cursor]


@router.post("/pending", response_model=ClauseOut, status_code=201)
async def draft_clause(payload: ClauseCreate):
    db = get_db()
    doc = {
        "title": payload.title.strip(),
        "description": payload.description.strip(),
        "proposed_by": payload.proposed_by,
        "status": "pending",
        "created_at": datetime.now(timezone.utc),
    }
    res = await db.agreements.insert_one(doc)
    doc["_id"] = res.inserted_id
    return _serialize_clause(doc)


@router.post("/pending/{clause_id}/approve", response_model=ClauseOut)
async def approve_clause(clause_id: str, payload: ClauseApprove):
    oid = _parse_oid(clause_id)
    db = get_db()

    clause = await db.agreements.find_one({"_id": oid, "status": "pending"})
    if not clause:
        raise HTTPException(status_code=404, detail="Pending clause not found")

    if clause["proposed_by"] == payload.approved_by:
        raise HTTPException(
            status_code=403,
            detail="You cannot approve your own proposed clause",
        )

    updated = await db.agreements.find_one_and_update(
        {"_id": oid},
        {
            "$set": {
                "status": "finalized",
                "approved_by": payload.approved_by,
                "approved_at": datetime.now(timezone.utc),
            }
        },
        return_document=True,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Pending clause not found")

    # Sync ratified clause to Pinecone in a worker thread
    await asyncio.to_thread(
        upsert_agreement_clause,
        str(updated["_id"]),
        updated["title"],
        updated.get("description", ""),
        updated["proposed_by"],
        updated["approved_by"],
    )
    return _serialize_clause(updated)


@router.delete("/pending/{clause_id}", status_code=204)
async def reject_clause(clause_id: str):
    oid = _parse_oid(clause_id)
    db = get_db()
    res = await db.agreements.delete_one({"_id": oid, "status": "pending"})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Pending clause not found")
    
    
@router.post("/sync-pinecone")
async def sync_finalized_to_pinecone():
    db = get_db()
    cursor = db.agreements.find({"status": "finalized"})
    count = 0
    async for doc in cursor:
        await asyncio.to_thread(
            upsert_agreement_clause,
            str(doc["_id"]),
            doc["title"],
            doc.get("description", ""),
            doc["proposed_by"],
            doc.get("approved_by", "Partner"),
        )
        count += 1
    return {"synced_count": count}