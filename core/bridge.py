import asyncio
import json

import websockets


class Bridge:
    def __init__(self, host: str, port: int):
        self._host = host
        self._port = port
        self._clients: set = set()
        self.on_message = None

    async def start(self) -> None:
        async with websockets.serve(self._handler, self._host, self._port):
            await asyncio.Future()

    async def wait_client(self, timeout: float = 45.0) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if self._clients:
                return True
            await asyncio.sleep(0.5)
        return False

    async def _handler(self, ws) -> None:
        self._clients.add(ws)
        try:
            async for raw in ws:
                if self.on_message is None:
                    continue
                try:
                    payload = json.loads(raw)
                except Exception:
                    continue
                if isinstance(payload, dict):
                    try:
                        await self.on_message(payload)
                    except Exception as e:
                        print("Ошибка сообщения от окна:", e)
        finally:
            self._clients.discard(ws)

    async def send(self, payload: dict) -> None:
        if not self._clients:
            return
        data = json.dumps(payload, ensure_ascii=False)
        await asyncio.gather(
            *(c.send(data) for c in list(self._clients)), return_exceptions=True
        )
