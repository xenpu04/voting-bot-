"""Input validators for host-entered values."""
def validate_telegram_id(raw):
    try: value=int(str(raw).strip())
    except (TypeError,ValueError): return False,0,"User ID must be numeric"
    if value<=0 or value>9_999_999_999_999: return False,0,"Invalid Telegram user ID"
    return True,value,""
def validate_vote_amount(raw):
    try: value=int(str(raw).strip())
    except (TypeError,ValueError): return False,0,"Enter a whole number"
    if not 1<=value<=100000: return False,0,"Amount must be between 1 and 100000"
    return True,value,""
def validate_display_name(raw):
    value=str(raw or "").strip()
    if not 1<=len(value)<=64: return False,"Name must be 1–64 characters"
    if any(c in value for c in "\r\n\t"): return False,"Line breaks are not allowed"
    return True,""
