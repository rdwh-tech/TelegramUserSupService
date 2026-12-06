import json
import sys
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from bot.services.mq_consumer import start_mq_consumer


@contextmanager
def aio_pika_fake(connection):
    with patch.dict(
        sys.modules,
        {"aio_pika": SimpleNamespace(connect_robust=AsyncMock(return_value=connection))},
    ):
        yield


class Message:
    def __init__(self, company_id):
        self.body = json.dumps(
            {
                "event_id": str(uuid4()),
                "event_type": "company.bot_replaced",
                "schema_version": 1,
                "occurred_at": datetime.now(UTC).isoformat(),
                "company_id": company_id,
                "correlation_id": str(uuid4()),
                "payload": {"replaced_at": "2026-11-29T11:00:00Z"},
            }
        ).encode()
        self.headers = {}
        self.acked = 0

    async def ack(self):
        self.acked += 1


class Redis:
    async def set(self, key, value, *, nx=False, ex=None):
        return True

    async def eval(self, *args):
        return 1


class QueueIterator:
    def __init__(self, message):
        self.message = message

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        async def messages():
            yield self.message
            raise AssertionError("consumer continued after bot_replaced ACK")

        return messages()


class ReplacementTests(unittest.IsolatedAsyncioTestCase):
    async def test_stops_after_ack(self):
        company_id = str(uuid4())
        message = Message(company_id)
        observed_ack_count = []

        class Handler:
            replacement_requested = False

            async def __call__(self, event):
                assert event.event_type == "company.bot_replaced"
                observed_ack_count.append(message.acked)
                self.replacement_requested = True

        handler = Handler()

        channel = SimpleNamespace(set_qos=AsyncMock())
        queue = SimpleNamespace(iterator=lambda: QueueIterator(message))

        class Connection:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def channel(self, **kwargs):
                return channel

        settings = SimpleNamespace(
            MQ_ENABLED=True,
            COMPANY_ID=company_id,
            mq_queue_name=f"bot.{company_id}.events",
            RABBITMQ_URL=SimpleNamespace(get_secret_value=lambda: "amqp://fake"),
        )
        with (
            aio_pika_fake(Connection()),
            patch("bot.services.mq_consumer.declare_topology", new_callable=AsyncMock) as topology,
        ):
            topology.return_value = queue
            await start_mq_consumer(
                settings=settings,
                redis=Redis(),
                handler=handler,
            )
        self.assertEqual(observed_ack_count, [0])
        self.assertEqual(message.acked, 1)


if __name__ == "__main__":
    unittest.main()
