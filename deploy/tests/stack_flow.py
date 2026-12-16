"""Run inside the Compose bot image via test-stack.sh. No Telegram requests."""
import asyncio
from datetime import UTC, datetime, timedelta

import aio_pika
import aiohttp
import httpx
from redis.asyncio import Redis

from bot.config import get_settings
from bot.services.api_client import build_api_client
from bot.services.mq_consumer import declare_topology
from bot.services.mq_events import parse_event


async def invite(admin, agent, role):
    code = (await agent.get("operator/connection-code")).raise_for_status().json()["code"]
    (await admin.post("company/staff/invite", json={"code": code, "role": role})).raise_for_status()
    pending = (await agent.get("operator/invitations/pending")).raise_for_status().json()
    (await agent.post(f"operator/invitations/{pending[0]['id']}/accept")).raise_for_status()


async def flow():
    settings = get_settings()
    bot = build_api_client(settings)
    async with Redis.from_url(settings.REDIS_URL.get_secret_value()) as redis:
        assert await redis.ping()
    async with (
        await aio_pika.connect(settings.RABBITMQ_URL.get_secret_value()) as broker,
        httpx.AsyncClient(base_url="http://proxy:8080/api/") as admin,
        httpx.AsyncClient(base_url="http://proxy:8080/api/") as agent,
        httpx.AsyncClient(base_url="http://proxy:8080/api/") as senior,
        aiohttp.ClientSession() as session,
    ):
        queue = await declare_topology(await broker.channel(), settings.COMPANY_ID, settings.mq_queue_name)
        for client, route, payload in [
            (admin, "login", {"login": "test-admin"}),
            (agent, "register", {"login": "test-agent", "fullName": "Agent", "role": "operator"}),
            (senior, "register", {"login": "test-senior", "fullName": "Senior", "role": "operator"}),
        ]:
            response = await client.post("auth/" + route, json={**payload, "password": "test-password"})
            client.headers["Authorization"] = "Bearer " + response.raise_for_status().json()["accessToken"]
        await invite(admin, agent, "operator_l1")
        await invite(admin, senior, "operator_l2")
        await bot.get_config()
        for name in ("schedule", "sla"):
            url = "company/" + name
            config = (await admin.get(url)).raise_for_status().json()
            if name == "sla":
                config = {k: v for k, v in config.items() if k.startswith(("frtLimit", "ttrLimit")) and v is not None}
            (await admin.put(url, json=config)).raise_for_status()
        faq = (await admin.post("company/faqs", json={"question": "When?", "answer": "Today"})).raise_for_status().json()
        url = "company/faqs/" + faq["id"]
        (await admin.put(url, json={"answer": "Tomorrow"})).raise_for_status()
        assert (await bot.get_faq(refresh=True))[0]["answer"] == "Tomorrow"
        (await admin.delete(url)).raise_for_status()
        assert not await bot.get_faq(refresh=True)
        await bot.register_client(12345, 12345, "client", "Test Client")
        async with session.ws_connect(
            "http://proxy:8080/ws", origin="http://proxy:8080",
            params={"token": agent.headers["Authorization"].split()[1]},
        ) as ws:
            ticket = await bot.create_ticket(12345, 12345, "client", "Test Client")
            tid = ticket["ticket_id"]
            async with asyncio.timeout(15):
                while (event := await ws.receive_json())["type"] != "ticket.created":
                    pass
                assert event["payload"]["ticket"]["id"] == tid
        await bot.send_message(tid, "text", "Hello", telegram_message_id=1)
        assert (await agent.get("tickets/queue/l1")).raise_for_status().json()[0]["id"] == tid
        path = f"tickets/{tid}/"
        (await agent.post(path + "assign")).raise_for_status()
        document = b"test attachment\n" * 70000
        response = await agent.post(path + "messages", data={"text": "Hi"},
                                    files={"files": ("test.txt", document, "text/plain")})
        reply = response.raise_for_status().json()
        file = reply["attachments"][0]
        downloaded = await agent.get("http://proxy:8080" + file["fileUrl"])
        assert downloaded.raise_for_status().content == document
        content, _, _ = await bot.download_attachment(f"/internal/bot/v1/attachments/{file['id']}/file")
        assert content == document
        await bot.report_delivery(reply["id"], True, telegram_message_id=2)
        (await agent.post(path + "wait-client")).raise_for_status()
        assert (await agent.get(path[:-1])).json()["status"] == "waiting_client"
        await bot.send_message(tid, "text", "More details", telegram_message_id=3)
        assert (await agent.get(path[:-1])).json()["status"] == "in_progress"
        (await agent.post(path + "close", json={})).raise_for_status()
        assert await bot.submit_rating(tid, 5)
        assert (await agent.get(path + "messages")).raise_for_status().json()
        assert (await agent.get("http://proxy:8080" + file["fileUrl"])).raise_for_status().content == document
        assert (await senior.get(path + "messages")).status_code == 403
        assert (await agent.post(path + "messages", json={"text": "closed"})).status_code in (403, 409)
        assert (await admin.get("tickets/archive")).raise_for_status().json()[0]["id"] == tid
        archived = (await agent.get("tickets/archive")).raise_for_status().json()
        assert archived[0]["id"] == tid and archived[0]["lastOperatorId"]
        assert (await agent.get("tickets/search")).status_code == 403
        events = set()
        async with asyncio.timeout(20):
            while not {"ticket.taken", "message.operator", "ticket.closed"} <= events:
                message = await queue.get(fail=False)
                if message is None:
                    await asyncio.sleep(.2)
                    continue
                async with message.process():
                    events.add(parse_event(message.body).event_type)
            while True:
                result = await admin.get(f"http://proxy:8080/analytics/v1/tickets/{tid}/sla")
                if result.is_success and result.json()["ticket_id"] == tid:
                    break
                await asyncio.sleep(.5)
        now = datetime.now(UTC)
        period = {"from": (now - timedelta(days=1)).isoformat(), "to": now.isoformat()}
        for endpoint in ("overview", "csat", "operators/stats", "timeseries"):
            params = dict(period)
            if endpoint == "timeseries":
                params.update(metric="tickets_created", granularity="day")
            result = await admin.get("http://proxy:8080/analytics/v1/" + endpoint, params=params)
            result.raise_for_status()
            if endpoint == "overview":
                assert result.json()["metrics"]["closed_tickets"] == 1
        escalated = await bot.create_ticket(54321, 54321, "other", "Other Client")
        second = escalated["ticket_id"]
        route = f"tickets/{second}/"
        (await agent.post(route + "assign")).raise_for_status()
        (await agent.post(route + "escalate", json={"reason": "Second line"})).raise_for_status()
        assert (await senior.get("tickets/queue/l2")).raise_for_status().json()[0]["id"] == second
        (await senior.post(route + "assign")).raise_for_status()
        (await senior.post(route + "close", json={})).raise_for_status()
        (await senior.get(route + "messages")).raise_for_status()
        assert (await agent.get(route + "messages")).status_code == 403
        for client, expected in [(agent, {tid}), (senior, {second}), (admin, {tid, second})]:
            tickets = (await client.get("tickets/archive")).raise_for_status().json()
            assert {ticket["id"] for ticket in tickets} == expected
        assert (await admin.get(f"tickets/{tid}")).json()["ratingScore"] == 5
        async with httpx.AsyncClient(base_url=admin.base_url) as other:
            account = await other.post("auth/register", json={
                "login": "other-admin", "password": "test-password", "fullName": "Other", "role": "admin",
            })
            other.headers["Authorization"] = "Bearer " + account.raise_for_status().json()["accessToken"]
            (await other.post("company", json={"name": "Other company"})).raise_for_status()
            login = await other.post("auth/login", json={"login": "other-admin", "password": "test-password"})
            other.headers["Authorization"] = "Bearer " + login.raise_for_status().json()["accessToken"]
            assert (await other.get("tickets/archive")).raise_for_status().json() == []
            assert (await other.get(f"tickets/{tid}")).status_code in (403, 404)
        key = {"Idempotency-Key": "fba2c391-7487-4eeb-b00d-49cc23667492"}
        body = {"messageText": "Test announcement"}
        campaign = (await admin.post("broadcasts", headers=key, json=body)).raise_for_status().json()
        cid = campaign["id"]
        assert (await admin.post("broadcasts", headers=key, json=body)).json()["id"] == cid
        recipients = await bot.get_broadcast_recipients(cid)
        assert len(recipients["items"]) == campaign["totalRecipients"] == 2
        await bot.report_broadcast_progress(cid, 1, 1, True)
        assert (await admin.get("broadcasts/" + cid)).json()["status"] == "completed"
        await bot.aclose()
        print("Passed: onboarding, bot HTTP, Redis, WebSocket, dialog, RabbitMQ, SLA and analytics")


asyncio.run(flow())
