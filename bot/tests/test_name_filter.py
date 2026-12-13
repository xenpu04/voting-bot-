from pathlib import Path
from services.name_filter import NameFilter


def test_name_filter_rejects_links_and_contact(tmp_path):
    filt=NameFilter(tmp_path/"blocked.txt",tmp_path/"severe.txt")
    assert filt.contains_link_or_contact("hello https://example.com")
    assert filt.contains_link_or_contact("contact @someone123")
    assert not filt.contains_link_or_contact("Arthur")


def test_name_filter_normalizes_unicode_and_blocked_words(tmp_path):
    blocked=tmp_path/"blocked.txt"
    blocked.write_text("badword\n",encoding="utf-8")
    filt=NameFilter(blocked,tmp_path/"severe.txt")
    assert filt.is_blocked("BADWORD")
    assert not filt.is_blocked("ordinary-name")
