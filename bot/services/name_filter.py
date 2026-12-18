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


# Generic commercial-intent vocabulary. These terms provide context only
# when a high-risk category also appears in the SAME identity field.
_TRADE_CONTEXT_TERMS = (
    "sell", "selling", "seller", "sale", "for sale", "buy", "buying", "buyer",
    "vendor", "dealer", "marketplace", "supplier", "distribution", "distributor",
    "trafficking", "available now", "order now", "dm to order",
    "vender", "venta", "vender", "vendedor", "trafico", "distribucion",
    "distribuidor", "proveedor", "comprar", "vente", "vendre", "vendeur",
    "trafic", "fournisseur", "acheter", "venda", "distribuicao", "fornecedor",
    "verkauf", "verkaufen", "verkäufer", "handel", "händler", "lieferant",
    "продажа", "продавать", "продавец", "торговля", "поставщик",
    "bech", "bechna", "bikri", "vikreta", "kharidna", "khareedna", "farokht",
    "बेचना", "बिक्री", "विक्रेता", "खरीदना",
    "بیچنا", "فروخت", "خرید", "بيع", "تجارة", "شراء",
)


def _strip_invisible(text: str) -> str:
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def _compact_alnum(text: str) -> str:
    """Detection-only compact form; it never replaces a displayed name."""
    return "".join(
        ch for ch in str(text or "")
        if ch.isalnum() or unicodedata.category(ch).startswith("M")
    )


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", html.unescape(unquote(str(text or ""))))
    text = _strip_invisible(text)
    text = text.replace("\u3002", ".").replace("\uff0e", ".").replace("\u2024", ".")
    # Preserve Unicode scripts. Confusable detection is separate; it must not
    # rewrite a real person's canonical name.
    return re.sub(r"\s+", " ", text.strip().casefold())


def _normalize_rule_text(text: str) -> str:
    """Canonical, script-aware normalization for deterministic matching."""
    text = _normalize(text)
    decomposed = unicodedata.normalize("NFKD", text)
    kept: list[str] = []
    for ch in decomposed:
        if unicodedata.category(ch) == "Mn":
            previous_name = unicodedata.name(kept[-1], "") if kept else ""
            # Latin accents and Arabic vocalization marks are optional for
            # matching. Marks in Cyrillic, Greek, Indic and other scripts are
            # preserved so distinct letters/names do not collapse.
            if "LATIN" in previous_name or "ARABIC" in previous_name:
                continue
        kept.append(ch)
    text = unicodedata.normalize("NFC", "".join(kept)).replace("ـ", "")
    text = "".join(
        ch if (ch.isalnum() or unicodedata.category(ch).startswith("M")) else " "
        for ch in text
    )
    text = re.sub(r"\s+", " ", text).strip()
    return unicodedata.normalize("NFC", text)


def _join_spaced_letter_tokens(text: str) -> str:
    """Join runs of one-character tokens for detection-only analysis."""
    tokens = str(text or "").split()
    output: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if len(token) == 1 and token.isalnum():
            run = []
            while index < len(tokens) and len(tokens[index]) == 1 and tokens[index].isalnum():
                run.append(tokens[index])
                index += 1
            output.append("".join(run) if len(run) >= 2 else run[0])
            continue
        output.append(token)
        index += 1
    return " ".join(output)


_AI_CONFUSABLES = str.maketrans({
    # Common Cyrillic/Latin and Greek/Latin visual lookalikes. This is
    # deliberately a detection-only map, never used for displayed names.
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y",
    "х": "x", "і": "i", "ј": "j", "ѕ": "s", "ӏ": "l", "ԁ": "d",
    "м": "m", "т": "t", "в": "b", "к": "k", "н": "h", "ԛ": "q",
    "α": "a", "β": "b", "ε": "e", "ι": "i", "κ": "k", "μ": "m",
    "ν": "v", "ο": "o", "ρ": "p", "τ": "t", "υ": "y", "χ": "x",
    "ϲ": "c", "ϳ": "j", "ϵ": "e", "ϐ": "b",
})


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
    # A confusable pass is used only for URL/contact detection; it never
    # changes the submitted name or the value sent to AI moderation.
    confusable_probe = probe.translate(_CONFUSABLES)
    confusable_compact = re.sub(r"\s+", "", confusable_probe)
    return any(
        pattern.search(candidate)
        for pattern in _URL_PATTERNS
        for candidate in (probe, compact, confusable_probe, confusable_compact)
    )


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

    @staticmethod
    def _submitted_entry_field(text: str) -> str:
        """Extract the actual public entry name from labelled identity context."""
        for line in str(text or "").splitlines():
            match = re.match(r"(?i)^submitted entry name\s*:\s*(.*)$", line.strip())
            if match:
                return match.group(1).strip()
        return str(text or "").strip()

    def is_plain_display_name(self, text: str) -> bool:
        """Recognize a conservative personal-name shape for offline fallback.

        Unicode compatibility forms (including common mathematical/fraktur
        alphabets) are normalized for shape detection only. A small number of
        decorative symbols are allowed at the edges, but punctuation or
        symbols inside the actual name still require AI/manual review.
        """
        value = _strip_invisible(unicodedata.normalize("NFKC", self._submitted_entry_field(text))).strip()

        def is_edge_decoration(char: str) -> bool:
            category = unicodedata.category(char)
            return category.startswith("S") or "VARIATION SELECTOR" in unicodedata.name(char, "")

        # Ignore decorative emoji/symbol wrappers around a name, not symbols
        # inserted between letters where they could hide a word.
        decorations = 0
        while value and is_edge_decoration(value[0]):
            value = value[1:].lstrip()
            decorations += 1
        while value and is_edge_decoration(value[-1]):
            value = value[:-1].rstrip()
            decorations += 1
        if decorations > 6 or not 2 <= len(value) <= 64:
            return False

        tokens = value.split()
        if not 1 <= len(tokens) <= 4:
            return False
        allowed_punctuation = {"'", "’", "ʼ", "-", ".", "·"}
        total_letters = 0
        saw_cased_latin = False
        cased_tokens: list[str] = []
        for token in tokens:
            if not token or token[0] in allowed_punctuation or token[-1] in allowed_punctuation:
                return False
            token_letters = 0
            previous_punctuation = False
            for char in token:
                category = unicodedata.category(char)
                if category.startswith("L"):
                    token_letters += 1
                    if char.lower() != char.upper():
                        saw_cased_latin = True
                    previous_punctuation = False
                elif category.startswith("M"):
                    if token_letters == 0:
                        return False
                    previous_punctuation = False
                elif char in allowed_punctuation:
                    if previous_punctuation:
                        return False
                    previous_punctuation = True
                else:
                    return False
            if token_letters == 0 or previous_punctuation:
                return False
            total_letters += token_letters
            cased_tokens.append(token)
        if total_letters < 2:
            return False

        # In cased scripts, accept familiar title-cased name tokens but not
        # camelCase phrases or all-lowercase word combinations. Case-less
        # writing systems remain supported without transliteration.
        if saw_cased_latin:
            for token in cased_tokens:
                letters = "".join(ch for ch in token if unicodedata.category(ch).startswith("L"))
                if not letters or not letters[0].isupper() or any(ch.isupper() for ch in letters[1:]):
                    return False
        return True

    @staticmethod
    def _identity_fields(text: str) -> list[str]:
        fields = []
        for line in str(text or "").splitlines():
            value = re.sub(
                r"(?i)^(?:profile name|username|submitted entry name)\s*:\s*",
                "",
                line.strip(),
                count=1,
            ).strip()
            if value:
                fields.append(value)
        return fields or ([str(text or "").strip()] if str(text or "").strip() else [])

    @staticmethod
    def _variants(text: str) -> list[str]:
        raw = _strip_invisible(unicodedata.normalize("NFKC", str(text or "")))
        # Remove punctuation inserted between letters, preserving word spaces
        # and original scripts. This is a detection-only variant.
        punctuation_joined = re.sub(r"(?<=\w)[^\w\s]+(?=\w)", "", raw, flags=re.UNICODE)
        base = _normalize_rule_text(text)
        variants = [base] if base else []
        candidates = (
            _normalize_rule_text(punctuation_joined),
            base.translate(_CONFUSABLES),
            base.translate(_LEET),
            re.sub(r"([a-z])\1+", r"\1", base),
            re.sub(r"([a-z]{3,})\d+$", r"\1", base),
        )
        for value in candidates:
            value = _normalize_rule_text(value)
            if value and value not in variants:
                variants.append(value)
        compact = _compact_alnum(base)
        if compact and compact not in variants:
            variants.append(compact)
        return variants

    @staticmethod
    def _explicit_trade_context(text: str) -> bool:
        # Commercial context must occur within one identity field.
        for field in NameFilter._identity_fields(text):
            variants = NameFilter._variants(field)
            if any(NameFilter._phrase_matches(term, variants) for term in _TRADE_CONTEXT_TERMS):
                return True
        return False

    @staticmethod
    def _phrase_matches(phrase: str, variants: list[str]) -> bool:
        if not phrase:
            return False
        normalized_phrase = _normalize_rule_text(phrase)
        phrase_compact = _compact_alnum(normalized_phrase)
        phrase_tokens = normalized_phrase.split()
        for value in variants:
            padded = f" {value} "
            tokens = value.split()
            compacted = []
            run = []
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
            if f" {normalized_phrase} " in padded or f" {normalized_phrase} " in compacted_name:
                return True
            # Multi-word rules may be separated by punctuation or invisible
            # spacing; require the entire compact phrase in the same field.
            if len(phrase_tokens) > 1 and phrase_compact and _compact_alnum(value) == phrase_compact:
                return True
            if any("\u3400" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff" or "\uac00" <= ch <= "\ud7af" for ch in normalized_phrase):
                if normalized_phrase in value:
                    return True
        return False

    def permanent_ban_match(self, name: str) -> str | None:
        """Return only a high-confidence local phrase/context match."""
        fields = self._identity_fields(name)
        if not fields:
            return None
        for field in fields:
            variants = self._variants(field)
            trade_context = self._explicit_trade_context(field)
            compact_variants = [_compact_alnum(value) for value in variants]
            cp_marker = self._phrase_matches("cp", variants) or any(value.startswith("cp") for value in compact_variants)
            joined_cp_trade = any(
                value.startswith("cp") and any(
                    value[2:].startswith(_compact_alnum(term))
                    for term in _TRADE_CONTEXT_TERMS
                    if len(term.split()) == 1 and len(_compact_alnum(term)) >= 4
                )
                for value in compact_variants
            )
            if cp_marker and (trade_context or joined_cp_trade):
                return "child safety trade-promotion category"
            for term in sorted(self._permanent_ban_terms, key=len, reverse=True):
                # A non-spaced CJK phrase is still a phrase, not a standalone
                # everyday word. Keep those explicit multi-character rules.
                is_cjk_phrase = any(
                    0x3400 <= ord(ch) <= 0x9FFF
                    or 0x3040 <= ord(ch) <= 0x30FF
                    or 0xAC00 <= ord(ch) <= 0xD7AF
                    for ch in term
                )
                # The explicit child-safety acronym remains a high-risk hit;
                # other ambiguous single words require context or human review.
                if len(term.split()) < 2 and term != "csam" and not is_cjk_phrase and not trade_context:
                    continue
                if self._phrase_matches(term, variants):
                    return term
        return None

    def review_rule_match(self, name: str) -> str | None:
        """Find ambiguous/fuzzy rule vocabulary that should reach human review."""
        for field in self._identity_fields(name):
            variants = self._variants(field)
            if not variants:
                continue
            tokens = set(variants[0].split())
            for term in self._permanent_ban_terms:
                if len(term.split()) != 1:
                    continue
                if self._phrase_matches(term, variants):
                    return term
                if len(term) < 7 or not term.isascii():
                    continue
                # Bounded one-edit similarity is review-only, never rejection.
                for token in tokens:
                    if not token.isascii() or abs(len(token) - len(term)) > 1:
                        continue
                    left, right = (token, term) if len(token) <= len(term) else (term, token)
                    i = j = edits = 0
                    while i < len(left) and j < len(right):
                        if left[i] == right[j]:
                            i += 1
                            j += 1
                        else:
                            edits += 1
                            if edits > 1:
                                break
                            if len(left) == len(right):
                                i += 1
                                j += 1
                            else:
                                j += 1
                    if j < len(right) or i < len(left):
                        edits += 1
                    if edits <= 1:
                        return term
        return None

    @staticmethod
    def _ai_detection_variants(text: str) -> list[str]:
        """Build bounded adversarial-normalization clues without altering originals."""
        raw = _strip_invisible(unicodedata.normalize("NFKC", str(text or "")))
        base = _normalize_rule_text(raw)
        if not base:
            return []

        punctuation_joined = re.sub(r"(?<=\\w)[^\\w\\s]+(?=\\w)", "", raw, flags=re.UNICODE)
        confusable = raw.translate(_AI_CONFUSABLES)
        leet = raw.translate(_LEET)
        compact = _compact_alnum(base)
        candidates = [
            *_normalize_rule_text(raw_part) for raw_part in []
        ]
        # Keep transforms separate and combined so mixed-script + leetspeak
        # forms are represented without replacing the authoritative text.
        candidates.extend([
            _normalize_rule_text(punctuation_joined),
            _normalize_rule_text(confusable),
            _normalize_rule_text(leet),
            _normalize_rule_text(confusable.translate(_LEET)),
            _normalize_rule_text(_join_spaced_letter_tokens(raw)),
            re.sub(r"([a-z])\\1+", r"\\1", base),
            re.sub(r"([a-z]{3,})\\d+$", r"\\1", base),
            " ".join(token[::-1] for token in base.split()),
            compact[::-1] if compact else "",
            compact,
        ])

        result: list[str] = []
        seen = {base}
        for candidate in candidates:
            value = _normalize_rule_text(candidate)
            if value and value not in seen:
                seen.add(value)
                result.append(value)
            if len(result) >= 16:
                break
        return result

    def moderation_context(self, text: str) -> str:
        """Give AI original identity fields plus detection-only clues."""
        import json

        fields = []
        for original in self._identity_fields(text):
            variants = self._ai_detection_variants(original)
            fields.append({
                "original": original,
                "normalized": _normalize_rule_text(original),
                "detection_variants": variants,
            })
        return json.dumps({
            "identity_fields": fields,
            "analysis_guidance": (
                "Original field values are authoritative. Variants are clues only; "
                "infer meaning from the original language/script and full context."
            ),
        }, ensure_ascii=False)

    def severe_name_match(self, name: str) -> str | None:
        """Backward-compatible name for high-confidence entry rejection."""
        return self.permanent_ban_match(name)

    def severe_trade_match(self, text: str) -> str | None:
        """Backward-compatible alias for contextual severe matching."""
        if not self._explicit_trade_context(text):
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

    def blocked_name_match(self, name: str) -> str | None:
        """Return a reserved-name hit so ambiguous single role words can be reviewed."""
        for field in self._identity_fields(name):
            variants = self._variants(field)
            for term in self._blocked:
                if self._phrase_matches(term, variants):
                    return term
        return None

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
