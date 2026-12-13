import os
import tempfile
from services.name_filter import NameFilter


def test_blocks_exact_match():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
        f.write("scam admin\n")
        path = f.name
    try:
        nf = NameFilter(path)
        assert nf.is_blocked("Scam Admin")
        assert nf.is_blocked("  scam   admin  ")
        assert not nf.is_blocked("Rahul Kumar")
    finally:
        os.unlink(path)


def test_add_and_remove():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
        path = f.name
    try:
        nf = NameFilter(path)
        nf.add("badword")
        assert nf.is_blocked("badword")
        assert nf.remove("badword")
        assert not nf.is_blocked("badword")
    finally:
        os.unlink(path)


def test_not_overly_aggressive_on_short_names():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
        f.write("ram\n")  # a name fragment that's also a common first name
        path = f.name
    try:
        nf = NameFilter(path)
        # exact match still blocks
        assert nf.is_blocked("Ram")
    finally:
        os.unlink(path)


def test_permanent_ban_rules_match_multilingual_and_obfuscated_names(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    permanent = tmp_path / "permanent.txt"
    ordinary.write_text("", encoding="utf-8")
    permanent.write_text(
        "csam\ntrafico de drogas\n儿童性剥削\nबाल यौन शोषण\nдетская порнография\nاستغلال الأطفال جنسيا\n",
        encoding="utf-8",
    )
    nf = NameFilter(str(ordinary), str(permanent))

    assert nf.is_permanent_ban_name("C.S.A.M")
    assert nf.is_permanent_ban_name("C5AM")
    assert nf.is_permanent_ban_name("CSAM2025")
    assert nf.is_permanent_ban_name("tráfico de drogas")
    assert nf.is_permanent_ban_name("profile-儿童性剥削-2026")
    assert nf.is_permanent_ban_name("बाल यौन शोषण")
    assert nf.is_permanent_ban_name("детская порнография")
    assert nf.is_permanent_ban_name("استغلال الأطفال جنسيا")
    assert not nf.is_permanent_ban_name("Rahul Kumar")


def test_malicious_cybercrime_service_names_are_permanently_blocked(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    permanent = tmp_path / "permanent.txt"
    ordinary.write_text("", encoding="utf-8")
    permanent.write_text(
        "stolen accounts for sale\n"
        "credential theft service\n"
        "चोरी किए गए खातों की बिक्री\n",
        encoding="utf-8",
    )
    name_filter = NameFilter(str(ordinary), str(permanent))

    assert name_filter.is_permanent_ban_name("Stolen-Accounts-For-Sale")
    assert name_filter.is_permanent_ban_name("credential.theft.service")
    assert name_filter.is_permanent_ban_name("चोरी किए गए खातों की बिक्री")


def test_country_names_and_benign_technology_names_are_not_permanently_blocked(tmp_path):
    ordinary = tmp_path / "blocked.txt"
    permanent = tmp_path / "permanent.txt"
    ordinary.write_text("", encoding="utf-8")
    permanent.write_text(
        "stolen accounts for sale\ncredential theft service\n",
        encoding="utf-8",
    )
    name_filter = NameFilter(str(ordinary), str(permanent))

    for name in ("India", "Brazil", "日本", "Ethical Hacker", "Security Developer", "Computer Science"):
        assert not name_filter.is_permanent_ban_name(name)
