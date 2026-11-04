"""Разговор с Карой через мост: собираем её замечания и проверяем новое поведение.

Запускается на работающем ядре. Скрипт говорит с Карой как пользователь: просит
рассказать, что мешает, и вместе с ней делает документ — создать, потом дописать
в ТОТ ЖЕ файл (режим совместной работы), затем прочитать. Попутно проверяется,
что по просьбе пользователя действия идут без кнопок подтверждения.

    .venv\\Scripts\\python.exe scripts\\talk_to_kara.py --data-dir ПУТЬ
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import websockets  # noqa: E402

HOST = os.getenv("KARA_BRIDGE_HOST", "127.0.0.1") or "127.0.0.1"
PORT = int(os.getenv("KARA_BRIDGE_PORT", "9876") or 9876)

#: Протокол разговора пишем в файл сами: консоль Windows печатает кириллицу в
#: OEM-кодировке, и через конвейер расшифровка приходит мусором.
TRANSCRIPT = None


def say_both(speaker: str, text: str) -> None:
    line = "=== %s: %s" % (speaker, text)
    print(line)
    if TRANSCRIPT is not None:
        with open(TRANSCRIPT, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


class Chat:
    def __init__(self, ws):
        self.ws = ws
        self.answers = []
        self.notes = []
        self.confirms = []

    async def pump(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(self.ws.recv(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            except Exception:
                return
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            kind = msg.get("type")
            if kind == "chat_assistant":
                self.answers.append(str(msg.get("text") or ""))
            elif kind == "chat_note":
                self.notes.append(str(msg.get("text") or ""))
            elif kind == "confirm_request":
                # По просьбе пользователя подтверждений быть не должно: если
                # пришло — фиксируем и отвечаем «нет», чтобы не мешать разговору.
                self.confirms.append(str(msg.get("text") or ""))
                await self.ws.send(json.dumps({"type": "confirm_result", "id": msg.get("id"), "ok": False}))

    async def say(self, text: str, wait: float = 90.0) -> str:
        self.answers.clear()
        self.notes.clear()
        await self.ws.send(json.dumps({"type": "chat_user", "text": text, "files": [], "voice": False}, ensure_ascii=False))
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not self.answers:
            await self.pump(1.0)
        await self.pump(1.0)
        return self.answers[-1] if self.answers else "(нет ответа)"


async def main() -> int:
    global TRANSCRIPT
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--transcript", default="")
    args = parser.parse_args()
    if args.transcript:
        TRANSCRIPT = args.transcript
        with open(TRANSCRIPT, "w", encoding="utf-8") as fh:
            fh.write("Разговор с Карой (%s)\n\n" % time.strftime("%d.%m.%Y %H:%M"))
    data = Path(args.data_dir)
    token = (data / "bridge.token").read_text(encoding="utf-8").strip()

    async with websockets.connect(
        "ws://%s:%d" % (HOST, PORT),
        additional_headers={"X-Kara-Token": token},
        max_size=8 * 1024 * 1024,
    ) as ws:
        chat = Chat(ws)
        question = (
            "Привет, Кара! Это разработчик, я тебя дорабатываю. Расскажи коротко: что тебе мешает в работе? "
            "Что было неудобно за последние дни? Отвечай по пунктам, это попадёт в список доработок."
        )
        say_both("Я", question)
        say_both("Кара", await chat.say(question))

        question = (
            "Давай поработаем вместе над документом. Создай файл «Совместная работа.docx»: заголовок «План на день», "
            "и тело: «- Утренняя встреча», «- Разобрать почту». Сохрани в Документах."
        )
        say_both("Я", question)
        say_both("Кара", await chat.say(question))

        question = (
            "Теперь допиши в этот же файл ещё одну строку: «- Позвонить в сервис». Правь тот же файл, "
            "новый не создавай — мы работаем вместе над одним документом."
        )
        say_both("Я", question)
        say_both("Кара", await chat.say(question))

        question = "Прочитай этот файл и покажи, что в нём теперь написано."
        say_both("Я", question)
        say_both("Кара", await chat.say(question))

        question = "Открой в браузере https://example.com и скажи, какой там заголовок страницы."
        say_both("Я", question)
        say_both("Кара", await chat.say(question, wait=120.0))

        question = "Если я приложу файл в окне диалога, как ты это увидишь? Расскажи, что происходит с вложением."
        say_both("Я", question)
        say_both("Кара", await chat.say(question))

        say_both("служебное", "подтверждений за разговор: %d %s" % (len(chat.confirms), chat.confirms[:3]))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
