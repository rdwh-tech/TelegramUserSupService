"""Run via seed-demo.sh in the Compose bot container. No Telegram requests."""
import asyncio
import sys

import httpx

from bot.config import get_settings
from bot.services.api_client import build_api_client

BASE = "http://proxy:8080/api/"
PASSWORD = "Stand-Local-2026"


def post(client, route, **payload):
    return client.post(route, json=payload).raise_for_status()


def authenticate(client, login, name=None):
    data = {"login": "stand." + login, "password": PASSWORD}
    if name:
        role = "admin" if login == "admin" else "operator"
        data.update(role=role, fullName=name)
    response = post(client, "auth/register" if name else "auth/login", **data)
    client.headers["Authorization"] = "Bearer " + response.json()["accessToken"]


def accounts():
    with httpx.Client(base_url=BASE) as admin:
        authenticate(admin, "admin", "Анна Орлова")
        company = post(admin, "company", name="Северная лавка").json()["company"]
        authenticate(admin, "admin")
        for login, name, line in [
            ("l1", "Иван Соколов", "l1"),
            ("l2", "Мария Петрова", "l2"),
            ("chat", "Денис Котов", "l1"),
        ]:
            with httpx.Client(base_url=BASE) as agent:
                authenticate(agent, login, name)
                code = agent.get("operator/connection-code").raise_for_status().json()["code"]
                post(admin, "company/staff/invite", code=code, role="operator_" + line)
                invite = agent.get("operator/invitations/pending").raise_for_status().json()[0]
                post(agent, f"operator/invitations/{invite['id']}/accept")
        post(admin, "company/faqs", question="Как отследить заказ?",
             answer="Откройте раздел «Мои заказы» и выберите нужный заказ.")
        print(company["id"])


async def tickets():
    bot = build_api_client(get_settings())
    try:
        with httpx.Client(base_url=BASE) as first, httpx.Client(base_url=BASE) as chat:
            authenticate(first, "l1")
            authenticate(chat, "chat")
            cases = [
                ("Елена Власова", "Как вернуть товар?", "closed"),
                ("Олег Титов", "С карты дважды списали оплату.", "l2"),
                ("Вера Белова", "Курьер не приехал. Когда ждать доставку?", "waiting"),
                ("Антон Романов", "Можно изменить адрес доставки?", "new"),
                ("Дарья Егорова", "Промокод не применяется к заказу.", "new"),
            ]
            for index, (name, question, state) in enumerate(cases, 1):
                uid = 4000000000000000 + index
                ticket = await bot.create_ticket(uid, uid, f"stand_{index}", name)
                tid = ticket["ticket_id"]
                await bot.send_message(tid, "text", question, telegram_message_id=index)
                path = f"tickets/{tid}/"
                if state == "new":
                    continue
                agent = chat if state == "waiting" else first
                post(agent, path + "assign")
                if state == "l2":
                    post(agent, path + "escalate", reason="Проверить повторный платёж")
                    continue
                answer = ("Подскажите номер заказа." if state == "waiting"
                          else "Оформите возврат в карточке заказа в личном кабинете.")
                reply = post(agent, path + "messages", text=answer).json()
                await bot.report_delivery(reply["id"], True, telegram_message_id=100 + index)
                if state == "waiting":
                    post(agent, path + "wait-client")
                else:
                    post(agent, path + "close")
                    await bot.submit_rating(tid, 5)
    finally:
        await bot.aclose()
    print("Северная лавка • 5 обращений • stand.admin, stand.l1, stand.l2, stand.chat")


if sys.argv[1] == "accounts":
    accounts()
else:
    asyncio.run(tickets())
