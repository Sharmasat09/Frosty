# couple-backend/app/routers/frosty.py
import asyncio
from bson import ObjectId
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from app.database import get_db
from app.frosty_agent import invoke_frosty_with_fallback
from app.llm_gateway import gateway
from app.models import PartnerRole

router = APIRouter(prefix="/api/frosty", tags=["Frosty"])


class FrostyChatRequest(BaseModel):
    user: PartnerRole
    message: str = Field(..., min_length=1, max_length=2000)
    session_id: str = Field(default="default", min_length=1, max_length=64)


class FrostyChatResponse(BaseModel):
    reply: str
    thread_id: str
    model_used: str


@router.post("/chat", response_model=FrostyChatResponse)
async def chat_with_frosty(payload: FrostyChatRequest):
    thread_id = f"{payload.user.lower()}-{payload.session_id}"
    try:
        reply_text, model_used = await asyncio.to_thread(
            invoke_frosty_with_fallback,
            payload.user,
            payload.message,
            thread_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Frosty error: {exc}")

    return FrostyChatResponse(
        reply=reply_text,
        thread_id=thread_id,
        model_used=model_used,
    )


@router.get("/gateway")
async def gateway_status():
    return {"slots": gateway.status()}


@router.get("/memories/{user}")
async def list_user_memories(user: PartnerRole):
    db = get_db()
    personal_cursor = db.user_memories.find({"scope": user}).sort("updated_at", -1)
    shared_cursor = db.user_memories.find({"scope": "couple"}).sort("updated_at", -1)

    return {
        "personal": [
            {"id": str(d["_id"]), "category": d.get("category", "general"), "fact": d["fact"]}
            async for d in personal_cursor
        ],
        "shared": [
            {"id": str(d["_id"]), "category": d.get("category", "general"), "fact": d["fact"]}
            async for d in shared_cursor
        ],
    }


@router.delete("/memories/{memory_id}", status_code=204)
async def delete_user_memory(memory_id: str):
    if not ObjectId.is_valid(memory_id):
        raise HTTPException(status_code=400, detail="Invalid memory ID")
    db = get_db()
    res = await db.user_memories.delete_one({"_id": ObjectId(memory_id)})
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Memory not found")