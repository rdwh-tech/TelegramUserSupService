import unittest
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from bot import texts
from bot.services.mq_events import BotEvent
from bot.services.mq_handler import BotEventHandler, InvalidPayloadError
from bot.states import BotState


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Mock()
        self.bot.send_message = AsyncMock()
        self.fsm = Mock()
        self.context = Mock()
        self.context.get_data = AsyncMock(return_value={})
        self.context.clear = AsyncMock()
        self.context.set_state = AsyncMock()
        self.context.update_data = AsyncMock()
        self.fsm.get_context.return_value = self.context
        self.handler = BotEventHandler(bot=self.bot, fsm=self.fsm)
        self.ticket_id = str(uuid4())

    def event(self, event_type, *, payload=None):
        if payload is None:
            payload = {
                "telegram_chat_id": 123,
                "ticket_id": self.ticket_id,
                "ticket_number": 1042,
            }
        return BotEvent(
            event_id=str(uuid4()),
            event_type=event_type,
            schema_version=1,
            occurred_at=datetime.now(UTC),
            company_id=str(uuid4()),
            correlation_id=str(uuid4()),
            payload=payload,
        )

    async def test_taken_sends_operator_notification(self):
        await self.handler(self.event("ticket.taken"))
        self.bot.send_message.assert_awaited_once_with(
            123, texts.OPERATOR_CONNECTED
        )
        self.fsm.get_context.assert_not_called()

    async def test_escalation_sends_notification(self):
        await self.handler(self.event("ticket.escalated"))
        self.bot.send_message.assert_awaited_once_with(123, texts.TICKET_ESCALATED)

    async def test_closed_requests_rating_and_sets_state(self):
        event = self.event("ticket.closed")
        event.payload["request_rating"] = True
        self.context.get_data.return_value = {"ticket_id": self.ticket_id}

        await self.handler(event)

        self.bot.send_message.assert_awaited_once()
        args, kwargs = self.bot.send_message.await_args
        self.assertEqual(args, (123, texts.TICKET_CLOSED_CSAT))
        self.assertIsNotNone(kwargs["reply_markup"])
        self.fsm.get_context.assert_called_once_with(
            bot=self.bot, chat_id=123, user_id=123
        )
        self.context.clear.assert_awaited_once()
        self.context.set_state.assert_awaited_once_with(BotState.CSAT_RATING)
        self.context.update_data.assert_awaited_once_with(
            pending_rating_ticket_id=self.ticket_id,
            pending_rating_ticket_number=1042,
        )

    async def test_closed_from_empty_fsm_restores_rating_state(self):
        event = self.event("ticket.closed")
        event.payload["request_rating"] = True
        await self.handler(event)
        self.context.set_state.assert_awaited_once_with(BotState.CSAT_RATING)

    async def test_closed_does_not_replace_newer_active_ticket(self):
        event = self.event("ticket.closed")
        event.payload["request_rating"] = True
        self.context.get_data.return_value = {"ticket_id": str(uuid4())}
        await self.handler(event)
        self.bot.send_message.assert_not_awaited()
        self.context.clear.assert_not_awaited()
        self.context.set_state.assert_not_awaited()

    async def test_closed_without_rating_returns_to_menu(self):
        event = self.event("ticket.closed")
        event.payload["request_rating"] = False
        self.context.get_data.return_value = {"ticket_id": self.ticket_id}
        await self.handler(event)
        self.bot.send_message.assert_awaited_once_with(
            123, "Ваше обращение завершено."
        )
        self.context.clear.assert_awaited_once()
        self.context.set_state.assert_awaited_once_with(BotState.MAIN_MENU)

    async def test_closed_without_rating_preserves_other_ticket(self):
        event = self.event("ticket.closed")
        event.payload["request_rating"] = False
        self.context.get_data.return_value = {"ticket_id": str(uuid4())}
        await self.handler(event)
        self.context.clear.assert_not_awaited()

    async def test_invalid_payload_causes_no_side_effects(self):
        event = self.event("ticket.taken")
        event.payload["telegram_chat_id"] = True
        with self.assertRaises(InvalidPayloadError):
            await self.handler(event)
        self.bot.send_message.assert_not_awaited()

    async def test_invalid_close_rating_causes_no_side_effects(self):
        event = self.event("ticket.closed")
        event.payload["request_rating"] = "true"
        with self.assertRaises(InvalidPayloadError):
            await self.handler(event)
        self.bot.send_message.assert_not_awaited()

    async def test_unimplemented_business_event_is_not_silently_acked(self):
        event = self.event("company.config_updated")
        with self.assertRaises(NotImplementedError):
            await self.handler(event)
        self.bot.send_message.assert_not_awaited()

    async def test_operator_message_is_forwarded_to_delivery(self):
        api = Mock()
        handler = BotEventHandler(bot=self.bot, fsm=self.fsm, api=api)
        event = self.event("message.operator")
        event.payload.update(
            message_id=str(uuid4()), content="Hello", attachments=[]
        )

        with patch(
            "bot.services.mq_handler.deliver_operator_message", new_callable=AsyncMock
        ) as deliver:
            await handler(event)

        deliver.assert_awaited_once_with(
            bot=self.bot, api=api, payload=event.payload, chat_id=123
        )
        self.fsm.get_context.assert_not_called()

    async def test_operator_message_without_api_is_not_silently_acked(self):
        event = self.event("message.operator")
        with self.assertRaises(RuntimeError):
            await self.handler(event)
        self.bot.send_message.assert_not_awaited()

    async def test_operator_message_validates_ticket_before_delivery(self):
        api = Mock()
        handler = BotEventHandler(bot=self.bot, fsm=self.fsm, api=api)
        event = self.event("message.operator")
        event.payload["ticket_number"] = "1042"
        with (
            patch(
                "bot.services.mq_handler.deliver_operator_message",
                new_callable=AsyncMock,
            ) as deliver,
            self.assertRaises(InvalidPayloadError),
        ):
            await handler(event)

        deliver.assert_not_awaited()

    async def test_send_failure_is_not_swallowed(self):
        event = self.event("ticket.closed")
        event.payload["request_rating"] = True
        self.bot.send_message.side_effect = RuntimeError("network failure")
        with self.assertRaises(RuntimeError):
            await self.handler(event)
        self.context.clear.assert_not_awaited()
        self.context.set_state.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
