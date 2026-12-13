"""ZEVIX Creator Mini App API.

The Telegram Bot remains authoritative for campaigns, entries and votes.
This app validates Telegram WebApp initData silently and exposes read-only
user-facing data plus a protected idempotent Bot event-ingestion endpoint.
There is deliberately no endpoint that accepts or records votes.
"""
from __future__ import annotations
import hashlib
import hmac
import json
import os
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qsl

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

DATA_DIR = Path(os.getenv("CREATOR_DATA_DIR", "/srv/zevix/data"))
DB_PATH = Path(os.getenv("CREATOR_DB_PATH", str(DATA_DIR / "creator.sqlite3")))
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BOT_USERNAME = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
OWNER_IDS = {int(x.strip()) for x in os.getenv("OWNER_IDS", "").split(",") if x.strip().isdigit()}
INGEST_KEY = os.getenv("CREATOR_EVENT_INGEST_KEY", "").strip()
STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="ZEVIX Creator", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=20)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def initialize_db() -> None:
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
          telegram_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
          last_name TEXT, first_seen REAL NOT NULL, last_seen REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS campaigns (
          giveaway_id TEXT PRIMARY KEY, host_id INTEGER NOT NULL,
          host_username TEXT, host_name TEXT, title TEXT NOT NULL,
          description TEXT, prize TEXT, channel_id INTEGER,
          channel_title TEXT, channel_username TEXT, multi_vote_enabled INTEGER NOT NULL DEFAULT 1,
          start_time REAL, end_time REAL, state TEXT NOT NULL DEFAULT 'ACTIVE',
          max_winners INTEGER NOT NULL DEFAULT 1, discoverable INTEGER NOT NULL DEFAULT 0,
          updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS participants (
          participant_id TEXT PRIMARY KEY, giveaway_id TEXT NOT NULL,
          telegram_id INTEGER NOT NULL, username TEXT, display_name TEXT NOT NULL,
          status TEXT NOT NULL, votes INTEGER NOT NULL DEFAULT 0,
          updated_at REAL NOT NULL,
          FOREIGN KEY(giveaway_id) REFERENCES campaigns(giveaway_id)
        );
        CREATE INDEX IF NOT EXISTS idx_participants_user ON participants(telegram_id, updated_at);
        CREATE INDEX IF NOT EXISTS idx_participants_giveaway ON participants(giveaway_id, status);
        CREATE TABLE IF NOT EXISTS vote_events (
          vote_id TEXT PRIMARY KEY, giveaway_id TEXT NOT NULL,
          participant_id TEXT NOT NULL, voter_id INTEGER NOT NULL,
          created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS channels (
          channel_record_id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL,
          chat_id INTEGER NOT NULL, title TEXT, username TEXT,
          action TEXT NOT NULL DEFAULT 'connected', updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS event_receipts (
          event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL,
          received_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS support_requests (
          request_id INTEGER PRIMARY KEY AUTOINCREMENT,
          telegram_id INTEGER NOT NULL, category TEXT NOT NULL,
          message TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
          created_at REAL NOT NULL
        );
        """)
        conn.commit()


@app.on_event("startup")
def startup() -> None:
    initialize_db()


def validate_init_data(init_data: str, max_age_seconds: int = 86400) -> dict:
    if not BOT_TOKEN:
        raise HTTPException(status_code=503, detail="Bot authentication is not configured")
    values = dict(parse_qsl(init_data, keep_blank_values=True))
    supplied_hash = values.pop("hash", None)
    if not supplied_hash:
        raise HTTPException(status_code=401, detail="Telegram launch data is missing")
    auth_date_raw = values.get("auth_date", "")
    try:
        auth_date = int(auth_date_raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid Telegram launch timestamp")
    now = int(time.time())
    if auth_date > now + 60 or now - auth_date > max_age_seconds:
        raise HTTPException(status_code=401, detail="Telegram launch data has expired")
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, supplied_hash):
        raise HTTPException(status_code=401, detail="Telegram launch signature is invalid")
    user_raw = values.get("user")
    if not user_raw:
        raise HTTPException(status_code=401, detail="Telegram user context is missing")
    try:
        user = json.loads(user_raw)
        user_id = int(user["id"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise HTTPException(status_code=401, detail="Telegram user context is invalid")
    user["id"] = user_id
    return {"user": user, "auth_date": auth_date}


async def get_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("tma "):
        raise HTTPException(status_code=401, detail="Open this app from the Telegram bot")
    context = validate_init_data(authorization[4:])
    user = context["user"]
    now = time.time()
    with db() as conn:
        conn.execute("""
          INSERT INTO users(telegram_id,username,first_name,last_name,first_seen,last_seen)
          VALUES(?,?,?,?,?,?)
          ON CONFLICT(telegram_id) DO UPDATE SET
            username=excluded.username, first_name=excluded.first_name,
            last_name=excluded.last_name, last_seen=excluded.last_seen
        """, (user["id"], user.get("username"), user.get("first_name", ""),
              user.get("last_name", ""), now, now))
    return user


class SupportRequest(BaseModel):
    category: str = Field(min_length=2, max_length=40)
    message: str = Field(min_length=5, max_length=1500)


class PromoRequest(BaseModel):
    code: str = Field(min_length=2, max_length=64)


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health():
    try:
        with db() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "ok", "database": "reachable"}
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")


@app.get("/api/config")
def public_config():
    return {"bot_username": BOT_USERNAME}


@app.get("/api/me")
async def me(user: dict = __import__("fastapi").Depends(get_user)):
    is_owner = user["id"] in OWNER_IDS
    with db() as conn:
        campaign_count = conn.execute("SELECT COUNT(*) FROM campaigns WHERE host_id=?", (user["id"],)).fetchone()[0]
        active_count = conn.execute("SELECT COUNT(*) FROM campaigns WHERE host_id=? AND state='ACTIVE'", (user["id"],)).fetchone()[0]
        entries = conn.execute("SELECT COUNT(*) FROM participants WHERE telegram_id=?", (user["id"],)).fetchone()[0]
        votes = conn.execute("SELECT COUNT(*) FROM vote_events WHERE voter_id=?", (user["id"],)).fetchone()[0]
    return {
        "id": user["id"], "username": user.get("username"),
        "first_name": user.get("first_name"), "last_name": user.get("last_name"),
        "is_owner": is_owner, "campaign_count": campaign_count,
        "active_campaign_count": active_count, "entry_count": entries,
        "votes_cast": votes,
    }


@app.get("/api/campaigns")
async def campaigns(user: dict = __import__("fastapi").Depends(get_user), scope: str = "mine"):
    with db() as conn:
        if scope == "discover":
            rows = conn.execute(
                "SELECT * FROM campaigns WHERE discoverable=1 AND state='ACTIVE' ORDER BY updated_at DESC LIMIT 100"
            ).fetchall()
        elif scope == "mine":
            rows = conn.execute(
                "SELECT * FROM campaigns WHERE host_id=? ORDER BY updated_at DESC LIMIT 100", (user["id"],)
            ).fetchall()
        else:
            raise HTTPException(status_code=400, detail="Unknown campaign scope")
    if scope == "discover":
        fields = ("giveaway_id","title","description","prize","channel_title","channel_username",
                  "start_time","end_time","state","max_winners","discoverable","multi_vote_enabled")
        return {"items": [{key: row[key] for key in fields} for row in rows]}
    return {"items": [dict(row) for row in rows]}


@app.get("/api/history")
async def history(user: dict = __import__("fastapi").Depends(get_user)):
    with db() as conn:
        rows = conn.execute("""
          SELECT v.vote_id,v.created_at,c.giveaway_id,c.title,p.display_name,p.participant_id
          FROM vote_events v
          LEFT JOIN campaigns c ON c.giveaway_id=v.giveaway_id
          LEFT JOIN participants p ON p.participant_id=v.participant_id
          WHERE v.voter_id=? ORDER BY v.created_at DESC LIMIT 100
        """, (user["id"],)).fetchall()
        entries = conn.execute("""
          SELECT p.participant_id,p.display_name,p.status,p.votes,p.updated_at,c.title,c.giveaway_id
          FROM participants p LEFT JOIN campaigns c ON c.giveaway_id=p.giveaway_id
          WHERE p.telegram_id=? ORDER BY p.updated_at DESC LIMIT 100
        """, (user["id"],)).fetchall()
    return {"votes": [dict(x) for x in rows], "entries": [dict(x) for x in entries]}


@app.get("/api/channels")
async def channels(user: dict = __import__("fastapi").Depends(get_user)):
    with db() as conn:
        rows = conn.execute(
            "SELECT channel_record_id,chat_id,title,username,action,updated_at FROM channels WHERE owner_id=? ORDER BY updated_at DESC",
            (user["id"],),
        ).fetchall()
    return {"items": [dict(x) for x in rows]}


@app.get("/api/features")
async def features(user: dict = __import__("fastapi").Depends(get_user)):
    return {
        "items": [
            {"id": "campaigns", "label": "Campaign management", "enabled": True},
            {"id": "history", "label": "Profile and activity history", "enabled": True},
            {"id": "channels", "label": "Connected channels", "enabled": True},
            {"id": "moderation", "label": "Moderation review", "enabled": user["id"] in OWNER_IDS},
            {"id": "analytics", "label": "Creator analytics", "enabled": user["id"] in OWNER_IDS},
        ]
    }


@app.get("/api/plans")
async def plans(user: dict = __import__("fastapi").Depends(get_user)):
    # Premium entitlements remain read-only; payment purchase is not implemented here.
    return {"items": [], "purchases_enabled": False}


@app.post("/api/support")
async def support(payload: SupportRequest, user: dict = __import__("fastapi").Depends(get_user)):
    now = time.time()
    with db() as conn:
        cursor = conn.execute(
            "INSERT INTO support_requests(telegram_id,category,message,created_at) VALUES(?,?,?,?)",
            (user["id"], payload.category, payload.message, now),
        )
        request_id = cursor.lastrowid
    return {"request_id": request_id, "status": "open"}


@app.post("/api/promo/redeem")
async def promo_redeem(payload: PromoRequest, user: dict = __import__("fastapi").Depends(get_user)):
    raise HTTPException(status_code=501, detail="Promo redemption is not enabled until Owner-managed promo rules are configured")


@app.get("/api/owner/overview")
async def owner_overview(user: dict = __import__("fastapi").Depends(get_user)):
    if user["id"] not in OWNER_IDS:
        raise HTTPException(status_code=403, detail="Owner access only")
    with db() as conn:
        campaigns_count = conn.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0]
        active_count = conn.execute("SELECT COUNT(*) FROM campaigns WHERE state='ACTIVE'").fetchone()[0]
        participants_count = conn.execute("SELECT COUNT(*) FROM participants").fetchone()[0]
        votes_count = conn.execute("SELECT COUNT(*) FROM vote_events").fetchone()[0]
        channels_count = conn.execute("SELECT COUNT(*) FROM channels WHERE action='connected'").fetchone()[0]
    return {"campaigns": campaigns_count, "active_campaigns": active_count,
            "participants": participants_count, "votes": votes_count, "channels": channels_count}


@app.post("/internal/events")
async def ingest_event(request: Request, authorization: str | None = Header(default=None),
                       idempotency_key: str | None = Header(default=None)):
    if not INGEST_KEY or authorization != f"Bearer {INGEST_KEY}":
        raise HTTPException(status_code=401, detail="Unauthorized")
    body = await request.json()
    event_id = str(body.get("event_id") or idempotency_key or "")
    event_type = str(body.get("event_type") or "")
    payload = body.get("payload") or {}
    if not event_id or len(event_id) > 100:
        raise HTTPException(status_code=400, detail="Invalid event id")
    now = time.time()
    with db() as conn:
        if conn.execute("SELECT 1 FROM event_receipts WHERE event_id=?", (event_id,)).fetchone():
            return {"status": "duplicate"}
        conn.execute("INSERT INTO event_receipts(event_id,event_type,received_at) VALUES(?,?,?)", (event_id,event_type,now))
        if event_type == "giveaway.upsert":
            conn.execute("""
              INSERT INTO campaigns(giveaway_id,host_id,host_username,host_name,title,description,prize,channel_id,
                channel_title,channel_username,multi_vote_enabled,start_time,end_time,state,max_winners,updated_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(giveaway_id) DO UPDATE SET title=excluded.title,description=excluded.description,
                prize=excluded.prize,state=excluded.state,end_time=excluded.end_time,updated_at=excluded.updated_at
            """, (payload["giveaway_id"],payload["host_id"],payload.get("host_username"),payload.get("host_name"),
                  payload.get("title",""),payload.get("description",""),payload.get("prize"),payload.get("channel_id"),
                  payload.get("channel_title"),payload.get("channel_username"),int(bool(payload.get("multi_vote_enabled",True))),
                  payload.get("start_time"),payload.get("end_time"),payload.get("state","ACTIVE"),
                  payload.get("max_winners",1),now))
        elif event_type == "participant.upsert":
            conn.execute("""
              INSERT INTO participants(participant_id,giveaway_id,telegram_id,username,display_name,status,votes,updated_at)
              VALUES(?,?,?,?,?,?,?,?)
              ON CONFLICT(participant_id) DO UPDATE SET status=excluded.status,votes=excluded.votes,display_name=excluded.display_name,updated_at=excluded.updated_at
            """, (payload["participant_id"],payload["giveaway_id"],payload["telegram_id"],payload.get("username"),
                  payload.get("display_name",""),payload.get("status","pending_review"),payload.get("votes",0),now))
        elif event_type == "vote.created":
            conn.execute(
                "INSERT OR IGNORE INTO vote_events(vote_id,giveaway_id,participant_id,voter_id,created_at) VALUES(?,?,?,?,?)",
                (payload["vote_id"],payload["giveaway_id"],payload["participant_id"],payload["voter_id"],payload.get("created_at",now)),
            )
        elif event_type == "channel.changed":
            conn.execute("""
              INSERT INTO channels(channel_record_id,owner_id,chat_id,title,username,action,updated_at)
              VALUES(?,?,?,?,?,?,?)
              ON CONFLICT(channel_record_id) DO UPDATE SET title=excluded.title,username=excluded.username,action=excluded.action,updated_at=excluded.updated_at
            """, (payload["channel_record_id"],payload["owner_id"],payload["chat_id"],payload.get("title"),payload.get("username"),payload.get("action","connected"),now))
        elif event_type == "giveaway.results":
            for row in payload.get("participants", []):
                conn.execute("UPDATE participants SET votes=?,status=?,updated_at=? WHERE participant_id=?",
                             (row.get("votes",0),row.get("status","approved"),now,row["participant_id"]))
        elif event_type == "giveaway.state":
            conn.execute("UPDATE campaigns SET state=?,updated_at=? WHERE giveaway_id=?",
                         (payload.get("state","ENDED"),now,payload["giveaway_id"]))
        else:
            raise HTTPException(status_code=400, detail="Unsupported event type")
        conn.commit()
    return {"status": "accepted"}


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception):
    # Never return internal tracebacks or credentials to the Mini App client.
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})
