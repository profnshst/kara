import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.bridge import Bridge
from core.config import BRIDGE_HOST, BRIDGE_PORT


async def run() -> None:
    bridge = Bridge(BRIDGE_HOST, BRIDGE_PORT)
    task = asyncio.create_task(bridge.start())
    await asyncio.sleep(0.4)
    for state in ["idle", "listening", "thinking", "talking", "idle"]:
        await bridge.send({"type": "state", "state": state})
        await asyncio.sleep(1.0)
    task.cancel()


if __name__ == "__main__":
    asyncio.run(run())
