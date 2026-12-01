# couple-backend/app/main.py
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.database import close_db, connect_db
from app.routers import agreements, events, frosty
from app.routers import agreements, bucket_list, events, frosty

@asynccontextmanager
async def lifespan(app: FastAPI):
    await connect_db()
    yield
    await close_db()


app = FastAPI(title="Couple App API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(events.router)
app.include_router(agreements.router)
app.include_router(frosty.router)
app.include_router(bucket_list.router)

@app.get("/health")
async def health():
    return {"status": "ok"}