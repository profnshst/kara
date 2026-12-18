"""Окно «Настройки…» с вкладками и всё, что раньше жило в меню трея.

Зачем: меню трея разрослось до 23 пунктов верхнего уровня, и владелец попросил
оставить шесть строк, а остальное убрать в окно настроек. Обработчики переехали
сюда целиком (не копии): tray.py остаётся тонким — иконка, шесть пунктов и вызов
этого окна.

Инвариант доступа: режим доступа меняет ТОЛЬКО человек — из вкладки «Доступ»
этого окна (или из настроек). Инструмента смены режима у модели нет и быть не
должно; это проверяется отдельным тестом и здесь не ослабляется.

Почему обработчики принимают (kara, loop): их зовут и кнопки окна, и тесты, и
(пока) старые вызовы. Ничего не копируем: одна функция — одно поведение.
"""

import asyncio
import gc
import queue
import threading
from pathlib import Path

from . import log, paths

_log = log.get("kara.settings")

#: Заголовок окна; он же идёт в диалоги ошибок.
WINDOW_TITLE = "Настройки — Кара"
#: Ползунки порогов голоса: шаг и границы (значения — косинусная близость).
THRESHOLD_STEP = 0.05
THRESHOLD_MIN = 0.05
THRESHOLD_MAX = 0.95
# --- голос: три ступени (task-98/99) --------------------------------------
#: Подписи режима голоса в окне. Значения — строго из core/config.py.
VOICE_MODE_LABELS = (
    ("off", "Только облачный голос"),
    ("fallback", "Автоматически: облако, при сбое — локальный клон"),
    ("always", "Только локальный голос (клон)"),
)
VOICE_MODE_BY_LABEL = {label: value for value, label in VOICE_MODE_LABELS}
VOICE_MODE_DEFAULT = "fallback"
#: Простой локального голоса по умолчанию, минуты (границы — как в config.py).
DEFAULT_VOICE_IDLE_MINUTES = 5
VOICE_IDLE_MIN_MINUTES = 1
VOICE_IDLE_MAX_MINUTES = 60
#: Что предлагаем в списке: любые минуты от 1 до 60 допустимы (config.py),
#: но выбирать «37» из списка на 60 строк неудобно — даём разумные ступени.
VOICE_IDLE_CHOICES = ("1", "2", "3", "5", "10", "15", "20", "30", "45", "60")
#: Движки локального голоса (значения — строго из core/config.py, порядок как у
#: LOCAL_VOICE_ENGINES: первым выбор владельца по слуху).
VOICE_ENGINE_LABELS = (
    ("f5-ru", "Красивый (F5) — выбран по слуху, медленнее"),
    ("xtts-v2", "Быстрый (XTTS)"),
)
VOICE_ENGINE_BY_LABEL = {label: value for value, label in VOICE_ENGINE_LABELS}
#: Значение по умолчанию — как в config.DEFAULTS (сверяется тестом).
VOICE_ENGINE_DEFAULT = "f5-ru"
#: Короткие подписи движка — для строки состояния компонента (там длинные
#: подписи списка не помещаются).
VOICE_ENGINE_SHORT = {"xtts-v2": "XTTS (быстрый)", "f5-ru": "F5 (красивый)"}


def voice_engine_short(value) -> str:
    """Короткое имя движка из /health для строки состояния."""
    text = str(value or "").strip().lower()
    return VOICE_ENGINE_SHORT.get(text, text or "неизвестен")


def voice_engine_label(value) -> str:
    """Подпись движка для списка в окне (непонятное — как значение по умолчанию)."""
    text = str(value or "").strip().lower()
    for engine, label in VOICE_ENGINE_LABELS:
        if engine == text:
            return label
    return dict(VOICE_ENGINE_LABELS)[VOICE_ENGINE_DEFAULT]


def _idle_minutes(value) -> int:
    """Минуты простоя из настроек: непонятное значение — по умолчанию."""
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return DEFAULT_VOICE_IDLE_MINUTES
    return min(max(minutes, VOICE_IDLE_MIN_MINUTES), VOICE_IDLE_MAX_MINUTES)


# --- скорость и тембр локального голоса (task-110) -------------------------
#: Что предлагаем в списке скоростей (значения — из core/config.py, все
#: проверены на целостность фраз). Своё число из файла в список добавляем.
VOICE_SPEED_CHOICES = ("0.80", "0.85", "0.90", "0.95", "1.00", "1.10")
VOICE_SPEED_DEFAULT = 0.85
VOICE_SPEED_MIN = 0.5
VOICE_SPEED_MAX = 1.5
#: Тембры (эталоны) компонента с понятными подписями.
VOICE_TIMBRE_LABELS = (
    ("even", "Ровный"),
    ("energetic", "Энергичный"),
    ("calm", "Мягкий (спокойный)"),
    ("question", "С вопросительной интонацией"),
    ("moderate", "Умеренный"),
)
VOICE_TIMBRE_BY_LABEL = {label: value for value, label in VOICE_TIMBRE_LABELS}
VOICE_TIMBRE_DEFAULT = "energetic"

# --- след источников: «откуда взято» (task-119) -----------------------------
#: Сколько источников показывать по просьбе. Границы те же, что проверяет
#: core/config.py (1..5): список в окне не даёт выйти за них мышью.
SOURCES_DEPTH_CHOICES = ("1", "2", "3", "4", "5")
SOURCES_DEPTH_MIN = 1
SOURCES_DEPTH_MAX = 5
#: Потолок хранения следа, дней. Владелец потребовал потолок отдельно, поэтому
#: в списке только разумные сроки, а максимум (365) — граница core/config.py.
SOURCES_KEEP_DAY_CHOICES = (7, 14, 30, 90, 365)
SOURCES_KEEP_DAYS_MIN = 1
SOURCES_KEEP_DAYS_MAX = 365


def voice_speed_value(value) -> float:
    """Скорость из настроек: число в границах компонента, иначе по умолчанию."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return VOICE_SPEED_DEFAULT
    if number <= 0:
        return VOICE_SPEED_DEFAULT
    return round(min(max(number, VOICE_SPEED_MIN), VOICE_SPEED_MAX), 2)


def voice_speed_text(value) -> str:
    """Как показывать скорость в списке: «0.85» (две цифры после точки)."""
    return "%.2f" % voice_speed_value(value)


def voice_timbre_label(value) -> str:
    """Подпись тембра. Неизвестное имя показываем как есть — окно не ломаем."""
    text = str(value or "").strip().lower()
    if not text:
        return dict(VOICE_TIMBRE_LABELS)[VOICE_TIMBRE_DEFAULT]
    for name, label in VOICE_TIMBRE_LABELS:
        if name == text:
            return label
    return text


def voice_timbre_value(text) -> str:
    """Обратный перевод: подпись из списка → имя эталона (или само имя)."""
    raw = str(text or "").strip()
    if raw in VOICE_TIMBRE_BY_LABEL:
        return VOICE_TIMBRE_BY_LABEL[raw]
    known = [name for name, _label in VOICE_TIMBRE_LABELS]
    low = raw.lower()
    if low in known:
        return low
    return VOICE_TIMBRE_DEFAULT


def voice_mode_label(value) -> str:
    """Подпись для текущего значения настройки (непонятное — как «автоматически»)."""
    text = str(value or "").strip().lower()
    for mode, label in VOICE_MODE_LABELS:
        if mode == text:
            return label
    return dict(VOICE_MODE_LABELS)[VOICE_MODE_DEFAULT]


def local_voice_status(directory=None, port=None, timeout: float = 1.5) -> str:
    """Строка о локальном голосе для настроек: понятно человеку, без падений.

    Смотрит папку компонента и, если он есть, спрашивает /health по loopback с
    коротким таймаутом. Никогда не бросает: необязательный компонент не должен
    ломать окно настроек.
    """
    try:
        from .tts import LOCAL_VOICE_TOKEN, LocalVoice

        client = LocalVoice(directory or None, port)
        folder = client.directory
        if not folder.is_dir():
            return (
                "не установлен (папки voice-local нет). "
                "Как поставить — в её README.md рядом с папкой."
            )
        if not (folder / LOCAL_VOICE_TOKEN).is_file():
            return "папка есть, но нет token.txt — компонент не готов"
        if not client.available():
            return (
                "установлен, но нет своего python/venv — служба не запустится "
                "(нужен KARA_LOCAL_VOICE_PYTHON или venv в папке)"
            )
        health = client.health(timeout=timeout)
        if health.get("ok"):
            loaded = health.get("loaded")
            # Что показывает служба: движок, темп и тембр (task-107/110). Чего нет
            # в /health (старая сборка) — просто не пишем.
            parts = []
            engine = str(health.get("engine") or "").strip()
            if engine:
                parts.append("движок: %s" % voice_engine_short(engine))
            speed = health.get("speed")
            if isinstance(speed, (int, float)):
                parts.append("темп %.2f" % float(speed))
            reference = str(health.get("reference_name") or "").strip()
            if reference:
                parts.append("тембр: %s" % voice_timbre_label(reference))
            tail = (", " + ", ".join(parts)) if parts else ""
            if loaded is True:
                return "установлен, служба запущена, модель загружена" + tail
            if loaded is False:
                return (
                    "установлен, служба запущена, модель загрузится при первом обращении"
                    + tail
                )
            return "установлен, служба запущена" + tail
        return "установлен, служба остановлена"
    except Exception as e:  # noqa: BLE001 — окно важнее диагностики компонента
        _log.debug("Состояние локального голоса не проверено: %s", e.__class__.__name__)
        return "не удалось проверить (компонент необязательный — Кара работает и без него)"


#: Пояснение на вкладке «Доступ»: режим говорит про ЗАПИСЬ, чтение свободно везде.
ACCESS_NOTE = (
    "Читать Кара может где угодно: любой точный путь на любом диске, а файл по имени "
    "ищет инструмент поиска по всем локальным дискам.\n"
    "Режим здесь — про ЗАПИСЬ: «только чтение» писать не даёт, в остальных режимах Кара "
    "пишет в рабочую папку, а вне неё каждый раз спрашивает разрешение.\n"
    "Закрыты навсегда (разрешение не помогает): устройства, профили голоса, служебные "
    "файлы Кары и запись в системные места — Windows, Program Files, корень диска.\n"
    "Вопрос подтверждения Кара показывает САМА: панель «Разрешить/Отмена» открывается "
    "поверх всех окон и ждёт нажатия — искать её не надо. Кара не обещает этот вопрос "
    "голосом и не может ни отменить его, ни выключить."
)


# --- единственный владелец Tk (аварии 21.11.2026) -------------------------
# Tcl/Tk НЕ потокобезопасен, а объекты Tk с циклами ссылок уничтожает сборщик
# мусора — в любом потоке. Живые аварии: поток хука мыши делал сборку мусора,
# рядом стоял поток Tk с mainloop, и процесс падал в tcl86t.dll (0x80000003).
# Поэтому правило простое: Tk трогает ТОЛЬКО этот выделенный поток.
#   * простые диалоги (сообщение, «да/нет», ввод ключа) — вообще без Tk (Win32);
#   * окно настроек создаётся, крутит mainloop и уничтожается в этом потоке;
#   * задания из чужих потоков кладутся в очередь и Tk не касаются.
_tk_jobs: "queue.Queue" = queue.Queue()
_tk_thread = None
_tk_busy = False
_tk_lock = threading.Lock()


def tk_busy() -> bool:
    """Идёт ли mainloop: пока окно открыто, второго корня Tk не создаём."""
    with _tk_lock:
        return _tk_busy


def tk_thread_name() -> str:
    """Имя потока-владельца Tk (для проверок и журнала)."""
    return _tk_thread.name if _tk_thread is not None else ""


def submit_to_tk(func, wait: bool = False, timeout: float = None) -> bool:
    """Просит поток Tk выполнить задание. Из чужого потока Tk не трогаем.

    False — поток занят открытым окном (mainloop): это предохранитель вместо
    второго корня Tk, а не ошибка.
    """
    if tk_busy():
        _log.info("Поток Tk занят окном — задание пропущено")
        return False
    done = threading.Event() if wait else None
    _tk_jobs.put((func, done))
    _ensure_tk_thread()
    if done is not None:
        done.wait(timeout)
    return True


def _ensure_tk_thread() -> None:
    """Поднимает поток-владелец Tk, если его нет.

    start() вызывается ВНЕ замка: в проверках threading.Thread подменяют
    синхронным, и тогда поток-владелец выполняется прямо здесь — если бы замок
    был удержан, он ждал бы его же и тест повис бы навсегда.
    """
    global _tk_thread
    with _tk_lock:
        if _tk_thread is not None and _tk_thread.is_alive():
            return
        thread = threading.Thread(target=_tk_worker, name="kara-tk", daemon=True)
        _tk_thread = thread
    thread.start()


def _tk_worker() -> None:
    """Поток-владелец Tk: выполняет задания по одному.

    Пока задание выполняется (например, окно крутит mainloop), поток занят, и
    второй корень Tk не создаётся (см. tk_busy). Когда очередь пуста, поток
    завершается — следующий запрос поднимет его снова. Так Tk никогда не
    трогают из чужого потока, а циклы виджетов собираются здесь же.
    """
    global _tk_thread
    while True:
        try:
            job = _tk_jobs.get(timeout=0.2)
        except queue.Empty:
            with _tk_lock:
                if _tk_jobs.empty():
                    _tk_thread = None
                    return
            continue
        if job is None:
            with _tk_lock:
                _tk_thread = None
            return
        func, done = job
        try:
            func()
        except Exception as e:  # noqa: BLE001 — задание не должно убивать поток Tk
            _log.exception("Задание окна завершилось ошибкой")
            message_box(WINDOW_TITLE, "Не получилось выполнить: %s" % e)
        finally:
            if done is not None:
                done.set()
            # ВАЖНО: сборку мусора здесь НЕ зовём. Если окно успел создать другой
            # поток (так делают проверки и scripts/check_dialogs.ps1), сборка
            # циклов Tk в этом потоке уронит процесс с «Tcl_AsyncDelete: async
            # handler deleted by the wrong thread». Циклы собирает тот поток,
            # который создал окно — см. open_settings_window.


def message_box(title: str, text: str) -> None:
    """Сообщение пользователю средствами Win32 — без Tk: он не потокобезопасен."""
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, text, title, 0x00040030)  # TOPMOST|WARNING
    except Exception:
        _log.warning("Не удалось показать сообщение «%s»: %s", title, text)


def ask_yes_no(title: str, text: str) -> bool:
    """Подтверждение пользователя перед необратимым действием.

    Только Win32: раньше здесь создавался отдельный корень Tk из чужого потока,
    а это прямой путь к падению в tcl86t.dll. Если спросить не вышло — отвечаем
    «нет»: удалять профиль голоса или память молча, «раз не спросили», нельзя.
    """
    try:
        import ctypes

        flags = 0x00000004 | 0x00000020 | 0x00040000  # YESNO | ICONQUESTION | TOPMOST
        return ctypes.windll.user32.MessageBoxW(0, text, title, flags) == 6  # IDYES
    except Exception as e:  # noqa: BLE001 — без Win32 диалога нет
        _log.warning("Диалог подтверждения недоступен: %s", e.__class__.__name__)
        return False


def run_guarded(name: str, func, *args) -> None:
    """Выполняет обработчик окна в потоке Tk и не глотает ошибки молча.

    Раньше здесь запускался НОВЫЙ поток на каждый обработчик — и окно настроек
    с mainloop оказывалось в одном из них, а диалоги создавали Tk в других.
    Теперь все задания окна идут в единственный поток Tk (см. выше).
    """

    def runner() -> None:
        try:
            func(*args)
        except Exception as e:  # noqa: BLE001 — нужен любой сбой обработчика
            _log.exception("Обработчик «%s» завершился ошибкой", name)
            message_box("Кара — %s" % name, "Не получилось выполнить: %s" % e)

    if not submit_to_tk(runner):
        _log.info("Обработчик «%s» не запущен: поток Tk занят окном", name)


def _settings_unavailable(error) -> None:
    _log.warning("Окно настроек недоступно: %s", error)
    message_box(
        WINDOW_TITLE,
        "Не удалось открыть окно настроек: в этой сборке нет tkinter.\n"
        "Клавиши, громкость и доступ можно задать в settings.json "
        "(каталог данных Kara).\n\nТехническая причина: %s" % error,
    )


def note(kara, loop, text: str) -> None:
    """Короткая заметка в окно диалога (как делали пункты трея)."""
    bridge = getattr(kara, "bridge", None)
    if bridge is None or loop is None:
        return

    async def sender() -> None:
        await bridge.send({"type": "chat_note", "text": text})

    asyncio.run_coroutine_threadsafe(sender(), loop)


def _autostart_enabled() -> bool:
    try:
        from .tray import autostart_enabled

        return bool(autostart_enabled())
    except Exception as e:  # noqa: BLE001 — без реестра окно всё равно открывается
        _log.warning("Автозапуск недоступен: %s", e.__class__.__name__)
        return False


def _set_autostart(value: bool) -> None:
    try:
        from .tray import set_autostart

        set_autostart(bool(value))
        _log.info("Автозапуск: %s", "включён" if value else "выключен")
    except Exception as e:  # noqa: BLE001
        _log.warning("Автозапуск не переключился: %s", e.__class__.__name__)


# --- обработчики, переехавшие из трея ------------------------------------

def do_clear_history(kara, loop) -> None:
    """Чистит историю диалога в потоке цикла — без гонок с текущим ходом."""

    async def clear() -> None:
        try:
            await asyncio.to_thread(kara.llm.clear_history)
        except Exception as e:  # noqa: BLE001
            _log.warning("Не удалось очистить историю: %s", e)
            return
        await kara.bridge.send(
            {"type": "chat_note", "text": "История диалога очищена."}
        )

    asyncio.run_coroutine_threadsafe(clear(), loop)


def do_show_memory(kara, loop) -> None:
    """Показывает, что Кара помнит: список уходит в окно диалога."""

    async def show() -> None:
        try:
            from . import memory as memory_mod

            facts = memory_mod.facts()
        except Exception as e:  # noqa: BLE001 — память не должна ронять окно
            _log.warning("Память недоступна: %s", e.__class__.__name__)
            facts = []
        if not facts:
            text = "Пока ничего важного не запоминала."
        else:
            text = "\n".join("- %s" % fact for fact in facts)
        await kara.bridge.send(
            {
                "type": "chat_show",
                "title": "Что Кара помнит",
                "text": text,
                "links": [],
            }
        )

    asyncio.run_coroutine_threadsafe(show(), loop)


def do_clear_memory(kara, loop) -> None:
    """Чистит долгосрочную память (файл memory.md).

    Подтверждение спрашиваем ЗДЕСЬ, а не в кнопке окна: иначе любой новый
    вызывающий (пункт меню, плагин, будущая правка) обошёл бы вопрос и стёр
    память молча. Пустая память вопроса не требует — сразу говорим об этом.
    """
    try:
        from . import memory as memory_mod

        facts = memory_mod.facts()
    except Exception as e:  # noqa: BLE001 — память не должна ронять окно
        _log.warning("Память недоступна: %s", e.__class__.__name__)
        facts = []
    if not facts:
        note(kara, loop, "Память и так пуста — чистить нечего.")
        return
    if not ask_yes_no(
        WINDOW_TITLE,
        "Очистить долгосрочную память Кары?\n\nЗаписей: %d. Отменить это будет нельзя."
        % len(facts),
    ):
        return

    async def clear() -> None:
        try:
            await asyncio.to_thread(memory_mod.clear)
        except Exception as e:  # noqa: BLE001
            _log.warning("Не удалось очистить память: %s", e.__class__.__name__)
            return
        await kara.bridge.send(
            {"type": "chat_note", "text": "Долгосрочная память очищена."}
        )

    asyncio.run_coroutine_threadsafe(clear(), loop)


def do_clear_sources(kara, loop) -> None:
    """Стирает след источников («откуда взято»).

    Подтверждение спрашиваем ЗДЕСЬ, а не в кнопке окна: иначе любой новый
    вызывающий (пункт меню, плагин, будущая правка) обошёл бы вопрос и стёр след
    молча — так же сделано у «Очистить память». Пустой след вопроса не требует.
    """
    try:
        from . import sources as sources_mod

        limit = int(getattr(sources_mod, "MAX_RECORDS", 500))
        records = len(sources_mod.recent(limit=limit))
    except Exception as e:  # noqa: BLE001 — след не должен ронять окно
        _log.warning("След источников недоступен: %s", e.__class__.__name__)
        records = 0
    if records <= 0:
        note(kara, loop, "След источников и так пуст — стирать нечего.")
        return
    if not ask_yes_no(
        WINDOW_TITLE,
        "Стереть след источников?\n\nЗаписей: %d. Кара перестанет помнить, "
        "откуда взято сказанное. Отменить это будет нельзя." % records,
    ):
        return

    async def clear() -> None:
        try:
            await asyncio.to_thread(sources_mod.clear)
        except Exception as e:  # noqa: BLE001
            _log.warning("Не удалось стереть след источников: %s", e.__class__.__name__)
            return
        await kara.bridge.send({"type": "chat_note", "text": "След источников стёрт."})

    asyncio.run_coroutine_threadsafe(clear(), loop)


def do_show_problems(kara, loop) -> None:
    """Показывает журнал отказов инструментов (problems.md)."""

    async def show() -> None:
        try:
            path = paths.resolve("problems.md")
            text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        except Exception as e:  # noqa: BLE001
            _log.warning("Журнал проблем недоступен: %s", e.__class__.__name__)
            text = ""
        body = text.strip() or "Пока отказов не было."
        await kara.bridge.send(
            {"type": "chat_show", "title": "Журнал проблем Кары", "text": body, "links": []}
        )

    asyncio.run_coroutine_threadsafe(show(), loop)


def do_show_journal(kara, loop) -> None:
    """Журнал действий: его собирает ядро (kara.show_journal)."""
    shower = getattr(kara, "show_journal", None)
    if callable(shower):
        shower()
    else:  # без ядра показываем пустое окно, а не молчим
        async def show() -> None:
            await kara.bridge.send(
                {
                    "type": "chat_show",
                    "title": "Журнал действий Кары",
                    "text": "Журнал недоступен.",
                    "links": [],
                }
            )

        asyncio.run_coroutine_threadsafe(show(), loop)


def workdir_of(kara) -> str:
    """Текущая рабочая папка для показа в окне.

    Окно настроек должно собираться и на заглушке ядра (так его проверяют
    тесты), поэтому спрашиваем ядро аккуратно, а при неудаче показываем то, что
    записано в настройках.
    """
    getter = getattr(kara, "_workdir", None)
    if callable(getter):
        try:
            return str(getter())
        except Exception as e:  # noqa: BLE001
            _log.debug("Рабочая папка недоступна: %s", e.__class__.__name__)
    settings = getattr(kara, "settings", None) or {}
    return str(settings.get("workdir") or "")


def apply_workdir(kara, path: str) -> str:
    """Сохраняет рабочую папку и сразу отдаёт её диспетчеру инструментов.

    Рабочая папка — только место для файлов пользователя. Смена папки ничего не
    переносит и не удаляет: прежняя остаётся как есть, а память и история Кары
    лежат в служебной папке ядра и этой правкой не затрагиваются. Возвращает
    фактический путь: недоступную папку ядро заменит на папку по умолчанию.
    """
    kara.settings["workdir"] = str(path or "").strip()
    try:
        from .config import save_settings

        save_settings(kara.settings)
    except Exception as e:  # noqa: BLE001
        _log.warning("Рабочая папка не сохранилась: %s", e.__class__.__name__)
    directory = workdir_of(kara)
    dispatcher = getattr(kara, "_dispatcher", None)
    if dispatcher is not None:
        try:
            # Диспетчеру отдаём путь как Path — так же, как это делает ядро.
            dispatcher.ctx.workdir = Path(directory)
        except Exception as e:  # noqa: BLE001
            _log.warning("Рабочая папка не передана инструментам: %s", e.__class__.__name__)
    _log.info("Рабочая папка Кары: %s", directory)
    return directory


def set_access_mode(kara, loop, mode: str) -> None:
    """Переключение доступа — ТОЛЬКО человеком (окно настроек), не моделью."""
    from .tools.registry import MODE_TITLES

    kara.settings["access_mode"] = mode
    try:
        from .config import save_settings

        save_settings(kara.settings)
    except Exception as e:  # noqa: BLE001
        _log.warning("Не удалось сохранить режим доступа: %s", e.__class__.__name__)
    title = MODE_TITLES.get(mode, mode)
    _log.info("Режим доступа Кары: %s", title)
    note(kara, loop, "Доступ изменён: %s." % title)


def do_toggle_outside(kara, loop) -> None:
    """Разрешение выходить за рабочую папку — переключает только человек."""
    value = not bool(kara.settings.get("allow_outside_paths"))
    kara.settings["allow_outside_paths"] = value
    try:
        from .config import save_settings

        save_settings(kara.settings)
    except Exception as e:  # noqa: BLE001
        _log.warning("Не удалось сохранить разрешение: %s", e.__class__.__name__)
    dispatcher = getattr(kara, "_dispatcher", None)
    if dispatcher is not None:
        dispatcher.ctx.allow_outside = value
    _log.info("Выход за рабочую папку: %s", "разрешён" if value else "запрещён")
    note(
        kara,
        loop,
        "Выход за рабочую папку %s."
        % ("разрешён (подтверждение всё равно спрошу)" if value else "запрещён"),
    )


# --- голос ----------------------------------------------------------------

def voice_module():
    """Модуль распознавания голоса или None: без него кнопки не падают."""
    try:
        from . import voice_id

        return voice_id
    except Exception as e:  # noqa: BLE001 — голос необязателен для окна
        _log.warning("Модуль голоса недоступен: %s", e.__class__.__name__)
        return None


def voice_instance(kara):
    """Тот же объект VoiceId, что у ядра: движок не должен грузиться дважды."""
    getter = getattr(kara, "voice_id_instance", None)
    if callable(getter):
        try:
            return getter()
        except Exception as e:  # noqa: BLE001
            _log.warning("Объект голоса недоступен: %s", e.__class__.__name__)
            return None
    module = voice_module()
    try:
        return module.VoiceId() if module is not None else None
    except Exception as e:  # noqa: BLE001
        _log.warning("Объект голоса не создался: %s", e.__class__.__name__)
        return None


def save_setting(kara, field: str, value) -> None:
    """Сохраняет одну настройку и сразу пишет её на диск.

    Галочки применяются на месте (как автозапуск): отдельная кнопка «Сохранить»
    для них не нужна, а после закрытия окна значение уже в settings.json.
    """
    kara.settings[field] = value
    try:
        from .config import save_settings

        save_settings(kara.settings)
    except Exception as e:  # noqa: BLE001
        _log.warning("Настройка %s не сохранилась: %s", field, e.__class__.__name__)


def apply_avatar_mode(kara, loop) -> None:
    """Просит ядро отдать окну режим аватара — без перезапуска Кары.

    Галочка «Кара исчезает сама…» меняет настройку, но саму Кару переключает
    окно: ядро шлёт ему команду mode. Вызов явный (не через handle_gui): ядро не
    должно получать неизвестный тип сообщения, а контракт протокола проверяется
    по исходникам (tests/test_protocol.py).
    """
    sender = getattr(kara, "send_avatar_mode", None)
    if not callable(sender) or loop is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(sender(), loop)
    except Exception as e:  # noqa: BLE001 — настройка не важнее работы окна
        _log.warning("Режим окна не применён: %s", e.__class__.__name__)


def _confirm_sound_on(kara) -> bool:
    """Галочка «Звук при запросе разрешения»: по умолчанию включена.

    Мусор в значении считаем включённым — так же, как ядро
    (Kara._confirm_sound_enabled): одна логика на окно и на звук, иначе галочка
    показывала бы одно, а звук делал другое.
    """
    from .config import as_flag

    settings = getattr(kara, "settings", None)
    if not isinstance(settings, dict):
        return True
    value = as_flag(settings.get("confirm_sound", True))
    return True if value is None else bool(value)


def save_sources_setting(kara, field: str, value) -> bool:
    """Сохраняет настройку следа источников и сразу пишет её на диск.

    Мусор не принимаем: значение проверяет тот же apply_settings из core/config,
    что и при загрузке (глубина 0/99, срок 0/999 не пройдут), и в файл попадает
    только принятое. Применение — на месте, без перезапуска Кары: следующий ход
    читает настройки заново (core/sources._settings).
    """
    from .config import apply_settings, save_settings

    merged, errors = apply_settings({field: value}, dict(kara.settings or {}))
    if errors or field not in merged:
        _log.warning(
            "Настройка следа %s не принята: %s",
            field,
            errors.get(field, "неизвестное поле"),
        )
        return False
    kara.settings[field] = merged[field]
    try:
        save_settings(kara.settings)
    except Exception as e:  # noqa: BLE001 — настройка не важнее открытого окна
        _log.warning("Настройка следа %s не сохранилась: %s", field, e.__class__.__name__)
        return False
    return True


def sources_setting_int(kara, field: str, low: int, high: int) -> int:
    """Текущее целое из настроек; мусор и значения вне границ — умолчание.

    Окно должно показывать то же, что примет проверка (core/config.py): если в
    настройках оказалось 0/99/999, показываем умолчание, а не мусор.
    """
    from .config import DEFAULTS

    default = int(DEFAULTS.get(field, low))
    try:
        value = int((kara.settings or {}).get(field, default))
    except (TypeError, ValueError):
        return default
    if low <= value <= high:
        return value
    return default


def save_voice_setting(kara, field: str, value) -> None:
    """Сохраняет одну настройку голоса и сразу применяет её к модулю."""
    kara.settings[field] = value
    try:
        from .config import save_settings

        save_settings(kara.settings)
    except Exception as e:  # noqa: BLE001
        _log.warning("Настройка голоса не сохранилась: %s", e.__class__.__name__)
    apply = getattr(kara, "apply_voice_settings", None)
    if callable(apply):
        apply()


def voice_threshold_defaults() -> tuple:
    """Умолчания порогов: у модуля голоса, иначе из настроек (не литералы)."""
    from .config import DEFAULTS

    low = float(DEFAULTS.get("voice_threshold_low", 0.45))
    high = float(DEFAULTS.get("voice_threshold_high", 0.60))
    module = voice_module()
    if module is not None:
        low = float(getattr(module, "DEFAULT_LOW", low))
        high = float(getattr(module, "DEFAULT_HIGH", high))
    return low, high


def apply_thresholds(kara, low, high) -> str:
    """Проверяет и применяет пороги голоса. Возвращает текст ошибки или "".

    Проверка одна на всех: диапазон и «нижний < верхний» — через apply_settings
    из config.py, чтобы окно и файл настроек не разошлись.
    """
    try:
        bottom = round(float(low), 2)
        top = round(float(high), 2)
    except (TypeError, ValueError):
        return "Пороги должны быть числами."
    if not (THRESHOLD_MIN <= bottom < top <= THRESHOLD_MAX):
        return "Пороги: нижний меньше верхнего, оба в диапазоне %.2f…%.2f." % (
            THRESHOLD_MIN,
            THRESHOLD_MAX,
        )
    from .config import apply_settings, save_settings

    merged, errors = apply_settings(
        {"voice_threshold_low": bottom, "voice_threshold_high": top}, kara.settings
    )
    if errors:
        return " ".join(str(value) for value in errors.values())
    kara.settings = merged
    try:
        save_settings(merged)
    except Exception as e:  # noqa: BLE001
        _log.warning("Пороги не сохранились: %s", e.__class__.__name__)
    apply = getattr(kara, "apply_voice_settings", None)
    if callable(apply):
        apply()
    _log.info("Пороги голоса: %.2f / %.2f", bottom, top)
    return ""


def do_toggle_voice(kara, loop) -> None:
    """Узнавать хозяина по голосу (галочка)."""
    value = not bool(kara.settings.get("voice_id_enabled", True))
    save_voice_setting(kara, "voice_id_enabled", value)
    _log.info("Узнавать хозяина по голосу: %s", "включено" if value else "выключено")
    note(kara, loop, "Узнавать хозяина по голосу: %s." % ("включено" if value else "выключено"))


def do_toggle_ignore(kara, loop) -> None:
    """Реагировать только на хозяина (галочка)."""
    value = not bool(kara.settings.get("ignore_other_voices", False))
    save_voice_setting(kara, "ignore_other_voices", value)
    _log.info("Реагировать только на хозяина: %s", value)
    note(
        kara,
        loop,
        "Реагировать только на хозяина: %s." % ("включено" if value else "выключено"),
    )


def do_show_voices(kara, loop) -> None:
    """Кто записан и где лежат файлы профилей."""
    lines = []
    module = voice_module()
    instance = voice_instance(kara) if module is not None else None
    if module is None or instance is None:
        lines.append("Распознавание голоса недоступно.")
    else:
        try:
            items = instance.profiles()
        except Exception as e:  # noqa: BLE001
            _log.warning("Профили голоса не читаются: %s", e.__class__.__name__)
            items = []
        if items:
            for record in items:
                lines.append(
                    "- %s: %d записей, создан %s"
                    % (record["name"], record["samples"], record["created"][:16])
                )
        else:
            lines.append("Голоса ещё не записаны.")
        try:
            low, high = instance.thresholds()
            lines.append("")
            lines.append("Пороги: свой от %.2f, чужой ниже %.2f." % (high, low))
        except Exception:  # noqa: BLE001 — без порогов список всё равно полезен
            pass
    lines.append(
        "Узнавать хозяина: %s, реагировать только на хозяина: %s."
        % (
            "включено" if bool(kara.settings.get("voice_id_enabled", True)) else "выключено",
            "включено" if bool(kara.settings.get("ignore_other_voices", False)) else "выключено",
        )
    )
    lines.append("")
    lines.append("Файлы профилей: %s" % (paths.DATA_DIR / "voice"))
    text = "\n".join(lines)

    async def show() -> None:
        await kara.bridge.send(
            {
                "type": "chat_show",
                "title": "Голосовые профили",
                "text": text,
                "links": [],
            }
        )

    asyncio.run_coroutine_threadsafe(show(), loop)


def do_forget_voices(kara, loop) -> None:
    """Забыть профили — только после подтверждения пользователя."""

    def worker() -> None:
        instance = voice_instance(kara)
        if instance is None:
            message_box("Кара — голос", "Распознавание голоса недоступно.")
            return
        try:
            names = [record["name"] for record in instance.profiles()]
        except Exception as e:  # noqa: BLE001
            _log.warning("Профили голоса не читаются: %s", e.__class__.__name__)
            names = []
        if not names:
            note(kara, loop, "Записанных голосов нет — забывать нечего.")
            return
        if not ask_yes_no(
            "Кара — голос",
            "Забыть голосовые профили: %s?\n\nФайлы профилей будут удалены, "
            "записать голос заново можно в любой момент." % ", ".join(names),
        ):
            return
        results = []
        for name in names:
            try:
                results.append(str(instance.forget(name)))
            except Exception as e:  # noqa: BLE001
                _log.warning("Профиль не удалился: %s", e.__class__.__name__)
        _log.info("Голосовые профили удалены: %d", len(results))
        note(kara, loop, " ".join(results) or "Профили голоса удалены.")

    threading.Thread(target=worker, daemon=True).start()


# --- фоновые задачи и плагины --------------------------------------------

def do_show_tasks(kara, loop) -> None:
    """Что Кара делает в фоне: список задач и счётчики."""
    text = ""
    getter = getattr(kara, "background_stats_text", None)
    if callable(getter):
        try:
            text = str(getter() or "")
        except Exception as e:  # noqa: BLE001 — кнопка не должна падать
            _log.warning("Состояние задач не собралось: %s", e.__class__.__name__)
    if not text:
        text = "Фоновых задач нет."

    async def show() -> None:
        await kara.bridge.send(
            {"type": "chat_show", "title": "Фоновые задачи", "text": text, "links": []}
        )

    asyncio.run_coroutine_threadsafe(show(), loop)


def do_show_subagents(kara, loop) -> None:
    """Короткие агенты для длинных задач: кто работал и чем закончил."""
    text = ""
    getter = getattr(kara, "subagent_stats_text", None)
    if callable(getter):
        try:
            text = str(getter() or "")
        except Exception as e:  # noqa: BLE001 — кнопка не должна падать
            _log.warning("Состояние субагентов не собралось: %s", e.__class__.__name__)
    if not text:
        text = "Субагентов не запускала."

    async def show() -> None:
        await kara.bridge.send(
            {"type": "chat_show", "title": "Субагенты", "text": text, "links": []}
        )

    asyncio.run_coroutine_threadsafe(show(), loop)


def do_open_plugins(kara, loop) -> None:
    """Открывает папку плагинов: туда владелец кладёт свои инструменты.

    Плагины — это код с правами Кары, поэтому папку показываем явно, а не ищем
    её в недрах каталога данных: владелец должен видеть, что подключает.
    """
    try:
        import os

        from .tools import plugins

        path = plugins.plugin_dir()
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))  # noqa: S606 — открываем только свой каталог
        _log.info("Открыта папка плагинов")
    except Exception as e:  # noqa: BLE001 — кнопка не должна падать
        _log.warning("Папка плагинов не открылась: %s", e.__class__.__name__)
        note(kara, loop, "Папка плагинов не открылась (%s)." % e.__class__.__name__)


# --- окно с вкладками -----------------------------------------------------

def _build_general_tab(frame, kara, loop):
    """Вкладка «Общие»: клавиши, мышь, громкость, автозапуск, API-ключ.

    Возвращает функцию сохранения — её зовёт кнопка внизу окна.
    """
    import tkinter as tk
    from tkinter import messagebox, ttk

    from .config import (
        CHAT_KEY_LETTERS,
        LANGUAGE_CHOICES,
        LANGUAGES,
        MODEL_CHOICES,
        MOUSE_PTT_LABELS,
        MOUSE_PTT_VALUES,
        apply_settings,
        resolve_language,
        resolve_model,
    )

    cur = dict(kara.settings)

    # Галочка «не спрашивать разрешение»: владелец разрешает запись в открытый
    # документ заранее, и Кара пишет сразу (просьба 03.12.2026). Сохраняем сразу
    # при щелчке — как пороги голоса, без общей кнопки «Сохранить».
    ask_var = tk.BooleanVar(value=bool(cur.get("confirm_live_edit", True)))

    def on_ask_toggle() -> None:
        from .config import apply_settings, save_settings

        merged, errors = apply_settings(
            {"confirm_live_edit": bool(ask_var.get())}, kara.settings
        )
        if errors:
            _log.warning("Настройка подтверждения не сохранилась: %s", errors)
            return
        kara.settings = merged
        try:
            save_settings(merged)
        except Exception as e:  # noqa: BLE001
            _log.warning("Настройка подтверждения не сохранилась: %s", e.__class__.__name__)
        _log.info(
            "Спрашивать разрешение на запись в открытый документ: %s",
            "да" if ask_var.get() else "нет",
        )

    ttk.Checkbutton(
        frame,
        text="Спрашивать разрешение на запись в открытый документ",
        variable=ask_var,
        command=on_ask_toggle,
    ).grid(row=99, column=0, columnspan=2, sticky="w", pady=(10, 2))

    # Подключение Harness: сложные многошаговые задачи уходят скрытому движку.
    harness_var = tk.BooleanVar(value=bool(cur.get("harness_enabled", False)))

    def on_harness_toggle() -> None:
        from .config import apply_settings, save_settings

        merged, errors = apply_settings(
            {"harness_enabled": bool(harness_var.get())}, kara.settings
        )
        if errors:
            _log.warning("Настройка Harness не сохранилась: %s", errors)
            return
        kara.settings = merged
        try:
            save_settings(merged)
        except Exception as e:  # noqa: BLE001
            _log.warning("Настройка Harness не сохранилась: %s", e.__class__.__name__)
        from . import harness as harness_mod

        if not harness_var.get():
            note(kara, loop, "Harness отключён.")
        elif harness_mod.available():
            note(kara, loop, "Harness подключён.")
        else:
            note(kara, loop, "Harness включён, но движок не найден: %s." % harness_mod.missing_reason())

    ttk.Checkbutton(
        frame,
        text="Подключить Harness (сложные задачи)",
        variable=harness_var,
        command=on_harness_toggle,
    ).grid(row=100, column=0, columnspan=2, sticky="w", pady=(2, 2))

    # Автообновление с GitHub (просьба владельца 15.12.2026).
    auto_update_var = tk.BooleanVar(value=bool(cur.get("auto_update", True)))

    def on_auto_update_toggle() -> None:
        from .config import apply_settings, save_settings

        merged, errors = apply_settings(
            {"auto_update": bool(auto_update_var.get())}, kara.settings
        )
        if errors:
            _log.warning("Настройка обновлений не сохранилась: %s", errors)
            return
        kara.settings = merged
        try:
            save_settings(merged)
        except Exception as e:  # noqa: BLE001
            _log.warning("Настройка обновлений не сохранилась: %s", e.__class__.__name__)
        note(
            kara,
            loop,
            "Обновления с GitHub: включены." if auto_update_var.get()
            else "Обновления с GitHub: выключены.",
        )

    ttk.Checkbutton(
        frame,
        text="Обновляться автоматически с GitHub",
        variable=auto_update_var,
        command=on_auto_update_toggle,
    ).grid(row=101, column=0, columnspan=2, sticky="w", pady=(2, 2))

    fkeys = ["F%d" % i for i in range(1, 13)]
    letters = [c.upper() for c in CHAT_KEY_LETTERS]
    mouse_labels = [MOUSE_PTT_LABELS[4], MOUSE_PTT_LABELS[5], MOUSE_PTT_LABELS[0]]
    rows = [
        ("Голос (удерживать)", "ptt_key", fkeys),
        ("Показать экран", "see_hotkey", fkeys),
        ("Объяснить буфер", "clip_hotkey", fkeys),
        ("Диалог (в окне Кары)", "chat_key", letters),
        ("Микрофон мышью", "ptt_mouse", mouse_labels),
    ]

    vars_ = {}
    for i, (label, field, values) in enumerate(rows):
        ttk.Label(frame, text=label + ":").grid(row=i, column=0, sticky="w", pady=4)
        if field == "ptt_mouse":
            try:
                initial = MOUSE_PTT_LABELS[int(cur.get(field, 0) or 0)]
            except (KeyError, TypeError, ValueError):
                initial = MOUSE_PTT_LABELS[0]
        else:
            initial = str(cur.get(field, "")).upper()
        var = tk.StringVar(value=initial)
        ttk.Combobox(
            frame, textvariable=var, values=values, state="readonly", width=12
        ).grid(row=i, column=1, sticky="e", pady=4)
        vars_[field] = var

    row = len(rows)
    ttk.Label(
        frame,
        text="Кнопки 4 и 5 — это боковые кнопки мыши («назад»/«вперёд»);\n"
             "если они заняты в браузере, оставьте «Выкл».",
        foreground="#666666",
        justify="left",
    ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 0))
    row += 1

    # Язык общения и интерфейса (просьба владельца 16.12.2026: «добавить выбор
    # языка (русский/английский), Кару сделать двуязычной»).
    lang_labels = [LANGUAGES[code] for code in LANGUAGE_CHOICES]
    lang_by_label = {LANGUAGES[code]: code for code in LANGUAGE_CHOICES}
    language_var = tk.StringVar(value=LANGUAGES.get(resolve_language(cur), LANGUAGES["ru"]))
    ttk.Label(frame, text="Язык / Language:").grid(row=96, column=0, sticky="w", pady=(10, 4))
    ttk.Combobox(
        frame, textvariable=language_var, values=lang_labels, state="readonly", width=30
    ).grid(row=96, column=1, sticky="w", pady=(10, 4))
    ttk.Label(
        frame,
        text="Язык ответов Кары, распознавания речи и голоса",
        foreground="#666666",
        justify="left",
    ).grid(row=96, column=2, sticky="w", padx=(8, 0), pady=(10, 4))

    # Модель Кары (просьба владельца 01.12.2026): DeepSeek, GLM или Kimi.
    # Значение применяется сразу при сохранении — перезапуск не нужен.
    ttk.Label(frame, text="Модель Кары:").grid(row=row, column=0, sticky="w", pady=(10, 4))
    model_by_label = {label: value for value, label in MODEL_CHOICES}
    label_by_value = {value: label for value, label in MODEL_CHOICES}
    current_model = resolve_model(cur)
    model_labels = list(model_by_label)
    if current_model not in label_by_value:
        # Модель задана строкой в .env и её нет в списке: выбор владельца не
        # теряем — показываем идентификатор отдельным пунктом.
        model_labels.append(current_model)
    model_var = tk.StringVar(value=label_by_value.get(current_model, current_model))

    #: Модель для многошаговых задач (мультивыбор из того же списка): раньше
    #: настройка менялась только правкой settings.json — аудит 05.12.2026.
    complex_labels = ["как основная"] + model_labels
    complex_var = tk.StringVar(
        value=label_by_value.get(str(cur.get("model_complex") or ""), "как основная")
    )
    ttk.Combobox(
        frame, textvariable=model_var, values=model_labels, state="readonly", width=30
    ).grid(row=row, column=1, sticky="w", pady=(10, 4))
    ttk.Label(frame, text="Модель для сложных задач:").grid(row=98, column=0, sticky="w", pady=4)
    ttk.Combobox(
        frame, textvariable=complex_var, values=complex_labels, state="readonly", width=30
    ).grid(row=98, column=1, sticky="e", pady=4)
    reasoning_labels = ["как в .env", "low", "medium", "high", "max"]
    reasoning_var = tk.StringVar(value=str(cur.get("reasoning_effort") or "") or "как в .env")
    ttk.Label(frame, text="Уровень рассуждений:").grid(row=97, column=0, sticky="w", pady=4)
    ttk.Combobox(
        frame, textvariable=reasoning_var, values=reasoning_labels, state="readonly", width=30
    ).grid(row=97, column=1, sticky="w", pady=4)
    ttk.Label(
        frame,
        text="low — быстрее и дешевле, high/max — глубже (для сложных задач)",
        foreground="#666666",
        justify="left",
    ).grid(row=97, column=2, sticky="w", padx=(8, 0), pady=4)

    ttk.Label(
        frame,
        text="Kimi K3 — дорогая проба: по ответу примерно в 19 раз дороже DeepSeek",
        foreground="#666666",
        justify="left",
    ).grid(row=row, column=2, sticky="w", padx=(8, 0), pady=(10, 4))
    row += 1

    ttk.Label(frame, text="Громкость голоса:").grid(row=row, column=0, sticky="w", pady=(10, 4))
    vol_var = tk.DoubleVar(
        value=min(max(float(cur.get("tts_volume", 0.8)), 0.0), 1.0) * 100.0
    )
    vol_lbl = ttk.Label(frame, text="%d%%" % round(vol_var.get()))
    vol_lbl.grid(row=row, column=2, padx=(8, 0))

    def _vol(_v=None) -> None:
        vol_lbl.configure(text="%d%%" % round(vol_var.get()))

    ttk.Scale(frame, from_=0, to=100, orient="horizontal", variable=vol_var, command=_vol).grid(
        row=row, column=1, sticky="ew", pady=(10, 4)
    )
    frame.columnconfigure(1, weight=1)
    row += 1

    # Режим голоса (task-98/99): облако → локальный клон → встроенный голос.
    # Настройка уже применяется на ходу (Kara.apply_voice_policy), окну
    # достаточно сохранить значение.
    ttk.Label(frame, text="Голос Кары:").grid(row=row, column=0, sticky="w", pady=(10, 4))
    voice_var = tk.StringVar(value=voice_mode_label(cur.get("local_voice", VOICE_MODE_DEFAULT)))
    voice_box = ttk.Combobox(
        frame,
        textvariable=voice_var,
        values=[label for _mode, label in VOICE_MODE_LABELS],
        state="readonly",
        width=44,
    )
    voice_box.grid(row=row, column=1, columnspan=2, sticky="ew", pady=(10, 4))
    row += 1

    # Простой клона (task-101): модель занимает 1,8 ГБ, поэтому её выгружают
    # после паузы. Значение уходит в компонент через POST /idle, а при начале
    # хода Кара греет модель заранее в фоне.
    ttk.Label(frame, text="Освобождать память после, мин:").grid(
        row=row, column=0, sticky="w", pady=(6, 4)
    )
    idle_minutes = _idle_minutes(cur.get("local_voice_idle", DEFAULT_VOICE_IDLE_MINUTES))
    idle_choices = list(VOICE_IDLE_CHOICES)
    if str(idle_minutes) not in idle_choices:
        # Значение из файла настроек не теряем, даже если его нет в списке.
        idle_choices.append(str(idle_minutes))
    idle_var = tk.StringVar(value=str(idle_minutes))
    ttk.Combobox(
        frame, textvariable=idle_var, values=idle_choices, state="readonly", width=5
    ).grid(row=row, column=1, sticky="w", pady=(6, 4))
    ttk.Label(
        frame,
        text="простой, после которого локальный голос освобождает память (1–60)",
        foreground="#666666",
        justify="left",
    ).grid(row=row, column=2, sticky="w", padx=(8, 0), pady=(6, 4))
    row += 1

    # Движок локального голоса (task-107): XTTS быстрее, F5 — тот звук, который
    # владелец выбрал по слуху. Выбор уходит в компонент через POST /engine.
    ttk.Label(frame, text="Движок локального голоса:").grid(
        row=row, column=0, sticky="w", pady=(6, 4)
    )
    engine_var = tk.StringVar(
        value=voice_engine_label(cur.get("local_voice_engine", VOICE_ENGINE_DEFAULT))
    )
    ttk.Combobox(
        frame,
        textvariable=engine_var,
        values=[label for _engine, label in VOICE_ENGINE_LABELS],
        state="readonly",
        width=44,
    ).grid(row=row, column=1, columnspan=2, sticky="ew", pady=(6, 4))
    row += 1
    if str(cur.get("local_voice", VOICE_MODE_DEFAULT)).strip().lower() == "off":
        # Понятно для человека: выбор никуда не пропал, он ждёт включения.
        ttk.Label(
            frame,
            text="локальный голос выключен — выбранный движок вступит в силу, "
                 "когда включите его выше",
            foreground="#666666",
            justify="left",
        ).grid(row=row, column=0, columnspan=3, sticky="w")
        row += 1

    # Скорость речи и тембр клона (task-110): раньше это правилось только в файле
    # компонента и требовало перезапуска службы руками.
    ttk.Label(frame, text="Скорость речи локального голоса:").grid(
        row=row, column=0, sticky="w", pady=(6, 4)
    )
    speed_value = voice_speed_value(cur.get("local_voice_speed", VOICE_SPEED_DEFAULT))
    speed_choices = list(VOICE_SPEED_CHOICES)
    if voice_speed_text(speed_value) not in speed_choices:
        # Своё число из файла настроек не теряем.
        speed_choices.append(voice_speed_text(speed_value))
    speed_var = tk.StringVar(value=voice_speed_text(speed_value))
    ttk.Combobox(
        frame, textvariable=speed_var, values=speed_choices, state="readonly", width=5
    ).grid(row=row, column=1, sticky="w", pady=(6, 4))
    ttk.Label(
        frame,
        text="медленнее ← 0,85 — текущий выбор владельца → быстрее",
        foreground="#666666",
        justify="left",
    ).grid(row=row, column=2, sticky="w", padx=(8, 0), pady=(6, 4))
    row += 1

    ttk.Label(frame, text="Тембр локального голоса:").grid(
        row=row, column=0, sticky="w", pady=(6, 4)
    )
    timbre_value = str(cur.get("local_voice_timbre", VOICE_TIMBRE_DEFAULT) or "")
    timbre_choices = [label for _name, label in VOICE_TIMBRE_LABELS]
    timbre_label_now = voice_timbre_label(timbre_value)
    if timbre_label_now not in timbre_choices:
        # Незнакомое имя из /health или из файла показываем как есть.
        timbre_choices.append(timbre_label_now)
    timbre_var = tk.StringVar(value=timbre_label_now)
    ttk.Combobox(
        frame,
        textvariable=timbre_var,
        values=timbre_choices,
        state="readonly",
        width=44,
    ).grid(row=row, column=1, columnspan=2, sticky="ew", pady=(6, 4))
    row += 1

    voice_note = ttk.Label(
        frame, text="Локальный голос: проверяю…", foreground="#666666", justify="left"
    )
    voice_note.grid(row=row, column=0, columnspan=3, sticky="w")
    row += 1
    voice_dir = str(cur.get("local_voice_dir", "") or "").strip()
    if voice_dir:
        ttk.Label(
            frame, text="Папка компонента: %s" % voice_dir, foreground="#666666", justify="left"
        ).grid(row=row, column=0, columnspan=3, sticky="w")
        row += 1

    def _probe_local_voice() -> None:
        """Спрашивает /health в фоне: окно не должно ждать сеть.

        В Tk из чужого потока нельзя даже after(): поток только кладёт строку в
        словарь, а подпись обновляет главный поток по таймеру.
        """
        status["text"] = local_voice_status(voice_dir or None)

    def _poll_status() -> None:
        if status["text"] is None:
            try:
                voice_note.after(200, _poll_status)
            except Exception:  # noqa: BLE001 — окно закрыли
                pass
            return
        try:
            voice_note.configure(text=status["text"])
        except Exception:  # noqa: BLE001 — окно закрыли
            pass

    status = {"text": None}
    threading.Thread(target=_probe_local_voice, name="kara-voice-status", daemon=True).start()
    try:
        voice_note.after(200, _poll_status)
    except Exception:  # noqa: BLE001 — в проверках без главного цикла
        pass

    autostart_var = tk.BooleanVar(value=_autostart_enabled())

    def _autostart_changed() -> None:
        _set_autostart(bool(autostart_var.get()))

    ttk.Checkbutton(
        frame,
        text="Запускать Кару вместе с Windows",
        variable=autostart_var,
        command=_autostart_changed,
    ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(10, 0))
    row += 1

    confirm_sound_var = tk.BooleanVar(value=_confirm_sound_on(kara))

    def _confirm_sound_changed() -> None:
        save_setting(kara, "confirm_sound", bool(confirm_sound_var.get()))

    ttk.Checkbutton(
        frame,
        text="Звук при запросе разрешения",
        variable=confirm_sound_var,
        command=_confirm_sound_changed,
    ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 0))
    row += 1

    # Курсор: по умолчанию выключен, включает ТОЛЬКО владелец (поэтапное
    # внедрение). Пока галочка снята, инструмент курсора у модели отказывает.
    cursor_var = tk.BooleanVar(value=str((kara.settings or {}).get("cursor_mode", "off")) == "on")

    def _cursor_changed() -> None:
        save_setting(kara, "cursor_mode", "on" if cursor_var.get() else "off")

    ttk.Checkbutton(
        frame,
        text="Разрешить Каре двигать курсор и нажимать (без вопросов, «стоп» — двойной Esc)",
        variable=cursor_var,
        command=_cursor_changed,
    ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 0))
    row += 1

    # Чтение интерфейсов окон (ui_tree/ui_wait/ui_focus): как курсор, поэтапно
    # и только владельцем. Пока галочка снята, инструменты у модели отказывают.
    uia_var = tk.BooleanVar(value=str((kara.settings or {}).get("uia_mode", "off")) == "on")

    def _uia_changed() -> None:
        save_setting(kara, "uia_mode", "on" if uia_var.get() else "off")

    ttk.Checkbutton(
        frame,
        text="Читать интерфейсы окон (дерево элементов, ожидание текста, подъём окна)",
        variable=uia_var,
        command=_uia_changed,
    ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 0))
    row += 1

    # Режим окна аватара. Раньше он жил ТОЛЬКО в окне (клавиша M) и терялся
    # незаметно: одна случайная M — и Кара перестаёт исчезать сама (жалоба
    # владельца 17.11.2026: «Кара не исчезает сама когда разговор закончен»).
    # Теперь это видно здесь, а окно слушается настройки.
    autohide_var = tk.BooleanVar(
        value=str((kara.settings or {}).get("avatar_mode", "dialog")) != "manual"
    )

    def _autohide_changed() -> None:
        save_setting(kara, "avatar_mode", "dialog" if autohide_var.get() else "manual")
        apply_avatar_mode(kara, loop)

    ttk.Checkbutton(
        frame,
        text="Кара исчезает сама, когда разговор закончен",
        variable=autohide_var,
        command=_autohide_changed,
    ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 0))
    row += 1

    ttk.Button(
        frame,
        text="API-ключ…",
        command=lambda: run_guarded("API-ключ", _prompt_api_key, kara, loop),
    ).grid(row=row, column=0, sticky="w", pady=(10, 0))

    def save() -> None:
        patch = {
            "ptt_key": vars_["ptt_key"].get().lower(),
            "see_hotkey": vars_["see_hotkey"].get().lower(),
            "clip_hotkey": vars_["clip_hotkey"].get().lower(),
            "chat_key": vars_["chat_key"].get().lower(),
            "tts_volume": round(vol_var.get() / 100.0, 2),
            # Модель: подпись списка → значение настройки. Незнакомая подпись
            # (модель задана строкой в .env) сохраняется как пусто — «как в .env».
            #: Язык: подпись → код ru/en (пусто — как при установке).
            "language": lang_by_label.get(language_var.get(), ""),
            "model": model_by_label.get(model_var.get(), ""),
            #: «как основная» — пустое значение: тогда со второго витка берётся основная.
            "model_complex": ("" if complex_var.get() == "как основная"
                              else model_by_label.get(complex_var.get(), "")),
            #: «как в .env» — пустое значение.
            "reasoning_effort": ("" if reasoning_var.get() == "как в .env"
                                 else reasoning_var.get()),
            "ptt_mouse": MOUSE_PTT_VALUES.get(vars_["ptt_mouse"].get(), 0),
            # Голос: подпись списка → значение настройки (off/fallback/always).
            # Непонятная подпись не сохраняется как мусор — остаётся «автоматически».
            "local_voice": VOICE_MODE_BY_LABEL.get(voice_var.get(), VOICE_MODE_DEFAULT),
            # Простой клона: непонятное значение из поля не сохраняем мусором.
            "local_voice_idle": _idle_minutes(idle_var.get()),
            # Движок: подпись списка → значение настройки (xtts-v2 / f5-ru).
            "local_voice_engine": VOICE_ENGINE_BY_LABEL.get(engine_var.get(), VOICE_ENGINE_DEFAULT),
            # Скорость и тембр: из подписей списков — в значения настроек.
            "local_voice_speed": voice_speed_value(speed_var.get()),
            "local_voice_timbre": voice_timbre_value(timbre_var.get()),
        }
        _, errors = apply_settings(patch, kara.settings)
        if errors:
            messagebox.showerror(WINDOW_TITLE, "\n".join(errors.values()), parent=frame)
            return
        handler = getattr(kara, "handle_gui", None)
        if callable(handler) and loop is not None:
            # Вызов явный (не через handler): контракт протокола проверяется по
            # исходникам — ядро не шлёт окну неизвестные типы, а save_settings
            # остаётся внутренним вызовом окна настроек.
            asyncio.run_coroutine_threadsafe(
                kara.handle_gui({"type": "save_settings", "settings": patch}), loop
            )
        _log.info("Настройки сохранены из окна")
        note(kara, loop, "Настройки сохранены.")

    return save


def _prompt_api_key(kara, loop) -> None:
    """Кнопка «API-ключ…»: тот же диалог, что был в трее."""
    from .apikey import prompt_and_apply

    prompt_and_apply(kara, loop)


def _build_avatar_tab(frame, kara, loop) -> None:
    """Вкладка «Аватар»: яркость, бледность, размер окна и андроид-стиль.

    Просьба владельца 18.12.2026: вывести оформление аватара в «Настройки…»
    вкладкой «Аватар» (масштаб, яркость и прочее). Раньше это жило только в
    user://settings.cfg окна и менялось горячими клавишами, которые работали
    лишь при фокусе на окне аватара — поэтому и казались «не работающими».
    Теперь значения хранятся в settings.json, вкладка сохраняет их через ядро,
    а окно применяет на лету (сообщение settings) и запоминает.
    """
    import tkinter as tk
    from tkinter import ttk

    from .config import apply_settings

    cur = dict(getattr(kara, "settings", None) or {})
    brightness_var = tk.DoubleVar(value=round(float(cur.get("avatar_brightness", 0.49)) * 100))
    pale_var = tk.DoubleVar(value=round(float(cur.get("avatar_pale", 0.0)) * 100))
    scale_var = tk.DoubleVar(value=round(float(cur.get("avatar_scale", 1.0)) * 100))
    android_var = tk.BooleanVar(value=bool(cur.get("avatar_android", True)))

    def _send(patch: dict, message: str) -> None:
        _merged, errors = apply_settings(patch, kara.settings)
        if errors:
            _log.warning("Оформление аватара не сохранено: %s", errors)
            return
        handler = getattr(kara, "handle_gui", None)
        if callable(handler) and loop is not None:
            # save_settings — внутренний вызов окна настроек: ядро сохранит
            # settings.json и разошлёт settings окну, которое применит аватар.
            asyncio.run_coroutine_threadsafe(
                handler({"type": "save_settings", "settings": patch}), loop
            )
        note(kara, loop, message)

    def _apply_all(*_args) -> None:
        patch = {
            "avatar_brightness": round(float(brightness_var.get()) / 100.0, 2),
            "avatar_pale": round(float(pale_var.get()) / 100.0, 2),
            "avatar_scale": round(float(scale_var.get()) / 100.0, 2),
            "avatar_android": bool(android_var.get()),
        }
        _send(
            patch,
            "Оформление аватара: яркость %d%%, бледность %d%%, размер %d%%."
            % (round(brightness_var.get()), round(pale_var.get()), round(scale_var.get())),
        )

    def _slider(row: int, title: str, var, from_: int, to: int, hint: str) -> None:
        ttk.Label(frame, text=title).grid(row=row, column=0, sticky="w", pady=(8, 0))
        value_lbl = ttk.Label(frame, text="%d%%" % round(float(var.get())), width=5)
        value_lbl.grid(row=row, column=2, sticky="w", padx=(8, 0), pady=(8, 0))
        scale = ttk.Scale(
            frame, from_=from_, to=to, variable=var, orient="horizontal", length=280
        )

        def _moving(value, _lbl=value_lbl) -> None:
            _lbl.configure(text="%d%%" % round(float(value)))

        scale.configure(command=_moving)
        scale.grid(row=row, column=1, sticky="w", pady=(8, 0))
        # Отпустили ползунок — сразу сохранить и отдать окну (как галочки в
        # других вкладках; отдельная кнопка тоже есть — на случай клавиатуры).
        scale.bind("<ButtonRelease-1>", _apply_all)
        ttk.Label(
            frame, text=hint, foreground="#666666", justify="left", wraplength=560
        ).grid(row=row + 1, column=0, columnspan=3, sticky="w")

    _slider(
        0, "Яркость:", brightness_var, 25, 120,
        "25–120%: весь свет окна разом (ключевой, заполняющий, контровой); по умолчанию 49%",
    )
    _slider(
        2, "Бледность:", pale_var, 0, 100,
        "0–100%: осветление и обесцвечивание кожи; 0 — естественный тон",
    )
    _slider(
        4, "Размер аватара:", scale_var, 80, 250,
        "80–250%: размер окна аватара (600×900 × процент). Выше 150% окно может "
        "стать выше экрана — верх окна прижимается к верху экрана, лицо остаётся в кадре",
    )
    ttk.Checkbutton(
        frame,
        text="Андроид-стиль кожи (клавиша G в окне)",
        variable=android_var,
        command=_apply_all,
    ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(10, 0))
    ttk.Button(frame, text="Применить", command=_apply_all).grid(
        row=7, column=0, sticky="w", pady=(10, 4)
    )
    ttk.Label(
        frame,
        text="Окно применяет настройки на лету — перезапуск не нужен.\n"
        "В окне аватара те же значения меняются клавишами: -/= — бледность, [/] — яркость, G — стиль\n"
        "(клавиши работают, когда фокус на окне аватара).",
        foreground="#666666",
        justify="left",
    ).grid(row=8, column=0, columnspan=3, sticky="w", pady=(6, 0))


def _build_access_tab(frame, kara, loop) -> None:
    """Вкладка «Доступ»: три ступени и разрешение выхода из папки."""
    import tkinter as tk
    from tkinter import ttk

    from .tools.registry import MODE_READ, MODE_SANDBOX, MODE_WORKDIR, MODE_TITLES

    mode_var = tk.StringVar(value=str(kara.settings.get("access_mode", MODE_SANDBOX)))

    def _mode_changed() -> None:
        set_access_mode(kara, loop, mode_var.get())

    ttk.Label(frame, text="Что Каре разрешено:").grid(row=0, column=0, sticky="w")
    for index, mode in enumerate((MODE_READ, MODE_SANDBOX, MODE_WORKDIR), start=1):
        ttk.Radiobutton(
            frame,
            text=MODE_TITLES.get(mode, mode),
            value=mode,
            variable=mode_var,
            command=_mode_changed,
        ).grid(row=index, column=0, sticky="w", pady=2)

    outside_var = tk.BooleanVar(value=bool(kara.settings.get("allow_outside_paths")))

    def _outside_changed() -> None:
        if bool(outside_var.get()) != bool(kara.settings.get("allow_outside_paths")):
            do_toggle_outside(kara, loop)

    ttk.Checkbutton(
        frame,
        text="Разрешить выход из папки",
        variable=outside_var,
        command=_outside_changed,
    ).grid(row=4, column=0, sticky="w", pady=(10, 0))
    ttk.Label(
        frame,
        text=ACCESS_NOTE,
        foreground="#666666",
        justify="left",
        wraplength=520,
    ).grid(row=5, column=0, sticky="w", pady=(8, 0))

    # Рабочая папка: где Кара создаёт и правит файлы пользователя. Память и
    # история Кары лежат в служебной папке ядра — смена рабочей папки их не
    # касается (ничего не переносим и не удаляем).
    path_var = tk.StringVar(value=workdir_of(kara) or "папка по умолчанию")

    def _show_current() -> None:
        path_var.set(workdir_of(kara) or "папка по умолчанию")

    def _choose() -> None:
        from tkinter import filedialog

        current = workdir_of(kara)
        chosen = filedialog.askdirectory(
            title="Рабочая папка Кары",
            initialdir=current or None,
            mustexist=True,
        )
        if not chosen:
            return
        actual = apply_workdir(kara, chosen)
        _show_current()
        note(kara, loop, "Рабочая папка: %s" % actual)

    def _use_default() -> None:
        actual = apply_workdir(kara, "")
        _show_current()
        note(kara, loop, "Рабочая папка по умолчанию: %s" % actual)

    ttk.Label(frame, text="Рабочая папка:").grid(row=6, column=0, sticky="w", pady=(12, 0))
    ttk.Label(
        frame,
        textvariable=path_var,
        foreground="#333333",
        justify="left",
        wraplength=520,
    ).grid(row=7, column=0, sticky="w")
    buttons = ttk.Frame(frame)
    buttons.grid(row=8, column=0, sticky="w", pady=(4, 0))
    ttk.Button(buttons, text="Выбрать…", command=lambda: run_guarded("Рабочая папка", _choose)).grid(
        row=0, column=0, sticky="w"
    )
    ttk.Button(
        buttons, text="По умолчанию", command=lambda: run_guarded("Рабочая папка", _use_default)
    ).grid(row=0, column=1, sticky="w", padx=(8, 0))
    ttk.Label(
        frame,
        text="Здесь Кара создаёт документы и таблицы. Память, история и профили голоса хранятся "
        "в служебной папке ядра и при смене рабочей папки не затрагиваются.",
        foreground="#666666",
        justify="left",
        wraplength=520,
    ).grid(row=9, column=0, sticky="w", pady=(6, 0))


def _build_voice_tab(frame, kara, loop) -> None:
    """Вкладка «Голос»: галочки, ползунки порогов и кнопки профилей."""
    import tkinter as tk
    from tkinter import messagebox, ttk

    enabled_var = tk.BooleanVar(value=bool(kara.settings.get("voice_id_enabled", True)))
    ignore_var = tk.BooleanVar(value=bool(kara.settings.get("ignore_other_voices", False)))

    def _enabled_changed() -> None:
        if bool(enabled_var.get()) != bool(kara.settings.get("voice_id_enabled", True)):
            do_toggle_voice(kara, loop)

    def _ignore_changed() -> None:
        if bool(ignore_var.get()) != bool(kara.settings.get("ignore_other_voices", False)):
            do_toggle_ignore(kara, loop)

    ttk.Checkbutton(
        frame, text="Узнавать хозяина по голосу", variable=enabled_var, command=_enabled_changed
    ).grid(row=0, column=0, columnspan=3, sticky="w")
    ttk.Checkbutton(
        frame,
        text="Реагировать только на хозяина",
        variable=ignore_var,
        command=_ignore_changed,
    ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))

    low_default, high_default = voice_threshold_defaults()
    low_var = tk.DoubleVar(value=float(kara.settings.get("voice_threshold_low", low_default)))
    high_var = tk.DoubleVar(value=float(kara.settings.get("voice_threshold_high", high_default)))
    state = {"low": low_var.get(), "high": high_var.get()}

    ttk.Label(frame, text="Порог «чужой» (нижний):").grid(row=2, column=0, sticky="w", pady=(12, 0))
    low_lbl = ttk.Label(frame, text="%.2f" % state["low"])
    low_lbl.grid(row=2, column=2, padx=(8, 0), pady=(12, 0))
    ttk.Label(frame, text="Порог «свой» (верхний):").grid(row=4, column=0, sticky="w", pady=(6, 0))
    high_lbl = ttk.Label(frame, text="%.2f" % state["high"])
    high_lbl.grid(row=4, column=2, padx=(8, 0), pady=(6, 0))

    def _snap(value) -> float:
        steps = round((float(value) - THRESHOLD_MIN) / THRESHOLD_STEP)
        return round(THRESHOLD_MIN + steps * THRESHOLD_STEP, 2)

    def _apply() -> None:
        low = _snap(low_var.get())
        high = _snap(high_var.get())
        error = apply_thresholds(kara, low, high)
        if error:
            # Возвращаем прежнюю пару: ползунок не должен оставлять мусор.
            low_var.set(state["low"])
            high_var.set(state["high"])
            messagebox.showwarning(WINDOW_TITLE, error, parent=frame)
            return
        state.update(low=low, high=high)
        low_lbl.configure(text="%.2f" % low)
        high_lbl.configure(text="%.2f" % high)

    def _moved(_value=None) -> None:
        low_lbl.configure(text="%.2f" % _snap(low_var.get()))
        high_lbl.configure(text="%.2f" % _snap(high_var.get()))

    low_scale = ttk.Scale(
        frame, from_=THRESHOLD_MIN, to=THRESHOLD_MAX, orient="horizontal",
        variable=low_var, command=_moved,
    )
    low_scale.grid(row=3, column=0, columnspan=3, sticky="ew")
    high_scale = ttk.Scale(
        frame, from_=THRESHOLD_MIN, to=THRESHOLD_MAX, orient="horizontal",
        variable=high_var, command=_moved,
    )
    high_scale.grid(row=5, column=0, columnspan=3, sticky="ew")
    # Применяем на отпускании: тянуть ползунок и писать файл на каждый пиксель незачем.
    low_scale.bind("<ButtonRelease-1>", lambda _e: _apply())
    high_scale.bind("<ButtonRelease-1>", lambda _e: _apply())
    frame.columnconfigure(1, weight=1)

    ttk.Label(
        frame,
        text="Ниже нижнего порога голос считается чужим, выше верхнего — хозяйским.",
        foreground="#666666",
        justify="left",
        wraplength=520,
    ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(6, 0))

    buttons = ttk.Frame(frame)
    buttons.grid(row=7, column=0, columnspan=3, sticky="w", pady=(12, 0))
    ttk.Button(
        buttons, text="Кто записан…", command=lambda: do_show_voices(kara, loop)
    ).pack(side="left", padx=(0, 6))
    ttk.Button(
        buttons, text="Забыть профиль…", command=lambda: do_forget_voices(kara, loop)
    ).pack(side="left")
    ttk.Label(
        frame,
        text="Файлы профилей: %s" % (paths.DATA_DIR / "voice"),
        foreground="#666666",
        justify="left",
        wraplength=520,
    ).grid(row=8, column=0, columnspan=3, sticky="w", pady=(8, 0))


def _build_memory_tab(frame, kara, loop) -> None:
    """Вкладка «Память и журналы»."""
    from tkinter import ttk

    # Подтверждение живёт внутри do_clear_memory: кнопка только зовёт обработчик,
    # чтобы вопрос нельзя было обойти другим вызывающим.
    rows = (
        ("Что Кара помнит…", lambda: do_show_memory(kara, loop)),
        ("Очистить память", lambda: do_clear_memory(kara, loop)),
        ("Очистить историю", lambda: do_clear_history(kara, loop)),
        ("Журнал действий…", lambda: do_show_journal(kara, loop)),
        ("Журнал проблем…", lambda: do_show_problems(kara, loop)),
    )
    for index, (title, action) in enumerate(rows):
        ttk.Button(frame, text=title, command=action, width=24).grid(
            row=index, column=0, sticky="w", pady=3
        )
    ttk.Label(
        frame,
        text="Память и журналы лежат в каталоге данных: %s" % paths.DATA_DIR,
        foreground="#666666",
        justify="left",
        wraplength=520,
    ).grid(row=len(rows), column=0, sticky="w", pady=(10, 0))
    # Настройки следа источников — НИЖЕ кнопок: порядок кнопок вкладки не меняем.
    _build_sources_block(frame, kara, loop, len(rows) + 1)


def _build_sources_block(frame, kara, loop, row: int) -> int:
    """Блок «Откуда взято (след источников)» — task-119.

    Возвращает следующую свободную строку сетки. Все четыре настройки сохраняются
    на месте (save_sources_setting): отдельной кнопки «Сохранить» на этой вкладке
    нет, а значения обязаны переживать перезапуск.
    """
    import tkinter as tk
    from tkinter import ttk

    from .config import DEFAULTS

    settings = kara.settings if isinstance(getattr(kara, "settings", None), dict) else {}

    ttk.Label(
        frame, text="Откуда взято (след источников):"
    ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(14, 2))
    row += 1

    enabled_var = tk.BooleanVar(value=bool(settings.get("sources_enabled", DEFAULTS["sources_enabled"])))

    def _enabled_changed() -> None:
        save_sources_setting(kara, "sources_enabled", bool(enabled_var.get()))

    ttk.Checkbutton(
        frame,
        text="Помнить, откуда взято",
        variable=enabled_var,
        command=_enabled_changed,
    ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(2, 0))
    row += 1

    depth_now = sources_setting_int(kara, "sources_depth", SOURCES_DEPTH_MIN, SOURCES_DEPTH_MAX)
    depth_choices = list(SOURCES_DEPTH_CHOICES)
    if str(depth_now) not in depth_choices:
        # Своё число из файла настроек не теряем.
        depth_choices.append(str(depth_now))
    ttk.Label(frame, text="Сколько источников показывать:").grid(
        row=row, column=0, sticky="w", pady=(6, 4)
    )
    depth_var = tk.StringVar(value=str(depth_now))
    depth_box = ttk.Combobox(
        frame, textvariable=depth_var, values=depth_choices, state="readonly", width=5
    )
    depth_box.grid(row=row, column=1, sticky="w", pady=(6, 4))
    depth_box.bind(
        "<<ComboboxSelected>>",
        lambda _event: save_sources_setting(kara, "sources_depth", depth_var.get()),
    )
    row += 1

    keep_now = sources_setting_int(
        kara, "sources_keep_days", SOURCES_KEEP_DAYS_MIN, SOURCES_KEEP_DAYS_MAX
    )
    keep_choices = [str(value) for value in SOURCES_KEEP_DAY_CHOICES]
    if str(keep_now) not in keep_choices:
        # Своё значение из файла не теряем (как со скоростью локального голоса).
        keep_choices.append(str(keep_now))
    ttk.Label(frame, text="Хранить след, дней:").grid(
        row=row, column=0, sticky="w", pady=(6, 4)
    )
    keep_var = tk.StringVar(value=str(keep_now))
    keep_box = ttk.Combobox(
        frame, textvariable=keep_var, values=keep_choices, state="readonly", width=5
    )
    keep_box.grid(row=row, column=1, sticky="w", pady=(6, 4))
    keep_box.bind(
        "<<ComboboxSelected>>",
        lambda _event: save_sources_setting(kara, "sources_keep_days", keep_var.get()),
    )
    ttk.Label(
        frame,
        text="потолок хранения: старые записи следа убираются сами",
        foreground="#666666",
        justify="left",
    ).grid(row=row, column=2, sticky="w", padx=(8, 0), pady=(6, 4))
    row += 1

    unverified_var = tk.BooleanVar(
        value=bool(settings.get("sources_show_unverified", DEFAULTS["sources_show_unverified"]))
    )

    def _unverified_changed() -> None:
        save_sources_setting(kara, "sources_show_unverified", bool(unverified_var.get()))

    ttk.Checkbutton(
        frame,
        text="Показывать «не подтверждено»",
        variable=unverified_var,
        command=_unverified_changed,
    ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(8, 0))
    row += 1
    ttk.Label(
        frame,
        text="по умолчанию выключено: Кара говорит об этом только когда её спросят",
        foreground="#666666",
        justify="left",
        wraplength=520,
    ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(2, 0))
    row += 1

    ttk.Button(
        frame,
        text="Стереть след",
        command=lambda: do_clear_sources(kara, loop),
        width=24,
    ).grid(row=row, column=0, sticky="w", pady=(10, 3))
    row += 1
    return row


def _build_tasks_tab(frame, kara, loop) -> None:
    """Вкладка «Задачи и плагины»."""
    from tkinter import ttk

    rows = (
        ("Фоновые задачи…", lambda: do_show_tasks(kara, loop)),
        ("Субагенты…", lambda: do_show_subagents(kara, loop)),
        ("Папка плагинов…", lambda: do_open_plugins(kara, loop)),
    )
    for index, (title, action) in enumerate(rows):
        ttk.Button(frame, text=title, command=action, width=24).grid(
            row=index, column=0, sticky="w", pady=3
        )
    ttk.Label(
        frame,
        text="Плагины — это код с правами Кары: папка открывается явно, "
             "чтобы было видно, что подключается.",
        foreground="#666666",
        justify="left",
        wraplength=520,
    ).grid(row=len(rows), column=0, sticky="w", pady=(10, 0))


#: Вкладки окна: подпись → построитель.
TABS = (
    ("Общие", _build_general_tab),
    ("Аватар", _build_avatar_tab),
    ("Доступ", _build_access_tab),
    ("Голос", _build_voice_tab),
    ("Память и журналы", _build_memory_tab),
    ("Задачи и плагины", _build_tasks_tab),
)


def open_settings_window(kara, loop):
    """Окно «Настройки…» с вкладками. Возвращает корень (нужно тестам).

    Вызывать ТОЛЬКО из потока Tk (см. submit_to_tk): Tcl не потокобезопасен, и
    второй корень Tk при живом mainloop — прямой путь к падению процесса.
    """
    global _tk_busy
    if tk_busy():
        # Второе окно при открытом первом: не создаём второй корень Tk.
        _log.info("Окно настроек уже открыто — второе не создаю")
        return None
    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception as e:  # noqa: BLE001 — tkinter может отсутствовать в сборке
        _settings_unavailable(e)
        return None

    root = tk.Tk()
    root.title(WINDOW_TITLE)
    root.attributes("-topmost", True)
    root.resizable(False, False)

    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True, padx=10, pady=(10, 0))

    save_general = None
    for title, builder in TABS:
        frame = ttk.Frame(notebook, padding=12)
        notebook.add(frame, text=title)
        result = builder(frame, kara, loop)
        if title == "Общие":
            save_general = result

    bottom = ttk.Frame(root, padding=(10, 8))
    bottom.pack(fill="x")
    if callable(save_general):
        ttk.Button(bottom, text="Сохранить", command=save_general).pack(side="left", padx=4)
    ttk.Button(bottom, text="Закрыть", command=root.destroy).pack(side="right", padx=4)

    with _tk_lock:
        _tk_busy = True
    try:
        root.mainloop()
    finally:
        with _tk_lock:
            _tk_busy = False
        # Циклы ссылок Tk собираем ЗДЕСЬ, в потоке-владельце: если их подберёт
        # сборщик мусора в другом потоке, освобождение Tcl-объектов уронит
        # процесс (аварии 21.11.2026 в tcl86t.dll).
        gc.collect()
    return root
    return root
