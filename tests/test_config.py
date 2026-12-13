from bot.config import Settings, parse_owner_ids


def test_owner_ids_are_numeric_and_deduplicated():
    assert parse_owner_ids("123, 456,123") == (123, 456)


def test_invalid_owner_id_is_rejected():
    try:
        parse_owner_ids("owner")
    except ValueError as exc:
        assert "numeric" in str(exc)
    else:
        raise AssertionError("Expected invalid owner ID to be rejected")


def test_defaults_are_safe(monkeypatch):
    for key in ("BOT_TOKEN", "BOT_USERNAME", "OWNER_IDS", "DATABASE_PATH", "TIMEZONE", "LOG_LEVEL", "PAYMENTS_ENABLED", "ALLOW_PUBLIC_CONNECT", "OFFICIAL_CHANNEL_URL", "SUPPORT_URL"):
        monkeypatch.delenv(key, raising=False)
    settings = Settings.from_env()
    assert settings.bot_token == ""
    assert settings.payments_enabled is False
    assert settings.allow_public_connect is False
    assert settings.database_path == "/data/voting_bot.sqlite3"
