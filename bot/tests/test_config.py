from config import BotConfig


def test_config_defaults_keep_payments_disabled(monkeypatch):
    for key in ("BOT_TOKEN","OWNER_ID","BOT_ADMIN_IDS","PAYMENTS_ENABLED","GROQ_API_KEYS"):
        monkeypatch.delenv(key, raising=False)
    config=BotConfig.from_env()
    assert config.bot_token == ""
    assert config.owner_id == 0
    assert config.payments_enabled is False
    assert config.groq_api_keys == ()


def test_owner_admin_ids_must_be_numeric(monkeypatch):
    monkeypatch.setenv("OWNER_ID","12345")
    monkeypatch.setenv("BOT_ADMIN_IDS","abc")
    try:
        BotConfig.from_env()
    except ValueError as exc:
        assert "numeric" in str(exc)
    else:
        raise AssertionError("invalid Bot Admin IDs must fail configuration")
