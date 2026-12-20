import logging
from dataclasses import dataclass
from uuid import UUID

from bot import texts
from bot.keyboards.csat import csat_keyboard
from bot.states import BotState

from .broadcast_delivery import send_broadcast
from .client_context import (
    apply_context,
    clear_preserving_pending,
    remember_rating_prompt,
)
from .miniapp import with_miniapp
from .mq_events import BotEvent
from .operator_delivery import deliver_operator_message
from .system_events import (
    refresh_company_config,
    ticket_status_notification,
    validate_bot_replaced,
)

logger = logging.getLogger(__name__)

class InvalidPayloadError(ValueError):
    """Event payload does not satisfy the documented business contract."""

def _required_ticket(payload: dict) -> tuple[int, str, int]:
    chat_id = payload.get("telegram_chat_id")
    if type(chat_id) is not int or chat_id <= 0:
        raise InvalidPayloadError("telegram_chat_id must be a positive integer")

    ticket_id = payload.get("ticket_id")
    if not isinstance(ticket_id, str):
        raise InvalidPayloadError("ticket_id must be UUID v4")
    try:
        parsed = UUID(ticket_id)
    except ValueError as exc:
        raise InvalidPayloadError("ticket_id must be UUID v4") from exc
    if parsed.version != 4:
        raise InvalidPayloadError("ticket_id must be UUID v4")

    ticket_number = payload.get("ticket_number")
    if type(ticket_number) is not int or ticket_number <= 0:
        raise InvalidPayloadError("ticket_number must be a positive integer")
    return chat_id, str(parsed), ticket_number


@dataclass(slots=True)
class BotEventHandler:
    """Perform business side-effects; transport handles deduplication and ack."""

    bot: object
    fsm: object
    api: object | None = None
    replacement_requested: bool = False

    redis: object | None = None  # Delivery results and broadcast ledger
    miniapp: object | None = None
    event_isolation: object | None = None

    async def __call__(self, event: BotEvent) -> None:
        if event.event_type not in {
            "ticket.taken",
            "ticket.escalated",
            "ticket.closed",
            "message.operator",
            "ticket.status_changed",
            "company.config_updated",
            "company.bot_replaced",
            "broadcast.requested",
        }:
            raise NotImplementedError(
                f"MQ business handler for {event.event_type} is not implemented"
            )

        if event.event_type == "broadcast.requested":
            if self.api is None or self.redis is None:
                raise RuntimeError("broadcast.requested requires API client and Redis")
            await send_broadcast(
                bot=self.bot,
                api=self.api,
                redis=self.redis,
                company_id=event.company_id,
                payload=event.payload,
                event_id=event.event_id,
            )
            return

        if event.event_type == "company.config_updated":
            if self.api is None:
                raise RuntimeError("company.config_updated requires an API client")
            await refresh_company_config(self.api, event.payload)
            return

        if event.event_type == "company.bot_replaced":
            validate_bot_replaced(event.payload)
            self.replacement_requested = True
            logger.info("Bot replacement requested for this company")
            return

        chat_id, ticket_id, ticket_number = _required_ticket(event.payload)
        keyboard = {"reply_markup": with_miniapp(self.miniapp, ticket_id=ticket_id)} if self.miniapp else {}

        if event.event_type == "ticket.status_changed":
            text = ticket_status_notification(event.payload, ticket_number)
            if text is not None:
                await self.bot.send_message(chat_id, text, **keyboard)
            return

        if event.event_type == "message.operator":
            if self.api is None or self.redis is None:
                raise RuntimeError("message.operator requires API client and Redis")
            await deliver_operator_message(
                bot=self.bot,
                api=self.api,
                payload=event.payload,
                event_id=event.event_id,
                chat_id=chat_id,
                redis=self.redis,
                company_id=event.company_id,
            )
            return

        if event.event_type == "ticket.taken":
            await self.bot.send_message(chat_id, texts.OPERATOR_CONNECTED, **keyboard)
            return

        if event.event_type == "ticket.escalated":
            await self.bot.send_message(chat_id, texts.TICKET_ESCALATED, **keyboard)
            return

        request_rating = event.payload.get("request_rating")
        if type(request_rating) is not bool:
            raise InvalidPayloadError("ticket.closed requires boolean request_rating")

        context = self.fsm.get_context(
            bot=self.bot, chat_id=chat_id, user_id=chat_id
        )
        if self.event_isolation is None:
            await self._close_ticket(context, chat_id, ticket_id, ticket_number, request_rating, keyboard)
        else:
            async with self.event_isolation.lock(context.key):
                await self._close_ticket(context, chat_id, ticket_id, ticket_number, request_rating, keyboard)

    async def _close_ticket(self, context, chat_id, ticket_id, ticket_number, request_rating, keyboard):
        if self.api is not None:
            current = await self.api.get_client_context(chat_id)
            active = current.get("active_ticket")
            pending = current.get("pending_rating")
            if active or (pending and pending.get("ticket_id") != ticket_id):
                # The close was overtaken by a reopen, another ticket or a newer rating.
                await apply_context(context, current)
                return
            request_rating = request_rating and bool(pending and pending.get("ticket_id") == ticket_id)
        data = await context.get_data()
        current_ticket_id = data.get("ticket_id")

        if current_ticket_id not in (None, ticket_id):
            logger.info("Ignoring delayed close event for an older FSM ticket")
            return

        if request_rating:
            sent = await self.bot.send_message(
                chat_id,
                texts.TICKET_CLOSED_CSAT,
                reply_markup=with_miniapp(self.miniapp, csat_keyboard(ticket_id), ticket_id),
            )
            await clear_preserving_pending(context)
            await context.set_state(BotState.CSAT_RATING)
            await context.update_data(
                pending_rating_ticket_id=ticket_id,
                pending_rating_ticket_number=ticket_number,
            )
            await remember_rating_prompt(context, sent, ticket_id)
            return

        await self.bot.send_message(chat_id, "Ваше обращение завершено.", **keyboard)
        if current_ticket_id == ticket_id:
            await clear_preserving_pending(context)
            await context.set_state(BotState.MAIN_MENU)