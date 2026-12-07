import asyncio
import sys
import unittest
from contextlib import contextmanager
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bot.services.mq_runtime import run_polling_with_mq


@contextmanager
def fake_redis_module(redis_client):
    redis_async = ModuleType("redis.asyncio")
    redis_async.Redis = SimpleNamespace(from_url=Mock(return_value=redis_client))
    redis_package = ModuleType("redis")
    redis_package.asyncio = redis_async
    with patch.dict(sys.modules, {"redis": redis_package, "redis.asyncio": redis_async}):
        yield redis_async.Redis


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = object()
        self.dispatcher = Mock()
        self.dispatcher.fsm = object()
        self.dispatcher.start_polling = AsyncMock()
        self.api = Mock()
        self.api.attach_cache = Mock()
        self.settings = SimpleNamespace(
            MQ_ENABLED=True,
            REDIS_URL=SimpleNamespace(get_secret_value=lambda: "redis://example/0"),
        )
        self.redis = Mock()
        self.redis.aclose = AsyncMock()

    async def test_mq_disabled_does_not_open_redis_or_consumer(self):
        self.settings.MQ_ENABLED = False
        with patch(
            "bot.services.mq_runtime.start_mq_consumer", new_callable=AsyncMock
        ) as consumer:
            await run_polling_with_mq(
                bot=self.bot, dispatcher=self.dispatcher,
                api_client=self.api, settings=self.settings,
            )
        self.dispatcher.start_polling.assert_awaited_once_with(
            self.bot, api_client=self.api, close_bot_session=False
        )
        consumer.assert_not_awaited()
        self.api.attach_cache.assert_not_called()

    async def test_polling_completion_cancels_consumer_and_closes_redis(self):
        consumer_cancelled = asyncio.Event()

        async def running_consumer(**kwargs):
            self.assertIs(kwargs["redis"], self.redis)
            self.assertIs(kwargs["settings"], self.settings)
            self.assertIs(kwargs["handler"].fsm, self.dispatcher.fsm)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                consumer_cancelled.set()
                raise

        with (
            fake_redis_module(self.redis) as redis_factory,
            patch("bot.services.mq_runtime.start_mq_consumer", new=running_consumer),
        ):
            await run_polling_with_mq(
                bot=self.bot, dispatcher=self.dispatcher,
                api_client=self.api, settings=self.settings,
            )
            redis_factory.from_url.assert_called_once_with("redis://example/0")

        self.assertTrue(consumer_cancelled.is_set())
        self.api.attach_cache.assert_called_once_with(self.redis)
        self.redis.aclose.assert_awaited_once()

    async def test_replacement_stops_polling_and_closes_redis(self):
        polling_cancelled = asyncio.Event()

        async def polling(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                polling_cancelled.set()
                raise

        self.dispatcher.start_polling.side_effect = polling

        async def replacement_consumer(*, handler, **kwargs):
            await asyncio.sleep(0)
            handler.replacement_requested = True

        with (
            fake_redis_module(self.redis),
            patch("bot.services.mq_runtime.start_mq_consumer", new=replacement_consumer),
        ):
            await run_polling_with_mq(
                bot=self.bot, dispatcher=self.dispatcher,
                api_client=self.api, settings=self.settings,
            )

        self.assertTrue(polling_cancelled.is_set())
        self.redis.aclose.assert_awaited_once()

    async def test_unexpected_consumer_exit_is_error(self):
        async def polling(*args, **kwargs):
            await asyncio.Event().wait()

        self.dispatcher.start_polling.side_effect = polling
        with (
            fake_redis_module(self.redis),
            patch("bot.services.mq_runtime.start_mq_consumer", new_callable=AsyncMock),
            self.assertRaisesRegex(RuntimeError, "stopped unexpectedly"),
        ):
            await run_polling_with_mq(
                bot=self.bot, dispatcher=self.dispatcher,
                api_client=self.api, settings=self.settings,
            )
        self.redis.aclose.assert_awaited_once()

    async def test_consumer_exception_propagates_and_closes_redis(self):
        async def polling(*args, **kwargs):
            await asyncio.Event().wait()

        self.dispatcher.start_polling.side_effect = polling
        with (
            fake_redis_module(self.redis),
            patch(
                "bot.services.mq_runtime.start_mq_consumer",
                new_callable=AsyncMock,
            ) as consumer,
            self.assertRaisesRegex(ConnectionError, "unavailable"),
        ):
            consumer.side_effect = ConnectionError("unavailable")
            await run_polling_with_mq(
                bot=self.bot, dispatcher=self.dispatcher,
                api_client=self.api, settings=self.settings,
            )
        self.redis.aclose.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
