"""Compact callback payloads constrained to Telegram's 64-byte limit."""
def encode(action,*parts):
    value=":".join([action,*[str(p) for p in parts]])
    if len(value.encode("utf-8"))>64: raise ValueError("Telegram callback_data exceeds 64 bytes")
    return value
def decode(data):
    parts=(data or "").split(":")
    return parts[0],parts[1:]
