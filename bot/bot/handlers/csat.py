import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import texts
from bot.keyboards.callbacks import CSAT_PREFIX, parse_csat_data
from bot.keyboards.main_menu import main_menu_keyboard
from bot.services.api_client import ApiClient, ApiError
from bot.states import BotState

router = Router(name="csat")
logger = logging.getLogger(__name__)

@router.callback_query(F.data.startswith(CSAT_PREFIX))
async def handle_csat(
    callback: CallbackQuery,
    state: FSMContext,
    api_client: ApiClient,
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
        await callback.answer(
            texts.CSAT_ALREADY_RATED,
            show_alert=True,
        )
        return

    active = context.get("active_ticket")

    await state.clear()

    if active:
        await state.update_data(
            ticket_id=active["ticket_id"],
            ticket_number=active.get("ticket_number"),
        )
        await state.set_state(BotState.ACTIVE_DIALOG)
        keyboard = None
    else:
        await state.set_state(BotState.MAIN_MENU)
        keyboard = main_menu_keyboard()

    await callback.message.edit_text(
        texts.CSAT_THANKS,
        reply_markup=keyboard,
    )
    await callback.answer()