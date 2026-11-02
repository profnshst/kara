import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import websockets

from core.bridge import Bridge
from core.config import BRIDGE_HOST, BRIDGE_PORT


async def run() -> None:
    bridge = Bridge(BRIDGE_HOST, BRIDGE_PORT)
    task = asyncio.create_task(bridge.start())
    await asyncio.sleep(0.3)
    async with websockets.connect(f"ws://{BRIDGE_HOST}:{BRIDGE_PORT}") as ws:
        await bridge.send({"type": "state", "state": "thinking"})
        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=3))
        print("received:", msg)
        assert msg["state"] == "thinking"
        print("BRIDGE OK")
    task.cancel()


if __name__ == "__main__":
    asyncio.run(run())
