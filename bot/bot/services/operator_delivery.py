import json
from uuid import UUID

from .formatted_delivery import MAX_CAPTION, PartLedger, text_parts, utf16_length

DELIVERY_RESULT_TTL_SECONDS = 24 * 60 * 60

class InvalidOperatorMessageError(ValueError):
    """Malformed message.operator payload."""

def _message_data(payload: dict) -> tuple[str, str | None, list[dict]]:
    message_id = payload.get("message_id")
    if not isinstance(message_id, str):
        raise InvalidOperatorMessageError("message_id must be UUID v4")
    try:
        parsed = UUID(message_id)
    except ValueError as exc:
        raise InvalidOperatorMessageError("message_id must be UUID v4") from exc
    if parsed.version != 4:
        raise InvalidOperatorMessageError("message_id must be UUID v4")

    content = payload.get("content")
    if content is not None and not isinstance(content, str):
        raise InvalidOperatorMessageError("content must be a string or null")

    attachments = payload.get("attachments")
    if not isinstance(attachments, list):
        raise InvalidOperatorMessageError("attachments must be a list")
    for attachment in attachments:
        if not isinstance(attachment, dict):
            raise InvalidOperatorMessageError("attachment must be an object")
        if attachment.get("file_type") not in ("photo", "document"):
            raise InvalidOperatorMessageError("unsupported file_type")
        path = attachment.get("download_path")
        if not isinstance(path, str) or not path.startswith(
            "/internal/bot/v1/attachments/"
        ) or not path.endswith("/file"):
            raise InvalidOperatorMessageError("invalid download_path")

    if not content and not attachments:
        raise InvalidOperatorMessageError("operator message has no content")
    return str(parsed), content, attachments

async def deliver_operator_message(
    *,
    bot: object,
    api: object,
    payload: dict,
    chat_id: int,
    redis: object | None = None,
    company_id: str | None = None,
    event_id: str | None = None,
) -> None:
    from aiogram.exceptions import (
        TelegramAPIError,
        TelegramBadRequest,
        TelegramForbiddenError,
        TelegramNetworkError,
        TelegramRetryAfter,
        TelegramServerError,
    )
    from aiogram.types import BufferedInputFile

    from .api_client import ApiError, ApiUnavailableError

    message_id, content, attachments = _message_data(payload)

    delivery_key = None
    if redis is not None:
        if not company_id:
            raise ValueError("company_id is required for delivery deduplication")
        delivery_key = f"bot:delivery:{company_id}:{message_id}"
        cached_result = await redis.get(delivery_key)
        if cached_result is not None:
            result = json.loads(cached_result)
            delivered = result.pop("delivered")
            await api.report_delivery(message_id, delivered, **result)
            return

    async def report(delivered: bool, **kwargs) -> None:
        # Save the terminal delivery result before reporting it to the API.
        # A retry can then report the same result without sending again.
        if delivery_key is not None:
            await redis.set(
                delivery_key,
                json.dumps({"delivered": delivered, **kwargs}),
                ex=DELIVERY_RESULT_TTL_SECONDS,
            )
        await api.report_delivery(message_id, delivered, **kwargs)

    files = []
    try:
        for attachment in attachments:
            data, file_name, _mime_type = await api.download_attachment(
                attachment["download_path"]
            )
            if not isinstance(data, bytes) or not data:
                raise ApiError("empty or invalid attachment download")
            if len(data) > 50 * 1024 * 1024:
                raise ApiError("attachment exceeds Telegram upload limit")
            fallback = attachment.get("file_name")
            if not file_name and isinstance(fallback, str):
                file_name = fallback.replace("\\", "/").split("/")[-1]
            name = (file_name or "").replace("\r", "").replace("\n", "").strip() or "attachment.bin"
            files.append((attachment["file_type"], data, name))
    except ApiUnavailableError:
        raise
    except ApiError:
        await report(
            False, error_code="FILE_DOWNLOAD_FAILED", error="File download failed"
        )
        return

    ledger = PartLedger(
        redis, f"bot:parts:{company_id}:{event_id or message_id}:{chat_id}",
        DELIVERY_RESULT_TTL_SECONDS,
    )
    entities = payload.get("entities") or []
    last_telegram_id = None
    part_number = 0
    try:
        caption = content if files and content and utf16_length(content) <= MAX_CAPTION else None
        if content and caption is None:
            for part in text_parts(content, entities):
                last_telegram_id = await ledger.deliver(
                    part_number, bot.send_message, chat_id, part.text, entities=part.entities
                )
                part_number += 1
        for index, (file_type, data, file_name) in enumerate(files):
            file = BufferedInputFile(data, filename=file_name)
            file_caption = caption if index == 0 else None
            caption_entities = text_parts(caption, entities, MAX_CAPTION)[0].entities if file_caption else []
            send = bot.send_photo if file_type == "photo" else bot.send_document
            last_telegram_id = await ledger.deliver(
                part_number, send, chat_id, file, entities=caption_entities,
                is_caption=True, caption=file_caption,
            )
            part_number += 1
    except (TelegramNetworkError, TelegramServerError, TelegramRetryAfter):
        raise
    except TelegramAPIError as exc:
        if isinstance(exc, TelegramForbiddenError):
            error_code = "BOT_BLOCKED_BY_USER"
        elif isinstance(exc, TelegramBadRequest) and "chat not found" in str(exc).lower():
            error_code = "CHAT_NOT_FOUND"
        else:
            error_code = "TELEGRAM_ERROR"
        await report(False, error_code=error_code, error=str(exc))
        return

    await report(True, telegram_message_id=last_telegram_id)
