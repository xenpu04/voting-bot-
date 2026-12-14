from __future__ import annotations

import pytest
from handlers import moderation as moderation_handlers
from services.participant_service import ParticipantService


class FakeUser:
    def __init__(self, user_id):
        self.id = user_id


class FakeQuery:
    def __init__(self, data, user_id=77):
        self.data = data
        self.from_user = FakeUser(user_id)
        self.message = object()
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class FakeUpdate:
    def __init__(self, query, user_id=77):
        self.callback_query = query
        self.effective_user = FakeUser(user_id)


class FakeBot:
    def __init__(self):
        self.messages = []

    async def send_message(self, chat_id, text):
        self.messages.append((chat_id, text))


class FakePermissions:
    def __init__(self, allowed=True):
        self.allowed = allowed

    def is_bot_admin(self, user_id):
        return self.allowed

    async def is_review_admin(self, giveaway_id, user_id):
        return self.allowed


class FakeContext:
    def __init__(self, bot_data, bot):
        self.bot_data = bot_data
        self.bot = bot


@pytest.mark.asyncio
async def test_photo_review_approval_changes_photo_only(records, audit, monkeypatch):
    participant = await records.save(
        "PARTICIPANT", {"giveaway_id": "gw1", "telegram_id": 42, "name": "Private Name", "photo_status": "pending_review"}, status="approved"
    )
    review = await records.save(
        "PHOTO_REVIEW", {"giveaway_id": "gw1", "participant_id": participant.id, "telegram_id": 42}, status="pending"
    )
    ps = ParticipantService(records, audit, moderation=None)
    monkeypatch.setattr(moderation_handlers, "safe_edit", _fake_safe_edit)
    monkeypatch.setattr(moderation_handlers, "current_html", lambda message: "Photo review card")

    query = FakeQuery(f"photo_ok:{review.id}")
    bot = FakeBot()
    context = FakeContext({"participant_service": ps, "permissions": FakePermissions()}, bot)
    await moderation_handlers.photo_review_callback(FakeUpdate(query), context)

    updated_participant = await records.get(participant.id)
    updated_review = await records.get(review.id)
    assert updated_participant.status == "approved"  # entry status is untouched
    assert updated_participant.data["photo_status"] == "approved"
    assert updated_review.status == "approved"
    assert any("photo has been approved" in text for _, text in bot.messages)


@pytest.mark.asyncio
async def test_photo_review_rejection_is_atomic_and_entry_remains_approved(records, audit, monkeypatch):
    participant = await records.save(
        "PARTICIPANT", {"giveaway_id": "gw1", "telegram_id": 42, "name": "Private Name", "photo_status": "pending_review"}, status="approved"
    )
    review = await records.save(
        "PHOTO_REVIEW", {"giveaway_id": "gw1", "participant_id": participant.id, "telegram_id": 42}, status="pending"
    )
    ps = ParticipantService(records, audit, moderation=None)
    monkeypatch.setattr(moderation_handlers, "safe_edit", _fake_safe_edit)
    monkeypatch.setattr(moderation_handlers, "current_html", lambda message: "Photo review card")

    query = FakeQuery(f"photo_no:{review.id}")
    bot = FakeBot()
    context = FakeContext({"participant_service": ps, "permissions": FakePermissions()}, bot)
    await moderation_handlers.photo_review_callback(FakeUpdate(query), context)

    updated_participant = await records.get(participant.id)
    assert updated_participant.status == "approved"
    assert updated_participant.data["photo_status"] == "rejected"
    assert (await records.get(review.id)).status == "rejected"


@pytest.mark.asyncio
async def test_photo_review_unauthorized_user_cannot_decide(records, audit, monkeypatch):
    participant = await records.save(
        "PARTICIPANT", {"giveaway_id": "gw1", "telegram_id": 42, "photo_status": "pending_review"}, status="approved"
    )
    review = await records.save(
        "PHOTO_REVIEW", {"giveaway_id": "gw1", "participant_id": participant.id, "telegram_id": 42}, status="pending"
    )
    ps = ParticipantService(records, audit, moderation=None)
    query = FakeQuery(f"photo_ok:{review.id}")
    context = FakeContext({"participant_service": ps, "permissions": FakePermissions(allowed=False)}, FakeBot())
    await moderation_handlers.photo_review_callback(FakeUpdate(query), context)
    assert (await records.get(review.id)).status == "pending"
    # Early acknowledgement is non-alerting; unauthorized decisions are still blocked.
    assert query.answers[0][0] == "Processing photo review…"
    assert query.answers[0][1] is False


async def _fake_safe_edit(query, text, parse_mode=None, reply_markup=None):
    query.edited_text = text

class FakePhotoSize:
    file_id = "photo-file-123"


class FakePhotoMessage:
    def __init__(self):
        self.photo = [FakePhotoSize()]
        self.replies = []

    async def reply_text(self, text):
        self.replies.append(text)


class FakeImageModeration:
    async def classify_photo(self, file_id):
        from services.ai_moderation import Classification
        return Classification.SUSPICIOUS, "Ambiguous image content"


class FakeGiveawayService:
    async def get(self, giveaway_id):
        from types import SimpleNamespace
        return SimpleNamespace(
            data={
                "state": "ACTIVE",
                "image_protection": True,
                "title": "Private Test Campaign",
                "review_chat_id": -100123,
            }
        )


class PhotoFakeBot(FakeBot):
    def __init__(self):
        super().__init__()
        self.photos = []

    async def send_photo(self, chat_id, photo, caption, parse_mode=None, reply_markup=None):
        self.photos.append((chat_id, photo, caption, reply_markup))


class PhotoFakeUpdate:
    def __init__(self, message):
        self.message = message
        self.effective_user = FakeUser(420042)


class PhotoFakeContext:
    def __init__(self, bot_data, bot):
        self.bot_data = bot_data
        self.bot = bot
        self.user_data = {"awaiting_photo_for": "gw-photo"}


@pytest.mark.asyncio
async def test_shared_photo_review_redacts_identity_but_owner_receives_private_details(records, audit):
    from handlers.image_protection import handle_photo_message

    participant = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "gw-photo", "telegram_id": 420042, "name": "Private Submitted Name"},
        status="approved",
    )
    ps = ParticipantService(records, audit, moderation=None)
    bot = PhotoFakeBot()
    context = PhotoFakeContext(
        {
            "participant_service": ps,
            "image_moderation": FakeImageModeration(),
            "giveaway_service": FakeGiveawayService(),
        },
        bot,
    )
    message = FakePhotoMessage()
    consumed = await handle_photo_message(PhotoFakeUpdate(message), context)

    assert consumed is True
    assert len(bot.photos) == 2  # shared reviewer card + Owner-private detail copy
    shared_caption = bot.photos[0][2]
    owner_caption = bot.photos[1][2]
    assert "Private Submitted Name" not in shared_caption
    assert "420042" not in shared_caption
    assert "••••0042" in shared_caption
    assert "Private Submitted Name" in owner_caption
    assert "420042" in owner_caption
    saved_participant = await records.get(participant.id)
    assert saved_participant.status == "approved"
    assert saved_participant.data["photo_status"] == "pending_review"
    review = await records.find_one("PHOTO_REVIEW", participant_id=participant.id)
    assert review is not None and review.status == "pending"

@pytest.mark.asyncio
async def test_photo_submission_does_not_create_second_pending_review(records, audit):
    from handlers.image_protection import handle_photo_message

    participant = await records.save(
        "PARTICIPANT", {"giveaway_id": "gw-photo", "telegram_id": 420042, "name": "Private Name"}, status="approved"
    )
    await records.save(
        "PHOTO_REVIEW", {"giveaway_id": "gw-photo", "participant_id": participant.id, "telegram_id": 420042}, status="pending"
    )
    ps = ParticipantService(records, audit, moderation=None)
    image = FakeImageModeration()
    bot = PhotoFakeBot()
    context = PhotoFakeContext(
        {"participant_service": ps, "image_moderation": image, "giveaway_service": FakeGiveawayService()}, bot
    )
    message = FakePhotoMessage()
    assert await handle_photo_message(PhotoFakeUpdate(message), context) is True
    assert any("already waiting for review" in text for text in message.replies)
    assert await records.find("PHOTO_REVIEW", participant_id=participant.id) and len(await records.find("PHOTO_REVIEW", participant_id=participant.id)) == 1
    assert not bot.photos


def test_image_moderation_uses_current_groq_vision_model():
    from services.image_moderation import IMAGE_MODEL
    assert IMAGE_MODEL == "qwen/qwen3.8-27b"
