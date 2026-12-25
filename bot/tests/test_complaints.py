from __future__ import annotations

from types import SimpleNamespace

import pytest

from handlers import complaints
from utils.small_caps import sc


class FakeMessage:
    def __init__(self, text=None, chat_type="private"):
        self.text = text
        self.chat = SimpleNamespace(type=chat_type)
        self.replies = []

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.replies.append((text, parse_mode, reply_markup))


class FakeQuery:
    def __init__(self, data="complaint:start", chat_type="private"):
        self.data = data
        self.message = FakeMessage(chat_type=chat_type)
        self.answers = []
        self.edits = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text):
        self.edits.append(text)


@pytest.mark.asyncio
async def test_complaint_button_opens_private_composer(monkeypatch):
    monkeypatch.setattr(complaints, "CONFIG", SimpleNamespace(owner_id=777, creator_webapp_url=None))
    query = FakeQuery()
    user = SimpleNamespace(id=101, first_name="A User", username="auser")
    context = SimpleNamespace(user_data={"awaiting_name_for": "giveaway-1"}, bot_data={})
    update = SimpleNamespace(callback_query=query, effective_user=user)

    await complaints.complaint_callback(update, context)

    assert context.user_data == {"awaiting_complaint": True}
    assert query.answers == [(None, False)]
    assert query.message.replies
    assert sc("COMPLAINT BOX") in query.message.replies[0][0]


@pytest.mark.asyncio
async def test_complaint_button_refuses_group_submission():
    query = FakeQuery(chat_type="group")
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=101, first_name="A User"),
    )
    context = SimpleNamespace(user_data={}, bot_data={})

    await complaints.complaint_callback(update, context)

    assert query.answers and query.answers[0][1] is True
    assert context.user_data == {}


@pytest.mark.asyncio
async def test_complaint_submission_persists_and_notifies_owner(fake_bot, records, audit, monkeypatch):
    monkeypatch.setattr(complaints, "CONFIG", SimpleNamespace(owner_id=777, creator_webapp_url=None))
    message = FakeMessage("The giveaway link does not open.")
    user = SimpleNamespace(id=101, first_name="A User", username="auser")
    update = SimpleNamespace(
        effective_message=message,
        effective_user=user,
        effective_chat=message.chat,
    )
    context = SimpleNamespace(
        user_data={"awaiting_complaint": True},
        bot_data={"records": records, "audit_service": audit},
        bot=fake_bot,
    )

    handled = await complaints.handle_complaint_text(update, context)

    saved = await records.find("USER_COMPLAINT", user_id=101)
    assert handled is True
    assert len(saved) == 1
    assert saved[0].status == "pending"
    assert saved[0].data["text"] == "The giveaway link does not open."
    assert saved[0].data["owner_notified"] is True
    assert fake_bot.sent and fake_bot.sent[0][0] == 777
    assert sc("NEW USER COMPLAINT") in fake_bot.sent[0][1]
    assert "Name: A User" in fake_bot.sent[0][1]
    assert "Username: @auser" in fake_bot.sent[0][1]
    assert "Telegram ID: <code>101</code>" in fake_bot.sent[0][1]
    assert 'href="tg://user?id=101"' in fake_bot.sent[0][1]
    assert "The giveaway link does not open." in fake_bot.sent[0][1]
    assert context.user_data == {}
    assert "submitted" in message.replies[-1][0].lower()


@pytest.mark.asyncio
async def test_complaint_submission_applies_cooldown(fake_bot, records, monkeypatch):
    monkeypatch.setattr(complaints, "CONFIG", SimpleNamespace(owner_id=777, creator_webapp_url=None))
    user = SimpleNamespace(id=101, first_name="A User", username="auser")
    first_message = FakeMessage("First complaint about a giveaway.")
    first_update = SimpleNamespace(
        effective_message=first_message,
        effective_user=user,
        effective_chat=first_message.chat,
    )
    context = SimpleNamespace(
        user_data={"awaiting_complaint": True},
        bot_data={"records": records},
        bot=fake_bot,
    )

    await complaints.handle_complaint_text(first_update, context)
    context.user_data["awaiting_complaint"] = True
    second_message = FakeMessage("A second complaint too soon.")
    second_update = SimpleNamespace(
        effective_message=second_message,
        effective_user=user,
        effective_chat=second_message.chat,
    )

    handled = await complaints.handle_complaint_text(second_update, context)

    assert handled is True
    assert "wait" in second_message.replies[-1][0].lower()
    assert len(await records.find("USER_COMPLAINT", user_id=101)) == 1


@pytest.mark.asyncio
async def test_owner_can_list_view_and_close_complaints(records, monkeypatch):
    monkeypatch.setattr(complaints, "CONFIG", SimpleNamespace(owner_id=777, creator_webapp_url=None))
    record = await records.save(
        "USER_COMPLAINT",
        {"user_id": 101, "username": "auser", "text": "Please check this giveaway."},
        status="pending",
    )
    message = FakeMessage("/admin complaints")
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=777),
        effective_chat=message.chat,
    )
    context = SimpleNamespace(bot_data={"records": records})

    await complaints.complaints_admin_cmd(update, context, [])
    assert record.id in message.replies[-1][0]

    await complaints.complaints_admin_cmd(update, context, ["view", record.id])
    assert "Please check this giveaway." in message.replies[-1][0]

    await complaints.complaints_admin_cmd(update, context, ["close", record.id])
    closed = await records.get(record.id)
    assert closed.status == "closed"


@pytest.mark.asyncio
async def test_non_owner_cannot_open_complaint_inbox(records, monkeypatch):
    monkeypatch.setattr(complaints, "CONFIG", SimpleNamespace(owner_id=777, creator_webapp_url=None))
    message = FakeMessage("/admin complaints")
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=888),
        effective_chat=message.chat,
    )

    await complaints.complaints_admin_cmd(update, SimpleNamespace(bot_data={"records": records}), [])

    assert "Only the main Owner" in message.replies[-1][0]

@pytest.mark.asyncio
async def test_complaint_cancel_button_clears_pending_state():
    query = FakeQuery(data="complaint:cancel")
    user = SimpleNamespace(id=101, first_name="A User")
    context = SimpleNamespace(user_data={"awaiting_complaint": True}, bot_data={})
    update = SimpleNamespace(callback_query=query, effective_user=user)

    await complaints.complaint_callback(update, context)

    assert context.user_data == {}
    assert query.edits == ["Complaint submission cancelled."]


@pytest.mark.asyncio
async def test_cancel_command_clears_pending_complaint():
    from handlers.giveaway_wizard import cancel_giveaway_setup

    message = FakeMessage("/cancel")
    update = SimpleNamespace(
        callback_query=None,
        effective_message=message,
        effective_chat=message.chat,
    )
    context = SimpleNamespace(user_data={"awaiting_complaint": True})

    await cancel_giveaway_setup(update, context)

    assert context.user_data == {}
    assert "Complaint submission cancelled." in message.replies[-1][0]


@pytest.mark.asyncio
async def test_pending_private_complaint_is_not_echoed_into_a_group(records):
    message = FakeMessage("This is private complaint text.", chat_type="group")
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=101, first_name="A User"),
        effective_chat=message.chat,
    )
    context = SimpleNamespace(
        user_data={"awaiting_complaint": True},
        bot_data={"records": records},
        bot=SimpleNamespace(),
    )

    handled = await complaints.handle_complaint_text(update, context)

    assert handled is True
    assert message.replies == []
    assert context.user_data["awaiting_complaint"] is True
    assert await records.find("USER_COMPLAINT", user_id=101) == []


@pytest.mark.asyncio
async def test_complaint_profile_link_works_without_username(fake_bot, records, monkeypatch):
    monkeypatch.setattr(complaints, "CONFIG", SimpleNamespace(owner_id=777, creator_webapp_url=None))
    message = FakeMessage("The bot menu is not responding.")
    user = SimpleNamespace(id=202, first_name="No", last_name="Username", username=None)
    update = SimpleNamespace(
        effective_message=message,
        effective_user=user,
        effective_chat=message.chat,
    )
    context = SimpleNamespace(
        user_data={"awaiting_complaint": True},
        bot_data={"records": records},
        bot=fake_bot,
    )

    await complaints.handle_complaint_text(update, context)

    saved = await records.find("USER_COMPLAINT", user_id=202)
    assert len(saved) == 1
    assert saved[0].data["first_name"] == "No"
    assert saved[0].data["last_name"] == "Username"
    assert saved[0].data["username"] == ""
    assert saved[0].data["profile_link"] == "tg://user?id=202"
    assert "Name: No Username" in fake_bot.sent[0][1]
    assert "Username:" not in fake_bot.sent[0][1]
    assert 'href="tg://user?id=202"' in fake_bot.sent[0][1]
    assert "The bot menu is not responding." in fake_bot.sent[0][1]


@pytest.mark.asyncio
async def test_owner_complaint_view_shows_name_id_and_id_based_profile_link(records, monkeypatch):
    monkeypatch.setattr(complaints, "CONFIG", SimpleNamespace(owner_id=777, creator_webapp_url=None))
    record = await records.save(
        "USER_COMPLAINT",
        {
            "user_id": 303,
            "first_name": "Profile",
            "last_name": "Test",
            "username": "",
            "profile_link": "tg://user?id=303",
            "text": "The voting button gives an error.",
        },
        status="pending",
    )
    message = FakeMessage("/admin complaints")
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=777),
        effective_chat=message.chat,
    )
    await complaints.complaints_admin_cmd(update, SimpleNamespace(bot_data={"records": records}), ["view", record.id])

    rendered = message.replies[-1][0]
    assert "Profile Test" in rendered
    assert "303" in rendered
    assert 'href="tg://user?id=303"' in rendered
    assert "The voting button gives an error." in rendered


@pytest.mark.asyncio
async def test_owner_reply_is_sent_only_to_selected_complaint_user(records, fake_bot, monkeypatch):
    monkeypatch.setattr(complaints, "CONFIG", SimpleNamespace(owner_id=777, creator_webapp_url=None))
    record = await records.save(
        "USER_COMPLAINT",
        {"user_id": 101, "first_name": "Selected", "text": "My issue is fixed?"},
        status="pending",
    )
    message = FakeMessage("/admin complaints reply")
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=777),
        effective_chat=message.chat,
    )
    context = SimpleNamespace(bot_data={"records": records, "audit_service": None}, bot=fake_bot)

    await complaints.complaints_admin_cmd(
        update, context, ["reply", record.id, "The issue has been fixed. Please try again."]
    )

    assert fake_bot.sent
    assert fake_bot.sent[-1][0] == 101
    assert len(fake_bot.sent) == 1
    assert "The issue has been fixed. Please try again." in fake_bot.sent[-1][1]
    updated = await records.get(record.id)
    assert updated.status == "replied"
    assert updated.data["reply_recipient_id"] == 101
    assert updated.data["reply_text"] == "The issue has been fixed. Please try again."
    assert "Reply sent privately" in message.replies[-1][0]


@pytest.mark.asyncio
async def test_non_owner_cannot_send_complaint_reply(records, fake_bot, monkeypatch):
    monkeypatch.setattr(complaints, "CONFIG", SimpleNamespace(owner_id=777, creator_webapp_url=None))
    record = await records.save(
        "USER_COMPLAINT", {"user_id": 101, "text": "Issue"}, status="pending"
    )
    message = FakeMessage("/admin complaints reply")
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=888),
        effective_chat=message.chat,
    )
    context = SimpleNamespace(bot_data={"records": records}, bot=fake_bot)

    await complaints.complaints_admin_cmd(update, context, ["reply", record.id, "Private reply"])

    assert fake_bot.sent == []
    assert (await records.get(record.id)).status == "pending"
    assert "Only the main Owner" in message.replies[-1][0]


@pytest.mark.asyncio
async def test_closed_complaint_cannot_be_replied_to(records, fake_bot, monkeypatch):
    monkeypatch.setattr(complaints, "CONFIG", SimpleNamespace(owner_id=777, creator_webapp_url=None))
    record = await records.save(
        "USER_COMPLAINT", {"user_id": 101, "text": "Issue"}, status="closed"
    )
    message = FakeMessage("/admin complaints reply")
    update = SimpleNamespace(
        effective_message=message,
        effective_user=SimpleNamespace(id=777),
        effective_chat=message.chat,
    )
    context = SimpleNamespace(bot_data={"records": records}, bot=fake_bot)

    await complaints.complaints_admin_cmd(update, context, ["reply", record.id, "Private reply"])

    assert fake_bot.sent == []
    assert "closed" in message.replies[-1][0].lower()
    assert (await records.get(record.id)).status == "closed"
