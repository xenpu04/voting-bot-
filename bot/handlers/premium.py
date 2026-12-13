"""Premium plan and account status menus."""
from telegram import Update
from telegram.ext import ContextTypes
from config import CONFIG
from utils.keyboards import plan_list,back_home
from utils.formatting import premium_status_text,esc


async def premium_menu_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    await _show_plans(update,context,update.effective_message)


async def premium_menu_callback(update:Update,context:ContextTypes.DEFAULT_TYPE):
    q=update.callback_query;await q.answer()
    await _show_plans(update,context,q.message,edit=True)


async def plans_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    await _show_plans(update,context,update.effective_message)


async def _show_plans(update,context,message,edit=False):
    premium=context.bot_data["premium_service"]
    active=await premium.is_active(update.effective_user.id)
    plans=await premium.list_active_plans()
    text=premium_status_text(active)
    if plans:
        text+="\n\n<b>AVAILABLE PLANS</b>\nChoose a plan below."
        markup=plan_list(plans)
    else:
        text+="\n\nNo Premium plans are published yet."
        markup=back_home()
    if not CONFIG.payments_enabled:
        text+="\n\nPayment purchases are currently disabled."
    if edit: await message.edit_text(text,parse_mode="HTML",reply_markup=markup)
    else: await message.reply_text(text,parse_mode="HTML",reply_markup=markup)


async def plan_selected_callback(update:Update,context:ContextTypes.DEFAULT_TYPE):
    q=update.callback_query;_,args=__import__("security.callbacks",fromlist=["decode"]).decode(q.data)
    plan_id=args[0] if args else ""
    plan=await context.bot_data["records"].get(plan_id)
    if not plan or plan.type!="PREMIUM_PLAN" or not plan.data.get("active"):
        await q.answer("Plan is no longer available.",show_alert=True);return
    await q.answer()
    text=(f"💎 <b>{esc(plan.data.get('name'))}</b>\n\n"
          f"Duration: {plan.data.get('duration_days')} days\n"
          f"Price: ₹{plan.data.get('price_inr')}\n\n{esc(plan.data.get('description',''))}")
    if not CONFIG.payments_enabled:
        text+="\n\nPayments are disabled. Contact the Owner for plan availability."
        await q.edit_message_text(text,parse_mode="HTML",reply_markup=back_home())
        return
    await q.edit_message_text(text,parse_mode="HTML",reply_markup=__import__("utils.keyboards",fromlist=["confirm_cancel"]).confirm_cancel("premium_done",plan.id))
