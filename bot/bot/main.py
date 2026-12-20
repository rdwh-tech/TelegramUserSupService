"""Точка входа Telegram-бота"""

import asyncio
import json
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.base import DefaultKeyBuilder
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import BotCommand, CallbackQuery, Message

from bot.config import Settings, get_settings
from bot.handlers.commands import router as commands_router
from bot.handlers.csat import router as csat_router
from bot.handlers.dialog import router as dialog_router
from bot.handlers.errors import global_error_handler
from bot.handlers.fallback import router as fallback_router
from bot.handlers.faq import router as faq_router
from bot.handlers.ticket import router as ticket_router
from bot.services.api_client import build_api_client
from bot.services.miniapp import MiniApp, register_menu
from bot.services.mq_runtime import run_polling_with_mq
from bot.texts import COMMANDS

logger = logging.getLogger(__name__)

async def private_client(event: Message | CallbackQuery) -> bool:
    message = event.message if isinstance(event, CallbackQuery) else event
    user = event.from_user
    return (isinstance(message, Message) and user is not None
            and message.chat.type == "private" and message.chat.id == user.id)


async def main() -> None:
    managed = sys.argv[1:] == ["--managed"]
    if managed:
        binding = json.load(sys.stdin)
        settings = Settings(BOT_TOKEN=binding["bot_token"], COMPANY_ID=binding["company_id"],
                            API_SERVICE_TOKEN=binding["service_token"])
    else:
        settings = get_settings()

    logging.basicConfig(
        level=getattr(
            logging,
            settings.LOG_LEVEL.upper(),
            logging.INFO,
        ),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    storage = RedisStorage.from_url(
        settings.REDIS_URL.get_secret_value(),
        key_builder=DefaultKeyBuilder(prefix=f"fsm:{settings.COMPANY_ID}", with_bot_id=True) if managed else None,
    )
    dispatcher = Dispatcher(storage=storage, events_isolation=storage.create_isolation())
    dispatcher.message.filter(private_client)
    dispatcher.callback_query.filter(private_client)
    dispatcher.include_router(commands_router)
    dispatcher.include_router(faq_router)
    dispatcher.include_router(ticket_router)
    dispatcher.include_router(dialog_router)
    dispatcher.include_router(csat_router)
    dispatcher.include_router(fallback_router)

    dispatcher.errors.register(global_error_handler)

    miniapp = MiniApp.from_settings(settings)
    api_client = build_api_client(settings)

    try:
        async with Bot(
            token=settings.BOT_TOKEN.get_secret_value()
        ) as bot:
            if managed:
                await api_client.get_config()
                if (await bot.get_webhook_info()).url:
                    logger.error("Polling disabled: Telegram webhook is active")
                    return
            await bot.set_my_commands([
                BotCommand(command=name, description=description)
                for name, description in COMMANDS
            ])

            await register_menu(bot, miniapp)

            logger.info("Starting Telegram bot")

            await run_polling_with_mq(
                bot=bot,
                dispatcher=dispatcher,
                api_client=api_client,
                settings=settings,
                miniapp=miniapp,
            )
    finally:
        await api_client.aclose()


def log_uncaught_error(error_type, _error, _traceback):
    # Telegram and validation exceptions can contain credentials.
    logger.error("Bot stopped (%s)", error_type.__name__)


if __name__ == "__main__":
    sys.excepthook = log_uncaught_error
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped")
