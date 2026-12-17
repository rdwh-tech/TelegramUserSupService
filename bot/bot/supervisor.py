"""One isolated aiogram process per connected company, managed inside Compose."""
import asyncio
import json
import logging
import os
import signal
import sys
from dataclasses import dataclass
from uuid import UUID

import httpx

log = logging.getLogger(__name__)


@dataclass(frozen=True, repr=False)
class Binding:
    company_id: str
    bot_token: str
    service_token: str


async def run_worker(binding: Binding):
    delay = 1
    while True:
        started = asyncio.get_running_loop().time()
        # A pipe keeps both credentials out of argv and the container environment.
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "bot.main", "--managed",
            stdin=asyncio.subprocess.PIPE,
        )
        try:
            await process.communicate(json.dumps(vars(binding)).encode())
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=8)
                except TimeoutError:
                    process.kill()
                    await process.wait()
        if asyncio.get_running_loop().time() - started > 60:
            delay = 1
        log.warning("Worker for %s stopped, retry in %ds", binding.company_id, delay)
        await asyncio.sleep(delay)
        delay = min(60, delay * 2)


class Supervisor:
    def __init__(self, worker=run_worker):
        self.worker = worker
        self.tasks = {}

    async def reconcile(self, bindings):
        desired = {b.company_id: b for b in bindings}
        stopping = []
        for company, (binding, task) in list(self.tasks.items()):
            if binding != desired.get(company) or task.done():
                task.cancel()
                stopping.append(task)
                del self.tasks[company]
        await asyncio.gather(*stopping, return_exceptions=True)
        for company, binding in desired.items():
            if company not in self.tasks:
                log.info("Starting Telegram worker for %s", company)
                self.tasks[company] = (binding, asyncio.create_task(self.worker(binding)))

    async def watch(self, client, stop):
        clock = asyncio.get_running_loop().time
        last_success = clock()
        try:
            while not stop.is_set():
                try:
                    response = await client.get("/v1/bindings")
                    rows = response.raise_for_status().json()
                    bindings = [Binding(str(UUID(row["company_id"])), row["bot_token"],
                                        row["service_token"]) for row in rows]
                except (httpx.HTTPError, ValueError, TypeError, KeyError) as error:
                    log.warning("Binding refresh failed (%s)", type(error).__name__)
                    if clock() - last_success >= 30:
                        await self.reconcile([])
                else:
                    last_success = clock()
                    await self.reconcile(bindings)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=5)
                except TimeoutError:
                    pass
        finally:
            await self.reconcile([])


async def main():
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    transport = httpx.AsyncHTTPTransport(uds=os.environ["BOT_RUNTIME_SOCKET"])
    async with httpx.AsyncClient(transport=transport, base_url="http://local", timeout=4) as client:
        await Supervisor().watch(client, stop)


if __name__ == "__main__":
    asyncio.run(main())
