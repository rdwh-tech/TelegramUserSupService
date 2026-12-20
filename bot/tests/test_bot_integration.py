import time
import unittest
from itertools import count
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageReplyMarkup,
    EditMessageText,
    SendMessage,
)
from aiogram.types import Update

from bot import texts
from bot.handlers.commands import router as commands_router
from bot.handlers.csat import router as csat_router
from bot.handlers.dialog import router as dialog_router
from bot.handlers.fallback import router as fallback_router
from bot.handlers.faq import router as faq_router
from bot.handlers.ticket import router as ticket_router
from bot.services.api_client import ApiUnavailableError, StubApiClient
from bot.services.miniapp import MiniApp
from bot.states import BotState


class BotIntegrationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.dp = Dispatcher(storage=MemoryStorage())

        for router in (
            commands_router,
            faq_router,
            ticket_router,
            dialog_router,
            csat_router,
            fallback_router,
        ):
            cls.dp.include_router(router)

    async def asyncSetUp(self):
        self.bot = Bot(token="42:TEST")
        self.api = StubApiClient("demo-company")

        self.update_ids = count(1)
        self.message_ids = count(10)
        self.reply_ids = count(1000)
        self.telegram_calls = []
        self.miniapp = None

        async def fake_bot_call(bot, method, request_timeout=None):
            self.telegram_calls.append(method)

            if isinstance(method, SendMessage):
                return SimpleNamespace(
                    message_id=next(self.reply_ids)
                )

            if isinstance(
                method,
                (EditMessageText, EditMessageReplyMarkup, AnswerCallbackQuery),
            ):
                return True

            raise AssertionError(
                f"Unexpected Telegram API call: {type(method)}"
            )

        self.bot_patch = patch.object(
            Bot, "__call__", new=fake_bot_call
        )
        self.bot_patch.start()

        context = self.dp.fsm.get_context(
            bot=self.bot,
            chat_id=123,
            user_id=123,
        )
        await context.clear()

    async def asyncTearDown(self):
        self.bot_patch.stop()
        await self.bot.session.close()

    def make_message(self, text, message_id=None):
        return {
            "message_id": (
                message_id
                if message_id is not None
                else next(self.message_ids)
            ),
            "date": int(time.time()),
            "chat": {"id": 123, "type": "private"},
            "from": {
                "id": 123,
                "is_bot": False,
                "first_name": "Client",
                "username": "test_client",
            },
            "text": text,
        }

    async def feed(self, payload):
        update = Update.model_validate(
            {
                "update_id": next(self.update_ids),
                **payload,
            },
            context={"bot": self.bot},
        )

        await self.dp.feed_update(
            self.bot,
            update,
            api_client=self.api,
            miniapp=self.miniapp,
        )

        errors = [
            method
            for method in self.telegram_calls
            if getattr(method, "text", None) == texts.ERR_GENERIC
        ]
        self.assertFalse(errors, "Unexpected handler error")

    async def send_message(self, text):
        await self.feed({
            "message": self.make_message(text)
        })

    async def click(self, data, message_id=500):
        await self.feed({
            "callback_query": {
                "id": str(next(self.update_ids)),
                "from": {
                    "id": 123,
                    "is_bot": False,
                    "first_name": "Client",
                    "username": "test_client",
                },
                "chat_instance": "test-chat",
                "data": data,
                "message": {
                    "message_id": message_id,
                    "date": int(time.time()),
                    "chat": {
                        "id": 123,
                        "type": "private",
                    },
                    "from": {
                        "id": 42,
                        "is_bot": True,
                        "first_name": "TestBot",
                    },
                    "text": "Test message",
                },
            },
        })

    async def get_state(self):
        context = self.dp.fsm.get_context(
            bot=self.bot,
            chat_id=123,
            user_id=123,
        )
        return await context.get_state()

    async def get_data(self):
        context = self.dp.fsm.get_context(
            bot=self.bot,
            chat_id=123,
            user_id=123,
        )
        return await context.get_data()

    async def create_ticket(self):
        await self.send_message("/start")
        await self.send_message("/newticket")
        await self.click("confirm_create_ticket", message_id=(await self.get_data())["create_prompt_message_id"])
        return (await self.get_data())["ticket_id"]

    async def test_complete_user_flow(self):
        await self.send_message("/start")
        self.assertEqual(
            await self.get_state(),
            BotState.MAIN_MENU.state,
        )

        await self.click("open_faq")
        self.assertEqual(
            await self.get_state(),
            BotState.FAQ_LIST.state,
        )

        await self.click("faq:1")
        self.assertEqual(
            await self.get_state(),
            BotState.FAQ_ANSWER.state,
        )

        await self.click("open_faq")
        await self.click("back_to_main")
        self.assertEqual(
            await self.get_state(),
            BotState.MAIN_MENU.state,
        )

        await self.click("new_ticket")
        self.assertEqual(
            await self.get_state(),
            BotState.CONFIRM_TICKET.state,
        )

        await self.click("confirm_create_ticket", message_id=(await self.get_data())["create_prompt_message_id"])
        self.assertEqual(
            await self.get_state(),
            BotState.ACTIVE_DIALOG.state,
        )

        ticket_id = (await self.get_data())["ticket_id"]

        await self.send_message("Не могу войти в кабинет")
        self.assertEqual(
            self.api.sent_messages[-1]["content"],
            "Не могу войти в кабинет",
        )
        self.assertEqual(
            self.api.sent_messages[-1]["ticket_id"],
            ticket_id,
        )

        await self.send_message("/start")
        self.assertEqual(
            await self.get_state(),
            BotState.ACTIVE_DIALOG.state,
        )
        self.assertEqual(
            (await self.get_data())["ticket_id"],
            ticket_id,
        )

        await self.send_message("/newticket")
        self.assertEqual(len(self.api._tickets), 1)

    async def test_fallback_and_cancel(self):
        await self.send_message("/start")
        await self.send_message("Обычный текст")

        self.assertTrue(any(
            isinstance(call, SendMessage)
            and call.text == texts.MENU_ACTION_PROMPT
            for call in self.telegram_calls
        ))

        await self.send_message("/newticket")
        await self.send_message("Подтверждаю текстом")

        self.assertEqual(
            await self.get_state(),
            BotState.CONFIRM_TICKET.state,
        )
        self.assertTrue(any(
            isinstance(call, SendMessage)
            and call.text == texts.CONFIRM_TICKET_REMINDER
            for call in self.telegram_calls
        ))

        await self.click("cancel_create_ticket", message_id=(await self.get_data())["create_prompt_message_id"])
        self.assertEqual(
            await self.get_state(),
            BotState.MAIN_MENU.state,
        )
        self.assertEqual(len(self.api._tickets), 0)

    async def test_csat_flow(self):
        ticket_id = await self.create_ticket()
        await self.api.close_ticket(ticket_id)

        await self.send_message("/start")
        self.assertEqual(
            await self.get_state(),
            BotState.CSAT_RATING.state,
        )

        await self.click(f"csat:{ticket_id}:5")
        self.assertEqual(
            await self.get_state(),
            BotState.MAIN_MENU.state,
        )

        self.assertIn(ticket_id, self.api._rated)

        await self.click(f"csat:{ticket_id}:5")
        self.assertEqual(
            self.telegram_calls[-1].text,
            texts.CSAT_ALREADY_RATED,
        )

    async def test_reopen_flow(self):
        ticket_id = await self.create_ticket()
        await self.api.close_ticket(ticket_id)

        await self.send_message("Ещё один вопрос")
        self.assertEqual(
            await self.get_state(),
            BotState.CSAT_RATING.state,
        )

        data = await self.get_data()
        self.assertEqual(
            data["reopen_ticket_id"],
            ticket_id,
        )

        await self.click(
            "reopen_ticket",
            message_id=data["reopen_prompt_message_id"],
        )

        self.assertEqual(
            await self.get_state(),
            BotState.ACTIVE_DIALOG.state,
        )
        self.assertEqual(
            (await self.get_data())["ticket_id"],
            ticket_id,
        )

    async def test_miniapp_registration_and_external_creation(self):
        company = str(uuid4())
        self.miniapp = MiniApp("https://support.example.test", company)
        await self.send_message("/start")
        welcome = self.telegram_calls[-1]
        assert welcome.reply_markup.inline_keyboard[-1][0].web_app.url == f"https://support.example.test/mini/{company}"
        ticket = await self.api.create_ticket(123, 123, "test_client", "Client")
        await self.send_message("From Telegram after Mini App creation")
        assert self.api.sent_messages[-1]["ticket_id"] == ticket["ticket_id"]
        assert (await self.get_data())["ticket_id"] == ticket["ticket_id"]
        assert await self.get_state() == BotState.ACTIVE_DIALOG.state

    async def test_external_ticket_change_requires_explicit_confirmation(self):
        old = await self.create_ticket()
        await self.api.close_ticket(old)
        new = (await self.api.create_ticket(123, 123, "test_client", "Client"))["ticket_id"]
        await self.send_message("Do not silently forward this")
        assert self.api.sent_messages == []
        queue = (await self.get_data())["pending_messages"]
        original_id = queue[0]["payload"]["telegram_message_id"]
        callback = self.telegram_calls[-1].reply_markup.inline_keyboard[0][0].callback_data
        assert new in callback
        await self.click(callback)
        assert len(self.api.sent_messages) == 1
        assert self.api.sent_messages[0]["ticket_id"] == new
        assert self.api.sent_messages[0]["telegram_message_id"] == original_id
        await self.click(callback)
        assert len(self.api.sent_messages) == 1

    async def test_network_failure_keeps_message_and_original_id(self):
        ticket = await self.create_ticket()
        real_send = self.api.send_message
        async def fail(*args, **kwargs):
            raise ApiUnavailableError("timeout")
        with patch.object(self.api, "send_message", new=fail):
            await self.send_message("Unsaved text")
        queue = (await self.get_data())["pending_messages"]
        original_id = queue[0]["payload"]["telegram_message_id"]
        assert queue[0]["payload"]["content"] == "Unsaved text"
        callback = self.telegram_calls[-1].reply_markup.inline_keyboard[0][0].callback_data
        await self.send_message("/start")
        with patch.object(self.api, "send_message", new=real_send):
            await self.click(callback)
        assert len(self.api.sent_messages) == 1
        assert self.api.sent_messages[0]["telegram_message_id"] == original_id
        assert self.api.sent_messages[0]["ticket_id"] == ticket
        assert (await self.get_data())["pending_messages"] == []

    async def test_old_pending_button_cannot_target_third_ticket(self):
        old = await self.create_ticket()
        await self.api.close_ticket(old)
        next_ticket = (await self.api.create_ticket(123, 123, "client", "Client"))["ticket_id"]
        await self.send_message("Pending")
        callback = self.telegram_calls[-1].reply_markup.inline_keyboard[0][0].callback_data
        await self.api.close_ticket(next_ticket)
        third = (await self.api.create_ticket(123, 123, "client", "Client"))["ticket_id"]
        await self.click(callback)
        assert self.api.sent_messages == []
        retry = next(method for method in reversed(self.telegram_calls) if isinstance(method, SendMessage))
        new_callback = retry.reply_markup.inline_keyboard[0][0].callback_data
        assert third in new_callback
        await self.click(callback)
        assert self.api.sent_messages == []
        await self.click(new_callback)
        assert self.api.sent_messages[-1]["ticket_id"] == third

    async def test_external_rating_removes_stale_buttons(self):
        ticket = await self.create_ticket()
        await self.api.close_ticket(ticket)
        await self.send_message("/start")
        assert await self.api.submit_rating(ticket, 4)
        await self.click(f"csat:{ticket}:5")
        assert len(self.api._rated) == 1
        assert await self.get_state() == BotState.MAIN_MENU.state
        assert any(isinstance(method, EditMessageReplyMarkup) for method in self.telegram_calls)

    async def test_external_rating_removes_prompt_on_next_sync_without_click(self):
        ticket = await self.create_ticket()
        await self.api.close_ticket(ticket)
        await self.send_message("/start")
        old_prompt = (await self.get_data())["rating_prompt"]["message_id"]
        assert await self.api.submit_rating(ticket, 4)
        await self.send_message("/start")
        assert any(isinstance(method, EditMessageReplyMarkup) and method.message_id == old_prompt
                   for method in self.telegram_calls)
        assert await self.get_state() == BotState.MAIN_MENU.state

    async def test_external_creation_during_confirmation_uses_existing_ticket(self):
        await self.send_message("/start")
        await self.send_message("/newticket")
        prompt_id = (await self.get_data())["create_prompt_message_id"]
        ticket = await self.api.create_ticket(123, 123, "client", "Client")
        await self.click("confirm_create_ticket", message_id=prompt_id)
        assert len(self.api._tickets) == 1
        assert (await self.get_data())["ticket_id"] == ticket["ticket_id"]

    async def test_old_create_button_does_not_confirm_new_prompt(self):
        await self.send_message("/start")
        await self.send_message("/newticket")
        first = (await self.get_data())["create_prompt_message_id"]
        key = (await self.get_data())["create_idempotency_key"]
        await self.send_message("/newticket")
        second = (await self.get_data())["create_prompt_message_id"]
        assert key == (await self.get_data())["create_idempotency_key"]
        assert first != second
        await self.click("confirm_create_ticket", message_id=first)
        assert not self.api._tickets
        await self.click("confirm_create_ticket", message_id=second)
        assert len(self.api._tickets) == 1


if __name__ == "__main__":
    unittest.main()
