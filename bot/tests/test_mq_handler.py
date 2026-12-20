import unittest
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from bot import texts
from bot.services.mq_events import BotEvent
from bot.services.mq_handler import BotEventHandler, InvalidPayloadError
from bot.services.system_events import InvalidSystemEventPayloadError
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
        self.bot.send_message.assert_not_awaited()

    async def test_close_after_miniapp_rating_does_not_restore_rating(self):
        event = self.event("ticket.closed")
        event.payload["request_rating"] = True
        self.context.get_data.return_value = {"ticket_id": self.ticket_id}
        api = Mock()
        api.get_client_context = AsyncMock(return_value={"active_ticket": None, "pending_rating": None})
        handler = BotEventHandler(bot=self.bot, fsm=self.fsm, api=api)
        await handler(event)
        self.bot.send_message.assert_awaited_once_with(123, "Ваше обращение завершено.")
        self.context.set_state.assert_awaited_once_with(BotState.MAIN_MENU)

    async def test_delayed_close_does_not_destroy_reopened_dialog(self):
        event = self.event("ticket.closed")
        event.payload["request_rating"] = True
        api = Mock()
        api.get_client_context = AsyncMock(return_value={
            "active_ticket": {"ticket_id": self.ticket_id, "ticket_number": 1042}, "pending_rating": None,
        })
        handler = BotEventHandler(bot=self.bot, fsm=self.fsm, api=api)
        await handler(event)
        self.bot.send_message.assert_not_awaited()
        self.context.set_state.assert_awaited_once_with(BotState.ACTIVE_DIALOG)

    async def test_miniapp_notification_uses_ticket_uuid(self):
        from bot.services.miniapp import MiniApp

        event = self.event("ticket.taken")
        app = MiniApp("https://example.test", event.company_id)
        handler = BotEventHandler(bot=self.bot, fsm=self.fsm, miniapp=app)
        await handler(event)
        self.assertEqual(self.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[-1][0].web_app.url,
                         app.url(self.ticket_id))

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

    async def test_operator_event_delegates_to_delivery_module(self):
        event = self.event("message.operator")
        event.payload.update({"message_id": str(uuid4()), "content": "Hi", "attachments": []})
        api = Mock()
        redis = Mock()
        handler = BotEventHandler(bot=self.bot, fsm=self.fsm, api=api, redis=redis)
        with patch(
            "bot.services.mq_handler.deliver_operator_message", new_callable=AsyncMock
        ) as deliver:
            await handler(event)
        deliver.assert_awaited_once_with(
            bot=self.bot,
            api=api,
            payload=event.payload,
            event_id=event.event_id,
            chat_id=123,
            redis=redis,
            company_id=event.company_id,
        )

    async def test_operator_event_requires_api(self):
        event = self.event("message.operator")
        handler = BotEventHandler(bot=self.bot, fsm=self.fsm, redis=Mock())
        with self.assertRaises(RuntimeError):
            await handler(event)

    async def test_operator_event_requires_redis(self):
        event = self.event("message.operator")
        handler = BotEventHandler(bot=self.bot, fsm=self.fsm, api=Mock())
        with self.assertRaises(RuntimeError):
            await handler(event)

    async def test_waiting_client_status_sends_notification(self):
        event = self.event("ticket.status_changed")
        event.payload.update(
            old_status="in_progress",
            new_status="waiting_client",
            trigger_type="operator_wait_client",
        )
        await self.handler(event)
        self.bot.send_message.assert_awaited_once_with(
            123, texts.TICKET_WAITING_CLIENT.format(ticket_number=1042)
        )
        self.fsm.get_context.assert_not_called()

    async def test_client_message_status_is_silent(self):
        event = self.event("ticket.status_changed")
        event.payload.update(
            old_status="waiting_client",
            new_status="in_progress",
            trigger_type="client_message",
        )
        await self.handler(event)
        self.bot.send_message.assert_not_awaited()

    async def test_invalid_status_does_not_send(self):
        event = self.event("ticket.status_changed")
        event.payload.update(
            old_status="new",
            new_status="closed",
            trigger_type="operator_wait_client",
        )
        with self.assertRaises(InvalidSystemEventPayloadError):
            await self.handler(event)
        self.bot.send_message.assert_not_awaited()

    async def test_config_updated_calls_api_refresh(self):
        api = Mock()
        api.get_config = AsyncMock()
        api.get_faq = AsyncMock()
        handler = BotEventHandler(bot=self.bot, fsm=self.fsm, api=api)
        await handler(self.event("company.config_updated", payload={"changed": ["faq"]}))
        api.get_config.assert_awaited_once_with(refresh=True)
        api.get_faq.assert_awaited_once_with(refresh=True)
        self.bot.send_message.assert_not_awaited()

    async def test_config_updated_needs_api(self):
        with self.assertRaises(RuntimeError):
            await self.handler(self.event("company.config_updated"))

    async def test_bot_replaced_sets_flag_without_closing_session(self):
        event = self.event("company.bot_replaced", payload={
            "replaced_at": "2026-11-19T12:00:00Z"
        })
        self.assertFalse(self.handler.replacement_requested)
        await self.handler(event)
        self.assertTrue(self.handler.replacement_requested)
        self.bot.send_message.assert_not_awaited()
        self.fsm.get_context.assert_not_called()

    async def test_bot_replaced_invalid_timestamp_leaves_flag_clear(self):
        with self.assertRaises(InvalidSystemEventPayloadError):
            await self.handler(self.event("company.bot_replaced", payload={"replaced_at": False}))
        self.assertFalse(self.handler.replacement_requested)

    async def test_broadcast_event_requires_api_and_redis(self):
        event = self.event(
            "broadcast.requested",
            payload={
                "campaign_id": str(uuid4()),
                "message_text": "Hello",
                "total_recipients": 2,
            },
        )
        with self.assertRaises(RuntimeError):
            await self.handler(event)
        handler_without_redis = BotEventHandler(bot=self.bot, fsm=self.fsm, api=Mock())
        with self.assertRaises(RuntimeError):
            await handler_without_redis(event)
        self.bot.send_message.assert_not_awaited()

    async def test_broadcast_event_delegates_to_delivery_module(self):
        event = self.event(
            "broadcast.requested",
            payload={
                "campaign_id": str(uuid4()),
                "message_text": "Hello",
                "total_recipients": 2,
            },
        )
        api = Mock()
        redis = Mock()
        handler = BotEventHandler(bot=self.bot, fsm=self.fsm, api=api, redis=redis)
        with patch(
            "bot.services.mq_handler.send_broadcast", new_callable=AsyncMock
        ) as send:
            await handler(event)
        send.assert_awaited_once_with(
            bot=self.bot,
            api=api,
            redis=redis,
            company_id=event.company_id,
            payload=event.payload,
            event_id=event.event_id,
        )
        self.fsm.get_context.assert_not_called()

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
