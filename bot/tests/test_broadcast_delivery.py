import sys
import unittest
from contextlib import contextmanager
from types import ModuleType
from unittest.mock import AsyncMock, Mock, call
from uuid import uuid4

from bot.services.broadcast_delivery import (
    PAGE_SIZE,
    InvalidBroadcastPayloadError,
    send_broadcast,
    validate_broadcast_payload,
)


class FakeTelegramAPIError(Exception):
    pass


class FakeTelegramBadRequest(FakeTelegramAPIError):
    pass


class FakeTelegramForbiddenError(FakeTelegramAPIError):
    pass


class FakeTelegramNetworkError(FakeTelegramAPIError):
    pass


@contextmanager
def fake_telegram():
    module = ModuleType("aiogram.exceptions")
    module.TelegramBadRequest = FakeTelegramBadRequest
    module.TelegramForbiddenError = FakeTelegramForbiddenError
    with unittest.mock.patch.dict(sys.modules, {"aiogram.exceptions": module}):
        yield


class MemoryRedis:
    def __init__(self):
        self.kv = {}
        self.hashes = {}
        self.expirations = {}

    async def get(self, key):
        return self.kv.get(key)

    async def set(self, key, value, *, ex=None):
        self.kv[key] = value
        self.expirations[key] = ex
        return True

    async def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    async def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = value
        return 1

    async def hvals(self, key):
        return list(self.hashes.get(key, {}).values())

    async def expire(self, key, ttl):
        self.expirations[key] = ttl
        return True


class BroadcastTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Mock()
        self.bot.send_message = AsyncMock()
        self.api = Mock()
        self.api.get_broadcast_recipients = AsyncMock()
        self.api.report_broadcast_progress = AsyncMock()
        self.redis = MemoryRedis()
        self.company_id = str(uuid4())
        self.campaign_id = str(uuid4())
        self.payload = {
            "campaign_id": self.campaign_id,
            "message_text": "System maintenance",
            "total_recipients": 2,
        }
        self.a = str(uuid4())
        self.b = str(uuid4())
        self.c = str(uuid4())
        self.api.get_broadcast_recipients.return_value = {
            "items": [self.item(self.a, 101), self.item(self.b, 102)],
            "next_cursor": None,
        }

    @staticmethod
    def item(client_id, chat_id):
        return {"client_id": client_id, "telegram_chat_id": chat_id}

    async def deliver(self):
        with fake_telegram():
            await send_broadcast(
                bot=self.bot,
                api=self.api,
                redis=self.redis,
                company_id=self.company_id,
                payload=self.payload,
                delay_seconds=0,
            )

    def ledger_key(self):
        return f"bot:broadcast:{self.company_id}:{self.campaign_id}:recipients"

    async def test_sends_and_reports_cumulative_final_result(self):
        await self.deliver()
        self.bot.send_message.assert_has_awaits(
            [call(101, "System maintenance", parse_mode=None, entities=[]),
             call(102, "System maintenance", parse_mode=None, entities=[])]
        )
        self.api.get_broadcast_recipients.assert_awaited_once_with(
            self.campaign_id, cursor=None, limit=PAGE_SIZE
        )
        self.api.report_broadcast_progress.assert_awaited_once_with(
            self.campaign_id, sent=2, failed=0, finished=True
        )
        self.assertEqual(self.redis.hashes[self.ledger_key()], {self.a: "sent", self.b: "sent"})

    async def test_two_pages_report_cumulative_not_deltas(self):
        self.payload["total_recipients"] = 3
        self.api.get_broadcast_recipients.side_effect = [
            {"items": [self.item(self.a, 101), self.item(self.b, 102)], "next_cursor": "page2"},
            {"items": [self.item(self.c, 103)], "next_cursor": None},
        ]
        await self.deliver()
        self.api.report_broadcast_progress.assert_has_awaits(
            [
                call(self.campaign_id, sent=2, failed=0, finished=False),
                call(self.campaign_id, sent=3, failed=0, finished=True),
            ]
        )
        self.assertEqual(self.bot.send_message.await_count, 3)

    async def test_empty_campaign_completes(self):
        self.payload["total_recipients"] = 0
        self.api.get_broadcast_recipients.return_value = {"items": [], "next_cursor": None}
        await self.deliver()
        self.bot.send_message.assert_not_awaited()
        self.api.report_broadcast_progress.assert_awaited_once_with(
            self.campaign_id, sent=0, failed=0, finished=True
        )

    async def test_forbidden_and_bad_request_are_counted_as_failed(self):
        self.bot.send_message.side_effect = [
            FakeTelegramForbiddenError("blocked"),
            FakeTelegramBadRequest("chat not found"),
        ]
        await self.deliver()
        self.assertEqual(self.redis.hashes[self.ledger_key()], {self.a: "failed", self.b: "failed"})
        self.api.report_broadcast_progress.assert_awaited_once_with(
            self.campaign_id, sent=0, failed=2, finished=True
        )

    async def test_network_failure_retries_without_resending_completed_clients(self):
        self.bot.send_message.side_effect = [None, FakeTelegramNetworkError("timeout")]
        with self.assertRaises(FakeTelegramNetworkError):
            await self.deliver()
        self.api.report_broadcast_progress.assert_not_awaited()
        self.assertEqual(self.redis.hashes[self.ledger_key()], {self.a: "sent"})
        self.bot.send_message.side_effect = None
        await self.deliver()
        self.assertEqual(self.bot.send_message.await_count, 3)
        self.api.report_broadcast_progress.assert_awaited_once_with(
            self.campaign_id, sent=2, failed=0, finished=True
        )

    async def test_api_report_failure_retries_without_resending(self):
        self.api.report_broadcast_progress.side_effect = [RuntimeError("API unavailable"), None]
        with self.assertRaises(RuntimeError):
            await self.deliver()
        await self.deliver()
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(self.api.report_broadcast_progress.await_count, 2)

    async def test_duplicate_event_after_completion_is_ignored(self):
        await self.deliver()
        self.bot.send_message.reset_mock()
        self.api.get_broadcast_recipients.reset_mock()
        self.api.report_broadcast_progress.reset_mock()
        await self.deliver()
        self.bot.send_message.assert_not_awaited()
        self.api.get_broadcast_recipients.assert_not_awaited()
        self.api.report_broadcast_progress.assert_not_awaited()

    async def test_duplicate_recipient_across_pages_only_sends_once(self):
        self.api.get_broadcast_recipients.side_effect = [
            {"items": [self.item(self.a, 101)], "next_cursor": "next"},
            {"items": [self.item(self.a, 101), self.item(self.b, 102)], "next_cursor": None},
        ]
        await self.deliver()
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.api.report_broadcast_progress.assert_has_awaits(
            [
                call(self.campaign_id, sent=1, failed=0, finished=False),
                call(self.campaign_id, sent=2, failed=0, finished=True),
            ]
        )

    async def test_large_text_is_split_for_telegram(self):
        self.payload["message_text"] = "a" * 4100
        self.payload["total_recipients"] = 1
        self.api.get_broadcast_recipients.return_value = {
            "items": [self.item(self.a, 101)], "next_cursor": None,
        }
        await self.deliver()
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(len(self.bot.send_message.await_args_list[0].args[1]), 4096)
        self.api.report_broadcast_progress.assert_awaited_once_with(
            self.campaign_id, sent=1, failed=0, finished=True
        )

    async def test_invalid_payload_prevents_api_calls(self):
        for field, value in (("campaign_id", "bad"), ("message_text", ""),
                             ("total_recipients", True), ("total_recipients", -1)):
            with self.subTest(field=field, value=value):
                bad = dict(self.payload)
                bad[field] = value
                with self.assertRaises(InvalidBroadcastPayloadError):
                    validate_broadcast_payload(bad)
        self.api.get_broadcast_recipients.assert_not_awaited()

    async def test_invalid_recipient_prevents_sending_page(self):
        self.api.get_broadcast_recipients.return_value = {
            "items": [self.item(self.a, 101), self.item(self.b, True)],
            "next_cursor": None,
        }
        with self.assertRaises(InvalidBroadcastPayloadError):
            await self.deliver()
        self.bot.send_message.assert_not_awaited()

    async def test_invalid_page_prevents_sending(self):
        self.api.get_broadcast_recipients.return_value = {"items": "not a list"}
        with self.assertRaises(InvalidBroadcastPayloadError):
            await self.deliver()
        self.bot.send_message.assert_not_awaited()

    async def test_repeated_cursor_prevents_unbounded_pagination(self):
        self.api.get_broadcast_recipients.side_effect = [
            {"items": [], "next_cursor": "page2"},
            {"items": [], "next_cursor": "page2"},
        ]
        with self.assertRaises(InvalidBroadcastPayloadError):
            await self.deliver()
        self.assertEqual(self.api.get_broadcast_recipients.await_count, 2)

    async def test_api_recipient_failure_propagates(self):
        self.api.get_broadcast_recipients.side_effect = RuntimeError("API unavailable")
        with self.assertRaises(RuntimeError):
            await self.deliver()
        self.bot.send_message.assert_not_awaited()
        self.api.report_broadcast_progress.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
