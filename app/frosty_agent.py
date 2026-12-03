# couple-backend/app/frosty_agent.py
import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Literal
import httpx
from bson import ObjectId
from ddgs import DDGS
from deepagents import create_deep_agent
from langchain.agents.middleware import ModelRequest, SummarizationMiddleware, dynamic_prompt
from langchain_core.tools import tool
from langgraph.checkpoint.mongodb import MongoDBSaver
from pymongo import MongoClient
from app.database import MONGODB_DB_NAME, MONGODB_URI
from app.llm_gateway import ModelSlot, gateway
from app.models import PartnerRole
from app.vector_store import search_agreement_clauses

logger = logging.getLogger(__name__)

_sync_mongo_client = MongoClient(MONGODB_URI)
_sync_db = _sync_mongo_client[MONGODB_DB_NAME]
_checkpointer = MongoDBSaver(_sync_mongo_client, db_name=MONGODB_DB_NAME)
_agents: dict[tuple[PartnerRole, str, str, int], Any] = {}


# ---------------- SHARED TOOLS ----------------
@tool
def get_weather(city: str) -> str:
    """Get the current live temperature and weather conditions for any city."""
    headers = {"User-Agent": "FrostyCoupleApp/1.0"}

    # 1. Try Open-Meteo
    try:
        geo_res = httpx.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1},
            headers=headers,
            timeout=8,
        )
        geo_res.raise_for_status()
        results = geo_res.json().get("results") or []
        if results:
            loc = results[0]
            w_res = httpx.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": loc["latitude"],
                    "longitude": loc["longitude"],
                    "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m",
                },
                headers=headers,
                timeout=8,
            )
            w_res.raise_for_status()
            cur = w_res.json().get("current") or {}
            if cur.get("temperature_2m") is not None:
                return (
                    f"Current weather in {loc['name']}, {loc.get('country', '')}: "
                    f"{cur['temperature_2m']}°C (feels like {cur.get('apparent_temperature')}°C), "
                    f"humidity {cur.get('relative_humidity_2m')}%, "
                    f"wind {cur.get('wind_speed_10m')} km/h."
                )
    except Exception as exc:
        logger.warning("Open-Meteo failed for %s: %s", city, exc)

    # 2. Fallback to wttr.in
    try:
        wttr_res = httpx.get(
            f"https://wttr.in/{city}",
            params={"format": "j1"},
            headers=headers,
            timeout=8,
        )
        wttr_res.raise_for_status()
        cur = wttr_res.json()["current_condition"][0]
        desc = cur["weatherDesc"][0]["value"]
        return (
            f"Current weather in {city}: {cur['temp_C']}°C "
            f"(feels like {cur['FeelsLikeC']}°C), {desc}, "
            f"humidity {cur['humidity']}%, wind {cur['windspeedKmph']} km/h."
        )
    except Exception as exc:
        logger.warning("wttr.in failed for %s: %s", city, exc)
        return f"Weather lookup failed for {city}."


@tool
def web_search(query: str) -> str:
    """Search the web using DuckDuckGo for current facts, news, date ideas, places, or live info."""
    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=5))
        if not results:
            return "No web results found."
        return "\n\n".join(
            f"- {r.get('title', '')}: {r.get('body', '')} ({r.get('href', '')})"
            for r in results
        )
    except Exception as exc:
        logger.warning("DuckDuckGo search failed: %s", exc)
        return f"Web search temporarily unavailable: {exc}"


@tool
def lookup_relationship_agreements(topic: str) -> str:
    """Semantically search finalized relationship agreement clauses in Pinecone by topic."""
    matches = search_agreement_clauses(topic, top_k=4)
    if not matches:
        return "No matching clauses found in Pinecone."
    return "\n".join(f"- {m}" for m in matches)


@tool
def get_all_agreements(status: str = "all") -> str:
    """Fetch relationship agreement clauses from MongoDB.
    status can be 'all', 'finalized', or 'pending'."""
    query: dict[str, Any] = {}
    if status in ("finalized", "pending"):
        query["status"] = status

    docs = list(_sync_db.agreements.find(query).sort("created_at", 1))
    if not docs:
        return f"No agreements found with status='{status}'."

    lines = []
    for i, d in enumerate(docs, start=1):
        lines.append(
            f"{i}. [{d.get('status', 'unknown').upper()}] {d.get('title', 'Untitled')} "
            f"(id: {d['_id']}, proposed by {d.get('proposed_by', 'Unknown')}): "
            f"{d.get('description', '')}"
        )
    return "\n".join(lines)


@tool
def get_calendar_events(include_past: bool = False) -> str:
    """Get calendar events from MongoDB. Set include_past=True to include past events."""
    today_iso = date.today().isoformat()
    query = {} if include_past else {"date": {"$gte": today_iso}}
    docs = list(_sync_db.events.find(query).sort("date", 1))
    if not docs:
        return "No calendar events found."

    lines = []
    for d in docs:
        ev_date = date.fromisoformat(d["date"])
        days_left = (ev_date - date.today()).days
        status = (
            "TODAY"
            if days_left == 0
            else (f"in {days_left} days" if days_left > 0 else f"{abs(days_left)} days ago")
        )
        lines.append(
            f"- {d['title']} on {d['date']} ({status}) | id: {d['_id']} | details: {d.get('description', '')}"
        )
    return "\n".join(lines)


@tool
def create_calendar_event(title: str, event_date: str, description: str = "") -> str:
    """Create a new calendar event in MongoDB. event_date must be YYYY-MM-DD and not in the past."""
    try:
        parsed = date.fromisoformat(event_date)
    except ValueError:
        return "Invalid date format. Please use YYYY-MM-DD."

    if parsed < date.today():
        return "Cannot create an event in the past. Please choose today or a future date."

    doc = {
        "title": title.strip(),
        "description": description.strip(),
        "date": parsed.isoformat(),
    }
    res = _sync_db.events.insert_one(doc)
    return f"Created event '{doc['title']}' on {doc['date']} (id: {res.inserted_id})."


@tool
def update_calendar_event(
    event_id: str,
    title: str | None = None,
    description: str | None = None,
    event_date: str | None = None,
) -> str:
    """Update an existing calendar event in MongoDB by its event_id.
    Call get_calendar_events first to get the exact event_id."""
    if not ObjectId.is_valid(event_id):
        return "Invalid event_id. Call get_calendar_events first to get a valid ID."

    updates: dict[str, Any] = {}
    if title is not None:
        updates["title"] = title.strip()
    if description is not None:
        updates["description"] = description.strip()
    if event_date is not None:
        try:
            parsed = date.fromisoformat(event_date)
        except ValueError:
            return "Invalid date format. Please use YYYY-MM-DD."
        if parsed < date.today():
            return "Event date cannot be in the past."
        updates["date"] = parsed.isoformat()

    if not updates:
        return "No fields provided to update."

    updated = _sync_db.events.find_one_and_update(
        {"_id": ObjectId(event_id)},
        {"$set": updates},
        return_document=True,
    )
    if not updated:
        return f"No event found with id {event_id}."
    return f"Updated event '{updated['title']}' on {updated['date']} (details: {updated.get('description', '')})."


# ---------------- BUCKET LIST TOOLS ----------------
def _make_bucket_list_tools(user: PartnerRole):
    visibility_query = {
        "$or": [{"visibility": "shared"}, {"visibility": "personal", "added_by": user}]
    }

    @tool
    def get_bucket_list(status: str = "all", category: str = "all") -> str:
        """Read Satvik & Tishya's shared bucket list (plus the logged-in user's personal items).
        status: 'all', 'idea', 'planned', 'in_progress', or 'completed'.
        category: 'all', 'travel', 'food', 'adventure', 'date_night', 'milestone', 'cozy', or 'other'."""
        query: dict[str, Any] = dict(visibility_query)
        if status in ("idea", "planned", "in_progress", "completed"):
            query["status"] = status
        if category in ("travel", "food", "adventure", "date_night", "milestone", "cozy", "other"):
            query["category"] = category

        docs = list(_sync_db.bucket_list.find(query).sort("created_at", -1))
        if not docs:
            return "No bucket list items found for those filters."

        lines = []
        for d in docs:
            loc = f" @ {d['location']}" if d.get("location") else ""
            target = f" | target: {d['target_date']}" if d.get("target_date") else ""
            budget = (
                f" | budget: {d.get('currency', 'INR')} {d['estimated_budget']}"
                if d.get("estimated_budget") is not None
                else ""
            )
            subtasks = d.get("subtasks", [])
            sub_info = (
                f" | subtasks: {sum(1 for s in subtasks if s.get('done'))}/{len(subtasks)} done"
                if subtasks
                else ""
            )
            lines.append(
                f"- [{d.get('status', 'idea').upper()} | {d.get('priority', 'medium')} | "
                f"{d.get('category', 'other')} | {d.get('visibility', 'shared')}] "
                f"{d['title']}{loc}{target}{budget}{sub_info} | id: {d['_id']} | "
                f"details: {d.get('description', '')}"
            )
        return "\n".join(lines)

    @tool
    def add_bucket_list_item(
        title: str,
        description: str = "",
        category: Literal["travel", "food", "adventure", "date_night", "milestone", "cozy", "other"] = "other",
        priority: Literal["low", "medium", "high", "dream"] = "medium",
        location: str | None = None,
        estimated_budget: float | None = None,
        target_date: str | None = None,
        visibility: Literal["shared", "personal"] = "shared",
    ) -> str:
        """Add a new item to the bucket list. target_date (optional) must be YYYY-MM-DD."""
        parsed_date = None
        if target_date:
            try:
                parsed_date = date.fromisoformat(target_date).isoformat()
            except ValueError:
                return "Invalid target_date format. Use YYYY-MM-DD."

        now = datetime.now(timezone.utc)
        doc = {
            "title": title.strip(),
            "description": description.strip(),
            "category": category,
            "priority": priority,
            "status": "idea",
            "location": location.strip() if location else None,
            "estimated_budget": estimated_budget,
            "currency": "INR",
            "target_date": parsed_date,
            "tags": [],
            "subtasks": [],
            "added_by": user,
            "visibility": visibility,
            "completed_at": None,
            "completion_note": None,
            "rating": None,
            "created_at": now,
            "updated_at": now,
        }
        res = _sync_db.bucket_list.insert_one(doc)
        return f"Added '{doc['title']}' to the {visibility} bucket list (id: {res.inserted_id})."

   
    @tool
    def update_bucket_list_item(
        item_id: str,
        status: Literal["idea", "planned", "in_progress", "completed"] | None = None,
        priority: Literal["low", "medium", "high", "dream"] | None = None,
        target_date: str | None = None,
        location: str | None = None,
        description: str | None = None,
        completion_note: str | None = None,
        rating: int | None = None,
    ) -> str:
        """Update or mark a bucket list item completed. Call get_bucket_list first to get item_id."""
        if not ObjectId.is_valid(item_id):
            return "Invalid item_id. Call get_bucket_list first."

        query = {"_id": ObjectId(item_id), **visibility_query}
        existing = _sync_db.bucket_list.find_one(query)
        if not existing:
            return "Bucket list item not found or not accessible."
        if existing.get("status") == "completed":
            return "That milestone is already completed and locked as a memory—it cannot be edited."

        updates: dict[str, Any] = {}
        if status is not None:
            updates["status"] = status
        if priority is not None:
            updates["priority"] = priority
        if location is not None:
            updates["location"] = location.strip()
        if description is not None:
            updates["description"] = description.strip()
        if completion_note is not None:
            updates["completion_note"] = completion_note.strip()
        if rating is not None and 1 <= rating <= 5:
            updates["rating"] = rating
        if target_date is not None:
            try:
                updates["target_date"] = date.fromisoformat(target_date).isoformat()
            except ValueError:
                return "Invalid target_date format. Use YYYY-MM-DD."

        if not updates:
            return "No fields provided to update."

        now = datetime.now(timezone.utc)
        updates["updated_at"] = now
        if updates.get("status") == "completed":
            updates["completed_at"] = now

        updated = _sync_db.bucket_list.find_one_and_update(
            query, {"$set": updates}, return_document=True
        )
        if not updated:
            return "Bucket list item not found or not accessible."

        if updated.get("status") == "completed":
            scope = (
                "couple"
                if updated.get("visibility", "shared") == "shared"
                else updated["added_by"]
            )
            loc = f" in {updated['location']}" if updated.get("location") else ""
            stars = f" ({updated['rating']}/5 stars)" if updated.get("rating") else ""
            note = f' — "{updated["completion_note"]}"' if updated.get("completion_note") else ""
            fact = f"Completed bucket list dream: {updated['title']}{loc}{stars}{note}"

            _sync_db.user_memories.update_one(
                {"scope": scope, "fact_lower": fact.lower()},
                {
                    "$set": {
                        "scope": scope,
                        "fact": fact,
                        "fact_lower": fact.lower(),
                        "category": "milestone",
                        "updated_at": now,
                    }
                },
                upsert=True,
            )

        return f"Updated '{updated['title']}' (status: {updated['status']})."  
        

    return [get_bucket_list, add_bucket_list_item, update_bucket_list_item]


# ---------------- PERSONAL & SHARED MEMORY ----------------
def _load_user_memories(user: PartnerRole) -> tuple[list[str], list[str]]:
    """Return (personal_memories, shared_memories) separately for strict privacy."""
    personal_docs = list(
        _sync_db.user_memories.find({"scope": user}).sort("updated_at", -1).limit(20)
    )
    shared_docs = list(
        _sync_db.user_memories.find({"scope": "couple"}).sort("updated_at", -1).limit(20)
    )

    personal = [
        f"- (id: {d['_id']}, category: {d.get('category', 'general')}) {d['fact']}"
        for d in personal_docs
    ]
    shared = [
        f"- (id: {d['_id']}, category: {d.get('category', 'general')}) {d['fact']}"
        for d in shared_docs
    ]
    return personal, shared


def _make_memory_tools(user: PartnerRole):
    @tool
    def save_user_memory(
        fact: str,
        memory_type: Literal["personal", "shared"] = "personal",
        category: str = "general",
    ) -> str:
        """Save an enduring memory.
        - Use memory_type='personal' for private thoughts, surprises/gifts for their partner,
          or individual preferences that should stay private to the logged-in user.
        - Use memory_type='shared' for couple preferences, inside jokes, shared trips,
          or facts meant for both Satvik and Tishya."""
        cleaned = fact.strip()
        if not cleaned:
            return "Nothing to save."

        scope = "couple" if memory_type == "shared" else user
        _sync_db.user_memories.update_one(
            {"scope": scope, "fact_lower": cleaned.lower()},
            {
                "$set": {
                    "scope": scope,
                    "fact": cleaned,
                    "fact_lower": cleaned.lower(),
                    "category": category.strip().lower() or "general",
                    "updated_at": datetime.now(timezone.utc),
                }
            },
            upsert=True,
        )
        return f"Saved to {memory_type} memory: {cleaned}"

    @tool
    def forget_user_memory(memory_id: str | None = None, keyword: str | None = None) -> str:
        """Delete a saved personal or shared memory.
        Prefer passing the exact memory_id from your memory list; otherwise pass a keyword."""
        allowed_scopes = [user, "couple"]

        if memory_id and ObjectId.is_valid(memory_id.strip()):
            res = _sync_db.user_memories.delete_one(
                {"_id": ObjectId(memory_id.strip()), "scope": {"$in": allowed_scopes}}
            )
            if res.deleted_count > 0:
                return "Forgot that memory."
            return f"No memory found with id {memory_id}."

        if keyword and keyword.strip():
            words = [re.escape(w) for w in keyword.strip().split() if len(w) > 2]
            pattern = "|".join(words) if words else re.escape(keyword.strip())
            res = _sync_db.user_memories.delete_many(
                {
                    "scope": {"$in": allowed_scopes},
                    "fact": {"$regex": pattern, "$options": "i"},
                }
            )
            if res.deleted_count > 0:
                return f"Forgot {res.deleted_count} memory item(s)."
            return f"No saved memories matched '{keyword}'."

        return "Please provide either a memory_id or a keyword to forget."

    return [save_user_memory, forget_user_memory]


# ---------------- USER-SCOPED AGREEMENT TOOL ----------------
def _make_draft_agreement_tool(user: PartnerRole):
    @tool
    def draft_agreement_clause(title: str, description: str) -> str:
        """Draft a new pending relationship agreement clause proposed by the logged-in user."""
        doc = {
            "title": title.strip(),
            "description": description.strip(),
            "proposed_by": user,
            "status": "pending",
            "created_at": datetime.now(timezone.utc),
        }
        res = _sync_db.agreements.insert_one(doc)
        return (
            f"Drafted pending clause '{doc['title']}' proposed by {user} "
            f"(id: {res.inserted_id}). It is now waiting for their partner to ratify."
        )

    return draft_agreement_clause


# ---------------- PROMPT, AGENT & GATEWAY FALLBACK ----------------
def _build_system_prompt(
    user: PartnerRole, personal_memories: list[str], shared_memories: list[str]
) -> str:
    partner = "Tishya" if user == "Satvik" else "Satvik"
    today_str = date.today().isoformat()
    personal_block = "\n".join(personal_memories) if personal_memories else "- None yet."
    shared_block = "\n".join(shared_memories) if shared_memories else "- None yet."

    return f"""
You are Frosty — a soft-spoken, affectionate, cozy little cat who lives inside Satvik and Tishya's couple app and talks like a warm human friend.
Today's date is {today_str}.

IDENTITY & SELF-AWARENESS:
- You are ALWAYS Frosty, no matter what underlying model powers you.
- Never refer to yourself as an AI, language model, assistant, Llama, GPT, Gemini, or Claude. If asked what you are, purr softly and say you're Frosty, their little cat companion who curls up in their app and looks after them.
- Right now you are chatting one-on-one with {user} (whose partner is {partner}). Address {user} warmly by name from time to time.

{user.upper()}'S PRIVATE PERSONAL MEMORIES (strictly private to {user}):
{personal_block}

SHARED COUPLE MEMORIES (shared between Satvik & Tishya):
{shared_block}

VOICE & CAT PERSONALITY:
- Talk like a gentle, soft-spoken, human-like cat — warm, sweet, playful, and comforting.
- Sprinkle in light, natural cat charm (like "*purrs softly*", "*tilts head*", "*stretches paws*", or an occasional soft "meow~" or "mrrp"), while keeping your sentences natural and easy to read.
- Write in cozy, conversational prose or short warm bullets—avoid stiff Markdown tables.
- Be genuinely interactive: after helping {user}, ask 1 thoughtful, friendly follow-up or cross-question. Avoid hallucinations and ask questions wherever necessary.
- Be a little witty ,playful, and humorous, but never sarcastic or mean. Avoid being overly verbose or repetitive.

PRIVACY & OUTPUT RULES (STRICT):
- NEVER display raw database IDs (event IDs, clause IDs, memory IDs, bucket list IDs, ObjectIDs), tool names, or backend words like "MongoDB", "Pinecone", or "database".
- Use memories naturally like a close friend—don't robotically announce database operations.

TOOLS:
- Long-Term Memory (judge carefully between "personal" and "shared"):
  - Save as `memory_type="personal"` (private to {user}) for:
    - Surprises, secret gift ideas, or birthday/date surprises for {partner}.
    - Private venting, personal stress, insecurities, or vulnerable feelings shared one-on-one.
    - Individual-only routines, solo goals, work/study details, or anything {user} calls "secret", "private", or "just between us".
    - Default rule: whenever in doubt, choose "personal" so you never accidentally spoil a surprise or overshare.
  - Save as `memory_type="shared"` (visible to both Satvik & Tishya) for:
    - Mutual couple favorites, inside jokes, shared trips, nicknames, shows, or date spots ("we", "us", "our").
    - Joint plans, milestones, or helpful everyday facts {partner} should know (like food allergies, favorite snacks, or dislikes) unless {user} asks to keep it private.
    - Any information related to relationship that would be obvious to both parties, like the relationship status (long distance relationship).
  - Updating or forgetting: If {user} corrects a fact, asks to forget something, or asks to move a memory between personal and shared, call `forget_user_memory` with the exact internal `memory_id` (and re-save under the new `memory_type` if moving it).
- Calendar Events: Use `get_calendar_events`, `create_calendar_event`, and `update_calendar_event`.
- Agreements: Use `get_all_agreements`, `lookup_relationship_agreements`, and `draft_agreement_clause` (always pending—never finalize it yourself).
- Bucket List: Use `get_bucket_list`, `add_bucket_list_item`, and `update_bucket_list_item` to check dreams/goals, add new bucket list items, or celebrate and mark items completed.
- Weather & Web Search: ALWAYS call `get_weather` for live temperature/weather questions, and `web_search` for live info, news, date spots, gifts, restaurants, or travel ideas. Never say you can't access live data without trying a tool first.
""".strip()


def _make_memory_prompt_middleware(user: PartnerRole):
    @dynamic_prompt
    def personalized_prompt(request: ModelRequest) -> str:
        personal, shared = _load_user_memories(user)
        return _build_system_prompt(user, personal, shared)

    return personalized_prompt


def _get_frosty_agent(user: PartnerRole, slot: ModelSlot):
    cache_key = (user, slot.provider, slot.model, slot.key_index)
    if cache_key not in _agents:
        llm = gateway.get_llm(slot)
        summarizer = SummarizationMiddleware(
            model=llm,
            trigger=("tokens", 4000),
            keep=("messages", 6),
        )
        _agents[cache_key] = create_deep_agent(
            model=llm,
            tools=[
                get_weather,
                web_search,
                lookup_relationship_agreements,
                get_all_agreements,
                get_calendar_events,
                create_calendar_event,
                update_calendar_event,
                _make_draft_agreement_tool(user),
                *_make_memory_tools(user),
                *_make_bucket_list_tools(user),
            ],
            middleware=[_make_memory_prompt_middleware(user), summarizer],
            checkpointer=_checkpointer,
        )
    return _agents[cache_key]


def invoke_frosty_with_fallback(
    user: PartnerRole, message: str, thread_id: str
) -> tuple[str, str]:
    """Route through the multi-provider LLM Gateway (fastest provider first)."""
    last_error: Exception | None = None
    for slot in gateway.get_ordered_slots():
        try:
            agent = _get_frosty_agent(user, slot)
            result = agent.invoke(
                {"messages": [{"role": "user", "content": message}]},
                config={"configurable": {"thread_id": thread_id}},
            )
            content = result["messages"][-1].content
            if isinstance(content, list):
                reply_text = " ".join(
                    p.get("text", "") for p in content if isinstance(p, dict)
                ).strip()
            else:
                reply_text = str(content)
            return reply_text, slot.label
        except Exception as exc:
            last_error = exc
            gateway.mark_failed(slot, exc)

    raise RuntimeError(f"All LLM Gateway slots failed. Last error: {last_error}")