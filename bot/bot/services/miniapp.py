"""Company-specific, non-secret Telegram Mini App launch URLs."""

from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonDefault,
    MenuButtonWebApp,
    WebAppInfo,
)


@dataclass(frozen=True)
class MiniApp:
    base_url: str
    company_id: str

    @classmethod
    def from_settings(cls, settings):
        base = getattr(settings, "MINIAPP_BASE_URL", "").strip()
        if not base:
            return None
        parsed = urlsplit(base)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError("MINIAPP_BASE_URL must be an HTTPS origin without private parameters")
        return cls(base.rstrip("/"), str(UUID(settings.COMPANY_ID)))

    def url(self, ticket_id=None):
        target = f"{self.base_url}/mini/{self.company_id}"
        if ticket_id:
            target += f"?ticket={UUID(str(ticket_id))}"
        return target

    def button(self, ticket_id=None, *, text="Открыть приложение"):
        return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=self.url(ticket_id)))

    def keyboard(self, markup=None, ticket_id=None):
        rows = list(markup.inline_keyboard) if markup else []
        return InlineKeyboardMarkup(inline_keyboard=[*rows, [self.button(ticket_id, text="Продолжить в приложении" if ticket_id else "Открыть приложение")]])


def with_miniapp(miniapp, markup=None, ticket_id=None):
    return miniapp.keyboard(markup, ticket_id) if miniapp else markup


async def register_menu(bot, miniapp):
    button = (MenuButtonWebApp(text="Приложение", web_app=WebAppInfo(url=miniapp.url()))
              if miniapp else MenuButtonDefault())
    await bot.set_chat_menu_button(menu_button=button)
