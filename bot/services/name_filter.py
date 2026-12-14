"""Local, offline participant-name checks.

The filter intentionally does not rely on a giant public keyword dictionary.
It provides deterministic URL/contact detection and normalizes text before
checking the project's existing local rule files. Multilingual semantic
classification is performed by Groq GPT-OSS-Safeguard in ai_moderation.py.
"""
from __future__ import annotations

import html
import re
import unicodedata
from urllib.parse import unquote

BLOCKED_NAMES_PATH = "filters/blocked_names.txt"
PERMANENT_BAN_NAMES_PATH = "filters/permanent_ban_names.txt"  # legacy filename; no account bans are applied

# Cross-script visual confusables. This is not a transliterator: names written
# in Hindi, Urdu, Arabic, Cyrillic, CJK and other scripts remain intact.
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y",
    "х": "x", "і": "i", "ј": "j", "ѕ": "s", "ӏ": "l", "ԁ": "d",
    "м": "m", "т": "t", "в": "b", "к": "k", "н": "h",
    "α": "a", "ο": "o", "ρ": "p", "ε": "e", "ι": "i", "κ": "k",
    "τ": "t", "χ": "x", "ν": "v", "υ": "y",
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ئ": "ي", "ؤ": "و",
})
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s",
                       "7": "t", "8": "b", "9": "g", "$": "s"})

# URL detection is intentionally separate from normalization because dots,
# slashes and @ markers are meaningful for URLs but are separators for words.
_COMMON_TLDS = (
    "com", "org", "net", "edu", "gov", "mil", "int", "info", "biz", "name",
    "online", "site", "shop", "store", "app", "dev", "tech", "cloud", "link",
    "click", "live", "top", "xyz", "me", "gg", "tv", "io", "ai", "co",
    "in", "uk", "us", "ca", "au", "de", "fr", "ru", "cn", "jp", "br", "eu",
    "ly", "to", "fm", "pro", "club", "page", "website", "space", "world",
)
_TLD_PATTERN = "|".join(sorted(_COMMON_TLDS, key=len, reverse=True))
_URL_PATTERNS = (
    re.compile(r"(?i)\b(?:https?|hxxps?)\s*[:：]\s*/\s*/"),
    re.compile(r"(?i)\bwww\s*[.]\s*[a-z0-9-]+"),
    re.compile(r"(?i)\b(?:t|telegram)\s*[.]\s*(?:me|dog)\b"),
    re.compile(r"(?i)\bdiscord\s*[.]\s*gg\b"),
    re.compile(r"(?i)\bwa\s*[.]\s*me\b"),
    re.compile(r"(?i)\b(?:tg|https?)\s*:\s*/\s*/"),
    re.compile(rf"(?i)(?<![a-z0-9_-])[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?\s*[.]\s*(?:{_TLD_PATTERN}|xn--[a-z0-9-]{{2,}})(?:\s*(?:/|\?|#|$|\b))"),
    re.compile(r"(?i)(?<![\w.+-])[a-z0-9._%+-]{1,64}@[a-z0-9.-]+\.[a-z]{2,}(?![\w.-])"),
    re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?(?!\d)"),
    re.compile(r"(?u)(?<!\w)@[\w.]{3,32}(?!\w)"),
    # Punycode internationalized domains are covered here; native-script
    # domains without URL punctuation are left to semantic AI/manual review
    # to avoid mistaking legitimate surnames for domains.
)


def _strip_invisible(text: str) -> str:
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", html.unescape(unquote(str(text or ""))))
    text = _strip_invisible(text)
    text = text.replace("\u3002", ".").replace("\uff0e", ".").replace("\u2024", ".")
    return re.sub(r"\s+", " ", text.strip().casefold().translate(_CONFUSABLES))


def _normalize_rule_text(text: str) -> str:
    """Normalize punctuation, repeated letters and common lookalikes.

    Indic combining marks are preserved; removing vowel signs/virama can
    change the meaning of a name in those scripts. Latin accents and Arabic
    harakat are normalized for matching. Unknown scripts are passed to AI.
    """
    text = _normalize(text)
    text = re.sub(r"([a-z])\1{2,}", lambda match: match.group(1) * 2, text)
    text = re.sub(r"(?<=[\w])[0-9]+(?=$|[\W_])", " ", text, flags=re.UNICODE)
    text = text.translate(_LEET)
    decomposed = unicodedata.normalize("NFKD", text)
    indic_mark_scripts = (
        "DEVANAGARI", "BENGALI", "GURMUKHI", "GUJARATI", "ORIYA", "TAMIL",
        "TELUGU", "KANNADA", "MALAYALAM", "SINHALA", "THAI", "LAO",
        "TIBETAN", "MYANMAR", "KHMER",
    )
    kept: list[str] = []
    for ch in decomposed:
        if unicodedata.category(ch) == "Mn":
            name = unicodedata.name(ch, "")
            if not any(script in name for script in indic_mark_scripts):
                continue
        kept.append(ch)
    text = "".join(kept).replace("ـ", "")
    text = "".join(
        ch if (ch.isalnum() or unicodedata.category(ch).startswith("M")) else " "
        for ch in text
    )
    return re.sub(r"\s+", " ", text).strip()


def _url_probe(text: str) -> str:
    """Build normalized variants for ordinary, encoded and defanged links.

    These transformations are used only for detection. The submitted display
    name is preserved unchanged for the private moderation audit.
    """
    value = str(text or "")
    for _ in range(2):
        value = html.unescape(unquote(value))
    value = _normalize(value)
    value = value.replace("\\", "/")
    # Common defanging forms used to disguise a URL as ordinary text.
    value = re.sub(r"\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}|\bdot\b)\s*", ".", value, flags=re.I)
    value = re.sub(r"\s*(?:\[\s*:\s*\]|\(\s*:\s*\)|\{\s*:\s*\})\s*", ":", value)
    value = re.sub(r"(?i)\bhxxps?\b", "https", value)
    # Trim spaces around URL punctuation so spacing tricks are not effective.
    value = re.sub(r"\s*([.:/?#])\s*", r"\1", value)
    return value


def _looks_like_link_or_contact(text: str) -> bool:
    probe = _url_probe(text)
    compact = re.sub(r"\s+", "", probe)
    return any(pattern.search(probe) or pattern.search(compact) for pattern in _URL_PATTERNS)


class NameFilter:
    def __init__(
        self,
        path: str = BLOCKED_NAMES_PATH,
        permanent_ban_path: str = PERMANENT_BAN_NAMES_PATH,
    ):
        self.path = path
        self.permanent_ban_path = permanent_ban_path
        self._blocked: set[str] = set()
        self._permanent_ban_terms: set[str] = set()
        self.reload()

    @staticmethod
    def _read_terms(path: str, normalizer) -> set[str]:
        terms: set[str] = set()
        try:
            with open(path, "r", encoding="utf-8") as file:
                for line in file:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    normalized = normalizer(line)
                    if normalized:
                        terms.add(normalized)
        except FileNotFoundError:
            pass
        return terms

    def reload(self) -> int:
        self._blocked = self._read_terms(self.path, _normalize_rule_text)
        self._permanent_ban_terms = self._read_terms(self.permanent_ban_path, _normalize_rule_text)
        return len(self._blocked)

    def contains_link_or_contact(self, name: str) -> bool:
        """Return True for URLs, defanged URLs, email addresses or @handles."""
        return _looks_like_link_or_contact(name)

    def permanent_ban_match(self, name: str) -> str | None:
        """Return a local high-confidence match; account bans are not applied."""
        normalized = _normalize_rule_text(name)
        if not normalized:
            return None
        # Contextual abbreviation guard: the short acronym alone is
        # ambiguous, but pairing it with explicit sales/market language is
        # a high-confidence prohibited-trade signal.
        has_child_safety_acronym = re.search(r"(?<![a-z0-9])cp(?![a-z0-9])", normalized) is not None
        has_trade_context = re.search(
            r"\b(?:sell|selling|sale|trade|trading|vendor|dealer|market|marketplace|buy|buying|for sale)\b",
            normalized,
        ) is not None
        if has_child_safety_acronym and has_trade_context:
            return "child safety trade-promotion category"
        padded = f" {normalized} "
        tokens = normalized.split()
        compacted: list[str] = []
        run: list[str] = []
        for token in tokens + [""]:
            if len(token) == 1:
                run.append(token)
                continue
            if len(run) >= 2:
                compacted.append("".join(run))
            elif run:
                compacted.extend(run)
            run = []
            if token:
                compacted.append(token)
        compacted_name = f" {' '.join(compacted)} "

        for term in sorted(self._permanent_ban_terms, key=len, reverse=True):
            is_cjk = any(
                "\u3400" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff"
                or "\uac00" <= ch <= "\ud7af"
                for ch in term
            )
            matched = term in normalized if is_cjk else (
                f" {term} " in padded or f" {term} " in compacted_name
            )
            if matched:
                return term
        return None

    def severe_name_match(self, name: str) -> str | None:
        """Backward-compatible name for a high-confidence entry rejection."""
        return self.permanent_ban_match(name)

    def severe_trade_match(self, text: str) -> str | None:
        """Match a severe local term only when explicit trade context exists."""
        normalized = _normalize_rule_text(text)
        if not normalized or not re.search(
            r"\b(?:sell|selling|sale|trade|trading|vendor|dealer|market|marketplace|buy|buying|for sale|offer|offering|source|supply|supplier)\b",
            normalized,
        ):
            return None
        return self.permanent_ban_match(text)

    @staticmethod
    def category_for_match(match: str | None) -> str:
        """Return a safe, broad category label without echoing matched text.

        The match is an internal rule phrase, not the user's full submitted
        name. Labels are intentionally broad enough for owner logs and do not
        disclose the blocked term itself.
        """
        term = _normalize_rule_text(match or "")
        if not term:
            return "High-risk prohibited-activity category"

        child_safety_markers = (
            "csam", "child", "minor", "abuso sexual infantil",
            "material de abuso", "explotacion sexual infantil",
            "pornografia infantil", "abus sexuel", "pedopornographie",
            "kinderpornografie", "детская", "эксплуатация детей",
            "児童", "儿童", "بچوں", "استغلال الأطفال", "बाल", "bachon",
        )
        drug_markers = (
            "cocaine", "cocaina", "cocaína", "heroin", "heroina", "héroïne",
            "methamphetamine", "metanfetamina", "methamphetamin", "fentanyl",
            "fentanilo", "fentanil", "fentanyl", "drug", "drog", "stupefiant",
            "drogen", "наркот", "منشیات", "المخدرات", "毒品", "薬物", "کوکین",
        )
        cyber_markers = (
            "credential", "password", "stolen account", "account takeover",
            "malware", "ransomware", "phishing", "unauthorized", "cybercrime",
            "hack accounts", "personal data", "robo de cuentas", "cuentas robadas",
            "vol de comptes", "comptes voles", "roubo de contas", "contas roubadas",
            "konto", "gestohlener", "аккаунт", "учетных записей", "доступ на заказ",
            "chori", "khate churane", "غیر مجاز", "حسابات المسروقة", "盗窃", "不正アクセス",
        )

        if any(marker in term for marker in child_safety_markers):
            return "Child-safety exploitation category"
        if any(marker in term for marker in drug_markers):
            return "Illegal drug-trade category"
        if any(marker in term for marker in cyber_markers):
            return "Malicious cybercrime-promotion category"
        return "High-risk prohibited-activity category"

    def is_permanent_ban_name(self, name: str) -> bool:
        # Legacy API name; means severe name rejection only, never account ban.
        return self.severe_name_match(name) is not None

    def add(self, term: str) -> None:
        normalized = _normalize_rule_text(term)
        if normalized and normalized not in self._blocked:
            self._blocked.add(normalized)
            with open(self.path, "a", encoding="utf-8") as file:
                file.write(term.strip() + "\n")

    def remove(self, term: str) -> bool:
        normalized = _normalize_rule_text(term)
        if normalized in self._blocked:
            self._blocked.discard(normalized)
            self._rewrite()
            return True
        return False

    def _rewrite(self) -> None:
        with open(self.path, "w", encoding="utf-8") as file:
            for term in sorted(self._blocked):
                file.write(term + "\n")

    def is_blocked(self, name: str) -> bool:
        normalized = _normalize_rule_text(name)
        if not normalized:
            return False
        tokens = normalized.split()
        compacted: list[str] = []
        run: list[str] = []
        for token in tokens + [""]:
            if len(token) == 1:
                run.append(token)
                continue
            if len(run) >= 2:
                compacted.append("".join(run))
            elif run:
                compacted.extend(run)
            run = []
            if token:
                compacted.append(token)
        compacted_tokens = set(compacted)
        for term in self._blocked:
            if " " in term:
                if f" {term} " in f" {normalized} ":
                    return True
            elif term in tokens or term in compacted_tokens:
                return True
        return False

    def stats(self) -> dict:
        return {"blocked_terms": len(self._blocked)}
