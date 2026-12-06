"""Точка входа Telegram-бота"""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import BotCommand

from bot.config import get_settings
from bot.handlers.commands import router as commands_router
from bot.handlers.csat import router as csat_router
from bot.handlers.dialog import router as dialog_router
from bot.handlers.errors import global_error_handler
from bot.handlers.fallback import router as fallback_router
from bot.handlers.faq import router as faq_router
from bot.handlers.ticket import router as ticket_router
from bot.services.api_client import build_api_client
from bot.services.mq_runtime import run_polling_with_mq
from bot.texts import COMMANDS

logger = logging.getLogger(__name__)

async def main() -> None:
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
        settings.REDIS_URL.get_secret_value()
    )
    dispatcher = Dispatcher(storage=storage)
    dispatcher.include_router(commands_router)
    dispatcher.include_router(faq_router)
    dispatcher.include_router(ticket_router)
    dispatcher.include_router(dialog_router)
    dispatcher.include_router(csat_router)
    dispatcher.include_router(fallback_router)

    dispatcher.errors.register(global_error_handler)

    api_client = build_api_client(settings)

    try:
        async with Bot(
            token=settings.BOT_TOKEN.get_secret_value()
        ) as bot:
            await bot.set_my_commands([
                BotCommand(command=name, description=description)
                for name, description in COMMANDS
            ])

            logger.info("Starting Telegram bot")

            await run_polling_with_mq(
                bot=bot,
                dispatcher=dispatcher,
                api_client=api_client,
                settings=settings,
            )
    finally:
        await api_client.aclose()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped")