"""
services/api_pool.py
Manages up to 40 API keys for a single AI provider (see config.py:
GOOGLE_API_KEY_1..40 / GROQ_API_KEY_1..40) for reliability/failover ONLY.
This does not and must not be used to bypass a provider's quotas, rate
limits, or billing/ToS — it just picks a healthy key at random so one
exhausted/cooling-down/invalid key doesn't take moderation offline.
Nothing below is hardcoded to any particular count: the pool just works
with however many keys config.py hands it.

Provider-specific key-format checking is intentionally pluggable (see
`format_check`/`format_hint`/`provider_name` below) rather than
hardcoded, because different providers use very different credential
shapes (e.g. Google's now-deprecated "AIza..." keys vs. its newer,
incompatible "AQ." Authentication Keys, vs. Groq's "gsk_..." keys) and
we don't want every future migration to require touching this file.
"""
from __future__ import annotations
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Callable

logger = logging.getLogger("api_pool")

# Markers that mean "this credential will never work, stop retrying it and
# surface it as unhealthy immediately" — as opposed to markers that mean
# "this is a momentary blip, cooldown and try again later" (see
# ai_moderation.py's _RETRYABLE_MARKERS for the latter).
_PERMANENT_FAILURE_MARKERS = (
    "API_KEY_INVALID",
    "PERMISSION_DENIED",
    "UNAUTHENTICATED",
    "ACCESS_TOKEN_TYPE_UNSUPPORTED",
    "invalid_api_key",
    "401",
)


def _is_permanent_failure(error: str) -> bool:
    return any(marker in error for marker in _PERMANENT_FAILURE_MARKERS)


def is_valid_gemini_key_format(key: str) -> bool:
    """Best-effort check for Google's standard Generative Language API key
    shape. Real (legacy) keys start with 'AIza'. Google now issues a newer
    'AQ.' Authentication Key instead, which is a different, incompatible
    credential type — this returns False for those so callers can warn/flag
    before ever making a network call."""
    return key.startswith("AIza")


def is_valid_groq_key_format(key: str) -> bool:
    """Best-effort check for a Groq API key shape (they start with 'gsk_')."""
    return key.startswith("gsk_")


def _accept_any_format(_key: str) -> bool:
    return True


@dataclass
class KeyStatus:
    key: str
    healthy: bool = True
    cooldown_until: float = 0.0
    last_success: float | None = None
    last_error: str | None = None
    valid_format: bool = field(default=True)

    def label(self) -> str:
        # never expose the actual key
        return f"key_ending_{self.key[-4:]}" if len(self.key) >= 4 else "key_***"


class ApiKeyPool:
    def __init__(
        self,
        keys: list[str],
        provider_name: str = "Google",
        format_check: Callable[[str], bool] = is_valid_gemini_key_format,
        format_hint: str = "'AIza...'",
    ):
        self._statuses: list[KeyStatus] = [
            KeyStatus(key=k, valid_format=format_check(k)) for k in keys
        ]
        bad_format = [s for s in self._statuses if not s.valid_format]
        if bad_format:
            logger.error(
                "%d of %d configured %s API key(s) are NOT in the standard "
                "%s format. Those keys WILL fail every request with a 401 — "
                "this is a hard rejection from the provider, not something "
                "retries can fix. Replace them with correctly-formatted keys. "
                "Affected: %s",
                len(bad_format),
                len(self._statuses),
                provider_name,
                format_hint,
                ", ".join(s.label() for s in bad_format),
            )

    def has_keys(self) -> bool:
        return len(self._statuses) > 0

    def get_available_key(self, exclude: "KeyStatus | None" = None) -> KeyStatus | None:
        now = time.time()
        available = [
            s for s in self._statuses
            if s.healthy and s.cooldown_until <= now and s is not exclude
        ]
        if not available:
            return None
        return random.choice(available)

    def report_success(self, status: KeyStatus) -> None:
        status.healthy = True
        status.cooldown_until = 0.0
        status.last_success = time.time()
        status.last_error = None

    def report_failure(self, status: KeyStatus, error: str, cooldown_seconds: int = 60) -> None:
        status.last_error = error
        status.cooldown_until = time.time() + cooldown_seconds
        # After repeated cooldowns in a row it stays "healthy" but cooling;
        # only mark unhealthy on clearly permanent errors (invalid key, or
        # an auth-type rejection like the AQ.-format 401s described above).
        # These will never succeed on retry, so there's no point leaving
        # them "healthy but cooling down" — that just wastes a retry/timeout
        # budget on every future request.
        if _is_permanent_failure(error):
            status.healthy = False

    def health_report(self) -> dict:
        now = time.time()
        bad_format_count = sum(1 for s in self._statuses if not s.valid_format)
        return {
            "configured_keys": len(self._statuses),
            "healthy": sum(1 for s in self._statuses if s.healthy and s.cooldown_until <= now),
            "cooldown": sum(1 for s in self._statuses if s.cooldown_until > now),
            "unhealthy": sum(1 for s in self._statuses if not s.healthy),
            "wrong_format": bad_format_count,
            "keys": [
                {
                    "label": s.label(),
                    "healthy": s.healthy,
                    "valid_format": s.valid_format,
                    "cooldown_remaining": max(0, round(s.cooldown_until - now)),
                    "last_success": s.last_success,
                    "last_error": s.last_error,
                }
                for s in self._statuses
            ],
        }
