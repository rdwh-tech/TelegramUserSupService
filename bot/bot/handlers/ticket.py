
import logging
from uuid import uuid4

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, User

from bot import texts
from bot.keyboards.callbacks import (
    CANCEL_CREATE_TICKET,
    CONFIRM_CREATE_TICKET,
    NEW_TICKET,
    REOPEN_TICKET,
)
from bot.keyboards.main_menu import main_menu_keyboard
from bot.keyboards.ticket import confirm_ticket_keyboard
from bot.services.api_client import (
    ActiveTicketExistsError,
    ApiClient,
    ApiError,
    ApiUnavailableError,
)
from bot.services.client_context import clear_preserving_pending
from bot.services.miniapp import with_miniapp
from bot.states import BotState

router = Router(name="ticket")
logger = logging.getLogger(__name__)

async def activate_ticket(
    state: FSMContext,
    ticket: dict,
) -> None:
    await state.update_data(
        ticket_id=ticket["ticket_id"],
        ticket_number=ticket.get("ticket_number"),
        create_idempotency_key=None,
        create_prompt_message_id=None,
        reopen_ticket_id=None,
        reopen_prompt_message_id=None,
    )
    await state.set_state(BotState.ACTIVE_DIALOG)

async def start_ticket_creation(
    message: Message,
    user: User,
    state: FSMContext,
    api_client: ApiClient,
    *,
    edit: bool = False,
    miniapp=None,
) -> None:
    try:
        active = await api_client.get_active_ticket(user.id)
    except ApiError:
        logger.exception("Failed to check active ticket")
        await message.answer(texts.ERR_SERVICE_UNAVAILABLE)
        return

    if active:
        await activate_ticket(state, active)
        text = texts.TICKET_ALREADY_ACTIVE
        keyboard = with_miniapp(miniapp, ticket_id=active["ticket_id"])
    else:
        data = await state.get_data()
        key = data.get("create_idempotency_key") if await state.get_state() == BotState.CONFIRM_TICKET.state else None
        await state.update_data(
            ticket_id=None,
            ticket_number=None,
            create_idempotency_key=key or str(uuid4()),
        )
        await state.set_state(BotState.CONFIRM_TICKET)
        text = texts.CONFIRM_TICKET_PROMPT
        keyboard = confirm_ticket_keyboard()

    if edit:
        await message.edit_text(text, reply_markup=keyboard)
        prompt_id = message.message_id
    else:
        sent = await message.answer(text, reply_markup=keyboard)
        prompt_id = sent.message_id
    if not active:
        await state.update_data(create_prompt_message_id=prompt_id)

@router.message(Command("newticket"))
async def newticket_command(
    message: Message,
    state: FSMContext,
    api_client: ApiClient,
    miniapp=None,
) -> None:
    if message.from_user is None:
        return

    await start_ticket_creation(
        message, message.from_user, state, api_client, miniapp=miniapp
    )

@router.callback_query(F.data == NEW_TICKET)
async def newticket_callback(
    callback: CallbackQuery,
    state: FSMContext,
    api_client: ApiClient,
    miniapp=None,
) -> None:
    await callback.answer()

    if not isinstance(callback.message, Message):
        return

    await start_ticket_creation(
        callback.message,
        callback.from_user,
        state,
        api_client,
        edit=True, miniapp=miniapp,
    )

async def check_confirmation(
    callback: CallbackQuery,
    state: FSMContext,
) -> bool:
    data = await state.get_data()
    if (await state.get_state() != BotState.CONFIRM_TICKET.state
            or data.get("create_prompt_message_id") != callback.message.message_id):
        await callback.answer(
            "Это подтверждение больше неактуально.",
            show_alert=True,
        )
        return False

    await callback.answer()
    return True

@router.callback_query(F.data == CONFIRM_CREATE_TICKET)
async def confirm_ticket(
    callback: CallbackQuery,
    state: FSMContext,
    api_client: ApiClient,
    miniapp=None,
) -> None:
    if not isinstance(callback.message, Message):
        await callback.answer()
        return

    if not await check_confirmation(callback, state):
        return

    data = await state.get_data()
    key = data.get("create_idempotency_key")

    if not key:
        key = str(uuid4())
        await state.update_data(create_idempotency_key=key)

    user = callback.from_user

    try:
        active = await api_client.get_active_ticket(user.id)
        if active:
            await activate_ticket(state, active)
            options = {"reply_markup": with_miniapp(miniapp, ticket_id=active["ticket_id"])} if miniapp else {}
            await callback.message.edit_text(texts.TICKET_ALREADY_ACTIVE, **options)
            return
        ticket = await api_client.create_ticket(
            telegram_user_id=user.id,
            telegram_chat_id=callback.message.chat.id,
            telegram_username=user.username,
            telegram_full_name=user.full_name,
            first_name=user.first_name,
            idempotency_key=key,
        )
    except ActiveTicketExistsError:
        try:
            active = await api_client.get_active_ticket(user.id)
        except ApiError:
            logger.exception("Failed to restore active ticket")
            await callback.message.answer(
                texts.ERR_SERVICE_UNAVAILABLE
            )
            return

        if not active:
            await callback.message.answer(texts.ERR_CREATE_TICKET)
            return

        await activate_ticket(state, active)
        await callback.message.edit_text(
            texts.TICKET_ALREADY_ACTIVE
        )
        return
    except ApiError as exc:
        logger.exception("Failed to create ticket")
        if (
            isinstance(exc, ApiUnavailableError)
            or exc.code == "COMPANY_INACTIVE"
        ):
            error_text = texts.ERR_SERVICE_UNAVAILABLE
        else:
            error_text = texts.ERR_CREATE_TICKET

        await callback.message.answer(error_text)
        return

    await activate_ticket(state, ticket)
    options = {"reply_markup": with_miniapp(miniapp, ticket_id=ticket["ticket_id"])} if miniapp else {}
    await callback.message.edit_text(
        texts.TICKET_CREATED.format(ticket_number=ticket["ticket_number"]), **options
    )

@router.callback_query(F.data == CANCEL_CREATE_TICKET)
async def cancel_ticket(
    callback: CallbackQuery,
    state: FSMContext,
    miniapp=None,
) -> None:
    if not isinstance(callback.message, Message):
        await callback.answer()
        return

    if not await check_confirmation(callback, state):
        return

    await clear_preserving_pending(state)
    await state.set_state(BotState.MAIN_MENU)

    await callback.message.edit_text(
        texts.TICKET_CANCELLED,
        reply_markup=with_miniapp(miniapp, main_menu_keyboard()),
    )

@router.callback_query(F.data == REOPEN_TICKET)
async def reopen_ticket_callback(
    callback: CallbackQuery,
    state: FSMContext,
    api_client: ApiClient,
    miniapp=None,
) -> None:
    if not isinstance(callback.message, Message):
        await callback.answer()
        return

    data = await state.get_data()
    ticket_id = data.get("reopen_ticket_id")
    prompt_message_id = data.get("reopen_prompt_message_id")

    if (
        not ticket_id
        or prompt_message_id != callback.message.message_id
    ):
        await callback.answer(
            texts.REOPEN_UNAVAILABLE,
            show_alert=True,
        )
        return

    try:
        active = await api_client.get_active_ticket(
            callback.from_user.id
        )

        if active:
            await clear_preserving_pending(state)
            await activate_ticket(state, active)

            await callback.message.edit_text(
                texts.TICKET_ALREADY_ACTIVE
            )
            await callback.answer()
            return

        reopened = await api_client.reopen_ticket(ticket_id)

        if not reopened:
            await callback.answer(
                texts.REOPEN_UNAVAILABLE,
                show_alert=True,
            )
            return

        active = await api_client.get_active_ticket(
            callback.from_user.id
        )

    except ApiError:
        logger.exception("Failed to reopen ticket")
        await callback.answer(
            texts.ERR_SERVICE_UNAVAILABLE,
            show_alert=True,
        )
        return

    if not active or active.get("ticket_id") != ticket_id:
        await callback.answer(
            texts.ERR_SERVICE_UNAVAILABLE,
            show_alert=True,
        )
        return

    await clear_preserving_pending(state)
    await activate_ticket(state, active)

    options = {"reply_markup": with_miniapp(miniapp, ticket_id=active["ticket_id"])} if miniapp else {}
    await callback.message.edit_text(
        texts.TICKET_REOPENED.format(ticket_number=active["ticket_number"]), **options
    )
    await callback.answer()
