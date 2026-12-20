import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiogram.types import Message

from bot import texts
from bot.handlers.ticket import (
    cancel_ticket,
    confirm_ticket,
    newticket_callback,
    newticket_command,
    reopen_ticket_callback,
)
from bot.services.api_client import (
    ActiveTicketExistsError,
    ApiUnavailableError,
)
from bot.states import BotState


class TicketHandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = SimpleNamespace(
            id=123,
            username="test_user",
            full_name="Test User",
            first_name="Test",
        )

        self.message = Mock(spec=Message)
        self.message.from_user = self.user
        self.message.chat = SimpleNamespace(id=456)
        self.message.message_id = 500
        self.message.answer = AsyncMock(return_value=SimpleNamespace(message_id=500))
        self.message.edit_text = AsyncMock()

        self.callback = Mock()
        self.callback.from_user = self.user
        self.callback.message = self.message
        self.callback.answer = AsyncMock()

        self.state = Mock()
        self.state.clear = AsyncMock()
        self.state.set_state = AsyncMock()
        self.state.update_data = AsyncMock()
        self.state.get_state = AsyncMock(
            return_value=BotState.CONFIRM_TICKET.state
        )
        self.state.get_data = AsyncMock(
            return_value={
                "create_idempotency_key": "test-key", "create_prompt_message_id": 500
            }
        )

        self.api = Mock()
        self.api.get_active_ticket = AsyncMock(
            return_value=None
        )
        self.api.create_ticket = AsyncMock(
            return_value={
                "ticket_id": "ticket-123",
                "ticket_number": 42,
            }
        )

    async def test_newticket_shows_confirmation(self):
        await newticket_command(
            self.message, self.state, self.api
        )

        self.api.get_active_ticket.assert_awaited_once_with(
            123
        )
        self.state.set_state.assert_awaited_once_with(
            BotState.CONFIRM_TICKET
        )

        args, kwargs = self.message.answer.await_args
        self.assertEqual(
            args[0], texts.CONFIRM_TICKET_PROMPT
        )
        self.assertEqual(
            kwargs["reply_markup"]
            .inline_keyboard[0][0].callback_data,
            "confirm_create_ticket",
        )

    async def test_newticket_callback(self):
        await newticket_callback(
            self.callback, self.state, self.api
        )

        self.callback.answer.assert_awaited_once()
        self.message.edit_text.assert_awaited_once()
        self.state.set_state.assert_awaited_once_with(
            BotState.CONFIRM_TICKET
        )

    async def test_existing_active_ticket(self):
        self.api.get_active_ticket.return_value = {
            "ticket_id": "existing-1",
            "ticket_number": 11,
        }

        await newticket_command(
            self.message, self.state, self.api
        )

        self.state.set_state.assert_awaited_once_with(
            BotState.ACTIVE_DIALOG
        )
        self.state.update_data.assert_awaited_once_with(
            ticket_id="existing-1",
            ticket_number=11,
            create_idempotency_key=None,
            create_prompt_message_id=None,
            reopen_ticket_id=None,
            reopen_prompt_message_id=None,
        )
        self.api.create_ticket.assert_not_awaited()

    async def test_confirm_creates_ticket(self):
        await confirm_ticket(
            self.callback, self.state, self.api
        )

        self.api.create_ticket.assert_awaited_once_with(
            telegram_user_id=123,
            telegram_chat_id=456,
            telegram_username="test_user",
            telegram_full_name="Test User",
            first_name="Test",
            idempotency_key="test-key",
        )

        self.state.set_state.assert_awaited_once_with(
            BotState.ACTIVE_DIALOG
        )
        self.message.edit_text.assert_awaited_once_with(
            texts.TICKET_CREATED.format(
                ticket_number=42
            )
        )

    async def test_stale_confirmation(self):
        self.state.get_state.return_value = (
            BotState.MAIN_MENU.state
        )

        await confirm_ticket(
            self.callback, self.state, self.api
        )

        self.api.create_ticket.assert_not_awaited()
        self.state.set_state.assert_not_awaited()

    async def test_cancel_ticket(self):
        await cancel_ticket(self.callback, self.state)

        self.state.clear.assert_awaited_once()
        self.state.set_state.assert_awaited_once_with(
            BotState.MAIN_MENU
        )
        self.api.create_ticket.assert_not_awaited()

    async def test_active_ticket_conflict(self):
        self.api.create_ticket.side_effect = (
            ActiveTicketExistsError(
                "Already exists",
                code="CLIENT_ACTIVE_TICKET_EXISTS",
                status=409,
            )
        )
        self.api.get_active_ticket.return_value = {
            "ticket_id": "existing-2",
            "ticket_number": 12,
        }

        await confirm_ticket(
            self.callback, self.state, self.api
        )

        self.state.set_state.assert_awaited_once_with(
            BotState.ACTIVE_DIALOG
        )
        self.message.edit_text.assert_awaited_once_with(
            texts.TICKET_ALREADY_ACTIVE
        )

    async def test_api_unavailable(self):
        self.api.create_ticket.side_effect = (
            ApiUnavailableError("Service unavailable")
        )

        await confirm_ticket(
            self.callback, self.state, self.api
        )

        self.message.answer.assert_awaited_once_with(
            texts.ERR_SERVICE_UNAVAILABLE
        )
        self.state.set_state.assert_not_awaited()

    async def test_reopen_success(self):
        self.message.message_id = 777
        self.state.get_data.return_value = {
            "reopen_ticket_id": "closed-1",
            "reopen_prompt_message_id": 777,
        }

        self.api.get_active_ticket.side_effect = [
            None,
            {
                "ticket_id": "closed-1",
                "ticket_number": 42,
            },
        ]
        self.api.reopen_ticket = AsyncMock(
            return_value=True
        )

        await reopen_ticket_callback(
            self.callback, self.state, self.api
        )

        self.api.reopen_ticket.assert_awaited_once_with(
            "closed-1"
        )
        self.state.clear.assert_awaited_once()
        self.state.set_state.assert_awaited_once_with(
            BotState.ACTIVE_DIALOG
        )
        self.message.edit_text.assert_awaited_once_with(
            texts.TICKET_REOPENED.format(
                ticket_number=42
            )
        )

    async def test_reopen_stale_button(self):
        self.message.message_id = 777
        self.state.get_data.return_value = {
            "reopen_ticket_id": "closed-1",
            "reopen_prompt_message_id": 888,
        }
        self.api.reopen_ticket = AsyncMock()

        await reopen_ticket_callback(
            self.callback, self.state, self.api
        )

        self.api.reopen_ticket.assert_not_awaited()
        self.callback.answer.assert_awaited_once_with(
            texts.REOPEN_UNAVAILABLE,
            show_alert=True,
        )

    async def test_reopen_not_allowed(self):
        self.message.message_id = 777
        self.state.get_data.return_value = {
            "reopen_ticket_id": "closed-1",
            "reopen_prompt_message_id": 777,
        }
        self.api.reopen_ticket = AsyncMock(
            return_value=False
        )

        await reopen_ticket_callback(
            self.callback, self.state, self.api
        )

        self.state.clear.assert_not_awaited()
        self.callback.answer.assert_awaited_once_with(
            texts.REOPEN_UNAVAILABLE,
            show_alert=True,
        )

    async def test_reopen_when_another_ticket_active(self):
        self.message.message_id = 777
        self.state.get_data.return_value = {
            "reopen_ticket_id": "closed-1",
            "reopen_prompt_message_id": 777,
        }
        self.api.get_active_ticket.return_value = {
            "ticket_id": "active-2",
            "ticket_number": 43,
        }
        self.api.reopen_ticket = AsyncMock()

        await reopen_ticket_callback(
            self.callback, self.state, self.api
        )

        self.api.reopen_ticket.assert_not_awaited()
        self.state.set_state.assert_awaited_once_with(
            BotState.ACTIVE_DIALOG
        )
        self.state.update_data.assert_awaited_once_with(
            ticket_id="active-2",
            ticket_number=43,
            create_idempotency_key=None,
            create_prompt_message_id=None,
            reopen_ticket_id=None,
            reopen_prompt_message_id=None,
        )

if __name__ == "__main__":
    unittest.main()