# couple-backend/tests/test_api.py
from datetime import date, timedelta
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from app import database, frosty_agent
from app.main import app


@pytest.fixture(scope="module")
def client():
    # Point both async API routes and Frosty's sync tools to the isolated test DB
    database.MONGODB_DB_NAME = "couple_app_test"
    frosty_agent._sync_db = frosty_agent._sync_mongo_client["couple_app_test"]
    frosty_agent._agents.clear()
    with TestClient(app) as c:
        yield c


# ---------------- HEALTH ----------------
def test_health(client: TestClient):
    res = client.get("/health")
    assert res.status_code == 200, res.text
    assert res.json() == {"status": "ok"}


# ---------------- EVENTS (Screen 1) ----------------
def test_events_full_lifecycle(client: TestClient):
    today = date.today()
    future_date = today + timedelta(days=5)
    past_date = today - timedelta(days=1)

    res = client.post(
        "/api/events",
        json={"title": "Old Event", "description": "", "date": past_date.isoformat()},
    )
    assert res.status_code == 400

    res_today = client.post(
        "/api/events",
        json={
            "title": "Movie Night",
            "description": "Popcorn ready",
            "date": today.isoformat(),
        },
    )
    assert res_today.status_code == 201
    today_event = res_today.json()
    assert today_event["is_today"] is True
    assert today_event["days_left"] == 0

    res_future = client.post(
        "/api/events",
        json={
            "title": "Goa Trip",
            "description": "Beach weekend",
            "date": future_date.isoformat(),
        },
    )
    assert res_future.status_code == 201
    future_event = res_future.json()
    assert future_event["is_today"] is False
    assert future_event["days_left"] == 5

    res_list = client.get("/api/events")
    assert res_list.status_code == 200
    ids = [e["id"] for e in res_list.json()]
    assert today_event["id"] in ids
    assert future_event["id"] in ids
    assert ids.index(today_event["id"]) < ids.index(future_event["id"])

    res_filtered = client.get("/api/events", params={"on_date": future_date.isoformat()})
    assert res_filtered.status_code == 200
    assert any(e["id"] == future_event["id"] for e in res_filtered.json())
    assert all(e["date"] == future_date.isoformat() for e in res_filtered.json())

    res_patch = client.patch(
        f"/api/events/{future_event['id']}",
        json={"title": "Goa Trip (Updated)"},
    )
    assert res_patch.status_code == 200
    assert res_patch.json()["title"] == "Goa Trip (Updated)"

    res_cleanup = client.delete("/api/events/past")
    assert res_cleanup.status_code == 200
    assert "deleted_count" in res_cleanup.json()

    for eid in (today_event["id"], future_event["id"]):
        assert client.delete(f"/api/events/{eid}").status_code == 204
    assert client.delete(f"/api/events/{future_event['id']}").status_code == 404


# ---------------- AGREEMENTS + PINECONE SYNC (Screen 3) ----------------
def test_agreements_ratification_and_pinecone_sync(client: TestClient):
    res_create = client.post(
        "/api/agreements/pending",
        json={
            "title": "No Spoilers Rule",
            "description": "Never watch the next episode of our show alone.",
            "proposed_by": "Satvik",
        },
    )
    assert res_create.status_code == 201
    clause = res_create.json()
    assert clause["status"] == "pending"

    res_pending = client.get("/api/agreements/pending")
    assert res_pending.status_code == 200
    assert any(c["id"] == clause["id"] for c in res_pending.json())

    res_self = client.post(
        f"/api/agreements/pending/{clause['id']}/approve",
        json={"approved_by": "Satvik"},
    )
    assert res_self.status_code == 403

    res_approve = client.post(
        f"/api/agreements/pending/{clause['id']}/approve",
        json={"approved_by": "Tishya"},
    )
    assert res_approve.status_code == 200
    approved = res_approve.json()
    assert approved["status"] == "finalized"
    assert approved["approved_by"] == "Tishya"

    res_final = client.get("/api/agreements/finalized")
    assert res_final.status_code == 200
    assert any(c["id"] == clause["id"] for c in res_final.json())

    res_sync = client.post("/api/agreements/sync-pinecone")
    assert res_sync.status_code == 200
    assert res_sync.json()["synced_count"] >= 1


def test_agreements_reject_pending_clause(client: TestClient):
    res_create = client.post(
        "/api/agreements/pending",
        json={
            "title": "Pineapple on Pizza",
            "description": "Always allowed.",
            "proposed_by": "Tishya",
        },
    )
    assert res_create.status_code == 201
    clause_id = res_create.json()["id"]

    assert client.delete(f"/api/agreements/pending/{clause_id}").status_code == 204
    assert client.delete(f"/api/agreements/pending/{clause_id}").status_code == 404


# ---------------- BUCKET LIST (Screen 4) ----------------
def test_bucket_list_full_lifecycle(client: TestClient):
    target = (date.today() + timedelta(days=90)).isoformat()

    # 1. Create a shared dream item
    res_shared = client.post(
        "/api/bucket-list",
        json={
            "title": "Watch Northern Lights",
            "description": "Cozy cabin under the aurora",
            "category": "travel",
            "priority": "dream",
            "location": "Iceland",
            "estimated_budget": 250000,
            "target_date": target,
            "tags": ["winter", "bucket"],
            "subtasks": [
                {"title": "Apply for visa", "done": False},
                {"title": "Book glass igloo", "done": False},
            ],
            "added_by": "Satvik",
            "visibility": "shared",
        },
    )
    assert res_shared.status_code == 201
    shared_item = res_shared.json()
    assert shared_item["status"] == "idea"

    # 2. Create a personal (private) surprise item for Satvik
    res_personal = client.post(
        "/api/bucket-list",
        json={
            "title": "Plan Secret Rooftop Surprise",
            "category": "date_night",
            "priority": "high",
            "added_by": "Satvik",
            "visibility": "personal",
        },
    )
    assert res_personal.status_code == 201
    personal_item = res_personal.json()

    # 3. Verify visibility isolation: Satvik sees both, Tishya only sees shared
    satvik_ids = [i["id"] for i in client.get("/api/bucket-list", params={"user": "Satvik"}).json()]
    tishya_ids = [i["id"] for i in client.get("/api/bucket-list", params={"user": "Tishya"}).json()]
    assert shared_item["id"] in satvik_ids
    assert personal_item["id"] in satvik_ids
    assert shared_item["id"] in tishya_ids
    assert personal_item["id"] not in tishya_ids

    # 4. Filter by category & priority
    filtered = client.get(
        "/api/bucket-list",
        params={"user": "Satvik", "category": "travel", "priority": "dream"},
    ).json()
    assert any(i["id"] == shared_item["id"] for i in filtered)

    # 5. Update status & subtask progress via PATCH
    res_patch = client.patch(
        f"/api/bucket-list/{shared_item['id']}",
        json={
            "status": "planned",
            "subtasks": [
                {"title": "Apply for visa", "done": True},
                {"title": "Book glass igloo", "done": False},
            ],
        },
    )
    assert res_patch.status_code == 200
    assert res_patch.json()["status"] == "planned"
    assert res_patch.json()["subtasks"][0]["done"] is True

    # 6. Complete item with reflection & 5-star rating
    res_complete = client.post(
        f"/api/bucket-list/{shared_item['id']}/complete",
        json={"completion_note": "Best night ever!", "rating": 5},
    )
    assert res_complete.status_code == 200
    completed = res_complete.json()
    assert completed["status"] == "completed"
    assert completed["rating"] == 5
    assert completed["completed_at"] is not None

    # 7. Check stats endpoint
    stats = client.get("/api/bucket-list/stats", params={"user": "Satvik"}).json()
    assert stats["total"] >= 2
    assert stats["by_status"]["completed"] >= 1

    # 8. Delete both items & confirm 404 on repeat
    for item_id in (shared_item["id"], personal_item["id"]):
        assert client.delete(f"/api/bucket-list/{item_id}").status_code == 204
    assert client.delete(f"/api/bucket-list/{shared_item['id']}").status_code == 404


# ---------------- FROSTY AGENT (Screen 2) ----------------
def test_frosty_validation(client: TestClient):
    res = client.post(
        "/api/frosty/chat",
        json={"user": "Stranger", "message": "Hi Frosty"},
    )
    assert res.status_code == 422


def test_frosty_session_memory_and_persona(client: TestClient):
    session_id = f"pytest-{uuid4().hex[:8]}"

    res1 = client.post(
        "/api/frosty/chat",
        json={
            "user": "Satvik",
            "message": "Hey Frosty! Who are you? Also remember my favorite midnight snack is Maggi.",
            "session_id": session_id,
        },
    )
    assert res1.status_code == 200
    data1 = res1.json()
    assert data1["thread_id"] == f"satvik-{session_id}"
    assert "frosty" in data1["reply"].lower()

    res2 = client.post(
        "/api/frosty/chat",
        json={
            "user": "Satvik",
            "message": "What did I just tell you my favorite midnight snack is?",
            "session_id": session_id,
        },
    )
    assert res2.status_code == 200
    assert "maggi" in res2.json()["reply"].lower()


def test_frosty_personal_vs_shared_memory_isolation(client: TestClient):
    session_id = f"pytest-mem-{uuid4().hex[:8]}"

    res = client.post(
        "/api/frosty/chat",
        json={
            "user": "Satvik",
            "message": "Keep this strictly private in my personal memory: I am secretly planning a silver bracelet gift for Tishya.",
            "session_id": session_id,
        },
    )
    assert res.status_code == 200

    satvik_mem = client.get("/api/frosty/memories/Satvik").json()
    tishya_mem = client.get("/api/frosty/memories/Tishya").json()

    saved = next((m for m in satvik_mem["personal"] if "bracelet" in m["fact"].lower()), None)
    assert saved is not None
    assert not any("bracelet" in m["fact"].lower() for m in tishya_mem["personal"])
    assert not any("bracelet" in m["fact"].lower() for m in tishya_mem["shared"])

    # Clean up test memory
    assert client.delete(f"/api/frosty/memories/{saved['id']}").status_code == 204


def test_frosty_agreement_context_and_web_search(client: TestClient):
    session_id = f"pytest-tools-{uuid4().hex[:8]}"

    res_clause = client.post(
        "/api/frosty/chat",
        json={
            "user": "Tishya",
            "message": "Can you check our relationship agreement about spoilers?",
            "session_id": session_id,
        },
    )
    assert res_clause.status_code == 200
    assert len(res_clause.json()["reply"]) > 0

    res_web = client.post(
        "/api/frosty/chat",
        json={
            "user": "Tishya",
            "message": "Search the web for one cozy cafe in Bengaluru for a date.",
            "session_id": session_id,
        },
    )
    assert res_web.status_code == 200
    assert len(res_web.json()["reply"]) > 0


def test_frosty_calendar_tools(client: TestClient):
    session_id = f"pytest-cal-{uuid4().hex[:8]}"
    target_date = (date.today() + timedelta(days=10)).isoformat()

    res_create = client.post(
        "/api/frosty/chat",
        json={
            "user": "Satvik",
            "message": f"Please add a calendar event titled 'Frosty Sushi Night' on {target_date} with details 'Try the new place'.",
            "session_id": session_id,
        },
    )
    assert res_create.status_code == 200

    events = client.get("/api/events", params={"on_date": target_date}).json()
    created = next((e for e in events if "sushi" in e["title"].lower()), None)
    assert created is not None

    res_update = client.post(
        "/api/frosty/chat",
        json={
            "user": "Satvik",
            "message": "Please update our 'Frosty Sushi Night' event title to 'Frosty Ramen Night'.",
            "session_id": session_id,
        },
    )
    assert res_update.status_code == 200

    updated_events = client.get("/api/events", params={"on_date": target_date}).json()
    updated = next((e for e in updated_events if e["id"] == created["id"]), None)
    assert updated is not None
    assert "ramen" in updated["title"].lower()

    assert client.delete(f"/api/events/{created['id']}").status_code == 204


def test_frosty_agreement_tools(client: TestClient):
    session_id = f"pytest-agr-{uuid4().hex[:8]}"

    res_draft = client.post(
        "/api/frosty/chat",
        json={
            "user": "Tishya",
            "message": "Draft a new relationship agreement clause titled 'Sunday Pancakes' with description 'Satvik makes pancakes every Sunday morning.'",
            "session_id": session_id,
        },
    )
    assert res_draft.status_code == 200

    pending = client.get("/api/agreements/pending").json()
    drafted = next((c for c in pending if "pancakes" in c["title"].lower()), None)
    assert drafted is not None
    assert drafted["proposed_by"] == "Tishya"
    assert drafted["status"] == "pending"

    res_list = client.post(
        "/api/frosty/chat",
        json={
            "user": "Tishya",
            "message": "List all our pending agreements.",
            "session_id": session_id,
        },
    )
    assert res_list.status_code == 200
    assert "pancake" in res_list.json()["reply"].lower()

    assert client.delete(f"/api/agreements/pending/{drafted['id']}").status_code == 204


def test_frosty_bucket_list_tools(client: TestClient):
    session_id = f"pytest-bucket-{uuid4().hex[:8]}"

    # 1. Ask Frosty to add a bucket list item as Tishya
    res_add = client.post(
        "/api/frosty/chat",
        json={
            "user": "Tishya",
            "message": "Add 'Pottery Date in Indiranagar' to our shared bucket list under date_night in Bengaluru.",
            "session_id": session_id,
        },
    )
    assert res_add.status_code == 200

    items = client.get("/api/bucket-list", params={"user": "Tishya"}).json()
    created = next((i for i in items if "pottery" in i["title"].lower()), None)
    assert created is not None
    assert created["visibility"] == "shared"

    # 2. Ask Frosty to mark it completed with a 5-star rating
    res_done = client.post(
        "/api/frosty/chat",
        json={
            "user": "Tishya",
            "message": "We just did our Pottery Date in Indiranagar! Mark it completed with a 5 star rating and note 'So messy and fun!'",
            "session_id": session_id,
        },
    )
    assert res_done.status_code == 200

    refreshed = client.get(f"/api/bucket-list/{created['id']}").json()
    assert refreshed["status"] == "completed"
    assert refreshed["rating"] == 5

    # Clean up
    assert client.delete(f"/api/bucket-list/{created['id']}").status_code == 204