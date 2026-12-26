import pytest
from types import SimpleNamespace
from services.membership_service import get_vote_required_channels
from services.vote_service import VoteService, VoteError


@pytest.mark.asyncio
async def test_self_voting_disabled(records, audit):
    """Spec requirement: self-vote disabled — a participant cannot vote
    for their own entry."""
    vs = VoteService(records, audit)
    participant = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 999, "votes": 0, "name": "Self"}, status="approved"
    )
    with pytest.raises(VoteError, match="self_vote"):
        await vs.cast_vote("g1", participant.id, voter_id=999)
    p = await records.get(participant.id)
    assert p.data["votes"] == 0


@pytest.mark.asyncio
async def test_duplicate_vote_rejected(records, audit):
    vs = VoteService(records, audit)
    participant = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 999, "votes": 0, "name": "P"}, status="approved"
    )
    await vs.cast_vote("g1", participant.id, voter_id=111)
    with pytest.raises(VoteError):
        await vs.cast_vote("g1", participant.id, voter_id=111)


@pytest.mark.asyncio
async def test_one_vote_per_participant_multiple_allowed_per_giveaway(records, audit):
    """Spec requirement: one vote per contestant — a voter who already
    voted for one contestant CAN also vote for a *different* contestant
    in the same giveaway, but cannot vote twice for the same contestant."""
    vs = VoteService(records, audit)
    p1 = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 1, "votes": 0, "name": "P1"}, status="approved"
    )
    p2 = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 2, "votes": 0, "name": "P2"}, status="approved"
    )
    await vs.cast_vote("g1", p1.id, voter_id=111)
    await vs.cast_vote("g1", p2.id, voter_id=111)
    assert (await records.get(p1.id)).data["votes"] == 1
    assert (await records.get(p2.id)).data["votes"] == 1

    with pytest.raises(VoteError, match="already_voted"):
        await vs.cast_vote("g1", p1.id, voter_id=111)
    assert (await records.get(p1.id)).data["votes"] == 1


@pytest.mark.asyncio
async def test_host_add_and_undo(records, audit):
    vs = VoteService(records, audit)
    participant = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 999, "votes": 0, "name": "P"}, status="approved"
    )
    await vs.add_manual_vote("g1", participant.id, host_id=1, amount=10)
    p = await records.get(participant.id)
    assert p.data["votes"] == 10

    await vs.undo_last_manual_action("g1", host_id=1)
    p = await records.get(participant.id)
    assert p.data["votes"] == 0


@pytest.mark.asyncio
async def test_vote_deduction_and_restoration_idempotent(records, audit):
    vs = VoteService(records, audit)
    participant = await records.save(
        "PARTICIPANT", {"giveaway_id": "g1", "telegram_id": 999, "votes": 0, "name": "P"}, status="approved"
    )
    await vs.cast_vote("g1", participant.id, voter_id=555)

    await vs.deduct_for_membership_leave("g1", 555, participant.id)
    p = await records.get(participant.id)
    assert p.data["votes"] == 0

    # Calling deduct again should be a no-op (idempotent)
    await vs.deduct_for_membership_leave("g1", 555, participant.id)
    p = await records.get(participant.id)
    assert p.data["votes"] == 0

    await vs.restore_after_membership_rejoin("g1", 555, participant.id)
    p = await records.get(participant.id)
    assert p.data["votes"] == 1

    # Restoring again should not double-count
    await vs.restore_after_membership_rejoin("g1", 555, participant.id)
    p = await records.get(participant.id)
    assert p.data["votes"] == 1


@pytest.mark.asyncio
async def test_multi_vote_off_allows_only_one_total_vote_per_campaign(records, audit):
    await records.save(
        "GIVEAWAY",
        {"multi_vote_enabled": False, "state": "ACTIVE"},
        record_id="g-off",
    )
    vs = VoteService(records, audit)
    p1 = await records.save(
        "PARTICIPANT", {"giveaway_id": "g-off", "telegram_id": 1, "votes": 0, "name": "P1"}, status="approved"
    )
    p2 = await records.save(
        "PARTICIPANT", {"giveaway_id": "g-off", "telegram_id": 2, "votes": 0, "name": "P2"}, status="approved"
    )

    await vs.cast_vote("g-off", p1.id, voter_id=111)
    await vs.cast_vote("g-off", p2.id, voter_id=111)

    assert (await records.get(p1.id)).data["votes"] == 0
    assert (await records.get(p2.id)).data["votes"] == 1


@pytest.mark.asyncio
async def test_multi_vote_mode_is_per_campaign(records, audit):
    await records.save("GIVEAWAY", {"multi_vote_enabled": False}, record_id="g-off")
    await records.save("GIVEAWAY", {"multi_vote_enabled": True}, record_id="g-on")
    vs = VoteService(records, audit)
    participants = {}
    for gid, suffix in [("g-off", "A"), ("g-on", "B")]:
        participants[gid] = []
        for number in (1, 2):
            participants[gid].append(await records.save(
                "PARTICIPANT",
                {"giveaway_id": gid, "telegram_id": number, "votes": 0, "name": f"{suffix}{number}"},
                status="approved",
            ))

    await vs.cast_vote("g-off", participants["g-off"][0].id, voter_id=777)
    await vs.cast_vote("g-on", participants["g-on"][0].id, voter_id=777)
    await vs.cast_vote("g-on", participants["g-on"][1].id, voter_id=777)

    await vs.cast_vote("g-off", participants["g-off"][1].id, voter_id=777)

    assert (await records.get(participants["g-off"][0].id)).data["votes"] == 0
    assert (await records.get(participants["g-off"][1].id)).data["votes"] == 1
    assert (await records.get(participants["g-on"][0].id)).data["votes"] == 1
    assert (await records.get(participants["g-on"][1].id)).data["votes"] == 1



@pytest.mark.asyncio
async def test_self_voting_can_be_enabled_per_giveaway(records, audit):
    await records.save(
        "GIVEAWAY",
        {"allow_self_vote": True, "multi_vote_enabled": True, "state": "ACTIVE"},
        record_id="g-self",
    )
    vs = VoteService(records, audit)
    participant = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "g-self", "telegram_id": 999, "votes": 0, "name": "Self"},
        status="approved",
    )

    vote = await vs.cast_vote("g-self", participant.id, voter_id=999)

    assert vote.data["voter_id"] == 999
    assert (await records.get(participant.id)).data["votes"] == 1


@pytest.mark.asyncio
async def test_self_voting_stays_disabled_for_legacy_giveaways(records, audit):
    await records.save(
        "GIVEAWAY",
        {"multi_vote_enabled": True, "state": "ACTIVE"},
        record_id="g-legacy",
    )
    vs = VoteService(records, audit)
    participant = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "g-legacy", "telegram_id": 999, "votes": 0, "name": "Legacy"},
        status="approved",
    )

    with pytest.raises(VoteError, match="self_vote"):
        await vs.cast_vote("g-legacy", participant.id, voter_id=999)
    assert (await records.get(participant.id)).data["votes"] == 0


def test_voting_gate_always_includes_global_and_campaign_channels():
    from types import SimpleNamespace
    from config import CONFIG
    from handlers.voting import _vote_required_channels

    giveaway = SimpleNamespace(data={
        "required_channels": ["@campaign_channel", CONFIG.required_channel, -1001234567890],
        "channel_id": -1009876543210,
    })
    required = _vote_required_channels(giveaway)

    assert required[0] == CONFIG.required_channel
    assert "@campaign_channel" in required
    assert -1001234567890 in required
    assert -1009876543210 in required  # voting channel itself is mandatory
    assert len([item for item in required if str(item) == str(CONFIG.required_channel)]) == 1


def test_vote_membership_gate_always_includes_actual_voting_channel_and_deduplicates():
    giveaway = SimpleNamespace(data={
        "channel_id": -1001234567890,
        "required_channels": [-1002222222222, -1001234567890, "@community"],
    })
    required = get_vote_required_channels(giveaway, global_channel=-1003333333333)
    assert required == [
        -1003333333333,
        -1002222222222,
        -1001234567890,
        "@community",
    ]


@pytest.mark.asyncio
async def test_vote_deep_link_requires_actual_voting_channel_before_confirmation():
    from handlers.voting import begin_vote_flow

    voting_channel = -1001234567890
    participant = SimpleNamespace(
        type="PARTICIPANT",
        status="approved",
        data={
            "giveaway_id": "gate-giveaway",
            "telegram_id": 90001,
            "name": "Contestant",
        },
    )
    giveaway = SimpleNamespace(data={
        "state": "ACTIVE",
        "title": "Channel Gate Test",
        "channel_id": voting_channel,
        "required_channels": [],
    })

    class Message:
        def __init__(self):
            self.chat = SimpleNamespace(type="private")
            self.replies = []

        async def reply_text(self, text, parse_mode=None, reply_markup=None):
            self.replies.append((text, reply_markup))

    class Bot:
        async def get_chat(self, chat_id):
            assert chat_id == voting_channel
            return SimpleNamespace(
                username="voting_channel",
                title="Voting Channel",
                invite_link=None,
            )

    class Membership:
        checked_channels = None

        async def check_membership_of_all(self, user_id, channels):
            self.checked_channels = list(channels)
            return "not_member", [voting_channel]

    message = Message()
    user = SimpleNamespace(id=70001, full_name="Voter", username="voter")
    membership = Membership()
    context = SimpleNamespace(
        bot=Bot(),
        bot_data={
            "vote_service": SimpleNamespace(
                records=SimpleNamespace(get=lambda _record_id: _return(participant)),
                self_voting_enabled=lambda _giveaway_id: _return(True),
            ),
            "giveaway_service": SimpleNamespace(get=lambda _giveaway_id: _return(giveaway)),
            "membership_service": membership,
        },
    )
    update = SimpleNamespace(
        effective_user=user,
        effective_message=message,
    )

    await begin_vote_flow(update, context, "participant-record")

    assert voting_channel in membership.checked_channels
    assert len(message.replies) == 1
    prompt, keyboard = message.replies[0]
    assert "CHANNEL MEMBERSHIP REQUIRED" in prompt
    assert "Your vote will not be counted" in prompt
    assert keyboard.inline_keyboard[0][0].url == "https://t.me/voting_channel"
    assert keyboard.inline_keyboard[-1][0].callback_data.startswith("vote_membership")


async def _return(value):
    return value


@pytest.mark.asyncio
async def test_deducted_votes_keep_their_multi_vote_slot_reserved(records, audit):
    await records.save("GIVEAWAY", {"multi_vote_enabled": False}, record_id="deduct-off")
    await records.save("GIVEAWAY", {"multi_vote_enabled": True}, record_id="deduct-on")
    vs = VoteService(records, audit)

    off_p1 = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "deduct-off", "telegram_id": 1, "votes": 0, "name": "OFF A"},
        status="approved",
    )
    off_p2 = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "deduct-off", "telegram_id": 2, "votes": 0, "name": "OFF B"},
        status="approved",
    )
    on_p1 = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "deduct-on", "telegram_id": 3, "votes": 0, "name": "ON A"},
        status="approved",
    )
    on_p2 = await records.save(
        "PARTICIPANT",
        {"giveaway_id": "deduct-on", "telegram_id": 4, "votes": 0, "name": "ON B"},
        status="approved",
    )

    # Multi OFF: membership deduction removes the visible count, but the
    # same vote record can still move to a new contestant without subtracting twice.
    original = await vs.cast_vote("deduct-off", off_p1.id, voter_id=501)
    await vs.deduct_for_membership_leave("deduct-off", 501, off_p1.id)
    assert await vs.has_voted("deduct-off", off_p2.id, 501)
    moved = await vs.cast_vote("deduct-off", off_p2.id, voter_id=501)
    assert moved.id == original.id
    assert (await records.get(off_p1.id)).data["votes"] == 0
    assert (await records.get(off_p2.id)).data["votes"] == 1

    # Multi ON: the deducted slot remains reserved for that contestant,
    # while a different contestant still has its own independent slot.
    await vs.cast_vote("deduct-on", on_p1.id, voter_id=502)
    await vs.deduct_for_membership_leave("deduct-on", 502, on_p1.id)
    assert await vs.has_voted("deduct-on", on_p1.id, 502)
    assert not await vs.has_voted("deduct-on", on_p2.id, 502)
    await vs.cast_vote("deduct-on", on_p2.id, voter_id=502)


@pytest.mark.asyncio
async def test_duplicate_confirm_edits_old_prompt_without_sending_another_chat_message():
    from handlers.voting import vote_confirm_callback
    from security.callbacks import encode

    events = []
    participant = SimpleNamespace(
        type="PARTICIPANT",
        status="approved",
        data={"giveaway_id": "g1", "telegram_id": 900, "name": "Alice"},
    )
    giveaway = SimpleNamespace(data={"state": "ACTIVE", "title": "Test giveaway"})

    class Message:
        def __init__(self):
            self.chat = SimpleNamespace(type="private")
            self.replies = []
            self.edits = []

        async def edit_text(self, text, reply_markup=None):
            self.edits.append((text, reply_markup))
            events.append("confirmation_edited")

        async def edit_reply_markup(self, reply_markup=None):
            self.edits.append((None, reply_markup))

        async def reply_text(self, text, **kwargs):
            self.replies.append(text)

    class Query:
        id = "callback-duplicate"
        data = encode("vote_confirm", "participant-1")

        def __init__(self):
            self.message = Message()
            self.answers = []

        async def answer(self, text=None, show_alert=False):
            self.answers.append((text, show_alert))

    class VoteServiceFake:
        records = SimpleNamespace(get=lambda _pid: _return(participant))

        async def self_voting_enabled(self, _gid):
            return True

        async def cast_vote(self, *_args, **_kwargs):
            raise VoteError("already_voted")

    class AntiAbuse:
        def is_replay(self, _query_id):
            return False

        def allow_vote(self, _user_id):
            return True

    query = Query()
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=111, full_name="Voter", username="voter"),
    )
    context = SimpleNamespace(
        bot=SimpleNamespace(),
        bot_data={
            "anti_abuse": AntiAbuse(),
            "vote_service": VoteServiceFake(),
            "giveaway_service": SimpleNamespace(get=lambda _gid: _return(giveaway)),
            "membership_service": SimpleNamespace(
                check_membership_of_all=lambda _uid, _channels: _return(("member", []))
            ),
        },
    )

    await vote_confirm_callback(update, context)

    assert len(query.message.edits) == 1
    assert "already been recorded" in query.message.edits[0][0]
    assert query.message.edits[0][1] is None
    assert query.message.replies == []


@pytest.mark.asyncio
async def test_successful_vote_acknowledges_before_slow_projection_refresh():
    from handlers.voting import vote_confirm_callback
    from security.callbacks import encode

    events = []
    participant = SimpleNamespace(
        type="PARTICIPANT",
        status="approved",
        data={"giveaway_id": "g2", "telegram_id": 900, "name": "Bob"},
    )
    giveaway = SimpleNamespace(data={"state": "ACTIVE", "title": "Test giveaway"})

    class Message:
        def __init__(self):
            self.chat = SimpleNamespace(type="private")
            self.replies = []
            self.edits = []

        async def edit_text(self, text, reply_markup=None):
            self.edits.append((text, reply_markup))
            events.append("confirmation_edited")

        async def edit_reply_markup(self, reply_markup=None):
            self.edits.append((None, reply_markup))

        async def reply_text(self, text, **kwargs):
            self.replies.append(text)

    class Query:
        id = "callback-success"
        data = encode("vote_confirm", "participant-2")

        def __init__(self):
            self.message = Message()

        async def answer(self, text=None, show_alert=False):
            pass

    class VoteServiceFake:
        records = SimpleNamespace(get=lambda _pid: _return(participant))

        async def self_voting_enabled(self, _gid):
            return True

        async def cast_vote(self, *_args, **_kwargs):
            events.append("vote_saved")
            return SimpleNamespace(id="vote-1")

    class AntiAbuse:
        def is_replay(self, _query_id):
            return False

        def allow_vote(self, _user_id):
            return True

    class ContestantService:
        async def refresh_card(self, _bot, _participant_id):
            events.append("projection_refresh")

    query = Query()
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=112, full_name="Voter", username="voter"),
    )
    context = SimpleNamespace(
        bot=SimpleNamespace(),
        bot_data={
            "anti_abuse": AntiAbuse(),
            "vote_service": VoteServiceFake(),
            "giveaway_service": SimpleNamespace(get=lambda _gid: _return(giveaway)),
            "membership_service": SimpleNamespace(
                check_membership_of_all=lambda _uid, _channels: _return(("member", []))
            ),
            "contestant_service": ContestantService(),
        },
    )

    await vote_confirm_callback(update, context)

    assert events.index("vote_saved") < events.index("confirmation_edited")
    assert events.index("confirmation_edited") < events.index("projection_refresh")
    assert "recorded successfully" in query.message.edits[0][0]
    assert query.message.edits[0][1] is None
    assert query.message.replies == []
