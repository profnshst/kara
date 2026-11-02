# Kara — правила для агента, работающего в этой папке

Голосовой ассистент: Python-ядро `core/` + окно на Godot `preview/`, связаны локальным
WebSocket-мостом (`127.0.0.1:9876`).

**Сначала прочитай [HANDOFF.md](HANDOFF.md)** — там подробная передача: что сделано 02.11.2026,
какие решения приняты и почему, где грабли. Ниже — только обязательный минимум.

## Обязательное

* Python запускай только так: `F:\Кара\.venv\Scripts\python.exe` при `cwd=F:\Кара`
  и `PYTHONDONTWRITEBYTECODE=1`.
* Тесты: `.\.venv\Scripts\python.exe -m unittest discover -s tests -v` — должны быть зелёными
  (202 теста). Тесты обязаны использовать временный `KARA_DATA_DIR`; реальные
  `%LOCALAPPDATA%\Kara` и `.env` не трогать.
* Сборка: `pwsh -File build.ps1` (стенд → экспорт Godot → `scripts\verify_stage.ps1` → Inno Setup).
  Версия берётся из файла `VERSION` — не дублируй её.
* Правки в `preview/preview.gd` проверяй: `godot --headless --path F:\Кара --quit`
  (Godot 4.7.2, `D:\Tools\Godot\godot.exe`).
* Ключ API никогда не печатать и не логировать. Он в DPAPI (`core/secret.py`), в `.env` его быть
  не должно; мост требует заголовок `X-Kara-Token`.
* Не коммить `.env`, `history.json`, `settings.json`, `dist/`, `install/`, `installer/stage/` —
  они в `.gitignore`.

## Не делать

* Не добавлять кириллицу в `.env`, который генерирует установщик, без `SaveStringsToUTF8File`
  (Inno пишет cp1251, `python-dotenv` читает UTF-8 — приложение не стартует).
* Не удалять `installer/.gdignore` (иначе Godot сканирует стенд и тянет его в PCK).
* Не запускать приложение с глобальными хоткеями в автоматике (`keyboard.hook` перехватывает
  клавиатуру всей системы) — для проверок есть `--console` и `scripts/test_ws_client.gd`.
* Не возвращать `print` с пользовательским содержимым: логи только через `core/log.py`,
  содержимое — через `log.content()`.
* Не делать клавишу диалога глобальной (`keyboard.add_hotkey('c')` перехватит набор текста везде).
