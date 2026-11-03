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
* Не удалять `Lib` из `installer\stage\Kara\python\python312._pth`: там живёт tkinter, без него
  молча не открываются «Настройка…» и «API-ключ…» (`scripts\check_dialogs.ps1` это ловит).
* Хук мыши (`core/mousehook.py`): сначала `start()`, потом `set_button(4|5)` — иначе кнопка
  не заработает; в колбэке только `call_soon_threadsafe`, никакой работы.
* Адреса нельзя отдавать в `speak()` напрямую — только через `speech_text()`, иначе Кара
  прочитает URL вслух. Ссылки показывает `show_in_chat`, они кликабельны в окне диалога.
* При добавлении нового типа сообщения правь `CORE_TO_GUI` в `tests/test_protocol.py`.
* **Звук — только через `core/audio.py`.** Никогда не вызывай `sd.play()`/`sd.stop()`: глобальный
  `_last_callback` плюс остановка из другого потока дважды уронили ядро (`0xc0000005`).
  Все операции с потоками PortAudio — под `audio.AUDIO_LOCK`.
* Если Кара «пропала»: `logs\stderr.log`, `logs\faults.log`, `logs\watchdog.log`, журнал Windows
  (Application Error) и `%LOCALAPPDATA%\CrashDumps` → `scripts\analyze_crash_dump.py <dmp>`.
* Перед прогоном тестов убедись, что не висят старые процессы `python -m unittest` — осиротевший
  прогон блокирует следующие.
* Имя ассистента в распознавании: `core/stt.py` даёт `hotwords` + `initial_prompt` и **обязательно**
  прогоняет текст через `fix_name()`. Падежи (`Каре`, `Кару`, `Кары`) не нормализуй — это
  нормальные формы; новые ослышки добавляй в `NAME_TYPOS` целыми словами.
