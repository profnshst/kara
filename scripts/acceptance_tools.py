"""Живая приёмка инструментов Кары: память, возможности, документы, браузер.

Запускается на УЖЕ работающем ядре (dev или установленном) и говорит с ним через
мост. Каталог данных берётся из переменной KARA_DATA_DIR того процесса — скрипт
ничего не пишет в реальный каталог владельца.

Что проверяем (по эффекту, а не по словам модели):
  1. память      — «запомни …» → факт появляется в memory.md;
  2. возможности — «что ты умеешь» → в ответе есть перечисление возможностей;
  3. документ    — «создай документ Word …» → запрос подтверждения приходит в окно,
                   после разрешения файл появляется и читается обратно;
  4. чтение      — «прочитай файл …» → ответ опирается на содержимое документа;
  5. браузер     — «открой https://example.com …» → ответ знает заголовок страницы.

Запуск:
    set KARA_BRIDGE_TOKEN=...   (или токен из каталога данных)
    .venv\\Scripts\\python.exe scripts\\acceptance_tools.py [--data-dir ПУТЬ] [--skip-browser]

Скрипт НЕ печатает ключ API и содержимое переписки целиком — только результат
проверок и короткие выдержки.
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

PORT = int(os.getenv("KARA_BRIDGE_PORT", "9876") or 9876)
HOST = os.getenv("KARA_BRIDGE_HOST", "127.0.0.1") or "127.0.0.1"

results: list = []


class Api:
    """Тонкая обёртка над мостом: отправка сообщений и ожидание ответов."""

    def __init__(self, ws):
        self.ws = ws
        self.notes: list = []
        self.answers: list = []
        self.confirms: list = []

    async def pump(self, seconds: float, auto_allow: bool = True) -> None:
        """Читает сообщения ядра заданное время, отвечает на подтверждения."""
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
                self.confirms.append(msg)
                if auto_allow:
                    await self.ws.send(
                        json.dumps({"type": "confirm_result", "id": msg.get("id"), "ok": True})
                    )
                    print("    окно спросило: %s -> разрешила (авто)" % preview(msg.get("text")))

    async def ask(self, text: str, wait: float = 60.0) -> None:
        """Отправляет сообщение и ждёт ИМЕННО ответа Кары.

        Фиксированная пауза здесь не годится: инструменты выполняются внутри хода
        (запись в память, создание файла), и проверка эффекта сразу после паузы
        могла опередить саму запись.
        """
        await self.ws.send(json.dumps({"type": "chat_user", "text": text, "voice": False}))
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not self.answers:
            await self.pump(1.0)
        await self.pump(1.5)

    def last_answer(self) -> str:
        return self.answers[-1] if self.answers else ""


def preview(text, limit: int = 90) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print("[%s] %s %s" % ("OK" if ok else "ПРОВАЛ", name, detail))


def data_dir(args) -> Path:
    if args.data_dir:
        return Path(args.data_dir)
    env = os.getenv("KARA_DATA_DIR")
    if env:
        return Path(env)
    return Path(os.environ["LOCALAPPDATA"]) / "Kara"


def token_for(dir_path: Path) -> str:
    env = os.getenv("KARA_BRIDGE_TOKEN")
    if env:
        return env.strip()
    return (dir_path / "bridge.token").read_text(encoding="utf-8").strip()


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--skip-browser", action="store_true")
    args = parser.parse_args()
    data = data_dir(args)

    print("каталог данных: %s" % data)
    token = token_for(data)
    async with websockets.connect(
        "ws://%s:%d" % (HOST, PORT), additional_headers={"X-Kara-Token": token}, max_size=8 * 1024 * 1024
    ) as ws:
        api = Api(ws)

        # --- 1. память ------------------------------------------------------
        print("\n1. память: прошу запомнить факт")
        before = (data / "memory.md").read_text(encoding="utf-8") if (data / "memory.md").exists() else ""
        await api.ask("Запомни, пожалуйста: меня зовут Хозяин, и я предпочитаю краткие ответы.")
        memory = (data / "memory.md").read_text(encoding="utf-8") if (data / "memory.md").exists() else ""
        check(
            "память: факт записан",
            "Хозяин" in memory and memory != before,
            preview([line for line in memory.splitlines() if "Хозяин" in line] or memory),
        )
        check(
            "память: в окне видно, что запомнила",
            any("апомнила" in note for note in api.notes),
            preview(api.notes[-1] if api.notes else "нет заметок"),
        )
        check("память: ответила словами", bool(api.last_answer()), preview(api.last_answer()))

        # --- 2. возможности -------------------------------------------------
        print("\n2. возможности: спрашиваю, что она умеет")
        api.answers.clear()
        await api.ask("Что ты умеешь? Перечисли коротко своими словами.")
        answer = api.last_answer().lower()
        known = ["документ", "браузер", "памят", "напомин", "экран", "файл", "таблиц"]
        hits = [word for word in known if word in answer]
        check("возможности: перечислила не меньше трёх", len(hits) >= 3, "найдено: %s" % ", ".join(hits))

        # --- 3. создание документа -----------------------------------------
        print("\n3. документ: прошу создать файл Word")
        save_dir = Path.home() / "Documents" / "Кара"
        target = save_dir / "Проверка Кары.docx"
        if target.exists():
            target.unlink()
        api.confirms.clear()
        api.answers.clear()
        await api.ask(
            "Создай документ Word с именем «Проверка Кары.docx»: заголовок «Проверка», "
            "и абзац «Всё работает»."
        )
        made = target.exists()
        check("документ: файл создан", made, str(target))
        check("документ: окно спросило разрешение", bool(api.confirms), preview(api.confirms[0].get("text") if api.confirms else ""))
        if made:
            try:
                from docx import Document

                text = "\n".join(p.text for p in Document(str(target)).paragraphs)
                check("документ: внутри есть текст", "Всё работает" in text or "Проверка" in text, preview(text))
            except Exception as e:  # noqa: BLE001
                check("документ: читается обратно", False, e.__class__.__name__)

        # --- 4. чтение документа -------------------------------------------
        if made:
            print("\n4. чтение: прошу прочитать созданный файл")
            api.answers.clear()
            await api.ask("Прочитай файл «Проверка Кары.docx» и скажи, что в нём написано.")
            answer = api.last_answer().lower()
            check("чтение: опирается на содержимое", "всё работает" in answer or "все работает" in answer, preview(api.last_answer()))

        # --- 5. браузер -----------------------------------------------------
        if not args.skip_browser:
            print("\n5. браузер: прошу открыть страницу и назвать заголовок")
            api.answers.clear()
            await api.ask("Открой в браузере https://example.com и скажи, какой там заголовок страницы.", wait=60.0)
            answer = api.last_answer().lower()
            check("браузер: знает заголовок страницы", "example domain" in answer, preview(api.last_answer()))

    print("\n=== ИТОГ ===")
    failed = [name for name, ok, _ in results if not ok]
    for name, ok, detail in results:
        print("  %-45s %s %s" % (name, "OK" if ok else "ПРОВАЛ", detail))
    if failed:
        print("провалов: %d" % len(failed))
        return 1
    print("все проверки пройдены")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
