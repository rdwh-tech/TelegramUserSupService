
import logging

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot import texts
from bot.handlers.dialog import show_pending
from bot.keyboards.csat import csat_keyboard
from bot.keyboards.main_menu import main_menu_keyboard
from bot.services.api_client import ApiClient, ApiError
from bot.services.client_context import (
    clear_preserving_pending,
    remember_rating_prompt,
    remove_stale_rating_prompt,
)
from bot.services.formatted_delivery import deliver_text
from bot.services.miniapp import with_miniapp
from bot.states import BotState

router = Router(name="commands")
logger = logging.getLogger(__name__)

@router.message(CommandStart())
async def handle_start(
    message: Message,
    state: FSMContext,
    api_client: ApiClient,
    miniapp=None,
) -> None:
    user = message.from_user
    if user is None:
        return

    try:
        await api_client.register_client(
            telegram_user_id=user.id,
            telegram_chat_id=message.chat.id,
            username=user.username,
            full_name=user.full_name,
            first_name=user.first_name,
        )

        context = await api_client.get_client_context(user.id)
        active = context.get("active_ticket")
        pending = context.get("pending_rating")

        if not active and not pending:
            welcome, entities = await api_client.get_welcome_content()

    except ApiError:
        logger.exception("Failed to restore client context")
        await message.answer(texts.ERR_SERVICE_UNAVAILABLE)
        return

    await remove_stale_rating_prompt(message, state, context, replace=bool(pending))
    await clear_preserving_pending(state)

    if active:
        await state.update_data(
            ticket_id=active["ticket_id"],
            ticket_number=active.get("ticket_number"),
        )
        await state.set_state(BotState.ACTIVE_DIALOG)
        if miniapp:
            await message.answer(texts.TICKET_ALREADY_ACTIVE, reply_markup=with_miniapp(miniapp, ticket_id=active["ticket_id"]))
        else:
            await message.answer(texts.TICKET_ALREADY_ACTIVE)
        await show_pending(message, state, active)
        return

    if pending:
        await state.update_data(
            pending_rating_ticket_id=pending["ticket_id"],
            pending_rating_ticket_number=pending.get("ticket_number"),
        )
        await state.set_state(BotState.CSAT_RATING)
        sent = await message.answer(
            texts.TICKET_CLOSED_CSAT,
            reply_markup=with_miniapp(miniapp, csat_keyboard(pending["ticket_id"]), pending["ticket_id"]),
        )
        await remember_rating_prompt(state, sent, pending["ticket_id"])
        await show_pending(message, state)
        return

    await state.set_state(BotState.MAIN_MENU)
    await deliver_text(
        message.answer, welcome or texts.WELCOME_DEFAULT, entities if welcome else [],
        reply_markup=with_miniapp(miniapp, main_menu_keyboard()),
    )
    await show_pending(message, state)

@router.message(Command("help"))
async def handle_help(message: Message, miniapp=None) -> None:
    text = texts.HELP
    if miniapp:
        text += "\nПриложение доступно через меню бота. Для регистрации сначала используйте /start."
    await message.answer(text)
    
