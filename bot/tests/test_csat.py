
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiogram.types import Message

from bot import texts
from bot.handlers.csat import handle_csat
from bot.services.api_client import ApiError
from bot.states import BotState

NS = SimpleNamespace

class CsatHandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.message = Mock(spec=Message)
        self.message.edit_text = AsyncMock()
        self.message.edit_reply_markup = AsyncMock()

        self.callback = NS(
            data="csat:closed-123:5",
            from_user=NS(id=123),
            message=self.message,
            answer=AsyncMock(),
        )

        self.state = NS(
            get_data=AsyncMock(return_value={}),
            clear=AsyncMock(),
            update_data=AsyncMock(),
            set_state=AsyncMock(),
        )

        self.context = {
            "active_ticket": None,
            "pending_rating": {
                "ticket_id": "closed-123",
                "ticket_number": 25,
            },
        }

        self.api = NS(
            get_client_context=AsyncMock(
                return_value=self.context
            ),
            submit_rating=AsyncMock(return_value=True),
        )

    async def test_successful_rating(self):
        await handle_csat(
            self.callback, self.state, self.api
        )

        self.api.get_client_context.assert_awaited_once_with(
            123
        )
        self.api.submit_rating.assert_awaited_once_with(
            "closed-123", 5
        )
        self.state.clear.assert_awaited_once()
        self.state.set_state.assert_awaited_once_with(
            BotState.MAIN_MENU
        )

        args, kwargs = self.message.edit_text.await_args
        self.assertEqual(args[0], texts.CSAT_THANKS)
        self.assertEqual(
            kwargs["reply_markup"]
            .inline_keyboard[0][0].callback_data,
            "open_faq",
        )
        self.callback.answer.assert_awaited_once_with()

    async def test_duplicate_rating(self):
        self.api.submit_rating.return_value = False

        await handle_csat(
            self.callback, self.state, self.api
        )

        self.callback.answer.assert_awaited_once_with(
            texts.CSAT_ALREADY_RATED,
            show_alert=True,
        )
        self.state.clear.assert_awaited_once()
        self.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
        self.message.edit_text.assert_not_awaited()

    async def test_no_pending_rating(self):
        self.context["pending_rating"] = None

        await handle_csat(
            self.callback, self.state, self.api
        )

        self.api.submit_rating.assert_not_awaited()
        self.state.clear.assert_awaited_once()
        self.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)

    async def test_wrong_ticket_id(self):
        self.callback.data = "csat:other-ticket:5"

        await handle_csat(
            self.callback, self.state, self.api
        )

        self.api.submit_rating.assert_not_awaited()
        self.callback.answer.assert_awaited_once_with(
            texts.CSAT_ALREADY_RATED,
            show_alert=True,
        )

    async def test_invalid_score(self):
        self.callback.data = "csat:closed-123:9"

        await handle_csat(
            self.callback, self.state, self.api
        )

        self.api.get_client_context.assert_not_awaited()
        self.api.submit_rating.assert_not_awaited()

    async def test_api_error(self):
        self.api.submit_rating.side_effect = ApiError(
            "Service unavailable",
            status=500,
        )

        await handle_csat(
            self.callback, self.state, self.api
        )

        self.state.clear.assert_not_awaited()
        self.callback.answer.assert_awaited_once_with(
            texts.ERR_SERVICE_UNAVAILABLE,
            show_alert=True,
        )

    async def test_preserve_active_ticket(self):
        self.context["active_ticket"] = {
            "ticket_id": "active-456",
            "ticket_number": 30,
        }

        await handle_csat(
            self.callback, self.state, self.api
        )

        self.state.update_data.assert_awaited_once_with(
            ticket_id="active-456",
            ticket_number=30,
        )
        self.state.set_state.assert_awaited_once_with(
            BotState.ACTIVE_DIALOG
        )
        self.message.edit_text.assert_awaited_once_with(
            texts.CSAT_THANKS,
            reply_markup=None,
        )

if __name__ == "__main__":
    unittest.main()