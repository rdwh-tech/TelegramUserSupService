"""Post-MVP dispatch acceptance; use disposable Compose stack, no real Telegram."""
import asyncio
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import aio_pika
import httpx
from bot.config import get_settings
from bot.services.api_client import build_api_client
from bot.services.mq_consumer import EventConsumer, declare_topology
from bot.services.mq_events import parse_event
from bot.services.mq_handler import BotEventHandler
from redis.asyncio import Redis

from bot import texts


class TelegramRecorder:
    def __init__(self):
        self.messages = []

    async def send_message(self, chat_id, text, **_kwargs):
        self.messages.append((chat_id, text))
        return SimpleNamespace(message_id=len(self.messages))


async def request(client, method, path, **kwargs):
    response = await client.request(method, path, **kwargs)
    response.raise_for_status()
    return response.json()


async def wait_until(check, timeout=90):
    async with asyncio.timeout(timeout):
        while True:
            result = await check()
            if result:
                return result
            await asyncio.sleep(.5)


async def invite(admin, agent, role):
    code = (await request(agent, "GET", "operator/connection-code"))["code"]
    (await admin.post("company/staff/invite", json={"code": code, "role": role})).raise_for_status()
    pending = await request(agent, "GET", "operator/invitations/pending")
    response = await agent.post(f"operator/invitations/{pending[0]['id']}/accept")
    response.raise_for_status()


async def availability(agent, value):
    desk = await request(agent, "GET", "operator/dispatch")
    return await request(agent, "PUT", "operator/dispatch/availability", json={
        "availability": value, "version": desk["presence"]["version"],
    })


async def heartbeat(agents):
    while True:
        for agent in agents:
            await request(agent, "POST", "operator/dispatch/heartbeat")
        await asyncio.sleep(10)


async def offer(agent, ticket_id):
    async def check():
        desk = await request(agent, "GET", "operator/dispatch")
        current = desk["offer"]
        return current if current and current["ticketId"] == ticket_id else None
    return await wait_until(check)


async def decision(agent, current, action):
    return await request(agent, "POST", f"operator/offers/{current['id']}/{action}",
                         headers={"Idempotency-Key": str(uuid4())})


async def cancel_task(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def flow():
    settings = get_settings()
    telegram = TelegramRecorder()
    async with AsyncExitStack() as stack:
        api = build_api_client(settings)
        stack.push_async_callback(api.aclose)
        redis = await stack.enter_async_context(Redis.from_url(settings.REDIS_URL.get_secret_value()))
        broker = await stack.enter_async_context(await aio_pika.connect(settings.RABBITMQ_URL.get_secret_value()))
        channel = await broker.channel()
        queue = await declare_topology(channel, settings.COMPANY_ID, settings.mq_queue_name)
        admin, first, second, senior = [
            await stack.enter_async_context(httpx.AsyncClient(base_url="http://proxy:8080/api/"))
            for _ in range(4)
        ]
        for client, login, role in [(admin, "test-admin", None), (first, "dispatch-l1-a", "operator"),
                                    (second, "dispatch-l1-b", "operator"), (senior, "dispatch-l2", "operator")]:
            payload = {"login": login, "password": "test-password"}
            if role:
                payload.update(fullName=login, role=role)
            auth = await request(client, "POST", "auth/register" if role else "auth/login", json=payload)
            client.headers["Authorization"] = "Bearer " + auth["accessToken"]
        for agent, role in [(first, "operator_l1"), (second, "operator_l1"), (senior, "operator_l2")]:
            await invite(admin, agent, role)
            await availability(agent, "off_shift")

        # Configure the same test bot used by the local getMe/getFile fixture.
        await request(admin, "PUT", "company/bot", json={"botToken": "123456:dispatch_fixture_only"})
        settings_data = await request(admin, "GET", "company/dispatch")
        assert settings_data["offerSeconds"] == 45 and settings_data["skipLimit"] == 2
        await request(admin, "PUT", "company/dispatch", json={"mode": "auto", "version": settings_data["version"]})
        await availability(first, "available")
        worker = asyncio.create_task(heartbeat([first, second, senior]))
        stack.push_async_callback(cancel_task, worker)

        consumer = EventConsumer(company_id=settings.COMPANY_ID, queue_name=queue.name,
                                 redis=redis, handler=BotEventHandler(bot=telegram, fsm=None, api=api, redis=redis))
        events = []

        async def pump():
            async with queue.iterator() as iterator:
                async for message in iterator:
                    event = parse_event(message.body)
                    result = await consumer.process(channel, message)
                    if result:
                        events.append((event, message.body))
        receiver = asyncio.create_task(pump())
        stack.push_async_callback(cancel_task, receiver)

        chat_id = 12345
        await api.register_client(chat_id, chat_id, "dispatch-client", "Test Client", first_name="Test")
        ticket = await api.create_ticket(chat_id, chat_id, "dispatch-client", "Test Client", first_name="Test")
        ticket_id = ticket["ticket_id"]

        first_offer = await offer(first, ticket_id)
        await decision(first, first_offer, "skip")
        await availability(first, "off_shift")
        await availability(second, "available")
        second_offer = await offer(second, ticket_id)
        assert not telegram.messages, "A reserved ticket is not an assigned ticket"
        # The document is sent while an offer is outstanding; natural key stays stable.
        payload = {"ticket_id": ticket_id, "message_type": "document", "file_id": "test-file",
                   "file_name": "reservation.pdf", "mime_type": "application/pdf",
                   "file_size_bytes": 100, "telegram_message_id": 1}
        sent = await api.send_message(**payload)
        assert (await api.send_message(**payload))["message_id"] == sent["message_id"]
        assert (await api.get_active_ticket(chat_id))["ticket_id"] == ticket_id

        async def expired():
            desk = await request(second, "GET", "operator/dispatch")
            return desk["offer"] is None or desk["offer"]["id"] != second_offer["id"]

        await wait_until(expired, timeout=65)
        await availability(second, "off_shift")
        assert not telegram.messages, "Skip and expiry are invisible to the client"
        await availability(first, "available")

        async def expect(event_type, text, count, transition=None):
            async def check():
                matches = [(event, body) for event, body in events
                           if event.event_type == event_type and event.payload.get("ticket_id") == ticket_id
                           and (transition is None or (event.payload.get("old_status"), event.payload.get("new_status")) == transition)]
                return matches if len(matches) >= count else None
            matches = await wait_until(check)
            unique = {event.event_id for event, _ in matches}
            assert telegram.messages.count((chat_id, text)) >= len(unique)
            return matches[-1][1]

        await decision(first, await offer(first, ticket_id), "accept")
        body = await expect("ticket.taken", texts.OPERATOR_CONNECTED, 1)
        assert telegram.messages.count((chat_id, texts.OPERATOR_CONNECTED)) == 1
        await channel.default_exchange.publish(aio_pika.Message(body=body), routing_key=queue.name)

        async def duplicate_seen():
            return sum(event.event_id == parse_event(body).event_id for event, _ in events) == 2
        await wait_until(duplicate_seen)
        assert telegram.messages.count((chat_id, texts.OPERATOR_CONNECTED)) == 1
        history = await request(first, "GET", f"tickets/{ticket_id}/messages")
        [document] = [m for m in history if m["id"] == sent["message_id"]]
        [attachment] = document["attachments"]
        download = await first.get("http://proxy:8080" + attachment["fileUrl"])
        assert download.raise_for_status().content == b"%PDF-1.7" + b"0" * 92

        async def release():
            details = await request(admin, "GET", f"tickets/{ticket_id}")
            await request(admin, "POST", f"tickets/{ticket_id}/release",
                          headers={"Idempotency-Key": str(uuid4())},
                          json={"assignmentId": details["assignmentId"], "reason": "acceptance test"})

        returned = texts.TICKET_RETURNED_TO_QUEUE.format(ticket_number=ticket["ticket_number"])
        await release()
        await expect("ticket.status_changed", returned, 1, ("in_progress", "new"))
        await decision(first, await offer(first, ticket_id), "accept")
        await expect("ticket.taken", texts.OPERATOR_CONNECTED, 3)  # includes the replayed envelope
        assert telegram.messages.count((chat_id, texts.OPERATOR_CONNECTED)) == 2

        await availability(senior, "available")
        response = await first.post(f"tickets/{ticket_id}/escalate", json={"reason": "L2 test"})
        response.raise_for_status()
        await expect("ticket.escalated", texts.TICKET_ESCALATED, 1)
        await decision(senior, await offer(senior, ticket_id), "accept")
        await release()
        await expect("ticket.status_changed", returned, 1, ("in_progress", "in_progress"))
        await decision(senior, await offer(senior, ticket_id), "accept")
        response = await senior.post(f"tickets/{ticket_id}/wait-client")
        response.raise_for_status()
        await expect("ticket.status_changed", texts.TICKET_WAITING_CLIENT.format(ticket_number=ticket["ticket_number"]),
                     1, ("in_progress", "waiting_client"))
        await release()
        await expect("ticket.status_changed", returned, 1, ("waiting_client", "in_progress"))
        assert telegram.messages.count((chat_id, returned)) == 3
        await decision(senior, await offer(senior, ticket_id), "accept")
        await expect("ticket.taken", texts.OPERATOR_CONNECTED, 6)
        assert telegram.messages.count((chat_id, texts.OPERATOR_CONNECTED)) == 5
        # Wait for the independent SLA consumer before comparing its projection.
        report_url = "http://proxy:8080/analytics/v1/dispatch"
        now = datetime.now(UTC)
        period = {"from": (now - timedelta(hours=1)).isoformat(), "to": now.isoformat()}
        assert (await first.get(report_url, params=period)).status_code == 403

        async def projected():
            report = await request(admin, "GET", report_url, params=period)
            total = report["total"]
            return total if total["accepted"] >= 5 else None

        total = await wait_until(projected, timeout=30)
        assert (total["accepted"], total["skipped"], total["expired"]) == (5, 1, 1), total
        l2 = await request(admin, "GET", report_url, params={**period, "level": "l2"})
        assert l2["total"]["accepted"] == 3, l2

        # A third consecutive skip is rejected but the reservation remains usable.
        for index in range(3):
            uid = 23450 + index
            await api.register_client(uid, uid, f"client{uid}", "Limit Test")
            new = await api.create_ticket(uid, uid, f"client{uid}", "Limit Test")
            current = await offer(first, new["ticket_id"])
            if index < 2:
                await decision(first, current, "skip")
                continue
            rejected = await first.post(f"operator/offers/{current['id']}/skip",
                                        headers={"Idempotency-Key": str(uuid4())})
            assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "SKIP_LIMIT_REACHED"
            await decision(first, current, "accept")
            desk = await request(first, "GET", "operator/dispatch")
            assert desk["presence"]["skipsUsed"] == 0

        dlq = await channel.declare_queue(f"{queue.name}.dlq", passive=True)
        assert dlq.declaration_result.message_count == 0
        print("Dispatch flow passed: reserve, skip, expiry, document, L1/L2 release, replay, SLA, skip limit and DLQ")
        for task in (receiver, worker):
            task.cancel()
        await asyncio.gather(receiver, worker, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(flow())
