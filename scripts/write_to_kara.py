"""Письмо Каре от разработчика через мост + протокол в UTF-8.

Мой клиент помечает сообщения source=agent, поэтому в её окне появляется строка
«Агент: …» (это и есть проверка канала). Запрос перезапуска Edge разрешаем: владелец
разрешил работать в своём профиле.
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

MESSAGE = """Привет, Кара! Это разработчик. Спасибо за подробный список — прошёл по нему:

1) критическую ошибку browser (AttributeError про _browser_restart_ok) исправил;
2) нашёл корень проблем с Edge: за Edge принимался процесс msedgewebview2 — это WebView2
(виджеты Windows, Teams, Office), он висит постоянно. Из-за него казалось, что Edge запущен,
и «перезапуск не удавался». Теперь определяется сам Edge;
3) канал агента: мои сообщения теперь видны у тебя в окне строкой «Агент: …»;
4) очистка документа умеет сохранять таблицы: clear="text";
5) вложения docx, pdf, xlsx и txt доходят содержимым, с заметкой «Приняла вложение»;
6) голос: если облако недоступно, говорю встроенным голосом Windows и возвращаюсь обратно,
когда оно оживёт.

Проверь, пожалуйста, браузер: открой Яндекс, введи «погода Тверь» и нажми поиск.
Перезапуск Edge разрешаю. Напиши, что получилось и что ещё мешает в работе."""


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--transcript", default="")
    parser.add_argument("--text", default=MESSAGE)
    parser.add_argument("--wait", type=float, default=300.0)
    args = parser.parse_args()
    data = Path(args.data_dir)
    token = (data / "bridge.token").read_text(encoding="utf-8").strip()

    lines = []

    def log(line):
        # Сначала пишем в протокол (UTF-8), потом печатаем: консоль Windows не
        # умеет печатать любые символы (полноширинные, эмодзи) и падала с
        # UnicodeEncodeError, теряя ответ Кары.
        lines.append(line)
        if args.transcript:
            Path(args.transcript).write_text("\n".join(lines), encoding="utf-8")
        try:
            print(line)
        except UnicodeEncodeError:
            print(line.encode("ascii", "replace").decode("ascii"))

    async with websockets.connect(
        "ws://127.0.0.1:9876",
        additional_headers={"X-Kara-Token": token},
        max_size=8 * 1024 * 1024,
    ) as ws:
        # Сначала вычитываем «залежавшиеся» сообщения прошлого хода: иначе на
        # письмо можно принять чужой ответ (так и вышло 04.11.2026 — в протокол
        # попадал ответ на предыдущий вопрос).
        drained = 0
        drain_deadline = time.monotonic() + 2.0
        while time.monotonic() < drain_deadline:
            try:
                await asyncio.wait_for(ws.recv(), timeout=0.5)
                drained += 1
            except asyncio.TimeoutError:
                continue
            except Exception:
                break
        if drained:
            log("(вычитано лишних сообщений: %d)" % drained)
        await ws.send(
            json.dumps(
                {"type": "chat_user", "text": args.text, "files": [], "voice": False, "source": "agent"},
                ensure_ascii=False,
            )
        )
        log("=== Агент: %s" % args.text)
        answer = None
        notes = []
        deadline = time.monotonic() + args.wait
        while time.monotonic() < deadline and answer is None:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
            except asyncio.TimeoutError:
                continue
            msg = json.loads(raw)
            kind = msg.get("type")
            if kind == "chat_assistant":
                answer = str(msg.get("text") or "")
            elif kind == "chat_note":
                notes.append(str(msg.get("text") or ""))
            elif kind == "confirm_request":
                # Перезапуск Edge владелец разрешил.
                log("    [окно] вопрос: %s -> разрешаю" % " ".join(str(msg.get("text")).split())[:100])
                await ws.send(json.dumps({"type": "confirm_result", "id": msg.get("id"), "ok": True}))
        log("\n=== Кара: %s" % (answer or "(нет ответа)"))
        if answer and ("<invoke" in answer or "DSML" in answer or "<parameter" in answer):
            log("!!! ВНИМАНИЕ: ответ Кары содержит разметку вызова инструмента")
            exit_code = 2
        else:
            exit_code = 0 if answer else 1
        if notes:
            log("=== заметки в окне: %s" % " | ".join(notes[:6]))
    if args.transcript:
        Path(args.transcript).write_text("\n".join(lines), encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
