import sys
import unittest
from contextlib import contextmanager
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from bot.services.operator_delivery import (
    InvalidOperatorMessageError,
    deliver_operator_message,
)


class FakeTelegramAPIError(Exception):
    pass


class FakeTelegramForbiddenError(FakeTelegramAPIError):
    pass


class FakeTelegramBadRequest(FakeTelegramAPIError):
    pass


class FakeTelegramNetworkError(FakeTelegramAPIError):
    pass


class FakeTelegramServerError(FakeTelegramAPIError):
    pass


class FakeTelegramRetryAfter(FakeTelegramAPIError):
    pass


class FakeBufferedInputFile:
    def __init__(self, data, *, filename):
        self.data = data
        self.filename = filename


@contextmanager
def fake_aiogram():
    exc_module = ModuleType("aiogram.exceptions")
    for name, kind in (
        ("TelegramAPIError", FakeTelegramAPIError),
        ("TelegramBadRequest", FakeTelegramBadRequest),
        ("TelegramForbiddenError", FakeTelegramForbiddenError),
        ("TelegramNetworkError", FakeTelegramNetworkError),
        ("TelegramServerError", FakeTelegramServerError),
        ("TelegramRetryAfter", FakeTelegramRetryAfter),
    ):
        setattr(exc_module, name, kind)
    types_module = ModuleType("aiogram.types")
    types_module.BufferedInputFile = FakeBufferedInputFile
    with patch.dict(
        sys.modules,
        {"aiogram.exceptions": exc_module, "aiogram.types": types_module},
    ):
        yield


class OperatorDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Mock()
        self.bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=101))
        self.bot.send_photo = AsyncMock(return_value=SimpleNamespace(message_id=102))
        self.bot.send_document = AsyncMock(return_value=SimpleNamespace(message_id=103))
        self.api = Mock()
        self.api.report_delivery = AsyncMock()
        self.api.download_attachment = AsyncMock(
            return_value=(b"file content", "manual.pdf", "application/pdf")
        )
        self.message_id = str(uuid4())
        self.payload = {"message_id": self.message_id, "content": "Hello", "attachments": []}

    async def deliver(self):
        with fake_aiogram():
            await deliver_operator_message(
                bot=self.bot, api=self.api, payload=self.payload, chat_id=123
            )

    async def test_text_sends_and_reports_delivery(self):
        await self.deliver()
        self.bot.send_message.assert_awaited_once_with(123, "Hello", parse_mode=None, entities=[])
        self.api.report_delivery.assert_awaited_once_with(
            self.message_id, True, telegram_message_id=101
        )

    async def test_document_uses_event_name_when_download_has_no_filename(self):
        self.api.download_attachment.return_value = (b"data", "", "application/octet-stream")
        self.payload["attachments"] = [{
            "file_type": "document", "download_path": f"/internal/bot/v1/attachments/{uuid4()}/file",
            "file_name": "folder/Отчёт.docx",
        }]
        await self.deliver()
        self.assertEqual(self.bot.send_document.await_args.args[1].filename, "Отчёт.docx")

    async def test_document_uses_download_path_and_caption(self):
        path = f"/internal/bot/v1/attachments/{uuid4()}/file"
        self.payload["attachments"] = [
            {"file_type": "document", "download_path": path}
        ]
        await self.deliver()
        self.api.download_attachment.assert_awaited_once_with(path)
        args, kwargs = self.bot.send_document.await_args
        self.assertEqual(args[0], 123)
        self.assertEqual(args[1].data, b"file content")
        self.assertEqual(args[1].filename, "manual.pdf")
        self.assertEqual(kwargs["caption"], "Hello")
        self.bot.send_message.assert_not_awaited()
        self.api.report_delivery.assert_awaited_once_with(
            self.message_id, True, telegram_message_id=103
        )

    async def test_photo_uses_send_photo(self):
        self.payload["content"] = None
        self.payload["attachments"] = [
            {"file_type": "photo", "download_path": f"/internal/bot/v1/attachments/{uuid4()}/file"}
        ]
        await self.deliver()
        self.bot.send_photo.assert_awaited_once()
        self.assertIsNone(self.bot.send_photo.await_args.kwargs["caption"])
        self.api.report_delivery.assert_awaited_once_with(
            self.message_id, True, telegram_message_id=102
        )

    async def test_long_caption_is_sent_as_text_then_document(self):
        self.payload["content"] = "x" * 1025
        self.payload["attachments"] = [
            {"file_type": "document", "download_path": f"/internal/bot/v1/attachments/{uuid4()}/file"}
        ]
        await self.deliver()
        self.bot.send_message.assert_awaited_once_with(123, "x" * 1025, parse_mode=None, entities=[])
        self.assertIsNone(self.bot.send_document.await_args.kwargs["caption"])

    async def test_long_text_splits_at_4096(self):
        self.payload["content"] = "x" * 4200
        await self.deliver()
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(len(self.bot.send_message.await_args_list[0].args[1]), 4096)
        self.assertEqual(len(self.bot.send_message.await_args_list[1].args[1]), 104)

    async def test_download_error_reports_failure(self):
        from bot.services.api_client import ApiError

        self.payload["attachments"] = [
            {"file_type": "document", "download_path": f"/internal/bot/v1/attachments/{uuid4()}/file"}
        ]
        self.api.download_attachment.side_effect = ApiError("missing attachment")
        await self.deliver()
        self.bot.send_document.assert_not_awaited()
        self.api.report_delivery.assert_awaited_once_with(
            self.message_id,
            False,
            error_code="FILE_DOWNLOAD_FAILED",
            error="File download failed",
        )

    async def test_transient_api_download_failure_is_retried(self):
        from bot.services.api_client import ApiUnavailableError

        self.payload["attachments"] = [
            {"file_type": "document", "download_path": f"/internal/bot/v1/attachments/{uuid4()}/file"}
        ]
        self.api.download_attachment.side_effect = ApiUnavailableError("timeout")
        with self.assertRaises(ApiUnavailableError):
            await self.deliver()
        self.api.report_delivery.assert_not_awaited()

    async def test_blocked_bot_reports_failure(self):
        self.bot.send_message.side_effect = FakeTelegramForbiddenError("bot was blocked")
        await self.deliver()
        self.api.report_delivery.assert_awaited_once_with(
            self.message_id,
            False,
            error_code="BOT_BLOCKED_BY_USER",
            error="bot was blocked",
        )

    async def test_chat_not_found_reports_failure(self):
        self.bot.send_message.side_effect = FakeTelegramBadRequest("Bad Request: chat not found")
        await self.deliver()
        self.assertEqual(self.api.report_delivery.await_args.kwargs["error_code"], "CHAT_NOT_FOUND")

    async def test_retry_after_propagates_for_mq_retry(self):
        self.bot.send_message.side_effect = FakeTelegramRetryAfter("rate limited")
        with self.assertRaises(FakeTelegramRetryAfter):
            await self.deliver()
        self.api.report_delivery.assert_not_awaited()

    async def test_multiple_attachments_are_sent(self):
        self.payload["content"] = None
        self.payload["attachments"] = [
            {"file_type": "document", "download_path": f"/internal/bot/v1/attachments/{uuid4()}/file"},
            {"file_type": "photo", "download_path": f"/internal/bot/v1/attachments/{uuid4()}/file"},
        ]
        await self.deliver()
        self.assertEqual(self.api.download_attachment.await_count, 2)
        self.bot.send_document.assert_awaited_once()
        self.bot.send_photo.assert_awaited_once()
        self.api.report_delivery.assert_awaited_once_with(
            self.message_id, True, telegram_message_id=102
        )

    async def test_generic_telegram_error_reports_failure(self):
        self.bot.send_message.side_effect = FakeTelegramBadRequest("Bad Request: invalid markup")
        await self.deliver()
        self.assertEqual(
            self.api.report_delivery.await_args.kwargs["error_code"], "TELEGRAM_ERROR"
        )

    async def test_report_delivery_error_propagates_for_retry(self):
        self.api.report_delivery.side_effect = RuntimeError("API offline")
        with self.assertRaises(RuntimeError):
            await self.deliver()
        self.bot.send_message.assert_awaited_once()

    async def test_invalid_payload_prevents_side_effects(self):
        self.payload["attachments"] = [{"file_type": "document", "download_path": "https://example.com"}]
        with self.assertRaises(InvalidOperatorMessageError):
            await self.deliver()
        self.api.download_attachment.assert_not_awaited()
        self.api.report_delivery.assert_not_awaited()

    async def test_empty_message_prevents_side_effects(self):
        self.payload["content"] = None
        with self.assertRaises(InvalidOperatorMessageError):
            await self.deliver()
        self.bot.send_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
