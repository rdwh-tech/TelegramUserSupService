import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import texts
from bot.keyboards.callbacks import CSAT_PREFIX, parse_csat_data
from bot.keyboards.main_menu import main_menu_keyboard
from bot.services.api_client import ApiClient, ApiError
from bot.services.client_context import (
    RATING_PROMPT,
    apply_context,
    clear_preserving_pending,
)
from bot.services.miniapp import with_miniapp
from bot.states import BotState

router = Router(name="csat")
logger = logging.getLogger(__name__)

@router.callback_query(F.data.startswith(CSAT_PREFIX))
async def handle_csat(
    callback: CallbackQuery,
    state: FSMContext,
    api_client: ApiClient,
    miniapp=None,
) -> None:
    parsed = parse_csat_data(callback.data)

    if parsed is None:
        await callback.answer(
            texts.ERR_GENERIC,
            show_alert=True,
        )
        return

    if not isinstance(callback.message, Message):
        await callback.answer()
        return

    ticket_id, score = parsed

    try:
        context = await api_client.get_client_context(
            callback.from_user.id
        )
    except ApiError:
        logger.exception("Failed to load rating context")
        await callback.answer(
            texts.ERR_SERVICE_UNAVAILABLE,
            show_alert=True,
        )
        return

    pending = context.get("pending_rating")

    if not pending or pending.get("ticket_id") != ticket_id:
        await apply_context(state, context)
        await callback.message.edit_reply_markup(reply_markup=with_miniapp(miniapp, ticket_id=ticket_id))
        if not pending or pending.get("ticket_id") == ticket_id:
            await state.update_data(**{RATING_PROMPT: None})
        await callback.answer(
            texts.CSAT_ALREADY_RATED,
            show_alert=True,
        )
        return

    try:
        submitted = await api_client.submit_rating(
            ticket_id, score
        )
    except ApiError as exc:
        logger.exception("Failed to submit CSAT rating")

        error_text = (
            texts.CSAT_ALREADY_RATED
            if exc.code == "RATING_ALREADY_EXISTS"
            else texts.ERR_SERVICE_UNAVAILABLE
        )

        await callback.answer(
            error_text,
            show_alert=True,
        )
        return

    if not submitted:
        try:
            latest = await api_client.get_client_context(callback.from_user.id)
        except ApiError:
            await callback.answer(texts.ERR_SERVICE_UNAVAILABLE, show_alert=True)
            return
        await apply_context(state, latest)
        await callback.message.edit_reply_markup(reply_markup=with_miniapp(miniapp, ticket_id=ticket_id))
        await callback.answer(
            texts.CSAT_ALREADY_RATED,
            show_alert=True,
        )
        return

    active = context.get("active_ticket")

    if (await state.get_data()).get(RATING_PROMPT):
        await state.update_data(**{RATING_PROMPT: None})
    await clear_preserving_pending(state)

    if active:
        await state.update_data(
            ticket_id=active["ticket_id"],
            ticket_number=active.get("ticket_number"),
        )
        await state.set_state(BotState.ACTIVE_DIALOG)
        keyboard = with_miniapp(miniapp, ticket_id=active["ticket_id"])
    else:
        await state.set_state(BotState.MAIN_MENU)
        keyboard = with_miniapp(miniapp, main_menu_keyboard(), ticket_id)

    await callback.message.edit_text(
        texts.CSAT_THANKS,
        reply_markup=keyboard,
    )
    await callback.answer()