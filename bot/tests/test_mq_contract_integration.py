import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch
from uuid import uuid4

import httpx

from bot import texts
from bot.services.api_client import HttpApiClient
from bot.services.mq_consumer import EventConsumer
from bot.services.mq_events import parse_event
from bot.services.mq_handler import BotEventHandler
from bot.states import BotState

CONTRACTS = Path(__file__).resolve().parents[2] / "backend" / "contracts" / "testdata"
COMPANY_ID = "20000000-0000-4000-8000-000000000001"
CHAT_ID = 123456789
TICKET_ID = "40000000-0000-4000-8000-000000000001"
MESSAGE_ID = "50000000-0000-4000-8000-000000000001"
CAMPAIGN_ID = "70000000-0000-4000-8000-000000000001"

FIXTURES = {
    "bot_ticket_taken.json": "ticket.taken",
    "bot_message_operator.json": "message.operator",
    "bot_ticket_escalated.json": "ticket.escalated",
    "bot_ticket_closed.json": "ticket.closed",
    "bot_ticket_status_changed.json": "ticket.status_changed",
    "bot_broadcast_requested.json": "broadcast.requested",
    "bot_company_config_updated.json": "company.config_updated",
    "bot_company_bot_replaced.json": "company.bot_replaced",
}


class MemoryRedis:

    def __init__(self):
        self.kv = {}
        self.hashes = {}

    async def set(self, key, value, *, nx=False, ex=None):
        if nx and key in self.kv:
            return None
        self.kv[key] = value
        return True

    async def get(self, key):
        return self.kv.get(key)

    async def eval(self, script, number_of_keys, key, lease, *args):
        if number_of_keys != 1 or self.kv.get(key) != lease:
            return 0
        if args:  # _MARK_DONE
            self.kv[key] = "done"
        else:  # _RELEASE
            del self.kv[key]
        return 1

    async def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    async def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = value
        return 1

    async def hvals(self, key):
        return list(self.hashes.get(key, {}).values())

    async def expire(self, key, seconds):
        return True


class FakeMessage:
    def __init__(self, body):
        self.body = body
        self.headers = {}
        self.message_id = str(uuid4())
        self.ack = AsyncMock()
        self.reject = AsyncMock()


class ContractIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Mock()
        self.bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=101))
        self.bot.send_document = AsyncMock(return_value=SimpleNamespace(message_id=102))
        self.bot.send_photo = AsyncMock(return_value=SimpleNamespace(message_id=103))

        self.context = Mock()
        self.context.get_data = AsyncMock(return_value={})
        self.context.clear = AsyncMock()
        self.context.set_state = AsyncMock()
        self.context.update_data = AsyncMock()
        self.fsm = Mock()
        self.fsm.get_context.return_value = self.context

        self.api = Mock()
        self.api.get_config = AsyncMock(return_value={})
        self.api.get_faq = AsyncMock(return_value=[])
        self.api.get_client_context = AsyncMock(return_value={"active_ticket": None, "pending_rating": {"ticket_id": TICKET_ID, "ticket_number": 1042}})
        self.api.download_attachment = AsyncMock(
            return_value=(b"example PDF", "instruction.pdf", "application/pdf")
        )
        self.api.report_delivery = AsyncMock()
        self.api.get_broadcast_recipients = AsyncMock()
        self.api.report_broadcast_progress = AsyncMock()

        self.redis = MemoryRedis()
        self.channel = Mock()
        self.handler = BotEventHandler(
            bot=self.bot, fsm=self.fsm, api=self.api, redis=self.redis,
        )
        self.consumer = EventConsumer(
            company_id=COMPANY_ID,
            queue_name=f"bot.{COMPANY_ID}.events",
            redis=self.redis,
            handler=self.handler,
        )

    async def test_post_mvp_formatted_event_examples(self):
        examples = json.loads((Path(__file__).parent / "fixtures" / "post_mvp_formatted_events.json").read_text(encoding="utf-8"))
        operator = FakeMessage(json.dumps(examples["BotMessageOperator"]).encode())
        self.assertEqual(await self.consumer.process(self.channel, operator), "message.operator")
        operator.ack.assert_awaited_once()
        expected = [{"type": "bold", "offset": 3, "length": 6}]
        self.assertEqual(self.bot.send_document.await_args.kwargs["caption"], "👋 Привет")
        self.assertEqual(self.bot.send_document.await_args.kwargs["caption_entities"], expected)
        self.api.get_broadcast_recipients.return_value = {"items": [
            {"client_id": str(uuid4()), "telegram_chat_id": CHAT_ID}
        ], "next_cursor": None}
        broadcast = examples["BotBroadcastRequested"]
        broadcast["payload"]["total_recipients"] = 1
        message = FakeMessage(json.dumps(broadcast).encode())
        with patch("bot.services.broadcast_delivery.asyncio.sleep", new_callable=AsyncMock):
            self.assertEqual(await self.consumer.process(self.channel, message), "broadcast.requested")
        message.ack.assert_awaited_once()
        self.bot.send_message.assert_awaited_once_with(CHAT_ID, "👋 Привет", parse_mode=None, entities=expected)

    @staticmethod
    def fixture(name):
        return (CONTRACTS / name).read_bytes()

    async def process_fixture(self, name):
        message = FakeMessage(self.fixture(name))
        result = await self.consumer.process(self.channel, message)
        return message, result

    async def test_delivery_report_failure_does_not_duplicate_message(self):
        self.api.report_delivery.side_effect = [RuntimeError("API unavailable"), None]

        first, _ = await self.process_fixture("bot_message_operator.json")
        first.reject.assert_awaited_once_with(requeue=False)
        first.ack.assert_not_awaited()

        second, result = await self.process_fixture("bot_message_operator.json")
        self.assertEqual(result, "message.operator")
        second.ack.assert_awaited_once()
        second.reject.assert_not_awaited()
        self.bot.send_document.assert_awaited_once()
        self.api.download_attachment.assert_awaited_once()
        self.assertEqual(self.api.report_delivery.await_args_list, [
            call(MESSAGE_ID, True, telegram_message_id=102),
            call(MESSAGE_ID, True, telegram_message_id=102),
        ])

    async def test_failed_delivery_report_is_retried_without_repeating_download(self):
        from bot.services.api_client import ApiError

        self.api.download_attachment.side_effect = ApiError("missing attachment")
        self.api.report_delivery.side_effect = [RuntimeError("API unavailable"), None]
        first, _ = await self.process_fixture("bot_message_operator.json")
        first.reject.assert_awaited_once_with(requeue=False)
        first.ack.assert_not_awaited()

        second, result = await self.process_fixture("bot_message_operator.json")
        self.assertEqual(result, "message.operator")
        second.ack.assert_awaited_once()
        self.api.download_attachment.assert_awaited_once()
        self.bot.send_document.assert_not_awaited()
        expected = call(MESSAGE_ID, False, error_code="FILE_DOWNLOAD_FAILED", error="File download failed")
        self.assertEqual(self.api.report_delivery.await_args_list, [expected, expected])

    async def test_transient_operator_send_failure_still_retries_delivery(self):
        self.bot.send_document.side_effect = [RuntimeError("network outage"), SimpleNamespace(message_id=102)]
        first, _ = await self.process_fixture("bot_message_operator.json")
        first.reject.assert_awaited_once_with(requeue=False)
        self.api.report_delivery.assert_not_awaited()
        self.assertNotIn(f"bot:delivery:{COMPANY_ID}:{MESSAGE_ID}", self.redis.kv)

        second, result = await self.process_fixture("bot_message_operator.json")
        self.assertEqual(result, "message.operator")
        second.ack.assert_awaited_once()
        self.assertEqual(self.bot.send_document.await_count, 2)
        self.api.report_delivery.assert_awaited_once_with(MESSAGE_ID, True, telegram_message_id=102)

    async def test_all_backend_bot_event_fixtures_parse(self):
        for name, event_type in FIXTURES.items():
            with self.subTest(fixture=name):
                event = parse_event(self.fixture(name))
                self.assertEqual(event.company_id, COMPANY_ID)
                self.assertEqual(event.schema_version, 1)
                self.assertEqual(event.event_type, event_type)

    async def test_ticket_taken_fixture_reaches_telegram_and_acks(self):
        message, result = await self.process_fixture("bot_ticket_taken.json")
        self.assertEqual(result, "ticket.taken")
        message.ack.assert_awaited_once()
        message.reject.assert_not_awaited()
        self.bot.send_message.assert_awaited_once_with(CHAT_ID, texts.OPERATOR_CONNECTED)

    async def test_escalation_fixture_reaches_telegram(self):
        message, result = await self.process_fixture("bot_ticket_escalated.json")
        self.assertEqual(result, "ticket.escalated")
        message.ack.assert_awaited_once()
        self.bot.send_message.assert_awaited_once_with(CHAT_ID, texts.TICKET_ESCALATED)

    async def test_status_change_fixture_reaches_telegram(self):
        message, result = await self.process_fixture("bot_ticket_status_changed.json")
        self.assertEqual(result, "ticket.status_changed")
        message.ack.assert_awaited_once()
        self.bot.send_message.assert_awaited_once_with(
            CHAT_ID, texts.TICKET_WAITING_CLIENT.format(ticket_number=1042)
        )

    async def test_l2_return_and_reassignment_are_distinct_events(self):
        data = json.loads(self.fixture("bot_ticket_status_changed.json"))
        data["payload"].update(old_status="in_progress", new_status="in_progress", trigger_type="system_reassign")
        for _ in range(2):
            message = FakeMessage(json.dumps(data).encode())
            self.assertEqual(await self.consumer.process(self.channel, message), "ticket.status_changed")
            message.ack.assert_awaited_once()
        taken = json.loads(self.fixture("bot_ticket_taken.json"))
        taken["payload"]["escalation_level"] = "l2"
        for _ in range(2):
            taken["event_id"] = str(uuid4())
            message = FakeMessage(json.dumps(taken).encode())
            self.assertEqual(await self.consumer.process(self.channel, message), "ticket.taken")
            message.ack.assert_awaited_once()
        self.assertEqual(self.bot.send_message.await_args_list, [
            call(CHAT_ID, texts.TICKET_RETURNED_TO_QUEUE.format(ticket_number=1042)),
            call(CHAT_ID, texts.OPERATOR_CONNECTED),
            call(CHAT_ID, texts.OPERATOR_CONNECTED),
        ])

    async def test_ticket_closed_fixture_enters_rating_state(self):
        self.context.get_data.return_value = {"ticket_id": TICKET_ID}
        message, result = await self.process_fixture("bot_ticket_closed.json")
        self.assertEqual(result, "ticket.closed")
        message.ack.assert_awaited_once()
        self.bot.send_message.assert_awaited_once()
        self.context.clear.assert_awaited_once()
        self.context.set_state.assert_awaited_once_with(BotState.CSAT_RATING)
        self.context.update_data.assert_any_await(
            pending_rating_ticket_id=TICKET_ID,
            pending_rating_ticket_number=1042,
        )
        self.context.update_data.assert_any_await(rating_prompt={"message_id": 101, "ticket_id": TICKET_ID})

    async def test_repeated_delivery_same_event_id_has_no_extra_effect(self):
        first, _ = await self.process_fixture("bot_ticket_taken.json")
        second, _ = await self.process_fixture("bot_ticket_taken.json")
        first.ack.assert_awaited_once()
        second.ack.assert_awaited_once()
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(
            self.redis.kv[f"bot:event:{COMPANY_ID}:10000000-0000-4000-8000-000000000001"],
            "done",
        )

    async def test_operator_attachment_fixture_delivers_filename_and_report(self):
        message, result = await self.process_fixture("bot_message_operator.json")
        self.assertEqual(result, "message.operator")
        message.ack.assert_awaited_once()
        self.bot.send_document.assert_awaited_once()
        args, kwargs = self.bot.send_document.await_args
        self.assertEqual(args[0], CHAT_ID)
        self.assertEqual(args[1].filename, "instruction.pdf")
        self.assertEqual(kwargs["caption"], "Здравствуйте! Подскажите, на каком шаге возникает ошибка?")
        self.api.report_delivery.assert_awaited_once_with(
            MESSAGE_ID, True, telegram_message_id=102,
        )

    async def test_config_fixture_refreshes_api_and_acks(self):
        message, result = await self.process_fixture("bot_company_config_updated.json")
        self.assertEqual(result, "company.config_updated")
        message.ack.assert_awaited_once()
        self.api.get_config.assert_awaited_once_with(refresh=True)
        self.api.get_faq.assert_awaited_once_with(refresh=True)
        self.bot.send_message.assert_not_awaited()

    async def test_bot_replaced_fixture_sets_flag_only_after_handler(self):
        self.assertFalse(self.handler.replacement_requested)
        message, result = await self.process_fixture("bot_company_bot_replaced.json")
        self.assertEqual(result, "company.bot_replaced")
        message.ack.assert_awaited_once()
        self.assertTrue(self.handler.replacement_requested)
        self.bot.send_message.assert_not_awaited()

    async def test_broadcast_fixture_sends_500_and_reports_completion(self):
        recipients = [
            {"client_id": str(uuid4()), "telegram_chat_id": 10_000 + i}
            for i in range(500)
        ]
        self.api.get_broadcast_recipients.return_value = {
            "items": recipients, "next_cursor": None,
        }
        with patch("bot.services.broadcast_delivery.asyncio.sleep", new_callable=AsyncMock):
            message, result = await self.process_fixture("bot_broadcast_requested.json")
        self.assertEqual(result, "broadcast.requested")
        message.ack.assert_awaited_once()
        self.assertEqual(self.bot.send_message.await_count, 500)
        self.assertEqual(
            self.bot.send_message.await_args_list[0],
            call(10_000, "Завтра сервис будет недоступен с 02:00 до 04:00", parse_mode=None, entities=[]),
        )
        self.api.report_broadcast_progress.assert_awaited_once_with(
            CAMPAIGN_ID, sent=500, failed=0, finished=True,
        )
        again, _ = await self.process_fixture("bot_broadcast_requested.json")
        again.ack.assert_awaited_once()
        self.assertEqual(self.bot.send_message.await_count, 500)

    async def test_transient_telegram_failure_requeues_and_redelivery_recovers(self):
        self.bot.send_message.side_effect = RuntimeError("network outage")
        first, result = await self.process_fixture("bot_ticket_taken.json")
        self.assertIsNone(result)
        first.ack.assert_not_awaited()
        first.reject.assert_awaited_once_with(requeue=False)
        self.bot.send_message.side_effect = None
        second, result = await self.process_fixture("bot_ticket_taken.json")
        self.assertEqual(result, "ticket.taken")
        second.ack.assert_awaited_once()
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_invalid_contract_version_goes_to_dlq_without_delivery(self):
        data = json.loads(self.fixture("bot_ticket_taken.json"))
        data["schema_version"] = 2
        message = FakeMessage(json.dumps(data).encode())
        with patch("bot.services.mq_consumer._to_dlq", new_callable=AsyncMock) as dlq:
            await self.consumer.process(self.channel, message)
        dlq.assert_awaited_once_with(
            self.channel, message, f"bot.{COMPANY_ID}.events", "invalid_envelope"
        )
        self.bot.send_message.assert_not_awaited()

    async def test_wrong_company_goes_to_dlq_without_delivery(self):
        data = json.loads(self.fixture("bot_ticket_taken.json"))
        data["company_id"] = str(uuid4())
        message = FakeMessage(json.dumps(data).encode())
        with patch("bot.services.mq_consumer._to_dlq", new_callable=AsyncMock) as dlq:
            await self.consumer.process(self.channel, message)
        dlq.assert_awaited_once_with(
            self.channel, message, f"bot.{COMPANY_ID}.events", "wrong_company"
        )
        self.bot.send_message.assert_not_awaited()

    async def test_real_http_attachment_client_through_mq_handler(self):
        await self.check_http_filename('attachment; filename="instruction.pdf"', "instruction.pdf")

    async def test_unicode_word_filename_through_mq_handler(self):
        await self.check_http_filename(
            "attachment; filename*=utf-8''%D0%9E%D1%82%D1%87%D1%91%D1%82%20%E2%84%967.docx",
            "Отчёт №7.docx",
        )

    async def check_http_filename(self, disposition, expected_name):
        requests = []

        def respond(request):
            requests.append(request)
            if request.url.path.endswith("/file"):
                return httpx.Response(
                    200, content=b"%PDF-1.7 data",
                    headers={
                        "Content-Disposition": disposition,
                        "Content-Type": "application/pdf",
                    },
                )
            if request.url.path.endswith("/delivery"):
                return httpx.Response(204)
            raise AssertionError(f"Unexpected API endpoint: {request.url.path}")

        client = HttpApiClient(
            "https://api.example.test", COMPANY_ID, "test-service-token",
            transport=httpx.MockTransport(respond),
        )
        handler = BotEventHandler(
            bot=self.bot, fsm=self.fsm, api=client, redis=self.redis,
        )
        consumer = EventConsumer(
            company_id=COMPANY_ID,
            queue_name=f"bot.{COMPANY_ID}.events",
            redis=self.redis,
            handler=handler,
        )
        message = FakeMessage(self.fixture("bot_message_operator.json"))
        try:
            await consumer.process(self.channel, message)
        finally:
            await client.aclose()
        message.ack.assert_awaited_once()
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0].method, "GET")
        self.assertEqual(requests[1].method, "POST")
        self.assertEqual(requests[0].headers["authorization"], "Bearer test-service-token")
        self.assertEqual(self.bot.send_document.await_args.args[1].filename, expected_name)
        self.assertEqual(json.loads(requests[1].content), {
            "delivered": True,
            "telegram_message_id": 102,
            "error_code": None,
            "error": None,
        })


if __name__ == "__main__":
    unittest.main()
