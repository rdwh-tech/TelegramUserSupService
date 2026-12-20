import asyncio
import logging

from .mq_consumer import start_mq_consumer
from .mq_handler import BotEventHandler

logger = logging.getLogger(__name__)


async def run_polling_with_mq(
    *,
    bot: object,
    dispatcher: object,
    api_client: object,
    settings: object,
    miniapp=None,
) -> None:
    polling_kwargs = {"api_client": api_client, "close_bot_session": False}
    if miniapp is not None:
        polling_kwargs["miniapp"] = miniapp
    if not settings.MQ_ENABLED:
        await dispatcher.start_polling(bot, **polling_kwargs)
        return

    from redis.asyncio import Redis

    redis_client = Redis.from_url(settings.REDIS_URL.get_secret_value())
    try:
        attach_cache = getattr(api_client, "attach_cache", None)
        if callable(attach_cache):
            attach_cache(redis_client)

        event_handler = BotEventHandler(
            bot=bot,
            fsm=dispatcher.fsm,
            api=api_client,
            redis=redis_client,
            miniapp=miniapp,
            event_isolation=getattr(dispatcher.fsm, "events_isolation", None),
        )
        polling_task = asyncio.create_task(
            dispatcher.start_polling(bot, **polling_kwargs),
            name="telegram-polling",
        )
        consumer_task = asyncio.create_task(
            start_mq_consumer(
                settings=settings,
                redis=redis_client,
                handler=event_handler,
            ),
            name="rabbitmq-consumer",
        )
        try:
            done, _ = await asyncio.wait(
                (polling_task, consumer_task),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if consumer_task in done:
                await consumer_task
                if not event_handler.replacement_requested:
                    raise RuntimeError("RabbitMQ consumer stopped unexpectedly")
                logger.info("Bot replacement acknowledged; stopping Telegram polling")
            if polling_task in done:
                await polling_task
        finally:
            for task in (polling_task, consumer_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(polling_task, consumer_task, return_exceptions=True)
    finally:
        await redis_client.aclose()
