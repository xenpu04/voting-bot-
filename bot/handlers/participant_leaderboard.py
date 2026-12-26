"""
Participant-only giveaway insights in the Bot's private chat.
Every callback re-checks entry ownership and giveaway membership.
"""
from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from security.callbacks import decode
from services.leaderboard import LeaderboardService
from utils.formatting import esc, heading
from utils.keyboards import (
    participant_entries_keyboard,
    participant_leaderboard_keyboard,
    participant_voters_keyboard,
)
from utils.telegram_helpers import safe_edit

ENTRY_PAGE_SIZE = 8
STANDINGS_PAGE_SIZE = 10
VOTERS_PAGE_SIZE = 15


def _page(args: list[str], index: int) -> int:
    try:
        return max(1, int(args[index]))
    except (IndexError, TypeError, ValueError):
        return 1


async def _require_private_callback(query) -> bool:
    chat = getattr(getattr(query, "message", None), "chat", None)
    if getattr(chat, "type", None) != "private":
        await query.answer("Open My Participation in the Bot's private chat.", show_alert=True)
        return False
    return True


async def _show_entries(query, context: ContextTypes.DEFAULT_TYPE, page: int = 1) -> None:
    leaderboard: LeaderboardService = context.bot_data["leaderboard"]
    entries = await leaderboard.entries_for_user(query.from_user.id)
    if not entries:
        await safe_edit(
            query,
            heading("👤", "MY PARTICIPATION") + "\n\n"
            "No approved or pending giveaway entries were found for this account.",
            parse_mode="HTML",
            reply_markup=participant_entries_keyboard([], 1, 1),
        )
        return

    total_pages = max(1, (len(entries) + ENTRY_PAGE_SIZE - 1) // ENTRY_PAGE_SIZE)
    safe_page = max(1, min(page, total_pages))
    offset = (safe_page - 1) * ENTRY_PAGE_SIZE
    selected = entries[offset:offset + ENTRY_PAGE_SIZE]
    lines = [heading("👤", "MY PARTICIPATION"), "", "Choose a giveaway to open its standings."]
    for index, entry in enumerate(selected, offset + 1):
        state = "LIVE" if entry["giveaway_state"] in {"ACTIVE", "RUNNING", "OPEN"} else entry["giveaway_state"]
        pending = " · PENDING REVIEW" if entry["entry_status"] == "pending_review" else ""
        lines.append(
            f"{index}. <b>{esc(entry['giveaway_title'])}</b>\n"
            f"   Your entry: {esc(entry['participant_name'])} · {esc(state)}{pending}"
        )
    lines.append(f"\nPage {safe_page}/{total_pages}")
    await safe_edit(
        query, "\n".join(lines), parse_mode="HTML",
        reply_markup=participant_entries_keyboard(selected, safe_page, total_pages),
    )


async def my_participation_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await _require_private_callback(query):
        return
    await query.answer()
    await _show_entries(query, context, 1)


async def participant_entries_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await _require_private_callback(query):
        return
    _, args = decode(query.data)
    await query.answer()
    await _show_entries(query, context, _page(args, 0))


async def participant_leaderboard_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await _require_private_callback(query):
        return
    _, args = decode(query.data)
    own_id = args[0] if args else ""
    requested_page = _page(args, 1)
    records = context.bot_data["records"]
    own_entry = await records.get(own_id)
    if (
        own_entry is None or own_entry.type != "PARTICIPANT"
        or int(own_entry.data.get("telegram_id", 0) or 0) != int(update.effective_user.id)
    ):
        await query.answer("This entry is not linked to your account.", show_alert=True)
        return
    giveaway_id = str(own_entry.data.get("giveaway_id") or "")
    giveaway = await records.get(giveaway_id)
    if giveaway is None or giveaway.type != "GIVEAWAY":
        await query.answer("This giveaway is no longer available.", show_alert=True)
        return

    await query.answer()
    leaderboard: LeaderboardService = context.bot_data["leaderboard"]
    ranked = await leaderboard.ranked_all(giveaway_id)
    pages = max(1, (len(ranked) + STANDINGS_PAGE_SIZE - 1) // STANDINGS_PAGE_SIZE)
    page = min(requested_page, pages)
    offset = (page - 1) * STANDINGS_PAGE_SIZE
    selected = ranked[offset:offset + STANDINGS_PAGE_SIZE]
    own_rank = next((i for i, item in enumerate(ranked) if item.id == own_id), None)
    own_votes = await leaderboard.vote_count(giveaway_id, own_id)
    total_votes = sum(max(0, int(item.data.get("votes", 0) or 0)) for item in ranked)

    lines = [
        heading("🏆", "GIVEAWAY STANDINGS"),
        f"<b>{esc(giveaway.data.get('title') or 'Giveaway')}</b>",
        "",
    ]
    if own_rank is not None:
        lines.append(f"Your position: <b>#{own_rank + 1}</b> · <b>{own_votes}</b> votes")
        if own_rank == 0:
            lines.append("You are currently leading.")
        else:
            previous_votes = max(0, int(ranked[own_rank - 1].data.get("votes", 0) or 0))
            gap = max(0, previous_votes - own_votes)
            lines.append(
                f"<b>{gap}</b> vote(s) behind #{own_rank}." if gap
                else "Tied on votes with the entry above you."
            )
    elif own_entry.status == "pending_review":
        lines.append("Your entry is pending review and is not included in the ranking yet.")
    elif own_entry.data.get("disqualified"):
        lines.append("Your entry is currently disqualified and is not included in the ranking.")
    else:
        lines.append("Your entry is not currently included in the ranking.")
    lines.extend(["", f"Total counted votes: <b>{total_votes}</b>", ""])
    if not ranked:
        lines.append("No approved contestants are in the ranking yet.")
    else:
        for index, participant in enumerate(selected, offset + 1):
            votes = max(0, int(participant.data.get("votes", 0) or 0))
            lines.append(
                f"{index}. <b>{esc(participant.data.get('name') or 'Contestant')}</b> · <b>{votes}</b> votes"
            )
        lines.append("\nChoose any contestant below to view their recorded voters.")
    lines.append(f"Page {page}/{pages}")
    await safe_edit(
        query, "\n".join(lines), parse_mode="HTML",
        reply_markup=participant_leaderboard_keyboard(own_id, ranked, page, pages),
    )


async def participant_voters_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await _require_private_callback(query):
        return
    _, args = decode(query.data)
    own_id = args[0] if len(args) > 0 else ""
    target_id = args[1] if len(args) > 1 else ""
    page = _page(args, 2)
    records = context.bot_data["records"]
    own_entry = await records.get(own_id)
    target = await records.get(target_id)
    caller_id = int(update.effective_user.id)
    if (
        own_entry is None or own_entry.type != "PARTICIPANT"
        or int(own_entry.data.get("telegram_id", 0) or 0) != caller_id
    ):
        await query.answer("This entry is not linked to your account.", show_alert=True)
        return
    giveaway_id = str(own_entry.data.get("giveaway_id") or "")
    if (
        target is None or target.type != "PARTICIPANT"
        or str(target.data.get("giveaway_id") or "") != giveaway_id
        or target.status != "approved" or target.data.get("disqualified")
    ):
        await query.answer("This contestant is not available in your giveaway.", show_alert=True)
        return

    await query.answer()
    leaderboard: LeaderboardService = context.bot_data["leaderboard"]
    result = await leaderboard.voters_page(
        giveaway_id, target_id, page=page, page_size=VOTERS_PAGE_SIZE
    )
    effective_votes = await leaderboard.vote_count(giveaway_id, target_id)
    lines = [
        heading("👥", "RECORDED VOTERS"),
        f"<b>{esc(target.data.get('name') or 'Contestant')}</b>",
        f"Current tally: <b>{effective_votes}</b> · Individual ballots: <b>{result['total']}</b>",
        "",
    ]
    if not result["voters"]:
        lines.append("No valid individual votes have been recorded for this contestant yet.")
    else:
        start = (result["page"] - 1) * result["page_size"]
        for index, voter in enumerate(result["voters"], start + 1):
            name, username = voter["name"], voter["username"]
            if name and username and username.casefold() not in name.casefold():
                identity = f"{esc(name)} · @{esc(username)}"
            elif name:
                identity = esc(name)
            elif username:
                identity = f"@{esc(username)}"
            else:
                identity = "Telegram user"
            lines.append(f"{index}. {identity}")
    if effective_votes != result["total"]:
        lines.extend([
            "",
            "The tally can differ from this list when the host adjusts votes or older totals lack individual voter records.",
        ])
    lines.extend([
        "",
        "Names/usernames are saved by Telegram when each vote is cast. Numeric Telegram IDs are not shown.",
        f"Page {result['page']}/{result['total_pages']}",
    ])
    await safe_edit(
        query, "\n".join(lines), parse_mode="HTML",
        reply_markup=participant_voters_keyboard(
            own_id, target_id, result["page"], result["total_pages"]
        ),
    )
