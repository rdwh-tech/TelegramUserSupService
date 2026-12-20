from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from bot.keyboards.csat import csat_keyboard
from bot.main import private_client
from bot.services.miniapp import MiniApp, register_menu


def settings(url, company=None):
    return SimpleNamespace(MINIAPP_BASE_URL=url, COMPANY_ID=company or str(uuid4()))


def test_company_and_ticket_urls_only_include_navigation_identifiers():
    config = settings("https://support.example.test/")
    miniapp = MiniApp.from_settings(config)
    ticket = str(uuid4())
    assert miniapp.url() == f"https://support.example.test/mini/{config.COMPANY_ID}"
    assert miniapp.url(ticket) == f"https://support.example.test/mini/{config.COMPANY_ID}?ticket={ticket}"
    buttons = miniapp.keyboard(csat_keyboard(ticket), ticket).inline_keyboard
    assert buttons[0][0].callback_data == f"csat:{ticket}:1"
    assert buttons[-1][0].web_app.url == miniapp.url(ticket)
    with pytest.raises(ValueError):
        miniapp.url(123)


@pytest.mark.parametrize("base", ["http://localhost", "https://u:pw@example.test", "https://example.test?token=x",
                                  "https://example.test/#secret", "https://example.test/mini"])
def test_invalid_base_url_rejected(base):
    with pytest.raises(ValueError):
        MiniApp.from_settings(settings(base))


@pytest.mark.anyio
async def test_disabled_app_resets_default_menu_and_each_company_has_own_url():
    bot = SimpleNamespace(set_chat_menu_button=AsyncMock())
    await register_menu(bot, MiniApp.from_settings(settings("")))
    assert bot.set_chat_menu_button.await_args.kwargs["menu_button"].type == "default"
    for _ in range(2):
        config = settings("https://example.test")
        await register_menu(bot, MiniApp.from_settings(config))
        assert bot.set_chat_menu_button.await_args.kwargs["menu_button"].web_app.url.endswith(config.COMPANY_ID)


@pytest.mark.anyio
async def test_private_client_rejects_group_and_mismatched_sender():
    from aiogram.types import Message

    def message(chat_type, chat_id):
        return Message.model_validate({"message_id": 1, "date": 1, "chat": {"id": chat_id, "type": chat_type},
                                       "from": {"id": 123, "is_bot": False, "first_name": "Test"},
                                       "text": "/start"})
    assert await private_client(message("private", 123))
    assert not await private_client(message("private", 124))
    assert not await private_client(message("group", -100))


@pytest.fixture
def anyio_backend():
    return "asyncio"
