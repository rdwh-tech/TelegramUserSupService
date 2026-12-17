import asyncio
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from bot.supervisor import Binding, Supervisor, run_worker


class SupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_add_refresh_and_stop_only_changed_workers(self):
        started = []
        stopped = []

        async def worker(binding):
            started.append(binding)
            try:
                await asyncio.Event().wait()
            finally:
                stopped.append(binding)

        supervisor = Supervisor(worker)
        first = Binding(str(uuid4()), "one", "service-one")
        second = Binding(str(uuid4()), "two", "service-two")
        renewed = Binding(first.company_id, "one", "new-session")
        await supervisor.reconcile([])
        await supervisor.reconcile([first])
        await supervisor.reconcile([first, second])
        await supervisor.reconcile([first, second])
        await asyncio.sleep(0)
        self.assertEqual(started, [first, second])
        await supervisor.reconcile([renewed, second])
        await asyncio.sleep(0)
        self.assertEqual(stopped, [first])
        self.assertEqual(started, [first, second, renewed])
        await supervisor.reconcile([])
        self.assertCountEqual(stopped, started)

    async def test_live_snapshot_after_startup_and_transient_errors(self):
        stop = asyncio.Event()
        binding = Binding(str(uuid4()), "test", "internal")
        client = AsyncMock()
        request = httpx.Request("GET", "http://local/v1/bindings")
        client.get.side_effect = [
            httpx.Response(200, json=[], request=request),
            httpx.Response(200, json=[vars(binding)], request=request),
            httpx.Response(503, request=request),
            httpx.Response(200, json=[], request=request),
        ]
        snapshots = []

        async def record(items):
            snapshots.append(items)
            if len(snapshots) == 3:
                stop.set()

        supervisor = Supervisor()
        supervisor.reconcile = record
        with patch.object(stop, "wait", new=AsyncMock()):
            await supervisor.watch(client, stop)
        self.assertEqual(snapshots, [[], [binding], [], []])

    async def test_child_credentials_only_passed_by_pipe(self):
        binding = Binding(str(uuid4()), "test-secret", "service-secret")
        process = AsyncMock()
        process.returncode = 1
        process.communicate.side_effect = asyncio.CancelledError
        with (
            patch("asyncio.create_subprocess_exec", return_value=process) as spawn,
            self.assertRaises(asyncio.CancelledError),
        ):
            await run_worker(binding)
        self.assertNotIn(binding.bot_token, str(spawn.call_args))
        self.assertNotIn(binding.service_token, str(spawn.call_args))
        self.assertIn(binding.bot_token.encode(), process.communicate.call_args.args[0])
