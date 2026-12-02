# couple-backend/app/routers/bucket_list.py
from datetime import date, datetime, timezone
from typing import Any
from bson import ObjectId
from fastapi import APIRouter, HTTPException, Query
from pymongo import UpdateOne
from app.database import get_db
from app.models import (
    BucketCategory,
    BucketItemComplete,
    BucketItemCreate,
    BucketItemOut,
    BucketItemUpdate,
    BucketPriority,
    BucketReorderRequest,
    BucketStatus,
    PartnerRole,
)

router = APIRouter(prefix="/api/bucket-list", tags=["Bucket List"])


def _serialize_item(doc: dict) -> BucketItemOut:
    raw_target = doc.get("target_date")
    parsed_target = date.fromisoformat(raw_target) if isinstance(raw_target, str) else raw_target
    return BucketItemOut(
        id=str(doc["_id"]),
        title=doc["title"],
        description=doc.get("description", ""),
        category=doc.get("category", "other"),
        priority=doc.get("priority", "medium"),
        status=doc.get("status", "idea"),
        location=doc.get("location"),
        estimated_budget=doc.get("estimated_budget"),
        currency=doc.get("currency", "INR"),
        target_date=parsed_target,
        tags=doc.get("tags", []),
        subtasks=doc.get("subtasks", []),
        added_by=doc["added_by"],
        visibility=doc.get("visibility", "shared"),
        order_index=doc.get("order_index", 0),
        completed_at=doc.get("completed_at"),
        completion_note=doc.get("completion_note"),
        rating=doc.get("rating"),
        created_at=doc["created_at"],
        updated_at=doc["updated_at"],
    )


def _parse_oid(item_id: str) -> ObjectId:
    if not ObjectId.is_valid(item_id):
        raise HTTPException(status_code=400, detail="Invalid bucket list item ID")
    return ObjectId(item_id)


def _visibility_filter(user: PartnerRole | None) -> dict[str, Any]:
    if user:
        return {"$or": [{"visibility": "shared"}, {"visibility": "personal", "added_by": user}]}
    return {"visibility": "shared"}


async def _record_completed_milestone_memory(db, item: dict) -> None:
    scope = "couple" if item.get("visibility", "shared") == "shared" else item["added_by"]
    loc = f" in {item['location']}" if item.get("location") else ""
    rating = f" ({item['rating']}/5 stars)" if item.get("rating") else ""
    note = f' — "{item["completion_note"]}"' if item.get("completion_note") else ""
    fact = f"Completed bucket list dream: {item['title']}{loc}{rating}{note}"

    await db.user_memories.update_one(
        {"scope": scope, "fact_lower": fact.lower()},
        {
            "$set": {
                "scope": scope,
                "fact": fact,
                "fact_lower": fact.lower(),
                "category": "milestone",
                "updated_at": datetime.now(timezone.utc),
            }
        },
        upsert=True,
    )


@router.get("", response_model=list[BucketItemOut])
async def list_bucket_items(
    user: PartnerRole | None = Query(default=None, description="Logged-in user to include their personal items"),
    status: BucketStatus | None = None,
    category: BucketCategory | None = None,
    priority: BucketPriority | None = None,
    tag: str | None = None,
):
    db = get_db()
    query: dict[str, Any] = _visibility_filter(user)
    if status:
        query["status"] = status
    if category:
        query["category"] = category
    if priority:
        query["priority"] = priority
    if tag:
        query["tags"] = tag.strip().lower()

    cursor = db.bucket_list.find(query).sort([("order_index", 1), ("created_at", 1)])
    return [_serialize_item(doc) async for doc in cursor]


@router.get("/stats")
async def bucket_list_stats(user: PartnerRole | None = None):
    db = get_db()
    docs = [doc async for doc in db.bucket_list.find(_visibility_filter(user))]
    total = len(docs)
    by_status = {"idea": 0, "planned": 0, "in_progress": 0, "completed": 0}
    by_category: dict[str, int] = {}

    for d in docs:
        st = d.get("status", "idea")
        if st in by_status:
            by_status[st] += 1
        cat = d.get("category", "other")
        by_category[cat] = by_category.get(cat, 0) + 1

    pct = round((by_status["completed"] / total) * 100, 1) if total else 0.0
    return {
        "total": total,
        "by_status": by_status,
        "by_category": by_category,
        "completion_percentage": pct,
    }


@router.post("/reorder")
async def reorder_bucket_items(payload: BucketReorderRequest):
    db = get_db()
    now = datetime.now(timezone.utc)
    ops = [
        UpdateOne(
            {"_id": _parse_oid(item_id)},
            {"$set": {"order_index": idx, "updated_at": now}},
        )
        for idx, item_id in enumerate(payload.ordered_ids)
    ]
    if ops:
        await db.bucket_list.bulk_write(ops)
    return {"reordered_count": len(ops)}


@router.get("/{item_id}", response_model=BucketItemOut)
async def get_bucket_item(item_id: str):
    oid = _parse_oid(item_id)
    db = get_db()
    doc = await db.bucket_list.find_one({"_id": oid})
    if not doc:
        raise HTTPException(status_code=404, detail="Bucket list item not found")
    return _serialize_item(doc)


@router.post("", response_model=BucketItemOut, status_code=201)
async def create_bucket_item(payload: BucketItemCreate):
    db = get_db()
    now = datetime.now(timezone.utc)
    next_order = await db.bucket_list.count_documents({})
    doc = {
        "title": payload.title.strip(),
        "description": payload.description.strip(),
        "category": payload.category,
        "priority": payload.priority,
        "status": payload.status,
        "location": payload.location.strip() if payload.location else None,
        "estimated_budget": payload.estimated_budget,
        "currency": payload.currency.upper(),
        "target_date": payload.target_date.isoformat() if payload.target_date else None,
        "tags": [t.strip().lower() for t in payload.tags if t.strip()],
        "subtasks": [s.model_dump() for s in payload.subtasks],
        "added_by": payload.added_by,
        "visibility": payload.visibility,
        "order_index": next_order,
        "completed_at": now if payload.status == "completed" else None,
        "completion_note": None,
        "rating": None,
        "created_at": now,
        "updated_at": now,
    }
    res = await db.bucket_list.insert_one(doc)
    doc["_id"] = res.inserted_id
    return _serialize_item(doc)


@router.patch("/{item_id}", response_model=BucketItemOut)
async def update_bucket_item(item_id: str, payload: BucketItemUpdate):
    oid = _parse_oid(item_id)
    db = get_db()

    existing = await db.bucket_list.find_one({"_id": oid})
    if not existing:
        raise HTTPException(status_code=404, detail="Bucket list item not found")
    if existing.get("status") == "completed":
        raise HTTPException(status_code=400, detail="Completed milestones cannot be edited")

    updates = payload.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    if "title" in updates:
        updates["title"] = updates["title"].strip()
    if "description" in updates:
        updates["description"] = updates["description"].strip()
    if "location" in updates and updates["location"] is not None:
        updates["location"] = updates["location"].strip()
    if "target_date" in updates:
        updates["target_date"] = updates["target_date"].isoformat()
    if "tags" in updates:
        updates["tags"] = [t.strip().lower() for t in updates["tags"] if t.strip()]
    if "subtasks" in updates:
        updates["subtasks"] = [
            s.model_dump() if hasattr(s, "model_dump") else s for s in updates["subtasks"]
        ]

    now = datetime.now(timezone.utc)
    updates["updated_at"] = now
    if updates.get("status") == "completed":
        updates["completed_at"] = now

    updated = await db.bucket_list.find_one_and_update(
        {"_id": oid}, {"$set": updates}, return_document=True
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Bucket list item not found")

    if updated.get("status") == "completed":
        await _record_completed_milestone_memory(db, updated)
    return _serialize_item(updated)


@router.post("/{item_id}/complete", response_model=BucketItemOut)
async def complete_bucket_item(item_id: str, payload: BucketItemComplete):
    oid = _parse_oid(item_id)
    db = get_db()
    now = datetime.now(timezone.utc)
    updates: dict[str, Any] = {
        "status": "completed",
        "completed_at": now,
        "updated_at": now,
    }
    if payload.completion_note is not None:
        updates["completion_note"] = payload.completion_note.strip()
    if payload.rating is not None:
        updates["rating"] = payload.rating

    updated = await db.bucket_list.find_one_and_update(
        {"_id": oid}, {"$set": updates}, return_document=True
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Bucket list item not found")

    await _record_completed_milestone_memory(db, updated)
    return _serialize_item(updated)


@router.delete("/{item_id}", status_code=204)
async def delete_bucket_item(item_id: str):
    oid = _parse_oid(item_id)
    db = get_db()
    res = await db.bucket_list.delete_one({"_id": oid})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Bucket list item not found")