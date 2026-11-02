"""Смоук-проверка модели и инструментов (реальная сеть, реальный ключ).

Запуск: .\\.venv\\Scripts\\python.exe scripts\\test_llm.py
Проверяет: доступность модели, память диалога, инструмент web_search,
инструмент set_reminder, очистку истории, настройки таймаутов клиента.
Тратит несколько коротких запросов к API — запускать осознанно.
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import log, paths
from core.config import SEARCH_MODEL, ZVENOAI_API_KEY, ZVENOAI_MODEL
from core.llm import Llm

log.setup()

HISTORY = paths.resolve("history.json")
failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print("  [%s] %s%s" % ("OK" if ok else "FAIL", name, (" — " + detail) if detail else ""))
    if not ok:
        failures.append(name)


def main() -> int:
    if not ZVENOAI_API_KEY:
        print("Ключ не найден ни в DPAPI, ни в окружении — проверка невозможна")
        return 2
    # Скрипт трогает историю диалога: сохраняем и возвращаем её на место.
    # Внимание: подменять KARA_DATA_DIR нельзя — ключ DPAPI лежит в каталоге данных,
    # и с другим каталогом он не найдётся.
    backup = HISTORY.read_bytes() if HISTORY.exists() else None
    try:
        return _run()
    finally:
        if backup is not None:
            HISTORY.write_bytes(backup)
        print("история пользователя восстановлена" if backup is not None else "истории не было")


def _run() -> int:
    print("Модель:", ZVENOAI_MODEL, "| поиск:", SEARCH_MODEL)
    llm = Llm()

    print("\n1) Клиент и таймауты")
    client = llm._client
    check("клиент создан", client is not None)
    check("таймаут 60 с", getattr(client, "timeout", None) == 60.0, str(getattr(client, "timeout", None)))
    check("повторов 2", getattr(client, "max_retries", None) == 2, str(getattr(client, "max_retries", None)))

    print("\n2) Обычный ответ")
    started = time.time()
    answer = llm.ask("Ответь одним словом: сколько будет два плюс два?")
    check("ответ получен", bool(answer.strip()), "%.1f с, %d симв." % (time.time() - started, len(answer)))
    print("     ответ:", answer.strip()[:80])

    print("\n3) Память диалога")
    llm.ask("Запомни: меня зовут Артём. Ответь коротко.")
    answer = llm.ask("Как меня зовут? Ответь одним словом.")
    check("имя удержано", "артём" in answer.lower(), answer.strip()[:60])

    print("\n4) Инструмент set_reminder")
    calls = []
    llm.reminder_tool = lambda args: calls.append(args) or "Напоминание установлено"
    answer = llm.ask("Поставь напоминание через 20 минут: проверить тест.")
    check("инструмент вызван", bool(calls), json.dumps(calls, ensure_ascii=False)[:120])
    if calls:
        minutes = float(calls[0].get("delay_minutes", 0) or 0)
        check("delay_minutes разобран", 19.0 <= minutes <= 21.0, "%.2f мин" % minutes)
        check("текст напоминания непустой", bool(str(calls[0].get("text") or "").strip()),
              repr(calls[0].get("text"))[:60])

    print("\n5) Инструмент web_search")
    answer = llm.ask("Какие сегодня главные новости? Ответь одной короткой фразой.")
    check("ответ после поиска", bool(answer.strip()), answer.strip()[:100])

    print("\n6) История")
    raw = HISTORY.read_text(encoding="utf-8")
    data = json.loads(raw)
    check("история записана", isinstance(data, list) and len(data) > 0, "%d сообщений" % len(data))
    check("без ключа в истории", "sk-" not in raw)
    check("не больше 80 сообщений", len(data) <= 80, str(len(data)))
    llm.clear_history()
    check("история очищена", json.loads(HISTORY.read_text(encoding="utf-8")) == [])

    print("\nИТОГ:", "всё в порядке" if not failures else "проблемы: " + ", ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
