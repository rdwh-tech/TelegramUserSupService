import logging

from aiogram.exceptions import TelegramAPIError
from aiogram.types import ErrorEvent

from bot import texts

logger = logging.getLogger(__name__)

async def global_error_handler(event: ErrorEvent) -> bool:
    error = event.exception

    logger.error(
        "Unhandled bot error",
        exc_info=(
            type(error),
            error,
            error.__traceback__,
        ),
    )

    try:
        if event.update.message is not None:
            await event.update.message.answer(
                texts.ERR_GENERIC
            )
        elif event.update.callback_query is not None:
            await event.update.callback_query.answer(
                texts.ERR_GENERIC,
                show_alert=True,
            )
    except TelegramAPIError:
        logger.exception(
            "Failed to notify user about bot error"
        )

    return True