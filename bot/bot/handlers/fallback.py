from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import texts
from bot.keyboards.csat import csat_keyboard
from bot.keyboards.main_menu import main_menu_keyboard
from bot.keyboards.ticket import confirm_ticket_keyboard
from bot.states import BotState

router = Router(name="fallback")

@router.message(BotState.CONFIRM_TICKET)
async def remind_ticket_confirmation(
    message: Message,
) -> None:
    await message.answer(
        texts.CONFIRM_TICKET_REMINDER,
        reply_markup=confirm_ticket_keyboard(),
    )

@router.message()
async def handle_unexpected_message(
    message: Message,
    state: FSMContext,
) -> None:
    current_state = await state.get_state()

    if current_state == BotState.CSAT_RATING.state:
        data = await state.get_data()
        ticket_id = data.get("pending_rating_ticket_id")

        if ticket_id:
            await message.answer(
                texts.TICKET_CLOSED_CSAT,
                reply_markup=csat_keyboard(ticket_id),
            )
            return

    await message.answer(
        texts.MENU_ACTION_PROMPT,
        reply_markup=main_menu_keyboard(),
    )

@router.callback_query()
async def handle_unknown_callback(
    callback: CallbackQuery,
) -> None:
    await callback.answer(
        "Эта кнопка больше неактуальна. Используйте /start.",
        show_alert=True,
    )
