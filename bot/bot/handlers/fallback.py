from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import texts
from bot.handlers.dialog import active_dialog_message, prompt_pending, save_pending
from bot.keyboards.csat import csat_keyboard
from bot.keyboards.main_menu import main_menu_keyboard
from bot.keyboards.ticket import confirm_ticket_keyboard
from bot.services.api_client import ApiClient, ApiError
from bot.services.client_context import (
    apply_context,
    remember_rating_prompt,
    remove_stale_rating_prompt,
)
from bot.services.message_utils import extract_payload, validate_attachment
from bot.services.miniapp import with_miniapp
from bot.states import BotState

router = Router(name="fallback")

@router.message(BotState.CONFIRM_TICKET)
async def remind_ticket_confirmation(
    message: Message, state: FSMContext | None = None, api_client: ApiClient | None = None, miniapp=None,
) -> None:
    if api_client and state and message.from_user:
        try:
            context = await api_client.get_client_context(message.from_user.id)
        except ApiError:
            valid, error_text = validate_attachment(message)
            if valid:
                data = await state.get_data()
                queue = await save_pending(state, extract_payload(message), data.get("ticket_id"))
                await prompt_pending(message, state, queue, None)
            else:
                await message.answer(error_text)
            return
        if context.get("active_ticket"):
            await active_dialog_message(message, state, api_client, miniapp, client_context=context)
            return
    await message.answer(
        texts.CONFIRM_TICKET_REMINDER,
        reply_markup=confirm_ticket_keyboard(),
    )

@router.message()
async def handle_unexpected_message(
    message: Message,
    state: FSMContext,
    api_client: ApiClient | None = None, miniapp=None,
) -> None:
    if api_client and message.from_user:
        try:
            context = await api_client.get_client_context(message.from_user.id)
        except ApiError:
            valid, error_text = validate_attachment(message)
            if valid:
                data = await state.get_data()
                queue = await save_pending(state, extract_payload(message), data.get("ticket_id"))
                await prompt_pending(message, state, queue, None)
            else:
                await message.answer(error_text)
            return
        if context.get("active_ticket"):
            await active_dialog_message(message, state, api_client, miniapp, client_context=context)
            return
        await remove_stale_rating_prompt(message, state, context)
        if not context.get("client_id"):
            miniapp = None
        existing = await state.get_data()
        pending = context.get("pending_rating")
        if (existing.get("ticket_id") or
                existing.get("pending_rating_ticket_id") != (pending or {}).get("ticket_id")):
            await apply_context(state, context)

    current_state = await state.get_state()

    if current_state == BotState.CSAT_RATING.state:
        data = await state.get_data()
        ticket_id = data.get("pending_rating_ticket_id")

        if ticket_id:
            sent = await message.answer(
                texts.TICKET_CLOSED_CSAT,
                reply_markup=with_miniapp(miniapp, csat_keyboard(ticket_id), ticket_id),
            )
            await remember_rating_prompt(state, sent, ticket_id)
            return

    await message.answer(
        texts.MENU_ACTION_PROMPT,
        reply_markup=with_miniapp(miniapp, main_menu_keyboard()),
    )

@router.callback_query()
async def handle_unknown_callback(
    callback: CallbackQuery,
) -> None:
    await callback.answer(
        "Эта кнопка больше неактуальна. Используйте /start.",
        show_alert=True,
    )
