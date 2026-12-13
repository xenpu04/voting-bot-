#!/usr/bin/env python3
"""Single-admin OAuth 2.1 authorization layer for ZEVIX VPS MANAGER.

This is a deliberately small, single-user authorization server. It supports
ChatGPT CIMD + private_key_jwt, authorization-code flow with PKCE S256, rotating
refresh tokens, short-lived resource-bound JWT access tokens, and MCP tool
security metadata/challenges. It is not a general-purpose identity provider.
"""
from __future__ import annotations

import base64
import hashlib
import html
import ipaddress
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

STATE_DIR = Path(os.environ.get("ZEVIX_STATE_DIR", "/root/.zevix-vps-manager"))
LOGIN_SECRET_FILE = STATE_DIR / "oauth-login-secret"
SIGNING_KEY_FILE = STATE_DIR / "oauth-signing-key.pem"
REFRESH_STORE_FILE = STATE_DIR / "oauth-refresh-tokens.json"
OAUTH_SCOPE = "mcp:tools"
TOKEN_TTL = 900
REFRESH_TTL = 30 * 24 * 60 * 60
AUTH_CODE_TTL = 180
AUTH_REQUEST_TTL = 600
MAX_FORM_BYTES = 64 * 1024
MAX_JSON_BYTES = 1024 * 1024
MAX_PENDING_AUTHORIZATIONS = 100
MAX_AUTHORIZATION_CODES = 512
MAX_REFRESH_TOKENS = 256
MAX_ASSERTION_JTIS = 4096
MAX_REFRESH_STORE_BYTES = 1024 * 1024
CHATGPT_JWKS_URL = "https://chatgpt.com/oauth/jwks.json"
CHATGPT_STABLE_CLIENT_ID = "https://chatgpt.com/oauth/client.json"
CHATGPT_STABLE_REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"


def _origin(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise RuntimeError("ZEVIX_PUBLIC_BASE_URL must be the public HTTPS tunnel origin.")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise RuntimeError("ZEVIX_PUBLIC_BASE_URL must contain only scheme and host.")
    return f"https://{parsed.netloc}"


ISSUER = _origin(os.environ.get("ZEVIX_PUBLIC_BASE_URL", ""))
RESOURCE = ISSUER
AUTHORIZATION_ENDPOINT = ISSUER + "/oauth/authorize"
TOKEN_ENDPOINT = ISSUER + "/oauth/token"
JWKS_ENDPOINT = ISSUER + "/oauth/jwks"
PROTECTED_RESOURCE_METADATA = ISSUER + "/.well-known/oauth-protected-resource"


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_int(value: int) -> str:
    return _b64u(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def _secure_file(path: Path, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    if path.is_symlink():
        raise RuntimeError(f"Refusing symlink for OAuth state file: {path}")
    if path.exists():
        st = path.stat()
        if st.st_uid != os.geteuid() or not path.is_file() or (st.st_mode & 0o077):
            raise RuntimeError(f"OAuth state file must be owned by the service user, be a regular file, and use mode 0600: {path}")


def _load_or_create_signing_key():
    _secure_file(SIGNING_KEY_FILE)
    if not SIGNING_KEY_FILE.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        fd = os.open(SIGNING_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(pem)
            stream.flush()
            os.fsync(stream.fileno())
    key = serialization.load_pem_private_key(SIGNING_KEY_FILE.read_bytes(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise RuntimeError("OAuth signing key is not an RSA key of at least 2048 bits.")
    pub = key.public_key().public_numbers()
    pub_pem = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    kid = hashlib.sha256(pub_pem).hexdigest()[:24]
    jwk = {
        "kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid,
        "n": _b64u_int(pub.n), "e": _b64u_int(pub.e),
    }
    return key, key.public_key(), kid, jwk


SIGNING_KEY, VERIFY_KEY, KEY_ID, PUBLIC_JWK = _load_or_create_signing_key()


class OAuthState:
    def __init__(self):
        self.lock = threading.RLock()
        self.pending: dict[str, dict] = {}
        self.codes: dict[str, dict] = {}
        self.assertion_jtis: dict[str, float] = {}
        self.login_failures: dict[str, list[float]] = {}

    def cleanup(self):
        now = time.time()
        with self.lock:
            for store in (self.pending, self.codes, self.assertion_jtis):
                for key, record in list(store.items()):
                    expiry = record.get("expires_at", 0) if isinstance(record, dict) else record
                    if expiry < now:
                        store.pop(key, None)
            for ip, failures in list(self.login_failures.items()):
                fresh = [t for t in failures if now - t < 900]
                if fresh:
                    self.login_failures[ip] = fresh
                else:
                    self.login_failures.pop(ip, None)


STATE = OAuthState()


def _read_login_secret() -> str:
    _secure_file(LOGIN_SECRET_FILE)
    value = LOGIN_SECRET_FILE.read_text(encoding="utf-8").strip()
    if len(value) < 40:
        raise RuntimeError("OAuth login secret is missing or too short. Re-run the installer.")
    return value


def _refresh_records() -> dict:
    _secure_file(REFRESH_STORE_FILE)
    if not REFRESH_STORE_FILE.exists():
        return {}
    if REFRESH_STORE_FILE.stat().st_size > MAX_REFRESH_STORE_BYTES:
        raise RuntimeError("OAuth refresh-token store exceeds the configured size limit.")
    try:
        data = json.loads(REFRESH_STORE_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or len(data) > MAX_REFRESH_TOKENS:
            raise RuntimeError("OAuth refresh-token store has an invalid structure or excessive records.")
        for token_hash, record in data.items():
            if (not re.fullmatch(r"[a-f0-9]{64}", str(token_hash)) or not isinstance(record, dict)
                    or not isinstance(record.get("client_id"), str) or not _CLIENT_ID_RE.fullmatch(record["client_id"])
                    or record.get("resource") != RESOURCE or record.get("scope") != OAUTH_SCOPE
                    or not isinstance(record.get("expires_at"), int)):
                raise RuntimeError("OAuth refresh-token store record failed validation.")
        return data
    except (OSError, json.JSONDecodeError):
        raise RuntimeError("OAuth refresh-token store is unreadable; refusing to issue tokens.")


def _write_refresh_records(data: dict) -> None:
    if not isinstance(data, dict) or len(data) > MAX_REFRESH_TOKENS:
        raise RuntimeError("OAuth refresh-token store record limit exceeded.")
    _secure_file(REFRESH_STORE_FILE)
    tmp = REFRESH_STORE_FILE.with_name("oauth-refresh-tokens.json.tmp")
    if tmp.exists() or tmp.is_symlink():
        if tmp.is_symlink() or not tmp.is_file() or tmp.stat().st_uid != os.geteuid():
            raise RuntimeError("Unsafe temporary OAuth state file exists.")
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, REFRESH_STORE_FILE)
        REFRESH_STORE_FILE.chmod(0o600)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _issue_access_token(client_id: str, scope: str) -> tuple[str, int]:
    now = int(time.time())
    claims = {
        "iss": ISSUER, "sub": "zevix-admin", "aud": RESOURCE,
        "iat": now, "nbf": now - 2, "exp": now + TOKEN_TTL,
        "jti": secrets.token_urlsafe(18), "client_id": client_id,
        "scope": scope, "resource": RESOURCE,
    }
    token = jwt.encode(claims, SIGNING_KEY, algorithm="RS256", headers={"kid": KEY_ID, "typ": "JWT"})
    return token, TOKEN_TTL


def verify_access_token(token: str) -> dict | None:
    try:
        claims = jwt.decode(
            token, VERIFY_KEY, algorithms=["RS256"], issuer=ISSUER, audience=RESOURCE,
            options={"require": ["iss", "sub", "aud", "exp", "iat", "jti", "scope", "resource"]},
            leeway=10,
        )
        if claims.get("sub") != "zevix-admin" or claims.get("resource") != RESOURCE:
            return None
        if OAUTH_SCOPE not in str(claims.get("scope", "")).split():
            return None
        return claims
    except (jwt.PyJWTError, TypeError, ValueError):
        return None


def _metadata() -> dict:
    return {
        "issuer": ISSUER,
        "authorization_endpoint": AUTHORIZATION_ENDPOINT,
        "token_endpoint": TOKEN_ENDPOINT,
        "jwks_uri": JWKS_ENDPOINT,
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "token_endpoint_auth_methods_supported": ["private_key_jwt"],
        "token_endpoint_auth_signing_alg_values_supported": ["RS256"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": [OAUTH_SCOPE],
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }


def _resource_metadata() -> dict:
    return {
        "resource": RESOURCE,
        "authorization_servers": [ISSUER],
        "scopes_supported": [OAUTH_SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_documentation": ISSUER + "/dashboard",
    }


_CLIENT_ID_RE = re.compile(r"^https://chatgpt\.com/oauth/(?:client\.json|[A-Za-z0-9_-]{1,128}/client\.json)$")
_CALLBACK_RE = re.compile(r"^https://chatgpt\.com/connector/oauth/([A-Za-z0-9_-]{1,128})$")


async def _fetch_chatgpt_client(client_id: str) -> dict:
    if not _CLIENT_ID_RE.fullmatch(client_id):
        raise ValueError("Only the official ChatGPT CIMD client is accepted.")
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=False, headers={"Accept": "application/json"}) as client:
        response = await client.get(client_id)
    if response.status_code != 200 or len(response.content) > 65536:
        raise ValueError("Unable to retrieve ChatGPT client metadata safely.")
    data = response.json()
    if not isinstance(data, dict) or data.get("client_id") != client_id:
        raise ValueError("ChatGPT client metadata identity does not match the client_id.")
    redirects = data.get("redirect_uris", [])
    if not isinstance(redirects, list):
        raise ValueError("ChatGPT redirect URI metadata is invalid.")
    allowed = {CHATGPT_STABLE_REDIRECT}
    callback_match = re.match(r"^https://chatgpt\.com/oauth/([A-Za-z0-9_-]{1,128})/client\.json$", client_id)
    if callback_match:
        allowed.add("https://chatgpt.com/connector/oauth/" + callback_match.group(1))
    if not redirects or any(uri not in allowed for uri in redirects):
        raise ValueError("ChatGPT metadata contains an unapproved redirect URI.")
    methods = data.get("token_endpoint_auth_methods_supported", [])
    if not isinstance(methods, list) or "private_key_jwt" not in methods:
        raise ValueError("ChatGPT client metadata does not advertise private_key_jwt.")
    if data.get("token_endpoint_auth_method") not in (None, "private_key_jwt"):
        raise ValueError("Unsupported ChatGPT token endpoint authentication method.")
    if data.get("token_endpoint_auth_signing_alg") not in (None, "RS256"):
        raise ValueError("Unsupported ChatGPT client assertion signing algorithm.")
    if data.get("jwks_uri") != CHATGPT_JWKS_URL:
        raise ValueError("ChatGPT JWKS URI is not the official endpoint.")
    grant_types = data.get("grant_types", [])
    response_types = data.get("response_types", [])
    if not {"authorization_code", "refresh_token"}.issubset(set(grant_types)) or "code" not in response_types:
        raise ValueError("ChatGPT client metadata does not advertise the required OAuth grants.")
    data["_zevix_valid_redirects"] = redirects
    return data


async def _verify_client_assertion(client_id: str, assertion: str) -> None:
    if not assertion or len(assertion) > 20000:
        raise ValueError("Missing or oversized client assertion.")
    header = jwt.get_unverified_header(assertion)
    if header.get("alg") != "RS256" or not header.get("kid"):
        raise ValueError("Unsupported client assertion header.")
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=False, headers={"Accept": "application/json"}) as client:
        response = await client.get(CHATGPT_JWKS_URL)
    if response.status_code != 200 or len(response.content) > 262144:
        raise ValueError("Unable to retrieve official ChatGPT signing keys.")
    jwks = response.json()
    keys = jwks.get("keys", []) if isinstance(jwks, dict) else []
    jwk = next((item for item in keys if item.get("kid") == header["kid"] and item.get("kty") == "RSA" and item.get("use", "sig") == "sig"), None)
    if not jwk:
        raise ValueError("Client assertion signing key was not found in ChatGPT JWKS.")
    public_key = jwt.PyJWK.from_dict(jwk, algorithm="RS256").key
    # RFC 7523 requires exp but does not require iat. Accept clients that omit
    # iat, while bounding exp and validating iat whenever it is present.
    claims = jwt.decode(
        assertion, public_key, algorithms=["RS256"], audience=TOKEN_ENDPOINT,
        options={"require": ["iss", "sub", "aud", "exp", "jti"]}, leeway=30,
    )
    now = int(time.time())
    if claims.get("iss") != client_id or claims.get("sub") != client_id:
        raise ValueError("Client assertion identity does not match the CIMD client.")
    if int(claims["exp"]) - now > 300:
        raise ValueError("Client assertion lifetime is outside the allowed window.")
    if claims.get("iat") is not None:
        issued_at = int(claims["iat"])
        if issued_at > now + 30 or now - issued_at > 300:
            raise ValueError("Client assertion issued-at time is outside the allowed window.")
    jti = str(claims["jti"])
    with STATE.lock:
        STATE.cleanup()
        if jti in STATE.assertion_jtis:
            raise ValueError("Client assertion replay was rejected.")
        if len(STATE.assertion_jtis) >= MAX_ASSERTION_JTIS:
            raise ValueError("Too many recent client assertions; retry after a short delay.")
        STATE.assertion_jtis[jti] = now + 600


def _oauth_error(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def _redirect_error(redirect_uri: str, state: str, error: str, description: str) -> RedirectResponse:
    query = {"error": error, "error_description": description[:200], "iss": ISSUER}
    if state:
        query["state"] = state[:512]
    return RedirectResponse(redirect_uri + ("&" if "?" in redirect_uri else "?") + urlencode(query), status_code=302, headers={"Cache-Control": "no-store"})


async def _read_limited_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_FORM_BYTES:
            raise ValueError("Request body too large.")
    return bytes(body)


def _parse_form(raw: bytes) -> dict[str, str]:
    if len(raw) > MAX_FORM_BYTES:
        raise ValueError("Request body too large.")
    parsed = parse_qs(raw.decode("utf-8", "strict"), keep_blank_values=True, max_num_fields=32)
    return {key: values[-1] for key, values in parsed.items() if values}


def register_oauth_routes(mcp) -> None:
    @mcp.custom_route("/.well-known/oauth-protected-resource", methods=["GET"])
    async def protected_resource(_request):
        return JSONResponse(_resource_metadata(), headers={"Cache-Control": "public, max-age=300"})

    @mcp.custom_route("/.well-known/oauth-protected-resource/mcp", methods=["GET"])
    async def protected_resource_mcp(_request):
        return JSONResponse(_resource_metadata(), headers={"Cache-Control": "public, max-age=300"})

    @mcp.custom_route("/.well-known/oauth-authorization-server", methods=["GET"])
    async def authorization_server_metadata(_request):
        return JSONResponse(_metadata(), headers={"Cache-Control": "public, max-age=300"})

    @mcp.custom_route("/oauth/jwks", methods=["GET"])
    async def jwks(_request):
        return JSONResponse({"keys": [PUBLIC_JWK]}, headers={"Cache-Control": "public, max-age=300"})

    @mcp.custom_route("/oauth/authorize", methods=["GET"])
    async def authorize(request: Request):
        params = request.query_params
        client_id = params.get("client_id", "")
        redirect_uri = params.get("redirect_uri", "")
        state = params.get("state", "")
        try:
            if params.get("response_type") != "code":
                raise ValueError("Only authorization-code flow is supported.")
            if params.get("resource") != RESOURCE:
                raise ValueError("Requested resource does not match this VPS.")
            if params.get("scope", "") != OAUTH_SCOPE:
                raise ValueError("Requested scope is not supported.")
            if params.get("code_challenge_method") != "S256":
                raise ValueError("PKCE S256 is required.")
            challenge = params.get("code_challenge", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", challenge):
                raise ValueError("Invalid PKCE code challenge.")
            if not re.fullmatch(r"[A-Za-z0-9._~-]{1,512}", state):
                raise ValueError("A valid state parameter is required.")
            client = await _fetch_chatgpt_client(client_id)
            if redirect_uri not in client["_zevix_valid_redirects"]:
                raise ValueError("Redirect URI is not registered for this ChatGPT client.")
        except (ValueError, httpx.HTTPError, json.JSONDecodeError) as exc:
            # Do not redirect to a URI until its ownership has been confirmed by CIMD.
            return HTMLResponse("<h2>ZEVIX OAuth request rejected</h2><p>" + html.escape(str(exc)) + "</p>", status_code=400, headers={"Cache-Control": "no-store"})
        tx = secrets.token_urlsafe(24)
        csrf = secrets.token_urlsafe(24)
        with STATE.lock:
            STATE.cleanup()
            if len(STATE.pending) >= MAX_PENDING_AUTHORIZATIONS:
                return HTMLResponse("Too many pending authorization attempts. Retry shortly.", status_code=429, headers={"Cache-Control": "no-store"})
            STATE.pending[tx] = {
                "client_id": client_id, "redirect_uri": redirect_uri, "state": state,
                "challenge": challenge, "resource": RESOURCE, "scope": OAUTH_SCOPE,
                "csrf": csrf, "expires_at": time.time() + AUTH_REQUEST_TTL,
            }
        form = f'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Authorize ZEVIX</title><style>body{{font:16px system-ui;background:#101827;color:#edf2ff;margin:0;padding:28px}}main{{max-width:480px;margin:8vh auto;background:#1b2940;border:1px solid #344967;border-radius:16px;padding:24px}}input,button{{font:inherit;padding:12px;border-radius:8px;width:100%;box-sizing:border-box;margin:8px 0}}input{{background:#0f1929;color:white;border:1px solid #536987}}button{{background:#8cc5ff;border:0;font-weight:700;cursor:pointer}}.muted{{color:#aebbd0;font-size:14px}}</style></head><body><main><h2>Connect ZEVIX VPS MANAGER</h2><p>This authorizes ChatGPT to use the tools on your VPS. Tool changes remain subject to ZEVIX approval checks.</p><p class="muted">Requested access: {html.escape(OAUTH_SCOPE)}</p><form method="post" action="/oauth/consent"><input type="hidden" name="tx" value="{html.escape(tx)}"><input type="hidden" name="csrf" value="{html.escape(csrf)}"><label>VPS OAuth login secret<input type="password" name="secret" autocomplete="current-password" required></label><button name="decision" value="approve" type="submit">Approve connection</button><button name="decision" value="deny" type="submit" style="background:#4a566a;color:white">Deny</button></form><p class="muted">The secret is checked by this VPS and is not sent to ChatGPT. Do not paste it into the chat.</p></main></body></html>'''
        return HTMLResponse(form, headers={"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"})

    @mcp.custom_route("/oauth/consent", methods=["POST"])
    async def consent(request: Request):
        try:
            form = _parse_form(await _read_limited_body(request))
        except (ValueError, UnicodeDecodeError):
            return HTMLResponse("Invalid or oversized request.", status_code=400)
        tx = form.get("tx", "")
        with STATE.lock:
            STATE.cleanup()
            pending = STATE.pending.get(tx)
            if not pending or not secrets.compare_digest(form.get("csrf", ""), pending.get("csrf", "")):
                return HTMLResponse("Authorization request expired. Start again from ChatGPT.", status_code=400, headers={"Cache-Control": "no-store"})
        redirect_uri, state = pending["redirect_uri"], pending["state"]
        if form.get("decision") != "approve":
            with STATE.lock:
                STATE.pending.pop(tx, None)
            return _redirect_error(redirect_uri, state, "access_denied", "The VPS owner denied access.")
        forwarded_ip = request.headers.get("cf-connecting-ip", "").strip()
        candidate_ip = forwarded_ip or (request.client.host if request.client else "unknown")
        try:
            canonical_ip = str(ipaddress.ip_address(candidate_ip))
        except ValueError:
            canonical_ip = "unknown"
        client_ip = hashlib.sha256(("zevix-oauth-consent|" + canonical_ip).encode("utf-8", "ignore")).hexdigest()
        now = time.time()
        with STATE.lock:
            if len(STATE.login_failures) >= 2048 and client_ip not in STATE.login_failures:
                for key in list(STATE.login_failures)[:256]:
                    STATE.login_failures.pop(key, None)
            failures = [stamp for stamp in STATE.login_failures.get(client_ip, []) if now - stamp < 900]
            if len(failures) >= 5:
                STATE.login_failures[client_ip] = failures
                return HTMLResponse("Too many failed attempts. Try again in 15 minutes.", status_code=429, headers={"Cache-Control": "no-store"})
        try:
            expected_secret = _read_login_secret()
        except Exception:
            return HTMLResponse("OAuth login is not configured. Contact the VPS owner.", status_code=503)
        supplied = form.get("secret", "")
        if not secrets.compare_digest(supplied, expected_secret):
            with STATE.lock:
                failures = [stamp for stamp in STATE.login_failures.get(client_ip, []) if now - stamp < 900]
                failures.append(now)
                STATE.login_failures[client_ip] = failures
            return HTMLResponse("Incorrect login secret. Return to ChatGPT and start connection again.", status_code=401, headers={"Cache-Control": "no-store"})
        with STATE.lock:
            STATE.login_failures.pop(client_ip, None)
            current = STATE.pending.get(tx)
            if current is not pending:
                return HTMLResponse("Authorization request is no longer valid. Start again from ChatGPT.", status_code=400, headers={"Cache-Control": "no-store"})
            STATE.pending.pop(tx, None)
        code = secrets.token_urlsafe(32)
        with STATE.lock:
            STATE.cleanup()
            if len(STATE.codes) >= MAX_AUTHORIZATION_CODES:
                return HTMLResponse("Too many unredeemed authorization codes. Retry shortly.", status_code=429, headers={"Cache-Control": "no-store"})
            STATE.codes[hashlib.sha256(code.encode()).hexdigest()] = {
                "client_id": pending["client_id"], "redirect_uri": redirect_uri,
                "challenge": pending["challenge"], "resource": pending["resource"],
                "scope": pending["scope"], "expires_at": time.time() + AUTH_CODE_TTL,
            }
        query = {"code": code, "state": state, "iss": ISSUER}
        return RedirectResponse(redirect_uri + "?" + urlencode(query), status_code=302, headers={"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer"})

    @mcp.custom_route("/oauth/token", methods=["POST"])
    async def token(request: Request):
        try:
            form = _parse_form(await _read_limited_body(request))
        except (ValueError, UnicodeDecodeError):
            return _oauth_error("invalid_request", "Invalid or oversized token request.", 413)
        client_id = form.get("client_id", "")
        grant_type = form.get("grant_type", "")
        try:
            client = await _fetch_chatgpt_client(client_id)
            if form.get("client_assertion_type") != "urn:ietf:params:oauth:client-assertion-type:jwt-bearer":
                raise ValueError("private_key_jwt client authentication is required.")
            await _verify_client_assertion(client_id, form.get("client_assertion", ""))
        except (ValueError, httpx.HTTPError, json.JSONDecodeError, jwt.PyJWTError) as exc:
            return _oauth_error("invalid_client", str(exc)[:180], 401)

        if grant_type == "authorization_code":
            code = form.get("code", "")
            code_hash = hashlib.sha256(code.encode()).hexdigest()
            with STATE.lock:
                STATE.cleanup()
                record = STATE.codes.pop(code_hash, None)
            if not record or record["client_id"] != client_id:
                return _oauth_error("invalid_grant", "Authorization code is expired, unknown, or already used.")
            if form.get("redirect_uri", "") != record["redirect_uri"] or form.get("resource", "") != record["resource"]:
                return _oauth_error("invalid_grant", "Redirect URI or resource does not match.")
            verifier = form.get("code_verifier", "")
            if not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier):
                return _oauth_error("invalid_grant", "PKCE code verifier is invalid.")
            calculated = _b64u(hashlib.sha256(verifier.encode()).digest())
            if not secrets.compare_digest(calculated, record["challenge"]):
                return _oauth_error("invalid_grant", "PKCE verification failed.")
            refresh = secrets.token_urlsafe(48)
            refresh_hash = hashlib.sha256(refresh.encode()).hexdigest()
            with STATE.lock:
                now = int(time.time())
                store = {key: item for key, item in _refresh_records().items() if int(item.get("expires_at", 0)) > now}
                if len(store) >= MAX_REFRESH_TOKENS:
                    return _oauth_error("temporarily_unavailable", "The server has reached its active connection limit. Revoke an old connection and retry.", 503)
                store[refresh_hash] = {
                    "client_id": client_id, "resource": record["resource"], "scope": record["scope"],
                    "expires_at": now + REFRESH_TTL,
                }
                _write_refresh_records(store)
            access, expires = _issue_access_token(client_id, record["scope"])
            return JSONResponse({"access_token": access, "token_type": "Bearer", "expires_in": expires, "refresh_token": refresh, "scope": record["scope"]}, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

        if grant_type == "refresh_token":
            old_refresh = form.get("refresh_token", "")
            old_hash = hashlib.sha256(old_refresh.encode()).hexdigest()
            with STATE.lock:
                now = int(time.time())
                store = {key: item for key, item in _refresh_records().items() if int(item.get("expires_at", 0)) > now}
                record = store.pop(old_hash, None)
                if not record or int(record.get("expires_at", 0)) <= now or record.get("client_id") != client_id:
                    return _oauth_error("invalid_grant", "Refresh token is expired, unknown, or already used.")
                requested_resource = form.get("resource")
                if requested_resource is not None and requested_resource != record.get("resource"):
                    return _oauth_error("invalid_grant", "Resource does not match.")
                new_refresh = secrets.token_urlsafe(48)
                new_hash = hashlib.sha256(new_refresh.encode()).hexdigest()
                store[new_hash] = record
                _write_refresh_records(store)
            access, expires = _issue_access_token(client_id, record["scope"])
            return JSONResponse({"access_token": access, "token_type": "Bearer", "expires_in": expires, "refresh_token": new_refresh, "scope": record["scope"]}, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
        return _oauth_error("unsupported_grant_type", "Only authorization_code and refresh_token grants are supported.")

    @mcp.custom_route("/oauth/revoke", methods=["POST"])
    async def revoke(request: Request):
        try:
            form = _parse_form(await _read_limited_body(request))
            token_value = form.get("token", "")
            if token_value:
                token_hash = hashlib.sha256(token_value.encode()).hexdigest()
                with STATE.lock:
                    store = _refresh_records()
                    store.pop(token_hash, None)
                    _write_refresh_records(store)
        except (ValueError, UnicodeDecodeError, OSError):
            pass
        return Response(status_code=200, headers={"Cache-Control": "no-store"})


# OpenAI expects tool-level securitySchemes and a runtime mcp/www_authenticate
# challenge before it surfaces an OAuth linking UI.
TOOL_AUTH_META = {"securitySchemes": [{"type": "oauth2", "scopes": [OAUTH_SCOPE]}]}


class OAuthBearerMiddleware:
    """ASGI middleware: public discovery, anonymous MCP initialization/tool listing,
    OAuth-only tool invocation, and legacy-token-only health/dashboard APIs.
    """

    def __init__(self, app):
        self.app = app
        self._rate_lock = threading.RLock()
        self._rate_windows: dict[str, list[float]] = {}

    def _dashboard_rate_limited(self, scope, path: str, method: str) -> bool:
        raw_ip = self._header(scope, b"cf-connecting-ip")
        if not raw_ip:
            client = scope.get("client") or ("unknown", 0)
            raw_ip = str(client[0])[:80]
        try:
            canonical_ip = str(ipaddress.ip_address(raw_ip.strip()))
        except ValueError:
            canonical_ip = "unknown"
        # Keep a transient digest only; raw client addresses are never logged.
        # Use a separate bounded bucket for each route to avoid one noisy
        # read endpoint starving login, payment review or incident operations.
        key = hashlib.sha256((canonical_ip + "|" + path).encode("utf-8", "ignore")).hexdigest()
        now = time.time()
        maximum = 120 if method == "GET" else 30
        with self._rate_lock:
            if len(self._rate_windows) >= 4096 and key not in self._rate_windows:
                # Bound attacker-controlled per-client state even under high-cardinality traffic.
                for _ in range(512):
                    oldest = next(iter(self._rate_windows), None)
                    if oldest is None:
                        break
                    self._rate_windows.pop(oldest, None)
            values = self._rate_windows.setdefault(key, [])
            values[:] = [v for v in values if now - v < 60]
            if len(values) >= maximum:
                return True
            values.append(now)
            return False

    @staticmethod
    def _header(scope, name: bytes) -> str:
        for key, value in scope.get("headers", []):
            if key.lower() == name:
                return value.decode("latin-1")
        return ""

    async def _send_json(self, scope, receive, send, payload: dict, status: int = 200, headers: dict | None = None):
        response = JSONResponse(payload, status_code=status, headers=headers or {"Cache-Control": "no-store"})
        await response(scope, receive, send)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()
        # Only known discovery, authorization, token and JWKS endpoints are public.
        # Unknown future paths under /oauth/ must never become public by prefix.
        public_oauth_routes = {
            ("/.well-known/oauth-protected-resource", "GET"),
            ("/.well-known/oauth-protected-resource/mcp", "GET"),
            ("/.well-known/oauth-authorization-server", "GET"),
            ("/oauth/jwks", "GET"),
            ("/oauth/authorize", "GET"),
            ("/oauth/consent", "POST"),
            ("/oauth/token", "POST"),
            ("/oauth/revoke", "POST"),
        }
        if (path, method) in public_oauth_routes:
            if path in {"/oauth/authorize", "/oauth/consent", "/oauth/token"} and self._dashboard_rate_limited(scope, path, method):
                await self._send_json(scope, receive, send, {"error": "rate_limited", "message": "Too many authentication requests. Try again shortly."}, 429, {"Retry-After": "60", "Cache-Control": "no-store"})
                return
            await self.app(scope, receive, send)
            return
        if path == "/dashboard" and method == "GET":
            if self._dashboard_rate_limited(scope, path, method):
                response = Response("Too many requests. Please retry shortly.", status_code=429, headers={"Retry-After": "60", "Cache-Control": "no-store"})
                await response(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return
        if path == "/github/webhook" and method == "POST":
            await self.app(scope, receive, send)
            return
        # Platform endpoints implement their own Google-OIDC session, CSRF,
        # role and tenant authorization. Keep this outer MCP gate limited to
        # an explicit route/method inventory; unknown platform paths stay 404.
        platform_methods = {
            ("/platform", "GET"),
            ("/platform/auth/google", "GET"),
            ("/platform/auth/callback", "GET"),
            ("/platform/api/session", "GET"),
            ("/platform/api/me", "GET"),
            ("/platform/api/logout", "POST"),
            ("/platform/api/plans", "GET"),
            ("/platform/api/dashboard", "GET"),
            ("/platform/api/notifications", "GET"),
            ("/platform/api/notifications/read", "POST"),
            ("/platform/api/resources", "GET"),
            ("/platform/api/support", "GET"),
            ("/platform/api/support", "POST"),
            ("/platform/api/abuse-report", "POST"),
            ("/platform/api/payment-notices", "GET"),
            ("/platform/api/payment-notices", "POST"),
            ("/platform/api/privacy", "GET"),
            ("/platform/api/privacy", "POST"),
            ("/platform/api/privacy/export", "GET"),
            ("/platform/api/api-keys", "GET"),
            ("/platform/api/api-keys", "POST"),
            ("/platform/api/api-keys/revoke", "POST"),
            ("/platform/api/team", "GET"),
            ("/platform/api/team/invitations", "POST"),
            ("/platform/api/team/accept", "POST"),
            ("/platform/api/team/invitations/revoke", "POST"),
            ("/platform/api/team/membership-role", "POST"),
            ("/platform/api/team/membership-remove", "POST"),
            ("/platform/api/admin/customer-status", "POST"),
            ("/platform/api/admin/overview", "GET"),
            ("/platform/api/admin/customers", "GET"),
            ("/platform/api/admin/notifications", "GET"),
            ("/platform/api/admin/announcements", "POST"),
            ("/platform/api/admin/payment-review", "POST"),
            ("/platform/api/admin/incidents", "GET"),
            ("/platform/api/admin/incidents", "POST"),
            ("/platform/api/admin/incidents/update", "POST"),
            ("/platform/api/admin/security-events", "GET"),
            ("/platform/api/admin/audit", "GET"),
            ("/platform/api/admin/audit/verify", "GET"),
            ("/platform/api/admin/tickets", "GET"),
            ("/platform/api/admin/tickets/update", "POST"),
            ("/platform/api/admin/privacy", "GET"),
            ("/platform/api/admin/privacy/update", "POST"),
            ("/platform/api/admin/abuse-reports/update", "POST"),
            ("/platform/api/admin/metrics", "GET"),
            ("/platform/api/admin/dr-backup", "POST"),
            ("/platform/api/admin/abuse-reports", "GET"),
            ("/platform/api/status", "GET"),
            ("/platform/v1/whoami", "GET"),
            ("/platform/v1/projects", "GET"),
            ("/platform/v1/usage", "GET"),
            ("/status", "GET"),
        }
        if (path, method) in platform_methods:
            if path not in {"/platform", "/platform/auth/google", "/platform/auth/callback", "/status", "/platform/api/plans", "/platform/api/status", "/platform/api/session"} and self._dashboard_rate_limited(scope, path, method):
                await self._send_json(scope, receive, send, {"error": "rate_limited"}, 429, {"Retry-After": "60", "Cache-Control": "no-store"})
                return
            await self.app(scope, receive, send)
            return
        auth_header = self._header(scope, b"authorization")
        scheme, _, supplied = auth_header.partition(" ")

        if path == "/mcp":
            claims = verify_access_token(supplied.strip()) if scheme.lower() == "bearer" and supplied else None
            if claims:
                await self.app(scope, receive, send)
                return
            if method != "POST":
                challenge = f'Bearer resource_metadata="{PROTECTED_RESOURCE_METADATA}", error="invalid_token", error_description="Sign in to connect ZEVIX VPS MANAGER"'
                await self._send_json(scope, receive, send, {"error": "unauthorized"}, 401, {"WWW-Authenticate": challenge, "Cache-Control": "no-store"})
                return

            # Buffer the small JSON-RPC envelope so initialize/tools/list remain public,
            # while tool calls receive an MCP-native OAuth challenge.
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body.extend(message.get("body", b""))
                if len(body) > MAX_JSON_BYTES:
                    await self._send_json(scope, receive, send, {"error": "request_too_large"}, 413)
                    return
                if not message.get("more_body", False):
                    break
            try:
                payload = json.loads(body.decode("utf-8"))
                method_name = payload.get("method", "") if isinstance(payload, dict) else ""
                request_id = payload.get("id") if isinstance(payload, dict) else None
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload, method_name, request_id = None, "", None

            if method_name in {"initialize", "notifications/initialized", "ping", "tools/list"}:
                replayed = False
                async def replay_receive():
                    nonlocal replayed
                    if not replayed:
                        replayed = True
                        return {"type": "http.request", "body": bytes(body), "more_body": False}
                    return await receive()
                await self.app(scope, replay_receive, send)
                return

            if method_name == "tools/call" and request_id is not None:
                reason = "The OAuth access token is missing, invalid, or expired."
                auth_challenge = f'Bearer resource_metadata="{PROTECTED_RESOURCE_METADATA}", error="insufficient_scope", error_description="Sign in to connect ZEVIX VPS MANAGER"'
                result = {
                    "jsonrpc": "2.0", "id": request_id,
                    "result": {
                        "content": [{"type": "text", "text": reason}],
                        "isError": True,
                        "_meta": {"mcp/www_authenticate": [auth_challenge]},
                    },
                }
                await self._send_json(scope, receive, send, result, 200)
                return

            challenge = f'Bearer resource_metadata="{PROTECTED_RESOURCE_METADATA}", error="invalid_token", error_description="Sign in to connect ZEVIX VPS MANAGER"'
            await self._send_json(scope, receive, send, {"error": "unauthorized"}, 401, {"WWW-Authenticate": challenge, "Cache-Control": "no-store"})
            return

        # Legacy bearer key is restricted to the authenticated admin dashboard
        # API and health diagnostics. Customer-facing routes do not use this key.
        dashboard_api_methods = {
            "/health": {"GET"},
            "/dashboard/data": {"GET"},
            "/dashboard/terminal": {"POST"},
            "/dashboard/files": {"GET"},
            "/dashboard/file": {"GET"},
            "/dashboard/file/approve": {"POST"},
            "/dashboard/file/save": {"POST"},
            "/dashboard/audit": {"GET"},
            "/dashboard/logs": {"GET"},
        }
        if path in dashboard_api_methods and method in dashboard_api_methods[path]:
            if self._dashboard_rate_limited(scope, path, method):
                await self._send_json(scope, receive, send, {"error": "rate_limited", "message": "Too many owner-console requests. Try again shortly."}, 429, {"Retry-After": "60", "Cache-Control": "no-store"})
                return
            valid = scheme.lower() == "bearer" and bool(supplied.strip()) and secrets.compare_digest(supplied.strip(), os.environ.get("ZEVIX_API_TOKEN", "") or _load_legacy_token())
            if not valid:
                await self._send_json(scope, receive, send, {"error": "unauthorized"}, 401, {"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
                return
            await self.app(scope, receive, send)
            return

        challenge = f'Bearer resource_metadata="{PROTECTED_RESOURCE_METADATA}"'
        await self._send_json(scope, receive, send, {"error": "not_found"}, 404, {"WWW-Authenticate": challenge, "Cache-Control": "no-store"})


def _load_legacy_token() -> str:
    token_file = STATE_DIR / "api-token"
    if token_file.is_symlink() or not token_file.is_file() or token_file.stat().st_uid != 0 or (token_file.stat().st_mode & 0o077):
        return ""
    try:
        return token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
