"""Deterministic participant-name filtering.

Local checks are conservative. Uncertain language is delegated to AI/manual
review; this module must not permanently ban Telegram accounts.
"""
from __future__ import annotations
import re
import unicodedata
from pathlib import Path

FILTER_DIR = Path(__file__).resolve().parents[1] / "filters"
BLOCKED_FILE = FILTER_DIR / "blocked_names.txt"
SEVERE_FILE = FILTER_DIR / "permanent_ban_names.txt"

URL_RE = re.compile(r"(?:https?://|www\.)|(?:t\.me/|telegram\.me/)", re.I)
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
HANDLE_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_]{4,}")
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{7,}\d)(?!\w)")


class NameFilter:
    def __init__(self, blocked_file: Path = BLOCKED_FILE, severe_file: Path = SEVERE_FILE):
        self.blocked_file = Path(blocked_file)
        self.severe_file = Path(severe_file)
        self._blocked: set[str] = set()
        self._severe: dict[str, str] = {}
        self.reload()

    @staticmethod
    def normalize(value: str) -> str:
        value = unicodedata.normalize("NFKC", value).casefold()
        value = "".join(ch for ch in value if unicodedata.category(ch) not in {"Cf", "Cc"})
        value = re.sub(r"\s+", " ", value).strip()
        return value

    def reload(self) -> int:
        self._blocked.clear()
        self._severe.clear()
        if self.blocked_file.exists():
            for line in self.blocked_file.read_text(encoding="utf-8").splitlines():
                term = self.normalize(line)
                if term and not term.startswith("#"):
                    self._blocked.add(term)
        if self.severe_file.exists():
            for line in self.severe_file.read_text(encoding="utf-8").splitlines():
                raw = line.strip()
                if not raw or raw.startswith("#"):
                    continue
                term, sep, category = raw.partition("|")
                term = self.normalize(term)
                if term:
                    self._severe[term] = category.strip() if sep else "high_risk"
        return len(self._blocked) + len(self._severe)

    def contains_link_or_contact(self, name: str) -> bool:
        return bool(URL_RE.search(name) or EMAIL_RE.search(name) or HANDLE_RE.search(name) or PHONE_RE.search(name))

    def is_blocked(self, name: str) -> bool:
        normalized = self.normalize(name)
        return any(term in normalized for term in self._blocked)

    def severe_name_match(self, name: str) -> str | None:
        normalized = self.normalize(name)
        return next((term for term in self._severe if term and term in normalized), None)

    def permanent_ban_match(self, name: str) -> str | None:
        # Compatibility alias only. The caller rejects this entry; it does not ban the account.
        return self.severe_name_match(name)

    def category_for_match(self, matched_term: str) -> str:
        return self._severe.get(self.normalize(matched_term), "high_risk")

    def add(self, term: str) -> None:
        normalized = self.normalize(term)
        if not normalized:
            raise ValueError("Blocked term cannot be empty")
        self._blocked.add(normalized)
        self.blocked_file.parent.mkdir(parents=True, exist_ok=True)
        self.blocked_file.write_text("\n".join(sorted(self._blocked)) + "\n", encoding="utf-8")

    def remove(self, term: str) -> bool:
        normalized = self.normalize(term)
        if normalized not in self._blocked:
            return False
        self._blocked.remove(normalized)
        self.blocked_file.write_text("\n".join(sorted(self._blocked)) + ("\n" if self._blocked else ""), encoding="utf-8")
        return True

    def stats(self) -> dict:
        return {"blocked_terms": len(self._blocked), "severe_terms": len(self._severe)}
