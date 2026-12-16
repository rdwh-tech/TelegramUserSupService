import asyncio
import json
import sys
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from bot.services.mq_consumer import (
    MAX_ATTEMPTS,
    EventConsumer,
    declare_topology,
    failed_attempts,
    start_mq_consumer,
)


class FakeRedis:
    def __init__(self):
        self.data = {}

    async def set(self, key, value, *, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    async def get(self, key):
        return self.data.get(key)

    async def eval(self, script, number_of_keys, key, lease, *args):
        assert number_of_keys == 1
        if self.data.get(key) != lease:
            return 0
        if args:
            self.data[key] = "done"
        else:
            del self.data[key]
        return 1

class FakeMessage:
    def __init__(self, body, *, headers=None):
        self.body = body
        self.headers = headers or {}
        self.message_id = str(uuid4())
        self.acked = 0
        self.rejections = []

    async def ack(self):
        self.acked += 1

    async def reject(self, *, requeue):
        self.rejections.append(requeue)

class FakeQueue:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments
        self.bindings = []

    async def bind(self, exchange, *, routing_key):
        self.bindings.append((exchange.name, routing_key))

class FakeChannel:
    def __init__(self):
        self.queues = {}
        self.exchanges = []
        self.default_exchange = SimpleNamespace(publish=AsyncMock())

    async def declare_exchange(self, name, kind, durable):
        self.exchanges.append((name, kind, durable))
        return SimpleNamespace(name=name)

    async def declare_queue(self, name, *, durable, arguments=None):
        queue = FakeQueue(name, arguments)
        self.queues[name] = (queue, durable)
        return queue

@contextmanager
def fake_aio_pika():
    class OutgoingMessage:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    fake = SimpleNamespace(
        Message=OutgoingMessage,
        ExchangeType=SimpleNamespace(TOPIC="topic", DIRECT="direct"),
        DeliveryMode=SimpleNamespace(PERSISTENT=2),
    )
    with patch.dict(sys.modules, {"aio_pika": fake}):
        yield fake

class ConsumerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.company_id = str(uuid4())
        self.event_id = str(uuid4())
        self.event = {
            "event_id": self.event_id,
            "event_type": "ticket.taken",
            "schema_version": 1,
            "occurred_at": "2026-11-19T10:15:30Z",
            "company_id": self.company_id,
            "correlation_id": str(uuid4()),
            "payload": {"telegram_chat_id": 123},
        }
        self.redis = FakeRedis()
        self.handler = AsyncMock()
        self.queue_name = f"bot.{self.company_id}.events"
        self.consumer = EventConsumer(
            company_id=self.company_id,
            queue_name=self.queue_name,
            redis=self.redis,
            handler=self.handler,
        )
        self.channel = FakeChannel()

    def message(self, *, headers=None):
        return FakeMessage(json.dumps(self.event).encode(), headers=headers)

    def cache_key(self):
        return f"bot:event:{self.company_id}:{self.event_id}"

    async def test_success_ack_and_dedup(self):
        first = self.message()
        await self.consumer.process(self.channel, first)
        self.handler.assert_awaited_once()
        self.assertEqual(first.acked, 1)
        self.assertEqual(self.redis.data[self.cache_key()], "done")
        again = self.message()
        await self.consumer.process(self.channel, again)
        self.assertEqual(again.acked, 1)
        self.handler.assert_awaited_once()

    async def test_handler_failure_retries_without_acking(self):
        self.handler.side_effect = RuntimeError("temporary failure")
        msg = self.message()
        await self.consumer.process(self.channel, msg)
        self.assertEqual(msg.rejections, [False])
        self.assertEqual(msg.acked, 0)
        self.assertNotIn(self.cache_key(), self.redis.data)

    async def test_fifth_failed_attempt_goes_to_dlq(self):
        self.handler.side_effect = RuntimeError("still failing")
        msg = self.message(headers={"x-death": [
            {"queue": self.queue_name, "reason": "rejected", "count": MAX_ATTEMPTS - 1}
        ]})
        with fake_aio_pika():
            await self.consumer.process(self.channel, msg)
        self.assertEqual(msg.acked, 1)
        self.assertEqual(msg.rejections, [])
        self.channel.default_exchange.publish.assert_awaited_once()
        args, kwargs = self.channel.default_exchange.publish.await_args
        self.assertEqual(kwargs["routing_key"], self.queue_name + ".dlq")
        self.assertEqual(args[0].headers["failure_reason"], "max_attempts")

    async def test_invalid_json_direct_to_dlq(self):
        msg = FakeMessage(b"not-json")
        with fake_aio_pika():
            await self.consumer.process(self.channel, msg)
        self.assertEqual(msg.acked, 1)
        self.handler.assert_not_awaited()
        self.assertEqual(
            self.channel.default_exchange.publish.await_args.args[0].headers["failure_reason"],
            "invalid_envelope",
        )

    async def test_unsupported_version_direct_to_dlq(self):
        self.event["schema_version"] = 2
        with fake_aio_pika():
            msg = self.message()
            await self.consumer.process(self.channel, msg)
        self.assertEqual(msg.acked, 1)
        self.handler.assert_not_awaited()

    async def test_foreign_company_direct_to_dlq(self):
        self.event["company_id"] = str(uuid4())
        with fake_aio_pika():
            msg = self.message()
            await self.consumer.process(self.channel, msg)
        self.assertEqual(msg.acked, 1)
        self.handler.assert_not_awaited()
        self.assertEqual(
            self.channel.default_exchange.publish.await_args.args[0].headers["failure_reason"],
            "wrong_company",
        )

    async def test_unknown_type_ignored_and_acked(self):
        self.event["event_type"] = "future.new_kind"
        msg = self.message()
        await self.consumer.process(self.channel, msg)
        self.assertEqual(msg.acked, 1)
        self.handler.assert_not_awaited()
        self.assertEqual(self.redis.data, {})

    async def test_in_progress_event_is_requeued(self):
        self.redis.data[self.cache_key()] = "processing:another-worker"
        msg = self.message()
        await self.consumer.process(self.channel, msg)
        self.assertEqual(msg.rejections, [True])
        self.handler.assert_not_awaited()

    async def test_redis_failure_does_not_ack(self):
        self.redis.set = AsyncMock(side_effect=ConnectionError("redis offline"))
        with self.assertRaises(ConnectionError):
            await self.consumer.process(self.channel, self.message())
        self.handler.assert_not_awaited()

    async def test_cancelled_handler_releases_lease(self):
        self.handler.side_effect = asyncio.CancelledError()
        msg = self.message()
        with self.assertRaises(asyncio.CancelledError):
            await self.consumer.process(self.channel, msg)
        self.assertEqual(msg.acked, 0)
        self.assertNotIn(self.cache_key(), self.redis.data)

    async def test_dlq_publish_failure_does_not_ack(self):
        msg = FakeMessage(b"bad")
        self.channel.default_exchange.publish.side_effect = RuntimeError("publish failed")
        with fake_aio_pika(), self.assertRaises(RuntimeError):
            await self.consumer.process(self.channel, msg)
        self.assertEqual(msg.acked, 0)

    async def test_topology(self):
        with fake_aio_pika():
            queue = await declare_topology(self.channel, self.company_id, self.queue_name)
        self.assertEqual(queue.name, self.queue_name)
        self.assertIn(("support.dlx", "direct", True), self.channel.exchanges)
        self.assertEqual(queue.bindings, [("support.events", f"bot.{self.company_id}.#")])
        self.assertEqual(
            self.channel.queues[self.queue_name + ".retry"][0].arguments,
            {
                "x-message-ttl": 10_000,
                "x-dead-letter-exchange": "support.events",
                "x-dead-letter-routing-key": f"bot.{self.company_id}.retry",
            },
        )
        self.assertIn(self.queue_name + ".dlq", self.channel.queues)

    async def test_disabled_start_does_not_import_broker(self):
        settings = SimpleNamespace(MQ_ENABLED=False)
        await start_mq_consumer(settings=settings, redis=None, handler=self.handler)
        self.handler.assert_not_awaited()

    async def test_failed_attempt_counter(self):
        msg = FakeMessage(b"x", headers={"x-death": [
            {"queue": self.queue_name.encode(), "reason": b"rejected", "count": 2},
            {"queue": f"{self.queue_name}.retry", "reason": "expired", "count": 2},
        ]})
        self.assertEqual(failed_attempts(msg, self.queue_name), 2)

    async def test_company_must_be_uuid4(self):
        with self.assertRaises(ValueError):
            EventConsumer(
                company_id="demo-company", queue_name="any", redis=self.redis,
                handler=self.handler,
            )

if __name__ == "__main__":
    unittest.main()
