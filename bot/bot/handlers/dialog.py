import logging

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot import texts
from bot.keyboards.ticket import (
    closed_ticket_keyboard,
    new_ticket_keyboard,
)
from bot.services.api_client import (
    ApiClient,
    ApiError,
    TicketClosedError,
)
from bot.services.message_utils import (
    extract_payload,
    validate_attachment,
)
from bot.states import BotState

router = Router(name="dialog")
logger = logging.getLogger(__name__)

async def reset_inactive_dialog(
    message: Message,
    state: FSMContext,
    *,
    closed_ticket_id: str | None = None,
) -> None:
    await state.clear()
    await state.set_state(BotState.MAIN_MENU)

    if closed_ticket_id is None:
        await message.answer(
            texts.TICKET_NO_ACTIVE,
            reply_markup=new_ticket_keyboard(),
        )
        return

    sent = await message.answer(
        texts.TICKET_CLOSED_REOPEN,
        reply_markup=closed_ticket_keyboard(),
    )

    await state.update_data(
        reopen_ticket_id=closed_ticket_id,
        reopen_prompt_message_id=sent.message_id,
    )

@router.message(BotState.ACTIVE_DIALOG)
async def active_dialog_message(
    message: Message,
    state: FSMContext,
    api_client: ApiClient,
) -> None:
    if message.from_user is None:
        return

    valid, error_text = validate_attachment(message)
    if not valid:
        await message.answer(error_text)
        return

    data = await state.get_data()
    ticket_id = data.get("ticket_id")

    if not ticket_id:
        try:
            active = await api_client.get_active_ticket(
                message.from_user.id
            )
        except ApiError:
            logger.exception("Failed to restore active ticket")
            await message.answer(texts.ERR_SERVICE_UNAVAILABLE)
            return

        if not active:
            await reset_inactive_dialog(message, state)
            return

        ticket_id = active["ticket_id"]
        await state.update_data(
            ticket_id=ticket_id,
            ticket_number=active.get("ticket_number"),
        )

    try:
        await api_client.send_message(
            ticket_id=ticket_id,
            **extract_payload(message),
        )
    except TicketClosedError:
        await reset_inactive_dialog(
            message,
            state,
            closed_ticket_id=ticket_id,
        )
    except ApiError as exc:
        logger.exception("Failed to send client message")

        if exc.code == "TICKET_NOT_FOUND":
            await reset_inactive_dialog(message, state)
        elif exc.code == "ATTACHMENT_TOO_LARGE":
            await message.answer(texts.ERR_FILE_SIZE)
        elif exc.code == "ATTACHMENT_TYPE_NOT_ALLOWED":
            await message.answer(texts.ERR_FILE_FORMAT)
        else:
            await message.answer(texts.ERR_SEND_FAILED)