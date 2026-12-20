import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot import texts
from bot.handlers.dialog import active_dialog_message
from bot.services.api_client import (
    ApiError,
    TicketClosedError,
)
from bot.states import BotState

NS = SimpleNamespace

def make_message(**kwargs):
    data = {
        "message_id": 100,
        "from_user": NS(id=123),
        "text": None,
        "caption": None,
        "photo": None,
        "document": None,
        "sticker": None,
        "animation": None,
        "voice": None,
        "video_note": None,
        "video": None,
        "audio": None,
        "answer": AsyncMock(),
    }
    data.update(kwargs)
    return NS(**data)

class DialogHandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.message = make_message(text="Здравствуйте")
        self.state = NS(
            get_data=AsyncMock(
                return_value={
                    "ticket_id": "ticket-123",
                    "ticket_number": 42,
                }
            ),
            update_data=AsyncMock(),
            clear=AsyncMock(),
            set_state=AsyncMock(),
        )
        self.api = NS(
            send_message=AsyncMock(),
            get_client_context=AsyncMock(return_value={"active_ticket": {"ticket_id": "ticket-123", "ticket_number": 42}, "pending_rating": None}),
        )

    async def test_send_text(self):
        await active_dialog_message(
            self.message, self.state, self.api
        )

        self.api.send_message.assert_awaited_once_with(
            ticket_id="ticket-123",
            telegram_message_id=100,
            message_type="text",
            content="Здравствуйте",
        )
        self.message.answer.assert_not_awaited()

    async def test_send_photo(self):
        self.message.text = None
        self.message.caption = "Фото проблемы"
        self.message.photo = [
            NS(file_id="small", file_size=100),
            NS(file_id="large", file_size=200),
        ]

        await active_dialog_message(
            self.message, self.state, self.api
        )

        self.api.send_message.assert_awaited_once_with(
            ticket_id="ticket-123",
            telegram_message_id=100,
            message_type="photo",
            file_id="large",
            caption="Фото проблемы",
            file_size_bytes=200,
        )

    async def test_send_document(self):
        self.message.text = None
        self.message.document = NS(
            file_id="file-1",
            file_name="report.pdf",
            file_size=1000,
            mime_type="application/pdf",
        )

        await active_dialog_message(
            self.message, self.state, self.api
        )

        self.api.send_message.assert_awaited_once_with(
            ticket_id="ticket-123",
            telegram_message_id=100,
            message_type="document",
            file_id="file-1",
            file_name="report.pdf",
            caption=None,
            mime_type="application/pdf",
            file_size_bytes=1000,
        )

    async def test_reserved_new_ticket_accepts_document(self):
        from bot.services.api_client import StubApiClient

        api = StubApiClient("company")
        ticket = await api.create_ticket(123, 123, "client", "Client")
        self.state.get_data.return_value = {"ticket_id": ticket["ticket_id"]}
        message = make_message(document=NS(file_id="file-1", file_name="test.pdf",
                                           file_size=20, mime_type="application/pdf"))
        await active_dialog_message(message, self.state, api)
        await active_dialog_message(message, self.state, api)
        self.assertEqual(len(api.sent_messages), 1)
        self.assertEqual(api.sent_messages[0]["telegram_message_id"], 100)
        self.assertEqual(api.sent_messages[0]["ticket_id"], ticket["ticket_id"])
        self.assertEqual(api.sent_messages[0]["ticket_status"], "new")
        message.answer.assert_not_awaited()

    async def test_sticker_rejected(self):
        self.message.text = None
        self.message.sticker = NS(file_id="sticker")

        await active_dialog_message(
            self.message, self.state, self.api
        )

        self.api.send_message.assert_not_awaited()
        self.message.answer.assert_awaited_once_with(
            texts.ERR_STICKER
        )

    async def test_restore_ticket_from_api(self):
        self.state.get_data.return_value = {}
        self.api.get_client_context.return_value = {"active_ticket": {
            "ticket_id": "restored-1",
            "ticket_number": 17,
        }, "pending_rating": None}

        await active_dialog_message(
            self.message, self.state, self.api
        )

        self.api.get_client_context.assert_awaited_once_with(
            123
        )
        self.state.update_data.assert_awaited_once_with(
            ticket_id="restored-1",
            ticket_number=17,
            reopen_ticket_id=None,
            reopen_prompt_message_id=None,
        )
        self.assertEqual(
            self.api.send_message.await_args.kwargs["ticket_id"],
            "restored-1",
        )

    async def test_no_active_ticket(self):
        self.state.get_data.return_value = {}
        self.api.get_client_context.return_value = {"active_ticket": None, "pending_rating": None}

        await active_dialog_message(
            self.message, self.state, self.api
        )

        self.api.send_message.assert_not_awaited()
        self.state.clear.assert_awaited_once()
        self.state.set_state.assert_awaited_once_with(BotState.MAIN_MENU)
        self.assertEqual(self.message.answer.await_args_list[0].args[0], texts.TICKET_NO_ACTIVE)
        self.assertEqual(self.message.answer.await_args_list[-1].args[0], "Сообщение сохранено. Нажмите кнопку, чтобы повторить отправку.")

    async def test_closed_ticket(self):
        self.api.send_message.side_effect = TicketClosedError(
            "Ticket closed",
            code="TICKET_CLOSED",
            status=409,
        )

        await active_dialog_message(
            self.message, self.state, self.api
        )

        self.state.clear.assert_awaited_once()
        self.state.set_state.assert_awaited_with(BotState.MAIN_MENU)

    async def test_attachment_too_large(self):
        self.api.send_message.side_effect = ApiError(
            "Attachment too large",
            code="ATTACHMENT_TOO_LARGE",
            status=422,
        )

        await active_dialog_message(
            self.message, self.state, self.api
        )

        self.message.answer.assert_awaited_once_with(
            texts.ERR_FILE_SIZE
        )

    async def test_send_error(self):
        self.api.send_message.side_effect = ApiError(
            "API failure",
            status=500,
        )

        await active_dialog_message(
            self.message, self.state, self.api
        )

        self.assertEqual(self.message.answer.await_args.args[0], "Сообщение сохранено. Нажмите кнопку, чтобы повторить отправку.")
        self.assertEqual(self.state.update_data.await_args.kwargs["pending_messages"][0]["payload"]["content"], "Здравствуйте")

    async def test_closed_ticket_shows_reopen_button(self):
        self.message.answer.return_value = NS(message_id=777)

        self.api.send_message.side_effect = TicketClosedError(
            "Ticket closed",
            code="TICKET_CLOSED",
            status=409,
        )

        await active_dialog_message(
            self.message, self.state, self.api
        )

        args, kwargs = self.message.answer.await_args_list[0]

        self.assertEqual(
            args[0], texts.TICKET_CLOSED_REOPEN
        )
        self.assertEqual(
            kwargs["reply_markup"]
            .inline_keyboard[1][0].callback_data,
            "reopen_ticket",
        )

        self.state.update_data.assert_any_await(
            reopen_ticket_id="ticket-123",
            reopen_prompt_message_id=777,
        )

if __name__ == "__main__":
    unittest.main()
