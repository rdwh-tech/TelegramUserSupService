"""Delivery of already-rendered text from the API, using Telegram UTF-16 entities."""

from dataclasses import dataclass

MAX_TEXT = 4096
MAX_CAPTION = 1024
ENTITY_TYPES = {"bold", "italic", "strikethrough", "code", "pre", "text_link"}


def utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


@dataclass(frozen=True)
class TextPart:
    text: str
    entities: list[dict]


def text_parts(text: str, entities: list[dict] | None = None,
               limit: int = MAX_TEXT) -> list[TextPart]:
    """Preserve every character and clip/rebase each entity to its part."""
    if limit < 2:
        raise ValueError("limit must accommodate a UTF-16 surrogate pair")
    offsets = [0]
    for char in text:
        offsets.append(offsets[-1] + (2 if ord(char) > 0xFFFF else 1))
    boundaries = set(offsets)
    valid = []
    for entity in entities if isinstance(entities, list) else []:
        if not isinstance(entity, dict) or entity.get("type") not in ENTITY_TYPES:
            continue
        start, length = entity.get("offset"), entity.get("length")
        if type(start) is not int or type(length) is not int or length <= 0:
            continue
        if start not in boundaries or start + length not in boundaries:
            continue
        item = {"type": entity["type"]}
        if item["type"] == "text_link":
            url = entity.get("url")
            if not isinstance(url, str) or not url:
                continue
            item["url"] = url
        valid.append((start, start + length, item))

    parts = []
    start = end = 0
    while start < len(text):
        while end < len(text) and offsets[end + 1] - offsets[start] <= limit:
            end += 1
        if end < len(text):
            newline = text.rfind("\n", start, end)
            if newline >= start:
                end = newline + 1
        left, right = offsets[start], offsets[end]
        clipped = []
        for entity_start, entity_end, item in valid:
            a, b = max(left, entity_start), min(right, entity_end)
            if a < b:
                clipped.append({**item, "offset": a - left, "length": b - a})
        parts.append(TextPart(text[start:end], clipped))
        start = end
    return parts


def _entity_rejected(error: Exception) -> bool:
    description = str(error).lower()
    return any(marker in description for marker in (
        "can't parse entities", "cannot parse entities", "entity bounds",
        "entity offset", "entity length", "invalid entity", "invalid entities",
        "entities are too long", "entity is too long", "unsupported entity",
        "entity ends", "entity begins", "entity overlaps",
    ))


async def deliver_formatted(send, *args, entities=None, is_caption=False, **kwargs):
    """Retry only explicit Telegram entity rejection, never transport failures."""
    from aiogram.exceptions import TelegramBadRequest

    name = "caption_entities" if is_caption else "entities"
    options = {**kwargs, "parse_mode": None, name: entities or []}
    try:
        return await send(*args, **options)
    except TelegramBadRequest as exc:
        if not entities or not _entity_rejected(exc):
            raise
        options[name] = []
        return await send(*args, **options)


async def deliver_text(send, text, entities=None, *, continuation=None, reply_markup=None):
    """Send/edit the first part, send remaining parts and keep the keyboard last."""
    parts = text_parts(text, entities)
    for index, part in enumerate(parts):
        method = continuation if index and continuation is not None else send
        await deliver_formatted(
            method, part.text, entities=part.entities,
            reply_markup=reply_markup if index == len(parts) - 1 else None,
        )


class PartLedger:
    """Persist each confirmed Telegram delivery before attempting the next part."""

    def __init__(self, redis, key: str, ttl: int):
        self.redis = redis
        self.key = key
        self.ttl = ttl

    async def deliver(self, index, send, *args, **kwargs):
        key = f"{self.key}:{index}"
        if self.redis is not None:
            cached = await self.redis.get(key)
            if cached is not None:
                return int(cached)
        result = await deliver_formatted(send, *args, **kwargs)
        message_id = getattr(result, "message_id", None)
        if self.redis is not None:
            # Broadcast only needs the success marker, operator needs the ID.
            await self.redis.set(key, str(message_id if type(message_id) is int else 0), ex=self.ttl)
        return message_id
