from __future__ import annotations

from types import SimpleNamespace

import pytest


# The single bot-wide Force-Join channel checked on normal /start.
GLOBAL_FORCE_JOIN = "@growxchannel"


async def _return(value):
    return value


class FakeMessage:
    def __init__(self):
        self.chat = SimpleNamespace(type="private")
        self.replies = []

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.replies.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None):
        self.replies.append((text, reply_markup))

    async def edit_reply_markup(self, reply_markup=None):
        self.replies.append((None, reply_markup))


class FakeBot:
    def __init__(self, chats):
        self.chats = chats

    async def get_chat(self, chat_id):
        return self.chats[chat_id]


class RecordingMembership:
    def __init__(self, status="not_member", missing=None):
        self.status = status
        self.missing = list(missing or [])
        self.calls = []

    async def check_membership_of_all(self, user_id, channels):
        self.calls.append((int(user_id), list(channels)))
        return self.status, list(self.missing)


def _campaign_update(user_id=70001):
    message = FakeMessage()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(
            id=user_id, first_name="Voter", full_name="Voter", username="voter"
        ),
        effective_chat=message.chat,
        effective_message=message,
        message=message,
    )
    return update, message


@pytest.mark.asyncio
async def test_plain_start_checks_only_the_global_force_join_channel(monkeypatch):
    from handlers import start

    monkeypatch.setattr(
        start, "CONFIG",
        SimpleNamespace(owner_id=99999, required_channel=GLOBAL_FORCE_JOIN),
    )
    membership = RecordingMembership(
        status="not_member", missing=[GLOBAL_FORCE_JOIN]
    )
    update, message = _campaign_update()
    context = SimpleNamespace(
        args=[],
        user_data={},
        bot_data={"membership_service": membership},
    )

    await start.start_cmd(update, context)

    assert membership.calls == [(70001, [GLOBAL_FORCE_JOIN])]
    assert len(message.replies) == 1
    assert "Please join our official channel" in message.replies[0][0]


@pytest.mark.asyncio
async def test_vote_deep_link_skips_plain_start_gate_and_routes_to_vote_flow(monkeypatch):
    from handlers import participant, start

    monkeypatch.setattr(
        start, "CONFIG",
        SimpleNamespace(owner_id=99999, required_channel=GLOBAL_FORCE_JOIN),
    )
    membership = RecordingMembership(
        status="not_member", missing=[GLOBAL_FORCE_JOIN]
    )
    update, message = _campaign_update()
    context = SimpleNamespace(
        args=["vote_participant-A"],
        user_data={},
        bot_data={"membership_service": membership},
    )
    routed = []

    async def fake_join_cmd(routed_update, routed_context, message=None):
        routed.append((list(routed_context.args), message or routed_update.message))

    monkeypatch.setattr(participant, "join_cmd", fake_join_cmd)

    await start.start_cmd(update, context)

    # The vote handler must receive the original payload so it can check
    # the global channel plus this campaign's own channels as one set.
    assert membership.calls == []
    assert routed == [(["vote_participant-A"], message)]
    assert message.replies == []


@pytest.mark.asyncio
async def test_each_vote_checks_global_channel_and_only_its_own_campaign_channel(monkeypatch):
    from handlers import voting

    monkeypatch.setattr(
        voting, "CONFIG",
        SimpleNamespace(required_channel=GLOBAL_FORCE_JOIN),
    )

    cases = [
        ("participant-A", "giveaway-A", -1001001, "giveaway_a"),
        ("participant-C", "giveaway-C", -1003003, "giveaway_c"),
    ]

    for participant_id, giveaway_id, channel_id, username in cases:
        participant = SimpleNamespace(
            type="PARTICIPANT",
            status="approved",
            data={
                "giveaway_id": giveaway_id,
                "telegram_id": 999,
                "name": "Contestant",
            },
        )
        giveaway = SimpleNamespace(data={
            "state": "ACTIVE",
            "title": giveaway_id,
            "channel_id": channel_id,
            # The saved campaign Force-Join channel is the same global
            # B channel here; it must be deduplicated, not cross-mixed.
            "required_channels": [GLOBAL_FORCE_JOIN],
        })
        membership = RecordingMembership(
            status="not_member",
            missing=[GLOBAL_FORCE_JOIN, channel_id],
        )
        message = FakeMessage()
        bot = FakeBot({
            GLOBAL_FORCE_JOIN: SimpleNamespace(
                username="growxchannel", title="GrowX Channel", invite_link=None
            ),
            channel_id: SimpleNamespace(
                username=username, title=f"{giveaway_id} Channel", invite_link=None
            ),
        })
        context = SimpleNamespace(
            bot=bot,
            bot_data={
                "vote_service": SimpleNamespace(
                    records=SimpleNamespace(
                        get=lambda _record_id, rec=participant: _return(rec)
                    ),
                    self_voting_enabled=lambda _giveaway_id: _return(True),
                ),
                "giveaway_service": SimpleNamespace(
                    get=lambda _giveaway_id, rec=giveaway: _return(rec)
                ),
                "membership_service": membership,
            },
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(
                id=70001, first_name="Voter", full_name="Voter", username="voter"
            ),
            effective_message=message,
        )

        await voting.begin_vote_flow(update, context, participant_id)

        assert membership.calls == [(70001, [GLOBAL_FORCE_JOIN, channel_id])]
        assert len(message.replies) == 1
        prompt, keyboard = message.replies[0]
        assert "CHANNEL MEMBERSHIP REQUIRED" in prompt
        assert "Your vote will not be counted" in prompt
        urls = {
            button.url
            for row in keyboard.inline_keyboard
            for button in row
            if getattr(button, "url", None)
        }
        assert urls == {
            "https://t.me/growxchannel",
            f"https://t.me/{username}",
        }
        # The other campaign's hosting channel is never included.
        other_channel = -1003003 if channel_id == -1001001 else -1001001
        assert other_channel not in membership.calls[0][1]


@pytest.mark.asyncio
async def test_confirm_never_counts_vote_until_global_and_campaign_membership_pass(monkeypatch):
    from handlers import voting
    from security.callbacks import encode

    monkeypatch.setattr(
        voting, "CONFIG",
        SimpleNamespace(required_channel=GLOBAL_FORCE_JOIN),
    )
    participant = SimpleNamespace(
        type="PARTICIPANT",
        status="approved",
        data={
            "giveaway_id": "giveaway-A",
            "telegram_id": 999,
            "name": "Contestant A",
        },
    )
    giveaway_channel = -1001001
    giveaway = SimpleNamespace(data={
        "state": "ACTIVE",
        "title": "Giveaway A",
        "channel_id": giveaway_channel,
        "required_channels": [],
    })
    membership = RecordingMembership(
        status="not_member",
        missing=[GLOBAL_FORCE_JOIN, giveaway_channel],
    )

    class VoteServiceFake:
        records = SimpleNamespace(get=lambda _record_id: _return(participant))

        def __init__(self):
            self.cast_calls = 0

        async def self_voting_enabled(self, _giveaway_id):
            return True

        async def cast_vote(self, *_args, **_kwargs):
            self.cast_calls += 1
            return SimpleNamespace(id="unexpected-vote")

    class AntiAbuse:
        def is_replay(self, _query_id):
            return False

        def allow_vote(self, _user_id):
            return True

    message = FakeMessage()

    class Query:
        id = "vote-confirm-missing-membership"
        data = encode("vote_confirm", "participant-A")
        def __init__(self):
            self.message = message

        async def answer(self, text=None, show_alert=False):
            pass

    vote_service = VoteServiceFake()
    bot = FakeBot({
        GLOBAL_FORCE_JOIN: SimpleNamespace(
            username="growxchannel", title="GrowX Channel", invite_link=None
        ),
        giveaway_channel: SimpleNamespace(
            username="giveaway_a", title="Giveaway A", invite_link=None
        ),
    })
    update = SimpleNamespace(
        callback_query=Query(),
        effective_user=SimpleNamespace(
            id=70001, first_name="Voter", full_name="Voter", username="voter"
        ),
    )
    context = SimpleNamespace(
        bot=bot,
        bot_data={
            "anti_abuse": AntiAbuse(),
            "vote_service": vote_service,
            "giveaway_service": SimpleNamespace(
                get=lambda _giveaway_id: _return(giveaway)
            ),
            "membership_service": membership,
        },
    )

    await voting.vote_confirm_callback(update, context)

    assert membership.calls == [(70001, [GLOBAL_FORCE_JOIN, giveaway_channel])]
    assert vote_service.cast_calls == 0
    assert len(message.replies) == 1
    assert "Your vote will not be counted" in message.replies[0][0]
