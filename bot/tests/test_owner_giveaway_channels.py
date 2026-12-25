from __future__ import annotations

from types import SimpleNamespace

import pytest

from handlers.owner import _giveaway_channels_panel


class FakeOwnerMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.replies.append((text, parse_mode, reply_markup))


class FakeOwnerBot:
    id = 999

    def __init__(self):
        self.chats = {
            -100111: SimpleNamespace(id=-100111, title="Alpha Giveaway Channel", username="alpha_channel"),
            -100222: SimpleNamespace(id=-100222, title="Beta Giveaway Channel", username=None),
        }

    async def get_chat(self, ref):
        if isinstance(ref, str) and ref.startswith("@"):
            for chat in self.chats.values():
                if chat.username == ref[1:]:
                    return chat
            raise RuntimeError("unknown chat")
        return self.chats[ref]

    async def get_chat_member(self, chat_id, user_id):
        return SimpleNamespace(status="administrator" if chat_id == -100111 else "member")


class FakeGiveaways:
    def __init__(self, records):
        self.records = records

    async def list_active(self):
        return self.records


@pytest.mark.asyncio
async def test_owner_panel_lists_every_active_giveaway_channel_and_campaign(monkeypatch):
    monkeypatch.setattr("handlers.owner.CONFIG", SimpleNamespace(owner_id=777))
    active = [
        SimpleNamespace(
            id="giveaway_alpha_001",
            created_at=1,
            data={"channel_id": -100111, "title": "Alpha One", "host_id": 11},
        ),
        SimpleNamespace(
            id="giveaway_alpha_002",
            created_at=2,
            data={"channel_id": "@alpha_channel", "title": "Alpha Two", "host_id": 12},
        ),
        SimpleNamespace(
            id="giveaway_beta_001",
            created_at=3,
            data={"channel_id": -100222, "title": "Beta One", "host_id": 13},
        ),
    ]
    message = FakeOwnerMessage()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=777),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
        message=message,
    )
    context = SimpleNamespace(
        bot=FakeOwnerBot(),
        bot_data={"giveaway_service": FakeGiveaways(active)},
    )

    await _giveaway_channels_panel(update, context)
    rendered = "\n".join(reply[0] for reply in message.replies)

    assert "Active giveaways: <b>3</b> · Active channels: <b>2</b>" in rendered
    assert "Alpha Giveaway Channel" in rendered
    assert "giveaway_alpha_001" in rendered
    assert "giveaway_alpha_002" in rendered
    assert "Beta One" in rendered
    assert "Bot access: 👑 <b>ADMIN</b>" in rendered
    assert "Bot access: 🔸 <b>NOT ADMIN</b>" in rendered


@pytest.mark.asyncio
async def test_owner_panel_channel_inventory_requires_private_main_owner(monkeypatch):
    monkeypatch.setattr("handlers.owner.CONFIG", SimpleNamespace(owner_id=777))
    message = FakeOwnerMessage()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=888),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
        message=message,
    )
    context = SimpleNamespace(
        bot=FakeOwnerBot(),
        bot_data={"giveaway_service": FakeGiveaways([])},
    )

    await _giveaway_channels_panel(update, context)

    assert len(message.replies) == 1
    assert "Main Owner access only" in message.replies[0][0]
