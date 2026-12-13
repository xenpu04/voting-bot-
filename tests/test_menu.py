from bot.keyboards.main_menu import MENU_ROWS


def test_reference_menu_contains_observed_sections():
    labels = {label for row in MENU_ROWS for label in row}
    assert "🎯 Giveaways" in labels
    assert "👤 My Profile" in labels
    assert "📡 Channels" in labels
    assert "📜 My History" in labels
    assert "🛟 Request / Support" in labels


def test_menu_labels_are_unique():
    labels = [label for row in MENU_ROWS for label in row]
    assert len(labels) == len(set(labels))
