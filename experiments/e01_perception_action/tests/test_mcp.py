"""Real MCP client over stdio. Needs `mcp`. Set UNITREE_ROBOTSKILLS_DIR to also check the official offline stub."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = os.environ.get("UNITREE_ROBOTSKILLS_DIR")
STUB = "skills/g1d-r1d-navigation/src/navi_agent/tools/stub_mcp_server.py"


def payload(result):
    return json.loads(result.content[0].text)


async def with_server(args, use):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    server = StdioServerParameters(command=sys.executable, args=args, cwd=str(ROOT), env=dict(os.environ))
    with open(os.devnull, "w") as quiet:
        async with stdio_client(server, errlog=quiet) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            return await use(session)


@unittest.skipUnless(importlib.util.find_spec("mcp"), "mcp is not installed")
class McpTests(unittest.TestCase):
    def ours(self, use):
        with tempfile.TemporaryDirectory() as folder:
            return asyncio.run(with_server(["-m", "e01", "mcp", "--log", f"{folder}/mcp.jsonl"], use))

    def test_stop_preempts_a_running_move(self):
        async def use(session):
            move = asyncio.create_task(session.call_tool("move", {"direction": "forward", "distance_m": 3.0}))
            await asyncio.sleep(0.6)
            t0 = time.monotonic()
            stopped = payload(await session.call_tool("stop", {}))
            moved = payload(await move)
            return stopped, moved, time.monotonic() - t0
        stopped, moved, seconds = self.ours(use)
        self.assertIsNotNone(stopped["cancelled"])
        self.assertEqual(moved["status"], "cancelled")
        self.assertLess(moved["moved_m"], 0.5)
        self.assertLess(seconds, 0.5)

    def test_no_tool_can_reset_a_latched_stop(self):
        async def use(session):
            return {t.name for t in (await session.list_tools()).tools}
        self.assertEqual(self.ours(use), {"move", "turn", "reach_until_contact", "retract", "stop", "get_status"})

    @unittest.skipUnless(UPSTREAM and importlib.util.find_spec("cv2"), "UNITREE_ROBOTSKILLS_DIR or opencv-python missing")
    def test_same_client_drives_the_official_stub_and_this_prototype(self):
        async def use(session):
            tools = {t.name: t.inputSchema for t in (await session.list_tools()).tools}
            out = [payload(await session.call_tool(n, a)) for n, a in (
                ("move", {"direction": "forward", "distance_m": 0.2}), ("turn", {"angle_deg": 30.0}),
                ("move", {"direction": "sideways", "distance_m": 0.2}), ("turn", {"angle_deg": 5.0}), ("stop", {}))]
            return tools, out
        theirs, their_results = asyncio.run(with_server([str(Path(UPSTREAM) / STUB)], use))
        ours, our_results = self.ours(use)
        for name in ("move", "turn", "stop", "get_status"):
            self.assertEqual(ours[name].get("properties"), theirs[name].get("properties"), name)
            self.assertEqual(ours[name].get("required"), theirs[name].get("required"), name)
        for a, b in zip(our_results, their_results):
            self.assertEqual(a["ok"], b["ok"])
        self.assertEqual([r.get("status") for r in our_results if r["ok"]], [r.get("status") for r in their_results if r["ok"]])
        self.assertAlmostEqual(our_results[0]["moved_m"], their_results[0]["moved_m"], delta=0.03)
        self.assertAlmostEqual(our_results[1]["turned_rad"], their_results[1]["turned_rad"], delta=0.05)


if __name__ == "__main__":
    unittest.main()
