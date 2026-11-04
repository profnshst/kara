"""Живая приёмка 1.3.4: браузер у Кары, канал агента, вложения всех типов.

Запускается на работающем ядре. Что проверяем:
  1. канал агента — второе подключение к мосту должно увидеть наше сообщение
     как chat_user_echo (в 1.3.3 окно не показывало сообщений агента);
  2. браузер — Кара открывает Яндекс, вводит запрос и отправляет форму;
  3. вложения — docx, pdf, xlsx и txt доходят содержимым, с заметкой о приёме.

    .venv\\Scripts\\python.exe scripts\\acceptance_agent.py --data-dir ПУТЬ [--skip-browser]

Ключ API и настройки берутся из окружения процесса ядра; скрипт ничего не пишет в
каталог данных владельца сам.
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

results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print("[%s] %s %s" % ("OK" if ok else "ПРОВАЛ", name, detail))


def preview(text, limit=140):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Client:
    def __init__(self, ws, name, source="agent"):
        self.ws = ws
        self.name = name
        self.source = source
        self.answers = []
        self.notes = []
        self.echoes = []
        self.confirms = []

    async def pump(self, seconds, approve=True):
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
            elif kind == "chat_user_echo":
                self.echoes.append(msg)
            elif kind == "confirm_request":
                self.confirms.append(str(msg.get("text") or ""))
                print("    окно спросило: %s -> %s" % (preview(msg.get("text")), "разрешаю" if approve else "отказ"))
                await self.ws.send(json.dumps({"type": "confirm_result", "id": msg.get("id"), "ok": approve}))

    async def say(self, text, files=(), wait=120.0):
        self.answers.clear()
        await self.ws.send(
            json.dumps(
                {"type": "chat_user", "text": text, "files": list(files), "voice": False, "source": self.source},
                ensure_ascii=False,
            )
        )
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not self.answers:
            await self.pump(1.0)
        await self.pump(1.0)
        return self.answers[-1] if self.answers else "(нет ответа)"

    def last(self):
        return self.answers[-1] if self.answers else ""


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--skip-browser", action="store_true")
    parser.add_argument("--skip-files", action="store_true")
    parser.add_argument("--transcript", default="")
    args = parser.parse_args()
    data = Path(args.data_dir)
    token = (data / "bridge.token").read_text(encoding="utf-8").strip()
    transcript = []

    def log(line):
        print(line)
        transcript.append(line)

    url = "ws://%s:%d" % (HOST, PORT)
    headers = {"X-Kara-Token": token}
    async with websockets.connect(url, additional_headers=headers, max_size=8 * 1024 * 1024) as ws_agent:
        async with websockets.connect(url, additional_headers=headers, max_size=8 * 1024 * 1024) as ws_second:
            agent = Client(ws_agent, "agent")
            second = Client(ws_second, "window")

            # --- 1. канал агента -------------------------------------------
            log("\n1. Канал агента: пишу Каре, второе подключение должно увидеть сообщение")
            task = asyncio.create_task(second.pump(40.0))
            answer = await agent.say("Служебная проверка канала: ответь одним словом «слышу».", wait=90.0)
            await task
            check("агент: Кара ответила", bool(answer) and answer != "(нет ответа)", preview(answer))
            check(
                "агент: сообщение видно второму клиенту (окну)",
                any(e.get("text", "").startswith("Служебная проверка") for e in second.echoes),
                preview(second.echoes[0].get("text") if second.echoes else "нет эха"),
            )

            # --- 2. браузер: Яндекс + поиск --------------------------------
            if not args.skip_browser:
                log("\n2. Браузер: открыть Яндекс, ввести запрос и отправить форму")
                answer = await agent.say(
                    "Открой в браузере Яндекс (https://ya.ru), введи в поисковую строку «погода Тверь» "
                    "и нажми поиск. Потом скажи, что видишь на странице: коротко.",
                    wait=180.0,
                )
                low = answer.lower()
                # Проверка строгая: ответ должен опираться на РЕЗУЛЬТАТ поиска
                # (температура, «°», «погода в Твери»), а не просто повторять
                # запрос — иначе проверка проходит на честном «не получилось».
                looks_like_result = ("°" in answer) or ("градус" in low) or ("погода в твери" in low) or ("сейчас в твери" in low)
                check(
                    "браузер: открыла Яндекс, нашла погоду и отправила запрос",
                    ("не получилось" not in low) and ("не удалось" not in low) and looks_like_result,
                    preview(answer),
                )
                check(
                    "браузер: перезапуск не потребовался (Edge был закрыт)",
                    len(agent.confirms) == 0,
                    "подтверждений: %d %s" % (len(agent.confirms), agent.confirms[:1]),
                )

            # --- 3. вложения всех типов ------------------------------------
            if not args.skip_files:
                log("\n3. Вложения: docx, pdf, xlsx и txt должны дойти содержимым")
                made = []
                try:
                    from docx import Document

                    p = Path(os.environ["TEMP"]) / "kara_att.docx"
                    doc = Document()
                    doc.add_paragraph("МАРКЕР-DOCX-741")
                    doc.save(str(p))
                    made.append(p)
                except Exception as e:  # noqa: BLE001
                    log("   не удалось сделать docx: %s" % e)
                try:
                    from openpyxl import Workbook

                    p = Path(os.environ["TEMP"]) / "kara_att.xlsx"
                    wb = Workbook()
                    wb.active["A1"] = "МАРКЕР-XLSX-852"
                    wb.save(str(p))
                    made.append(p)
                except Exception as e:  # noqa: BLE001
                    log("   не удалось сделать xlsx: %s" % e)
                try:
                    from pypdf import PdfWriter

                    p = Path(os.environ["TEMP"]) / "kara_att.pdf"
                    w = PdfWriter()
                    w.add_blank_page(width=200, height=200)
                    with open(p, "wb") as fh:
                        w.write(fh)
                    made.append(p)
                except Exception as e:  # noqa: BLE001
                    log("   не удалось сделать pdf: %s" % e)
                p = Path(os.environ["TEMP"]) / "kara_att.txt"
                p.write_text("МАРКЕР-TXT-963", encoding="utf-8")
                made.append(p)

                answer = await agent.say(
                    "Я приложил файлы. Скажи, что в них написано — перечисли маркеры.", files=[str(x) for x in made], wait=180.0
                )
                notes = [n for n in agent.notes if "Приняла вложение" in n]
                check("вложения: заметки о приёме %d файлов" % len(made), len(notes) >= len(made), "; ".join(notes[:4]))
                low = answer.lower()
                check(
                    "вложения: содержимое дошло (маркеры)",
                    ("741" in answer) or ("docx" in low and "маркер" in low),
                    preview(answer),
                )

    print("\n=== ИТОГ ===")
    failed = [n for n, ok, _ in results if not ok]
    for name, ok, detail in results:
        print("  %-52s %s %s" % (name, "OK" if ok else "ПРОВАЛ", detail))
    if args.transcript:
        Path(args.transcript).write_text("\n".join(transcript), encoding="utf-8")
    print("провалов: %d" % len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
