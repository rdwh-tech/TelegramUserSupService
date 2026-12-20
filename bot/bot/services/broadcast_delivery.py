import asyncio
import logging
from uuid import UUID

from .formatted_delivery import PartLedger, text_parts

logger = logging.getLogger(__name__)

PAGE_SIZE = 500
LEDGER_TTL_SECONDS = 7 * 24 * 60 * 60
SEND_DELAY_SECONDS = 0.05


class InvalidBroadcastPayloadError(ValueError):
    """Malformed broadcast event or recipient page."""


def _uuid4(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise InvalidBroadcastPayloadError(f"{field} must be a UUID v4 string")
    try:
        parsed = UUID(value)
    except ValueError as exc:
        raise InvalidBroadcastPayloadError(f"{field} must be a UUID v4 string") from exc
    if parsed.version != 4:
        raise InvalidBroadcastPayloadError(f"{field} must be a UUID v4 string")
    return str(parsed)


def validate_broadcast_payload(payload: dict) -> tuple[str, str, int]:
    if not isinstance(payload, dict):
        raise InvalidBroadcastPayloadError("payload must be an object")
    campaign_id = _uuid4(payload.get("campaign_id"), "campaign_id")
    message_text = payload.get("message_text")
    if not isinstance(message_text, str) or not message_text.strip():
        raise InvalidBroadcastPayloadError("message_text must be a non-empty string")
    total = payload.get("total_recipients")
    if type(total) is not int or total < 0:
        raise InvalidBroadcastPayloadError("total_recipients must be a non-negative integer")
    return campaign_id, message_text, total


def _validate_page(page: dict) -> tuple[list[tuple[str, int]], str | None]:
    if not isinstance(page, dict) or not isinstance(page.get("items"), list):
        raise InvalidBroadcastPayloadError("recipient page must contain items list")
    items = page["items"]
    if len(items) > PAGE_SIZE:
        raise InvalidBroadcastPayloadError("recipient page exceeds requested limit")
    recipients = []
    for recipient in items:
        if not isinstance(recipient, dict):
            raise InvalidBroadcastPayloadError("recipient must be an object")
        client_id = _uuid4(recipient.get("client_id"), "client_id")
        chat_id = recipient.get("telegram_chat_id")
        if type(chat_id) is not int or chat_id <= 0:
            raise InvalidBroadcastPayloadError("telegram_chat_id must be a positive integer")
        recipients.append((client_id, chat_id))
    cursor = page.get("next_cursor")
    if cursor is not None and (not isinstance(cursor, str) or not cursor):
        raise InvalidBroadcastPayloadError("next_cursor must be a non-empty string or null")
    return recipients, cursor


async def send_broadcast(
    *,
    bot: object,
    api: object,
    redis: object,
    company_id: str,
    payload: dict,
    delay_seconds: float = SEND_DELAY_SECONDS,
    event_id: str | None = None,
) -> None:
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

    campaign_id, message_text, total = validate_broadcast_payload(payload)
    key = f"bot:broadcast:{company_id}:{campaign_id}:recipients"
    completed_key = f"bot:broadcast:{company_id}:{campaign_id}:completed"

    if await redis.get(completed_key):
        logger.info("Ignoring already-completed broadcast campaign %s", campaign_id)
        return

    parts = text_parts(message_text, payload.get("entities") or [])
    cursor = None
    seen_cursors = {None}
    while True:
        page = await api.get_broadcast_recipients(
            campaign_id, cursor=cursor, limit=PAGE_SIZE
        )
        recipients, following = _validate_page(page)
        if following is not None and following in seen_cursors:
            raise InvalidBroadcastPayloadError("recipient pagination cursor repeated")

        for client_id, chat_id in recipients:
            if await redis.hget(key, client_id) in (b"sent", "sent", b"failed", "failed"):
                continue
            try:
                ledger = PartLedger(redis, f"bot:parts:{company_id}:{event_id or campaign_id}:{client_id}", LEDGER_TTL_SECONDS)
                for index, part in enumerate(parts):
                    await ledger.deliver(index, bot.send_message, chat_id, part.text, entities=part.entities)
                    if delay_seconds > 0:
                        await asyncio.sleep(delay_seconds)
            except (TelegramForbiddenError, TelegramBadRequest):
                result = "failed"
                logger.info("Broadcast recipient could not be reached")
            else:
                result = "sent"
            await redis.hset(key, client_id, result)
            await redis.expire(key, LEDGER_TTL_SECONDS)

        values = await redis.hvals(key)
        sent = sum(value in ("sent", b"sent") for value in values)
        failed = sum(value in ("failed", b"failed") for value in values)
        finished = following is None
        if finished and sent + failed != total:
            logger.warning(
                "Broadcast campaign %s recipient count differs from event total: %d != %d",
                campaign_id, sent + failed, total,
            )
        await api.report_broadcast_progress(
            campaign_id, sent=sent, failed=failed, finished=finished
        )
        if finished:
            await redis.set(completed_key, "1", ex=LEDGER_TTL_SECONDS)
            return
        cursor = following
        seen_cursors.add(cursor)
