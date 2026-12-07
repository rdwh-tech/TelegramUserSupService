import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot import texts
from bot.handlers.errors import global_error_handler
from bot.handlers.fallback import (
    handle_unexpected_message,
    handle_unknown_callback,
    remind_ticket_confirmation,
)
from bot.states import BotState


class FallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.message = SimpleNamespace(
            answer=AsyncMock()
        )
        self.state = SimpleNamespace(
            get_state=AsyncMock(
                return_value=BotState.MAIN_MENU.state
            ),
            get_data=AsyncMock(return_value={}),
        )

    async def test_confirmation_reminder(self):
        await remind_ticket_confirmation(self.message)

        args, kwargs = self.message.answer.await_args

        self.assertEqual(
            args[0],
            texts.CONFIRM_TICKET_REMINDER,
        )
        self.assertEqual(
            kwargs["reply_markup"]
            .inline_keyboard[0][0].callback_data,
            "confirm_create_ticket",
        )

    async def test_unexpected_main_menu_message(self):
        await handle_unexpected_message(
            self.message, self.state
        )

        args, kwargs = self.message.answer.await_args

        self.assertEqual(args[0], texts.MENU_ACTION_PROMPT)
        self.assertEqual(
            kwargs["reply_markup"]
            .inline_keyboard[0][0].callback_data,
            "open_faq",
        )

    async def test_csat_reminder(self):
        self.state.get_state.return_value = (
            BotState.CSAT_RATING.state
        )
        self.state.get_data.return_value = {
            "pending_rating_ticket_id": "closed-1"
        }

        await handle_unexpected_message(
            self.message, self.state
        )

        args, kwargs = self.message.answer.await_args

        self.assertEqual(args[0], texts.TICKET_CLOSED_CSAT)
        self.assertEqual(
            kwargs["reply_markup"]
            .inline_keyboard[0][0].callback_data,
            "csat:closed-1:1",
        )

    async def test_unknown_callback(self):
        callback = SimpleNamespace(
            answer=AsyncMock()
        )

        await handle_unknown_callback(callback)

        callback.answer.assert_awaited_once_with(
            "Эта кнопка больше неактуальна. Используйте /start.",
            show_alert=True,
        )

    async def test_global_message_error(self):
        event = SimpleNamespace(
            exception=RuntimeError("Test failure"),
            update=SimpleNamespace(
                message=self.message,
                callback_query=None,
            ),
        )

        result = await global_error_handler(event)

        self.assertTrue(result)
        self.message.answer.assert_awaited_once_with(
            texts.ERR_GENERIC
        )

    async def test_global_callback_error(self):
        callback = SimpleNamespace(
            answer=AsyncMock()
        )
        event = SimpleNamespace(
            exception=RuntimeError("Test failure"),
            update=SimpleNamespace(
                message=None,
                callback_query=callback,
            ),
        )

        result = await global_error_handler(event)

        self.assertTrue(result)
        callback.answer.assert_awaited_once_with(
            texts.ERR_GENERIC,
            show_alert=True,
        )

if __name__ == "__main__":
    unittest.main()