from services.name_filter import NameFilter
from services.outgoing_content_filter import (
    BLOCK_NOTICE,
    configure_outgoing_name_filter,
    sanitize_outgoing_text,
)


def test_outgoing_message_with_prohibited_phrase_is_replaced(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    permanent = tmp_path / "permanent.txt"
    ordinary.write_text("", encoding="utf-8")
    permanent.write_text("stolen accounts for sale\n", encoding="utf-8")
    configure_outgoing_name_filter(NameFilter(str(ordinary), str(permanent)))

    sent = sanitize_outgoing_text("New giveaway: Stolen Accounts For Sale")
    assert sent == BLOCK_NOTICE
    assert "stolen accounts" not in sent.lower()


def test_outgoing_message_with_safe_text_is_unchanged(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    permanent = tmp_path / "permanent.txt"
    ordinary.write_text("", encoding="utf-8")
    permanent.write_text("stolen accounts for sale\n", encoding="utf-8")
    configure_outgoing_name_filter(NameFilter(str(ordinary), str(permanent)))

    text = "Welcome! India, Brazil and every other country can participate."
    assert sanitize_outgoing_text(text) == text


def test_storage_records_remain_byte_exact_for_recovery(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    permanent = tmp_path / "permanent.txt"
    ordinary.write_text("", encoding="utf-8")
    permanent.write_text("stolen accounts for sale\n", encoding="utf-8")
    configure_outgoing_name_filter(NameFilter(str(ordinary), str(permanent)))

    text = '<b>STORAGE_RECORD</b> {"display_name": "Stolen Accounts For Sale"}'
    assert sanitize_outgoing_text(text) == text


def test_outgoing_filter_failure_withholds_message():
    class BrokenFilter:
        def severe_trade_match(self, _value):
            raise RuntimeError("rule set unavailable")

    configure_outgoing_name_filter(BrokenFilter())
    assert sanitize_outgoing_text("A message that could not be checked") == BLOCK_NOTICE


def test_outgoing_filter_unavailable_withholds_message():
    configure_outgoing_name_filter(None)
    assert sanitize_outgoing_text("A message that could not be checked") == BLOCK_NOTICE
