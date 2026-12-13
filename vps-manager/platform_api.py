#!/usr/bin/env python3
"""ZEVIX multi-tenant control-plane foundation.

This module adds verified Google OIDC login, server-side sessions, tenant-scoped
records, customer/admin APIs, security events, support, privacy requests, API
keys, manual payment reconciliation and fail-closed provider status. It does
not execute customer code or provision infrastructure on the control-plane.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import html
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from platform_adapters import adapter_status

STATE_DIR = Path(os.environ.get("ZEVIX_STATE_DIR", "/root/.zevix-vps-manager"))
DB_PATH = STATE_DIR / "platform.sqlite3"
OWNER_FILE = STATE_DIR / "owner-email"
GOOGLE_ID_FILE = STATE_DIR / "google-client-id"
GOOGLE_SECRET_FILE = STATE_DIR / "google-client-secret"
DATA_KEY_FILE = STATE_DIR / "platform-data-key"
PLATFORM_BASE_URL = os.environ.get("ZEVIX_PLATFORM_BASE_URL") or os.environ.get("ZEVIX_PUBLIC_BASE_URL", "")
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
SESSION_COOKIE = "zv_platform_session"
STATE_COOKIE = "zv_platform_oauth_state"
SESSION_TTL = 12 * 60 * 60
OAUTH_FLOW_TTL = 10 * 60
MAX_BODY = 32 * 1024
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
DB_LOCK = threading.RLock()
RATE_LOCK = threading.RLock()
RATE_BUCKETS: dict[str, list[float]] = {}
JWKS_CACHE: dict[str, Any] = {"fetched": 0.0, "keys": []}


def _base_url() -> str:
    parsed = urlsplit(PLATFORM_BASE_URL)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return ""
    return f"https://{parsed.netloc}"


def _secure_parent() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if STATE_DIR.is_symlink() or not STATE_DIR.is_dir():
        raise RuntimeError("Platform state directory is unsafe.")
    try:
        if os.geteuid() == 0:
            STATE_DIR.chmod(0o700)
    except OSError:
        raise RuntimeError("Could not protect platform state directory.")


def _read_secret_file(path: Path, *, min_len: int = 1) -> str:
    _secure_parent()
    if path.is_symlink() or not path.is_file():
        return ""
    info = path.stat()
    if os.geteuid() == 0 and info.st_uid != 0:
        return ""
    if info.st_mode & 0o077:
        return ""
    value = path.read_text(encoding="utf-8").strip()
    return value if len(value) >= min_len else ""


def _write_secret_file(path: Path, content: bytes) -> None:
    _secure_parent()
    if path.is_symlink() or path.exists():
        raise RuntimeError("Refusing to overwrite existing or symlinked secret file.")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def _db() -> sqlite3.Connection:
    _secure_parent()
    if DB_PATH.is_symlink():
        raise RuntimeError("Refusing a symlinked platform database.")
    con = sqlite3.connect(DB_PATH, timeout=8, isolation_level=None, factory=_ClosingConnection)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=8000")
    con.execute("PRAGMA journal_mode=WAL")
    if os.geteuid() == 0:
        DB_PATH.chmod(0o600)
        for suffix in ("-wal", "-shm"):
            candidate = Path(str(DB_PATH) + suffix)
            if candidate.exists() and not candidate.is_symlink():
                candidate.chmod(0o600)
    return con


def _init_db() -> None:
    schema = """
    CREATE TABLE IF NOT EXISTS users(
      id TEXT PRIMARY KEY, google_sub TEXT NOT NULL UNIQUE, email TEXT NOT NULL UNIQUE,
      display_name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('owner','customer')),
      status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','suspended','deletion_pending')),
      created_at INTEGER NOT NULL, last_login_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS tenants(
      id TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL REFERENCES users(id),
      name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', created_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS memberships(
      tenant_id TEXT NOT NULL REFERENCES tenants(id), user_id TEXT NOT NULL REFERENCES users(id),
      role TEXT NOT NULL CHECK(role IN ('owner','admin','developer','billing','support','viewer')),
      created_at INTEGER NOT NULL, PRIMARY KEY(tenant_id,user_id)
    );
    CREATE INDEX IF NOT EXISTS idx_memberships_user ON memberships(user_id,created_at);
    CREATE TABLE IF NOT EXISTS user_tenant_preferences(
      user_id TEXT PRIMARY KEY REFERENCES users(id), tenant_id TEXT NOT NULL REFERENCES tenants(id), updated_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS tenant_invites(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), email TEXT NOT NULL,
      role TEXT NOT NULL CHECK(role IN ('admin','developer','billing','support','viewer')),
      token_hash TEXT NOT NULL UNIQUE, created_by TEXT NOT NULL REFERENCES users(id),
      created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, accepted_at INTEGER, revoked_at INTEGER
    );
    CREATE INDEX IF NOT EXISTS idx_invites_tenant ON tenant_invites(tenant_id,created_at);
    CREATE TABLE IF NOT EXISTS sessions(
      token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
      tenant_id TEXT NOT NULL REFERENCES tenants(id), csrf_hash TEXT NOT NULL,
      created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL,
      revoked_at INTEGER
    );
    CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id,expires_at);
    CREATE TABLE IF NOT EXISTS oauth_flows(
      state_hash TEXT PRIMARY KEY, nonce TEXT NOT NULL, verifier TEXT NOT NULL,
      created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS projects(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), name TEXT NOT NULL,
      kind TEXT NOT NULL, runtime TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft',
      created_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_projects_tenant ON projects(tenant_id,created_at);
    CREATE TABLE IF NOT EXISTS deployments(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), project_id TEXT NOT NULL REFERENCES projects(id),
      status TEXT NOT NULL, source_kind TEXT NOT NULL, created_at INTEGER NOT NULL, completed_at INTEGER
    );
    CREATE TABLE IF NOT EXISTS domains(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), project_id TEXT NOT NULL REFERENCES projects(id),
      hostname TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending_verification', created_at INTEGER NOT NULL,
      UNIQUE(tenant_id,hostname)
    );
    CREATE TABLE IF NOT EXISTS data_services(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), project_id TEXT NOT NULL REFERENCES projects(id),
      service_type TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'provider_unconfigured', created_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS volumes(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), project_id TEXT NOT NULL REFERENCES projects(id),
      size_bytes INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'provider_unconfigured', created_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS plans(
      code TEXT PRIMARY KEY, title TEXT NOT NULL, price_minor INTEGER, currency TEXT NOT NULL DEFAULT 'INR',
      active INTEGER NOT NULL DEFAULT 0, limits_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS subscriptions(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), plan_code TEXT NOT NULL REFERENCES plans(code),
      status TEXT NOT NULL, starts_at INTEGER, ends_at INTEGER, provider_reference TEXT,
      created_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_sub_tenant ON subscriptions(tenant_id,status);
    CREATE TABLE IF NOT EXISTS payment_notices(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), user_id TEXT NOT NULL REFERENCES users(id),
      plan_code TEXT NOT NULL REFERENCES plans(code), reference TEXT NOT NULL, amount_minor INTEGER NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending_review', review_note TEXT, reviewed_by TEXT, created_at INTEGER NOT NULL, reviewed_at INTEGER
    );
    CREATE TABLE IF NOT EXISTS api_keys(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), user_id TEXT NOT NULL REFERENCES users(id),
      key_hash TEXT NOT NULL UNIQUE, prefix TEXT NOT NULL, scopes_json TEXT NOT NULL,
      created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, revoked_at INTEGER
    );
    CREATE TABLE IF NOT EXISTS support_tickets(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), user_id TEXT NOT NULL REFERENCES users(id),
      subject TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', priority TEXT NOT NULL DEFAULT 'normal', created_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS notifications(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), user_id TEXT NOT NULL REFERENCES users(id),
      kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, read_at INTEGER, created_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(tenant_id,user_id,created_at);
    CREATE TABLE IF NOT EXISTS abuse_reports(
      id TEXT PRIMARY KEY, reporter_user_id TEXT REFERENCES users(id), category TEXT NOT NULL,
      target TEXT NOT NULL, details TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new', created_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS incidents(
      id TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL, severity TEXT NOT NULL,
      status TEXT NOT NULL, public INTEGER NOT NULL DEFAULT 1, created_by TEXT REFERENCES users(id), created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS privacy_requests(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), user_id TEXT NOT NULL REFERENCES users(id),
      request_type TEXT NOT NULL CHECK(request_type IN ('export','deletion')), status TEXT NOT NULL DEFAULT 'pending',
      created_at INTEGER NOT NULL, completed_at INTEGER
    );
    CREATE TABLE IF NOT EXISTS security_events(
      id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT, user_id TEXT, event_type TEXT NOT NULL,
      outcome TEXT NOT NULL, detail TEXT NOT NULL, created_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS audit_events(
      id INTEGER PRIMARY KEY AUTOINCREMENT, actor_user_id TEXT, tenant_id TEXT, action TEXT NOT NULL,
      outcome TEXT NOT NULL, target_type TEXT NOT NULL, target_id TEXT NOT NULL, created_at INTEGER NOT NULL,
      previous_hash TEXT, event_hash TEXT
    );
    CREATE TABLE IF NOT EXISTS audit_checkpoints(
      id INTEGER PRIMARY KEY CHECK(id=1), last_event_id INTEGER NOT NULL,
      last_event_hash TEXT NOT NULL, created_at INTEGER NOT NULL, signature TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS usage_samples(
      id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL REFERENCES tenants(id),
      resource TEXT NOT NULL, quantity INTEGER NOT NULL, unit TEXT NOT NULL, sampled_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS environment_secrets(
      id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id), project_id TEXT NOT NULL REFERENCES projects(id),
      name TEXT NOT NULL, ciphertext BLOB NOT NULL, nonce BLOB NOT NULL, created_at INTEGER NOT NULL,
      UNIQUE(project_id,name)
    );
    """
    with DB_LOCK:
        with _db() as con:
            con.executescript(schema)
            audit_columns = {row["name"] for row in con.execute("PRAGMA table_info(audit_events)").fetchall()}
            if "previous_hash" not in audit_columns:
                con.execute("ALTER TABLE audit_events ADD COLUMN previous_hash TEXT")
            if "event_hash" not in audit_columns:
                con.execute("ALTER TABLE audit_events ADD COLUMN event_hash TEXT")
            if _data_key():
                _backfill_audit_chain(con)
            con.execute("INSERT OR IGNORE INTO plans(code,title,price_minor,currency,active,limits_json) VALUES(?,?,?,?,?,?)",
                        ("free", "Free", 0, "INR", 1, json.dumps({"mode": "view_only", "projects": 0, "cpu_millicores": 0, "memory_bytes": 0, "storage_bytes": 0})))
            con.execute("INSERT OR IGNORE INTO plans(code,title,price_minor,currency,active,limits_json) VALUES(?,?,?,?,?,?)",
                        ("developer", "Developer", None, "INR", 0, json.dumps({"mode": "pending_provider", "projects": 1, "cpu_millicores": None, "memory_bytes": None, "storage_bytes": None})))
            con.execute("INSERT OR IGNORE INTO plans(code,title,price_minor,currency,active,limits_json) VALUES(?,?,?,?,?,?)",
                        ("business", "Business", None, "INR", 0, json.dumps({"mode": "pending_provider", "projects": 5, "cpu_millicores": None, "memory_bytes": None, "storage_bytes": None})))


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _owner_email() -> str:
    value = _read_secret_file(OWNER_FILE).lower()
    if not value or not re.fullmatch(r"[a-z0-9._%+-]+@gmail\.com", value):
        return ""
    return value


def _google_config() -> tuple[str, str]:
    return _read_secret_file(GOOGLE_ID_FILE), _read_secret_file(GOOGLE_SECRET_FILE, min_len=20)


def _data_key() -> bytes:
    encoded = _read_secret_file(DATA_KEY_FILE, min_len=40)
    if not encoded:
        return b""
    try:
        key = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        return key if len(key) == 32 else b""
    except Exception:
        return b""


def _now() -> int:
    return int(time.time())


def _audit_key() -> bytes:
    key = _data_key()
    if not key:
        raise RuntimeError("Audit signing key unavailable; refusing unaudited state changes.")
    return hmac.new(key, b"ZEVIX-AUDIT-CHAIN-v1", hashlib.sha256).digest()


def _audit_event_hash(previous: str, fields: tuple) -> str:
    payload = json.dumps([previous, *fields], ensure_ascii=False, separators=(",", ":"))
    return hmac.new(_audit_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _audit_checkpoint_signature(last_event_id: int, last_event_hash: str, created_at: int) -> str:
    payload = json.dumps(["ZEVIX-AUDIT-CHECKPOINT-v1", int(last_event_id), last_event_hash, int(created_at)], separators=(",", ":"))
    return hmac.new(_audit_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _checkpoint_audit_prefix(con: sqlite3.Connection, cutoff_id: int) -> bool:
    """Prune only a verified contiguous prefix, anchoring it with a signed checkpoint."""
    if cutoff_id <= 0:
        return False
    con.execute("BEGIN IMMEDIATE")
    try:
        checkpoint = con.execute("SELECT last_event_id,last_event_hash,created_at,signature FROM audit_checkpoints WHERE id=1").fetchone()
        anchor_id = int(checkpoint["last_event_id"]) if checkpoint else 0
        previous = checkpoint["last_event_hash"] if checkpoint else "0" * 64
        if checkpoint:
            expected_signature = _audit_checkpoint_signature(anchor_id, previous, checkpoint["created_at"])
            if not hmac.compare_digest(checkpoint["signature"], expected_signature):
                con.rollback()
                return False
        rows = con.execute("""SELECT id,actor_user_id,tenant_id,action,outcome,target_type,target_id,created_at,previous_hash,event_hash
            FROM audit_events WHERE id>? AND id<=? ORDER BY id""", (anchor_id, cutoff_id)).fetchall()
        if not rows:
            con.rollback()
            return False
        checked_previous = previous
        for row in rows:
            fields = (row["actor_user_id"], row["tenant_id"], row["action"], row["outcome"], row["target_type"], row["target_id"], row["created_at"])
            expected_hash = _audit_event_hash(checked_previous, fields)
            if not row["previous_hash"] or not row["event_hash"] or not hmac.compare_digest(row["previous_hash"], checked_previous) or not hmac.compare_digest(row["event_hash"], expected_hash):
                con.rollback()
                return False
            checked_previous = row["event_hash"]
        last = rows[-1]
        created = _now()
        signature = _audit_checkpoint_signature(last["id"], checked_previous, created)
        con.execute("""INSERT INTO audit_checkpoints(id,last_event_id,last_event_hash,created_at,signature)
            VALUES(1,?,?,?,?) ON CONFLICT(id) DO UPDATE SET last_event_id=excluded.last_event_id,
            last_event_hash=excluded.last_event_hash,created_at=excluded.created_at,signature=excluded.signature""",
            (last["id"], checked_previous, created, signature))
        con.execute("DELETE FROM audit_events WHERE id<=?", (last["id"],))
        con.commit()
        return True
    except Exception:
        con.rollback()
        raise


def _append_audit_row(con: sqlite3.Connection, actor: str | None, tenant: str | None, action: str,
                      outcome: str, target_type: str = "none", target_id: str = "", created_at: int | None = None) -> int:
    safe = lambda x, n=120: re.sub(r"[\x00-\x1f\x7f]", " ", str(x or ""))[:n]
    fields = (actor, tenant, safe(action), safe(outcome), safe(target_type), safe(target_id, 80), int(created_at or _now()))
    previous_row = con.execute("SELECT event_hash FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
    if previous_row and previous_row["event_hash"]:
        previous = previous_row["event_hash"]
    else:
        checkpoint = con.execute("SELECT last_event_hash,created_at,signature,last_event_id FROM audit_checkpoints WHERE id=1").fetchone()
        if checkpoint:
            expected = _audit_checkpoint_signature(checkpoint["last_event_id"], checkpoint["last_event_hash"], checkpoint["created_at"])
            if not hmac.compare_digest(checkpoint["signature"], expected):
                raise RuntimeError("Audit checkpoint integrity failed; refusing new audited state changes.")
            previous = checkpoint["last_event_hash"]
        else:
            previous = "0" * 64
    digest = _audit_event_hash(previous, fields)
    cur = con.execute("""INSERT INTO audit_events(actor_user_id,tenant_id,action,outcome,target_type,target_id,created_at,previous_hash,event_hash)
        VALUES(?,?,?,?,?,?,?,?,?)""", (*fields, previous, digest))
    return int(cur.lastrowid)


def _backfill_audit_chain(con: sqlite3.Connection) -> None:
    rows = con.execute("SELECT id,actor_user_id,tenant_id,action,outcome,target_type,target_id,created_at,previous_hash,event_hash FROM audit_events ORDER BY id").fetchall()
    if not rows:
        return
    checkpoint = con.execute("SELECT id FROM audit_checkpoints WHERE id=1").fetchone()
    if checkpoint:
        # Never try to repair or silently re-hash records after a signed checkpoint.
        # A missing hash here may be tampering or corruption and must fail closed.
        if any(not row["event_hash"] or not row["previous_hash"] for row in rows):
            raise RuntimeError("Audit records after a signed checkpoint are incomplete; refusing automatic repair.")
        return
    if all(row["event_hash"] and row["previous_hash"] for row in rows):
        return
    # One-time migration is safe only for a clearly legacy database in which every
    # audit row lacks the hash-chain fields. Mixed/partially populated chains fail.
    if any(row["event_hash"] or row["previous_hash"] for row in rows):
        raise RuntimeError("Audit chain is partially populated; refusing automatic repair.")
    previous = "0" * 64
    for row in rows:
        fields = (row["actor_user_id"], row["tenant_id"], row["action"], row["outcome"], row["target_type"], row["target_id"], row["created_at"])
        digest = _audit_event_hash(previous, fields)
        con.execute("UPDATE audit_events SET previous_hash=?,event_hash=? WHERE id=?", (previous, digest, row["id"]))
        previous = digest


def _verify_audit_chain() -> dict:
    with DB_LOCK, _db() as con:
        checkpoint = con.execute("SELECT last_event_id,last_event_hash,created_at,signature FROM audit_checkpoints WHERE id=1").fetchone()
        if checkpoint:
            orphan = con.execute("SELECT id FROM audit_events WHERE id<=? ORDER BY id LIMIT 1", (checkpoint["last_event_id"],)).fetchone()
            rows = con.execute("SELECT id,actor_user_id,tenant_id,action,outcome,target_type,target_id,created_at,previous_hash,event_hash FROM audit_events WHERE id>? ORDER BY id", (checkpoint["last_event_id"],)).fetchall()
        else:
            orphan = None
            rows = con.execute("SELECT id,actor_user_id,tenant_id,action,outcome,target_type,target_id,created_at,previous_hash,event_hash FROM audit_events ORDER BY id").fetchall()
    if checkpoint:
        expected_signature = _audit_checkpoint_signature(checkpoint["last_event_id"], checkpoint["last_event_hash"], checkpoint["created_at"])
        if not hmac.compare_digest(checkpoint["signature"], expected_signature) or orphan:
            bad_id = orphan["id"] if orphan else checkpoint["last_event_id"]
            return {"valid": False, "checked": 0, "first_invalid_id": bad_id, "tamper_evident": True, "external_immutable_copy": False, "checkpoint_valid": False}
        previous = checkpoint["last_event_hash"]
    else:
        previous = "0" * 64
    checked = 0
    for row in rows:
        fields = (row["actor_user_id"], row["tenant_id"], row["action"], row["outcome"], row["target_type"], row["target_id"], row["created_at"])
        expected = _audit_event_hash(previous, fields)
        if not row["previous_hash"] or not row["event_hash"] or not hmac.compare_digest(row["previous_hash"], previous) or not hmac.compare_digest(row["event_hash"], expected):
            return {"valid": False, "checked": checked, "first_invalid_id": row["id"], "tamper_evident": True, "external_immutable_copy": False}
        previous = row["event_hash"]
        checked += 1
    return {"valid": True, "checked": checked, "first_invalid_id": None, "tamper_evident": True, "external_immutable_copy": False, "checkpoint_valid": True if checkpoint else None}


def _audit(actor: str | None, tenant: str | None, action: str, outcome: str, target_type: str = "none", target_id: str = "") -> None:
    with DB_LOCK, _db() as con:
        _append_audit_row(con, actor, tenant, action, outcome, target_type, target_id)


def _security_event(event_type: str, outcome: str, detail: str, user_id: str | None = None, tenant_id: str | None = None) -> None:
    detail = re.sub(r"(?i)(bearer\s+\S+|token\s*[:=]\s*\S+|secret\s*[:=]\s*\S+|password\s*[:=]\s*\S+)", "[REDACTED]", detail)[:180]
    with DB_LOCK, _db() as con:
        con.execute("INSERT INTO security_events(tenant_id,user_id,event_type,outcome,detail,created_at) VALUES(?,?,?,?,?,?)",
                    (tenant_id, user_id, event_type[:80], outcome[:40], detail, _now()))


def _rate_limited(key: str, max_count: int, window: int = 60) -> bool:
    now = time.time()
    with RATE_LOCK:
        if len(RATE_BUCKETS) > 4096 and key not in RATE_BUCKETS:
            for k in list(RATE_BUCKETS)[:512]:
                RATE_BUCKETS.pop(k, None)
        entries = RATE_BUCKETS.setdefault(key, [])
        entries[:] = [v for v in entries if now - v < window]
        if len(entries) >= max_count:
            return True
        entries.append(now)
        return False


def _client_rate_key(request: Request, bucket: str) -> str:
    # Cloudflare overwrites CF-Connecting-IP at its edge. The origin only listens
    # on loopback behind the outbound tunnel, so request.client alone would put
    # every visitor into one shared 127.0.0.1 bucket. Validate/canonicalize the
    # forwarded address and persist only a one-way digest, never the raw IP.
    forwarded = request.headers.get("cf-connecting-ip", "").strip()
    candidate = forwarded or (request.client.host if request.client else "unknown")
    try:
        client_ip = str(ipaddress.ip_address(candidate))
    except ValueError:
        client_ip = "unknown"
    return hashlib.sha256((bucket + "|" + client_ip).encode("utf-8", "ignore")).hexdigest()


def _json(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff"})


async def _body(request: Request) -> dict:
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
        raise ValueError("Content-Type must be application/json.")
    raw = bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw) > MAX_BODY:
            raise ValueError("Request is too large.")
    obj = json.loads(raw.decode("utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("JSON object required.")
    return obj


def _check_origin(request: Request) -> bool:
    origin = request.headers.get("origin", "")
    base = _base_url()
    if not base or not origin:
        return False
    return hmac.compare_digest(origin.rstrip("/"), base)


def _current_user(request: Request) -> dict | None:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token or len(token) > 256:
        return None
    with DB_LOCK, _db() as con:
        row = con.execute("""SELECT s.token_hash,s.csrf_hash,s.expires_at,s.revoked_at,
            u.id,u.email,u.display_name,u.role AS account_role,
            CASE WHEN u.role='owner' AND m.role='owner' THEN 'owner' ELSE m.role END AS role,
            m.role AS membership_role,u.status,t.id AS tenant_id,t.status AS tenant_status
            FROM sessions s JOIN users u ON u.id=s.user_id JOIN tenants t ON t.id=s.tenant_id
            JOIN memberships m ON m.tenant_id=s.tenant_id AND m.user_id=s.user_id
            WHERE s.token_hash=?""", (_hash(token),)).fetchone()
        if not row or row["revoked_at"] is not None or row["expires_at"] <= _now() or row["status"] != "active" or row["tenant_status"] != "active":
            return None
        # Owner access is continuously bound to the root-only Gmail allowlist,
        # not merely to a role value left in the database by a previous login.
        # Removing the owner email immediately demotes the account and revokes
        # every active session before any protected route can use this request.
        if row["account_role"] == "owner":
            configured_owner = _owner_email()
            if not configured_owner or not hmac.compare_digest(row["email"].lower(), configured_owner):
                own_tenant = con.execute("SELECT id FROM tenants WHERE owner_user_id=? ORDER BY created_at LIMIT 1", (row["id"],)).fetchone()
                con.execute("UPDATE users SET role='customer' WHERE id=?", (row["id"],))
                if own_tenant:
                    con.execute("UPDATE memberships SET role='viewer' WHERE tenant_id=? AND user_id=? AND role='owner'", (own_tenant["id"], row["id"]))
                con.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (_now(), row["id"]))
                if own_tenant:
                    _append_audit_row(con, row["id"], own_tenant["id"], "owner.allowlist.demote", "success", "user", row["id"], _now())
                _security_event("owner.allowlist.demote", "success", "Owner access removed because the server-side allowlist no longer matched.", row["id"], own_tenant["id"] if own_tenant else None)
                return None
        con.execute("UPDATE sessions SET last_seen_at=? WHERE token_hash=?", (_now(), _hash(token)))
        return dict(row)


def _require_user(request: Request) -> tuple[dict | None, JSONResponse | None]:
    user = _current_user(request)
    if not user:
        return None, _json({"error": "authentication_required"}, 401)
    return user, None


def _require_owner(user: dict) -> JSONResponse | None:
    if user.get("role") != "owner":
        _security_event("authorization.denied", "blocked", "owner-only route", user.get("id"), user.get("tenant_id"))
        _audit(user.get("id"), user.get("tenant_id"), "authorization.denied", "blocked", "route", "owner-only")
        return _json({"error": "forbidden"}, 403)
    return None


def _require_team_manager(user: dict) -> JSONResponse | None:
    if user.get("role") not in {"owner", "admin"}:
        _security_event("authorization.denied", "blocked", "team-manager-only route", user.get("id"), user.get("tenant_id"))
        _audit(user.get("id"), user.get("tenant_id"), "authorization.denied", "blocked", "route", "team-manager-only")
        return _json({"error": "forbidden"}, 403)
    return None


def _require_csrf(request: Request, user: dict) -> bool:
    if not _check_origin(request):
        return False
    supplied = request.headers.get("x-zevix-csrf", "")
    if len(supplied) < 32 or len(supplied) > 128:
        return False
    return hmac.compare_digest(_hash(supplied), user.get("csrf_hash", ""))


def _session_user(request: Request) -> dict | None:
    # Current row includes csrf hash; _current_user returns it as well.
    return _current_user(request)


def _cleanup_expired() -> None:
    now = _now()
    with DB_LOCK, _db() as con:
        con.execute("DELETE FROM sessions WHERE expires_at<? OR revoked_at IS NOT NULL", (now - 86400,))
        con.execute("DELETE FROM oauth_flows WHERE expires_at<?", (now,))
        con.execute("DELETE FROM api_keys WHERE expires_at<? AND revoked_at IS NULL", (now - 86400,))
        con.execute("DELETE FROM security_events WHERE created_at<?", (now - 180 * 86400,))
        con.execute("DELETE FROM security_events WHERE id NOT IN (SELECT id FROM security_events ORDER BY id DESC LIMIT 20000)")
        audit_rows = con.execute("SELECT id,created_at FROM audit_events ORDER BY id").fetchall()
        cutoff_id = 0
        total = len(audit_rows)
        for index, item in enumerate(audit_rows):
            too_old = item["created_at"] < now - 365 * 86400
            over_limit = (total - index) > 50000
            if too_old or over_limit:
                cutoff_id = item["id"]
            else:
                break
        if cutoff_id:
            _checkpoint_audit_prefix(con, cutoff_id)


async def _google_keys() -> list[dict]:
    now = time.time()
    if JWKS_CACHE["keys"] and now - JWKS_CACHE["fetched"] < 300:
        return JWKS_CACHE["keys"]
    async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        res = await client.get(GOOGLE_JWKS_URL, headers={"Accept": "application/json"})
    if res.status_code != 200 or len(res.content) > 256 * 1024:
        raise ValueError("Google signing keys are temporarily unavailable.")
    data = res.json()
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, list) or not keys:
        raise ValueError("Google signing-key response is invalid.")
    JWKS_CACHE.update({"fetched": now, "keys": keys})
    return keys


async def _verify_google_id_token(id_token: str, client_id: str, nonce: str) -> dict:
    if not id_token or len(id_token) > 20000:
        raise ValueError("Google did not return a valid ID token.")
    header = jwt.get_unverified_header(id_token)
    if header.get("alg") != "RS256" or not header.get("kid"):
        raise ValueError("Unsupported Google ID-token signature.")
    jwk = next((k for k in await _google_keys() if k.get("kid") == header.get("kid") and k.get("kty") == "RSA"), None)
    if not jwk:
        JWKS_CACHE["fetched"] = 0
        jwk = next((k for k in await _google_keys() if k.get("kid") == header.get("kid") and k.get("kty") == "RSA"), None)
    if not jwk:
        raise ValueError("Google signing key was not found.")
    public_key = jwt.PyJWK.from_dict(jwk, algorithm="RS256").key
    claims = jwt.decode(
        id_token, public_key, algorithms=["RS256"], audience=client_id,
        issuer=list(GOOGLE_ISSUERS), leeway=30,
        options={"require": ["iss", "sub", "aud", "exp", "iat", "nonce", "email", "email_verified"]},
    )
    email = str(claims.get("email", "")).strip().lower()
    if not re.fullmatch(r"[a-z0-9._%+-]+@gmail\.com", email):
        raise ValueError("Only verified Gmail accounts are accepted.")
    if claims.get("email_verified") is not True:
        raise ValueError("Google email verification is required.")
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        raise ValueError("Google nonce validation failed.")
    if len(str(claims.get("sub", ""))) < 8:
        raise ValueError("Google subject identifier is invalid.")
    return claims


def _create_user_and_session(claims: dict) -> tuple[str, str, dict]:
    now = _now()
    email = str(claims["email"]).lower()
    owner = _owner_email()
    role = "owner" if owner and hmac.compare_digest(email, owner) else "customer"
    google_sub = str(claims["sub"])
    display_name = re.sub(r"[\x00-\x1f\x7f]", " ", str(claims.get("name") or email.split("@", 1)[0]))[:100]
    user_id = str(uuid.uuid4())
    tenant_id = str(uuid.uuid4())
    session_token = secrets.token_urlsafe(48)
    csrf_token = secrets.token_urlsafe(32)
    with DB_LOCK, _db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM users WHERE google_sub=?", (google_sub,)).fetchone()
        if row:
            if row["email"].lower() != email:
                con.rollback()
                raise ValueError("Google identity email changed; contact support to reconcile the account.")
            user_id = row["id"]
            # Re-evaluate the global owner role on every verified login. Removing
            # an email from the root-only allowlist must not leave a stale owner.
            existing_role = "owner" if owner and hmac.compare_digest(email, owner) else "customer"
            if row["status"] != "active":
                con.rollback()
                raise ValueError("This account is not active.")
            con.execute("UPDATE users SET display_name=?,role=?,last_login_at=? WHERE id=?", (display_name, existing_role, now, user_id))
            role = existing_role
            tenant = con.execute("SELECT id FROM tenants WHERE owner_user_id=? ORDER BY created_at LIMIT 1", (user_id,)).fetchone()
            if not tenant:
                con.rollback()
                raise RuntimeError("Account tenant record is missing; refusing to create a partial session.")
            own_tenant_id = tenant["id"]
            if existing_role == "owner":
                con.execute("UPDATE memberships SET role='owner' WHERE tenant_id=? AND user_id=?", (own_tenant_id, user_id))
                tenant_id = own_tenant_id
            else:
                con.execute("UPDATE memberships SET role='viewer' WHERE tenant_id=? AND user_id=? AND role='owner'", (own_tenant_id, user_id))
                pref = con.execute("""SELECT p.tenant_id FROM user_tenant_preferences p
                    JOIN memberships m ON m.tenant_id=p.tenant_id AND m.user_id=p.user_id
                    JOIN tenants t ON t.id=p.tenant_id
                    WHERE p.user_id=? AND t.status='active'""", (user_id,)).fetchone()
                tenant_id = pref["tenant_id"] if pref else own_tenant_id
            # Migrate older accounts into the preference table without changing
            # their selected workspace.
            con.execute("INSERT INTO user_tenant_preferences(user_id,tenant_id,updated_at) VALUES(?,?,?) ON CONFLICT(user_id) DO NOTHING", (user_id, tenant_id, now))
        else:
            tenant_name = (display_name + " workspace")[:120]
            con.execute("INSERT INTO users(id,google_sub,email,display_name,role,status,created_at,last_login_at) VALUES(?,?,?,?,?,'active',?,?)",
                        (user_id, google_sub, email, display_name, role, now, now))
            con.execute("INSERT INTO tenants(id,owner_user_id,name,status,created_at) VALUES(?,?,?,'active',?)", (tenant_id, user_id, tenant_name, now))
            con.execute("INSERT INTO memberships(tenant_id,user_id,role,created_at) VALUES(?,?,?,?)", (tenant_id, user_id, "owner" if role == "owner" else "viewer", now))
            con.execute("INSERT INTO user_tenant_preferences(user_id,tenant_id,updated_at) VALUES(?,?,?)", (user_id, tenant_id, now))
        con.execute("INSERT INTO sessions(token_hash,user_id,tenant_id,csrf_hash,created_at,expires_at,last_seen_at) VALUES(?,?,?,?,?,?,?)",
                    (_hash(session_token), user_id, tenant_id, _hash(csrf_token), now, now + SESSION_TTL, now))
        con.execute("INSERT INTO security_events(tenant_id,user_id,event_type,outcome,detail,created_at) VALUES(?,?,?,?,?,?)",
                    (tenant_id, user_id, "auth.login", "success", "Google OIDC login succeeded.", now))
        membership = con.execute("SELECT role FROM memberships WHERE tenant_id=? AND user_id=?", (tenant_id, user_id)).fetchone()
        if not membership:
            con.rollback()
            raise RuntimeError("Selected workspace membership is missing.")
        effective_role = "owner" if role == "owner" and membership["role"] == "owner" else membership["role"]
        _append_audit_row(con, user_id, tenant_id, "auth.login", "success", "session", "google-oidc", now)
        con.commit()
    return session_token, csrf_token, {"id": user_id, "email": email, "name": display_name, "role": role, "membership_role": effective_role, "tenant_id": tenant_id}


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL, httponly=True, secure=True, samesite="lax", path="/platform")


def _clear_state_cookie(response: Response) -> None:
    response.delete_cookie(STATE_COOKIE, path="/platform/auth", secure=True, httponly=True, samesite="lax")


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/platform", secure=True, httponly=True, samesite="lax")
    _clear_state_cookie(response)


def _set_state_cookie(response: Response, value: str) -> None:
    response.set_cookie(STATE_COOKIE, value, max_age=OAUTH_FLOW_TTL, httponly=True, secure=True, samesite="lax", path="/platform/auth")


async def _google_login(request: Request):
    client_id, _ = _google_config()
    base = _base_url()
    if not client_id or not base or not _owner_email():
        return _json({"error": "google_login_not_configured", "message": "Configure a stable HTTPS hostname, Google OAuth client ID/secret and owner-email allowlist on the VPS."}, 503)
    if _rate_limited(_client_rate_key(request, "google-login"), 12):
        return _json({"error": "rate_limited"}, 429)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    now = _now()
    with DB_LOCK, _db() as con:
        con.execute("INSERT INTO oauth_flows(state_hash,nonce,verifier,created_at,expires_at) VALUES(?,?,?,?,?)",
                    (_hash(state), nonce, verifier, now, now + OAUTH_FLOW_TTL))
    redirect_uri = base + "/platform/auth/callback"
    query = {
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": "openid email profile", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256", "access_type": "online", "prompt": "select_account",
    }
    response = RedirectResponse(GOOGLE_AUTH_URL + "?" + urlencode(query), status_code=302, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    _set_state_cookie(response, state)
    return response


async def _google_callback(request: Request):
    code = request.query_params.get("code", "")
    state = request.query_params.get("state", "")
    cookie_state = request.cookies.get(STATE_COOKIE, "")
    if not code or len(code) > 4096 or not state or not cookie_state or not hmac.compare_digest(state, cookie_state):
        _security_event("auth.oauth_callback", "blocked", "OAuth state/cookie validation failed.")
        response = RedirectResponse("/platform?login_error=state", status_code=303)
        _clear_auth_cookies(response)
        return response
    with DB_LOCK, _db() as con:
        flow = con.execute("SELECT * FROM oauth_flows WHERE state_hash=? AND expires_at>?", (_hash(state), _now())).fetchone()
        con.execute("DELETE FROM oauth_flows WHERE state_hash=?", (_hash(state),))
    if not flow:
        _security_event("auth.oauth_callback", "blocked", "Expired or replayed OAuth state.")
        response = RedirectResponse("/platform?login_error=expired", status_code=303)
        _clear_auth_cookies(response)
        return response
    client_id, client_secret = _google_config()
    base = _base_url()
    if not client_id or not client_secret or not base:
        return _json({"error": "google_login_not_configured"}, 503)
    redirect_uri = base + "/platform/auth/callback"
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            token_response = await client.post(GOOGLE_TOKEN_URL, data={
                "code": code, "client_id": client_id, "client_secret": client_secret,
                "redirect_uri": redirect_uri, "grant_type": "authorization_code", "code_verifier": flow["verifier"],
            }, headers={"Accept": "application/json"})
        if token_response.status_code != 200 or len(token_response.content) > 65536:
            raise ValueError("Google authorization-code exchange failed.")
        token_data = token_response.json()
        claims = await _verify_google_id_token(str(token_data.get("id_token", "")), client_id, flow["nonce"])
        session_token, csrf_token, user = _create_user_and_session(claims)
        response = RedirectResponse("/platform", status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        _set_session_cookie(response, session_token)
        _clear_state_cookie(response)
        response.headers["X-Zevix-Login"] = "success"
        return response
    except Exception as exc:
        _security_event("auth.oauth_callback", "failed", type(exc).__name__)
        response = RedirectResponse("/platform?login_error=failed", status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        _clear_auth_cookies(response)
        return response


def _public_incidents() -> list[dict[str, Any]]:
    with DB_LOCK, _db() as con:
        rows = con.execute("SELECT title,summary,severity,status,created_at,updated_at FROM incidents WHERE public=1 AND status!='resolved' ORDER BY updated_at DESC LIMIT 20").fetchall()
        return [dict(row) for row in rows]


def _plan_rows() -> list[dict[str, Any]]:
    with DB_LOCK, _db() as con:
        rows = con.execute("SELECT code,title,price_minor,currency,active,limits_json FROM plans ORDER BY CASE code WHEN 'free' THEN 0 WHEN 'developer' THEN 1 ELSE 2 END").fetchall()
    return [{"code": r["code"], "title": r["title"], "price_minor": r["price_minor"], "currency": r["currency"], "active": bool(r["active"]), "limits": json.loads(r["limits_json"])} for r in rows]


def _tenant_subscription(con: sqlite3.Connection, tenant_id: str) -> dict | None:
    now = _now()
    row = con.execute("""SELECT s.status,s.plan_code,s.starts_at,s.ends_at,p.limits_json,p.active,p.price_minor
        FROM subscriptions s JOIN plans p ON p.code=s.plan_code
        WHERE s.tenant_id=? AND s.status='active' AND p.active=1
          AND (s.starts_at IS NULL OR s.starts_at<=?)
          AND (s.ends_at IS NULL OR s.ends_at>?)
        ORDER BY s.created_at DESC LIMIT 1""", (tenant_id, now, now)).fetchone()
    if not row:
        return None
    return {"status": row["status"], "plan_code": row["plan_code"], "starts_at": row["starts_at"], "ends_at": row["ends_at"], "limits": json.loads(row["limits_json"]), "paid": row["plan_code"] != "free" and row["price_minor"] not in (None, 0)}


def _user_payload(user: dict) -> dict:
    with DB_LOCK, _db() as con:
        sub = _tenant_subscription(con, user["tenant_id"])
    return {"id": user["id"], "email": user["email"], "display_name": user["display_name"], "role": user["role"], "tenant_id": user["tenant_id"], "subscription": sub, "free_mode": sub is None, "customer_writes_enabled": False}


def _owner_overview() -> dict:
    with DB_LOCK, _db() as con:
        stats = {
            "customers": con.execute("SELECT COUNT(*) AS n FROM users WHERE role='customer'").fetchone()["n"],
            "tenants": con.execute("SELECT COUNT(*) AS n FROM tenants").fetchone()["n"],
            "pending_payments": con.execute("SELECT COUNT(*) AS n FROM payment_notices WHERE status='pending_review'").fetchone()["n"],
            "open_tickets": con.execute("SELECT COUNT(*) AS n FROM support_tickets WHERE status='open'").fetchone()["n"],
            "open_incidents": con.execute("SELECT COUNT(*) AS n FROM incidents WHERE status!='resolved'").fetchone()["n"],
            "security_events_24h": con.execute("SELECT COUNT(*) AS n FROM security_events WHERE created_at> ?", (_now()-86400,)).fetchone()["n"],
            "projects": con.execute("SELECT COUNT(*) AS n FROM projects").fetchone()["n"],
        }
    return stats


def _session_headers() -> dict:
    return {"Cache-Control": "no-store", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def register_platform_routes(mcp) -> None:
    _init_db()

    ui_path = Path(__file__).resolve().with_name("platform.html")

    @mcp.custom_route("/platform", methods=["GET"])
    async def platform_page(_request: Request):
        if not ui_path.is_file() or ui_path.is_symlink():
            return HTMLResponse("ZEVIX platform UI is unavailable.", status_code=503, headers=_session_headers())
        try:
            content = ui_path.read_text(encoding="utf-8")
        except OSError:
            return HTMLResponse("ZEVIX platform UI is unavailable.", status_code=503, headers=_session_headers())
        nonce = secrets.token_urlsafe(18)
        if content.count("<script nonce=\"__ZEVIX_NONCE__\">") != 1:
            return HTMLResponse("Platform UI integrity check failed.", status_code=503, headers=_session_headers())
        content = content.replace('<script nonce="__ZEVIX_NONCE__">', f'<script nonce="{nonce}">', 1)
        return HTMLResponse(content, headers={**_session_headers(), "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'", "X-Frame-Options": "DENY", "Permissions-Policy": "camera=(), microphone=(), geolocation=()"})

    @mcp.custom_route("/platform/auth/google", methods=["GET"])
    async def platform_google_login(request: Request):
        return await _google_login(request)

    @mcp.custom_route("/platform/auth/callback", methods=["GET"])
    async def platform_google_callback(request: Request):
        return await _google_callback(request)

    @mcp.custom_route("/platform/api/session", methods=["GET"])
    async def platform_session(request: Request):
        _cleanup_expired()
        user = _session_user(request)
        if not user:
            return _json({"authenticated": False}, 200)
        return _json({"authenticated": True, "user": _user_payload(user), "csrf_token": None, "capabilities": {"customer_login": True, "plans_view": True, "projects_write": False, "deployments": False, "compute_provisioning": False, "admin": user["role"] == "owner"}})

    @mcp.custom_route("/platform/api/me", methods=["GET"])
    async def platform_me(request: Request):
        user, error = _require_user(request)
        if error:
            return error
        # CSRF token is stored as a hash; issue a short-lived per-session token
        # through a separate readable, same-origin endpoint and rotate after use.
        raw = secrets.token_urlsafe(32)
        with DB_LOCK, _db() as con:
            con.execute("UPDATE sessions SET csrf_hash=? WHERE token_hash=?", (_hash(raw), user["token_hash"]))
        return _json({"user": _user_payload(user), "csrf_token": raw, "capabilities": {"projects_write": False, "deployments": False, "compute_provisioning": False, "admin": user["role"] == "owner"}})

    @mcp.custom_route("/platform/api/logout", methods=["POST"])
    async def platform_logout(request: Request):
        user, error = _require_user(request)
        if error:
            response = _json({"ok": True})
            _clear_auth_cookies(response)
            return response
        if not _require_csrf(request, user):
            return _json({"error": "csrf_or_origin_check_failed"}, 403)
        with DB_LOCK, _db() as con:
            con.execute("UPDATE sessions SET revoked_at=? WHERE token_hash=?", (_now(), user["token_hash"]))
        _audit(user["id"], user["tenant_id"], "auth.logout", "success", "session", "current")
        response = _json({"ok": True})
        _clear_auth_cookies(response)
        return response

    @mcp.custom_route("/platform/api/plans", methods=["GET"])
    async def platform_plans(_request: Request):
        return _json({"plans": _plan_rows(), "checkout_enabled": False, "payment_provider": "manual_notice_only"})

    @mcp.custom_route("/platform/api/dashboard", methods=["GET"])
    async def platform_dashboard(request: Request):
        user, error = _require_user(request)
        if error: return error
        if user["role"] == "owner":
            return _json({"role": "owner", "stats": _owner_overview(), "providers": adapter_status(), "ha": {"mode": "single_instance", "ready": False}, "security": {"customer_isolation": "tenant_scoped_database_records; provider isolation not configured", "waf": "external_configuration_required", "offsite_backup": adapter_status()["object_storage"]["configured"]}})
        with DB_LOCK, _db() as con:
            counts = {
                "projects": con.execute("SELECT COUNT(*) AS n FROM projects WHERE tenant_id=?", (user["tenant_id"],)).fetchone()["n"],
                "deployments": con.execute("SELECT COUNT(*) AS n FROM deployments WHERE tenant_id=?", (user["tenant_id"],)).fetchone()["n"],
                "domains": con.execute("SELECT COUNT(*) AS n FROM domains WHERE tenant_id=?", (user["tenant_id"],)).fetchone()["n"],
                "support_open": con.execute("SELECT COUNT(*) AS n FROM support_tickets WHERE tenant_id=? AND status='open'", (user["tenant_id"],)).fetchone()["n"],
            }
            sub = _tenant_subscription(con, user["tenant_id"])
        return _json({"role": "customer", "counts": counts, "subscription": sub, "mode": "view_only_without_active_subscription"})

    @mcp.custom_route("/platform/api/resources", methods=["GET"])
    async def platform_resources(request: Request):
        user, error = _require_user(request)
        if error: return error
        with DB_LOCK, _db() as con:
            query = lambda table: [dict(x) for x in con.execute(f"SELECT id,status,created_at FROM {table} WHERE tenant_id=? ORDER BY created_at DESC LIMIT 50", (user["tenant_id"],)).fetchall()]
            return _json({"projects": query("projects"), "deployments": query("deployments"), "domains": query("domains"), "databases": query("data_services"), "volumes": query("volumes")})

    @mcp.custom_route("/platform/api/notifications", methods=["GET"])
    async def platform_notifications_get(request: Request):
        user, error = _require_user(request)
        if error: return error
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,kind,title,body,read_at,created_at FROM notifications WHERE tenant_id=? AND user_id=? ORDER BY created_at DESC LIMIT 50", (user["tenant_id"], user["id"])).fetchall()
        return _json({"notifications": [dict(row) for row in rows], "email_delivery": False})

    @mcp.custom_route("/platform/api/notifications/read", methods=["POST"])
    async def platform_notifications_read(request: Request):
        user, error = _require_user(request)
        if error: return error
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            notification_id = str(body.get("id", ""))
            if not notification_id: raise ValueError("Notification id is required.")
            with DB_LOCK, _db() as con:
                cur = con.execute("UPDATE notifications SET read_at=? WHERE id=? AND tenant_id=? AND user_id=? AND read_at IS NULL", (_now(), notification_id, user["tenant_id"], user["id"]))
            return _json({"ok": bool(cur.rowcount)})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/support", methods=["GET"])
    async def platform_support_get(request: Request):
        user, error = _require_user(request)
        if error: return error
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,subject,status,priority,created_at FROM support_tickets WHERE tenant_id=? ORDER BY created_at DESC LIMIT 100", (user["tenant_id"],)).fetchall()
        return _json({"tickets": [dict(x) for x in rows]})

    @mcp.custom_route("/platform/api/support", methods=["POST"])
    async def platform_support_post(request: Request):
        user, error = _require_user(request)
        if error: return error
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        if _rate_limited(f"support:{user['id']}", 5, 3600): return _json({"error": "rate_limited"}, 429)
        try:
            body = await _body(request)
            subject = str(body.get("subject", "")).strip()
            detail = str(body.get("message", "")).strip()
            if not 3 <= len(subject) <= 120 or not 10 <= len(detail) <= 4000: raise ValueError("Subject or message length is invalid.")
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)
        ticket_id = str(uuid.uuid4())
        with DB_LOCK, _db() as con:
            con.execute("INSERT INTO support_tickets(id,tenant_id,user_id,subject,body,created_at) VALUES(?,?,?,?,?,?)", (ticket_id,user["tenant_id"],user["id"],subject,detail,_now()))
        _audit(user["id"], user["tenant_id"], "support.ticket.create", "success", "ticket", ticket_id)
        return _json({"ok": True, "ticket_id": ticket_id, "status": "open"}, 201)

    @mcp.custom_route("/platform/api/abuse-report", methods=["POST"])
    async def platform_abuse_report(request: Request):
        user, error = _require_user(request)
        if error: return error
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        if _rate_limited(f"abuse-report:{user['id']}", 5, 3600): return _json({"error": "rate_limited"}, 429)
        try:
            body = await _body(request)
            category = str(body.get("category", "")).strip().lower()
            target = str(body.get("target", "")).strip()
            detail = str(body.get("details", "")).strip()
            if category not in {"phishing", "malware", "spam", "impersonation", "other"}: raise ValueError("Unsupported abuse category.")
            if not 3 <= len(target) <= 300 or not 10 <= len(detail) <= 3000: raise ValueError("Target or details length is invalid.")
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)
        report_id = str(uuid.uuid4())
        with DB_LOCK, _db() as con:
            con.execute("INSERT INTO abuse_reports(id,reporter_user_id,category,target,details,created_at) VALUES(?,?,?,?,?,?)", (report_id,user["id"],category,target,detail,_now()))
        _audit(user["id"], user["tenant_id"], "abuse.report.create", "success", "report", report_id)
        return _json({"ok": True, "report_id": report_id, "status": "new"}, 201)

    @mcp.custom_route("/platform/api/payment-notices", methods=["GET"])
    async def platform_payment_get(request: Request):
        user, error = _require_user(request)
        if error: return error
        with DB_LOCK, _db() as con:
            if user["role"] == "owner":
                rows = con.execute("SELECT id,tenant_id,plan_code,reference,amount_minor,status,review_note,created_at FROM payment_notices ORDER BY created_at DESC LIMIT 100").fetchall()
            else:
                rows = con.execute("SELECT id,plan_code,reference,amount_minor,status,created_at FROM payment_notices WHERE tenant_id=? ORDER BY created_at DESC LIMIT 50", (user["tenant_id"],)).fetchall()
        return _json({"notices": [dict(x) for x in rows], "automatic_verification": False})

    @mcp.custom_route("/platform/api/payment-notices", methods=["POST"])
    async def platform_payment_post(request: Request):
        user, error = _require_user(request)
        if error: return error
        if user["role"] == "owner": return _json({"error": "owner_cannot_submit_customer_payment_notice"}, 403)
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        if _rate_limited(f"payment-notice:{user['id']}", 5, 3600): return _json({"error": "rate_limited"}, 429)
        try:
            body = await _body(request)
            plan = str(body.get("plan_code", ""))
            reference = re.sub(r"[^A-Za-z0-9._/-]", "", str(body.get("reference", ""))).upper()[:100]
            row = None
            with DB_LOCK, _db() as con:
                row = con.execute("SELECT price_minor,active FROM plans WHERE code=?", (plan,)).fetchone()
            if not row or plan == "free" or row["price_minor"] is None or not row["active"]:
                raise ValueError("This paid plan is not configured for checkout yet.")
            if not 6 <= len(reference) <= 100: raise ValueError("Enter a valid transaction reference.")
            notice_id = str(uuid.uuid4())
            with DB_LOCK, _db() as con:
                duplicate = con.execute("SELECT id FROM payment_notices WHERE upper(reference)=? LIMIT 1", (reference,)).fetchone()
                if duplicate:
                    return _json({"error": "payment_reference_already_submitted", "message": "This transaction reference has already been submitted for review."}, 409)
                con.execute("INSERT INTO payment_notices(id,tenant_id,user_id,plan_code,reference,amount_minor,created_at) VALUES(?,?,?,?,?,?,?)", (notice_id,user["tenant_id"],user["id"],plan,reference,row["price_minor"],_now()))
            _audit(user["id"], user["tenant_id"], "payment.notice.submit", "pending_review", "payment_notice", notice_id)
            return _json({"ok": True, "notice_id": notice_id, "status": "pending_review", "entitlement_changed": False}, 201)
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/privacy", methods=["GET"])
    async def platform_privacy_get(request: Request):
        user, error = _require_user(request)
        if error: return error
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,request_type,status,created_at,completed_at FROM privacy_requests WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (user["id"],)).fetchall()
        return _json({"requests": [dict(x) for x in rows], "export_enabled": True, "deletion_mode": "reviewed_request"})

    @mcp.custom_route("/platform/api/privacy", methods=["POST"])
    async def platform_privacy_post(request: Request):
        user, error = _require_user(request)
        if error: return error
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            kind = body.get("type")
            if kind not in {"export", "deletion"}: raise ValueError("Request must be export or deletion.")
            request_id = str(uuid.uuid4())
            with DB_LOCK, _db() as con:
                con.execute("INSERT INTO privacy_requests(id,tenant_id,user_id,request_type,created_at) VALUES(?,?,?,?,?)", (request_id,user["tenant_id"],user["id"],kind,_now()))
            _audit(user["id"], user["tenant_id"], f"privacy.{kind}.request", "pending", "privacy_request", request_id)
            return _json({"ok": True, "request_id": request_id, "status": "pending_review", "message": "Requests are reviewed to preserve security, legal and payment records where retention is required."}, 201)
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/api-keys", methods=["GET"])
    async def platform_api_keys_get(request: Request):
        user, error = _require_user(request)
        if error: return error
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,prefix,scopes_json,created_at,expires_at,revoked_at FROM api_keys WHERE tenant_id=? AND user_id=? ORDER BY created_at DESC LIMIT 50", (user["tenant_id"],user["id"])).fetchall()
        return _json({"keys": [{**dict(x), "scopes": json.loads(x["scopes_json"])} for x in rows]})

    @mcp.custom_route("/platform/api/api-keys", methods=["POST"])
    async def platform_api_keys_post(request: Request):
        user, error = _require_user(request)
        if error: return error
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        with DB_LOCK, _db() as con:
            subscription = _tenant_subscription(con, user["tenant_id"])
        if not subscription or not subscription.get("paid"):
            return _json({"error": "paid_subscription_required", "message": "API keys are disabled for free/view-only accounts."}, 403)
        try:
            body = await _body(request)
            label = re.sub(r"[^A-Za-z0-9 _.-]", "", str(body.get("label", "")))[:50].strip()
            scopes = body.get("scopes", [])
            if not label or not isinstance(scopes, list) or not scopes or len(scopes) > 3: raise ValueError("Provide a label and one to three read-only scopes.")
            allowed = {"projects:read", "deployments:read", "usage:read"}
            if any(s not in allowed for s in scopes): raise ValueError("Only read-only API scopes are enabled in this release.")
            days = body.get("days", 30)
            if not isinstance(days, int) or isinstance(days, bool) or days < 1 or days > 90: raise ValueError("API-key expiry must be 1 to 90 days.")
            raw = "zvk_ro_" + secrets.token_urlsafe(36)
            key_id = str(uuid.uuid4())
            now = _now()
            with DB_LOCK, _db() as con:
                con.execute("INSERT INTO api_keys(id,tenant_id,user_id,key_hash,prefix,scopes_json,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?)", (key_id,user["tenant_id"],user["id"],_hash(raw),raw[:14],json.dumps(sorted(set(scopes))),now,now+days*86400))
            _audit(user["id"], user["tenant_id"], "api_key.create", "success", "api_key", key_id)
            return _json({"ok": True, "id": key_id, "key": raw, "warning": "Copy this key now. It cannot be retrieved later."}, 201)
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/api-keys/revoke", methods=["POST"])
    async def platform_api_keys_revoke(request: Request):
        user, error = _require_user(request)
        if error: return error
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            key_id = str(body.get("id", ""))
            with DB_LOCK, _db() as con:
                cur = con.execute("UPDATE api_keys SET revoked_at=? WHERE id=? AND tenant_id=? AND user_id=? AND revoked_at IS NULL", (_now(),key_id,user["tenant_id"],user["id"]))
            _audit(user["id"], user["tenant_id"], "api_key.revoke", "success" if cur.rowcount else "not_found", "api_key", key_id)
            return _json({"ok": bool(cur.rowcount)})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    def _api_key_identity(request: Request, required_scope: str) -> dict | None:
        auth = request.headers.get("authorization", "")
        scheme, _, raw = auth.partition(" ")
        if scheme.lower() != "bearer" or not raw.startswith("zvk_ro_") or len(raw) > 160:
            return None
        with DB_LOCK, _db() as con:
            row = con.execute("""SELECT k.id,k.tenant_id,k.user_id,k.scopes_json,k.expires_at,k.revoked_at,
                u.status AS user_status,t.status AS tenant_status,
                EXISTS(SELECT 1 FROM subscriptions s JOIN plans p ON p.code=s.plan_code
                    WHERE s.tenant_id=k.tenant_id AND s.status='active' AND p.active=1
                      AND p.price_minor>0 AND (s.starts_at IS NULL OR s.starts_at<=?)
                      AND (s.ends_at IS NULL OR s.ends_at>?)) AS paid_entitlement
                FROM api_keys k JOIN users u ON u.id=k.user_id JOIN tenants t ON t.id=k.tenant_id
                WHERE k.key_hash=?""", (_now(), _now(), _hash(raw))).fetchone()
        if not row or row["revoked_at"] is not None or row["expires_at"] <= _now() or row["user_status"] != "active" or row["tenant_status"] != "active" or not row["paid_entitlement"]:
            return None
        try:
            scopes = json.loads(row["scopes_json"])
        except Exception:
            return None
        if required_scope not in scopes:
            return None
        return dict(row)

    @mcp.custom_route("/platform/v1/whoami", methods=["GET"])
    async def platform_v1_whoami(request: Request):
        identity = _api_key_identity(request, "projects:read") or _api_key_identity(request, "usage:read")
        if not identity:
            return _json({"error": "invalid_or_insufficient_api_key"}, 401)
        with DB_LOCK, _db() as con:
            user = con.execute("SELECT email,display_name FROM users WHERE id=?", (identity["user_id"],)).fetchone()
        return _json({"tenant_id": identity["tenant_id"], "user": dict(user) if user else None, "scopes": json.loads(identity["scopes_json"])})

    @mcp.custom_route("/platform/v1/projects", methods=["GET"])
    async def platform_v1_projects(request: Request):
        identity = _api_key_identity(request, "projects:read")
        if not identity:
            return _json({"error": "invalid_or_insufficient_api_key"}, 401)
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,name,kind,runtime,status,created_at FROM projects WHERE tenant_id=? ORDER BY created_at DESC LIMIT 100", (identity["tenant_id"],)).fetchall()
        return _json({"projects": [dict(row) for row in rows]})

    @mcp.custom_route("/platform/v1/usage", methods=["GET"])
    async def platform_v1_usage(request: Request):
        identity = _api_key_identity(request, "usage:read")
        if not identity:
            return _json({"error": "invalid_or_insufficient_api_key"}, 401)
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT resource,quantity,unit,sampled_at FROM usage_samples WHERE tenant_id=? ORDER BY sampled_at DESC LIMIT 500", (identity["tenant_id"],)).fetchall()
        return _json({"usage": [dict(row) for row in rows], "source": "provider_metering_unconfigured"})

    @mcp.custom_route("/platform/api/privacy/export", methods=["GET"])
    async def platform_privacy_export(request: Request):
        user, error = _require_user(request)
        if error: return error
        tenant = user["tenant_id"]
        export: dict[str, Any] = {"export_version": 1, "generated_at": _now(), "account": {"id": user["id"], "email": user["email"], "display_name": user["display_name"]}}
        allowed = {"projects": "SELECT id,name,kind,runtime,status,created_at FROM projects WHERE tenant_id=?", "deployments": "SELECT id,project_id,status,source_kind,created_at,completed_at FROM deployments WHERE tenant_id=?", "domains": "SELECT id,project_id,hostname,status,created_at FROM domains WHERE tenant_id=?", "support_tickets": "SELECT id,subject,body,status,priority,created_at FROM support_tickets WHERE tenant_id=?", "payment_notices": "SELECT id,plan_code,reference,amount_minor,status,created_at,reviewed_at FROM payment_notices WHERE tenant_id=?", "privacy_requests": "SELECT id,request_type,status,created_at,completed_at FROM privacy_requests WHERE tenant_id=?"}
        with DB_LOCK, _db() as con:
            for name, query in allowed.items():
                export[name] = [dict(row) for row in con.execute(query + " ORDER BY created_at DESC LIMIT 500", (tenant,)).fetchall()]
        _audit(user["id"], tenant, "privacy.export", "success", "tenant", tenant)
        return Response(json.dumps(export, ensure_ascii=False, separators=(",", ":")), media_type="application/json", headers={"Content-Disposition": 'attachment; filename="zevix-account-export.json"', "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @mcp.custom_route("/platform/api/admin/abuse-reports", methods=["GET"])
    async def platform_admin_abuse_reports(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,reporter_user_id,category,target,details,status,created_at FROM abuse_reports ORDER BY created_at DESC LIMIT 200").fetchall()
        return _json({"reports": [dict(row) for row in rows]})

    @mcp.custom_route("/platform/api/admin/abuse-reports/update", methods=["POST"])
    async def platform_admin_abuse_update(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            report_id = str(body.get("report_id", ""))
            status = body.get("status")
            if status not in {"triaging", "actioned", "rejected"}: raise ValueError("Unsupported abuse-report status.")
            with DB_LOCK, _db() as con:
                cur = con.execute("UPDATE abuse_reports SET status=? WHERE id=? AND status NOT IN ('actioned','rejected')", (status, report_id))
            _audit(user["id"], user["tenant_id"], "abuse.report.update", status if cur.rowcount else "not_found", "abuse_report", report_id)
            return _json({"ok": bool(cur.rowcount), "status": status if cur.rowcount else None})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/admin/overview", methods=["GET"])
    async def platform_admin_overview(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        return _json({"stats": _owner_overview(), "providers": adapter_status(), "ha": {"mode": "single_instance", "ready": False, "reason": "A second control-plane host and external database are required."}, "launch_gate": "blocked_until_identity_provider_compute_payment_and_security_review_are_configured"})

    @mcp.custom_route("/platform/api/admin/notifications", methods=["GET"])
    async def platform_admin_notifications(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,tenant_id,user_id,kind,title,read_at,created_at FROM notifications ORDER BY created_at DESC LIMIT 300").fetchall()
        return _json({"notifications": [dict(row) for row in rows], "email_delivery": False})

    @mcp.custom_route("/platform/api/admin/announcements", methods=["POST"])
    async def platform_admin_announcement(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        if _rate_limited(f"platform-announcement:{user['id']}", 10, 86400): return _json({"error": "rate_limited"}, 429)
        try:
            body = await _body(request)
            title = re.sub(r"[\x00-\x1f\x7f]", " ", str(body.get("title", ""))).strip()
            detail = re.sub(r"[\x00-\x1f\x7f]", " ", str(body.get("body", ""))).strip()
            if not 4 <= len(title) <= 120 or not 10 <= len(detail) <= 1200: raise ValueError("Announcement title or body length is invalid.")
            now = _now()
            created = 0
            with DB_LOCK, _db() as con:
                # Deliver one in-dashboard record per active workspace membership.
                # A member of more than one tenant must not lose announcements
                # merely because their saved workspace preference changed.
                recipients = con.execute("""SELECT DISTINCT m.user_id, m.tenant_id
                    FROM memberships m JOIN users u ON u.id=m.user_id AND u.status='active'
                    JOIN tenants t ON t.id=m.tenant_id AND t.status='active'
                    ORDER BY m.user_id, m.tenant_id""").fetchall()
                if len(recipients) > 10000: raise ValueError("Recipient cap exceeded; use a targeted announcement workflow.")
                for recipient in recipients:
                    con.execute("INSERT INTO notifications(id,tenant_id,user_id,kind,title,body,created_at) VALUES(?,?,?,?,?,?,?)",
                                (str(uuid.uuid4()), recipient["tenant_id"], recipient["user_id"], "announcement", title, detail, now))
                    created += 1
            _audit(user["id"], user["tenant_id"], "announcement.publish", "success", "notification_batch", str(created))
            return _json({"ok": True, "recipients": created, "email_delivery": False, "delivery": "in_dashboard_only"}, 201)
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/admin/customers", methods=["GET"])
    async def platform_admin_customers(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT u.id,u.email,u.display_name,u.role,u.status,u.created_at,u.last_login_at,t.id AS tenant_id,t.name AS tenant_name FROM users u JOIN tenants t ON t.owner_user_id=u.id ORDER BY u.created_at DESC LIMIT 500").fetchall()
        return _json({"customers": [dict(x) for x in rows]})

    @mcp.custom_route("/platform/api/admin/payment-review", methods=["POST"])
    async def platform_admin_payment_review(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            notice_id = str(body.get("notice_id", ""))
            decision = body.get("decision")
            note = re.sub(r"[\x00-\x1f\x7f]", " ", str(body.get("note", "")))[:500]
            if decision not in {"manual_verified", "rejected", "refunded"} or len(note) < 8: raise ValueError("A decision and review note are required.")
            with DB_LOCK, _db() as con:
                row = con.execute("SELECT id,status FROM payment_notices WHERE id=?", (notice_id,)).fetchone()
                if not row: return _json({"error": "not_found"}, 404)
                if row["status"] != "pending_review": return _json({"error": "already_reviewed"}, 409)
                con.execute("UPDATE payment_notices SET status=?,review_note=?,reviewed_by=?,reviewed_at=? WHERE id=?", (decision,note,user["id"],_now(),notice_id))
            _audit(user["id"], user["tenant_id"], "payment.review", decision, "payment_notice", notice_id)
            return _json({"ok": True, "status": decision, "entitlement_activated": False, "reason": "Payment review is recorded, but paid service activation remains disabled until a permitted merchant/settlement process and compute provider are configured."})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/team", methods=["GET"])
    async def platform_team_get(request: Request):
        user, error = _require_user(request)
        if error: return error
        with DB_LOCK, _db() as con:
            members = con.execute("""SELECT u.id,u.email,u.display_name,m.role,m.created_at
                FROM memberships m JOIN users u ON u.id=m.user_id
                WHERE m.tenant_id=? ORDER BY CASE m.role WHEN 'owner' THEN 0 ELSE 1 END,m.created_at""", (user["tenant_id"],)).fetchall()
            invites = []
            can_manage = user["role"] in {"owner", "admin"}
            if can_manage:
                invites = con.execute("SELECT id,email,role,created_at,expires_at,accepted_at,revoked_at FROM tenant_invites WHERE tenant_id=? ORDER BY created_at DESC LIMIT 50", (user["tenant_id"],)).fetchall()
        return _json({"members": [dict(x) for x in members], "invitations": [dict(x) for x in invites], "can_manage": can_manage})

    @mcp.custom_route("/platform/api/team/invitations", methods=["POST"])
    async def platform_team_invite(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_team_manager(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        if _rate_limited(f"team-invite:{user['id']}", 10, 3600): return _json({"error": "rate_limited"}, 429)
        try:
            body = await _body(request)
            email = str(body.get("email", "")).strip().lower()
            role = body.get("role")
            allowed = {"admin", "developer", "billing", "support", "viewer"}
            if not re.fullmatch(r"[a-z0-9._%+-]+@gmail\.com", email): raise ValueError("Only verified Gmail team addresses are supported.")
            if role not in allowed: raise ValueError("Unsupported team role.")
            if email == user["email"].lower(): raise ValueError("You cannot invite your own account.")
            with DB_LOCK, _db() as con:
                existing = con.execute("SELECT u.id FROM memberships m JOIN users u ON u.id=m.user_id WHERE m.tenant_id=? AND lower(u.email)=?", (user["tenant_id"],email)).fetchone()
                pending = con.execute("SELECT COUNT(*) AS n FROM tenant_invites WHERE tenant_id=? AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at>?", (user["tenant_id"],_now())).fetchone()["n"]
            if existing: raise ValueError("This Gmail account is already a team member.")
            if pending >= 25: raise ValueError("This workspace already has 25 pending invitations.")
            token = secrets.token_urlsafe(36)
            invite_id = str(uuid.uuid4())
            now = _now()
            with DB_LOCK, _db() as con:
                con.execute("INSERT INTO tenant_invites(id,tenant_id,email,role,token_hash,created_by,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?)", (invite_id,user["tenant_id"],email,role,_hash(token),user["id"],now,now+7*86400))
            _audit(user["id"], user["tenant_id"], "team.invite.create", "success", "invitation", invite_id)
            # The invitation code is shown once for the owner to share securely.
            return _json({"ok": True, "invitation_id": invite_id, "email": email, "role": role, "invite_code": token, "expires_at": now+7*86400, "delivery": "manual_secure_sharing_required"}, 201)
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/team/accept", methods=["POST"])
    async def platform_team_accept(request: Request):
        user, error = _require_user(request)
        if error: return error
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            token = str(body.get("invite_code", "")).strip()
            if len(token) < 32 or len(token) > 160: raise ValueError("Invitation code is invalid.")
            with DB_LOCK, _db() as con:
                con.execute("BEGIN IMMEDIATE")
                invite = con.execute("SELECT * FROM tenant_invites WHERE token_hash=?", (_hash(token),)).fetchone()
                if not invite or invite["revoked_at"] is not None or invite["accepted_at"] is not None or invite["expires_at"] <= _now():
                    con.rollback()
                    return _json({"error": "invitation_invalid_expired_or_used"}, 400)
                if not hmac.compare_digest(invite["email"].lower(), user["email"].lower()):
                    con.rollback()
                    _security_event("team.invite.accept", "blocked", "Invitation email did not match authenticated Gmail.", user["id"], user["tenant_id"])
                    return _json({"error": "invitation_email_mismatch"}, 403)
                con.execute("INSERT OR IGNORE INTO memberships(tenant_id,user_id,role,created_at) VALUES(?,?,?,?)", (invite["tenant_id"],user["id"],invite["role"],_now()))
                con.execute("UPDATE tenant_invites SET accepted_at=? WHERE id=? AND accepted_at IS NULL", (_now(),invite["id"]))
                con.execute("UPDATE sessions SET tenant_id=? WHERE token_hash=?", (invite["tenant_id"],user["token_hash"]))
                con.execute("INSERT INTO user_tenant_preferences(user_id,tenant_id,updated_at) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET tenant_id=excluded.tenant_id,updated_at=excluded.updated_at", (user["id"],invite["tenant_id"],_now()))
                _append_audit_row(con, user["id"], invite["tenant_id"], "team.invite.accept", "success", "invitation", invite["id"], _now())
                con.commit()
            return _json({"ok": True, "workspace_switched": True, "role": invite["role"]})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/team/invitations/revoke", methods=["POST"])
    async def platform_team_revoke(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_team_manager(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            invite_id = str(body.get("id", ""))
            with DB_LOCK, _db() as con:
                cur = con.execute("UPDATE tenant_invites SET revoked_at=? WHERE id=? AND tenant_id=? AND accepted_at IS NULL AND revoked_at IS NULL", (_now(),invite_id,user["tenant_id"]))
            _audit(user["id"], user["tenant_id"], "team.invite.revoke", "success" if cur.rowcount else "not_found", "invitation", invite_id)
            return _json({"ok": bool(cur.rowcount)})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/team/membership-role", methods=["POST"])
    async def platform_team_role(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_team_manager(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            member_id = str(body.get("user_id", ""))
            role = body.get("role")
            if role not in {"admin", "developer", "billing", "support", "viewer"}: raise ValueError("Unsupported team role.")
            with DB_LOCK, _db() as con:
                row = con.execute("SELECT role FROM memberships WHERE tenant_id=? AND user_id=?", (user["tenant_id"],member_id)).fetchone()
                if not row: return _json({"error": "member_not_found"}, 404)
                if row["role"] == "owner" or member_id == user["id"]: return _json({"error": "owner_membership_cannot_be_changed_here"}, 403)
                con.execute("UPDATE memberships SET role=? WHERE tenant_id=? AND user_id=?", (role,user["tenant_id"],member_id))
                con.execute("UPDATE sessions SET revoked_at=? WHERE tenant_id=? AND user_id=? AND revoked_at IS NULL", (_now(),user["tenant_id"],member_id))
            _audit(user["id"], user["tenant_id"], "team.membership.role_change", "success", "user", member_id)
            return _json({"ok": True, "role": role, "reauthentication_required": True})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/team/membership-remove", methods=["POST"])
    async def platform_team_remove(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_team_manager(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            member_id = str(body.get("user_id", ""))
            if member_id == user["id"]: return _json({"error": "owner_cannot_remove_self"}, 403)
            with DB_LOCK, _db() as con:
                row = con.execute("SELECT role FROM memberships WHERE tenant_id=? AND user_id=?", (user["tenant_id"],member_id)).fetchone()
                if not row: return _json({"error": "member_not_found"}, 404)
                if row["role"] == "owner": return _json({"error": "owner_membership_cannot_be_removed"}, 403)
                con.execute("DELETE FROM memberships WHERE tenant_id=? AND user_id=?", (user["tenant_id"],member_id))
                con.execute("UPDATE sessions SET revoked_at=? WHERE tenant_id=? AND user_id=? AND revoked_at IS NULL", (_now(),user["tenant_id"],member_id))
                con.execute("UPDATE api_keys SET revoked_at=? WHERE tenant_id=? AND user_id=? AND revoked_at IS NULL", (_now(),user["tenant_id"],member_id))
            _audit(user["id"], user["tenant_id"], "team.membership.remove", "success", "user", member_id)
            return _json({"ok": True})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/admin/customer-status", methods=["POST"])
    async def platform_admin_customer_status(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            customer_id = str(body.get("customer_id", ""))
            status = body.get("status")
            if status not in {"active", "suspended"}: raise ValueError("Status must be active or suspended.")
            with DB_LOCK, _db() as con:
                target = con.execute("SELECT role,status FROM users WHERE id=?", (customer_id,)).fetchone()
                if not target: return _json({"error": "customer_not_found"}, 404)
                if target["role"] != "customer" or customer_id == user["id"]: return _json({"error": "only_non_owner_customer_accounts_can_be_changed"}, 403)
                con.execute("UPDATE users SET status=? WHERE id=?", (status,customer_id))
                if status == "suspended":
                    con.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (_now(),customer_id))
                    con.execute("UPDATE api_keys SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (_now(),customer_id))
            _audit(user["id"], user["tenant_id"], "customer.status.change", status, "user", customer_id)
            _security_event("customer.account.status", status, "Owner changed customer account status.", customer_id, user["tenant_id"])
            return _json({"ok": True, "status": status, "reauthentication_required": status == "active"})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/admin/incidents", methods=["GET"])
    async def platform_admin_incidents_get(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT * FROM incidents ORDER BY updated_at DESC LIMIT 100").fetchall()
        return _json({"incidents": [dict(x) for x in rows]})

    @mcp.custom_route("/platform/api/admin/incidents", methods=["POST"])
    async def platform_admin_incidents_post(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            title = str(body.get("title", "")).strip()[:120]
            summary = str(body.get("summary", "")).strip()[:1000]
            severity = body.get("severity", "minor")
            if len(title) < 4 or len(summary) < 10 or severity not in {"minor", "major", "critical"}: raise ValueError("Incident fields are invalid.")
            incident_id = str(uuid.uuid4())
            with DB_LOCK, _db() as con:
                con.execute("INSERT INTO incidents(id,title,summary,severity,status,public,created_by,created_at,updated_at) VALUES(?,?,?,?, 'investigating',1,?,?,?)", (incident_id,title,summary,severity,user["id"],_now(),_now()))
            _audit(user["id"], user["tenant_id"], "incident.create", "success", "incident", incident_id)
            return _json({"ok": True, "id": incident_id}, 201)
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/admin/incidents/update", methods=["POST"])
    async def platform_admin_incidents_update(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            incident_id = str(body.get("id", ""))
            status = body.get("status")
            if status not in {"investigating", "identified", "monitoring", "resolved"}: raise ValueError("Invalid incident status.")
            with DB_LOCK, _db() as con:
                cur = con.execute("UPDATE incidents SET status=?,updated_at=? WHERE id=?", (status,_now(),incident_id))
            _audit(user["id"], user["tenant_id"], "incident.update", "success" if cur.rowcount else "not_found", "incident", incident_id)
            return _json({"ok": bool(cur.rowcount)})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/admin/security-events", methods=["GET"])
    async def platform_admin_security_events(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,tenant_id,user_id,event_type,outcome,detail,created_at FROM security_events ORDER BY id DESC LIMIT 200").fetchall()
        return _json({"events": [dict(x) for x in rows]})

    @mcp.custom_route("/platform/api/admin/audit", methods=["GET"])
    async def platform_admin_audit(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,actor_user_id,tenant_id,action,outcome,target_type,target_id,created_at FROM audit_events ORDER BY id DESC LIMIT 300").fetchall()
        return _json({"events": [dict(x) for x in rows]})

    @mcp.custom_route("/platform/api/admin/audit/verify", methods=["GET"])
    async def platform_admin_audit_verify(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        try:
            return _json(_verify_audit_chain())
        except RuntimeError:
            return _json({"valid": False, "error": "audit_integrity_key_unavailable", "tamper_evident": False, "external_immutable_copy": False}, 503)

    @mcp.custom_route("/platform/api/admin/tickets", methods=["GET"])
    async def platform_admin_tickets(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,tenant_id,user_id,subject,status,priority,created_at FROM support_tickets ORDER BY created_at DESC LIMIT 200").fetchall()
        return _json({"tickets": [dict(x) for x in rows]})

    @mcp.custom_route("/platform/api/admin/tickets/update", methods=["POST"])
    async def platform_admin_ticket_update(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            ticket_id = str(body.get("ticket_id", ""))
            status = body.get("status")
            priority = body.get("priority")
            if status not in {"open", "in_progress", "waiting_customer", "resolved"}: raise ValueError("Unsupported ticket status.")
            if priority not in {None, "normal", "high", "urgent"}: raise ValueError("Unsupported ticket priority.")
            with DB_LOCK, _db() as con:
                if priority is None:
                    cur = con.execute("UPDATE support_tickets SET status=? WHERE id=?", (status, ticket_id))
                else:
                    cur = con.execute("UPDATE support_tickets SET status=?,priority=? WHERE id=?", (status, priority, ticket_id))
            _audit(user["id"], user["tenant_id"], "support.ticket.update", status if cur.rowcount else "not_found", "ticket", ticket_id)
            return _json({"ok": bool(cur.rowcount), "status": status if cur.rowcount else None})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/admin/privacy", methods=["GET"])
    async def platform_admin_privacy(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        with DB_LOCK, _db() as con:
            rows = con.execute("SELECT id,user_id,request_type,status,created_at FROM privacy_requests ORDER BY created_at DESC LIMIT 200").fetchall()
        return _json({"requests": [dict(x) for x in rows]})

    @mcp.custom_route("/platform/api/admin/privacy/update", methods=["POST"])
    async def platform_admin_privacy_update(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        try:
            body = await _body(request)
            request_id = str(body.get("request_id", ""))
            status = body.get("status")
            if status not in {"reviewing", "denied", "completed"}: raise ValueError("Unsupported privacy request status.")
            with DB_LOCK, _db() as con:
                row = con.execute("SELECT request_type FROM privacy_requests WHERE id=?", (request_id,)).fetchone()
                if not row: return _json({"error": "privacy_request_not_found"}, 404)
                if row["request_type"] == "deletion" and status == "completed":
                    return _json({"error": "manual_deletion_workflow_required", "message": "Do not mark a deletion complete until the approved retention/deletion procedure has actually been performed."}, 409)
                cur = con.execute("UPDATE privacy_requests SET status=?,completed_at=? WHERE id=? AND status IN ('pending','reviewing')", (status, _now() if status in {"denied", "completed"} else None, request_id))
            _audit(user["id"], user["tenant_id"], "privacy.request.update", status if cur.rowcount else "not_found", "privacy_request", request_id)
            return _json({"ok": bool(cur.rowcount), "status": status if cur.rowcount else None})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _json({"error": str(exc)}, 400)

    @mcp.custom_route("/platform/api/admin/metrics", methods=["GET"])
    async def platform_admin_metrics(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        return _json({"compute": adapter_status(), "network_isolation": {"configured": False, "reason": "Requires isolated provider networks and firewall policy."}, "build_isolation": {"configured": False, "reason": "No isolated remote runner is configured."}, "cost_protection": {"enforcement": "no_paid_workloads_accepted", "metering": "platform records only; provider metering unavailable"}, "disaster_recovery": {"encrypted_local_export": bool(_data_key()), "offsite_storage": False, "restore_drill": "not_run"}, "high_availability": {"mode": "single_instance", "external_database": False, "failover": False}, "edge_security": {"cloudflare_tunnel": "configured_outside_application", "waf": "manual_provider_configuration_required", "ddos": "provider_edge_protection_required"}})

    @mcp.custom_route("/platform/api/admin/dr-backup", methods=["POST"])
    async def platform_admin_dr_backup(request: Request):
        user, error = _require_user(request)
        if error: return error
        deny = _require_owner(user)
        if deny: return deny
        if not _require_csrf(request, user): return _json({"error": "csrf_or_origin_check_failed"}, 403)
        key = _data_key()
        if not key: return _json({"error": "backup_encryption_key_not_configured"}, 503)
        # Local encrypted SQLite export. Off-site upload is intentionally not
        # attempted until an adult-managed, approved object-storage account is configured.
        con = _db()
        target = None
        try:
            import tempfile
            fd, temp_name = tempfile.mkstemp(prefix="zevix-platform-", suffix=".sqlite3")
            os.close(fd)
            target = Path(temp_name)
            os.chmod(target, 0o600)
            backup = sqlite3.connect(target)
            con.backup(backup)
            backup.close()
            raw = target.read_bytes()
        finally:
            con.close()
            try:
                if target is not None and not target.is_symlink(): target.unlink(missing_ok=True)
            except Exception:
                pass
        nonce = secrets.token_bytes(12)
        encrypted = b"ZVDR1" + nonce + AESGCM(key).encrypt(nonce, raw, b"zevix-platform-backup-v1")
        _audit(user["id"], user["tenant_id"], "dr.encrypted_export", "success", "backup", "sqlite-platform")
        return Response(encrypted, media_type="application/octet-stream", headers={"Content-Disposition": 'attachment; filename="zevix-platform-backup.zvdr"', "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @mcp.custom_route("/platform/api/status", methods=["GET"])
    async def platform_status(_request: Request):
        return _json({"status": "operational_with_features_disabled", "components": {"control_plane": "single_instance", "customer_login": "google_oidc_config_required", "compute": "unconfigured", "build_runner": "unconfigured", "payments": "manual_review_only", "offsite_backup": "unconfigured", "ha": "not_enabled"}, "incidents": _public_incidents()})

    @mcp.custom_route("/status", methods=["GET"])
    async def public_status(_request: Request):
        return _json({"service": "ZEVIX", "status": "operational_with_features_disabled", "incidents": _public_incidents()})


_init_db()
