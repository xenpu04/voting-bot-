"""Compact visual helpers used by Premium output."""
from __future__ import annotations
from html import escape


def badge(value: str) -> str:
    return f"<b>{escape(str(value))}</b>"
