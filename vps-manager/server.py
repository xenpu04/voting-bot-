#!/usr/bin/env python3
"""ZEVIX VPS MANAGER: authenticated MCP bridge for a user-owned Ubuntu container.

The bridge intentionally runs locally and is expected to be exposed through an
outbound HTTPS tunnel. Mutating commands and file writes require explicit,
short-lived, one-use approvals.
"""
from __future__ import annotations

import hashlib
import difflib
import asyncio
import http.client
import io
import json
import tarfile
import threading
import hmac
import ipaddress
import os
import platform
import re
import secrets
import shlex
import shutil
import socket
import stat
import ssl
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit, urljoin

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse, HTMLResponse
from oauth_auth import OAuthBearerMiddleware, TOOL_AUTH_META, register_oauth_routes
from platform_api import register_platform_routes

SAFE_SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
os.environ["PATH"] = SAFE_SYSTEM_PATH
APP_DIR = Path(os.environ.get("ZEVIX_HOME", "/opt/zevix-vps-manager"))
STATE_DIR = Path(os.environ.get("ZEVIX_STATE_DIR", "/root/.zevix-vps-manager"))
TOKEN_FILE = STATE_DIR / "api-token"
APPROVAL_TTL_SECONDS = 300
COMMAND_TIMEOUT_SECONDS = 120
MAX_OUTPUT_CHARS = 18_000
MAX_FILE_BYTES = 512 * 1024
MAX_DIRECTORY_ENTRIES = 300

WRITE_ROOTS = [
    Path("/srv/zevix"),
    Path("/var/www"),
    Path("/etc/nginx/sites-available"),
    Path("/etc/nginx/conf.d"),
    Path("/opt/zevix"),
]
READ_ROOTS = WRITE_ROOTS + [Path("/etc/nginx"), Path("/var/log/nginx")]
READ_EXACT = {
    Path("/etc/os-release"),
    Path("/proc/meminfo"),
    Path("/proc/cpuinfo"),
    Path("/proc/1/cgroup"),
}

# A deliberately narrow read-only CLI allowlist. Commands with arbitrary
# arguments are not implicitly trusted; mutations require a one-time approval.
SAFE_COMMANDS = {
    "pwd", "whoami", "id", "uname", "hostname", "uptime", "df", "free",
    "nproc", "ls", "stat", "file", "findmnt", "du", "ss", "ps", "pgrep",
    "systemd-detect-virt", "systemctl", "nginx", "python", "python3",
    "node", "npm", "php", "git",
}
SHELL_META = set(";|&><`$")
DANGEROUS_PATTERNS = [
    r"\brm\s+-[^\n]*r[^\n]*f\s+/(?:\s|$|\*)",
    r"\bmkfs(?:\.|\s)", r"\bwipefs\b", r"\bdd\s+[^\n]*\bof=/dev/",
    r"\b(?:fdisk|parted)\b.*\b(?:mklabel|write)\b", r"\buserdel\b", r"\bgroupdel\b",
    r"\bDROP\s+(?:DATABASE|TABLE)\b", r"\bTRUNCATE\s+TABLE\b",
    r"\bdocker\s+system\s+prune\b[^\n]*--volumes",
    r"\bdocker\s+(?:volume\s+rm|rm\s+-f)\b",
    r"\bchmod\s+-R\s+777\s+/", r"\bchown\s+-R\s+[^\n]+\s+/",
    r"\b(?:nsenter|unshare|chroot|mount|umount|modprobe|insmod|rmmod)\b",
    r"--privileged|/var/run/docker\.sock|/proc/1/root|--pid=host|--network=host",
    r"(?i)(?:cat|less|more|head|tail|sed|awk|grep|cp|scp)\s+[^\n]*(?:/root/\.ssh|/etc/ssh|/etc/letsencrypt/[^\s]*/privkey|(?:^|\s)/?\.env(?:\.|\s|$)|/api-token|id_rsa|id_ed25519|authorized_keys)",
    r"(?i)\b(?:printenv|env)\b(?:\s|$)",
]
APPROVALS: dict[str, dict[str, object]] = {}
APPROVALS_LOCK = threading.RLock()


# Owner-console audit trail. It records minimal metadata only: never raw IPs,
# credentials, request bodies, file contents, or complete command lines.
AUDIT_FILE = STATE_DIR / "admin-audit.jsonl"
AUDIT_MAX_BYTES = 1024 * 1024
AUDIT_MAX_EVENTS = 500
AUDIT_LOCK = threading.RLock()


def _safe_audit_text(value: object, limit: int = 180) -> str:
    text = str(value or "")
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", text)
    text = re.sub(r"(?i)(token|secret|password|api[_-]?key)\s*[:=]\s*\S+", r"\1=[REDACTED]", text)
    return text[:limit]


def _audit_open_read() -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(AUDIT_FILE, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or (info.st_mode & 0o077):
            raise PermissionError("Audit file must be root-owned, regular and mode 0600.")
        if info.st_size > AUDIT_MAX_BYTES + 4096:
            raise ValueError("Audit file exceeds the configured size limit.")
        chunks = []
        remaining = AUDIT_MAX_BYTES + 4097
        while remaining > 0:
            part = os.read(fd, min(65536, remaining))
            if not part:
                break
            chunks.append(part)
            remaining -= len(part)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _append_audit_event(event: str, outcome: str = "ok", target: str = "") -> None:
    """Append a bounded, minimal owner-console event without sensitive values."""
    try:
        if STATE_DIR.is_symlink():
            return
        STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        state_info = STATE_DIR.lstat()
        if not stat.S_ISDIR(state_info.st_mode) or state_info.st_uid != 0:
            return
        if state_info.st_mode & 0o077:
            os.chmod(STATE_DIR, 0o700)
        record = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "event": _safe_audit_text(event, 64),
            "outcome": _safe_audit_text(outcome, 32),
            "target": _safe_audit_text(target, 180),
        }
        line = (json.dumps(record, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")
        with AUDIT_LOCK:
            current = b""
            if AUDIT_FILE.exists() or AUDIT_FILE.is_symlink():
                current = _audit_open_read()
            lines = [x for x in current.splitlines() if x.strip()][-(AUDIT_MAX_EVENTS - 1):]
            payload = b"\n".join(lines + [line.rstrip(b"\n")]) + b"\n"
            if len(payload) > AUDIT_MAX_BYTES:
                payload = payload[-(AUDIT_MAX_BYTES - len(line)):]
                payload = b"\n".join(payload.splitlines()[-(AUDIT_MAX_EVENTS - 1):]) + b"\n" + line
            temp = STATE_DIR / (".admin-audit-" + secrets.token_hex(8) + ".tmp")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            fd = os.open(temp, flags, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != 0:
                    raise PermissionError("Unsafe audit temporary file.")
                view = memoryview(payload)
                while view:
                    written = os.write(fd, view)
                    view = view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temp, AUDIT_FILE)
            os.chmod(AUDIT_FILE, 0o600)
    except Exception:
        # Logging failures must not break a read or write path, and must not leak details.
        return


def _read_audit_events(limit: int = 100) -> list[dict[str, str]]:
    limit = max(1, min(int(limit), 200))
    try:
        with AUDIT_LOCK:
            raw = _audit_open_read()
        result = []
        for line in reversed(raw.splitlines()[-limit:]):
            try:
                item = json.loads(line.decode("utf-8"))
                if not isinstance(item, dict):
                    continue
                result.append({
                    "time": _safe_audit_text(item.get("time", ""), 32),
                    "event": _safe_audit_text(item.get("event", ""), 64),
                    "outcome": _safe_audit_text(item.get("outcome", ""), 32),
                    "target": _safe_audit_text(item.get("target", ""), 180),
                })
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
                continue
        return result
    except (OSError, ValueError, PermissionError):
        return []


def _load_token() -> str:
    token = os.environ.get("ZEVIX_API_TOKEN", "").strip()
    if not token and TOKEN_FILE.exists():
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if len(token) < 32:
        raise RuntimeError(
            f"Missing/short API token. Create a random token in {TOKEN_FILE} "
            "or set ZEVIX_API_TOKEN (at least 32 characters)."
        )
    return token


API_TOKEN = _load_token()


def _redact(value: str) -> str:
    """Redact common secret formats before any output reaches the model."""
    patterns = [
        (r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s\"']+", r"\1[REDACTED]"),
        (r"(?i)((?:--)?(?:password|passwd|secret|token|api[_-]?(?:key|token)|bot[_-]?token|github[_-]?token|private[_-]?key|access[_-]?key)(?:=|\s*[:=]\s*|\s+))[^\s,;\"']+", r"\1[REDACTED]"),
        (r"(?im)^([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|ACCESS_KEY)[A-Z0-9_]*\s*=).*$", r"\1[REDACTED]"),
        (r"(?i)(https?://)[^/@\s:]+:[^/@\s]+@", r"\1[REDACTED]@"),
        (r"(?im)^(set-cookie\s*:\s*).*$", r"\1[REDACTED]"),
    ]
    result = value
    for pattern, replacement in patterns:
        result = re.sub(pattern, replacement, result)
    # Also redact quoted JSON/YAML property names and values (e.g. "api_key": "...").
    result = re.sub(
        r'(?i)(["\']?(?:password|passwd|secret|token|api[_-]?(?:key|token)|bot[_-]?token|github[_-]?token|private[_-]?key|access[_-]?key)["\']?\s*:\s*)("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[^,\s}\]]+)',
        r'\1"[REDACTED]"', result,
    )
    result = re.sub(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----",
        "[REDACTED PRIVATE KEY]", result,
    )
    if len(result) > MAX_OUTPUT_CHARS:
        result = result[:MAX_OUTPUT_CHARS] + "\n...[output truncated]"
    return result


SECRET_LITERAL_PATTERN = re.compile(
    r"(?im)(?:^|[\s,{(])['\"]?(?:password|passwd|secret|token|api[_-]?(?:key|token)|bot[_-]?token|github[_-]?token|private[_-]?key|access[_-]?key|client[_-]?secret|db_password|auth_key|secure_auth_key|logged_in_key|nonce_key)['\"]?\s*[:,=]\s*['\"]([^'\"\r\n]{4,})['\"]"
)
SECRET_PLACEHOLDERS = {"changeme", "change_me", "replace_me", "your-secret", "your_secret", "redacted", "xxxxx", "example", "placeholder"}


def _contains_secret_material(text: str) -> bool:
    """Conservatively detect common literal credentials in text configuration files."""
    if re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", text):
        return True
    if re.search(r"(?i)\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})\b", text):
        return True
    for match in SECRET_LITERAL_PATTERN.finditer(text):
        value = match.group(1).strip()
        normalized = value.lower().strip(" ${}")
        if normalized not in SECRET_PLACEHOLDERS and not normalized.startswith(("your_", "${", "$", "os.getenv", "process.env", "getenv(")):
            return True
    return False


def _command_env() -> dict[str, str]:
    allowed = {"HOME", "LANG", "LC_ALL", "TERM", "TMPDIR"}
    result = {k: v for k, v in os.environ.items() if k in allowed}
    result["PATH"] = SAFE_SYSTEM_PATH
    result.update({"SYSTEMD_PAGER": "cat", "PAGER": "cat", "GIT_PAGER": "cat", "GIT_TERMINAL_PROMPT": "0"})
    return result


def _run(argv: list[str], timeout: int = 20) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, check=False,
            env=_command_env(), shell=False,
        )
        return proc.returncode, _redact(proc.stdout or ""), _redact(proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return 124, _redact(out), f"Command timed out after {timeout} seconds."
    except FileNotFoundError as exc:
        return 127, "", f"Executable not found: {exc.filename}"
    except Exception as exc:
        return 1, "", f"Command failed: {type(exc).__name__}: {exc}"


def _path_is_within(path: Path, roots: list[Path]) -> bool:
    resolved = path.resolve(strict=False)
    for root in roots:
        root_resolved = root.resolve(strict=False)
        try:
            if os.path.commonpath([str(resolved), str(root_resolved)]) == str(root_resolved):
                return True
        except ValueError:
            continue
    return False


def _sensitive_path(path: Path) -> bool:
    parts = {part.lower() for part in path.parts}
    raw = str(path).lower()
    if parts.intersection({
        ".ssh", ".gnupg", ".aws", ".config", "secrets", "credentials", "certs",
        ".git-credentials", ".npmrc", ".pypirc", ".netrc", ".docker",
    }):
        return True
    if any(part.startswith(".env") for part in parts):
        return True
    if any(any(word in part for word in ("htpasswd", "passwd", "password", "keystore")) for part in parts):
        return True
    if any(part in {"id_rsa", "id_ed25519", "id_ecdsa", "known_hosts", "authorized_keys"} for part in parts):
        return True
    if any(any(word in part for word in ("private", "secret", "credential", "token")) for part in parts):
        return True
    if path.suffix.lower() in {".pem", ".key", ".p12", ".pfx", ".env"}:
        return True
    return raw.startswith(("/etc/ssh", "/root/.ssh", "/root/.aws"))


def _resolve_path(raw: str, *, write: bool) -> Path:
    if not raw or "\x00" in raw:
        raise ValueError("Provide a valid absolute path.")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise ValueError("Use an absolute path, such as /var/www/example/index.html.")
    resolved = candidate.resolve(strict=False)
    if _sensitive_path(candidate) or _sensitive_path(resolved):
        raise PermissionError("Access to credential, private-key, hidden configuration, and secret paths is blocked.")
    roots = WRITE_ROOTS if write else READ_ROOTS
    if not _path_is_within(resolved, roots) and not (not write and resolved in READ_EXACT):
        raise PermissionError("Path is outside the ZEVIX allowlisted directories.")
    return resolved


def _safe_path_argument(arg: str) -> bool:
    if arg.startswith("-"):
        return True
    try:
        path = Path(arg).expanduser()
        if not path.is_absolute():
            return False
        return _path_is_within(path.resolve(strict=False), READ_ROOTS) or path.resolve(strict=False) in READ_EXACT
    except Exception:
        return False


def _is_readonly_command(command: str) -> bool:
    if len(command) > 1200 or any(ch in command for ch in SHELL_META) or "\n" in command or "\r" in command:
        return False
    try:
        parts = shlex.split(command)
    except ValueError:
        return False
    if not parts:
        return False
    base = Path(parts[0]).name
    args = parts[1:]
    if base not in SAFE_COMMANDS:
        return False
    if base in {"pwd", "whoami", "hostname", "uptime", "nproc", "findmnt", "systemd-detect-virt"}:
        return len(args) == 0
    if base == "id":
        return args in ([], ["-u"], ["-g"], ["-n"])
    if base == "uname":
        return args in (["-a"], ["-r"], ["-m"])
    if base == "df":
        return args in ([], ["-h"], ["-h", "/"], ["-T", "/"], ["-hT", "/"], ["-m", "/"])
    if base == "free":
        return args in ([], ["-h"], ["-m"])
    if base == "ls":
        allowed_options = {"-a", "-l", "-la", "-al", "-lah", "-h", "-1", "-d"}
        return len(args) <= 6 and all((a in allowed_options) if a.startswith("-") else _safe_path_argument(a) for a in args)
    if base in {"stat", "file"}:
        return 1 <= len(args) <= 4 and all(_safe_path_argument(a) for a in args)
    if base == "du":
        return len(args) <= 4 and all((a in {"-h", "-s", "-sh", "-hs"}) if a.startswith("-") else _safe_path_argument(a) for a in args)
    if base == "ss":
        return args in (["-lntup"], ["-lnt"], ["-s"])
    if base == "ps":
        return args == ["-eo", "pid,comm,%cpu,%mem", "--sort=-%cpu"]
    if base == "pgrep":
        return len(args) == 1 and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", args[0]))
    if base == "systemctl":
        if not args:
            return False
        if args[0] in {"status", "is-active", "is-enabled"}:
            return len(args) >= 2 and len(args) <= 8 and bool(re.fullmatch(r"[A-Za-z0-9_.@:-]{1,100}", args[1])) and all(a in {"--no-pager", "--full", "-n", "30", "0"} for a in args[2:])
        return args in (["list-units", "--type=service", "--no-pager"], ["list-unit-files", "--type=service", "--no-pager"])
    if base == "nginx":
        return args in (["-t"], ["-v"], ["-V"])
    if base in {"python", "python3", "node", "npm", "php"}:
        return args in (["--version"], ["-V"])
    if base == "git":
        if not args:
            return False
        sub = args[0]
        if sub not in {"status", "log", "branch", "rev-parse", "ls-files"}:
            return False
        return len(args) <= 8 and all(not a.startswith(("--exec-path", "--git-dir", "--work-tree")) for a in args[1:])
    return False


def _blocked_command(command: str) -> str | None:
    for pattern in DANGEROUS_PATTERNS:
        if re.search(pattern, command, re.IGNORECASE):
            return "This command is permanently blocked by ZEVIX's destructive-operation and container-boundary guard."
    if any(ch in command for ch in SHELL_META) or "\n" in command or "\r" in command:
        return "Shell operators and command chaining are blocked. Run one command per approval; use the file tool for text files."
    try:
        args = shlex.split(command)
    except ValueError:
        return "Command quoting is invalid."
    if not args:
        return "Command is empty."
    base = Path(args[0]).name.lower()
    if base == "docker":
        return "Docker daemon commands are disabled because this VPS is itself a container and the socket may control the provider host or sibling tenants. Ask the provider about a dedicated nested daemon before considering a separate integration."
    if (base in {"bash", "sh", "dash", "zsh"} and any(x in {"-c", "-lc", "-cl"} for x in args[1:])):
        return "Inline shell execution (-c) is disabled. Use a reviewed script file instead."
    if (base in {"python", "python3", "node", "perl", "ruby", "php"} and any(x in {"-c", "-e", "--eval"} for x in args[1:])):
        return "Inline code execution is disabled. Use a reviewed project file instead."
    return None


def _approval_code(action: str, target: str, details: str, code: str) -> bool:
    # Atomically consume a one-time approval so concurrent requests cannot replay it.
    with APPROVALS_LOCK:
        record = APPROVALS.get(code)
        if not record:
            return False
        if float(record["expires_at"]) < time.time():
            APPROVALS.pop(code, None)
            return False
        valid = (
            record["action"] == action and record["target"] == target
            and hmac.compare_digest(str(record["details_hash"]), hashlib.sha256(details.encode()).hexdigest())
        )
        if valid:
            APPROVALS.pop(code, None)
        return valid


_PUBLIC_ORIGIN_PARSED = urlsplit(os.environ.get("ZEVIX_PUBLIC_BASE_URL", "").strip())
_PUBLIC_ORIGIN = (
    f"https://{_PUBLIC_ORIGIN_PARSED.netloc}"
    if _PUBLIC_ORIGIN_PARSED.scheme == "https"
    and _PUBLIC_ORIGIN_PARSED.hostname
    and not _PUBLIC_ORIGIN_PARSED.username
    and not _PUBLIC_ORIGIN_PARSED.password
    and _PUBLIC_ORIGIN_PARSED.path in ("", "/")
    and not _PUBLIC_ORIGIN_PARSED.query
    and not _PUBLIC_ORIGIN_PARSED.fragment
    else ""
)

mcp = FastMCP(
    "ZEVIX VPS MANAGER",
    instructions=(
        "Manage only the user's connected VPS. Inspect first. Use dedicated read-only tools whenever possible. "
        "Every shell mutation and file write requires a one-time approval code from request_action_approval; "
        "show the exact proposed operation and wait for the user's explicit approval before using that code. "
        "Never reveal API tokens, credentials, private keys, .env values, or secret files. Do not attempt to "
        "escape the provider container or access another party's systems."
    ),
    host="127.0.0.1", port=8000, json_response=True, stateless_http=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:8000", "localhost:8000"],
        # The browser-hosted OAuth consent form is same-origin with this exact
        # HTTPS tunnel/domain. Never use a wildcard or disable origin checks.
        allowed_origins=[_PUBLIC_ORIGIN] if _PUBLIC_ORIGIN else [],
    ),
)



def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return "unavailable"


def _cgroup_memory() -> dict[str, str]:
    current = _read_text(Path("/sys/fs/cgroup/memory.current"))
    limit = _read_text(Path("/sys/fs/cgroup/memory.max"))
    if limit == "unavailable":
        limit = _read_text(Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))
    if current == "unavailable":
        current = _read_text(Path("/sys/fs/cgroup/memory/memory.usage_in_bytes"))
    return {"current_bytes": current, "limit_bytes": limit}


def _cgroup_cpu() -> dict[str, str]:
    quota = _read_text(Path("/sys/fs/cgroup/cpu.max"))
    if quota == "unavailable":
        quota = f"{_read_text(Path('/sys/fs/cgroup/cpu/cpu.cfs_quota_us'))} {_read_text(Path('/sys/fs/cgroup/cpu/cpu.cfs_period_us'))}"
    cores = "unknown"
    try:
        q, p = quota.split()
        if q != "max" and int(p) > 0:
            cores = f"{int(q) / int(p):.2f}"
        elif q == "max":
            cores = "unlimited"
    except (ValueError, TypeError):
        pass
    return {"quota_period": quota, "cpu_cores_limit": cores}


def _entry_summary(path: Path) -> dict[str, object]:
    try:
        st = path.lstat()
        if path.is_symlink():
            kind = "symlink"
        elif path.is_dir():
            kind = "directory"
        elif path.is_file():
            kind = "file"
        else:
            kind = "other"
        return {"name": path.name, "type": kind, "size_bytes": st.st_size}
    except OSError as exc:
        return {"name": path.name, "type": "unreadable", "error": type(exc).__name__}


def _resolve_public_host(host: str) -> tuple[str, list[str]]:
    """Resolve a DNS name once and reject any non-public answer before connecting."""
    if not host or len(host) > 253 or not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("Provide a public DNS hostname (not a URL, IP literal, or local hostname).")
    lowered = host.rstrip(".").lower()
    if lowered in {"localhost", "localhost.localdomain"} or "." not in lowered:
        raise ValueError("Local and single-label hostnames are not allowed.")
    try:
        ip = ipaddress.ip_address(lowered)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            raise ValueError("Private, loopback, and reserved IP addresses are not allowed.")
        raise ValueError("Provide a DNS hostname rather than an IP literal.")
    try:
        addresses = sorted({item[4][0] for item in socket.getaddrinfo(lowered, None, type=socket.SOCK_STREAM)})
    except socket.gaierror as exc:
        raise ValueError(f"DNS lookup failed for {lowered}: {exc}") from exc
    if not addresses:
        raise ValueError("Hostname has no DNS addresses.")
    for address in addresses:
        if not ipaddress.ip_address(address).is_global:
            raise ValueError("Hostname resolves to a private, loopback, link-local, or reserved address; request blocked.")
    return lowered, addresses


def _public_host(host: str) -> str:
    return _resolve_public_host(host)[0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTP connection pinned to a previously validated public IP address."""
    def __init__(self, host: str, port: int, address: str, timeout: float):
        self._connect_address = address
        super().__init__(host, port=port, timeout=timeout)

    def connect(self):
        self.sock = socket.create_connection((self._connect_address, self.port), self.timeout, self.source_address)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to a previously validated public IP address."""
    def __init__(self, host: str, port: int, address: str, timeout: float):
        self._connect_address = address
        super().__init__(host, port=port, timeout=timeout, context=ssl.create_default_context())

    def connect(self):
        raw = socket.create_connection((self._connect_address, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _pinned_http_request(
    url: str, *, method: str = "GET", headers: dict[str, str] | None = None,
    body: bytes | None = None, timeout: float = 12, max_redirects: int = 5,
) -> dict[str, object]:
    """Send HTTP(S) requests only to DNS-validated public IPs, pinning each socket.

    Every redirect is re-resolved and revalidated before a new pinned connection.
    Restricting ports prevents these website tools becoming a generic port scanner.
    """
    current = url
    request_headers = dict(headers or {})
    for redirect_count in range(max_redirects + 1):
        parsed = urlsplit(current)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Only public HTTP(S) URLs without embedded credentials are permitted.")
        host, addresses = _resolve_public_host(parsed.hostname)
        default_port = 443 if parsed.scheme == "https" else 80
        port = parsed.port or default_port
        if port != default_port:
            raise ValueError("Website and webhook checks are limited to standard HTTP/HTTPS ports.")
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        connection_type = _PinnedHTTPSConnection if parsed.scheme == "https" else _PinnedHTTPConnection
        connection = connection_type(host, port, addresses[0], timeout)
        try:
            connection.request(method, target, body=body, headers=request_headers)
            response = connection.getresponse()
            status = response.status
            response_headers = response.headers
            if status in {301, 302, 303, 307, 308} and response_headers.get("Location"):
                if redirect_count >= max_redirects:
                    raise ValueError("Too many HTTP redirects; request stopped.")
                next_url = urljoin(current, response_headers.get("Location"))
                # Do not forward webhook secrets across redirects or origins.
                if method == "POST":
                    raise ValueError("Webhook endpoint returned a redirect; forwarding is disabled.")
                current = next_url
                continue
            return {
                "status": status,
                "final_url": current,
                "server": response_headers.get("Server", ""),
                "content_type": response_headers.get("Content-Type", ""),
                "reason": response.reason,
                "resolved_address": addresses[0],
            }
        finally:
            connection.close()
    raise ValueError("HTTP redirect limit exceeded.")


@mcp.tool(meta=TOOL_AUTH_META)
def get_server_overview() -> dict:
    """Read OS/kernel identity, cgroup CPU and memory limits, memory/disk, virtualization and uptime."""
    os_release: dict[str, str] = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                os_release[key] = value.strip().strip('"')
    except OSError:
        pass
    observations: dict[str, str] = {}
    for label, argv in {
        "memory_view": ["free", "-h"], "disk_view": ["df", "-h", "/"],
        "uptime": ["uptime", "-p"], "virtualization": ["systemd-detect-virt"],
    }.items():
        rc, out, err = _run(argv, timeout=10)
        observations[label] = (out or err or f"exit code {rc}").strip()
    return {
        "os": os_release.get("PRETTY_NAME", platform.platform()),
        "architecture": platform.machine(), "kernel": platform.release(),
        "hostname": platform.node(), "cpu": _cgroup_cpu(), "memory": _cgroup_memory(),
        "observations": observations,
        "note": "Cgroup limits represent the container allocation. Host-visible free/df figures may reflect the provider host or overlay filesystem.",
    }


@mcp.tool(meta=TOOL_AUTH_META)
def get_runtime_capabilities() -> dict:
    """Check available runtimes and whether systemd, Docker daemon, Nginx, and common hosting tools are usable."""
    binaries = ["python3", "pip3", "node", "npm", "php", "nginx", "docker", "systemctl", "supervisorctl", "pm2", "git", "curl", "certbot", "redis-server", "mysql", "psql"]
    available = {name: shutil.which(name) or None for name in binaries}
    init = _read_text(Path("/proc/1/comm"))
    docker_socket = Path("/var/run/docker.sock").exists()
    return {
        "binaries": available, "pid1_process": init,
        "systemd_pid1": init == "systemd" and bool(available["systemctl"]),
        "docker_socket_visible": docker_socket,
        "docker_daemon_probe": "not attempted; this VPS is itself a Docker container, and a visible socket may belong to the provider host or other tenants",
        "docker_note": "Docker daemon commands are intentionally not exposed by this bridge. Do not access a provider/shared Docker socket or sibling containers.",
    }


@mcp.tool(meta=TOOL_AUTH_META)
def get_resource_metrics() -> dict:
    """Read current cgroup memory/CPU stats, load average, and root filesystem usage."""
    cpu_stat = _read_text(Path("/sys/fs/cgroup/cpu.stat"))
    memory_stat = _read_text(Path("/sys/fs/cgroup/memory.stat"))
    load = _read_text(Path("/proc/loadavg"))
    try:
        usage = shutil.disk_usage("/")
        disk = {"total_bytes": usage.total, "used_bytes": usage.used, "free_bytes": usage.free}
    except OSError as exc:
        disk = {"error": type(exc).__name__}
    return {"cpu": _cgroup_cpu(), "cpu_stats": cpu_stat, "memory": _cgroup_memory(), "memory_stats": memory_stat, "load_average": load, "root_filesystem": disk}


@mcp.tool(meta=TOOL_AUTH_META)
def get_hosting_inventory() -> dict:
    """List site folders and Nginx enabled/available site entries without reading secrets or changing files."""
    result: dict[str, object] = {}
    for label, raw in {
        "www_root": "/var/www", "zevix_projects": "/srv/zevix",
        "nginx_sites_available": "/etc/nginx/sites-available", "nginx_sites_enabled": "/etc/nginx/sites-enabled",
    }.items():
        try:
            path = _resolve_path(raw, write=False)
            if path.is_dir():
                result[label] = [_entry_summary(p) for p in sorted(path.iterdir(), key=lambda x: x.name.lower())[:MAX_DIRECTORY_ENTRIES]]
            else:
                result[label] = {"status": "not present"}
        except (OSError, PermissionError) as exc:
            result[label] = {"status": "unavailable", "reason": str(exc)}
    return result


@mcp.tool(meta=TOOL_AUTH_META)
def get_process_summary(limit: int = 25) -> str:
    """Show a bounded process summary with process names and resource use, not full command-line arguments."""
    limit = max(5, min(int(limit), 50))
    rc, out, err = _run(["ps", "-eo", "pid,comm,%cpu,%mem", "--sort=-%cpu"], timeout=10)
    lines = (out or err).splitlines()
    return "\n".join(lines[: limit + 1])


@mcp.tool(meta=TOOL_AUTH_META)
def list_directory(path: str = "/var/www") -> list[dict[str, object]]:
    """List names, sizes and types in an allowlisted hosting directory; it does not read file contents."""
    target = _resolve_path(path, write=False)
    if not target.exists() or not target.is_dir():
        raise ValueError("Directory does not exist or is not a directory.")
    return [_entry_summary(entry) for entry in sorted(target.iterdir(), key=lambda item: item.name.lower())[:MAX_DIRECTORY_ENTRIES]]


@mcp.tool(meta=TOOL_AUTH_META)
def read_text_file(path: str) -> str:
    """Read a small UTF-8 text file from allowlisted website or Nginx/log paths. Credentials and private keys are blocked."""
    target = _resolve_path(path, write=False)
    if not target.exists() or not target.is_file():
        raise ValueError("File does not exist or is not a regular file.")
    if target.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"File exceeds {MAX_FILE_BYTES} bytes; use a narrower diagnostic.")
    try:
        return _redact(target.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise ValueError("File is not UTF-8 text.") from exc


@mcp.tool(meta=TOOL_AUTH_META)
def list_listening_ports() -> str:
    """Inspect listening TCP/UDP sockets without changing firewall or service settings."""
    rc, out, err = _run(["ss", "-lntup"], timeout=15)
    return out or err or f"ss exited with code {rc}"


@mcp.tool(meta=TOOL_AUTH_META)
def check_nginx_configuration() -> dict[str, object]:
    """Run the read-only Nginx syntax test (nginx -t) if Nginx is installed."""
    if not shutil.which("nginx"):
        return {"available": False, "message": "Nginx is not installed in this container."}
    rc, out, err = _run(["nginx", "-t"], timeout=20)
    return {"available": True, "ok": rc == 0, "exit_code": rc, "stdout": out, "stderr": err}


@mcp.tool(meta=TOOL_AUTH_META)
def get_service_status(service: str) -> str:
    """Read systemd status if available; this never starts, stops or restarts the service."""
    if not re.fullmatch(r"[A-Za-z0-9_.@:-]{1,100}", service):
        raise ValueError("Invalid service name.")
    if not shutil.which("systemctl") or _read_text(Path("/proc/1/comm")) != "systemd":
        return "systemd is not PID 1 in this container. Use process inspection or the provider's container controls instead."
    rc, out, err = _run(["systemctl", "status", service, "--no-pager", "-n", "30"], timeout=15)
    return out or err or f"systemctl exited with code {rc}"


@mcp.tool(meta=TOOL_AUTH_META)
def get_recent_service_logs(service: str, lines: int = 60) -> str:
    """Read recent journal logs for one service; common secret patterns are redacted."""
    if not re.fullmatch(r"[A-Za-z0-9_.@:-]{1,100}", service):
        raise ValueError("Invalid service name.")
    if not shutil.which("journalctl"):
        return "journalctl is not installed in this container."
    lines = max(1, min(int(lines), 200))
    rc, out, err = _run(["journalctl", "-u", service, "--no-pager", "-n", str(lines)], timeout=20)
    return out or err or f"journalctl exited with code {rc}; this container may not have journald."


@mcp.tool(meta=TOOL_AUTH_META)
def check_public_website(url: str) -> dict[str, object]:
    """Check a public website with DNS pinning, redirect revalidation and standard ports only."""
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Provide a public http:// or https:// URL without embedded credentials.")
    host = _public_host(parsed.hostname)
    safe_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))
    try:
        result = _pinned_http_request(
            safe_url, method="GET",
            headers={"User-Agent": "ZEVIX-VPS-MANAGER/0.3.6", "Range": "bytes=0-0"},
            timeout=12, max_redirects=5,
        )
        return {"url": safe_url, "hostname": host, **result, "server": _redact(str(result.get("server", ""))), "checked_at_epoch": int(time.time())}
    except (TimeoutError, OSError, ValueError, ssl.SSLError, http.client.HTTPException) as exc:
        return {"url": safe_url, "hostname": host, "error": f"{type(exc).__name__}: {exc}", "checked_at_epoch": int(time.time())}


@mcp.tool(meta=TOOL_AUTH_META)
def check_dns_hostname(hostname: str) -> dict[str, object]:
    """Resolve a public DNS hostname and list its public A/AAAA addresses; private destinations are blocked."""
    host, records = _resolve_public_host(hostname)
    return {"hostname": host, "addresses": records, "all_public": True}


@mcp.tool(meta=TOOL_AUTH_META)
def check_tls_certificate(hostname: str, port: int = 443) -> dict[str, object]:
    """Inspect the public TLS certificate expiry and issuer for a DNS hostname; does not modify certificates."""
    host = _public_host(hostname)
    if int(port) not in {443, 8443, 9443}:
        raise ValueError("TLS checks are limited to common HTTPS ports 443, 8443 and 9443.")
    _host, addresses = _resolve_public_host(host)
    context = ssl.create_default_context()
    with socket.create_connection((addresses[0], int(port)), timeout=10) as raw:
        with context.wrap_socket(raw, server_hostname=host) as tls:
            cert = tls.getpeercert()
            return {"hostname": host, "port": int(port), "resolved_address": addresses[0], "tls_version": tls.version(), "subject": cert.get("subject"), "issuer": cert.get("issuer"), "not_before": cert.get("notBefore"), "not_after": cert.get("notAfter"), "san": [v for k, v in cert.get("subjectAltName", []) if k == "DNS"][:30]}


@mcp.tool(meta=TOOL_AUTH_META)
def run_command(command: str, approval_code: str = "") -> dict[str, object]:
    """Run a narrow read-only diagnostic directly; all other single commands require fresh explicit approval. Shell chaining is disabled."""
    if not command.strip() or len(command) > 6000:
        raise ValueError("Command is empty or too long.")
    blocked = _blocked_command(command)
    if blocked:
        return {"ok": False, "blocked": True, "message": blocked}
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return {"ok": False, "blocked": True, "message": f"Invalid command quoting: {exc}"}
    if not argv:
        return {"ok": False, "blocked": True, "message": "Command is empty."}
    read_only = _is_readonly_command(command)
    if not read_only and not _approval_code("run_command", "shell", command, approval_code):
        return {"ok": False, "approval_required": True, "message": "This command is not on the read-only allowlist. Request approval for this exact one-command argv, show the operation to the user, wait for explicit approval, then retry with the returned code."}
    rc, out, err = _run(argv, timeout=COMMAND_TIMEOUT_SECONDS if not read_only else 30)
    return {"ok": rc == 0, "exit_code": rc, "stdout": out, "stderr": err, "execution_mode": "read-only" if read_only else "approved; shell=False"}


@mcp.tool(meta=TOOL_AUTH_META)
def write_text_file(path: str, content: str, approval_code: str) -> dict[str, object]:
    """Write UTF-8 text to an allowlisted website/Nginx path after approval; existing files are backed up first."""
    target = _resolve_path(path, write=True)
    if _contains_secret_material(content):
        raise PermissionError("Secret-like literal detected. Do not send credentials through ChatGPT; create this file locally with SFTP instead.")
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValueError(f"Content exceeds {MAX_FILE_BYTES} bytes.")
    if not _approval_code("write_text_file", str(target), content, approval_code):
        raise PermissionError("A matching, unexpired approval is required. First call request_action_approval with the exact path and file content; show the planned change and wait for approval.")
    target.parent.mkdir(parents=True, exist_ok=True)
    backup_path = None
    if target.exists():
        if not target.is_file():
            raise ValueError("Only regular text files can be replaced.")
        if target.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("Existing file is too large for a bounded safe edit; use SFTP instead.")
        try:
            previous_text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Existing file is not UTF-8 text; use SFTP instead.") from exc
        if _contains_secret_material(previous_text):
            raise PermissionError("Existing file appears to contain a credential. Edit it locally with SFTP so a secret-bearing backup is not created.")
        backup_dir = Path("/var/backups/zevix-vps-manager")
        backup_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(backup_dir, 0o700)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup_path = backup_dir / f"{target.name}.{stamp}.bak"
        shutil.copy2(target, backup_path)
        os.chmod(backup_path, 0o600)
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, 0o644)
        os.replace(temp_name, target)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return {"ok": True, "path": str(target), "backup": str(backup_path) if backup_path else None, "bytes_written": len(content.encode("utf-8"))}


# ---- Advanced feature helpers and MCP tools ---------------------------------

BACKUP_DIR = Path("/var/backups/zevix-vps-manager")
BACKUP_CONFIG = STATE_DIR / "backup-schedule.json"
UPTIME_CONFIG = STATE_DIR / "uptime-monitors.json"
UPTIME_EVENTS = STATE_DIR / "uptime-events.json"
UPTIME_WEBHOOK_FILE = STATE_DIR / "uptime-webhook.json"
REMOTE_TARGETS_FILE = STATE_DIR / "remote-targets.json"
SSH_KEYS_DIR = STATE_DIR / "ssh_keys"
KNOWN_HOSTS_FILE = STATE_DIR / "known_hosts"
GITHUB_DEPLOY_CONFIG = STATE_DIR / "github-autodeploy.json"
GITHUB_WEBHOOK_SECRET = STATE_DIR / "github-webhook-secret"
GITHUB_DEPLOY_LOCK = threading.Lock()
ADVANCED_LOCK = threading.RLock()
BACKUP_MAX_BYTES = 512 * 1024 * 1024
BACKUP_MAX_FILES = 20000
BACKUP_ALLOWED_ROOTS = [Path("/var/www"), Path("/srv/zevix")]
BACKUP_EXCLUDED_PARTS = {".git", ".ssh", ".aws", ".gnupg", "node_modules", ".venv", "venv", "__pycache__", "secrets", "credentials"}


def _load_json_file(path: Path, default):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return default


def _save_json_file(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _canonical_details(value: dict) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _approved_feature(action: str, target: str, details: str, approval_code: str) -> bool:
    return _approval_code(action, target, details, approval_code)


def _backup_root(raw: str) -> Path:
    path = Path(raw)
    for allowed in BACKUP_ALLOWED_ROOTS:
        if path == allowed:
            return allowed
    raise PermissionError("Backups are limited to /var/www and /srv/zevix. Choose those exact roots only.")


def _backup_members(roots: list[Path]):
    total_bytes = 0
    count = 0
    for root in roots:
        if not root.exists() or root.is_symlink():
            continue
        if not root.is_dir():
            raise ValueError(f"Backup root is not a directory: {root}")
        yield root
        count += 1
        for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
            base = Path(current)
            safe_dirs = []
            for dirname in dirs:
                item = base / dirname
                try:
                    if item.is_symlink() or dirname.lower() in BACKUP_EXCLUDED_PARTS or _sensitive_path(item):
                        continue
                except OSError:
                    continue
                safe_dirs.append(dirname)
            dirs[:] = safe_dirs
            for name in files:
                item = base / name
                try:
                    st = item.lstat()
                except OSError:
                    continue
                if not item.is_file() or item.is_symlink() or _sensitive_path(item):
                    continue
                if name.lower().endswith((".env", ".pem", ".key", ".p12", ".pfx")) or name.lower().startswith(".env"):
                    continue
                if st.st_size <= MAX_FILE_BYTES:
                    try:
                        if _contains_secret_material(item.read_text(encoding="utf-8")):
                            continue
                    except (OSError, UnicodeDecodeError):
                        pass
                total_bytes += st.st_size
                count += 1
                if total_bytes > BACKUP_MAX_BYTES or count > BACKUP_MAX_FILES:
                    raise ValueError("Backup would exceed the safety cap (512 MiB or 20,000 files). Narrow the data set first.")
                yield item


def _create_backup(paths: list[str], reason: str = "manual") -> dict[str, object]:
    roots = [_backup_root(x) for x in paths]
    if not roots:
        raise ValueError("Select at least one backup root.")
    roots = list(dict.fromkeys(roots))
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(BACKUP_DIR, 0o700)
    members = list(_backup_members(roots))
    estimated = sum(p.lstat().st_size for p in members if p.is_file() and not p.is_symlink())
    free = shutil.disk_usage(BACKUP_DIR).free
    if estimated + 50 * 1024 * 1024 > free:
        raise OSError("Insufficient free space for a backup plus a 50 MiB safety reserve.")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_name = f"backup-{stamp}-{secrets.token_hex(4)}.tar"
    archive_path = BACKUP_DIR / backup_name
    manifest = {
        "format": 1, "created_at_epoch": int(time.time()),
        "roots": [str(p) for p in roots], "reason": reason,
        "max_bytes": BACKUP_MAX_BYTES,
    }
    try:
        with tarfile.open(archive_path, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for item in members:
                if item.is_symlink():
                    continue
                archive.add(item, arcname=str(item).lstrip("/"), recursive=False, filter=lambda info: info if info.isfile() or info.isdir() else None)
            data = json.dumps(manifest, sort_keys=True).encode("utf-8")
            info = tarfile.TarInfo(".zevix-backup-manifest.json")
            info.size = len(data)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(data))
        os.chmod(archive_path, 0o600)
        hasher = hashlib.sha256()
        with archive_path.open("rb") as backup_handle:
            for chunk in iter(lambda: backup_handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        digest = hasher.hexdigest()
        return {"ok": True, "backup": backup_name, "bytes": archive_path.stat().st_size, "sha256": digest, "roots": [str(p) for p in roots], "files_and_directories": len(members), "reason": reason}
    except Exception:
        try:
            archive_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _backup_file(name: str) -> Path:
    if not re.fullmatch(r"backup-[0-9]{8}-[0-9]{6}-[a-f0-9]{8}\.tar", name):
        raise ValueError("Invalid backup filename.")
    path = BACKUP_DIR / name
    if not path.exists() or path.is_symlink() or not path.is_file():
        raise FileNotFoundError("Backup archive was not found.")
    if path.stat().st_size > BACKUP_MAX_BYTES + 64 * 1024 * 1024:
        raise ValueError("Backup archive exceeds the restore size limit.")
    return path


def _list_backup_archives() -> list[dict[str, object]]:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    results = []
    for item in sorted(BACKUP_DIR.glob("backup-*.tar"), key=lambda p: p.stat().st_mtime, reverse=True)[:100]:
        if item.is_symlink() or not item.is_file():
            continue
        row = {"name": item.name, "bytes": item.stat().st_size, "modified_epoch": int(item.stat().st_mtime)}
        try:
            with tarfile.open(item, "r:") as archive:
                info = archive.getmember(".zevix-backup-manifest.json")
                handle = archive.extractfile(info)
                manifest = json.load(handle) if handle else {}
            row.update({"reason": manifest.get("reason", "unknown"), "roots": manifest.get("roots", [])})
        except Exception:
            row["reason"] = "unverified"
        results.append(row)
    return results


def _restore_backup(name: str) -> dict[str, object]:
    archive_path = _backup_file(name)
    # Validate every member before creating a pre-restore snapshot or changing any file.
    with tarfile.open(archive_path, "r:") as archive:
        members = archive.getmembers()
        if len(members) > BACKUP_MAX_FILES + 10:
            raise ValueError("Backup contains too many entries.")
        total_check = 0
        for member in members:
            if member.name == ".zevix-backup-manifest.json":
                continue
            if member.name.startswith("/") or ".." in Path(member.name).parts or "\\" in member.name:
                raise PermissionError("Unsafe path in backup archive; restore blocked.")
            if {part.lower() for part in Path(member.name).parts}.intersection(BACKUP_EXCLUDED_PARTS | {".env", ".git"}):
                raise PermissionError("Backup contains an excluded secret, VCS or dependency path; restore blocked.")
            safe_target = _resolve_path(str(Path("/") / member.name), write=True)
            if not any(str(safe_target).startswith(str(root) + os.sep) or safe_target == root for root in BACKUP_ALLOWED_ROOTS):
                raise PermissionError("Backup contains a path outside approved website/project directories.")
            if member.isfile():
                total_check += member.size
                if member.size < 0 or total_check > BACKUP_MAX_BYTES:
                    raise ValueError("Backup expanded size exceeds 512 MiB.")
            elif not member.isdir():
                raise PermissionError("Backup contains a link or special filesystem entry; restore blocked.")
    # Make a pre-restore safety snapshot. It is never overwritten by the restore.
    existing_roots = [str(p) for p in BACKUP_ALLOWED_ROOTS if p.exists() and p.is_dir()]
    current = _create_backup(existing_roots, reason="pre-restore") if existing_roots else {"backup": None}
    restored, skipped = 0, []
    total = 0
    with tarfile.open(archive_path, "r:") as archive:
        members = archive.getmembers()
        for member in members:
            if member.name == ".zevix-backup-manifest.json":
                continue
            if member.name.startswith("/") or ".." in Path(member.name).parts or "\\" in member.name:
                raise PermissionError("Unsafe path in backup archive; restore blocked.")
            if {part.lower() for part in Path(member.name).parts}.intersection(BACKUP_EXCLUDED_PARTS | {".env", ".git"}):
                raise PermissionError("Backup contains an excluded secret, VCS or dependency path; restore blocked.")
            target = Path("/") / member.name
            resolved = _resolve_path(str(target), write=True)
            if not any(str(resolved).startswith(str(root) + os.sep) or resolved == root for root in BACKUP_ALLOWED_ROOTS):
                raise PermissionError("Backup contains a path outside approved website/project directories.")
            if member.isdir():
                resolved.mkdir(parents=True, exist_ok=True)
                os.chmod(resolved, 0o755)
                continue
            if not member.isfile() or member.issym() or member.islnk() or member.isdev():
                skipped.append(member.name)
                continue
            total += member.size
            if member.size < 0 or total > BACKUP_MAX_BYTES:
                raise ValueError("Backup expanded size exceeds 512 MiB.")
            resolved.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            if source is None:
                skipped.append(member.name)
                continue
            if resolved.exists() and not resolved.is_file():
                raise ValueError(f"Restore target is not a regular file: {resolved}")
            fd, temp_name = tempfile.mkstemp(prefix=f".{resolved.name}.restore.", dir=str(resolved.parent))
            try:
                with os.fdopen(fd, "wb") as out:
                    shutil.copyfileobj(source, out, length=1024 * 1024)
                    out.flush()
                    os.fsync(out.fileno())
                os.chmod(temp_name, 0o640 if str(resolved).startswith("/etc/nginx/") else 0o644)
                os.replace(temp_name, resolved)
                restored += 1
            except Exception:
                try: os.unlink(temp_name)
                except OSError: pass
                raise
            finally:
                source.close()
    return {"ok": True, "backup": name, "restored_files": restored, "skipped_entries": skipped[:50], "pre_restore_backup": current.get("backup"), "note": "No services were reloaded. Validate Nginx/application state and request an approved restart separately."}


def _prune_backups(retention: int) -> None:
    keep = max(1, min(int(retention), 5))
    scheduled = []
    for item in _list_backup_archives():
        name = str(item["name"])
        try:
            with tarfile.open(_backup_file(name), "r:") as archive:
                manifest_member = archive.getmember(".zevix-backup-manifest.json")
                handle = archive.extractfile(manifest_member)
                manifest = json.load(handle) if handle else {}
            if manifest.get("reason") == "scheduled":
                scheduled.append(name)
        except Exception:
            # Unknown/corrupt/manual archives are preserved; never auto-delete them.
            continue
    for name in scheduled[keep:]:
        try:
            (_backup_file(name)).unlink()
        except OSError:
            continue


@mcp.tool(meta=TOOL_AUTH_META)
def request_action_approval(action: Literal["run_command", "write_text_file", "create_backup", "restore_backup", "configure_backup_schedule", "configure_uptime_monitor", "deploy_github_repository", "register_remote_vps", "remove_remote_vps", "configure_github_autodeploy"], target: str, details: str) -> dict[str, object]:
    """Create a one-use five-minute approval bound to one exact command, file, backup action, monitor rule, remote-server registration or GitHub deployment configuration."""
    if action not in {"run_command", "write_text_file", "create_backup", "restore_backup", "configure_backup_schedule", "configure_uptime_monitor", "deploy_github_repository", "register_remote_vps", "remove_remote_vps", "configure_github_autodeploy"}:
        raise ValueError("Unsupported approval action.")
    if not target or len(target) > 500 or len(details.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValueError("Approval details are missing or too long.")
    if action == "run_command":
        blocked = _blocked_command(details)
        if blocked:
            raise PermissionError(blocked)
    if action == "write_text_file":
        _resolve_path(target, write=True)
        if _contains_secret_material(details):
            raise PermissionError("Secret-like literal detected. Do not send credentials through ChatGPT; create this file locally with SFTP instead.")
    code = secrets.token_urlsafe(12)
    with APPROVALS_LOCK:
        APPROVALS[code] = {"action": action, "target": target, "details_hash": hashlib.sha256(details.encode()).hexdigest(), "expires_at": time.time() + APPROVAL_TTL_SECONDS}
    return {"approval_code": code, "action": action, "target": target, "details": details if action in {"run_command", "write_text_file"} else "Request SHA-256: " + hashlib.sha256(details.encode()).hexdigest(), "expires_in_seconds": APPROVAL_TTL_SECONDS, "instruction": "Show the proposed operation and wait for explicit user approval before using this code."}


@mcp.tool(meta=TOOL_AUTH_META)
def create_backup_archive(paths: list[str], approval_code: str) -> dict[str, object]:
    """Create an uncompressed, size-capped backup of /var/www and/or /srv/zevix after exact one-time approval; secret files and symlinks are excluded."""
    normalized = sorted(set(str(_backup_root(p)) for p in paths))
    details = _canonical_details({"paths": normalized})
    if not _approved_feature("create_backup", "backup", details, approval_code):
        raise PermissionError("Request exact approval for these backup roots before creating the archive.")
    return _create_backup(normalized, reason="manual")


@mcp.tool(meta=TOOL_AUTH_META)
def list_backup_archives() -> list[dict[str, object]]:
    """List timestamped ZEVIX backups without exposing archive contents."""
    return _list_backup_archives()


@mcp.tool(meta=TOOL_AUTH_META)
def restore_backup_archive(backup_name: str, approval_code: str) -> dict[str, object]:
    """Restore only allowlisted website/project files from a named ZEVIX backup; automatically snapshot current files first; requires exact approval."""
    _backup_file(backup_name)
    details = _canonical_details({"backup": backup_name})
    if not _approved_feature("restore_backup", backup_name, details, approval_code):
        raise PermissionError("Request exact approval for this named backup restore first.")
    return _restore_backup(backup_name)


@mcp.tool(meta=TOOL_AUTH_META)
def configure_backup_schedule(enabled: bool, interval_hours: int = 24, retention: int = 3, paths: list[str] | None = None, approval_code: str = "") -> dict[str, object]:
    """Enable/disable lightweight scheduled backups. Minimum interval is 24 hours; retention is capped at five archives; exact approval required."""
    interval_hours = int(interval_hours)
    retention = int(retention)
    normalized = sorted(set(str(_backup_root(p)) for p in (paths or ["/var/www", "/srv/zevix"])))
    if interval_hours < 24 or interval_hours > 720:
        raise ValueError("Backup interval must be between 24 and 720 hours.")
    if retention < 1 or retention > 5:
        raise ValueError("Retention must be between 1 and 5 backup archives.")
    config = {"enabled": bool(enabled), "interval_hours": interval_hours, "retention": retention, "paths": normalized}
    details = _canonical_details(config)
    if not _approved_feature("configure_backup_schedule", "backup-schedule", details, approval_code):
        raise PermissionError("Request approval for this schedule, path list and retention setting first.")
    config["next_run_epoch"] = int(time.time()) + (interval_hours * 3600 if enabled else 0)
    config["last_run_epoch"] = None
    with ADVANCED_LOCK:
        _save_json_file(BACKUP_CONFIG, config)
    return {"ok": True, **config, "resource_note": "Backups are uncompressed and capped at 512 MiB. The scheduler checks once per minute and retains only the selected number of archives."}


@mcp.tool(meta=TOOL_AUTH_META)
def get_backup_schedule() -> dict[str, object]:
    """Read the configured scheduled-backup interval, next-run time and retention policy."""
    return _load_json_file(BACKUP_CONFIG, {"enabled": False, "message": "No automatic backup schedule configured."})


def _uptime_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Uptime checks require a public HTTPS URL without credentials, query parameters or fragments.")
    if parsed.port not in (None, 443):
        raise ValueError("Uptime monitoring is limited to standard HTTPS port 443.")
    _public_host(parsed.hostname)
    if len(url) > 500:
        raise ValueError("URL is too long.")
    return url


@mcp.tool(meta=TOOL_AUTH_META)
def configure_uptime_monitor(url: str, enabled: bool = True, interval_seconds: int = 300, approval_code: str = "") -> dict[str, object]:
    """Add/update or disable a public HTTPS uptime check. Minimum interval is five minutes and at most ten targets are allowed; approval required."""
    url = _uptime_url(url)
    interval_seconds = int(interval_seconds)
    if interval_seconds < 300 or interval_seconds > 86400:
        raise ValueError("Uptime interval must be between 300 and 86400 seconds.")
    key = hashlib.sha256(url.encode()).hexdigest()[:16]
    details = _canonical_details({"url": url, "enabled": bool(enabled), "interval_seconds": interval_seconds})
    if not _approved_feature("configure_uptime_monitor", url, details, approval_code):
        raise PermissionError("Request approval for this exact HTTPS target and interval first.")
    with ADVANCED_LOCK:
        config = _load_json_file(UPTIME_CONFIG, {"monitors": {}})
        monitors = config.setdefault("monitors", {})
        if enabled and key not in monitors and len(monitors) >= 10:
            raise ValueError("A maximum of ten uptime targets is allowed on this small VPS.")
        if enabled:
            monitors[key] = {"url": url, "interval_seconds": interval_seconds, "enabled": True, "next_check_epoch": int(time.time())}
        else:
            monitors.pop(key, None)
        _save_json_file(UPTIME_CONFIG, config)
    return {"ok": True, "enabled": bool(enabled), "url": url, "interval_seconds": interval_seconds, "monitor_id": key, "notification_mode": "Transition events are stored locally. An optional root-only HTTPS webhook file can forward minimal event metadata; ChatGPT push notifications are not provided."}


@mcp.tool(meta=TOOL_AUTH_META)
def get_uptime_status() -> dict[str, object]:
    """Show configured public HTTPS targets, last check state, and locally stored up/down transition events."""
    config = _load_json_file(UPTIME_CONFIG, {"monitors": {}})
    events = _load_json_file(UPTIME_EVENTS, [])
    return {"monitors": list(config.get("monitors", {}).values()), "recent_events": events[-50:] if isinstance(events, list) else [], "notification_channel_configured": UPTIME_WEBHOOK_FILE.is_file() and not UPTIME_WEBHOOK_FILE.is_symlink() and UPTIME_WEBHOOK_FILE.stat().st_uid == 0 and not (UPTIME_WEBHOOK_FILE.stat().st_mode & 0o077), "note": "Checks run every five minutes or slower while this bridge process is running. Optional notifications use a webhook URL and secret stored only in a root-only local file; ChatGPT push notifications are not implemented."}


def _send_uptime_notification(event: dict) -> None:
    """Send minimal up/down metadata to a locally configured HTTPS webhook; never returns its URL or secret."""
    if not UPTIME_WEBHOOK_FILE.is_file() or UPTIME_WEBHOOK_FILE.is_symlink() or UPTIME_WEBHOOK_FILE.stat().st_uid != 0 or UPTIME_WEBHOOK_FILE.stat().st_mode & 0o077:
        return
    config = _load_json_file(UPTIME_WEBHOOK_FILE, {})
    url = config.get("url")
    secret = config.get("secret", "")
    if not isinstance(url, str) or not isinstance(secret, str):
        return
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            return
        _public_host(parsed.hostname)
        body = json.dumps({"service": "ZEVIX VPS MANAGER", "event": event}, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "ZEVIX-VPS-MANAGER/0.3.6"}
        if secret:
            headers["X-Zevix-Signature"] = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        _pinned_http_request(url, method="POST", headers=headers, body=body, timeout=8, max_redirects=0)
    except Exception:
        # Do not log webhook URL, response body or secret. The local alert event remains stored.
        return


def _uptime_worker() -> None:
    while True:
        now = int(time.time())
        try:
            with ADVANCED_LOCK:
                config = _load_json_file(UPTIME_CONFIG, {"monitors": {}})
                monitors = config.get("monitors", {})
                events = _load_json_file(UPTIME_EVENTS, [])
                changed = False
                for key, item in list(monitors.items())[:10]:
                    if not item.get("enabled") or int(item.get("next_check_epoch", 0)) > now:
                        continue
                    try:
                        checked = check_public_website(str(item["url"]))
                        status = int(checked.get("status", 0))
                        healthy = 200 <= status < 400
                        summary = f"HTTP {status}" if status else str(checked.get("error", "check failed"))[:160]
                    except Exception as exc:
                        healthy, summary = False, f"{type(exc).__name__}: {str(exc)[:120]}"
                    previous = item.get("last_healthy")
                    item.update({"last_check_epoch": now, "next_check_epoch": now + int(item.get("interval_seconds", 300)), "last_healthy": healthy, "last_result": summary})
                    event = None
                    if previous is not None and bool(previous) != healthy:
                        event = {"url": item.get("url"), "state": "up" if healthy else "down", "result": summary, "timestamp_epoch": now}
                    elif previous is None and not healthy:
                        event = {"url": item.get("url"), "state": "down", "result": summary, "timestamp_epoch": now}
                    if event:
                        events.append(event)
                        _send_uptime_notification(event)
                    changed = True
                if changed:
                    _save_json_file(UPTIME_CONFIG, config)
                    _save_json_file(UPTIME_EVENTS, events[-100:])
        except Exception:
            pass
        time.sleep(60)


def _backup_worker() -> None:
    while True:
        try:
            with ADVANCED_LOCK:
                config = _load_json_file(BACKUP_CONFIG, {})
                if config.get("enabled") and int(config.get("next_run_epoch", 0)) <= int(time.time()):
                    result = _create_backup(list(config.get("paths", [])), reason="scheduled")
                    config["last_run_epoch"] = int(time.time())
                    config["last_backup"] = result.get("backup")
                    config["last_error"] = None
                    config["next_run_epoch"] = int(time.time()) + int(config.get("interval_hours", 24)) * 3600
                    _prune_backups(int(config.get("retention", 3)))
                    _save_json_file(BACKUP_CONFIG, config)
        except Exception as exc:
            try:
                config = _load_json_file(BACKUP_CONFIG, {})
                config["last_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                config["next_run_epoch"] = int(time.time()) + 3600
                _save_json_file(BACKUP_CONFIG, config)
            except Exception:
                pass
        time.sleep(60)


@mcp.tool(meta=TOOL_AUTH_META)
def get_firewall_status() -> dict[str, object]:
    """Read firewall tooling and Linux network-admin capability. This Docker-backed container cannot modify provider/host firewall rules."""
    cap_eff = ""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("CapEff:"):
                cap_eff = line.split()[1]
                break
    except OSError:
        pass
    has_net_admin = False
    try:
        has_net_admin = bool(int(cap_eff, 16) & (1 << 12))
    except ValueError:
        pass
    tools = {name: shutil.which(name) for name in ("ufw", "nft", "iptables", "ip6tables")}
    try:
        namespace = os.readlink("/proc/self/ns/net")
    except OSError:
        namespace = "unavailable"
    return {"firewall_tools": tools, "cap_net_admin": has_net_admin, "network_namespace": namespace, "management_supported": False, "reason": "This VPS is a Docker container. Firewall rules belong to the provider/container host or a network namespace whose isolation is not independently verified. ZEVIX only reports capability; use the hosting provider's firewall/port-forward controls. No firewall rules are changed by this plugin."}


@mcp.tool(meta=TOOL_AUTH_META)
def get_database_inventory() -> dict[str, object]:
    """Detect local database clients, server binaries and listening ports without reading database credentials or rows."""
    bins = {name: shutil.which(name) for name in ("psql", "pg_isready", "postgres", "mysql", "mysqladmin", "mariadb", "redis-cli", "redis-server", "sqlite3")}
    listeners = list_listening_ports()
    ports = {key: bool(re.search(rf"[:\]]{port}\b", listeners)) for key, port in (("postgresql_5432", 5432), ("mysql_3306", 3306), ("redis_6379", 6379))}
    tcp = {}
    for engine, port in (("postgresql", 5432), ("mysql", 3306), ("redis", 6379)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.5)
        try:
            tcp[engine] = sock.connect_ex(("127.0.0.1", port)) == 0
        except OSError:
            tcp[engine] = False
        finally:
            sock.close()
    return {"binaries": bins, "listener_observations": ports, "loopback_tcp_reachable": tcp, "database_rows_accessed": False, "credential_access": False, "note": "Inventory and port health only. Database credentials, connection strings, data exports, SQL writes and restores are not exposed through this diagnostic tool. Install/operate a database only after checking the container's 954 MiB memory budget and provider permissions."}


def _validate_git_working_tree(repo_dir: Path) -> None:
    """Reject symlinks and obvious secrets already present in a deployment checkout."""
    for current, dirs, files in os.walk(repo_dir, topdown=True, followlinks=False):
        base = Path(current)
        safe_dirs = []
        for name in dirs:
            item = base / name
            if item.is_symlink() or name.lower() in BACKUP_EXCLUDED_PARTS:
                raise PermissionError("Existing deployment tree contains a symlink or excluded dependency/secret directory; refusing Git sync.")
            safe_dirs.append(name)
        dirs[:] = safe_dirs
        for name in files:
            item = base / name
            if item.is_symlink() or _sensitive_path(item) or name.lower().endswith((".pem", ".key", ".p12", ".pfx")):
                raise PermissionError("Existing deployment tree contains a symlink or sensitive file; refusing Git sync.")


def _validate_git_tree(repo_dir: Path, ref: str = "HEAD") -> None:
    """Reject repository paths that could expose secrets, symlinks or submodules in a web root."""
    env = _command_env()
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"})
    proc = subprocess.run(["git", "-C", str(repo_dir), "ls-tree", "-r", "-z", "--full-tree", ref], capture_output=True, timeout=30, env=env, shell=False)
    if proc.returncode != 0:
        raise RuntimeError("Unable to inspect Git tree before deployment; checkout blocked.")
    records = proc.stdout.split(b"\x00")
    if len(records) > 20001:
        raise ValueError("Repository has more than 20,000 tracked entries; deployment blocked by resource limits.")
    for record in records:
        if not record:
            continue
        try:
            meta, raw_path = record.split(b"\t", 1)
            mode = meta.split(b" ", 1)[0].decode("ascii", errors="ignore")
            rel = raw_path.decode("utf-8", errors="strict")
        except Exception as exc:
            raise ValueError("Repository tree contains an invalid path entry; deployment blocked.") from exc
        parts = {part.lower() for part in Path(rel).parts}
        leaf = Path(rel).name.lower()
        if mode in {"120000", "160000"}:
            raise PermissionError("Repository contains a symlink or submodule entry; deployment blocked to prevent path escape and unreviewed content fetches.")
        if parts.intersection({".ssh", ".aws", ".gnupg", "secrets", "credentials", ".git"}) or leaf.startswith(".env") or leaf.endswith((".pem", ".key", ".p12", ".pfx")):
            raise PermissionError("Repository contains a secret/configuration path; deployment blocked. Remove credentials/private-key material from the repository first.")


@mcp.tool(meta=TOOL_AUTH_META)
def deploy_github_repository(repository_url: str, branch: str, target_directory: str, approval_code: str = "") -> dict[str, object]:
    """Clone/update one public GitHub repository over HTTPS into /srv/zevix or /var/www after exact approval. No automatic build or restart is run."""
    match = re.fullmatch(r"https://github\.com/([A-Za-z0-9_.-]{1,100})/([A-Za-z0-9_.-]{1,100})(?:\.git)?", repository_url.rstrip("/"))
    if not match or match.group(1) in {".", ".."} or match.group(2) in {".", ".."}:
        raise ValueError("Only a public GitHub HTTPS repository URL without embedded credentials is supported.")
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", branch) or branch.startswith("-") or ".." in branch.split("/"):
        raise ValueError("Invalid branch name.")
    target = _resolve_path(target_directory, write=True)
    if not (str(target).startswith("/srv/zevix/") or str(target).startswith("/var/www/")):
        raise PermissionError("GitHub deployment targets must be inside /srv/zevix/<project> or /var/www/<site>.")
    details = _canonical_details({"repository_url": repository_url.rstrip("/"), "branch": branch, "target_directory": str(target)})
    if not _approved_feature("deploy_github_repository", str(target), details, approval_code):
        raise PermissionError("Request approval for this exact repository, branch and target directory first.")
    if not shutil.which("git"):
        raise RuntimeError("Git is not installed in this container.")
    env = _command_env()
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https"})
    expected_url = repository_url.rstrip("/")
    if not expected_url.endswith(".git"):
        expected_url += ".git"
    if target.exists():
        if not target.is_dir() or not (target / ".git").is_dir():
            raise FileExistsError("Target exists and is not an existing Git checkout. Choose an empty/nonexistent target; ZEVIX will not overwrite unrelated files.")
        rc, origin, err = _run(["git", "-C", str(target), "remote", "get-url", "origin"], timeout=20)
        if rc != 0 or origin.strip().rstrip("/") not in {expected_url, repository_url.rstrip("/")}:
            raise PermissionError("Existing checkout origin does not match the approved GitHub repository.")
        rc, status, err = _run(["git", "-C", str(target), "status", "--porcelain", "--untracked-files=all"], timeout=20)
        if rc != 0 or status.strip():
            raise RuntimeError("Existing repository has local modifications. Commit or back them up before updating.")
        _validate_git_working_tree(target)
        _validate_git_tree(target, "HEAD")
        proc = subprocess.run(["git", "-C", str(target), "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "fetch", "--no-tags", "origin", branch], capture_output=True, text=True, timeout=120, env=env, shell=False)
        if proc.returncode != 0:
            return {"ok": False, "stage": "fetch", "stderr": _redact(proc.stderr)}
        _validate_git_tree(target, "FETCH_HEAD")
        proc = subprocess.run(["git", "-C", str(target), "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "merge", "--ff-only", "FETCH_HEAD"], capture_output=True, text=True, timeout=120, env=env, shell=False)
        if proc.returncode != 0:
            return {"ok": False, "stage": "fast_forward", "stderr": _redact(proc.stderr)}
        mode = "updated"
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "clone", "--no-checkout", "--depth", "1", "--single-branch", "--branch", branch, expected_url, str(target)], capture_output=True, text=True, timeout=180, env=env, shell=False)
        if proc.returncode != 0:
            return {"ok": False, "stage": "clone", "stderr": _redact(proc.stderr)}
        _validate_git_tree(target, "HEAD")
        checkout = subprocess.run(["git", "-C", str(target), "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "checkout", "--force", branch], capture_output=True, text=True, timeout=120, env=env, shell=False)
        if checkout.returncode != 0:
            return {"ok": False, "stage": "checkout", "stderr": _redact(checkout.stderr)}
        mode = "cloned"
    rc, commit, err = _run(["git", "-C", str(target), "rev-parse", "--short", "HEAD"], timeout=15)
    return {"ok": rc == 0, "mode": mode, "repository": expected_url, "branch": branch, "target_directory": str(target), "commit": commit.strip(), "note": "Source synchronized only. No package install, build, service restart or website publication was performed."}


@mcp.tool(meta=TOOL_AUTH_META)
def configure_github_autodeploy(repository_url: str, branch: str, target_directory: str, approval_code: str = "") -> dict[str, object]:
    """Register one public GitHub repository/branch for signed push-webhook fast-forward sync. Requires local webhook secret file and exact approval; no build command is accepted."""
    match = re.fullmatch(r"https://github\.com/([A-Za-z0-9_.-]{1,100})/([A-Za-z0-9_.-]{1,100})(?:\.git)?", repository_url.rstrip("/"))
    if not match or match.group(1) in {".", ".."} or match.group(2) in {".", ".."}:
        raise ValueError("Only a public GitHub HTTPS repository URL is supported.")
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", branch) or branch.startswith("-") or ".." in branch.split("/"):
        raise ValueError("Invalid branch name.")
    target = _resolve_path(target_directory, write=True)
    if not (str(target).startswith("/srv/zevix/") or str(target).startswith("/var/www/")):
        raise PermissionError("Auto-deploy target must be inside /srv/zevix/<project> or /var/www/<site>.")
    if not GITHUB_WEBHOOK_SECRET.is_file() or GITHUB_WEBHOOK_SECRET.is_symlink() or GITHUB_WEBHOOK_SECRET.stat().st_uid != 0 or GITHUB_WEBHOOK_SECRET.stat().st_mode & 0o077:
        raise PermissionError("Create /root/.zevix-vps-manager/github-webhook-secret locally with a random secret and chmod 600 before enabling auto-deploy.")
    config = {"enabled": True, "repository_url": repository_url.rstrip("/"), "full_name": f"{match.group(1)}/{match.group(2)}", "branch": branch, "target_directory": str(target)}
    details = _canonical_details(config)
    if not _approved_feature("configure_github_autodeploy", "github-autodeploy", details, approval_code):
        raise PermissionError("Request approval for this exact GitHub repository, branch and directory first.")
    _save_json_file(GITHUB_DEPLOY_CONFIG, config)
    return {"ok": True, "repository": config["full_name"], "branch": branch, "target_directory": str(target), "webhook_path": "/github/webhook", "webhook_event": "push", "note": "The webhook only performs a verified fast-forward Git sync. It does not run build scripts, install dependencies, restart services or run repository-supplied commands."}


@mcp.tool(meta=TOOL_AUTH_META)
def get_github_autodeploy_status() -> dict[str, object]:
    """Show the configured GitHub auto-deploy repository and branch without reading or returning the webhook secret."""
    config = _load_json_file(GITHUB_DEPLOY_CONFIG, {"enabled": False})
    return {k: v for k, v in config.items() if k != "secret"} | {"secret_file_present": GITHUB_WEBHOOK_SECRET.is_file(), "webhook_secret_exposed": False}


def _sync_github_webhook(payload: dict) -> dict[str, object]:
    config = _load_json_file(GITHUB_DEPLOY_CONFIG, {})
    if not config.get("enabled"):
        return {"ok": False, "message": "GitHub auto-deploy is not configured."}
    repo = payload.get("repository") or {}
    if repo.get("full_name", "").lower() != str(config.get("full_name", "")).lower():
        return {"ok": False, "message": "Repository does not match configured allowlist."}
    expected_ref = "refs/heads/" + str(config.get("branch", ""))
    if payload.get("ref") != expected_ref:
        return {"ok": True, "ignored": True, "message": "Push was for a different branch."}
    if payload.get("deleted") is True:
        return {"ok": False, "message": "Branch deletion events are not deployed."}
    target = _resolve_path(str(config["target_directory"]), write=True)
    repository_url = str(config["repository_url"])
    branch = str(config["branch"])
    env = _command_env()
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https"})
    expected_url = repository_url if repository_url.endswith(".git") else repository_url + ".git"
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "clone", "--no-checkout", "--depth", "1", "--single-branch", "--branch", branch, expected_url, str(target)], capture_output=True, text=True, timeout=180, env=env, shell=False)
        if proc.returncode:
            return {"ok": False, "stage": "clone", "stderr": _redact(proc.stderr)}
        _validate_git_tree(target, "HEAD")
        checkout = subprocess.run(["git", "-C", str(target), "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "checkout", "--force", branch], capture_output=True, text=True, timeout=120, env=env, shell=False)
        if checkout.returncode:
            return {"ok": False, "stage": "checkout", "stderr": _redact(checkout.stderr)}
    else:
        if not (target / ".git").is_dir():
            return {"ok": False, "message": "Auto-deploy directory exists but is not a Git checkout; refusing overwrite."}
        rc, origin, err = _run(["git", "-C", str(target), "remote", "get-url", "origin"], timeout=15)
        if rc or origin.strip().rstrip("/") not in {expected_url, repository_url.rstrip("/")}:
            return {"ok": False, "message": "Git origin mismatch; refusing sync."}
        rc, status, err = _run(["git", "-C", str(target), "status", "--porcelain", "--untracked-files=all"], timeout=15)
        if rc or status.strip():
            return {"ok": False, "message": "Local changes detected; refusing automatic update."}
        _validate_git_working_tree(target)
        _validate_git_tree(target, "HEAD")
        proc = subprocess.run(["git", "-C", str(target), "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "fetch", "--no-tags", "origin", branch], capture_output=True, text=True, timeout=120, env=env, shell=False)
        if proc.returncode:
            return {"ok": False, "stage": "fetch", "stderr": _redact(proc.stderr)}
        _validate_git_tree(target, "FETCH_HEAD")
        proc = subprocess.run(["git", "-C", str(target), "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "merge", "--ff-only", "FETCH_HEAD"], capture_output=True, text=True, timeout=120, env=env, shell=False)
        if proc.returncode:
            return {"ok": False, "stage": "fast_forward", "stderr": _redact(proc.stderr)}
    rc, commit, err = _run(["git", "-C", str(target), "rev-parse", "--short", "HEAD"], timeout=15)
    return {"ok": rc == 0, "commit": commit.strip(), "target_directory": str(target), "note": "Verified Git source sync completed. No repository build script or service restart was executed."}


@mcp.tool(meta=TOOL_AUTH_META)
def list_registered_vps() -> list[dict[str, object]]:
    """List configured secondary VPS aliases and connection metadata; never returns private keys."""
    config = _load_json_file(REMOTE_TARGETS_FILE, {"targets": {}})
    return [{"alias": alias, **{k: v for k, v in target.items() if k not in {"identity_file"}} , "identity_file_configured": True} for alias, target in config.get("targets", {}).items()]


@mcp.tool(meta=TOOL_AUTH_META)
def register_remote_vps(alias: str, hostname: str, username: str, port: int = 22, approval_code: str = "") -> dict[str, object]:
    """Register an additional user-owned VPS for fixed read-only SSH inventory. Requires user's SSH key and independently verified host key already installed locally, plus exact approval."""
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{1,30}", alias):
        raise ValueError("Alias must be 2-31 letters, digits, underscore or hyphen, starting with a letter.")
    host = _public_host(hostname)
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", username):
        raise ValueError("Invalid SSH username.")
    port = int(port)
    if port < 1 or port > 65535:
        raise ValueError("SSH port must be between 1 and 65535.")
    identity = SSH_KEYS_DIR / alias
    if not identity.is_file() or identity.is_symlink():
        raise FileNotFoundError(f"Upload the private key for this alias by SFTP to {identity}; do not send it in chat.")
    if identity.stat().st_uid != 0:
        raise PermissionError("SSH identity file must be owned by root inside the ZEVIX state directory.")
    if not KNOWN_HOSTS_FILE.is_file() or KNOWN_HOSTS_FILE.is_symlink():
        raise FileNotFoundError(f"First add and independently verify this host key in {KNOWN_HOSTS_FILE}.")
    if not shutil.which("ssh-keygen") or not shutil.which("ssh"):
        raise RuntimeError("OpenSSH client tools are not installed.")
    if KNOWN_HOSTS_FILE.stat().st_uid != 0 or KNOWN_HOSTS_FILE.stat().st_mode & 0o077:
        raise PermissionError("known_hosts file must be root-owned and mode 0600 or stricter.")
    known_hosts_lookup = host if port == 22 else f"[{host}]:{port}"
    rc, found, err = _run(["ssh-keygen", "-F", known_hosts_lookup, "-f", str(KNOWN_HOSTS_FILE)], timeout=10)
    if rc != 0 or not found.strip():
        raise PermissionError("No verified known_hosts entry found for this hostname. Verify its fingerprint out-of-band before registration.")
    candidate = {"hostname": host, "username": username, "port": port, "identity_file": str(identity), "known_hosts_file": str(KNOWN_HOSTS_FILE)}
    details = _canonical_details({"alias": alias, **candidate})
    if not _approved_feature("register_remote_vps", alias, details, approval_code):
        raise PermissionError("Request approval for this VPS alias, host, port and user first.")
    os.chmod(identity, 0o600)
    with ADVANCED_LOCK:
        config = _load_json_file(REMOTE_TARGETS_FILE, {"targets": {}})
        config.setdefault("targets", {})[alias] = candidate
        _save_json_file(REMOTE_TARGETS_FILE, config)
    return {"ok": True, "alias": alias, "hostname": host, "username": username, "port": port, "identity_file_configured": True, "host_key_verification": "strict"}


@mcp.tool(meta=TOOL_AUTH_META)
def remove_remote_vps(alias: str, approval_code: str = "") -> dict[str, object]:
    """Remove a secondary VPS alias without deleting its SSH key. Requires exact approval."""
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{1,30}", alias):
        raise ValueError("Invalid alias.")
    details = _canonical_details({"alias": alias})
    if not _approved_feature("remove_remote_vps", alias, details, approval_code):
        raise PermissionError("Request approval to remove this secondary VPS alias first.")
    with ADVANCED_LOCK:
        config = _load_json_file(REMOTE_TARGETS_FILE, {"targets": {}})
        removed = config.setdefault("targets", {}).pop(alias, None)
        _save_json_file(REMOTE_TARGETS_FILE, config)
    return {"ok": bool(removed), "alias": alias, "ssh_key_deleted": False}


@mcp.tool(meta=TOOL_AUTH_META)
def check_registered_vps(alias: str) -> dict[str, object]:
    """Run a fixed read-only uname/OS check over strict-host-key SSH to one registered VPS alias; no arbitrary remote command is accepted."""
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{1,30}", alias):
        raise ValueError("Invalid alias.")
    config = _load_json_file(REMOTE_TARGETS_FILE, {"targets": {}})
    target = config.get("targets", {}).get(alias)
    if not target:
        raise KeyError("Unknown VPS alias. Register it first.")
    ssh = shutil.which("ssh")
    if not ssh:
        raise RuntimeError("OpenSSH client is unavailable.")
    argv = [ssh, "-F", os.devnull, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "IdentitiesOnly=yes", "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no", "-o", "PreferredAuthentications=publickey", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "ConnectTimeout=8", "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UserKnownHostsFile=" + str(KNOWN_HOSTS_FILE), "-i", str(SSH_KEYS_DIR / alias), "-p", str(int(target["port"])), f"{target['username']}@{target['hostname']}", "uname -a"]
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=15, env=_command_env(), shell=False)
    return {"ok": proc.returncode == 0, "alias": alias, "hostname": target["hostname"], "stdout": _redact(proc.stdout), "stderr": _redact(proc.stderr), "exit_code": proc.returncode, "mode": "fixed read-only SSH command; StrictHostKeyChecking=yes"}


DASHBOARD_EDIT_ROOTS = [Path("/var/www"), Path("/srv/zevix")]
DASHBOARD_MAX_EDIT_BYTES = 128 * 1024


async def _dashboard_json_body(request, limit: int = DASHBOARD_MAX_EDIT_BYTES + 8192) -> dict:
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > limit:
            raise ValueError("Request body is too large.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Request body must be valid UTF-8 JSON.") from exc
    if not isinstance(payload, dict):
        raise ValueError("JSON body must be an object.")
    return payload


def _dashboard_edit_target(raw_path: str) -> Path:
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        raise ValueError("Use an absolute project path.")
    for component in (candidate, *candidate.parents):
        if component.is_symlink():
            raise PermissionError("Symbolic-link paths cannot be edited from the dashboard.")
    target = _resolve_path(raw_path, write=True)
    if not _path_is_within(target, DASHBOARD_EDIT_ROOTS):
        raise PermissionError("Dashboard editing is limited to /var/www and /srv/zevix project folders.")
    blocked_parts = {".git", "node_modules", ".venv", "venv", ".next", "vendor", "__pycache__"}
    if any(part in blocked_parts or part.startswith(".env") for part in target.parts):
        raise PermissionError("Hidden source-control, dependency and environment folders cannot be edited in the dashboard.")
    if target.name.startswith("."):
        raise PermissionError("Hidden files cannot be edited in the dashboard.")
    return target


@mcp.custom_route("/dashboard", methods=["GET"])
async def dashboard_page(_request):
    """Serve the ZEVIX Cloud control-panel UI; privileged data remains behind bearer auth."""
    dashboard_asset = Path(__file__).resolve().with_name("dashboard.html")
    try:
        html = dashboard_asset.read_text(encoding="utf-8")
    except OSError:
        return HTMLResponse("ZEVIX dashboard asset is not installed.", status_code=503, headers={"Cache-Control": "no-store"})
    nonce = secrets.token_urlsafe(18)
    if html.count("<script>") != 1:
        return HTMLResponse("Dashboard security template check failed.", status_code=503, headers={"Cache-Control": "no-store"})
    html = html.replace("<script>", f'<script nonce="{nonce}">', 1)
    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "Strict-Transport-Security": "max-age=31536000",
        },
    )


@mcp.custom_route("/dashboard/data", methods=["GET"])
async def dashboard_data(_request):
    hosting = get_hosting_inventory()
    raw_sockets = list_listening_ports()
    socket_summary = []
    for line in raw_sockets.splitlines()[1:100]:
        parts = line.split()
        if len(parts) < 5:
            continue
        endpoint = parts[4]
        port_match = re.search(r":(\d+)$", endpoint)
        if port_match:
            socket_summary.append({"protocol": parts[0][:8], "state": parts[1][:16], "port": int(port_match.group(1))})
    _append_audit_event("dashboard.data.view", "ok", "owner-console")
    return JSONResponse({
        "version": "0.3.6",
        "overview": get_server_overview(),
        "resources": get_resource_metrics(),
        "runtimes": get_runtime_capabilities(),
        "hosting": hosting,
        "network": {"listeners": socket_summary, "listener_status": "available" if socket_summary else "unavailable_or_empty", "nginx_configuration": check_nginx_configuration()},
        "audit_summary": {"available": True, "retention_limit": AUDIT_MAX_EVENTS},
        "uptime": get_uptime_status(),
        "backups": {"schedule": get_backup_schedule(), "archives": list_backup_archives()},
        "firewall": get_firewall_status(),
        "databases": get_database_inventory(),
        "github_autodeploy": get_github_autodeploy_status(),
        "secondary_vps": list_registered_vps(),
        "platform_integrations": {
            "google_login": "not_configured",
            "fampay_email_reconciliation": "manual_review_only",
            "payment_gateway": "not_configured",
            "compute_provider": "not_configured",
            "customer_isolation": "not_enabled",
        },
    }, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/dashboard/terminal", methods=["POST"])
async def dashboard_terminal(request):
    """Admin-only, read-only diagnostic console; no shell, chaining, or mutation."""
    try:
        payload = await _dashboard_json_body(request, limit=4096)
        command = payload.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > 1200:
            raise ValueError("Enter one command of at most 1,200 characters.")
        blocked = _blocked_command(command)
        if blocked:
            _append_audit_event("terminal.command", "blocked", "policy")
            return JSONResponse({"ok": False, "blocked": True, "message": blocked}, status_code=400, headers={"Cache-Control": "no-store"})
        if not _is_readonly_command(command):
            _append_audit_event("terminal.command", "blocked", "allowlist")
            return JSONResponse({"ok": False, "blocked": True, "message": "The web terminal allows read-only diagnostics only. Use the approval workflow for a reviewed change."}, status_code=403, headers={"Cache-Control": "no-store"})
        argv = shlex.split(command)
        rc, out, err = _run(argv, timeout=20)
        _append_audit_event("terminal.command", "success" if rc == 0 else "error", Path(argv[0]).name)
        return JSONResponse({"ok": rc == 0, "exit_code": rc, "stdout": out, "stderr": err, "mode": "read-only"}, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/dashboard/files", methods=["GET"])
async def dashboard_files(request):
    raw = request.query_params.get("path", "/var/www")
    try:
        target = _dashboard_edit_target(raw)
        if not target.exists() or not target.is_dir():
            raise ValueError("Folder does not exist or is not a directory.")
        entries = []
        for entry in sorted(target.iterdir(), key=lambda item: item.name.lower())[:MAX_DIRECTORY_ENTRIES]:
            if entry.name.startswith(".") or entry.is_symlink():
                continue
            entries.append(_entry_summary(entry))
        return JSONResponse({"path": str(target), "entries": entries, "editable_roots": ["/var/www", "/srv/zevix"]}, headers={"Cache-Control": "no-store"})
    except (OSError, ValueError, PermissionError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/dashboard/file", methods=["GET"])
async def dashboard_file(request):
    raw = request.query_params.get("path", "")
    try:
        if Path(raw).is_symlink():
            raise PermissionError("Symbolic links cannot be edited from the dashboard.")
        target = _dashboard_edit_target(raw)
        if not target.exists() or not target.is_file():
            raise ValueError("File does not exist or is not a regular file.")
        if target.stat().st_size > DASHBOARD_MAX_EDIT_BYTES:
            raise ValueError("File is too large for the web editor; use SFTP.")
        content = target.read_text(encoding="utf-8")
        if _contains_secret_material(content):
            raise PermissionError("This file appears to contain secrets; dashboard editing is blocked. Use a secure local editor.")
        return JSONResponse({"path": str(target), "content": _redact(content), "bytes": target.stat().st_size}, headers={"Cache-Control": "no-store"})
    except (OSError, UnicodeDecodeError, ValueError, PermissionError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/dashboard/file/approve", methods=["POST"])
async def dashboard_file_approve(request):
    """Prepare a one-use, five-minute approval after showing an exact file diff in the admin UI."""
    try:
        payload = await _dashboard_json_body(request)
        raw_path, content = payload.get("path"), payload.get("content")
        if not isinstance(raw_path, str) or not isinstance(content, str):
            raise ValueError("Path and text content are required.")
        if Path(raw_path).is_symlink():
            raise PermissionError("Symbolic links cannot be edited from the dashboard.")
        target = _dashboard_edit_target(raw_path)
        if len(content.encode("utf-8")) > DASHBOARD_MAX_EDIT_BYTES:
            raise ValueError("File content exceeds 128 KiB.")
        if _contains_secret_material(content):
            raise PermissionError("Secret-like values detected. Keep credentials out of the editor and create secret files locally.")
        before = ""
        if target.exists():
            if not target.is_file() or target.stat().st_size > DASHBOARD_MAX_EDIT_BYTES:
                raise ValueError("Only regular files up to 128 KiB can be edited.")
            before = target.read_text(encoding="utf-8")
            if _contains_secret_material(before):
                raise PermissionError("Existing file appears to contain secrets; dashboard editing is blocked.")
        diff = "\n".join(difflib.unified_diff(before.splitlines(), content.splitlines(), fromfile=str(target) + " (current)", tofile=str(target) + " (proposed)", lineterm=""))
        code = secrets.token_urlsafe(24)
        with APPROVALS_LOCK:
            APPROVALS[code] = {
                "action": "write_text_file", "target": str(target),
                "details_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "expires_at": time.time() + APPROVAL_TTL_SECONDS,
            }
        _append_audit_event("file.review", "approval_issued", str(target))
        return JSONResponse({"approval_code": code, "expires_in_seconds": APPROVAL_TTL_SECONDS, "diff": diff[:20000], "path": str(target)}, headers={"Cache-Control": "no-store"})
    except (OSError, UnicodeDecodeError, ValueError, PermissionError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/dashboard/file/save", methods=["POST"])
async def dashboard_file_save(request):
    """Save the exact reviewed file content using a single-use approval."""
    try:
        payload = await _dashboard_json_body(request)
        raw_path, content, code = payload.get("path"), payload.get("content"), payload.get("approval_code")
        if not isinstance(raw_path, str) or not isinstance(content, str) or not isinstance(code, str):
            raise ValueError("Path, content and approval code are required.")
        target = _dashboard_edit_target(raw_path)
        if len(content.encode("utf-8")) > DASHBOARD_MAX_EDIT_BYTES:
            raise ValueError("File content exceeds 128 KiB.")
        result = write_text_file(str(target), content, code)
        _append_audit_event("file.save", "success" if result.get("ok") else "rejected", str(target))
        return JSONResponse(result, status_code=200 if result.get("ok") else 400, headers={"Cache-Control": "no-store"})
    except (OSError, UnicodeDecodeError, ValueError, PermissionError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/dashboard/logs", methods=["GET"])
async def dashboard_logs(request):
    """Return bounded, redacted owner bridge logs only; never expose arbitrary file paths."""
    source = request.query_params.get("source", "server")
    if source not in {"server", "tunnel"}:
        return JSONResponse({"error": "invalid_log_source"}, status_code=400, headers={"Cache-Control": "no-store"})
    try:
        limit = max(1, min(int(request.query_params.get("lines", "100")), 200))
    except (TypeError, ValueError):
        limit = 100
    log_root = Path(os.environ.get("ZEVIX_LOG_DIR", "/var/log/zevix-vps-manager"))
    try:
        root_info = log_root.lstat()
    except OSError:
        return JSONResponse({"error": "log_store_unavailable"}, status_code=503, headers={"Cache-Control": "no-store"})
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != 0 or (root_info.st_mode & 0o077):
        return JSONResponse({"error": "log_store_unavailable"}, status_code=503, headers={"Cache-Control": "no-store"})
    log_path = log_root / (source + ".log")
    try:
        fd = os.open(log_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or (info.st_mode & 0o077):
                raise PermissionError("Log file permissions are not acceptable.")
            read_from = max(0, info.st_size - 512 * 1024)
            os.lseek(fd, read_from, os.SEEK_SET)
            raw = bytearray()
            while len(raw) < 512 * 1024:
                chunk = os.read(fd, min(65536, 512 * 1024 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            if read_from and b"\n" in raw:
                raw = bytearray(bytes(raw).split(b"\n", 1)[1])
        finally:
            os.close(fd)
        lines = bytes(raw).decode("utf-8", "replace").splitlines()[-limit:]
        cleaned = []
        for line in lines:
            line = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line)
            line = _redact(line)
            line = re.sub(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])", "[IP REDACTED]", line)
            def _mask_ipv6(match):
                candidate = match.group(0)
                try:
                    return "[IP REDACTED]" if ipaddress.ip_address(candidate).version == 6 else candidate
                except ValueError:
                    return candidate
            line = re.sub(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Fa-f:])", _mask_ipv6, line)
            cleaned.append(line[:1000])
        _append_audit_event("logs.view", "ok", source)
        return JSONResponse({"source": source, "lines": cleaned, "count": len(cleaned), "redaction": "common secrets and IPv4/IPv6 address literals"}, headers={"Cache-Control": "no-store"})
    except FileNotFoundError:
        return JSONResponse({"source": source, "lines": [], "count": 0, "message": "No log file is available yet."}, headers={"Cache-Control": "no-store"})
    except (OSError, PermissionError, ValueError):
        return JSONResponse({"error": "log_store_unavailable"}, status_code=503, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/dashboard/audit", methods=["GET"])
async def dashboard_audit(request):
    """Return bounded, secret-free owner-console activity."""
    try:
        limit = int(request.query_params.get("limit", "100"))
    except (TypeError, ValueError):
        limit = 100
    events = _read_audit_events(limit)
    return JSONResponse({"events": events, "count": len(events), "retention_limit": AUDIT_MAX_EVENTS}, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/github/webhook", methods=["POST"])
async def github_webhook(request):
    body_buffer = bytearray()
    async for chunk in request.stream():
        body_buffer.extend(chunk)
        if len(body_buffer) > 1024 * 1024:
            return JSONResponse({"ok": False, "error": "payload too large"}, status_code=413)
    body = bytes(body_buffer)
    if not GITHUB_WEBHOOK_SECRET.is_file() or GITHUB_WEBHOOK_SECRET.is_symlink() or GITHUB_WEBHOOK_SECRET.stat().st_uid != 0 or GITHUB_WEBHOOK_SECRET.stat().st_mode & 0o077:
        return JSONResponse({"ok": False, "error": "webhook not configured"}, status_code=404)
    secret = GITHUB_WEBHOOK_SECRET.read_bytes().strip()
    supplied = request.headers.get("x-hub-signature-256", "")
    expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    if not supplied or not hmac.compare_digest(supplied, expected):
        return JSONResponse({"ok": False, "error": "invalid signature"}, status_code=401)
    if request.headers.get("x-github-event", "") != "push":
        return JSONResponse({"ok": True, "ignored": True, "reason": "only push events are handled"})
    try:
        payload = json.loads(body.decode("utf-8"))
        def _locked_sync():
            with GITHUB_DEPLOY_LOCK:
                return _sync_github_webhook(payload)
        result = await asyncio.to_thread(_locked_sync)
        return JSONResponse(result, status_code=200 if result.get("ok") else 409)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}, status_code=400)


@mcp.custom_route("/health", methods=["GET"])
async def health(_request):
    return JSONResponse({"status": "ok", "service": "zevix-vps-manager", "version": "0.3.6"})


register_oauth_routes(mcp)
register_platform_routes(mcp)
app = mcp.streamable_http_app()
app.add_middleware(OAuthBearerMiddleware)

if __name__ == "__main__":
    threading.Thread(target=_backup_worker, name="zevix-backup-scheduler", daemon=True).start()
    threading.Thread(target=_uptime_worker, name="zevix-uptime-monitor", daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning", access_log=False)
