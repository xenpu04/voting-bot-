from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("ZEVIX_DATABASE_PATH", str(BASE_DIR.parent / "data" / "zevix.db")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
SYSTEM_BOT_TOKEN = os.getenv("ZEVIX_SYSTEM_BOT_TOKEN", "").strip()
SYSTEM_BOT_USERNAME = os.getenv("ZEVIX_SYSTEM_BOT_USERNAME", "").strip().lstrip("@")
MASTER_OWNER_TG_ID = os.getenv("ZEVIX_MASTER_OWNER_TG_ID", "").strip()
BOT_TOKEN_ENCRYPTION_KEY = os.getenv("ZEVIX_BOT_TOKEN_ENCRYPTION_KEY", "").strip()
EVENT_INGEST_KEY = os.getenv("ZEVIX_EVENT_INGEST_KEY", "").strip()
PUBLIC_BASE_URL = os.getenv("ZEVIX_PUBLIC_BASE_URL", "").strip().rstrip("/")
TRANSLATION_API_URL = os.getenv("ZEVIX_TRANSLATION_API_URL", "").strip().rstrip("/")
TRANSLATION_API_KEY = os.getenv("ZEVIX_TRANSLATION_API_KEY", "").strip()
INITDATA_MAX_AGE = int(os.getenv("ZEVIX_INITDATA_MAX_AGE_SECONDS", "86400"))

app = FastAPI(title="ZEVIX Creator Platform", version="0.1.0", docs_url="/api/docs")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@contextmanager
def db_conn():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=8000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db_conn() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS creators (
                creator_id TEXT PRIMARY KEY,
                telegram_user_id TEXT NOT NULL UNIQUE,
                username TEXT,
                first_name TEXT NOT NULL,
                profile_photo_url TEXT,
                created_at TEXT NOT NULL,
                premium_until TEXT,
                premium_source TEXT NOT NULL DEFAULT 'legacy'
            );
            CREATE TABLE IF NOT EXISTS bots (
                bot_record_id TEXT PRIMARY KEY,
                creator_id TEXT NOT NULL,
                bot_id TEXT NOT NULL,
                username TEXT NOT NULL,
                encrypted_token BLOB NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                replaced_at TEXT,
                webhook_secret TEXT,
                FOREIGN KEY(creator_id) REFERENCES creators(creator_id) ON DELETE CASCADE
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_bot_per_creator
                ON bots(creator_id) WHERE status='active';
            CREATE TABLE IF NOT EXISTS giveaways (
                giveaway_id TEXT PRIMARY KEY,
                creator_id TEXT NOT NULL,
                bot_username TEXT NOT NULL,
                channel_username TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                prize_label TEXT NOT NULL DEFAULT '',
                ends_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'live',
                participant_count INTEGER NOT NULL DEFAULT 0,
                discoverable INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                channel_id TEXT NOT NULL DEFAULT '',
                channel_title TEXT NOT NULL DEFAULT '',
                host_telegram_user_id TEXT NOT NULL DEFAULT '',
                multi_vote_enabled INTEGER NOT NULL DEFAULT 1,
                allow_self_vote INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(creator_id) REFERENCES creators(creator_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS giveaway_participants (
                participant_id TEXT PRIMARY KEY,
                giveaway_id TEXT NOT NULL,
                telegram_user_id TEXT NOT NULL,
                display_name TEXT NOT NULL,
                username TEXT,
                profile_photo_url TEXT,
                outcome TEXT NOT NULL DEFAULT 'pending',
                eligible_voter_count INTEGER,
                votes_received INTEGER NOT NULL DEFAULT 0,
                votes_version INTEGER NOT NULL DEFAULT 0,
                is_disqualified INTEGER NOT NULL DEFAULT 0,
                joined_at TEXT NOT NULL,
                UNIQUE(giveaway_id, telegram_user_id),
                FOREIGN KEY(giveaway_id) REFERENCES giveaways(giveaway_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS giveaway_votes (
                vote_id TEXT PRIMARY KEY,
                giveaway_id TEXT NOT NULL,
                candidate_telegram_user_id TEXT NOT NULL,
                voter_telegram_user_id TEXT,
                voter_display_name TEXT,
                voter_username TEXT,
                voter_profile_photo_url TEXT,
                voter_visible INTEGER NOT NULL DEFAULT 0,
                is_anonymous INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                event_id TEXT,
                multi_vote_enabled INTEGER NOT NULL DEFAULT 1,
                vote_version INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY(giveaway_id) REFERENCES giveaways(giveaway_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS ingested_events (
                event_id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                received_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS creator_channels (
                channel_record_id TEXT PRIMARY KEY,
                creator_id TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                username TEXT,
                title TEXT NOT NULL,
                chat_type TEXT NOT NULL DEFAULT 'channel',
                status TEXT NOT NULL DEFAULT 'connected',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(creator_id,chat_id),
                FOREIGN KEY(creator_id) REFERENCES creators(creator_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS tracked_chats (
                chat_id TEXT PRIMARY KEY,
                chat_type TEXT NOT NULL,
                title TEXT NOT NULL,
                username TEXT,
                bot_status TEXT NOT NULL,
                bot_is_present INTEGER NOT NULL DEFAULT 0,
                bot_is_admin INTEGER NOT NULL DEFAULT 0,
                member_count INTEGER,
                permissions_json TEXT NOT NULL DEFAULT '{}',
                last_observed_at TEXT NOT NULL,
                last_actor_telegram_user_id TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_tracked_chats_status
                ON tracked_chats(bot_is_present,bot_is_admin,last_observed_at DESC);
            CREATE TABLE IF NOT EXISTS support_tickets (
                ticket_id TEXT PRIMARY KEY,
                creator_id TEXT NOT NULL,
                creator_telegram_user_id TEXT NOT NULL,
                subject TEXT NOT NULL,
                message TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                admin_note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(creator_id) REFERENCES creators(creator_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_support_creator ON support_tickets(creator_id,created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_support_status ON support_tickets(status,created_at DESC);
            CREATE TABLE IF NOT EXISTS promo_codes (
                code TEXT PRIMARY KEY,
                premium_days INTEGER NOT NULL,
                max_redemptions INTEGER NOT NULL DEFAULT 1,
                redeemed_count INTEGER NOT NULL DEFAULT 0,
                expires_at TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS promo_redemptions (
                redemption_id TEXT PRIMARY KEY,
                code TEXT NOT NULL,
                creator_id TEXT NOT NULL,
                telegram_user_id TEXT NOT NULL,
                redeemed_at TEXT NOT NULL,
                UNIQUE(code,creator_id),
                FOREIGN KEY(code) REFERENCES promo_codes(code) ON DELETE CASCADE,
                FOREIGN KEY(creator_id) REFERENCES creators(creator_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS creator_modules (
                creator_id TEXT NOT NULL,
                module_key TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(creator_id, module_key),
                FOREIGN KEY(creator_id) REFERENCES creators(creator_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS audit_events (
                event_id TEXT PRIMARY KEY,
                actor_tg_id TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                details TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notifications (
                notification_id TEXT PRIMARY KEY,
                creator_id TEXT,
                telegram_user_id TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'system',
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                giveaway_id TEXT,
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                read_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_notifications_user
                ON notifications(telegram_user_id,is_read,created_at DESC);
            CREATE TABLE IF NOT EXISTS translation_cache (
                target_language TEXT NOT NULL,
                source_text TEXT NOT NULL,
                translated_text TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(target_language, source_text)
            );
            CREATE INDEX IF NOT EXISTS idx_giveaways_public ON giveaways(status, discoverable, ends_at);
            CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_events(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_notifications_created ON notifications(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_participants_user ON giveaway_participants(telegram_user_id, joined_at DESC);
            CREATE INDEX IF NOT EXISTS idx_votes_candidate ON giveaway_votes(giveaway_id, candidate_telegram_user_id, created_at DESC);
            """
        )
        # This version deliberately uses no ZEVIX login sessions or bearer tokens.
        # Remove the legacy session table created by earlier preview builds.
        db.execute("DROP TABLE IF EXISTS sessions")
        # Multi-vote ON = one vote per contestant/account. OFF = one total vote
        # per account/giveaway. Separate partial indexes enforce both modes.
        db.execute("DROP INDEX IF EXISTS idx_votes_named_unique")
        db.execute("DROP INDEX IF EXISTS idx_votes_multi_unique")
        db.execute("DROP INDEX IF EXISTS idx_votes_single_unique")
        db.execute("CREATE UNIQUE INDEX idx_votes_multi_unique ON giveaway_votes(giveaway_id,candidate_telegram_user_id,voter_telegram_user_id) WHERE voter_telegram_user_id IS NOT NULL AND multi_vote_enabled=1")
        db.execute("CREATE UNIQUE INDEX idx_votes_single_unique ON giveaway_votes(giveaway_id,voter_telegram_user_id) WHERE voter_telegram_user_id IS NOT NULL AND multi_vote_enabled=0")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_votes_event_unique ON giveaway_votes(event_id) WHERE event_id IS NOT NULL")
        db.execute("CREATE INDEX IF NOT EXISTS idx_giveaways_owner ON giveaways(creator_id,created_at DESC)")
        giveaway_columns = {row[1] for row in db.execute("PRAGMA table_info(giveaways)").fetchall()}
        if "voting_visibility" not in giveaway_columns:
            db.execute("ALTER TABLE giveaways ADD COLUMN voting_visibility TEXT NOT NULL DEFAULT 'unknown'")
        if "channel_id" not in giveaway_columns:
            db.execute("ALTER TABLE giveaways ADD COLUMN channel_id TEXT NOT NULL DEFAULT ''")
        if "channel_title" not in giveaway_columns:
            db.execute("ALTER TABLE giveaways ADD COLUMN channel_title TEXT NOT NULL DEFAULT ''")
        if "host_telegram_user_id" not in giveaway_columns:
            db.execute("ALTER TABLE giveaways ADD COLUMN host_telegram_user_id TEXT NOT NULL DEFAULT ''")
        if "multi_vote_enabled" not in giveaway_columns:
            db.execute("ALTER TABLE giveaways ADD COLUMN multi_vote_enabled INTEGER NOT NULL DEFAULT 1")
        if "allow_self_vote" not in giveaway_columns:
            db.execute("ALTER TABLE giveaways ADD COLUMN allow_self_vote INTEGER NOT NULL DEFAULT 0")
        vote_columns = {row[1] for row in db.execute("PRAGMA table_info(giveaway_votes)").fetchall()}
        if "event_id" not in vote_columns:
            db.execute("ALTER TABLE giveaway_votes ADD COLUMN event_id TEXT")
        if "multi_vote_enabled" not in vote_columns:
            db.execute("ALTER TABLE giveaway_votes ADD COLUMN multi_vote_enabled INTEGER NOT NULL DEFAULT 1")
        if "vote_version" not in vote_columns:
            db.execute("ALTER TABLE giveaway_votes ADD COLUMN vote_version INTEGER NOT NULL DEFAULT 1")
        participant_columns = {row[1] for row in db.execute("PRAGMA table_info(giveaway_participants)").fetchall()}
        if "eligible_voter_count" not in participant_columns:
            db.execute("ALTER TABLE giveaway_participants ADD COLUMN eligible_voter_count INTEGER")
        if "name_moderation_status" not in participant_columns:
            # Existing entries become pending and stay hidden from named-voter lists until re-reviewed.
            db.execute("ALTER TABLE giveaway_participants ADD COLUMN name_moderation_status TEXT NOT NULL DEFAULT 'pending'")
        if "votes_received" not in participant_columns:
            db.execute("ALTER TABLE giveaway_participants ADD COLUMN votes_received INTEGER NOT NULL DEFAULT 0")
        if "votes_version" not in participant_columns:
            db.execute("ALTER TABLE giveaway_participants ADD COLUMN votes_version INTEGER NOT NULL DEFAULT 0")
        if "is_disqualified" not in participant_columns:
            db.execute("ALTER TABLE giveaway_participants ADD COLUMN is_disqualified INTEGER NOT NULL DEFAULT 0")
        creator_columns = {row[1] for row in db.execute("PRAGMA table_info(creators)").fetchall()}
        if "profile_photo_url" not in creator_columns:
            db.execute("ALTER TABLE creators ADD COLUMN profile_photo_url TEXT")
        if "premium_source" not in creator_columns:
            # Older Creator-only grants are not authoritative. Users regain
            # access when the central Bot Premium service syncs their status.
            db.execute("ALTER TABLE creators ADD COLUMN premium_source TEXT NOT NULL DEFAULT 'legacy'")
        if "theme_preference" not in creator_columns:
            db.execute("ALTER TABLE creators ADD COLUMN theme_preference TEXT NOT NULL DEFAULT 'auto'")
        if "access_suspended_until" not in creator_columns:
            db.execute("ALTER TABLE creators ADD COLUMN access_suspended_until TEXT")
        if "access_suspension_reason" not in creator_columns:
            db.execute("ALTER TABLE creators ADD COLUMN access_suspension_reason TEXT")
        giveaway_columns = {row[1] for row in db.execute("PRAGMA table_info(giveaways)").fetchall()}
        if "max_winners" not in giveaway_columns:
            db.execute("ALTER TABLE giveaways ADD COLUMN max_winners INTEGER NOT NULL DEFAULT 1")
        if "visibility_override" not in giveaway_columns:
            # Bot sync remains authoritative for campaign data, while an explicit
            # Mini App privacy choice survives subsequent participant/vote syncs.
            db.execute("ALTER TABLE giveaways ADD COLUMN visibility_override INTEGER")
        bot_columns = {row[1] for row in db.execute("PRAGMA table_info(bots)").fetchall()}
        if "webhook_secret" not in bot_columns:
            db.execute("ALTER TABLE bots ADD COLUMN webhook_secret TEXT")


init_db()


class GiveawayCreate(BaseModel):
    bot_username: str = Field(min_length=5, max_length=64)
    channel_username: str = Field(min_length=5, max_length=64)
    title: str = Field(min_length=4, max_length=100)
    description: str = Field(default="", max_length=600)
    prize_label: str = Field(default="", max_length=100)
    ends_at: str
    discoverable: bool = False


class CampaignVisibilityUpdate(BaseModel):
    discoverable: bool


class ModuleUpdate(BaseModel):
    modules: dict[str, bool]


class BotConnect(BaseModel):
    bot_token: str = Field(min_length=30, max_length=180)
    replace_current: bool = False
    replacement_reason: Literal["", "deleted", "compromised", "technical"] = ""


class PremiumGrant(BaseModel):
    telegram_user_id: str = Field(min_length=1, max_length=32, pattern=r"^\d+$")
    days: int = Field(ge=1, le=3650)


class PremiumRevoke(BaseModel):
    telegram_user_id: str = Field(min_length=1, max_length=32, pattern="^[0-9]+$")


class AccountSuspension(BaseModel):
    days: int = Field(default=0, ge=0, le=3650)
    reason: str = Field(min_length=2, max_length=100)


class ThemePreferenceUpdate(BaseModel):
    theme: Literal["dusk", "light", "dark", "auto"]


class TranslationRequest(BaseModel):
    target_language: str = Field(min_length=2, max_length=12, pattern=r"^[a-zA-Z-]+$")
    texts: list[str] = Field(min_length=1, max_length=60)


class SupportCreate(BaseModel):
    subject: str = Field(min_length=4, max_length=100)
    message: str = Field(min_length=10, max_length=3000)


class SupportStatusUpdate(BaseModel):
    status: Literal["open", "in_progress", "resolved"]
    admin_note: str = Field(default="", max_length=1000)


class PromoRedeem(BaseModel):
    code: str = Field(min_length=4, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")


class PromoCodeCreate(BaseModel):
    code: str = Field(min_length=4, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    premium_days: int = Field(ge=1, le=3650)
    max_redemptions: int = Field(ge=1, le=100000)
    expires_at: str = Field(default="", max_length=80)


TRANSLATION_REQUESTS: dict[str, deque[float]] = defaultdict(deque)

def enforce_translation_rate_limit(client_ip: str) -> None:
    now = time.time()
    bucket = TRANSLATION_REQUESTS[client_ip]
    while bucket and now - bucket[0] > 60:
        bucket.popleft()
    if len(bucket) >= 24:
        raise HTTPException(429, "Translation limit reached. Please wait a minute and retry.")
    bucket.append(now)


class PremiumSyncEvent(BaseModel):
    telegram_user_id: str = Field(min_length=1, max_length=32, pattern=r"^\d+$")
    premium_until: str | None = Field(default=None, max_length=80)
    first_name: str = Field(default="Telegram user", max_length=80)
    username: str | None = Field(default=None, max_length=64)


class CampaignSyncEvent(BaseModel):
    host_telegram_user_id: str = Field(min_length=1, max_length=32, pattern=r"^\d+$")
    host_first_name: str = Field(default="Telegram creator", max_length=80)
    host_username: str | None = Field(default=None, max_length=64)
    bot_username: str = Field(min_length=5, max_length=64)
    channel_id: str = Field(default="", max_length=64)
    channel_username: str = Field(default="", max_length=64)
    channel_title: str = Field(default="", max_length=160)
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=600)
    prize_label: str = Field(default="", max_length=100)
    ends_at: str = Field(default="", max_length=80)
    status: str = Field(default="live", max_length=20)
    discoverable: bool = True
    multi_vote_enabled: bool = True
    allow_self_vote: bool = False
    max_winners: int = Field(default=1, ge=1, le=100)
    created_at: str = Field(default="", max_length=80)


class ChannelSyncEvent(BaseModel):
    channel_record_id: str = Field(min_length=1, max_length=80)
    owner_telegram_user_id: str = Field(min_length=1, max_length=32, pattern=r"^\d+$")
    owner_first_name: str = Field(default="Telegram creator", max_length=80)
    owner_username: str | None = Field(default=None, max_length=64)
    chat_id: str = Field(min_length=1, max_length=64)
    username: str | None = Field(default=None, max_length=64)
    title: str = Field(min_length=1, max_length=160)
    chat_type: str = Field(default="channel", max_length=20)
    status: Literal["connected", "removed"] = "connected"



class TrackedChatEvent(BaseModel):
    chat_id: str = Field(min_length=1, max_length=64)
    chat_type: Literal["group", "supergroup", "channel"] 
    title: str = Field(min_length=1, max_length=160)
    username: str | None = Field(default=None, max_length=64)
    bot_status: str = Field(min_length=1, max_length=24)
    bot_is_present: bool
    bot_is_admin: bool
    member_count: int | None = Field(default=None, ge=0, le=100_000_000)
    permissions: dict[str, bool] = Field(default_factory=dict)
    last_observed_at: str = Field(min_length=1, max_length=80)
    last_actor_telegram_user_id: str | None = Field(default=None, max_length=32, pattern=r"^\d+$")


class ParticipantEvent(BaseModel):
    telegram_user_id: str = Field(min_length=1, max_length=32)
    display_name: str = Field(min_length=1, max_length=100)
    username: str | None = Field(default=None, max_length=64)
    profile_photo_url: str | None = Field(default=None, max_length=1000)
    outcome: Literal["pending", "won", "not_won", "disqualified"] = "pending"
    eligible_voter_count: int | None = Field(default=None, ge=0, le=10_000_000)
    # Only trusted moderation/worker events can approve a display name for voter identity display.
    name_moderation_status: Literal["approved", "rejected", "manual_review", "pending"] = "pending"
    is_disqualified: bool | None = None


class ParticipantVotesSnapshot(BaseModel):
    telegram_user_id: str = Field(min_length=1, max_length=32, pattern=r"^\d+$")
    votes_received: int = Field(ge=0, le=100_000_000)
    votes_version: int = Field(ge=1, le=2_000_000_000)
    event_id: str = Field(min_length=1, max_length=180)


class VoteEvent(BaseModel):
    event_id: str | None = Field(default=None, max_length=80)
    candidate_telegram_user_id: str = Field(min_length=1, max_length=32)
    multi_vote_enabled: bool | None = None
    vote_version: int = Field(default=1, ge=1, le=2_000_000_000)
    is_anonymous: bool = False
    voter_telegram_user_id: str | None = Field(default=None, max_length=32)
    voter_display_name: str | None = Field(default=None, max_length=100)
    voter_username: str | None = Field(default=None, max_length=64)
    voter_profile_photo_url: str | None = Field(default=None, max_length=1000)


MODULES = {
    # Core giveaway operations are available to every account that can access the
    # campaign/report view. Premium modules are practical campaign-time tools.
    "channel_checks": "Channel membership verification",
    "name_moderation": "Participant name moderation",
    "vote_tracking": "Vote tracking and transparency",
    "winner_reports": "Winner and vote reports",
    "multi_channel": "Multi-channel campaign manager",
    "scheduler": "Scheduled start and end times",
    "entry_rules": "Custom entry rules and eligibility checks",
    "duplicate_protection": "Duplicate-entry protection",
    "participant_export": "Participant list export",
    "custom_cards": "Giveaway and winner announcement cards",
    "auto_reminders": "Closing and winner reminders",
    "moderator_roles": "Moderator roles and permissions",
    "review_queue": "Participant review and disqualification queue",
}
PREMIUM_MODULES = {
    "multi_channel", "scheduler", "entry_rules", "duplicate_protection",
    "participant_export", "custom_cards", "auto_reminders", "moderator_roles",
    "review_queue",
}

PUBLIC_BOT_COMMANDS = [
    {"command": "start", "description": "Start the giveaway bot"},
    {"command": "help", "description": "Show help and commands"},
    {"command": "commands", "description": "List available commands"},
    {"command": "settings", "description": "Open bot settings"},
    {"command": "language", "description": "Choose your language"},
    {"command": "results", "description": "View giveaway results and vote totals"},
    {"command": "winners", "description": "See confirmed giveaway winners"},
]
OWNER_BOT_COMMANDS = [
    {"command": "newgiveaway", "description": "Create a new giveaway"},
    {"command": "mygiveaways", "description": "List your giveaways"},
    {"command": "participants", "description": "View giveaway participants"},
    {"command": "endgiveaway", "description": "End a giveaway by its ID"},
]
HINDI_COMMAND_DESCRIPTIONS = {
    "start": "Giveaway बॉट शुरू करें",
    "help": "मदद और कमांड देखें",
    "commands": "उपलब्ध कमांड की सूची",
    "settings": "बॉट सेटिंग खोलें",
    "language": "अपनी भाषा चुनें",
    "results": "Giveaway के नतीजे देखें",
    "winners": "विजेताओं को देखें",
    "newgiveaway": "नया Giveaway बनाएं",
    "mygiveaways": "अपने Giveaway देखें",
    "participants": "भाग लेने वालों की सूची",
    "endgiveaway": "Giveaway समाप्त करें",
}


def localize_commands(commands: list[dict[str, str]], language: str) -> list[dict[str, str]]:
    if language == "hi":
        return [{"command": item["command"], "description": HINDI_COMMAND_DESCRIPTIONS[item["command"]]} for item in commands]
    return commands



def validate_telegram_init_data(init_data: str, bot_token: str) -> dict[str, Any]:
    """Validate Telegram Mini App initData using the official WebAppData HMAC flow."""
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        fields = dict(pairs)
    except ValueError as exc:
        raise HTTPException(400, "Malformed Telegram initData") from exc
    received_hash = fields.pop("hash", None)
    if not received_hash:
        raise HTTPException(401, "Telegram initData has no hash")
    data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calculated = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        raise HTTPException(401, "Telegram identity could not be verified")
    try:
        auth_date = int(fields.get("auth_date", "0"))
    except ValueError as exc:
        raise HTTPException(401, "Invalid Telegram auth date") from exc
    now = int(time.time())
    if auth_date <= 0 or auth_date > now + 60 or now - auth_date > INITDATA_MAX_AGE:
        raise HTTPException(401, "Telegram login has expired. Reopen the Mini App.")
    try:
        user = json.loads(fields.get("user", "{}"))
    except json.JSONDecodeError as exc:
        raise HTTPException(401, "Telegram user data is invalid") from exc
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(401, "Telegram user identity is missing")
    return user


def current_user(
    x_telegram_init_data: str | None = Header(default=None, alias="X-Telegram-InitData"),
) -> dict[str, Any]:
    """Resolve the current Telegram numeric ID on every request; create no login session."""
    if not x_telegram_init_data:
        raise HTTPException(401, "Open this page inside Telegram so ZEVIX can detect your numeric Telegram ID.")
    if not SYSTEM_BOT_TOKEN:
        raise HTTPException(503, "Telegram ID verification is not configured. Set ZEVIX_SYSTEM_BOT_TOKEN.")

    telegram_user = validate_telegram_init_data(x_telegram_init_data, SYSTEM_BOT_TOKEN)
    tg_id = str(telegram_user["id"])
    first_name = str(telegram_user.get("first_name", "Telegram user"))[:80]
    username = str(telegram_user.get("username", ""))[:64] or None
    photo_url = str(telegram_user.get("photo_url", ""))[:1000] or None
    now = utc_now().isoformat()

    with db_conn() as db:
        row = db.execute("SELECT * FROM creators WHERE telegram_user_id=?", (tg_id,)).fetchone()
        if row:
            creator_id = row["creator_id"]
            db.execute(
                "UPDATE creators SET username=?, first_name=?, profile_photo_url=COALESCE(?,profile_photo_url) WHERE telegram_user_id=?",
                (username, first_name, photo_url, tg_id),
            )
        else:
            creator_id = "CR-" + uuid.uuid4().hex[:12].upper()
            db.execute(
                "INSERT INTO creators(creator_id,telegram_user_id,username,first_name,profile_photo_url,created_at) VALUES(?,?,?,?,?,?)",
                (creator_id, tg_id, username, first_name, photo_url, now),
            )
            for module_key in MODULES:
                db.execute(
                    "INSERT OR IGNORE INTO creator_modules(creator_id,module_key,enabled,updated_at) VALUES(?,?,?,?)",
                    (creator_id, module_key, int(module_key in {"channel_checks", "name_moderation", "vote_tracking", "winner_reports"}), now),
                )
        row = db.execute("SELECT * FROM creators WHERE telegram_user_id=?", (tg_id,)).fetchone()

    item = dict(row)
    item["is_master_owner"] = bool(MASTER_OWNER_TG_ID and tg_id == MASTER_OWNER_TG_ID)
    suspended_until = item.get("access_suspended_until")
    is_suspended = bool(
        suspended_until == "permanent"
        or (suspended_until and suspended_until > utc_now().isoformat())
    )
    if is_suspended and not item["is_master_owner"]:
        raise HTTPException(403, "ZEVIX Creator access is suspended. Contact support to request a review.")
    item["is_suspended"] = is_suspended
    item["is_premium"] = bool(
        item.get("premium_source") == "bot"
        and item["premium_until"]
        and item["premium_until"] > utc_now().isoformat()
    )
    return item


def sync_telegram_user_profile(telegram_user: dict[str, Any]) -> None:
    """Upsert the profile from a trusted Telegram Bot API update; creates no ZEVIX session."""
    tg_id = str(telegram_user.get("id", ""))
    if not tg_id.isdigit():
        return
    first_name = str(telegram_user.get("first_name", "Telegram user"))[:80]
    username = str(telegram_user.get("username", ""))[:64] or None
    photo_url = str(telegram_user.get("photo_url", ""))[:1000] or None
    now = utc_now().isoformat()
    with db_conn() as db:
        row = db.execute("SELECT creator_id FROM creators WHERE telegram_user_id=?", (tg_id,)).fetchone()
        if row:
            db.execute("UPDATE creators SET first_name=?,username=?,profile_photo_url=COALESCE(?,profile_photo_url) WHERE telegram_user_id=?", (first_name, username, photo_url, tg_id))
        else:
            creator_id = "CR-" + uuid.uuid4().hex[:12].upper()
            db.execute("INSERT INTO creators(creator_id,telegram_user_id,username,first_name,profile_photo_url,created_at) VALUES(?,?,?,?,?,?)", (creator_id, tg_id, username, first_name, photo_url, now))
            for module_key in MODULES:
                db.execute("INSERT OR IGNORE INTO creator_modules(creator_id,module_key,enabled,updated_at) VALUES(?,?,?,?)", (creator_id, module_key, int(module_key in {"channel_checks", "name_moderation", "vote_tracking", "winner_reports"}), now))


def require_owner(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if not user["is_master_owner"]:
        raise HTTPException(403, "Master Owner access required")
    return user


def require_premium(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if not user["is_premium"]:
        raise HTTPException(403, "Active ZEVIX Premium is required. Bot connection is unlocked only after the Master Owner activates Premium for this Creator ID.")
    return user


def log_audit(actor: str, action: str, target: str = "", details: dict[str, Any] | None = None) -> None:
    with db_conn() as db:
        db.execute(
            "INSERT INTO audit_events(event_id, actor_tg_id, action, target, details, created_at) VALUES(?,?,?,?,?,?)",
            (str(uuid.uuid4()), actor, action, target, json.dumps(details or {}, ensure_ascii=False), utc_now().isoformat()),
        )


def insert_notification(
    db: sqlite3.Connection,
    telegram_user_id: str,
    kind: str,
    title: str,
    message: str,
    giveaway_id: str | None = None,
) -> None:
    """Persist a user notification without requiring the recipient to have opened the Mini App."""
    creator = db.execute(
        "SELECT creator_id FROM creators WHERE telegram_user_id=?",
        (str(telegram_user_id),),
    ).fetchone()
    db.execute(
        "INSERT INTO notifications(notification_id,creator_id,telegram_user_id,kind,title,message,giveaway_id,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (
            str(uuid.uuid4()),
            creator["creator_id"] if creator else None,
            str(telegram_user_id),
            str(kind)[:40],
            str(title)[:120],
            str(message)[:500],
            str(giveaway_id)[:100] if giveaway_id else None,
            utc_now().isoformat(),
        ),
    )


def encrypt_bot_token(token: str) -> bytes:
    if not BOT_TOKEN_ENCRYPTION_KEY:
        raise HTTPException(503, "Bot-token encryption is not configured by the operator")
    try:
        return Fernet(BOT_TOKEN_ENCRYPTION_KEY.encode("utf-8")).encrypt(token.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise HTTPException(500, "Bot-token encryption key is invalid") from exc


def decrypt_bot_token(encrypted: bytes) -> str:
    if not BOT_TOKEN_ENCRYPTION_KEY:
        raise HTTPException(503, "Bot-token encryption is not configured by the operator")
    try:
        return Fernet(BOT_TOKEN_ENCRYPTION_KEY.encode("utf-8")).decrypt(encrypted).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise HTTPException(500, "Stored bot token could not be decrypted") from exc


async def telegram_api(token: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.post(f"https://api.telegram.org/bot{token}/{method}", json=payload)
            data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, f"Telegram {method} request failed") from exc
    if not response.is_success or not data.get("ok"):
        description = str(data.get("description", f"Telegram {method} failed"))[:240]
        raise HTTPException(502, description)
    return data


async def configure_bot_commands(token: str, owner_telegram_id: str, bot_record_id: str, webhook_secret: str) -> dict[str, bool]:
    private_scope = {"type": "all_private_chats"}
    group_scope = {"type": "all_group_chats"}
    owner_scope = {"type": "chat", "chat_id": int(owner_telegram_id)}
    owner_commands = PUBLIC_BOT_COMMANDS + OWNER_BOT_COMMANDS
    # Publish public commands in private chats and groups, with extra controls only in the owner's DM.
    await telegram_api(token, "setMyCommands", {"commands": PUBLIC_BOT_COMMANDS, "scope": private_scope})
    await telegram_api(token, "setMyCommands", {"commands": PUBLIC_BOT_COMMANDS, "scope": group_scope})
    await telegram_api(token, "setMyCommands", {"commands": owner_commands, "scope": owner_scope})
    # Telegram supports language-specific command descriptions. Hindi is included natively;
    # additional language lists can be added when the configured translator is available.
    await telegram_api(token, "setMyCommands", {"commands": localize_commands(PUBLIC_BOT_COMMANDS, "hi"), "scope": private_scope, "language_code": "hi"})
    await telegram_api(token, "setMyCommands", {"commands": localize_commands(PUBLIC_BOT_COMMANDS, "hi"), "scope": group_scope, "language_code": "hi"})
    await telegram_api(token, "setMyCommands", {"commands": localize_commands(owner_commands, "hi"), "scope": owner_scope, "language_code": "hi"})
    webhook_configured = False
    if PUBLIC_BASE_URL.startswith("https://"):
        await telegram_api(token, "setWebhook", {
            "url": f"{PUBLIC_BASE_URL}/api/telegram/webhook/{bot_record_id}",
            "secret_token": webhook_secret,
            "allowed_updates": ["message", "callback_query"],
            "drop_pending_updates": False,
        })
        webhook_configured = True
    return {"commands_synced": True, "webhook_configured": webhook_configured}


def participant_standing(
    db: sqlite3.Connection,
    giveaway_id: str,
    participant_telegram_user_id: str,
    max_winners: int = 1,
) -> dict[str, Any] | None:
    """Compute competition rank and exact podium gaps from accepted vote rows."""
    rows = db.execute(
        "SELECT p.telegram_user_id,"
        "CASE WHEN p.votes_version>0 THEN p.votes_received ELSE COUNT(v.vote_id) END AS votes_received "
        "FROM giveaway_participants p LEFT JOIN giveaway_votes v "
        "ON v.giveaway_id=p.giveaway_id AND v.candidate_telegram_user_id=p.telegram_user_id "
        "WHERE p.giveaway_id=? AND p.name_moderation_status='approved' AND p.outcome!='disqualified' AND p.is_disqualified=0 "
        "GROUP BY p.telegram_user_id,p.votes_received,p.votes_version "
        "ORDER BY votes_received DESC,p.joined_at ASC,p.telegram_user_id ASC",
        (giveaway_id,),
    ).fetchall()
    scores = [int(row["votes_received"] or 0) for row in rows]
    target_index = next(
        (index for index, row in enumerate(rows) if row["telegram_user_id"] == str(participant_telegram_user_id)),
        None,
    )
    if target_index is None:
        return None

    own_votes = scores[target_index]
    rank = 1 + sum(1 for score in scores if score > own_votes)
    tie_count = sum(1 for score in scores if score == own_votes)
    podium = {}
    score_gaps = {}
    for place in (1, 2, 3):
        if len(scores) >= place:
            score_gaps[place] = scores[place - 1] - own_votes
            podium[place] = max(0, score_gaps[place])
        else:
            score_gaps[place] = None
            podium[place] = None

    winner_slots = max(1, int(max_winners or 1))
    total_votes = sum(scores)
    vote_share_percent = round((own_votes / total_votes) * 100, 1) if total_votes else 0.0
    votes_needed_to_enter_winner_slots = 0
    if rank > winner_slots and len(scores) >= winner_slots:
        cutoff_votes = scores[winner_slots - 1]
        votes_needed_to_enter_winner_slots = max(0, cutoff_votes - own_votes + 1)
    return {
        "rank": rank,
        "rank_label": f"Tied for {rank}" if tie_count > 1 else rank,
        "tie_count": tie_count,
        "votes_received": own_votes,
        "participants_ranked": len(scores),
        "winner_slots": winner_slots,
        "inside_winner_slots": rank <= winner_slots,
        "total_confirmed_votes": total_votes,
        "vote_share_percent": vote_share_percent,
        "votes_needed_to_enter_winner_slots": votes_needed_to_enter_winner_slots,
        "votes_behind_first": podium[1],
        "votes_behind_second": podium[2],
        "votes_behind_third": podium[3],
        "score_gap_to_first": score_gaps[1],
        "score_gap_to_second": score_gaps[2],
        "score_gap_to_third": score_gaps[3],
    }


def result_report_data(giveaway_id: str, include_private_ids: bool = False) -> dict[str, Any] | None:
    with db_conn() as db:
        campaign = db.execute("SELECT giveaway_id,creator_id,bot_username,channel_username,title,description,prize_label,ends_at,status,discoverable FROM giveaways WHERE giveaway_id=?", (giveaway_id,)).fetchone()
        if not campaign:
            return None
        totals = db.execute(
            "SELECT COUNT(*) AS participants, "
            "COALESCE(SUM(CASE WHEN p.votes_version>0 THEN p.votes_received ELSE "
            "(SELECT COUNT(*) FROM giveaway_votes v WHERE v.giveaway_id=p.giveaway_id "
            "AND v.candidate_telegram_user_id=p.telegram_user_id) END),0) AS total_votes "
            "FROM giveaway_participants p WHERE p.giveaway_id=?",
            (giveaway_id,),
        ).fetchone()
        winner_sql = (
            "SELECT p.display_name,p.username,p.profile_photo_url,p.telegram_user_id, "
            "CASE WHEN p.votes_version>0 THEN p.votes_received ELSE "
            "(SELECT COUNT(*) FROM giveaway_votes v WHERE v.giveaway_id=p.giveaway_id AND v.candidate_telegram_user_id=p.telegram_user_id) END AS votes_received "
            "FROM giveaway_participants p WHERE p.giveaway_id=? AND p.outcome='won' ORDER BY votes_received DESC,p.display_name COLLATE NOCASE"
        )
        winners = [dict(row) for row in db.execute(winner_sql, (giveaway_id,)).fetchall()]
    for winner in winners:
        if not include_private_ids:
            winner.pop("telegram_user_id", None)
        winner["profile_photo_url"] = winner.get("profile_photo_url") if str(winner.get("profile_photo_url") or "").startswith("https://") else None
    ends_at = str(campaign["ends_at"])
    try:
        ended_by_time = datetime.fromisoformat(ends_at.replace("Z", "+00:00")) <= utc_now()
    except ValueError:
        ended_by_time = campaign["status"] == "ended"
    campaign_data = dict(campaign)
    if not include_private_ids:
        campaign_data.pop("creator_id", None)
    return {
        "giveaway": campaign_data,
        "participants": int(totals["participants"] or 0),
        "total_votes": int(totals["total_votes"] or 0),
        "winner_count": len(winners),
        "winners": winners,
        "is_ended": campaign["status"] == "ended" or ended_by_time,
        "report_available": len(winners) > 0 or campaign["status"] == "ended" or ended_by_time,
    }


async def send_bot_message(token: str, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None) -> None:
    payload: dict[str, Any] = {"chat_id": chat_id, "text": text[:3900], "disable_web_page_preview": True}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    await telegram_api(token, "sendMessage", payload)


async def handle_bot_command(bot_row: dict[str, Any], message: dict[str, Any], token: str) -> None:
    text = str(message.get("text", "")).strip()
    if not text.startswith("/"):
        return
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    chat_id = chat.get("id")
    sender_id = str(sender.get("id", ""))
    if not chat_id:
        return
    command_token = text.split()[0].split("@", 1)[0].lower()
    args = text.split()[1:]
    owner_id = str(bot_row["owner_telegram_user_id"])
    is_owner = sender_id == owner_id and chat.get("type") == "private"
    portal = f"{PUBLIC_BASE_URL}/?screen=campaigns" if PUBLIC_BASE_URL else ""
    if command_token == "/start":
        if chat.get("type") == "private" and sender_id.isdigit():
            sync_telegram_user_profile(sender)
        msg = "Welcome to this ZEVIX giveaway bot. Your saved ZEVIX profile and participation records are associated by your Telegram numeric ID. Use /help to see commands, /results for published results, or /language to choose a language."
        if PUBLIC_BASE_URL and chat.get("type") == "private":
            keyboard = {"inline_keyboard": [[{"text": "Open ZEVIX Home", "web_app": {"url": PUBLIC_BASE_URL}}]]}
        elif PUBLIC_BASE_URL:
            keyboard = {"inline_keyboard": [[{"text": "Open ZEVIX Home", "url": PUBLIC_BASE_URL}]]}
        else:
            keyboard = None
        return await send_bot_message(token, int(chat_id), msg, keyboard)
    if command_token in {"/help", "/commands"}:
        msg = "/start — Start\n/help — Help\n/commands — List commands\n/settings — Settings\n/language — Language\n/results — Giveaway results and vote totals\n/winners — Confirmed winners"
        if is_owner:
            msg += "\n/newgiveaway — Create giveaway\n/mygiveaways — Your giveaways\n/participants — Participants\n/endgiveaway ID — End a giveaway"
        return await send_bot_message(token, int(chat_id), msg)
    if command_token == "/language":
        return await send_bot_message(token, int(chat_id), "Choose your interface language using the language selector inside the ZEVIX Mini App.")
    if command_token in {"/settings", "/newgiveaway"}:
        if command_token == "/newgiveaway" and not is_owner:
            return await send_bot_message(token, int(chat_id), "This command is available only to this bot's owner in private chat.")
        if not portal:
            return await send_bot_message(token, int(chat_id), "The ZEVIX portal URL has not been configured by the operator yet.")
        keyboard = {"inline_keyboard": [[{"text": "Open ZEVIX Creator", "url": portal}]]}
        return await send_bot_message(token, int(chat_id), "Open ZEVIX Creator to manage your giveaway campaign.", keyboard)
    if command_token in {"/results", "/winners"}:
        with db_conn() as db:
            query = "SELECT giveaway_id FROM giveaways WHERE discoverable=1 AND (status='ended' OR ends_at<=?)"
            params: list[Any] = [utc_now().isoformat()]
            if is_owner:
                query = "SELECT giveaway_id FROM giveaways WHERE creator_id=? AND (status='ended' OR ends_at<=?)"
                params = [bot_row["creator_id"], utc_now().isoformat()]
            query += " ORDER BY ends_at DESC LIMIT 1"
            latest = db.execute(query, params).fetchone()
        if not latest:
            return await send_bot_message(token, int(chat_id), "No published winner report is available yet.")
        report = result_report_data(latest["giveaway_id"], include_private_ids=is_owner)
        if not report:
            return await send_bot_message(token, int(chat_id), "Winner report not found.")
        msg = f"{report['giveaway']['title']}\nParticipants: {report['participants']}\nTotal votes: {report['total_votes']}\nWinners: {report['winner_count']}"
        for index, winner in enumerate(report["winners"][:10], 1):
            name = str(winner.get("display_name") or winner.get("username") or "Winner")[:80]
            votes = int(winner.get("votes_received") or 0)
            msg += f"\n{index}. {name} — {votes} votes"
        return await send_bot_message(token, int(chat_id), msg)
    if command_token in {"/mygiveaways", "/participants", "/endgiveaway"}:
        if not is_owner:
            return await send_bot_message(token, int(chat_id), "This command is available only to the bot owner in private chat.")
        if command_token == "/mygiveaways":
            with db_conn() as db:
                rows = db.execute("SELECT giveaway_id,title,status,participant_count FROM giveaways WHERE creator_id=? ORDER BY created_at DESC LIMIT 10", (bot_row["creator_id"],)).fetchall()
            if not rows:
                return await send_bot_message(token, int(chat_id), "You have no giveaway records yet.")
            msg = "Your recent giveaways:\n" + "\n".join(f"{r['giveaway_id']} · {r['title']} · {r['status']} · {r['participant_count']} entries" for r in rows)
            return await send_bot_message(token, int(chat_id), msg)
        if command_token == "/participants":
            if not args:
                return await send_bot_message(token, int(chat_id), "Usage: /participants GIVEAWAY_ID")
            with db_conn() as db:
                campaign = db.execute("SELECT title FROM giveaways WHERE giveaway_id=? AND creator_id=?", (args[0], bot_row["creator_id"])).fetchone()
                rows = db.execute("SELECT display_name,telegram_user_id,outcome FROM giveaway_participants WHERE giveaway_id=? ORDER BY joined_at DESC LIMIT 15", (args[0],)).fetchall() if campaign else []
            if not campaign:
                return await send_bot_message(token, int(chat_id), "Giveaway not found in your account.")
            msg = f"{campaign['title']} — latest participants:\n" + "\n".join(f"{r['display_name']} · ID {r['telegram_user_id']} · {r['outcome']}" for r in rows)
            return await send_bot_message(token, int(chat_id), msg or "No participants recorded yet.")
        if not args:
            return await send_bot_message(token, int(chat_id), "Usage: /endgiveaway GIVEAWAY_ID")
        with db_conn() as db:
            changed = db.execute("UPDATE giveaways SET status='ended' WHERE giveaway_id=? AND creator_id=? AND status IN ('live','scheduled')", (args[0], bot_row["creator_id"])).rowcount
        return await send_bot_message(token, int(chat_id), "Giveaway marked as ended. Review the result report in ZEVIX Creator." if changed else "Giveaway not found or it is already ended.")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    with db_conn() as db:
        db.execute("SELECT 1")
    return {"status": "ok", "service": "zevix-creator", "database": "ok", "telegram_id_detection_configured": bool(SYSTEM_BOT_TOKEN)}


@app.get("/api/config")
def public_config() -> dict[str, Any]:
    return {
        "telegram_id_detection_configured": bool(SYSTEM_BOT_TOKEN),
        "bot_username": SYSTEM_BOT_USERNAME,
        "identity_mode": "telegram_numeric_id_per_request",
        "login_sessions": False,
        "email_login": False,
        "translation_provider": "libretranslate" if TRANSLATION_API_URL else "not_configured",
        "translation_available": bool(TRANSLATION_API_URL),
    }


BUILT_IN_LANGUAGES = [
    {"code": "en", "name": "English"}, {"code": "hi", "name": "हिन्दी"},
    {"code": "es", "name": "Español"}, {"code": "fr", "name": "Français"},
    {"code": "de", "name": "Deutsch"}, {"code": "pt", "name": "Português"},
    {"code": "ar", "name": "العربية"}, {"code": "ru", "name": "Русский"},
    {"code": "bn", "name": "বাংলা"}, {"code": "ur", "name": "اردو"},
    {"code": "id", "name": "Bahasa Indonesia"}, {"code": "tr", "name": "Türkçe"},
    {"code": "zh", "name": "中文"}, {"code": "it", "name": "Italiano"},
    {"code": "ja", "name": "日本語"}, {"code": "ko", "name": "한국어"},
    {"code": "ta", "name": "தமிழ்"}, {"code": "te", "name": "తెలుగు"},
    {"code": "mr", "name": "मराठी"}, {"code": "pa", "name": "ਪੰਜਾਬੀ"},
]


@app.get("/api/translate/languages")
async def translation_languages() -> dict[str, Any]:
    if not TRANSLATION_API_URL:
        return {"provider": "not_configured", "available": False, "languages": [{"code": "en", "name": "English"}]}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(f"{TRANSLATION_API_URL}/languages")
            response.raise_for_status()
            languages = response.json()
        if not isinstance(languages, list):
            raise ValueError("Invalid language list")
        by_code = {str(item.get("code", "")).lower(): item for item in languages if isinstance(item, dict)}
        english = by_code.get("en")
        if not english:
            raise ValueError("Translation provider does not expose English as a source language")
        target_codes = {str(code).lower() for code in (english.get("targets") or [])}
        compact = [{"code": "en", "name": "English"}]
        for code in sorted(target_codes):
            item = by_code.get(code)
            if item:
                compact.append({"code": code, "name": str(item.get("name") or code.upper())})
        return {"provider": "libretranslate", "available": len(compact) > 1, "languages": compact[:250]}
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(503, "The translation service is not ready. Start the bundled LibreTranslate service and retry.") from exc


TRANSLATION_MEMORY_CACHE: dict[tuple[str, str], str] = {}


@app.post("/api/translate")
async def translate_interface(payload: TranslationRequest, request: Request) -> dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    enforce_translation_rate_limit(client_ip)
    target = payload.target_language.lower()
    if target == "en":
        return {"translations": payload.texts, "provider": "built_in"}
    if not TRANSLATION_API_URL:
        raise HTTPException(503, "Multilingual translation is not configured. Deploy the bundled LibreTranslate service.")
    if any(len(text) > 800 for text in payload.texts):
        raise HTTPException(413, "Each text segment must be 800 characters or less")

    results: list[str | None] = [None] * len(payload.texts)
    missing: list[str] = []
    missing_indexes: list[int] = []
    with db_conn() as db:
        for index, text in enumerate(payload.texts):
            key = (target, text)
            cached = TRANSLATION_MEMORY_CACHE.get(key)
            if cached is None:
                row = db.execute(
                    "SELECT translated_text FROM translation_cache WHERE target_language=? AND source_text=?",
                    (target, text),
                ).fetchone()
                cached = row["translated_text"] if row else None
            if cached is not None:
                results[index] = cached
                TRANSLATION_MEMORY_CACHE[key] = cached
            else:
                missing.append(text)
                missing_indexes.append(index)

    if missing:
        body: dict[str, Any] = {"q": missing, "source": "en", "target": target, "format": "text"}
        if TRANSLATION_API_KEY:
            body["api_key"] = TRANSLATION_API_KEY
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                response = await client.post(f"{TRANSLATION_API_URL}/translate", json=body)
                response.raise_for_status()
                provider_result = response.json()
            translated = provider_result.get("translatedText") if isinstance(provider_result, dict) else None
            if isinstance(translated, str) and len(missing) == 1:
                translated = [translated]
            if not isinstance(translated, list) or len(translated) != len(missing):
                raise ValueError("Translation provider returned an unexpected batch")
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(502, "Translation service failed for this language. Try again or choose a supported language.") from exc

        now = utc_now().isoformat()
        with db_conn() as db:
            for source, value, output_index in zip(missing, translated, missing_indexes):
                final_value = str(value or "").strip()
                if not final_value:
                    raise HTTPException(502, "Translation service returned an empty translation. Please retry.")
                results[output_index] = final_value
                TRANSLATION_MEMORY_CACHE[(target, source)] = final_value
                db.execute(
                    "INSERT INTO translation_cache(target_language,source_text,translated_text,updated_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(target_language,source_text) DO UPDATE SET translated_text=excluded.translated_text,updated_at=excluded.updated_at",
                    (target, source, final_value, now),
                )
    return {"translations": [value if value is not None else payload.texts[i] for i, value in enumerate(results)], "provider": "libretranslate"}

@app.get("/api/identity")
def telegram_identity(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """Return the profile resolved from Telegram's signed numeric ID; no ZEVIX session is created."""
    return {
        "creator_id": user["creator_id"],
        "telegram_user_id": user["telegram_user_id"],
        "first_name": user["first_name"],
        "username": user["username"],
        "profile_photo_url": user.get("profile_photo_url"),
        "created_at": user["created_at"],
        "premium_until": user["premium_until"],
        "is_premium": user["is_premium"],
        "is_master_owner": user["is_master_owner"],
        "theme_preference": user.get("theme_preference") or "auto",
        "identity_source": "verified_telegram_numeric_id",
        "zevix_login_session_created": False,
    }


def _discovery_links(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    bot_username = str(item.get("bot_username") or "").lstrip("@")
    channel_username = str(item.get("channel_username") or "").lstrip("@")
    item["join_url"] = (
        f"https://t.me/{bot_username}?start={item['giveaway_id']}"
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", bot_username) else None
    )
    item["channel_url"] = (
        f"https://t.me/{channel_username}"
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", channel_username) else None
    )
    return item


@app.get("/api/discovery/stats")
def discovery_stats() -> dict[str, int]:
    now = utc_now().isoformat()
    with db_conn() as db:
        live = db.execute("SELECT COUNT(*) FROM giveaways WHERE status='live' AND discoverable=1 AND (ends_at='' OR ends_at>?)", (now,)).fetchone()[0]
        channels = db.execute("SELECT COUNT(DISTINCT lower(channel_username)) FROM giveaways WHERE status='live' AND discoverable=1 AND (ends_at='' OR ends_at>?) AND channel_username!=''", (now,)).fetchone()[0]
        bots = db.execute("SELECT COUNT(DISTINCT lower(bot_username)) FROM giveaways WHERE status='live' AND discoverable=1 AND (ends_at='' OR ends_at>?)", (now,)).fetchone()[0]
    return {"live_giveaways": live, "channels": channels, "connected_bots": bots}


@app.get("/api/discovery/giveaways")
def discovery_giveaways(q: str = "", channel: str = "", limit: int = 60) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 100))
    now = utc_now().isoformat()
    sql = (
        "SELECT giveaway_id,bot_username,channel_username,channel_title,title,description,prize_label,"
        "ends_at,participant_count,max_winners,status FROM giveaways "
        "WHERE status='live' AND discoverable=1 AND (ends_at='' OR ends_at>?)"
    )
    params: list[Any] = [now]
    if q.strip():
        sql += " AND (lower(title) LIKE ? OR lower(description) LIKE ? OR lower(channel_username) LIKE ?)"
        needle = f"%{q.strip().lower()}%"
        params.extend([needle, needle, needle])
    if channel.strip():
        sql += " AND lower(channel_username)=?"
        params.append(channel.strip().lower().lstrip("@"))
    sql += " ORDER BY CASE WHEN ends_at='' THEN 1 ELSE 0 END ASC, ends_at ASC LIMIT ?"
    params.append(limit)
    with db_conn() as db:
        rows = db.execute(sql, params).fetchall()
    return [_discovery_links(row) for row in rows]


@app.get("/api/discovery/giveaways/{giveaway_id}")
def discovery_giveaway(giveaway_id: str) -> dict[str, Any]:
    """Return a preview only for currently public, live giveaways."""
    now = utc_now().isoformat()
    with db_conn() as db:
        row = db.execute(
            "SELECT giveaway_id,bot_username,channel_username,channel_title,title,description,prize_label,ends_at,"
            "participant_count,max_winners,status FROM giveaways "
            "WHERE giveaway_id=? AND discoverable=1 AND status='live' AND (ends_at='' OR ends_at>?)",
            (giveaway_id, now),
        ).fetchone()
    if not row:
        raise HTTPException(404, "This giveaway is not public, may have ended, or is unavailable.")
    return _discovery_links(row)


@app.get("/api/creator/overview")
def creator_overview(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    tg_id = user["telegram_user_id"]
    with db_conn() as db:
        bot = None
        if user["is_premium"]:
            bot = db.execute("SELECT username,status,created_at FROM bots WHERE creator_id=? AND status='active'", (user["creator_id"],)).fetchone()
        count = db.execute("SELECT COUNT(*) FROM giveaways WHERE creator_id=?", (user["creator_id"],)).fetchone()[0]
        participants = db.execute("SELECT COALESCE(SUM(participant_count),0) FROM giveaways WHERE creator_id=?", (user["creator_id"],)).fetchone()[0]
        joined = db.execute("SELECT COUNT(*) FROM giveaway_participants WHERE telegram_user_id=?", (tg_id,)).fetchone()[0]
        votes_received = db.execute(
            "SELECT COALESCE(SUM(CASE WHEN p.votes_version>0 THEN p.votes_received ELSE "
            "(SELECT COUNT(*) FROM giveaway_votes v WHERE v.giveaway_id=p.giveaway_id "
            "AND v.candidate_telegram_user_id=p.telegram_user_id) END),0) "
            "FROM giveaway_participants p WHERE p.telegram_user_id=?",
            (tg_id,),
        ).fetchone()[0]
        votes_cast = db.execute(
            "SELECT COUNT(*) FROM giveaway_votes WHERE voter_telegram_user_id=?", (tg_id,)
        ).fetchone()[0]
        live_hosted = db.execute(
            "SELECT COUNT(*) FROM giveaways WHERE creator_id=? AND status='live' AND ends_at>?",
            (user["creator_id"], utc_now().isoformat()),
        ).fetchone()[0]
    return {
        "creator_id": user["creator_id"],
        "bot": dict(bot) if bot else None,
        "giveaways_created": int(count),
        "live_giveaways": int(live_hosted),
        "tracked_participations": int(participants),
        "joined_giveaways": int(joined),
        "votes_received": int(votes_received),
        "votes_cast": int(votes_cast),
        "is_premium": user["is_premium"],
        "premium_until": user["premium_until"],
    }


@app.get("/api/creator/profile")
def creator_profile(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """Return the signed-in user's Telegram profile and ZEVIX membership details."""
    return {
        "creator_id": user["creator_id"],
        "telegram_user_id": user["telegram_user_id"],
        "first_name": user["first_name"],
        "username": user["username"],
        "profile_photo_url": user.get("profile_photo_url"),
        "created_at": user["created_at"],
        "premium_until": user["premium_until"],
        "is_premium": user["is_premium"],
        "is_master_owner": user["is_master_owner"],
        "theme_preference": user.get("theme_preference") or "auto",
        "identity_source": "verified_telegram_numeric_id",
        "zevix_login_session_created": False,
    }


@app.get("/api/creator/participations")
def creator_participations(
    user: dict[str, Any] = Depends(current_user),
    limit: int = 10,
    offset: int = 0,
) -> dict[str, Any]:
    """Return only the signed-in user's own giveaway entries and vote totals."""
    limit = max(1, min(limit, 30))
    offset = max(0, offset)
    tg_id = user["telegram_user_id"]
    with db_conn() as db:
        stats = db.execute(
            "SELECT COUNT(*) AS participated, "
            "SUM(CASE WHEN outcome='won' THEN 1 ELSE 0 END) AS wins, "
            "SUM(CASE WHEN outcome='not_won' THEN 1 ELSE 0 END) AS not_won, "
            "SUM(CASE WHEN outcome='pending' THEN 1 ELSE 0 END) AS pending "
            "FROM giveaway_participants WHERE telegram_user_id=?", (tg_id,)
        ).fetchone()
        vote_total = db.execute(
            "SELECT COALESCE(SUM(CASE WHEN p.votes_version>0 THEN p.votes_received ELSE "
            "(SELECT COUNT(*) FROM giveaway_votes v WHERE v.giveaway_id=p.giveaway_id "
            "AND v.candidate_telegram_user_id=p.telegram_user_id) END),0) "
            "FROM giveaway_participants p WHERE p.telegram_user_id=?",
            (tg_id,),
        ).fetchone()[0]
        total = int(stats["participated"] or 0)
        rows = db.execute(
            "SELECT p.participant_id,p.giveaway_id,p.display_name,p.name_moderation_status,p.outcome,p.joined_at,p.eligible_voter_count,p.is_disqualified, "
            "p.votes_version,g.title,g.channel_username,g.bot_username,g.ends_at,g.status,g.voting_visibility,g.max_winners, "
            "CASE WHEN p.votes_version>0 THEN p.votes_received ELSE "
            "(SELECT COUNT(*) FROM giveaway_votes v WHERE v.giveaway_id=p.giveaway_id AND v.candidate_telegram_user_id=p.telegram_user_id) END AS votes_received, "
            "(SELECT COUNT(*) FROM giveaway_votes v JOIN giveaway_participants vp ON vp.giveaway_id=v.giveaway_id AND vp.telegram_user_id=v.voter_telegram_user_id "
            "WHERE v.giveaway_id=p.giveaway_id AND v.candidate_telegram_user_id=p.telegram_user_id AND v.voter_visible=1 AND vp.name_moderation_status='approved') AS named_votes, "
            "(SELECT COUNT(*) FROM giveaway_votes v WHERE v.giveaway_id=p.giveaway_id AND v.candidate_telegram_user_id=p.telegram_user_id AND v.is_anonymous=1) AS anonymous_votes, "
            "(SELECT COUNT(*) FROM giveaway_votes v WHERE v.giveaway_id=p.giveaway_id AND v.candidate_telegram_user_id=p.telegram_user_id AND v.is_anonymous=0 AND (v.voter_visible=0 OR NOT EXISTS(SELECT 1 FROM giveaway_participants vp WHERE vp.giveaway_id=v.giveaway_id AND vp.telegram_user_id=v.voter_telegram_user_id AND vp.name_moderation_status='approved'))) AS hidden_voter_count "
            "FROM giveaway_participants p JOIN giveaways g ON g.giveaway_id=p.giveaway_id "
            "WHERE p.telegram_user_id=? ORDER BY p.joined_at DESC LIMIT ? OFFSET ?", (tg_id, limit, offset)
        ).fetchall()
        standings_by_giveaway = {
            row["giveaway_id"]: participant_standing(
                db, row["giveaway_id"], tg_id, row["max_winners"]
            )
            for row in rows
        }
    items=[]
    for row in rows:
        item=dict(row)
        eligible=item.get("eligible_voter_count")
        item["anonymous_votes"]=int(item.get("anonymous_votes") or 0)
        item["hidden_voter_count"]=int(item.get("hidden_voter_count") or 0)
        item["not_voted_count"]=max(0,int(eligible)-int(item["votes_received"])) if eligible is not None else None
        item["max_winners"] = int(item.get("max_winners") or 1)
        item["is_disqualified"] = bool(item.get("is_disqualified"))
        item["standing"] = standings_by_giveaway.get(item["giveaway_id"])
        items.append(item)
    return {
        "stats": {
            "participated": total,
            "wins": int(stats["wins"] or 0),
            "not_won": int(stats["not_won"] or 0),
            "pending": int(stats["pending"] or 0),
            "votes_received": int(vote_total or 0),
        },
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }


@app.get("/api/creator/participations/{giveaway_id}/votes")
def creator_participation_votes(giveaway_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """Voter details are available only inside a giveaway the current user entered."""
    tg_id = user["telegram_user_id"]
    with db_conn() as db:
        participation = db.execute(
            "SELECT p.telegram_user_id,p.display_name,p.outcome,p.eligible_voter_count,p.joined_at, "
            "g.giveaway_id,g.title,g.channel_username,g.voting_visibility "
            "FROM giveaway_participants p JOIN giveaways g ON g.giveaway_id=p.giveaway_id "
            "WHERE p.giveaway_id=? AND p.telegram_user_id=?", (giveaway_id, tg_id)
        ).fetchone()
        if not participation:
            raise HTTPException(404, "This giveaway is not part of your participation history")
        totals = db.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN is_anonymous=1 THEN 1 ELSE 0 END) AS anonymous, "
            "SUM(CASE WHEN is_anonymous=0 AND voter_visible=1 AND EXISTS(SELECT 1 FROM giveaway_participants vp "
            "WHERE vp.giveaway_id=giveaway_votes.giveaway_id AND vp.telegram_user_id=giveaway_votes.voter_telegram_user_id "
            "AND vp.name_moderation_status='approved') THEN 1 ELSE 0 END) AS approved_named, "
            "SUM(CASE WHEN is_anonymous=0 AND (voter_visible=0 OR NOT EXISTS(SELECT 1 FROM giveaway_participants vp "
            "WHERE vp.giveaway_id=giveaway_votes.giveaway_id AND vp.telegram_user_id=giveaway_votes.voter_telegram_user_id "
            "AND vp.name_moderation_status='approved')) THEN 1 ELSE 0 END) AS hidden_named "
            "FROM giveaway_votes WHERE giveaway_id=? AND candidate_telegram_user_id=?", (giveaway_id, tg_id)
        ).fetchone()
        voters = db.execute(
            "SELECT v.voter_display_name,v.voter_username,v.voter_telegram_user_id,v.voter_profile_photo_url,v.created_at "
            "FROM giveaway_votes v JOIN giveaway_participants vp ON vp.giveaway_id=v.giveaway_id "
            "AND vp.telegram_user_id=v.voter_telegram_user_id "
            "WHERE v.giveaway_id=? AND v.candidate_telegram_user_id=? AND v.voter_visible=1 "
            "AND v.is_anonymous=0 AND vp.name_moderation_status='approved' "
            "ORDER BY v.created_at DESC LIMIT 100", (giveaway_id, tg_id)
        ).fetchall()
    total_votes=int(totals["total"] or 0)
    named_votes=int(totals["approved_named"] or 0)
    anonymous_votes=int(totals["anonymous"] or 0)
    hidden_named=int(totals["hidden_named"] or 0)
    eligible=participation["eligible_voter_count"]
    return {
        "giveaway": {
            "giveaway_id": participation["giveaway_id"], "title": participation["title"],
            "channel_username": participation["channel_username"], "outcome": participation["outcome"],
            "joined_at": participation["joined_at"], "voting_visibility": participation["voting_visibility"],
        },
        "votes_received": total_votes,
        "named_votes": named_votes,
        "anonymous_votes": anonymous_votes,
        "hidden_voter_count": hidden_named,
        "eligible_voter_count": eligible,
        "not_voted_count": max(0,int(eligible)-total_votes) if eligible is not None else None,
        "voter_identity_available": bool(voters),
        "voters": [dict(row) for row in voters],
        "privacy_note": "Only non-anonymous votes from users whose display names have been approved are listed. Rejected, pending-review, and unverified names are hidden while their valid vote totals remain counted. Anonymous votes remain aggregate-only.",
    }


def require_event_ingest_key(x_zevix_ingest_key: str | None = Header(default=None, alias="X-ZEVIX-INGEST-KEY")) -> None:
    if not EVENT_INGEST_KEY:
        raise HTTPException(503, "Internal event ingestion is not configured")
    if not x_zevix_ingest_key or not hmac.compare_digest(x_zevix_ingest_key, EVENT_INGEST_KEY):
        raise HTTPException(401, "Invalid event ingestion credential")


@app.post("/api/internal/users/{telegram_user_id}/premium")
def ingest_premium_access(
    telegram_user_id: str,
    payload: PremiumSyncEvent,
    _: None = Depends(require_event_ingest_key),
) -> dict[str, Any]:
    """Project Bot Premium changes into the Mini App's entitlement cache."""
    if telegram_user_id != payload.telegram_user_id:
        raise HTTPException(400, "Telegram user ID does not match the event path")
    normalized_expiry = None
    if payload.premium_until:
        try:
            value = datetime.fromisoformat(payload.premium_until.replace("Z", "+00:00"))
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            normalized_expiry = value.astimezone(timezone.utc).isoformat()
        except ValueError as exc:
            raise HTTPException(422, "premium_until must be a valid ISO-8601 datetime") from exc

    sync_telegram_user_profile({
        "id": int(telegram_user_id),
        "first_name": payload.first_name or "Telegram user",
        "username": payload.username,
    })
    changed = False
    with db_conn() as db:
        row = db.execute(
            "SELECT creator_id,premium_until FROM creators WHERE telegram_user_id=?",
            (telegram_user_id,),
        ).fetchone()
        if not row:
            raise HTTPException(500, "Creator identity could not be initialized")
        changed = row["premium_until"] != normalized_expiry
        db.execute(
            "UPDATE creators SET premium_until=?,premium_source='bot' WHERE telegram_user_id=?",
            (normalized_expiry, telegram_user_id),
        )
        if changed:
            active = bool(normalized_expiry and normalized_expiry > utc_now().isoformat())
            insert_notification(
                db,
                telegram_user_id,
                "premium",
                "Premium access updated",
                (
                    f"Your ZEVIX Premium is active until {normalized_expiry[:10]}."
                    if active else
                    "Your ZEVIX Premium access is no longer active."
                ),
            )
    if changed:
        log_audit("telegram_bot", "bot_premium_projection_updated", telegram_user_id, {"premium_active": bool(normalized_expiry and normalized_expiry > utc_now().isoformat())})
    return {"ok": True, "telegram_user_id": telegram_user_id, "premium_until": normalized_expiry, "changed": changed}


@app.post("/api/internal/giveaways/{giveaway_id}")
def ingest_campaign(
    giveaway_id: str,
    payload: CampaignSyncEvent,
    _: None = Depends(require_event_ingest_key),
) -> dict[str, Any]:
    """Upsert the bot's authoritative campaign metadata into Creator's read projection."""
    tg_id = payload.host_telegram_user_id
    sync_telegram_user_profile({
        "id": int(tg_id),
        "first_name": payload.host_first_name or "Telegram creator",
        "username": payload.host_username,
    })
    with db_conn() as db:
        owner = db.execute("SELECT creator_id FROM creators WHERE telegram_user_id=?", (tg_id,)).fetchone()
        if not owner:
            raise HTTPException(500, "Creator identity could not be initialized")
        creator_id = owner["creator_id"]
        status_value = str(payload.status or "live").lower()
        status_value = "ended" if status_value in {"ended", "complete", "completed"} else "live"
        created_at = payload.created_at or utc_now().isoformat()
        existing = db.execute("SELECT giveaway_id FROM giveaways WHERE giveaway_id=?", (giveaway_id,)).fetchone()
        if existing:
            db.execute(
                "UPDATE giveaways SET creator_id=?,bot_username=?,channel_username=?,title=?,description=?,prize_label=?,"
                "ends_at=?,status=?,channel_id=?,channel_title=?,host_telegram_user_id=?,multi_vote_enabled=?,allow_self_vote=?,"
                "discoverable=COALESCE(visibility_override,?) WHERE giveaway_id=?",
                (
                    creator_id, payload.bot_username.lstrip("@"), payload.channel_username.lstrip("@"),
                    payload.title, payload.description, payload.prize_label, payload.ends_at,
                    status_value, payload.channel_id, payload.channel_title, tg_id,
                    int(payload.multi_vote_enabled), int(payload.allow_self_vote), int(payload.discoverable), giveaway_id,
                ),
            )
        else:
            db.execute(
                "INSERT INTO giveaways(giveaway_id,creator_id,bot_username,channel_username,title,description,prize_label,"
                "ends_at,status,participant_count,discoverable,created_at,channel_id,channel_title,host_telegram_user_id,multi_vote_enabled,allow_self_vote) "
                "VALUES(?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,?,?)",
                (
                    giveaway_id, creator_id, payload.bot_username.lstrip("@"), payload.channel_username.lstrip("@"),
                    payload.title, payload.description, payload.prize_label, payload.ends_at, status_value,
                    int(payload.discoverable), created_at, payload.channel_id, payload.channel_title, tg_id,
                    int(payload.multi_vote_enabled), int(payload.allow_self_vote),
                ),
            )
        db.execute(
            "UPDATE giveaways SET max_winners=? WHERE giveaway_id=?",
            (payload.max_winners, giveaway_id),
        )
        count = db.execute(
            "SELECT COUNT(*) FROM giveaway_participants WHERE giveaway_id=? AND name_moderation_status='approved'",
            (giveaway_id,),
        ).fetchone()[0]
        db.execute("UPDATE giveaways SET participant_count=? WHERE giveaway_id=?", (int(count), giveaway_id))
    return {"ok": True, "giveaway_id": giveaway_id, "creator_id": creator_id}


@app.post("/api/internal/channels")
def ingest_channel(payload: ChannelSyncEvent, _: None = Depends(require_event_ingest_key)) -> dict[str, Any]:
    """Project a Telegram-verified channel association into Creator."""
    tg_id = payload.owner_telegram_user_id
    sync_telegram_user_profile({
        "id": int(tg_id),
        "first_name": payload.owner_first_name or "Telegram creator",
        "username": payload.owner_username,
    })
    now = utc_now().isoformat()
    with db_conn() as db:
        owner = db.execute("SELECT creator_id FROM creators WHERE telegram_user_id=?", (tg_id,)).fetchone()
        if not owner:
            raise HTTPException(500, "Creator identity could not be initialized")
        db.execute(
            "INSERT INTO creator_channels(channel_record_id,creator_id,chat_id,username,title,chat_type,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(creator_id,chat_id) DO UPDATE SET "
            "channel_record_id=excluded.channel_record_id,username=excluded.username,title=excluded.title,"
            "chat_type=excluded.chat_type,status=excluded.status,updated_at=excluded.updated_at",
            (payload.channel_record_id, owner["creator_id"], payload.chat_id, payload.username,
             payload.title, payload.chat_type, payload.status, now, now),
        )
    return {"ok": True, "status": payload.status}




@app.post("/api/internal/tracked-chats")
def ingest_tracked_chat(payload: TrackedChatEvent, _: None = Depends(require_event_ingest_key)) -> dict[str, Any]:
    """Upsert a chat observed through the Bot's own my_chat_member updates."""
    with db_conn() as db:
        db.execute(
            "INSERT INTO tracked_chats(chat_id,chat_type,title,username,bot_status,bot_is_present,bot_is_admin,"
            "member_count,permissions_json,last_observed_at,last_actor_telegram_user_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
            "chat_type=excluded.chat_type,title=excluded.title,username=excluded.username,bot_status=excluded.bot_status,"
            "bot_is_present=excluded.bot_is_present,bot_is_admin=excluded.bot_is_admin,member_count=excluded.member_count,"
            "permissions_json=excluded.permissions_json,last_observed_at=excluded.last_observed_at,"
            "last_actor_telegram_user_id=excluded.last_actor_telegram_user_id",
            (
                payload.chat_id,payload.chat_type,payload.title,payload.username,payload.bot_status,
                int(payload.bot_is_present),int(payload.bot_is_admin),payload.member_count,
                json.dumps(payload.permissions,separators=(",",":")),payload.last_observed_at,
                payload.last_actor_telegram_user_id,
            ),
        )
    return {"ok": True, "chat_id": payload.chat_id, "bot_is_present": payload.bot_is_present, "bot_is_admin": payload.bot_is_admin}


@app.post("/api/internal/giveaways/{giveaway_id}/participants")
def ingest_participant(giveaway_id: str, payload: ParticipantEvent, _: None = Depends(require_event_ingest_key)) -> dict[str, Any]:
    now = utc_now().isoformat()
    photo = payload.profile_photo_url if payload.profile_photo_url and payload.profile_photo_url.startswith("https://") else None
    with db_conn() as db:
        exists = db.execute("SELECT giveaway_id FROM giveaways WHERE giveaway_id=?", (giveaway_id,)).fetchone()
        if not exists:
            raise HTTPException(404, "Giveaway not found")
        previous = db.execute(
            "SELECT outcome FROM giveaway_participants WHERE giveaway_id=? AND telegram_user_id=?",
            (giveaway_id, payload.telegram_user_id),
        ).fetchone()
        previous_outcome = previous["outcome"] if previous else None
        db.execute(
            "INSERT INTO giveaway_participants(participant_id,giveaway_id,telegram_user_id,display_name,username,profile_photo_url,outcome,eligible_voter_count,joined_at,name_moderation_status,is_disqualified) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,COALESCE(?,0)) ON CONFLICT(giveaway_id,telegram_user_id) DO UPDATE SET "
            "display_name=excluded.display_name,username=excluded.username,profile_photo_url=excluded.profile_photo_url, "
            "outcome=excluded.outcome,eligible_voter_count=COALESCE(excluded.eligible_voter_count,giveaway_participants.eligible_voter_count), "
            "name_moderation_status=excluded.name_moderation_status,"
            "is_disqualified=CASE WHEN ? IS NULL THEN giveaway_participants.is_disqualified ELSE excluded.is_disqualified END",
            (str(uuid.uuid4()), giveaway_id, payload.telegram_user_id, payload.display_name, payload.username, photo,
             payload.outcome, payload.eligible_voter_count, now, payload.name_moderation_status,
             int(payload.is_disqualified) if payload.is_disqualified is not None else None,
             int(payload.is_disqualified) if payload.is_disqualified is not None else None),
        )
        count = db.execute(
            "SELECT COUNT(*) FROM giveaway_participants WHERE giveaway_id=? AND name_moderation_status='approved'",
            (giveaway_id,),
        ).fetchone()[0]
        db.execute("UPDATE giveaways SET participant_count=? WHERE giveaway_id=?", (int(count), giveaway_id))
        if payload.outcome in {"won", "not_won"} and previous_outcome != payload.outcome:
            insert_notification(
                db,
                payload.telegram_user_id,
                "giveaway_result",
                "Giveaway result updated",
                "A giveaway you entered has a new result.",
                giveaway_id,
            )
    return {"ok": True, "giveaway_id": giveaway_id, "participant_user_id": payload.telegram_user_id}


@app.post("/api/internal/giveaways/{giveaway_id}/participant-votes")
def ingest_participant_vote_snapshot(
    giveaway_id: str,
    payload: ParticipantVotesSnapshot,
    _: None = Depends(require_event_ingest_key),
) -> dict[str, Any]:
    """Apply a versioned authoritative Bot vote total, including manual/deducted votes."""
    with db_conn() as db:
        db.execute("BEGIN IMMEDIATE")
        participant = db.execute(
            "SELECT participant_id,votes_received,votes_version FROM giveaway_participants "
            "WHERE giveaway_id=? AND telegram_user_id=?",
            (giveaway_id, payload.telegram_user_id),
        ).fetchone()
        if participant is None:
            raise HTTPException(404, "Participant not found")
        current_version = int(participant["votes_version"] or 0)
        current_total = int(participant["votes_received"] or 0)
        if payload.votes_version <= current_version:
            return {
                "ok": True,
                "stale": True,
                "votes_received": current_total,
                "votes_version": current_version,
            }
        duplicate = db.execute(
            "SELECT event_id FROM ingested_events WHERE event_id=?",
            (payload.event_id,),
        ).fetchone()
        if duplicate:
            return {
                "ok": True,
                "duplicate_event": True,
                "votes_received": current_total,
                "votes_version": current_version,
            }
        db.execute(
            "UPDATE giveaway_participants SET votes_received=?,votes_version=? "
            "WHERE giveaway_id=? AND telegram_user_id=? AND votes_version<?",
            (
                payload.votes_received,
                payload.votes_version,
                giveaway_id,
                payload.telegram_user_id,
                payload.votes_version,
            ),
        )
        db.execute(
            "INSERT INTO ingested_events(event_id,event_type,received_at) VALUES(?,?,?)",
            (payload.event_id, "participant_vote_snapshot", utc_now().isoformat()),
        )
    return {
        "ok": True,
        "stale": False,
        "votes_received": payload.votes_received,
        "votes_version": payload.votes_version,
    }


@app.post("/api/internal/giveaways/{giveaway_id}/votes")
def ingest_vote(giveaway_id: str, payload: VoteEvent, _: None = Depends(require_event_ingest_key)) -> dict[str, Any]:
    now = utc_now().isoformat()
    if not payload.is_anonymous and not payload.voter_telegram_user_id:
        raise HTTPException(422, "A non-anonymous vote must include the voter's Telegram ID")
    with db_conn() as db:
        db.execute("BEGIN IMMEDIATE")
        if payload.event_id:
            duplicate_event = db.execute(
                "SELECT event_id FROM ingested_events WHERE event_id=?", (payload.event_id,)
            ).fetchone()
            if duplicate_event:
                current_total = db.execute(
                    "SELECT COUNT(*) FROM giveaway_votes WHERE giveaway_id=? AND candidate_telegram_user_id=?",
                    (giveaway_id, payload.candidate_telegram_user_id),
                ).fetchone()[0]
                return {"ok": True, "duplicate_event": True, "votes_received": int(current_total)}
        campaign = db.execute(
            "SELECT multi_vote_enabled,allow_self_vote FROM giveaways WHERE giveaway_id=?", (giveaway_id,)
        ).fetchone()
        if not campaign:
            raise HTTPException(404, "Giveaway not found")
        candidate = db.execute(
            "SELECT telegram_user_id FROM giveaway_participants WHERE giveaway_id=? AND telegram_user_id=?",
            (giveaway_id, payload.candidate_telegram_user_id),
        ).fetchone()
        if not candidate:
            raise HTTPException(404, "Vote recipient is not a participant in this giveaway")
        if (
            not payload.is_anonymous
            and payload.voter_telegram_user_id == payload.candidate_telegram_user_id
            and not bool(campaign["allow_self_vote"])
        ):
            raise HTTPException(400, "A participant cannot be recorded as their own voter")

        # The bot-created campaign record is authoritative. The caller may
        # not override a published campaign's voting rule in an event payload.
        multi_enabled = bool(campaign["multi_vote_enabled"])
        anonymous = bool(payload.is_anonymous)
        voter_id = None if anonymous else payload.voter_telegram_user_id
        photo = payload.voter_profile_photo_url if payload.voter_profile_photo_url and payload.voter_profile_photo_url.startswith("https://") else None
        if voter_id:
            duplicate_sql = (
                "SELECT vote_id,candidate_telegram_user_id,vote_version FROM giveaway_votes WHERE giveaway_id=? AND voter_telegram_user_id=? AND multi_vote_enabled=0"
                if not multi_enabled else
                "SELECT vote_id,candidate_telegram_user_id,vote_version FROM giveaway_votes WHERE giveaway_id=? AND candidate_telegram_user_id=? AND voter_telegram_user_id=? AND multi_vote_enabled=1"
            )
            duplicate_params = (giveaway_id, voter_id) if not multi_enabled else (giveaway_id, payload.candidate_telegram_user_id, voter_id)
            prior = db.execute(duplicate_sql, duplicate_params).fetchone()
            if prior:
                if not multi_enabled:
                    current_version = int(prior["vote_version"] or 1)
                    incoming_version = max(1, int(payload.vote_version or 1))
                    if incoming_version <= current_version:
                        if payload.event_id:
                            db.execute(
                                "INSERT OR IGNORE INTO ingested_events(event_id,event_type,received_at) VALUES(?,?,?)",
                                (payload.event_id, "vote_stale", now),
                            )
                        current_total = db.execute(
                            "SELECT COUNT(*) FROM giveaway_votes WHERE giveaway_id=? AND candidate_telegram_user_id=?",
                            (giveaway_id, payload.candidate_telegram_user_id),
                        ).fetchone()[0]
                        return {
                            "ok": True,
                            "stale": True,
                            "votes_received": int(current_total),
                            "vote_version": current_version,
                        }

                    previous_candidate_id = str(prior["candidate_telegram_user_id"])
                    next_event_id = payload.event_id or uuid.uuid4().hex
                    db.execute(
                        "UPDATE giveaway_votes SET candidate_telegram_user_id=?,event_id=?,vote_version=?,"
                        "voter_display_name=COALESCE(?,voter_display_name),"
                        "voter_username=COALESCE(?,voter_username),"
                        "voter_profile_photo_url=COALESCE(?,voter_profile_photo_url) "
                        "WHERE vote_id=?",
                        (
                            payload.candidate_telegram_user_id,
                            next_event_id,
                            incoming_version,
                            payload.voter_display_name,
                            payload.voter_username,
                            photo,
                            prior["vote_id"],
                        ),
                    )
                    if payload.event_id:
                        db.execute(
                            "INSERT OR IGNORE INTO ingested_events(event_id,event_type,received_at) VALUES(?,?,?)",
                            (payload.event_id, "vote_switched", now),
                        )
                    if previous_candidate_id != payload.candidate_telegram_user_id:
                        insert_notification(
                            db,
                            payload.candidate_telegram_user_id,
                            "vote",
                            "A vote moved to your entry",
                            "A voter switched their vote to your approved entry.",
                            giveaway_id,
                        )
                    visibility_rows = db.execute(
                        "SELECT is_anonymous FROM giveaway_votes WHERE giveaway_id=?",
                        (giveaway_id,),
                    ).fetchall()
                    vis_values = {bool(row["is_anonymous"]) for row in visibility_rows}
                    visibility = "mixed" if len(vis_values) > 1 else ("anonymous" if True in vis_values else "named")
                    db.execute("UPDATE giveaways SET voting_visibility=? WHERE giveaway_id=?", (visibility, giveaway_id))
                    current_total = db.execute(
                        "SELECT COUNT(*) FROM giveaway_votes WHERE giveaway_id=? AND candidate_telegram_user_id=?",
                        (giveaway_id, payload.candidate_telegram_user_id),
                    ).fetchone()[0]
                    return {
                        "ok": True,
                        "vote_switched": previous_candidate_id != payload.candidate_telegram_user_id,
                        "votes_received": int(current_total),
                        "vote_version": incoming_version,
                    }

                # Multi ON keeps its existing duplicate protection.
                if payload.voter_display_name or payload.voter_username or photo:
                    db.execute(
                        "UPDATE giveaway_votes SET voter_display_name=COALESCE(?,voter_display_name),"
                        "voter_username=COALESCE(?,voter_username),"
                        "voter_profile_photo_url=COALESCE(?,voter_profile_photo_url) "
                        "WHERE giveaway_id=? AND voter_telegram_user_id=? AND candidate_telegram_user_id=?",
                        (
                            payload.voter_display_name,
                            payload.voter_username,
                            photo,
                            giveaway_id,
                            voter_id,
                            payload.candidate_telegram_user_id,
                        ),
                    )
                if payload.event_id:
                    db.execute(
                        "INSERT OR IGNORE INTO ingested_events(event_id,event_type,received_at) VALUES(?,?,?)",
                        (payload.event_id, "vote_duplicate", now),
                    )
                current_total = db.execute(
                    "SELECT COUNT(*) FROM giveaway_votes WHERE giveaway_id=? AND candidate_telegram_user_id=?",
                    (giveaway_id, payload.candidate_telegram_user_id),
                ).fetchone()[0]
                return {"ok": True, "duplicate_vote": True, "votes_received": int(current_total)}

        event_id = payload.event_id or uuid.uuid4().hex
        try:
            db.execute(
                "INSERT INTO giveaway_votes(vote_id,giveaway_id,candidate_telegram_user_id,voter_telegram_user_id,"
                "voter_display_name,voter_username,voter_profile_photo_url,voter_visible,is_anonymous,created_at,event_id,multi_vote_enabled,vote_version) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    str(uuid.uuid4()), giveaway_id, payload.candidate_telegram_user_id, voter_id,
                    None if anonymous else payload.voter_display_name,
                    None if anonymous else payload.voter_username,
                    photo, int(not anonymous), int(anonymous), now, event_id, int(multi_enabled),
                    max(1, int(payload.vote_version or 1)),
                ),
            )
        except sqlite3.IntegrityError:
            if payload.event_id:
                db.execute(
                    "INSERT OR IGNORE INTO ingested_events(event_id,event_type,received_at) VALUES(?,?,?)",
                    (payload.event_id, "vote_duplicate", now),
                )
            current_total = db.execute(
                "SELECT COUNT(*) FROM giveaway_votes WHERE giveaway_id=? AND candidate_telegram_user_id=?",
                (giveaway_id, payload.candidate_telegram_user_id),
            ).fetchone()[0]
            return {"ok": True, "duplicate_vote": True, "votes_received": int(current_total)}

        if payload.event_id:
            db.execute(
                "INSERT OR IGNORE INTO ingested_events(event_id,event_type,received_at) VALUES(?,?,?)",
                (payload.event_id, "vote", now),
            )
        insert_notification(
            db,
            payload.candidate_telegram_user_id,
            "vote",
            "New vote received",
            "Your approved entry has received a new vote.",
            giveaway_id,
        )
        vis = db.execute(
            "SELECT is_anonymous FROM giveaway_votes WHERE giveaway_id=?",
            (giveaway_id,),
        ).fetchall()
        vis_values = {bool(row["is_anonymous"]) for row in vis}
        visibility = "mixed" if len(vis_values) > 1 else ("anonymous" if True in vis_values else "named")
        db.execute("UPDATE giveaways SET voting_visibility=? WHERE giveaway_id=?", (visibility, giveaway_id))
        total = db.execute(
            "SELECT COUNT(*) FROM giveaway_votes WHERE giveaway_id=? AND candidate_telegram_user_id=?",
            (giveaway_id, payload.candidate_telegram_user_id),
        ).fetchone()[0]
    return {"ok": True, "votes_received": int(total), "identity_recorded": not anonymous}


@app.get("/api/creator/my-votes")
def creator_my_votes(
    user: dict[str, Any] = Depends(current_user),
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Return this Telegram user’s own vote history, not votes received by their entry."""
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    with db_conn() as db:
        rows = db.execute(
            "SELECT v.vote_id,v.giveaway_id,v.created_at,v.multi_vote_enabled,"
            "g.title,g.status AS giveaway_status,g.ends_at,g.bot_username,g.channel_username,"
            "CASE WHEN p.name_moderation_status='approved' THEN p.display_name ELSE 'Entry name hidden' END AS candidate_display_name,"
            "CASE WHEN p.name_moderation_status='approved' THEN p.username ELSE NULL END AS candidate_username "
            "FROM giveaway_votes v JOIN giveaways g ON g.giveaway_id=v.giveaway_id "
            "LEFT JOIN giveaway_participants p ON p.giveaway_id=v.giveaway_id AND p.telegram_user_id=v.candidate_telegram_user_id "
            "WHERE v.voter_telegram_user_id=? ORDER BY v.created_at DESC LIMIT ? OFFSET ?",
            (user["telegram_user_id"], limit, offset),
        ).fetchall()
        total = db.execute(
            "SELECT COUNT(*) FROM giveaway_votes WHERE voter_telegram_user_id=?",
            (user["telegram_user_id"],),
        ).fetchone()[0]
    return {
        "items": [dict(row) for row in rows],
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(rows) < int(total),
    }


@app.get("/api/creator/inbox")
def creator_inbox(
    user: dict[str, Any] = Depends(current_user),
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    tg_id = user["telegram_user_id"]
    with db_conn() as db:
        rows = db.execute(
            "SELECT notification_id,kind,title,message,giveaway_id,is_read,created_at,read_at "
            "FROM notifications WHERE telegram_user_id=? ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (tg_id, limit, offset),
        ).fetchall()
        unread = db.execute(
            "SELECT COUNT(*) FROM notifications WHERE telegram_user_id=? AND is_read=0",
            (tg_id,),
        ).fetchone()[0]
        total = db.execute(
            "SELECT COUNT(*) FROM notifications WHERE telegram_user_id=?",
            (tg_id,),
        ).fetchone()[0]
    return {
        "items": [dict(row) for row in rows],
        "unread_count": int(unread),
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(rows) < int(total),
    }


@app.post("/api/creator/inbox/{notification_id}/read")
def creator_mark_notification_read(
    notification_id: str,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    with db_conn() as db:
        result = db.execute(
            "UPDATE notifications SET is_read=1,read_at=? "
            "WHERE notification_id=? AND telegram_user_id=?",
            (utc_now().isoformat(), notification_id, user["telegram_user_id"]),
        )
        if result.rowcount == 0:
            raise HTTPException(404, "Notification not found")
    return {"ok": True, "notification_id": notification_id, "is_read": True}


@app.post("/api/creator/inbox/read-all")
def creator_mark_all_notifications_read(
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    with db_conn() as db:
        result = db.execute(
            "UPDATE notifications SET is_read=1,read_at=? WHERE telegram_user_id=? AND is_read=0",
            (utc_now().isoformat(), user["telegram_user_id"]),
        )
    return {"ok": True, "updated": int(result.rowcount)}


@app.put("/api/creator/preferences")
def creator_update_preferences(
    payload: ThemePreferenceUpdate,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    with db_conn() as db:
        db.execute(
            "UPDATE creators SET theme_preference=? WHERE creator_id=?",
            (payload.theme, user["creator_id"]),
        )
    return {"ok": True, "theme": payload.theme}


@app.get("/api/creator/channels")
def creator_channels(user: dict[str, Any] = Depends(current_user)) -> list[dict[str, Any]]:
    with db_conn() as db:
        rows = db.execute(
            "SELECT channel_record_id,chat_id,username,title,chat_type,status,created_at,updated_at "
            "FROM creator_channels WHERE creator_id=? ORDER BY updated_at DESC",
            (user["creator_id"],),
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/creator/support")
def creator_support_list(user: dict[str, Any] = Depends(current_user)) -> list[dict[str, Any]]:
    with db_conn() as db:
        rows = db.execute(
            "SELECT ticket_id,subject,message,status,admin_note,created_at,updated_at "
            "FROM support_tickets WHERE creator_id=? ORDER BY created_at DESC LIMIT 100",
            (user["creator_id"],),
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/api/creator/support")
def creator_support_create(payload: SupportCreate, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    now = utc_now().isoformat()
    ticket_id = "SUP-" + uuid.uuid4().hex[:12].upper()
    with db_conn() as db:
        db.execute(
            "INSERT INTO support_tickets(ticket_id,creator_id,creator_telegram_user_id,subject,message,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,'open',?,?)",
            (ticket_id, user["creator_id"], user["telegram_user_id"], payload.subject.strip(), payload.message.strip(), now, now),
        )
    log_audit(user["telegram_user_id"], "support_ticket_created", ticket_id)
    return {"ticket_id": ticket_id, "status": "open"}


@app.post("/api/creator/promo/redeem")
def creator_promo_redeem(payload: PromoRedeem, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    raise HTTPException(
        410,
        "Creator-only promo redemption is paused. Premium is issued by the central Telegram Bot Owner Panel and synced to this app.",
    )
    code = payload.code.strip().upper()
    now_dt = utc_now()
    now = now_dt.isoformat()
    with db_conn() as db:
        db.execute("BEGIN IMMEDIATE")
        promo = db.execute("SELECT * FROM promo_codes WHERE code=? AND active=1", (code,)).fetchone()
        if not promo:
            raise HTTPException(404, "Promo code is invalid or inactive")
        if promo["expires_at"] and promo["expires_at"] <= now:
            raise HTTPException(410, "Promo code has expired")
        if int(promo["redeemed_count"]) >= int(promo["max_redemptions"]):
            raise HTTPException(409, "Promo code redemption limit has been reached")
        if db.execute("SELECT 1 FROM promo_redemptions WHERE code=? AND creator_id=?", (code, user["creator_id"])).fetchone():
            raise HTTPException(409, "This Creator account has already redeemed that code")
        db.execute(
            "INSERT INTO promo_redemptions(redemption_id,code,creator_id,telegram_user_id,redeemed_at) VALUES(?,?,?,?,?)",
            (str(uuid.uuid4()), code, user["creator_id"], user["telegram_user_id"], now),
        )
        db.execute("UPDATE promo_codes SET redeemed_count=redeemed_count+1 WHERE code=?", (code,))
        creator = db.execute("SELECT premium_until FROM creators WHERE creator_id=?", (user["creator_id"],)).fetchone()
        current = creator["premium_until"] if creator else None
        base = datetime.fromisoformat(current) if current and current > now else now_dt
        until = (base + timedelta(days=int(promo["premium_days"]))).isoformat()
        db.execute("UPDATE creators SET premium_until=? WHERE creator_id=?", (until, user["creator_id"]))
    log_audit(user["telegram_user_id"], "promo_code_redeemed", code, {"premium_days": int(promo["premium_days"])})
    return {"ok": True, "premium_until": until, "premium_days": int(promo["premium_days"])}


@app.post("/api/master/promo-codes")
def master_create_promo(payload: PromoCodeCreate, owner: dict[str, Any] = Depends(require_owner)) -> dict[str, Any]:
    code = payload.code.strip().upper()
    expires = payload.expires_at.strip()
    if expires:
        try:
            datetime.fromisoformat(expires.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(422, "expires_at must be an ISO-8601 datetime") from exc
    now = utc_now().isoformat()
    with db_conn() as db:
        try:
            db.execute(
                "INSERT INTO promo_codes(code,premium_days,max_redemptions,expires_at,active,created_by,created_at) "
                "VALUES(?,?,?,?,1,?,?)",
                (code, payload.premium_days, payload.max_redemptions, expires, owner["telegram_user_id"], now),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "Promo code already exists") from exc
    log_audit(owner["telegram_user_id"], "promo_code_created", code, {"premium_days": payload.premium_days, "max_redemptions": payload.max_redemptions})
    return {"ok": True, "code": code}


@app.get("/api/master/support")
def master_support_list(owner: dict[str, Any] = Depends(require_owner), status_filter: str = "open") -> list[dict[str, Any]]:
    allowed = {"open", "in_progress", "resolved", "all"}
    if status_filter not in allowed:
        raise HTTPException(400, "Invalid status filter")
    with db_conn() as db:
        if status_filter == "all":
            rows = db.execute(
                "SELECT ticket_id,creator_telegram_user_id,subject,message,status,admin_note,created_at,updated_at "
                "FROM support_tickets ORDER BY created_at DESC LIMIT 300"
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT ticket_id,creator_telegram_user_id,subject,message,status,admin_note,created_at,updated_at "
                "FROM support_tickets WHERE status=? ORDER BY created_at DESC LIMIT 300",
                (status_filter,),
            ).fetchall()
    return [dict(row) for row in rows]


@app.patch("/api/master/support/{ticket_id}")
def master_update_support(ticket_id: str, payload: SupportStatusUpdate, owner: dict[str, Any] = Depends(require_owner)) -> dict[str, Any]:
    now = utc_now().isoformat()
    with db_conn() as db:
        cur = db.execute(
            "UPDATE support_tickets SET status=?,admin_note=?,updated_at=? WHERE ticket_id=?",
            (payload.status, payload.admin_note.strip(), now, ticket_id),
        )
        if cur.rowcount != 1:
            raise HTTPException(404, "Support ticket not found")
    log_audit(owner["telegram_user_id"], "support_ticket_updated", ticket_id, {"status": payload.status})
    return {"ok": True, "ticket_id": ticket_id, "status": payload.status}


@app.get("/api/creator/modules")
def creator_modules(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    with db_conn() as db:
        rows = db.execute("SELECT module_key,enabled FROM creator_modules WHERE creator_id=?", (user["creator_id"],)).fetchall()
    values = {key: False for key in MODULES}
    values.update({row["module_key"]: bool(row["enabled"]) for row in rows})
    return {"modules": values, "labels": MODULES}


@app.put("/api/creator/modules")
def update_creator_modules(payload: ModuleUpdate, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    allowed_customer_modules = {"giveaways", "voting", "moderation", "leaderboard"}
    unknown = set(payload.modules) - set(MODULES)
    if unknown:
        raise HTTPException(400, f"Unknown module(s): {', '.join(sorted(unknown))}")
    if not user["is_premium"] and any(k in PREMIUM_MODULES and v for k, v in payload.modules.items()):
        raise HTTPException(403, "This module is part of Premium")
    now = utc_now().isoformat()
    with db_conn() as db:
        for key, enabled in payload.modules.items():
            db.execute("INSERT INTO creator_modules(creator_id,module_key,enabled,updated_at) VALUES(?,?,?,?) ON CONFLICT(creator_id,module_key) DO UPDATE SET enabled=excluded.enabled,updated_at=excluded.updated_at", (user["creator_id"], key, int(enabled), now))
    log_audit(user["telegram_user_id"], "modules_updated", user["creator_id"], {"modules": payload.modules})
    return creator_modules(user)


@app.get("/api/creator/giveaways")
def creator_giveaways(user: dict[str, Any] = Depends(current_user)) -> list[dict[str, Any]]:
    with db_conn() as db:
        rows = db.execute("SELECT * FROM giveaways WHERE creator_id=? ORDER BY created_at DESC LIMIT 100", (user["creator_id"],)).fetchall()
    return [dict(row) for row in rows]


@app.patch("/api/creator/giveaways/{giveaway_id}/visibility")
def update_creator_giveaway_visibility(
    giveaway_id: str,
    payload: CampaignVisibilityUpdate,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """Let only the verified campaign owner opt a live campaign into Discover."""
    now = utc_now().isoformat()
    with db_conn() as db:
        row = db.execute(
            "SELECT status,ends_at FROM giveaways WHERE giveaway_id=? AND creator_id=?",
            (giveaway_id, user["creator_id"]),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Campaign not found in your account")
        if payload.discoverable:
            if row["status"] != "live":
                raise HTTPException(409, "Only a live campaign can be listed publicly")
            if row["ends_at"]:
                try:
                    end_value = datetime.fromisoformat(str(row["ends_at"]).replace("Z", "+00:00"))
                    if end_value.tzinfo is None:
                        end_value = end_value.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    raise HTTPException(409, "Campaign end time is invalid; it cannot be listed")
                if end_value <= utc_now():
                    raise HTTPException(409, "Only a live campaign can be listed publicly")
        db.execute(
            "UPDATE giveaways SET discoverable=?,visibility_override=? WHERE giveaway_id=? AND creator_id=?",
            (int(payload.discoverable), int(payload.discoverable), giveaway_id, user["creator_id"]),
        )
    log_audit(user["telegram_user_id"], "campaign_discoverability_updated", giveaway_id, {"discoverable": payload.discoverable})
    return {"giveaway_id": giveaway_id, "discoverable": payload.discoverable}


@app.get("/api/creator/giveaways/{giveaway_id}/report")
def creator_giveaway_report(giveaway_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """Basic result reports are available to Free and Premium creators alike."""
    with db_conn() as db:
        owned = db.execute("SELECT 1 FROM giveaways WHERE giveaway_id=? AND creator_id=?", (giveaway_id, user["creator_id"])).fetchone()
    if not owned:
        raise HTTPException(404, "Giveaway report not found in your Creator account")
    report = result_report_data(giveaway_id, include_private_ids=True)
    if not report:
        raise HTTPException(404, "Giveaway report not found")
    return report


@app.get("/api/discovery/reports")
def discovery_reports(limit: int = 12) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 40))
    now = utc_now().isoformat()
    with db_conn() as db:
        rows = db.execute(
            "SELECT giveaway_id FROM giveaways WHERE discoverable=1 AND (status='ended' OR ends_at<=?) "
            "AND EXISTS(SELECT 1 FROM giveaway_participants p WHERE p.giveaway_id=giveaways.giveaway_id AND p.outcome='won') "
            "ORDER BY ends_at DESC LIMIT ?", (now, limit)
        ).fetchall()
    reports = [result_report_data(row["giveaway_id"], include_private_ids=False) for row in rows]
    return [report for report in reports if report]


@app.get("/api/discovery/giveaways/{giveaway_id}/report")
def public_giveaway_report(giveaway_id: str) -> dict[str, Any]:
    """Public, opt-in winner reports. Full Telegram IDs are never exposed publicly."""
    with db_conn() as db:
        public = db.execute("SELECT 1 FROM giveaways WHERE giveaway_id=? AND discoverable=1", (giveaway_id,)).fetchone()
    if not public:
        raise HTTPException(404, "Public result report not found")
    report = result_report_data(giveaway_id, include_private_ids=False)
    if not report or not report["report_available"]:
        raise HTTPException(404, "The organizer has not published a result report yet")
    return report


@app.post("/api/creator/giveaways")
def create_giveaway(payload: GiveawayCreate, user: dict[str, Any] = Depends(require_premium)) -> dict[str, Any]:
    with db_conn() as db:
        bot = db.execute("SELECT username FROM bots WHERE creator_id=? AND status='active'", (user["creator_id"],)).fetchone()
    if not bot:
        raise HTTPException(409, "Connect an eligible Telegram bot before creating a giveaway")
    giveaway_id = "GW-" + uuid.uuid4().hex[:10].upper()
    with db_conn() as db:
        db.execute("INSERT INTO giveaways(giveaway_id,creator_id,bot_username,channel_username,title,description,prize_label,ends_at,discoverable,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)", (giveaway_id, user["creator_id"], bot["username"], payload.channel_username.lstrip("@"), payload.title, payload.description, payload.prize_label, payload.ends_at, int(payload.discoverable), utc_now().isoformat()))
    log_audit(user["telegram_user_id"], "giveaway_listing_created", giveaway_id, {"discoverable": payload.discoverable})
    return {"giveaway_id": giveaway_id, "status": "draft_listing_saved", "note": "This records a ZEVIX directory listing; publishing to Telegram requires the connected bot worker."}


@app.post("/api/creator/bots/connect")
async def connect_bot(payload: BotConnect, user: dict[str, Any] = Depends(require_premium)) -> dict[str, Any]:
    if not SYSTEM_BOT_TOKEN:
        raise HTTPException(503, "Telegram System Bot validation is not configured")
    if hmac.compare_digest(payload.bot_token, SYSTEM_BOT_TOKEN):
        raise HTTPException(
            409,
            "The central ZEVIX bot uses long polling. It cannot also be connected here as a webhook bot.",
        )
    with db_conn() as db:
        existing = db.execute("SELECT bot_record_id FROM bots WHERE creator_id=? AND status='active'", (user["creator_id"],)).fetchone()
    if existing and not payload.replace_current:
        raise HTTPException(409, "One active bot is already connected. Use the replacement flow.")
    if existing and payload.replacement_reason not in {"deleted", "compromised", "technical"}:
        raise HTTPException(400, "Replacement is only available for legitimate deletion, compromise or technical replacement. A Telegram policy restriction must go through official review first.")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(f"https://api.telegram.org/bot{payload.bot_token}/getMe")
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "Could not validate the Telegram bot with Telegram") from exc
    if not data.get("ok") or not data.get("result", {}).get("username"):
        raise HTTPException(400, "Telegram did not validate this bot token")
    bot = data["result"]
    encrypted = encrypt_bot_token(payload.bot_token)
    new_id = str(uuid.uuid4())
    webhook_secret = secrets.token_urlsafe(32).replace(".", "-")
    now = utc_now().isoformat()
    with db_conn() as db:
        if existing:
            db.execute("UPDATE bots SET status='replaced',replaced_at=? WHERE bot_record_id=?", (now, existing["bot_record_id"]))
        db.execute("INSERT INTO bots(bot_record_id,creator_id,bot_id,username,encrypted_token,status,created_at,webhook_secret) VALUES(?,?,?,?,?,'active',?,?)", (new_id, user["creator_id"], str(bot["id"]), bot["username"], encrypted, now, webhook_secret))
    try:
        command_setup = await configure_bot_commands(payload.bot_token, user["telegram_user_id"], new_id, webhook_secret)
    except HTTPException as exc:
        # Keep the verified bot connection, but make the incomplete Telegram setup
        # visible so the owner can retry from the Sync / commands menu control.
        command_setup = {"commands_synced": False, "webhook_configured": False, "command_error": str(exc.detail)[:240]}
    log_audit(user["telegram_user_id"], "bot_connected" if not existing else "bot_replaced", new_id, {"bot_username": bot["username"], "reason": payload.replacement_reason[:200], **command_setup})
    return {"bot_record_id": new_id, "username": bot["username"], "status": "active", "creator_id": user["creator_id"], "token_saved_encrypted": True, **command_setup, "webhook_note": None if command_setup.get("webhook_configured") else "Set ZEVIX_PUBLIC_BASE_URL to a public HTTPS URL to activate command handlers. Slash-command suggestions are configured separately."}


@app.post("/api/creator/bot/sync-commands")
async def sync_bot_commands(user: dict[str, Any] = Depends(require_premium)) -> dict[str, Any]:
    with db_conn() as db:
        row = db.execute("SELECT bot_record_id,encrypted_token,webhook_secret FROM bots WHERE creator_id=? AND status='active'", (user["creator_id"],)).fetchone()
    if not row:
        raise HTTPException(404, "No active bot is connected")
    token = decrypt_bot_token(row["encrypted_token"])
    webhook_secret = row["webhook_secret"] or secrets.token_urlsafe(32)
    if not row["webhook_secret"]:
        with db_conn() as db:
            db.execute("UPDATE bots SET webhook_secret=? WHERE bot_record_id=?", (webhook_secret, row["bot_record_id"]))
    result = await configure_bot_commands(token, user["telegram_user_id"], row["bot_record_id"], webhook_secret)
    log_audit(user["telegram_user_id"], "bot_commands_synced", row["bot_record_id"], result)
    return result


@app.post("/api/telegram/webhook/{bot_record_id}")
async def telegram_bot_webhook(
    bot_record_id: str,
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None, alias="X-Telegram-Bot-Api-Secret-Token"),
) -> dict[str, bool]:
    with db_conn() as db:
        row = db.execute(
            "SELECT b.*,c.telegram_user_id AS owner_telegram_user_id FROM bots b JOIN creators c ON c.creator_id=b.creator_id "
            "WHERE b.bot_record_id=? AND b.status='active'", (bot_record_id,)
        ).fetchone()
    if not row or not row["webhook_secret"] or not x_telegram_bot_api_secret_token or not hmac.compare_digest(row["webhook_secret"], x_telegram_bot_api_secret_token):
        raise HTTPException(403, "Invalid Telegram webhook credential")
    update = await request.json()
    message = update.get("message") if isinstance(update, dict) else None
    if message:
        await handle_bot_command(dict(row), message, decrypt_bot_token(row["encrypted_token"]))
    return {"ok": True}


@app.get("/api/creator/bot")
def active_bot(user: dict[str, Any] = Depends(require_premium)) -> dict[str, Any] | None:
    with db_conn() as db:
        row = db.execute("SELECT bot_record_id,username,status,created_at FROM bots WHERE creator_id=? AND status='active'", (user["creator_id"],)).fetchone()
    return dict(row) if row else None



@app.get("/api/master/users")
def master_users(
    q: str = "",
    limit: int = 40,
    offset: int = 0,
    owner: dict[str, Any] = Depends(require_owner),
) -> list[dict[str, Any]]:
    """Search registered Creator accounts; this is a private owner directory."""
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    query = q.strip()[:100]
    sql = (
        "SELECT c.creator_id,c.telegram_user_id,c.username,c.first_name,c.created_at,c.premium_until,c.premium_source,"
        "c.access_suspended_until,c.access_suspension_reason,"
        "(SELECT COUNT(*) FROM giveaways g WHERE g.creator_id=c.creator_id) AS hosted_count,"
        "(SELECT COUNT(*) FROM giveaway_participants p WHERE p.telegram_user_id=c.telegram_user_id) AS joined_count "
        "FROM creators c"
    )
    params: list[Any] = []
    if query:
        sql += " WHERE c.telegram_user_id=? OR lower(c.username) LIKE ? OR lower(c.first_name) LIKE ? OR lower(c.creator_id)=?"
        params.extend([query, f"%{query.lstrip('@').lower()}%", f"%{query.lower()}%", query.upper()])
    sql += " ORDER BY c.created_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    now = utc_now().isoformat()
    with db_conn() as db:
        rows = db.execute(sql, params).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        premium_until = item.get("premium_until")
        suspended_until = item.get("access_suspended_until")
        item["is_premium"] = bool(
            item.get("premium_source") == "bot" and premium_until and premium_until > now
        )
        item["is_suspended"] = bool(
            suspended_until == "permanent" or (suspended_until and suspended_until > now)
        )
        item.pop("access_suspension_reason", None)
        result.append(item)
    return result


@app.post("/api/master/premium/grant")
def grant_premium(payload: PremiumGrant, owner: dict[str, Any] = Depends(require_owner)) -> dict[str, Any]:
    raise HTTPException(
        409,
        "Premium is managed by the central Telegram Bot Premium service. Use /admin premium grant USER_ID DAYS in the private Owner Panel.",
    )
    now = utc_now()
    with db_conn() as db:
        creator = db.execute(
            "SELECT creator_id,premium_until FROM creators WHERE telegram_user_id=?",
            (payload.telegram_user_id,),
        ).fetchone()
        if not creator:
            raise HTTPException(404, "Creator account not found")
        base = now
        current_until = creator["premium_until"]
        if current_until:
            try:
                existing_until = datetime.fromisoformat(current_until)
                if existing_until > base:
                    base = existing_until
            except ValueError:
                pass
        until = base + timedelta(days=payload.days)
        db.execute(
            "UPDATE creators SET premium_until=? WHERE telegram_user_id=?",
            (until.isoformat(), payload.telegram_user_id),
        )
        insert_notification(
            db,
            payload.telegram_user_id,
            "premium",
            "Premium access updated",
            f"Your ZEVIX Premium access is active until {until.date().isoformat()}.",
        )
    log_audit(owner["telegram_user_id"], "premium_granted_by_master", creator["creator_id"], {"days": payload.days, "until": until.isoformat()})
    return {"ok": True, "creator_id": creator["creator_id"], "premium_until": until.isoformat()}


@app.post("/api/master/premium/revoke")
def revoke_premium(payload: PremiumRevoke, owner: dict[str, Any] = Depends(require_owner)) -> dict[str, Any]:
    raise HTTPException(
        409,
        "Premium is managed by the central Telegram Bot Premium service. Use /admin premium revoke USER_ID in the private Owner Panel.",
    )
    with db_conn() as db:
        creator = db.execute(
            "SELECT creator_id FROM creators WHERE telegram_user_id=?",
            (payload.telegram_user_id,),
        ).fetchone()
        if not creator:
            raise HTTPException(404, "Creator account not found")
        db.execute("UPDATE creators SET premium_until=NULL WHERE telegram_user_id=?", (payload.telegram_user_id,))
        insert_notification(
            db,
            payload.telegram_user_id,
            "premium",
            "Premium access changed",
            "Your ZEVIX Premium entitlement has been deactivated.",
        )
    log_audit(owner["telegram_user_id"], "premium_revoked_by_master", creator["creator_id"])
    return {"ok": True, "creator_id": creator["creator_id"], "is_premium": False}


@app.post("/api/master/users/{telegram_user_id}/suspend")
def suspend_creator_access(
    telegram_user_id: str,
    payload: AccountSuspension,
    owner: dict[str, Any] = Depends(require_owner),
) -> dict[str, Any]:
    if not telegram_user_id.isdigit():
        raise HTTPException(422, "Telegram user ID must be numeric")
    if telegram_user_id == owner["telegram_user_id"]:
        raise HTTPException(400, "The main Owner account cannot be suspended")
    until = "permanent" if payload.days == 0 else (utc_now() + timedelta(days=payload.days)).isoformat()
    reason = payload.reason.strip()
    with db_conn() as db:
        creator = db.execute(
            "SELECT creator_id FROM creators WHERE telegram_user_id=?",
            (telegram_user_id,),
        ).fetchone()
        if not creator:
            raise HTTPException(404, "Creator account not found")
        db.execute(
            "UPDATE creators SET access_suspended_until=?,access_suspension_reason=? WHERE telegram_user_id=?",
            (until, reason, telegram_user_id),
        )
    log_audit(owner["telegram_user_id"], "creator_access_suspended", creator["creator_id"], {"days": payload.days, "reason": reason})
    return {"ok": True, "creator_id": creator["creator_id"], "suspended_until": until, "scope": "creator_mini_app_only"}


@app.post("/api/master/users/{telegram_user_id}/restore")
def restore_creator_access(
    telegram_user_id: str,
    owner: dict[str, Any] = Depends(require_owner),
) -> dict[str, Any]:
    if not telegram_user_id.isdigit():
        raise HTTPException(422, "Telegram user ID must be numeric")
    with db_conn() as db:
        creator = db.execute(
            "SELECT creator_id FROM creators WHERE telegram_user_id=?",
            (telegram_user_id,),
        ).fetchone()
        if not creator:
            raise HTTPException(404, "Creator account not found")
        db.execute(
            "UPDATE creators SET access_suspended_until=NULL,access_suspension_reason=NULL WHERE telegram_user_id=?",
            (telegram_user_id,),
        )
    log_audit(owner["telegram_user_id"], "creator_access_restored", creator["creator_id"])
    return {"ok": True, "creator_id": creator["creator_id"], "is_suspended": False}


@app.get("/api/master/overview")
def master_overview(owner: dict[str, Any] = Depends(require_owner)) -> dict[str, Any]:
    with db_conn() as db:
        creators = db.execute("SELECT COUNT(*) FROM creators").fetchone()[0]
        active_bots = db.execute("SELECT COUNT(*) FROM bots WHERE status='active'").fetchone()[0]
        live_public = db.execute("SELECT COUNT(*) FROM giveaways WHERE status='live' AND discoverable=1 AND ends_at>?", (utc_now().isoformat(),)).fetchone()[0]
        premium = db.execute("SELECT COUNT(*) FROM creators WHERE premium_source='bot' AND premium_until>?", (utc_now().isoformat(),)).fetchone()[0]
        connected_channels = db.execute("SELECT COUNT(*) FROM creator_channels WHERE status='connected'").fetchone()[0]
        tracked_chats = db.execute("SELECT COUNT(*) FROM tracked_chats").fetchone()[0]
        active_tracked_chats = db.execute("SELECT COUNT(*) FROM tracked_chats WHERE bot_is_present=1").fetchone()[0]
        admin_tracked_chats = db.execute("SELECT COUNT(*) FROM tracked_chats WHERE bot_is_admin=1").fetchone()[0]
        open_support = db.execute("SELECT COUNT(*) FROM support_tickets WHERE status IN ('open','in_progress')").fetchone()[0]
        pending_reviews = db.execute("SELECT COUNT(*) FROM giveaway_participants WHERE name_moderation_status='manual_review'").fetchone()[0]
    return {
        "creators": creators,
        "active_bots": active_bots,
        "public_live_giveaways": live_public,
        "premium_accounts": premium,
        "connected_channels": connected_channels,
        "tracked_chats": tracked_chats,
        "active_tracked_chats": active_tracked_chats,
        "admin_tracked_chats": admin_tracked_chats,
        "open_support_tickets": open_support,
        "pending_name_reviews": pending_reviews,
    }




@app.get("/api/master/channels")
def master_channels(
    owner: dict[str, Any] = Depends(require_owner),
    limit: int = 100,
) -> list[dict[str, Any]]:
    """List channels explicitly synced from Bot instances; not a Telegram-wide directory."""
    limit = max(1, min(limit, 250))
    with db_conn() as db:
        rows = db.execute(
            "SELECT cc.channel_record_id,cc.chat_id,cc.username,cc.title,cc.chat_type,cc.status,"
            "cc.created_at,cc.updated_at,c.telegram_user_id AS creator_telegram_user_id,"
            "c.username AS creator_username,c.first_name AS creator_name "
            "FROM creator_channels cc JOIN creators c ON c.creator_id=cc.creator_id "
            "ORDER BY cc.updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]



@app.get("/api/master/chats")
def master_tracked_chats(
    owner: dict[str, Any] = Depends(require_owner),
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Return only chats observed in the Bot's own membership updates."""
    limit = max(1, min(limit, 500))
    with db_conn() as db:
        rows = db.execute(
            "SELECT chat_id,chat_type,title,username,bot_status,bot_is_present,bot_is_admin,member_count,"
            "permissions_json,last_observed_at,last_actor_telegram_user_id "
            "FROM tracked_chats ORDER BY last_observed_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["bot_is_present"] = bool(item["bot_is_present"])
        item["bot_is_admin"] = bool(item["bot_is_admin"])
        try:
            item["permissions"] = json.loads(item.pop("permissions_json") or "{}")
        except (TypeError, ValueError):
            item["permissions"] = {}
        result.append(item)
    return result


@app.get("/api/master/audit")
def master_audit(owner: dict[str, Any] = Depends(require_owner), limit: int = 100) -> list[dict[str, Any]]:
    with db_conn() as db:
        rows = db.execute("SELECT actor_tg_id,action,target,details,created_at FROM audit_events ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 300)),)).fetchall()
    return [dict(row) for row in rows]
