import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot import texts
from bot.keyboards.csat import csat_keyboard
from bot.keyboards.ticket import closed_ticket_keyboard, new_ticket_keyboard
from bot.services.api_client import (
    ApiClient,
    ApiError,
    ApiUnavailableError,
    TicketClosedError,
)
from bot.services.client_context import (
    PENDING_MESSAGES,
    clear_preserving_pending,
    remember_rating_prompt,
    remove_stale_rating_prompt,
)
from bot.services.message_utils import extract_payload, validate_attachment
from bot.services.miniapp import with_miniapp
from bot.states import BotState

router = Router(name="dialog")
logger = logging.getLogger(__name__)
RETRY_PREFIX = "retry_msg:"
RETRY_TEXT = "Сообщение сохранено. Нажмите кнопку, чтобы повторить отправку."
CHANGE_TEXT = "Активное обращение изменилось. Отправить сохранённое сообщение в обращение [#{number}]?"


def pending_callback(item):
    message_id = item["payload"]["telegram_message_id"]
    target = item.get("target") or "-"
    return f"{RETRY_PREFIX}{message_id}:{target}"


def pending_keyboard(item):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Продолжить отправку", callback_data=pending_callback(item))]
    ])


async def reset_inactive_dialog(message: Message, state: FSMContext,
                                *, closed_ticket_id: str | None = None, miniapp=None) -> None:
    await clear_preserving_pending(state)
    await state.set_state(BotState.MAIN_MENU)
    if closed_ticket_id is None:
        await message.answer(texts.TICKET_NO_ACTIVE, reply_markup=with_miniapp(miniapp, new_ticket_keyboard()))
        return
    sent = await message.answer(
        texts.TICKET_CLOSED_REOPEN, reply_markup=with_miniapp(miniapp, closed_ticket_keyboard(), closed_ticket_id),
    )
    await state.update_data(reopen_ticket_id=closed_ticket_id, reopen_prompt_message_id=sent.message_id)


async def save_pending(state, payload, expected_ticket):
    data = await state.get_data()
    queue = list(data.get(PENDING_MESSAGES) or [])
    if not any(item["payload"]["telegram_message_id"] == payload["telegram_message_id"] for item in queue):
        queue.append({"payload": payload, "target": expected_ticket})
    await state.update_data(**{PENDING_MESSAGES: queue})
    return queue


async def prompt_pending(message, state, queue, active):
    item = queue[0]
    target = active["ticket_id"] if active else None
    changed = target is not None and item.get("target") != target
    if active is not None:
        item["target"] = target
    await state.update_data(**{PENDING_MESSAGES: queue})
    text = CHANGE_TEXT.format(number=active.get("ticket_number") or "—") if changed else RETRY_TEXT
    await message.answer(text, reply_markup=pending_keyboard(item))


async def show_pending(message, state, active=None):
    data = await state.get_data()
    queue = list(data.get(PENDING_MESSAGES) or [])
    if queue:
        await prompt_pending(message, state, queue, active)


async def send_payload(message, state, api_client, ticket_id, payload, *, miniapp=None):
    """True if terminal; False means keep the original payload for confirmation/retry."""
    try:
        await api_client.send_message(ticket_id=ticket_id, **payload)
    except TicketClosedError:
        await reset_inactive_dialog(message, state, closed_ticket_id=ticket_id, miniapp=miniapp)
        return False
    except ApiError as exc:
        logger.warning("Client message delivery failed: %s", exc.code or type(exc).__name__)
        if exc.code == "ATTACHMENT_TOO_LARGE":
            await message.answer(texts.ERR_FILE_SIZE)
            return True
        if exc.code == "ATTACHMENT_TYPE_NOT_ALLOWED":
            await message.answer(texts.ERR_FILE_FORMAT)
            return True
        if exc.code == "TICKET_NOT_FOUND":
            await reset_inactive_dialog(message, state, miniapp=miniapp)
        elif not isinstance(exc, ApiUnavailableError) and (exc.status is None or exc.status < 500):
            await message.answer(texts.ERR_SEND_FAILED)
        return False
    return True


@router.message(BotState.ACTIVE_DIALOG)
async def active_dialog_message(message: Message, state: FSMContext, api_client: ApiClient,
                                miniapp=None, *, client_context=None) -> None:
    if message.from_user is None:
        return
    valid, error_text = validate_attachment(message)
    if not valid:
        await message.answer(error_text)
        return

    data = await state.get_data()
    previous = data.get("ticket_id")
    payload = extract_payload(message)
    try:
        context = client_context if client_context is not None else await api_client.get_client_context(message.from_user.id)
    except ApiError:
        queue = await save_pending(state, payload, previous)
        await prompt_pending(message, state, queue, None)
        return

    await remove_stale_rating_prompt(message, state, context)
    active = context.get("active_ticket")
    if not active:
        queue = await save_pending(state, payload, previous)
        pending = context.get("pending_rating")
        await reset_inactive_dialog(message, state, closed_ticket_id=previous, miniapp=miniapp)
        if pending:
            await state.update_data(pending_rating_ticket_id=pending["ticket_id"],
                                    pending_rating_ticket_number=pending.get("ticket_number"))
            await state.set_state(BotState.CSAT_RATING)
            sent = await message.answer(texts.TICKET_CLOSED_CSAT,
                                 reply_markup=with_miniapp(miniapp, csat_keyboard(pending["ticket_id"]), pending["ticket_id"]))
            await remember_rating_prompt(state, sent, pending["ticket_id"])
        await prompt_pending(message, state, queue, None)
        return

    ticket_id = active["ticket_id"]
    queue = data.get(PENDING_MESSAGES) or []
    if previous != ticket_id:
        await state.update_data(ticket_id=ticket_id, ticket_number=active.get("ticket_number"),
                                reopen_ticket_id=None, reopen_prompt_message_id=None)
    await state.set_state(BotState.ACTIVE_DIALOG)

    if queue or previous and previous != ticket_id:
        queue = await save_pending(state, payload, previous)
        await prompt_pending(message, state, queue, active)
        return
    if not await send_payload(message, state, api_client, ticket_id, payload, miniapp=miniapp):
        queue = await save_pending(state, payload, ticket_id)
        await prompt_pending(message, state, queue, active)


@router.callback_query(F.data.startswith(RETRY_PREFIX))
async def retry_pending(callback: CallbackQuery, state: FSMContext, api_client: ApiClient, miniapp=None):
    if not isinstance(callback.message, Message):
        await callback.answer()
        return
    data = await state.get_data()
    queue = list(data.get(PENDING_MESSAGES) or [])
    if not queue or callback.data != pending_callback(queue[0]):
        await callback.answer("Эта кнопка больше неактуальна.", show_alert=True)
        return
    try:
        context = await api_client.get_client_context(callback.from_user.id)
    except ApiError:
        await callback.answer(texts.ERR_SERVICE_UNAVAILABLE, show_alert=True)
        return
    active = context.get("active_ticket")
    if not active:
        await callback.answer(texts.TICKET_NO_ACTIVE, show_alert=True)
        return
    ticket_id = active["ticket_id"]
    item = queue[0]
    await state.update_data(ticket_id=ticket_id, ticket_number=active.get("ticket_number"),
                                reopen_ticket_id=None, reopen_prompt_message_id=None)
    await state.set_state(BotState.ACTIVE_DIALOG)
    if item.get("target") != ticket_id:
        await prompt_pending(callback.message, state, queue, active)
        await callback.answer()
        return
    await callback.answer()
    if await send_payload(callback.message, state, api_client, ticket_id, item["payload"], miniapp=miniapp):
        queue.pop(0)
        await state.update_data(**{PENDING_MESSAGES: queue})
        await callback.message.edit_reply_markup(reply_markup=None)
        if queue:
            await prompt_pending(callback.message, state, queue, active)
    else:
        await prompt_pending(callback.message, state, queue, active)
