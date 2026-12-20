"""Keep unsent Telegram payloads while refreshing the server-owned dialog state."""
import logging

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest

from bot.states import BotState

PENDING_MESSAGES = "pending_messages"
RATING_PROMPT = "rating_prompt"
logger = logging.getLogger(__name__)


async def clear_preserving_pending(state):
    data = await state.get_data()
    pending = data.get(PENDING_MESSAGES)
    await state.clear()
    retained = {}
    if pending:
        retained[PENDING_MESSAGES] = pending
    if data.get(RATING_PROMPT):
        retained[RATING_PROMPT] = data[RATING_PROMPT]
    if retained:
        await state.update_data(**retained)


async def apply_context(state, context):
    await clear_preserving_pending(state)
    active = context.get("active_ticket")
    pending = context.get("pending_rating")
    if active:
        await state.update_data(ticket_id=active["ticket_id"], ticket_number=active.get("ticket_number"))
        await state.set_state(BotState.ACTIVE_DIALOG)
    elif pending:
        await state.update_data(pending_rating_ticket_id=pending["ticket_id"],
                                pending_rating_ticket_number=pending.get("ticket_number"))
        await state.set_state(BotState.CSAT_RATING)
    else:
        await state.set_state(BotState.MAIN_MENU)


async def remember_rating_prompt(state, sent, ticket_id):
    message_id = getattr(sent, "message_id", None)
    if type(message_id) is int:
        await state.update_data(**{RATING_PROMPT: {"message_id": message_id, "ticket_id": ticket_id}})


async def remove_stale_rating_prompt(message, state, context, *, replace=False):
    data = await state.get_data()
    prompt = data.get(RATING_PROMPT)
    if not prompt:
        return
    pending = context.get("pending_rating") or {}
    if not replace and pending.get("ticket_id") == prompt["ticket_id"]:
        return
    try:
        await message.bot.edit_message_reply_markup(chat_id=message.chat.id, message_id=prompt["message_id"],
                                                    reply_markup=None)
    except TelegramBadRequest as exc:
        description = str(exc).lower()
        if "message is not modified" not in description and "message to edit not found" not in description:
            logger.warning("Could not remove rating keyboard: %s", type(exc).__name__)
            return
    except TelegramAPIError as exc:
        logger.warning("Could not remove rating keyboard: %s", type(exc).__name__)
        return
    await state.update_data(**{RATING_PROMPT: None})
