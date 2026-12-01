# app/database.py
import os
from dotenv import load_dotenv
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

# Loads .env locally if present; uses real env vars in production
load_dotenv()

MONGODB_URI = os.getenv("MONGODB_URI")
MONGODB_DB_NAME = os.getenv("MONGODB_DB_NAME", "couple_app")

client: AsyncMongoClient | None = None
db: AsyncDatabase | None = None


async def connect_db() -> None:
    global client, db
    if not MONGODB_URI:
        raise RuntimeError("MONGODB_URI environment variable is not set.")
    client = AsyncMongoClient(MONGODB_URI)
    db = client[MONGODB_DB_NAME]
    await client.admin.command("ping")


async def close_db() -> None:
    if client is not None:
        await client.close()


def get_db() -> AsyncDatabase:
    if db is None:
        raise RuntimeError("Database is not initialized.")
    return db