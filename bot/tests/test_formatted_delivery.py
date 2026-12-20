import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendMessage

from bot.services.api_client import HttpApiClient, StubApiClient
from bot.services.broadcast_delivery import send_broadcast
from bot.services.formatted_delivery import (
    deliver_formatted,
    deliver_text,
    text_parts,
    utf16_length,
)
from bot.services.operator_delivery import deliver_operator_message
from tests.test_broadcast_delivery import MemoryRedis


def uid():
    return str(uuid4())


def bad_request(message):
    return TelegramBadRequest(method=SendMessage(chat_id=1, text="x"), message=message)


def network_error():
    return TelegramNetworkError(method=SendMessage(chat_id=1, text="x"), message="timeout")


def test_utf16_entities_and_split():
    text = "a" * 4095 + "👋 Привет"
    entities = [{"type": "text_link", "offset": 4094, "length": 10, "url": "https://example.test"}]
    parts = text_parts(text, entities)
    assert "".join(p.text for p in parts) == text
    assert utf16_length(parts[0].text) == 4095
    assert parts[0].entities[0] == {**entities[0], "length": 1}
    assert parts[1].entities[0] == {**entities[0], "offset": 0, "length": 9}


def test_prefer_newline_without_losing_whitespace():
    text = "a" * 4000 + "\n  " + "b" * 199
    parts = text_parts(text, [{"type": "bold", "offset": 3998, "length": 8}])
    assert parts[0].text.endswith("\n")
    assert "".join(p.text for p in parts) == text
    assert parts[0].entities == [{"type": "bold", "offset": 3998, "length": 3}]
    assert parts[1].entities == [{"type": "bold", "offset": 0, "length": 5}]


@pytest.mark.anyio
async def test_bad_entity_fallback_only_for_rejected_part():
    send = AsyncMock(side_effect=[bad_request("can't parse entities: invalid entity offset"), None])
    entities = [{"type": "bold", "offset": 0, "length": 1}]
    await deliver_formatted(send, 1, "x", entities=entities)
    assert send.await_count == 2
    assert send.await_args_list[0].kwargs == {"parse_mode": None, "entities": entities}
    assert send.await_args_list[1].kwargs == {"parse_mode": None, "entities": []}
    send = AsyncMock(side_effect=network_error())
    with pytest.raises(TelegramNetworkError):
        await deliver_formatted(send, 1, "x", entities=entities)
    assert send.await_count == 1
    send = AsyncMock(side_effect=bad_request("chat not found"))
    with pytest.raises(TelegramBadRequest):
        await deliver_formatted(send, 1, "x", entities=entities)
    assert send.await_count == 1


@pytest.mark.anyio
async def test_faq_keyboard_is_on_last_part():
    edit, answer = AsyncMock(), AsyncMock()
    await deliver_text(edit, "x" * 4097, [{"type": "italic", "offset": 4095, "length": 2}],
                       continuation=answer, reply_markup="keyboard")
    assert edit.await_args.kwargs["reply_markup"] is None
    assert answer.await_args.kwargs["reply_markup"] == "keyboard"
    assert answer.await_args.kwargs["entities"] == [{"type": "italic", "offset": 0, "length": 1}]


@pytest.mark.anyio
@pytest.mark.parametrize("length", [1024, 1025, 4096, 4097])
async def test_operator_caption_boundary(length):
    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=1)),
                          send_document=AsyncMock(return_value=SimpleNamespace(message_id=2)))
    api = SimpleNamespace(report_delivery=AsyncMock(),
                          download_attachment=AsyncMock(return_value=(b"data", "a.pdf", "application/pdf")))
    files = [{"file_type": "document", "download_path": f"/internal/bot/v1/attachments/{uid()}/file"} for _ in range(2)]
    payload = {"message_id": uid(), "content": "x" * length, "attachments": files,
               "entities": [{"type": "bold", "offset": 0, "length": length}]}
    await deliver_operator_message(bot=bot, api=api, payload=payload, chat_id=1)
    assert bot.send_message.await_count == (0 if length <= 1024 else (length + 4095) // 4096)
    assert bot.send_document.await_args_list[0].kwargs["caption"] == ("x" * length if length <= 1024 else None)
    assert bot.send_document.await_args_list[1].kwargs["caption"] is None
    assert len(bot.send_document.await_args_list[0].kwargs["caption_entities"]) == (1 if length <= 1024 else 0)
    api.report_delivery.assert_awaited_once()


@pytest.mark.anyio
async def test_operator_retry_resumes_second_part():
    send = AsyncMock(side_effect=[SimpleNamespace(message_id=1), network_error(), SimpleNamespace(message_id=2)])
    redis = MemoryRedis()
    api = SimpleNamespace(report_delivery=AsyncMock())
    kwargs = {"bot": SimpleNamespace(send_message=send), "api": api, "chat_id": 1,
                  "redis": redis, "company_id": uid(), "event_id": uid(),
                  "payload": {"message_id": uid(), "content": "x" * 4097, "attachments": [],
                           "entities": [{"type": "bold", "offset": 4095, "length": 2}]}}
    with pytest.raises(TelegramNetworkError):
        await deliver_operator_message(**kwargs)
    api.report_delivery.assert_not_awaited()
    await deliver_operator_message(**kwargs)
    assert [len(call.args[1]) for call in send.await_args_list] == [4096, 1, 1]
    api.report_delivery.assert_awaited_once_with(kwargs["payload"]["message_id"], True, telegram_message_id=2)


@pytest.mark.anyio
async def test_broadcast_retry_resumes_second_part():
    send = AsyncMock(side_effect=[SimpleNamespace(message_id=1), network_error(), SimpleNamespace(message_id=2)])
    api = SimpleNamespace(get_broadcast_recipients=AsyncMock(return_value={
        "items": [{"client_id": uid(), "telegram_chat_id": 1}], "next_cursor": None,
    }), report_broadcast_progress=AsyncMock())
    args = {"bot": SimpleNamespace(send_message=send), "api": api, "redis": MemoryRedis(),
                "company_id": uid(), "event_id": uid(), "delay_seconds": 0,
                "payload": {"campaign_id": uid(), "message_text": "x" * 4097, "total_recipients": 1,
                         "entities": [{"type": "italic", "offset": 4095, "length": 2}]}}
    with pytest.raises(TelegramNetworkError):
        await send_broadcast(**args)
    api.report_broadcast_progress.assert_not_awaited()
    await send_broadcast(**args)
    assert [len(call.args[1]) for call in send.await_args_list] == [4096, 1, 1]
    api.report_broadcast_progress.assert_awaited_once_with(args["payload"]["campaign_id"], sent=1, failed=0, finished=True)


@pytest.mark.anyio
async def test_first_name_omission_null_and_special_characters():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"client_id": uid()})

    client = HttpApiClient("https://example.test", "company", "token", transport=httpx.MockTransport(respond))
    try:
        for kwargs in ({}, {"first_name": "*Иван*"}, {"first_name": None}):
            await client.register_client(1, 1, None, "Иван", **kwargs)
    finally:
        await client.aclose()
    assert "first_name" not in json.loads(requests[0].content)
    assert json.loads(requests[1].content)["first_name"] == "*Иван*"
    assert json.loads(requests[2].content)["first_name"] is None
    stub = StubApiClient("company")
    await stub.register_client(1, 1, None, "Иван", first_name="*Иван*")
    await stub.register_client(1, 1, None, "Иван")
    assert stub._clients[1]["first_name"] == "*Иван*"
    await stub.register_client(1, 1, None, "Иван", first_name=None)
    assert stub._clients[1]["first_name"] is None


@pytest.fixture
def anyio_backend():
    return "asyncio"
