import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from fastapi import HTTPException

from app.main import validate_init_data


def make_init_data(token: str, user: dict):
    values = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHtest",
        "user": json.dumps(user, separators=(",", ":")),
    }
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(values.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    values["hash"] = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(values)


def test_signed_launch_data_is_accepted(monkeypatch):
    token = "123456:test-token"
    user = {"id": 12345, "first_name": "Test"}
    monkeypatch.setattr("app.main.BOT_TOKEN", token)
    context = validate_init_data(make_init_data(token, user))
    assert context["user"]["id"] == 12345


def test_tampered_launch_data_is_rejected(monkeypatch):
    token = "123456:test-token"
    monkeypatch.setattr("app.main.BOT_TOKEN", token)
    data = make_init_data(token, {"id": 12345, "first_name": "Test"}) + "&username=changed"
    with pytest.raises(HTTPException) as error:
        validate_init_data(data)
    assert error.value.status_code == 401
