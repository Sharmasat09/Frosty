# couple-backend/app/routers/events.py
from datetime import date
from bson import ObjectId
from fastapi import APIRouter, HTTPException, Query
from app.database import get_db
from app.models import EventCreate, EventOut, EventUpdate

router = APIRouter(prefix="/api/events", tags=["Events"])


def _serialize_event(doc: dict) -> EventOut:
    event_date = date.fromisoformat(doc["date"])
    days_left = (event_date - date.today()).days
    return EventOut(
        id=str(doc["_id"]),
        title=doc["title"],
        description=doc.get("description", ""),
        date=event_date,
        days_left=days_left,
        is_today=(days_left == 0),
    )


def _parse_oid(event_id: str) -> ObjectId:
    if not ObjectId.is_valid(event_id):
        raise HTTPException(status_code=400, detail="Invalid event ID")
    return ObjectId(event_id)


@router.get("", response_model=list[EventOut])
async def list_events(
    include_past: bool = False,
    on_date: date | None = Query(default=None, description="Filter by YYYY-MM-DD"),
):
    db = get_db()
    query: dict = {}
    if on_date:
        query["date"] = on_date.isoformat()
    elif not include_past:
        query["date"] = {"$gte": date.today().isoformat()}

    cursor = db.events.find(query).sort("date", 1)
    return [_serialize_event(doc) async for doc in cursor]


@router.post("", response_model=EventOut, status_code=201)
async def create_event(payload: EventCreate):
    if payload.date < date.today():
        raise HTTPException(status_code=400, detail="Event date cannot be in the past")

    db = get_db()
    doc = {
        "title": payload.title.strip(),
        "description": payload.description.strip(),
        "date": payload.date.isoformat(),
    }
    res = await db.events.insert_one(doc)
    doc["_id"] = res.inserted_id
    return _serialize_event(doc)


@router.patch("/{event_id}", response_model=EventOut)
async def update_event(event_id: str, payload: EventUpdate):
    oid = _parse_oid(event_id)
    updates = payload.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    if "date" in updates:
        updates["date"] = updates["date"].isoformat()

    db = get_db()
    updated = await db.events.find_one_and_update(
        {"_id": oid}, {"$set": updates}, return_document=True
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Event not found")
    return _serialize_event(updated)


@router.delete("/past")
async def cleanup_past_events():
    db = get_db()
    res = await db.events.delete_many({"date": {"$lt": date.today().isoformat()}})
    return {"deleted_count": res.deleted_count}


@router.delete("/{event_id}", status_code=204)
async def delete_event(event_id: str):
    oid = _parse_oid(event_id)
    db = get_db()
    res = await db.events.delete_one({"_id": oid})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Event not found")