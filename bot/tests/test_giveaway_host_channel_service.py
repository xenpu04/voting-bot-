from __future__ import annotations

import pytest
from telegram.error import Forbidden, BadRequest

from services.channel_service import ChannelError
from services.giveaway_host_channel_service import GiveawayHostChannelService


OWNER = 1101
OTHER = 2202
BOT = 9999


class FakeChat:
    def __init__(self, chat_id, title, username):
        self.id = chat_id
        self.type = "channel"
        self.title = title
        self.username = username


class FakeMember:
    def __init__(self, status, can_post_messages=False, can_edit_messages=False):
        self.status = status
        self.can_post_messages = can_post_messages
        self.can_edit_messages = can_edit_messages


class FakeTelegramBot:
    def __init__(self):
        self.id = BOT
        self.chats = {
            -100111: FakeChat(-100111, "Alpha Hosting", "alpha_hosting"),
            -100222: FakeChat(-100222, "Beta Hosting", "beta_hosting"),
        }
        self.members = {
            (-100111, BOT): FakeMember("administrator", True, True),
            (-100111, OWNER): FakeMember("creator"),
            (-100222, BOT): FakeMember("administrator", True, True),
            (-100222, OTHER): FakeMember("creator"),
        }

    async def get_chat(self, chat_id):
        if isinstance(chat_id, str) and chat_id.startswith("@"):
            username = chat_id[1:]
            for chat in self.chats.values():
                if chat.username == username:
                    return chat
            raise BadRequest("chat not found")
        if chat_id not in self.chats:
            raise BadRequest("chat not found")
        return self.chats[chat_id]

    async def get_chat_member(self, chat_id, user_id):
        member = self.members.get((chat_id, user_id))
        if member is None:
            raise Forbidden("not a member")
        return member


@pytest.fixture
def host_channels(records, audit):
    return GiveawayHostChannelService(FakeTelegramBot(), records, audit)


@pytest.mark.asyncio
async def test_host_destination_is_saved_in_its_own_record_namespace(host_channels, records):
    rec = await host_channels.add_channel(OWNER, "https://t.me/alpha_hosting")

    assert rec.type == "GIVEAWAY_HOST_CHANNEL"
    assert rec.data["chat_id"] == -100111
    assert rec.data["owner_id"] == OWNER
    assert await records.list("CHANNEL", status="active") == []
    assert await records.list("GIVEAWAY_HOST_CHANNEL", status="active") == [rec]


@pytest.mark.asyncio
async def test_legacy_connected_channel_records_remain_selectable_for_giveaways(host_channels, records):
    legacy = await records.save(
        "CHANNEL",
        {
            "owner_id": OWNER,
            "chat_id": -100111,
            "title": "Alpha Hosting",
            "username": "alpha_hosting",
        },
        status="active",
    )

    listed = await host_channels.list_for_owner(OWNER)
    assert [record.id for record in listed] == [legacy.id]

    owned = await host_channels.get_owned(legacy.id, OWNER)
    assert owned is not None
    verified = await host_channels.verify_for_host(legacy.id, OWNER)
    assert verified.id == legacy.id
    # The legacy Force Join channel record remains in place; no migration or
    # destructive rewrite is performed by simply selecting it for hosting.
    assert (await records.get(legacy.id)).type == "CHANNEL"
    assert (await records.get(legacy.id)).data["verified"] is True


@pytest.mark.asyncio
async def test_host_must_be_an_admin_of_the_selected_channel(host_channels):
    with pytest.raises(ChannelError) as exc:
        await host_channels.add_channel(OTHER, "@alpha_hosting")
    assert exc.value.code == "requester_not_admin"


@pytest.mark.asyncio
async def test_bot_must_be_admin_with_post_and_edit_permissions(host_channels):
    host_channels.bot.members[(-100111, BOT)] = FakeMember("member")
    with pytest.raises(ChannelError) as exc:
        await host_channels.add_channel(OWNER, "@alpha_hosting")
    assert exc.value.code == "bot_not_admin"

    host_channels.bot.members[(-100111, BOT)] = FakeMember("administrator", False, True)
    with pytest.raises(ChannelError) as exc:
        await host_channels.add_channel(OWNER, "@alpha_hosting")
    assert exc.value.code == "missing_permissions"


@pytest.mark.asyncio
async def test_host_and_bot_rights_are_rechecked_before_giveaway_creation(host_channels):
    rec = await host_channels.add_channel(OWNER, "@alpha_hosting")
    host_channels.bot.members[(-100111, BOT)] = FakeMember("member")

    with pytest.raises(ChannelError) as exc:
        await host_channels.verify_for_host(rec.id, OWNER)
    assert exc.value.code == "bot_not_admin"


@pytest.mark.asyncio
async def test_downgraded_host_cannot_keep_using_saved_hosting_channel(host_channels):
    rec = await host_channels.add_channel(OWNER, "@alpha_hosting")
    host_channels.bot.members.pop((-100111, OWNER))

    assert await host_channels.get_owned(rec.id, OWNER) is None
    assert await host_channels.list_for_owner(OWNER) == []


@pytest.mark.asyncio
async def test_different_hosts_get_only_channels_they_administer(host_channels):
    alpha = await host_channels.add_channel(OWNER, "@alpha_hosting")
    beta = await host_channels.add_channel(OTHER, "@beta_hosting")

    assert [item.id for item in await host_channels.list_for_owner(OWNER)] == [alpha.id]
    assert [item.id for item in await host_channels.list_for_owner(OTHER)] == [beta.id]
