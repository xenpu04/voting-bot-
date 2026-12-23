"""
handlers/host.py
Host dashboard + /addvote /removevote /undo /end (spec 24-26, 32, 68).
"""
from __future__ import annotations
from utils.telegram_helpers import safe_edit
from config import CONFIG
import io
from telegram import Update, InputFile
from telegram.ext import ContextTypes
from services.giveaway_service import GiveawayService
from services.vote_service import VoteService, VoteError
from services.analytics import AnalyticsService
from services.winner_service import WinnerService
from services.export_service import ExportService
from security.validation import validate_vote_amount
from security.callbacks import decode
from utils.formatting import (
    dashboard_text, esc, spoiler_mask,
    premium_required_text,
)
from utils.keyboards import (
    host_dashboard, tie_break_picker, review_buttons,
    end_giveaway_confirm_keyboard,
    premium_required_keyboard, disqualify_menu_keyboard,
)
from security.validation import validate_telegram_id
from utils.helpers import clear_awaiting_states


async def _require_host(update: Update, context: ContextTypes.DEFAULT_TYPE, giveaway_id: str) -> bool:
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    if not await giveaway_service.is_host(giveaway_id, update.effective_user.id):
        await update.message.reply_text("❌ Only the host of this giveaway can do that.")
        return False
    return True


async def imageprotection_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Premium hosts toggle photo-verified entries (/submitphoto) on/off
    for one of their giveaways. Usage: /imageprotection <giveaway_id> on|off"""
    if len(context.args) < 2 or context.args[1].lower() not in ("on", "off"):
        await update.message.reply_text("Usage: /imageprotection <giveaway_id> on|off")
        return
    giveaway_id, choice = context.args[0], context.args[1].lower()
    if not await _require_host(update, context, giveaway_id):
        return

    premium = context.bot_data["premium_service"]
    if not await premium.is_active(update.effective_user.id):
        from utils.formatting import premium_required_text
        from utils.keyboards import premium_required_keyboard
        await update.message.reply_text(
            premium_required_text("Photo-verified entries"), parse_mode="HTML", reply_markup=premium_required_keyboard(),
        )
        return

    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    enabled = choice == "on"
    await giveaway_service.update_config(giveaway_id, update.effective_user.id, image_protection=enabled)
    state = "enabled ✅" if enabled else "disabled ❌"
    await update.message.reply_text(f"Photo-verified entries {state} for this giveaway.")


async def dashboard_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /dashboard <giveaway_id>")
        return
    giveaway_id = context.args[0]
    if not await _require_host(update, context, giveaway_id):
        return

    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    analytics: AnalyticsService = context.bot_data["analytics"]
    giveaway = await giveaway_service.get(giveaway_id)
    stats = await analytics.giveaway_stats(giveaway_id)
    await update.message.reply_text(
        dashboard_text(giveaway.data.get("title", ""), stats),
        parse_mode="HTML",
        reply_markup=host_dashboard(giveaway_id),
    )


async def _sync_participant_vote_snapshot(context, giveaway_id: str, participant_id: str) -> None:
    """Queue the current Bot-authoritative vote count without blocking host actions."""
    creator_sync = context.bot_data.get("creator_sync")
    records = context.bot_data.get("records")
    if creator_sync is None or records is None:
        return
    try:
        participant = await records.get(participant_id)
        if participant is not None:
            await creator_sync.enqueue_participant_snapshot(giveaway_id, participant)
    except Exception:
        logger.warning("Creator vote-count snapshot could not be queued", exc_info=True)


async def addvote_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _mutate_vote(update, context, direction="add")


async def removevote_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _mutate_vote(update, context, direction="remove")


async def _mutate_vote(update: Update, context: ContextTypes.DEFAULT_TYPE, direction: str):
    if len(context.args) < 3:
        cmd = "/addvote" if direction == "add" else "/removevote"
        await update.message.reply_text(f"Usage: {cmd} <giveaway_id> <participant_id> <amount>")
        return
    giveaway_id, participant_id, amount_raw = context.args[0], context.args[1], context.args[2]
    if not await _require_host(update, context, giveaway_id):
        return

    ok, amount, err = validate_vote_amount(amount_raw)
    if not ok:
        await update.message.reply_text(f"❌ {err}")
        return

    vote_service: VoteService = context.bot_data["vote_service"]
    try:
        if direction == "add":
            await vote_service.add_manual_vote(giveaway_id, participant_id, update.effective_user.id, amount)
        else:
            await vote_service.remove_manual_vote(giveaway_id, participant_id, update.effective_user.id, amount)
        await _sync_participant_vote_snapshot(context, giveaway_id, participant_id)
        # Keep the "Vote - N" button in the channel in sync — vote_service
        # only updates storage, it never touches the live channel message.
        contestant_service = context.bot_data.get("contestant_service")
        if contestant_service is not None:
            await contestant_service.refresh_card(context.bot, participant_id)
        await update.message.reply_text(f"✅ {'Added' if direction == 'add' else 'Removed'} {amount} vote(s).")
    except VoteError as e:
        if str(e) == "invalid_participant":
            await update.message.reply_text("❌ That participant doesn't belong to this giveaway.")
        else:
            await update.message.reply_text("❌ Could not update votes.")


async def undo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /undo <giveaway_id>")
        return
    giveaway_id = context.args[0]
    if not await _require_host(update, context, giveaway_id):
        return

    vote_service: VoteService = context.bot_data["vote_service"]
    try:
        _, participant_id = await vote_service.undo_last_manual_action(giveaway_id, update.effective_user.id)
        await _sync_participant_vote_snapshot(context, giveaway_id, participant_id)
        contestant_service = context.bot_data.get("contestant_service")
        if contestant_service is not None:
            await contestant_service.refresh_card(context.bot, participant_id)
        await update.message.reply_text("↩️ Last manual vote action undone.")
    except VoteError as e:
        await update.message.reply_text(f"❌ Nothing to undo ({e}).")


async def _queue_creator_results(context: ContextTypes.DEFAULT_TYPE, giveaway_id: str, winner_ids: set[str]) -> None:
    """Queue final outcomes for the Creator projection without blocking bot state."""
    creator_sync = context.bot_data.get("creator_sync")
    records = context.bot_data.get("records")
    if creator_sync is None or records is None:
        return
    try:
        participants = await records.find("PARTICIPANT", giveaway_id=giveaway_id)
        await creator_sync.enqueue_results(giveaway_id, participants, winner_ids)
    except Exception:
        logger.warning("Creator winner-result projection could not be queued", exc_info=True)


async def _cleanup_ended_live_leaderboard(context: ContextTypes.DEFAULT_TYPE, giveaway_id: str) -> None:
    """Remove only the tracked legacy live-board post(s), never contestant cards."""
    contestant_service = context.bot_data.get("contestant_service")
    if contestant_service is None:
        return
    try:
        await contestant_service.remove_live_leaderboard(context.bot, giveaway_id)
    except Exception:
        logger.warning("Could not remove the ended giveaway's old live leaderboard.", exc_info=True)


async def _final_results_announcement(
    context: ContextTypes.DEFAULT_TYPE, giveaway_id: str, winner_ids: set[str]
) -> tuple[object | None, str]:
    """Build one end-of-campaign card: every winner first, final top-10 below."""
    giveaway_service = context.bot_data["giveaway_service"]
    giveaway = await giveaway_service.get(giveaway_id)
    if giveaway is None:
        return None, "🏁 <b>GIVEAWAY ENDED</b>"

    leaderboard = context.bot_data["leaderboard"]
    ranked = await leaderboard.ranked_all(giveaway_id)
    winner_ids = {str(item) for item in winner_ids}
    ranked_by_id = {str(item.id): item for item in ranked}
    winners = [item for item in ranked if str(item.id) in winner_ids]

    # Preserve selected winners in the announcement if an entry's status
    # changed between selection and rendering; prefer reconciled leaderboard
    # totals whenever that participant is still ranked.
    records = context.bot_data.get("records")
    missing_winners = []
    for participant_id in winner_ids:
        if participant_id not in ranked_by_id and records is not None:
            participant = await records.get(participant_id)
            if participant is not None and participant.type == "PARTICIPANT":
                missing_winners.append(participant)
    winners.extend(missing_winners)
    winners.sort(key=lambda item: (
        -max(0, int(item.data.get("votes", 0) or 0)),
        str(item.data.get("name") or "").casefold(),
    ))

    title = esc(giveaway.data.get("title") or "Giveaway")
    lines = [
        "🏁 <b>GIVEAWAY ENDED</b>",
        f"<b>{title}</b>",
        "━━━━━━━━━━━━━━━━",
        "",
    ]
    if winners:
        lines.append(f"🏆 <b>WINNERS SELECTED · {len(winners)}</b>")
        winner_medals = ("🥇", "🥈", "🥉")
        for index, participant in enumerate(winners):
            medal = winner_medals[index] if index < len(winner_medals) else f"{index + 1}."
            lines.append(
                "<blockquote>"
                f"{medal} <b>{esc(participant.data.get('name') or 'Winner')}</b>\n"
                f"🆔 <code>{esc(participant.data.get('telegram_id') or '—')}</code>\n"
                f"🗳 <b>{max(0, int(participant.data.get('votes', 0) or 0))}</b> votes"
                "</blockquote>"
            )
    else:
        lines.append(
            "ℹ️ <b>No eligible winners</b>\n"
            f"No participant reached the minimum of {max(0, int(giveaway.data.get('min_votes', 0) or 0))} votes."
        )

    lines.extend(["", "📊 <b>FINAL LEADERBOARD · TOP 10</b>", "━━━━━━━━━━━━━━━━"])
    if not ranked:
        lines.append("No approved participants to rank.")
    else:
        medals = ("🥇", "🥈", "🥉")
        for index, participant in enumerate(ranked[:10]):
            marker = medals[index] if index < len(medals) else f"{index + 1}."
            winner_tag = " · 🏆 WINNER" if str(participant.id) in winner_ids else ""
            lines.append(
                f"{marker} <b>{esc(participant.data.get('name') or 'Participant')}</b> · "
                f"<b>{max(0, int(participant.data.get('votes', 0) or 0))}</b> votes{winner_tag}"
            )
    total_votes = sum(max(0, int(item.data.get("votes", 0) or 0)) for item in ranked)
    lines.extend(["", f"📈 Total counted votes: <b>{total_votes}</b>"])
    return giveaway, "\n".join(lines)


async def end_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /end <giveaway_id>")
        return
    giveaway_id = context.args[0]
    if not await _require_host(update, context, giveaway_id):
        return

    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    winner_service: WinnerService = context.bot_data["winner_service"]

    ended = await giveaway_service.end_giveaway(giveaway_id, update.effective_user.id, reason="host_ended")
    creator_sync = context.bot_data.get("creator_sync")
    if creator_sync is not None:
        try:
            await creator_sync.enqueue_giveaway_state(ended, context.bot)
        except Exception:
            logger.warning("Creator campaign end projection could not be queued")
    if ended is None:
        await update.message.reply_text("ℹ️ This giveaway has already been ended.")
        return
    await _cleanup_ended_live_leaderboard(context, giveaway_id)
    winners = await winner_service.select_winners(giveaway_id, update.effective_user.id)

    if isinstance(winners, dict) and winners.get("needs_host_selection"):
        candidates = winners["candidates"]
        await update.message.reply_text(
            f"🏁 Giveaway ended. There's a {len(candidates)}-way tie at the top. "
            f"Pick the winner(s):",
            reply_markup=tie_break_picker(giveaway_id, [c.id for c in candidates],
                                           {c.id: c.data["name"] for c in candidates}),
        )
        return

    winner_ids = {str(w.id) for w in winners} if winners else set()
    await _queue_creator_results(context, giveaway_id, winner_ids)
    giveaway, text = await _final_results_announcement(context, giveaway_id, winner_ids)
    if giveaway is not None:
        await context.bot.send_message(
            chat_id=giveaway.data["channel_id"], text=text, parse_mode="HTML"
        )
    if winners:
        await update.message.reply_text("✅ Winners and final leaderboard announced in the channel.")
    else:
        await update.message.reply_text("🏁 No eligible winners. Final leaderboard announced in the channel.")


async def votingdetails_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Premium, host-only per-giveaway vote audit. Usage: /votingdetails ID [csv|xlsx]."""
    if not context.args:
        await update.message.reply_text("Usage: /votingdetails <giveaway_id> [csv|xlsx]")
        return

    giveaway_id = context.args[0]
    if not await _require_host(update, context, giveaway_id):
        return

    premium = context.bot_data["premium_service"]
    if not await premium.is_active(update.effective_user.id):
        await update.message.reply_text(
            premium_required_text("Voting Details"),
            parse_mode="HTML",
            reply_markup=premium_required_keyboard(),
        )
        return

    export_service: ExportService = context.bot_data["export_service"]
    fmt = context.args[1].lower() if len(context.args) > 1 else "text"
    if fmt not in {"text", "csv", "xlsx"}:
        await update.message.reply_text("Format must be text, csv or xlsx.")
        return

    if fmt == "csv":
        data = await export_service.voting_details_csv(giveaway_id)
        await update.message.reply_document(
            InputFile(io.BytesIO(data), filename=f"{giveaway_id}_voting_details.csv"),
            caption="Voting details (CSV)",
        )
        return
    if fmt == "xlsx":
        data = await export_service.voting_details_xlsx(giveaway_id)
        await update.message.reply_document(
            InputFile(io.BytesIO(data), filename=f"{giveaway_id}_voting_details.xlsx"),
            caption="Voting details (XLSX)",
        )
        return

    from utils.formatting import voting_details_text
    giveaway = await context.bot_data["giveaway_service"].get(giveaway_id)
    title = giveaway.data.get("title", giveaway_id) if giveaway else giveaway_id
    rows = await export_service.voting_details(giveaway_id)
    page_size = 8
    total_pages = max(1, (len(rows) + page_size - 1) // page_size)
    await update.message.reply_text(
        voting_details_text(title, rows, page=1, total_pages=total_pages),
        parse_mode="HTML",
    )


async def export_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 1:
        await update.message.reply_text("Usage: /export <giveaway_id> [csv|xlsx|json]")
        return
    giveaway_id = context.args[0]
    fmt = context.args[1].lower() if len(context.args) > 1 else "csv"
    if not await _require_host(update, context, giveaway_id):
        return

    anti_abuse = context.bot_data["anti_abuse"]
    if not anti_abuse.allow_export(update.effective_user.id):
        await update.message.reply_text("⏳ Export rate limit reached, try again later.")
        return

    export_service: ExportService = context.bot_data["export_service"]
    # Recompute current top-of-leaderboard as "winner" flag context for export
    giveaway = await context.bot_data["giveaway_service"].get(giveaway_id)
    winners_ids = set()
    if giveaway and giveaway.data.get("state") == "ENDED":
        audit = await context.bot_data["audit_service"].for_giveaway(giveaway_id)
        winners_ids = {
            a.data["details"]["participant_id"]
            for a in audit if a.data.get("action") == "winner_selected"
        }

    if fmt == "xlsx":
        data = await export_service.export_xlsx(giveaway_id, winners_ids)
        filename = f"{giveaway_id}_results.xlsx"
    elif fmt == "json":
        data = await export_service.export_json(giveaway_id, winners_ids)
        filename = f"{giveaway_id}_results.json"
    else:
        data = await export_service.export_csv(giveaway_id, winners_ids)
        filename = f"{giveaway_id}_results.csv"

    await update.message.reply_document(InputFile(io.BytesIO(data), filename=filename))


# ----------------------------------------------------------------------
# Tie-break selection (spec 33: host-select tie rule)
# ----------------------------------------------------------------------
_TIEBREAK_SELECTIONS: dict[str, set] = {}  # giveaway_id -> selected participant_ids (process-local, ephemeral)


async def tie_pick_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    _, args = decode(query.data)
    giveaway_id, participant_id = args[0], args[1]

    if not await _require_host_callback(update, context, giveaway_id):
        return

    selected = _TIEBREAK_SELECTIONS.setdefault(giveaway_id, set())
    if participant_id in selected:
        selected.discard(participant_id)
    else:
        selected.add(participant_id)

    vote_service: VoteService = context.bot_data["vote_service"]
    # Re-derive the full tied candidate set for redraw from the message's
    # existing buttons rather than re-running selection (keeps this cheap).
    names_by_id = {}
    candidate_ids = []
    for row in query.message.reply_markup.inline_keyboard:
        for btn in row:
            action, cb_args = decode(btn.callback_data)
            if action == "tiepick":
                pid = cb_args[1]
                candidate_ids.append(pid)
                participant = await vote_service.records.get(pid)
                names_by_id[pid] = participant.data["name"] if participant else pid

    from utils.keyboards import tie_break_picker
    await query.edit_message_reply_markup(
        reply_markup=tie_break_picker(giveaway_id, candidate_ids, names_by_id, selected)
    )
    await query.answer()


async def tie_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    _, args = decode(query.data)
    giveaway_id = args[0]

    if not await _require_host_callback(update, context, giveaway_id):
        return

    selected = _TIEBREAK_SELECTIONS.pop(giveaway_id, set())
    if not selected:
        await query.answer("Select at least one winner first.", show_alert=True)
        _TIEBREAK_SELECTIONS[giveaway_id] = selected
        return

    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    vote_service: VoteService = context.bot_data["vote_service"]
    audit_service = context.bot_data["audit_service"]
    giveaway = await giveaway_service.get(giveaway_id)

    for pid in selected:
        participant = await vote_service.records.get(pid)
        if participant is None:
            continue
        await audit_service.log(
            "winner_selected", update.effective_user.id, giveaway_id=giveaway_id,
            details={"participant_id": pid, "votes": participant.data.get("votes", 0), "via": "host_tiebreak"},
        )

    winner_ids = {str(pid) for pid in selected}
    await _queue_creator_results(context, giveaway_id, winner_ids)
    giveaway, text = await _final_results_announcement(context, giveaway_id, winner_ids)
    if giveaway:
        await context.bot.send_message(
            chat_id=giveaway.data["channel_id"], text=text, parse_mode="HTML"
        )
    await safe_edit(query, "✅ Winners and final leaderboard announced in the channel.")
    await query.answer()


async def _require_host_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, giveaway_id: str) -> bool:
    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    if not await giveaway_service.is_host(giveaway_id, update.effective_user.id):
        await update.callback_query.answer("❌ Only the host can do that.", show_alert=True)
        return False
    return True


async def _require_premium_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, feature: str, giveaway_id: str) -> bool:
    """Gate for the four dashboard features that are now Premium-only:
    🚫 Disqualify User, 🔎 Check Voting Details (already gated
    separately below), 👥 Participants, 📈 Analytics. Edits the
    dashboard message in place to the same premium-upsell screen the
    Voting Details button already used, rather than a popup alert, so
    the host still has the normal 'Get Premium' button to tap."""
    premium = context.bot_data["premium_service"]
    if await premium.is_active(update.effective_user.id):
        return True
    query = update.callback_query
    await safe_edit(
        query,
        premium_required_text(feature),
        parse_mode="HTML",
        reply_markup=premium_required_keyboard(),
    )
    await query.answer()
    return False


# ----------------------------------------------------------------------
# Host dashboard button actions (previously the keyboard existed with no
# handlers behind it at all — every one of these ten buttons is now wired.
# ----------------------------------------------------------------------
async def dashboard_action_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    action, args = decode(query.data)
    giveaway_id = args[0]

    if action == "h_disq_noop":
        # Public button shown on a disqualified contestant's channel
        # card — anyone can tap it, not just the host, so it must NOT go
        # through the host-only gate below.
        await query.answer("🚫 This entry has been disqualified and can no longer receive votes.", show_alert=True)
        return

    if not await _require_host_callback(update, context, giveaway_id):
        return

    handlers_by_action = {
        "h_participants": _dash_participants,
        "h_votes": _dash_votes,       # legacy code, kept so any dashboard
                                       # still open in an old chat keeps working
        "h_disq": _dash_disqualify_menu,
        "h_disq_start": _dash_disq_start,
        "h_undisq_start": _dash_undisq_start,
        "h_leaderboard": _dash_leaderboard,
        "h_reviews": _dash_reviews,
        "h_undo": _dash_undo,
        "h_analytics": _dash_analytics,
        "h_end": _dash_end,
        "h_endconfirm": _dash_end_confirmed,
        "h_endcancel": _dash_end_cancel,
    }
    fn = handlers_by_action.get(action)
    if fn is None:
        await query.answer("Unknown action.", show_alert=True)
        return
    await fn(update, context, giveaway_id)


async def _back_to_dashboard_kb(giveaway_id: str):
    return host_dashboard(giveaway_id)


async def _dash_participants(update, context, giveaway_id):
    query = update.callback_query
    if not await _require_premium_callback(update, context, "Participants", giveaway_id):
        return
    participant_service = context.bot_data["participant_service"]
    participants = await participant_service.list_for_giveaway(giveaway_id)
    if not participants:
        await safe_edit(query, "👥 No participants yet.", reply_markup=host_dashboard(giveaway_id))
        await query.answer()
        return
    lines = ["👥 <b>PARTICIPANTS</b>\n"]
    status_icon = {"approved": "✅", "pending_review": "🛡", "rejected": "❌"}
    is_main_owner = int(update.effective_user.id) == int(CONFIG.owner_id)
    for p in participants[:25]:
        icon = "🚫" if p.data.get("disqualified") else status_icon.get(p.status, "•")
        display_name = esc(p.data.get("name")) if is_main_owner else "Hidden · Main Owner only"
        lines.append(f"{icon} {display_name} — <code>{p.id}</code> — {p.data.get('votes', 0)} votes")
    if len(participants) > 25:
        lines.append(f"\n…and {len(participants) - 25} more.")
    await safe_edit(query, "\n".join(lines), parse_mode="HTML", reply_markup=host_dashboard(giveaway_id))
    await query.answer()


async def _dash_disqualify_menu(update, context, giveaway_id):
    query = update.callback_query
    if not await _require_premium_callback(update, context, "Disqualify User", giveaway_id):
        return
    await safe_edit(
        query,
        "🚫 <b>DISQUALIFY USER</b>\n\n"
        "Use this if someone cheated in the giveaway. A disqualified "
        "entry's name is shown crossed out in the channel and can no "
        "longer receive votes — nothing else about their entry is "
        "deleted, so undisqualifying restores them fully.",
        parse_mode="HTML",
        reply_markup=disqualify_menu_keyboard(giveaway_id),
    )
    await query.answer()


async def _dash_disq_start(update, context, giveaway_id):
    query = update.callback_query
    if not await _require_premium_callback(update, context, "Disqualify User", giveaway_id):
        return
    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_disqualify_id"] = {"giveaway_id": giveaway_id, "mode": "disqualify"}
    await safe_edit(
        query,
        "✏️ Send the participant's <b>Telegram user ID</b> to disqualify them.",
        parse_mode="HTML",
        reply_markup=disqualify_menu_keyboard(giveaway_id),
    )
    await query.answer()


async def _dash_undisq_start(update, context, giveaway_id):
    query = update.callback_query
    if not await _require_premium_callback(update, context, "Disqualify User", giveaway_id):
        return
    clear_awaiting_states(context.user_data)
    context.user_data["awaiting_disqualify_id"] = {"giveaway_id": giveaway_id, "mode": "undisqualify"}
    await safe_edit(
        query,
        "✏️ Send the participant's <b>Telegram user ID</b> to undisqualify them.",
        parse_mode="HTML",
        reply_markup=disqualify_menu_keyboard(giveaway_id),
    )
    await query.answer()


async def handle_disqualify_id_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Returns True if this text message was consumed as a Telegram user
    ID for the 🚫 Disqualify / ♻️ Undisqualify flow."""
    pending = context.user_data.get("awaiting_disqualify_id")
    if pending is None:
        return False

    ok, telegram_id, err = validate_telegram_id(update.message.text)
    if not ok:
        await update.message.reply_text(f"❌ {err} Try again, or tap 🏠 Home to cancel.")
        return True

    giveaway_id = pending["giveaway_id"]
    mode = pending["mode"]
    context.user_data.pop("awaiting_disqualify_id", None)

    giveaway_service: GiveawayService = context.bot_data["giveaway_service"]
    if not await giveaway_service.is_host(giveaway_id, update.effective_user.id):
        await update.message.reply_text("❌ Only the host can do that.")
        return True

    premium = context.bot_data["premium_service"]
    if not await premium.is_active(update.effective_user.id):
        await update.message.reply_text(
            premium_required_text("Disqualify User"),
            parse_mode="HTML",
            reply_markup=premium_required_keyboard(),
        )
        return True

    participant_service = context.bot_data["participant_service"]
    participant = await participant_service.find_by_telegram_id(giveaway_id, telegram_id)
    if participant is None:
        await update.message.reply_text(
            f"❌ No approved entry found for Telegram ID <code>{telegram_id}</code> in this giveaway.",
            parse_mode="HTML", reply_markup=host_dashboard(giveaway_id),
        )
        return True

    contestant_service = context.bot_data.get("contestant_service")
    display_label = (
        esc(participant.data.get("name"))
        if int(update.effective_user.id) == int(CONFIG.owner_id)
        else "this participant (name hidden · Main Owner only)"
    )

    if mode == "disqualify":
        if participant.data.get("disqualified"):
            await update.message.reply_text(
                f"ℹ️ {display_label} is already disqualified.",
                parse_mode="HTML", reply_markup=host_dashboard(giveaway_id),
            )
            return True
        updated_participant = await participant_service.disqualify(participant.id, update.effective_user.id)
        creator_sync = context.bot_data.get("creator_sync")
        if creator_sync is not None and updated_participant is not None:
            try:
                await creator_sync.enqueue_participant_state(giveaway_id, updated_participant)
            except Exception:
                logger.warning("Creator disqualification update could not be queued", exc_info=True)
        if contestant_service is not None:
            await contestant_service.mark_disqualified(context.bot, participant.id)
        await update.message.reply_text(
            f"🚫 {display_label} has been disqualified — "
            f"their entry is now shown crossed out in the channel and can no longer receive votes.",
            parse_mode="HTML", reply_markup=host_dashboard(giveaway_id),
        )
    else:  # undisqualify
        if not participant.data.get("disqualified"):
            await update.message.reply_text(
                f"ℹ️ {display_label} is not currently disqualified.",
                parse_mode="HTML", reply_markup=host_dashboard(giveaway_id),
            )
            return True
        updated_participant = await participant_service.undisqualify(participant.id, update.effective_user.id)
        creator_sync = context.bot_data.get("creator_sync")
        if creator_sync is not None and updated_participant is not None:
            try:
                await creator_sync.enqueue_participant_state(giveaway_id, updated_participant)
            except Exception:
                logger.warning("Creator requalification update could not be queued", exc_info=True)
        if contestant_service is not None:
            await contestant_service.mark_requalified(context.bot, participant.id)
        await update.message.reply_text(
            f"♻️ {display_label} has been undisqualified and can vote/receive votes normally again.",
            parse_mode="HTML", reply_markup=host_dashboard(giveaway_id),
        )
    return True


async def _dash_votes(update, context, giveaway_id):
    query = update.callback_query
    analytics = context.bot_data["analytics"]
    stats = await analytics.giveaway_stats(giveaway_id)
    text = (
        "🗳 <b>VOTES</b>\n\n"
        f"Valid votes: {stats['valid_votes']}\n"
        f"Manual votes: {stats['manual_votes']}\n"
        f"Deducted (membership left): {stats['deducted_votes']}\n"
        f"Restored (rejoined): {stats['restored_votes']}"
    )
    await safe_edit(query, text, parse_mode="HTML", reply_markup=host_dashboard(giveaway_id))
    await query.answer()


async def _dash_leaderboard(update, context, giveaway_id):
    query = update.callback_query
    leaderboard = context.bot_data["leaderboard"]
    ranked = await leaderboard.top(giveaway_id, limit=10)
    await safe_edit(query, leaderboard.format_free(ranked), parse_mode="HTML", reply_markup=host_dashboard(giveaway_id))
    await query.answer()


async def _dash_reviews(update, context, giveaway_id):
    query = update.callback_query
    participant_service = context.bot_data["participant_service"]
    pending = await participant_service.list_for_giveaway(giveaway_id, status="pending_review")
    if not pending:
        await safe_edit(query, "⚠️ No pending reviews.", reply_markup=host_dashboard(giveaway_id))
        await query.answer()
        return
    await query.answer(f"{len(pending)} pending — sending review cards…")
    for p in pending[:10]:
        telegram_id = int(p.data.get("telegram_id") or 0)
        is_main_owner = int(update.effective_user.id) == int(CONFIG.owner_id)
        if is_main_owner:
            identity_line = (
                f"👤 Participant: <a href=\"tg://user?id={telegram_id}\">{esc(p.data.get('name'))}</a>\n"
                f"🆔 Telegram ID: <code>{telegram_id}</code>\n"
                f"🔗 <a href=\"tg://user?id={telegram_id}\">View Profile</a>"
            )
        else:
            identity_line = (
                "👤 Participant: Hidden · Main Owner only\n"
                f"🔐 Account reference: <code>••••{str(abs(telegram_id))[-4:].zfill(4)}</code>"
            )
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text=(
                f"🛡 <b>MANUAL VERIFICATION</b>\n\n"
                f"{identity_line}\n\n"
                f"🤖 Status: {spoiler_mask(p.data.get('moderation_reason', 'pending'))}"
            ),
            parse_mode="HTML",
            reply_markup=review_buttons(p.id),
        )


async def _dash_undo(update, context, giveaway_id):
    query = update.callback_query
    vote_service = context.bot_data["vote_service"]
    try:
        _, participant_id = await vote_service.undo_last_manual_action(giveaway_id, update.effective_user.id)
        await _sync_participant_vote_snapshot(context, giveaway_id, participant_id)
        contestant_service = context.bot_data.get("contestant_service")
        if contestant_service is not None:
            await contestant_service.refresh_card(context.bot, participant_id)
        await query.answer("↩️ Last manual vote action undone.", show_alert=True)
    except VoteError as e:
        await query.answer(f"Nothing to undo ({e}).", show_alert=True)


async def _dash_analytics(update, context, giveaway_id):
    query = update.callback_query
    if not await _require_premium_callback(update, context, "Analytics", giveaway_id):
        return
    giveaway_service = context.bot_data["giveaway_service"]
    analytics = context.bot_data["analytics"]
    giveaway = await giveaway_service.get(giveaway_id)
    stats = await analytics.giveaway_stats(giveaway_id)
    await safe_edit(query, 
        dashboard_text(giveaway.data.get("title", "") if giveaway else "", stats),
        parse_mode="HTML",
        reply_markup=host_dashboard(giveaway_id),
    )
    await query.answer()


async def _dash_end(update, context, giveaway_id):
    """⏹ End button — BUG FIX: this used to end the giveaway (and
    announce winners) immediately on tap, with no way to back out of a
    stray or accidental press. It now only shows a confirmation screen;
    the giveaway is only actually ended once the host explicitly taps
    "✅ Yes, End Giveaway" (see _dash_end_confirmed below)."""
    query = update.callback_query
    giveaway_service = context.bot_data["giveaway_service"]
    giveaway = await giveaway_service.get(giveaway_id)
    if giveaway is None or giveaway.data.get("state") != "ACTIVE":
        await query.answer("ℹ️ This giveaway has already been ended.", show_alert=True)
        return

    await safe_edit(
        query,
        "⚠️ <b>END THIS GIVEAWAY?</b>\n\n"
        "This stops new entries and votes, selects the winner(s), and "
        "announces them in the channel. This cannot be undone.",
        parse_mode="HTML",
        reply_markup=end_giveaway_confirm_keyboard(giveaway_id),
    )
    await query.answer()


async def _dash_end_confirmed(update, context, giveaway_id):
    """✅ Yes, End Giveaway — the actual end logic, only ever reached
    after the confirmation step in _dash_end above."""
    query = update.callback_query
    giveaway_service = context.bot_data["giveaway_service"]
    winner_service = context.bot_data["winner_service"]

    ended = await giveaway_service.end_giveaway(giveaway_id, update.effective_user.id, reason="host_ended")
    creator_sync = context.bot_data.get("creator_sync")
    if creator_sync is not None:
        try:
            await creator_sync.enqueue_giveaway_state(ended, context.bot)
        except Exception:
            logger.warning("Creator campaign end projection could not be queued")
    if ended is None:
        await query.answer("ℹ️ This giveaway has already been ended.", show_alert=True)
        return
    await _cleanup_ended_live_leaderboard(context, giveaway_id)
    winners = await winner_service.select_winners(giveaway_id, update.effective_user.id)

    if isinstance(winners, dict) and winners.get("needs_host_selection"):
        candidates = winners["candidates"]
        await safe_edit(
            query,
            f"🏁 There's a {len(candidates)}-way tie at the top. Pick the winner(s):",
            reply_markup=tie_break_picker(
                giveaway_id, [candidate.id for candidate in candidates],
                {candidate.id: candidate.data["name"] for candidate in candidates},
            ),
        )
        await query.answer()
        return

    winner_ids = {str(w.id) for w in winners} if winners else set()
    await _queue_creator_results(context, giveaway_id, winner_ids)
    giveaway, text = await _final_results_announcement(context, giveaway_id, winner_ids)
    if giveaway:
        await context.bot.send_message(
            chat_id=giveaway.data["channel_id"], text=text, parse_mode="HTML"
        )
    if winners:
        await safe_edit(query, "✅ Giveaway ended. Winners and final leaderboard announced in the channel.")
    else:
        await safe_edit(query, "🏁 Giveaway ended with no eligible winners. Final leaderboard announced in the channel.")
    await query.answer()


async def _dash_end_cancel(update, context, giveaway_id):
    """❌ Cancel on the end-confirmation screen — backs out to the
    dashboard without touching the giveaway at all."""
    query = update.callback_query
    giveaway_service = context.bot_data["giveaway_service"]
    analytics = context.bot_data["analytics"]
    giveaway = await giveaway_service.get(giveaway_id)
    stats = await analytics.giveaway_stats(giveaway_id)
    await safe_edit(
        query,
        dashboard_text(giveaway.data.get("title", "") if giveaway else "", stats),
        parse_mode="HTML",
        reply_markup=host_dashboard(giveaway_id),
    )
    await query.answer("Cancelled — giveaway not ended.")
