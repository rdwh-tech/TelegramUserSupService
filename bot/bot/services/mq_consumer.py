import asyncio
import logging
from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

from .mq_events import BotEvent, InvalidEventError, parse_event

logger = logging.getLogger(__name__)

EXCHANGE_NAME = "support.events"
DEAD_LETTER_EXCHANGE = "support.dlx"
RETRY_DELAY_MS = 10_000
MAX_ATTEMPTS = 5
DEDUP_SECONDS = 24 * 60 * 60
LOCK_SECONDS = 5 * 60

KNOWN_EVENT_TYPES = frozenset(
    {
        "ticket.taken",
        "message.operator",
        "ticket.escalated",
        "ticket.closed",
        "ticket.status_changed",
        "broadcast.requested",
        "company.config_updated",
        "company.bot_replaced",
    }
)

_MARK_DONE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    redis.call('SET', KEYS[1], 'done', 'EX', ARGV[2])
    return 1
end
return 0
"""
_RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

def _company_id(value: str) -> str:
    try:
        parsed = UUID(value)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("RabbitMQ COMPANY_ID must be a UUID v4") from exc
    if parsed.version != 4:
        raise ValueError("RabbitMQ COMPANY_ID must be a UUID v4")
    return str(parsed)

def _header_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)

def failed_attempts(message: object, queue_name: str) -> int:
    headers = getattr(message, "headers", None) or {}
    deaths = headers.get("x-death", [])
    if not isinstance(deaths, list):
        return 0
    return sum(
        int(entry.get("count", 0))
        for entry in deaths
        if isinstance(entry, dict)
        and _header_text(entry.get("queue")) == queue_name
        and _header_text(entry.get("reason")) == "rejected"
    )

async def declare_topology(channel: object, company_id: str, queue_name: str) -> object:
    import aio_pika

    exchange = await channel.declare_exchange(
        EXCHANGE_NAME, aio_pika.ExchangeType.TOPIC, durable=True
    )
    dead_exchange = await channel.declare_exchange(
        DEAD_LETTER_EXCHANGE, aio_pika.ExchangeType.DIRECT, durable=True
    )
    main_queue = await channel.declare_queue(
        queue_name,
        durable=True,
        arguments={
            "x-dead-letter-exchange": DEAD_LETTER_EXCHANGE,
            "x-dead-letter-routing-key": f"{queue_name}.retry",
        },
    )
    await main_queue.bind(exchange, routing_key=f"bot.{company_id}.#")

    retry_queue = await channel.declare_queue(
        f"{queue_name}.retry",
        durable=True,
        arguments={
            "x-message-ttl": RETRY_DELAY_MS,
            "x-dead-letter-exchange": EXCHANGE_NAME,
            "x-dead-letter-routing-key": f"bot.{company_id}.retry",
        },
    )
    await retry_queue.bind(dead_exchange, routing_key=f"{queue_name}.retry")
    await channel.declare_queue(f"{queue_name}.dlq", durable=True)
    return main_queue

async def _to_dlq(channel: object, message: object, queue_name: str, reason: str) -> None:
    import aio_pika

    await channel.default_exchange.publish(
        aio_pika.Message(
            body=message.body,
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            content_type="application/json",
            message_id=getattr(message, "message_id", None),
            headers={"failure_reason": reason},
        ),
        routing_key=f"{queue_name}.dlq",
    )
    await message.ack()

class EventConsumer:

    def __init__(
        self,
        *,
        company_id: str,
        queue_name: str,
        redis: object,
        handler: Callable[[BotEvent], Awaitable[None]],
    ) -> None:
        self.company_id = _company_id(company_id)
        self.queue_name = queue_name
        self.redis = redis
        self.handler = handler

    async def process(self, channel: object, message: object) -> str | None:
        try:
            event = parse_event(message.body)
        except InvalidEventError:
            logger.warning("Rejecting invalid MQ envelope to DLQ")
            await _to_dlq(channel, message, self.queue_name, "invalid_envelope")
            return

        if event.company_id != self.company_id:
            logger.warning("Rejecting MQ event for wrong company")
            await _to_dlq(channel, message, self.queue_name, "wrong_company")
            return

        if event.event_type not in KNOWN_EVENT_TYPES:
            logger.info("Ignoring unknown MQ event_type=%s", event.event_type)
            await message.ack()
            return

        key = f"bot:event:{self.company_id}:{event.event_id}"
        lease = f"processing:{uuid4()}"
        claimed = await self.redis.set(key, lease, nx=True, ex=LOCK_SECONDS)
        if not claimed:
            if await self.redis.get(key) in (b"done", "done"):
                await message.ack()
                return event.event_type
            else:
                await message.reject(requeue=True)
            return

        try:
            await self.handler(event)
            marked = await self.redis.eval(_MARK_DONE, 1, key, lease, DEDUP_SECONDS)
            if marked != 1:
                raise RuntimeError("MQ event processing lease expired")
        except asyncio.CancelledError:
            await self.redis.eval(_RELEASE, 1, key, lease)
            raise
        except Exception as exc:  # noqa: BLE001 - MQ retry boundary
            await self.redis.eval(_RELEASE, 1, key, lease)
            logger.warning("MQ event processing failed: event_id=%s type=%s result=%s",
                           event.event_id, event.event_type, type(exc).__name__)
            if failed_attempts(message, self.queue_name) >= MAX_ATTEMPTS - 1:
                await _to_dlq(channel, message, self.queue_name, "max_attempts")
            else:
                await message.reject(requeue=False)
            return

        await message.ack()
        return event.event_type


async def start_mq_consumer(
    *,
    settings: object,
    redis: object,
    handler: Callable[[BotEvent], Awaitable[None]],
) -> None:
    if not settings.MQ_ENABLED:
        logger.info("RabbitMQ consumer disabled (MQ_ENABLED=false)")
        return

    import aio_pika

    company_id = _company_id(settings.COMPANY_ID)
    queue_name = settings.mq_queue_name
    consumer = EventConsumer(
        company_id=company_id, queue_name=queue_name, redis=redis, handler=handler
    )
    delay = 1.0

    while True:
        try:
            connection = await aio_pika.connect_robust(
                settings.RABBITMQ_URL.get_secret_value()
            )
            async with connection:
                channel = await connection.channel(publisher_confirms=True)
                await channel.set_qos(prefetch_count=10)
                queue = await declare_topology(channel, company_id, queue_name)
                delay = 1.0
                logger.info("RabbitMQ consumer started for queue %s", queue_name)
                async with queue.iterator() as iterator:
                    async for message in iterator:
                        processed_event = await consumer.process(channel, message)
                        if (
                            processed_event == "company.bot_replaced"
                            and getattr(handler, "replacement_requested", False)
                        ):
                            logger.info("Bot replacement event ACKed; closing MQ consumer")
                            return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("MQ connection/consumer failure; retry in %.0fs", delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30.0)
