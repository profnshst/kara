import io
import json
import os
import threading
from pathlib import Path

from dotenv import load_dotenv

from . import log, paths, secret

_log = log.get("kara.config")

#: Кэш настроек: ключ (путь, mtime_ns, размер) → значения. Замок нужен потому,
#: что load_settings зовут и из рабочего потока (след источников), и из цикла.
_CACHE_LOCK = threading.Lock()
_CACHE: dict = {}


def load_env_file(path=None) -> str:
    """Читает .env, не падая на кодировке.

    Установщик (Inno Setup) писал файл в ANSI/cp1251, а python-dotenv по
    умолчанию читает UTF-8: UnicodeDecodeError при импорте модуля означал, что
    ядро не стартует вообще. Пробуем несколько кодировок и никогда не выпускаем
    исключение наружу. Возвращает имя сработавшей кодировки ('' — если файла нет
    или прочитать не удалось).
    """
    target = paths.PROJECT_ROOT / ".env" if path is None else path
    if not target.exists():
        return ""
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            load_dotenv(target, encoding=encoding, override=False)
            return encoding
        except UnicodeDecodeError:
            continue
        except Exception:
            return ""
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
        load_dotenv(stream=io.StringIO(text), override=False)
        return "utf-8/replace"
    except Exception:
        return ""


ENV_ENCODING = load_env_file()


def _env_str(*names: str, default: str = "") -> str:
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return default


def _env_int(default: int, *names: str) -> int:
    for name in names:
        raw = (os.getenv(name) or "").strip()
        if not raw:
            continue
        try:
            return int(raw)
        except ValueError:
            continue
    return default


def _env_float(default: float, *names: str) -> float:
    for name in names:
        raw = (os.getenv(name) or "").strip()
        if not raw:
            continue
        try:
            return float(raw)
        except ValueError:
            continue
    return default


# Ключ: сначала зашифрованный DPAPI-файл, затем переменная окружения/.env.
ZVENOAI_API_KEY = secret.load_key() or os.getenv("ZVENOAI_API_KEY", "")
ZVENOAI_BASE_URL = os.getenv("ZVENOAI_BASE_URL", "https://api.zveno.ai/v1")
#: Модель по умолчанию. 22.11.2026 владелец вернул DeepSeek: «из всех моделей,
#: что были в основе Кары, DeepSeek был душевней» — и выбрал основным
#: deepseek/deepseek-v4.1-flash. Claude Haiku 5.5 остаётся кандидатом и
#: запасным: если Flash начнёт «дрейфовать» в разговоре, переключение — одна
#: строка в .env. Меняется без правки кода.
ZVENOAI_MODEL = os.getenv("ZVENOAI_MODEL", "deepseek/deepseek-v4.1-flash")
#: Модели на выбор в «Настройки…»: значение настройки → подпись для человека.
#: Замер 01.12.2026 на десяти типовых задачах Кары с её инструментами: GLM дешевле
#: DeepSeek примерно на 40 % за ход (по «ответу» — в 5,9 раза) и точнее выбрал
#: инструмент для таблицы (excel против find_files); Kimi K3 — дорогая проба,
#: по ответу она в ~19 раз дороже DeepSeek (владелец просил попробовать).
MODEL_CHOICES = (
    #: 15.12.2026: свежий датированный снимок той же линии. Замер на пяти задачах:
    #: плавающая v4.1-flash на двух «трудных» (название исследования и выбор
    #: инструмента) ИСТРАТИЛА весь бюджет размышлений и не ответила вовсе, а этот
    #: снимок ответил на все пять и на простых дешевле вдвое (203 против 435
    #: токенов). Поэтому он первый — то есть по умолчанию.
    ("deepseek/deepseek-v4.1-flash-1214", "DeepSeek V4.1 Flash 1214 (новая, по умолчанию)"),
    ("deepseek/deepseek-v4.1-flash", "DeepSeek V4.1 Flash"),
    #: Со ЗРЕНИЕМ: Кара смотрит на экран, поэтому скриншоты понимает именно эта.
    #: Экспериментальная (-exp): если начнёт капризничать — вернуться на v4.1-flash.
    ("deepseek/deepseek-v4-flash-vision-exp", "DeepSeek V4 Flash Vision (со зрением)"),
    ("z-ai/glm-5.3-flash", "GLM 5.3 Flash (дешевле)"),
    ("moonshotai/kimi-k3", "Kimi K3 (дорогая, ×6)"),
)
MODEL_VALUES = tuple(value for value, _label in MODEL_CHOICES)
MODEL_DEFAULT = MODEL_VALUES[0]


def resolve_model(settings=None) -> str:
    """Какая модель работает сейчас: выбор в настройках, иначе значение из .env.

    Пустая настройка значит «как в окружении» — так установка и обновление не
    перебивают выбор владельца, сделанный строкой в .env.
    """
    value = str((settings or {}).get("model") or "").strip()
    if value in MODEL_VALUES:
        return value
    fallback = str(ZVENOAI_MODEL or "").strip()
    return fallback or MODEL_DEFAULT

#: Запасная модель: если основная не ответила (сеть, отказ шлюза), Кара
#: повторяет запрос на ней ОДИН раз. Пусто — запасной нет. 22.11.2026 владелец
#: оставил кандидатом Claude Haiku 5.5: она сильнее в инструментах и
#: многошаговых задачах, но подменять ею основную в обычном разговоре нельзя.
ZVENOAI_MODEL_FALLBACK = os.getenv(
    "ZVENOAI_MODEL_FALLBACK", "anthropic/claude-haiku-5.5"
)
#: Уровень рассуждений модели. Владелец 18.11.2026: «не забудь про medium —
#: правильный выбор». Так и есть: у GPT-6 Luna ступени none/low/medium/high/
#: xhigh/max, и OpenAI сама предупреждает, что на low многошаговые задачи почти
#: не решаются, — а Кара работает с инструментами в несколько шагов. Замер
#: 18.11.2026 на одной задаче: low 135 выходных токенов / 2,7 с, medium 197 / 2,8 с,
#: high 173 / 5,8 с. То есть medium даёт больше размышления почти бесплатно по
#: времени, а high вдвое медленнее. Проверено 22.11.2026: шлюз принимает те же
#: ступени и для DeepSeek V4.1 Flash («medium» → 200 OK), а числом («50») — нет.
#: Значение — строка; если шлюз всё же откажет, Каре нельзя падать — она
#: повторит запрос без него (core/llm.py, _create).
ZVENOAI_REASONING = os.getenv("ZVENOAI_REASONING", "medium")
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")
#: Где считать распознавание. По умолчанию — ПРОЦЕССОР: решение владельца
#: 16.11.2026 («у меня нет тензорных ядер»). Видеокарта GTX 1070 Ti (Pascal)
#: не умеет int8/dp4a, а CUDA-библиотек в сборке нет — попытка GPU всё равно
#: заканчивалась откатом на CPU, только писала в журнал пугающий WARNING.
#: Кому GPU действительно нужен — задайте WHISPER_DEVICE=cuda в своём .env.
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
WHISPER_COMPUTE = os.getenv("WHISPER_COMPUTE", "auto")
TTS_VOICE = os.getenv("TTS_VOICE", "ru-RU-SvetlanaNeural")

#: Язык общения и интерфейса: ru | en (требование владельца 16.12.2026:
#: «в настройках и при установке добавить выбор языка, Кару сделать двуязычной»).
#: Установщик пишет KARA_LANGUAGE в .env, выбор в окне Кары важнее.
LANGUAGE_CHOICES = ("ru", "en")
LANGUAGES = {"ru": "Русский", "en": "English"}
LANGUAGE_DEFAULT = (os.getenv("KARA_LANGUAGE", "ru") or "ru").strip().lower()
if LANGUAGE_DEFAULT not in LANGUAGE_CHOICES:
    LANGUAGE_DEFAULT = "ru"
#: Голос облачного синтеза (edge-tts) для английского режима.
TTS_VOICE_EN = os.getenv("TTS_VOICE_EN", "en-US-AriaNeural")
# Имена переменных моста должны совпадать с окном (preview.gd читает KARA_BRIDGE_*);
# старые имена BRIDGE_* поддерживаются для совместимости с уже созданными .env.
BRIDGE_HOST = _env_str("KARA_BRIDGE_HOST", "BRIDGE_HOST", default="127.0.0.1")
BRIDGE_PORT = _env_int(9876, "KARA_BRIDGE_PORT", "BRIDGE_PORT")
PTT_KEY = os.getenv("PTT_KEY", "f9")
#: Сколько витков «модель → инструменты» разрешено за один ход. Было 2 — на
#: многошаговую задачу и на проверку результата этого не хватало (живой случай
#: 16.12.2026: после напоминания про Harness/проверку витков уже не оставалось).
#: 8 — с запасом; общий ход всё равно ограничен TURN_TIME_LIMIT и «стопом».
SEARCH_MAX_TURNS = _env_int(8, "SEARCH_MAX_TURNS")
SEARCH_MODEL = os.getenv("SEARCH_MODEL", "perplexity/sonar")
SEE_HOTKEY = os.getenv("SEE_HOTKEY", "f10")
CLIP_HOTKEY = os.getenv("CLIP_HOTKEY", "f8")
HIDE_HOTKEY = os.getenv("HIDE_HOTKEY", "ctrl+alt+k")
# Разбор чисел устойчив к мусору в .env: опечатка не должна ронять импорт ядра.
VISION_TTL = _env_float(120.0, "VISION_TTL")
VISION_MAX_WIDTH = _env_int(1280, "VISION_MAX_WIDTH")
VISION_JPEG_QUALITY = _env_int(80, "VISION_JPEG_QUALITY")
#: Фрагмент экрана (мелкий шрифт): до какого увеличения разрешено доходить.
#: Фрагмент отдаётся в натуральном разрешении или кратно увеличенным, а
#: коэффициент пересчёта считается от фактических размеров картинки.
#: Мелкий участок (уже VISION_FRAGMENT_SMALL_WIDTH) увеличивается сам, вдвое.
VISION_FRAGMENT_MAX_ZOOM = _env_int(3, "VISION_FRAGMENT_MAX_ZOOM")
#: Ширина фрагмента, который считается мелким: если с такого снимка текст не
#: читается, Каре стоит попросить тот же участок с увеличением (zoom).
VISION_FRAGMENT_SMALL_WIDTH = _env_int(400, "VISION_FRAGMENT_SMALL_WIDTH")
#: Возраст снимка, после которого координаты с него считаются подозрительно
#: старыми: клик не запрещаем, но инструмент об этом предупреждает.
VISION_SHOT_STALE_S = _env_float(10.0, "VISION_SHOT_STALE_S")
WELCOME_TEXT = os.getenv(
    "WELCOME_TEXT",
    "Привет! Я Кара, твой голосовой ассистент. Зажми F9 и говори — я услышу и отвечу. "
    "Перетащить меня можно, зажав Ctrl+Alt, там же колесо меняет масштаб, "
    "а когда я не нужна — я растворяюсь сама. "
    "Хочешь обсудить, что на экране — нажми F10, я сделаю снимок, и ты спросишь. "
    "Рада знакомству!",
)
#: То же приветствие по-английски (язык = English).
WELCOME_TEXT_EN = os.getenv(
    "WELCOME_TEXT_EN",
    "Hi! I'm Kara, your voice assistant. Hold F9 and talk — I'll hear you and answer. "
    "You can drag me by holding Ctrl+Alt, the mouse wheel changes scale, "
    "and when you don't need me I fade away by myself. "
    "Want to talk about what's on screen — press F10, I'll take a picture and you can ask. "
    "Nice to meet you!",
)


def welcome_text(language: str = "") -> str:
    """Приветствие первого запуска на выбранном языке."""
    if str(language or "").strip().lower() == "en":
        return WELCOME_TEXT_EN
    return WELCOME_TEXT


def resolve_language(settings=None) -> str:
    """Действующий язык: выбор в настройках, иначе язык установки (KARA_LANGUAGE)."""
    value = str((settings or {}).get("language") or "").strip().lower()
    return value if value in LANGUAGE_CHOICES else LANGUAGE_DEFAULT

SETTINGS_PATH = paths.resolve("settings.json")
F_KEYS = tuple("f%d" % i for i in range(1, 13))
CHAT_KEY_BLOCKED = frozenset("ghmb")
#: Буквы, которые интерфейс предлагает для клавиши диалога: все латинские, кроме
#: занятых аватаром. Список ОДИН на интерфейс и на проверку: пока он был скопирован
#: в settings_ui.py отдельно, интерфейс предлагал «M», а сохранение её отвергало
#: («буква занята аватаром») — живая находка инспекции 09.11.2026.
CHAT_KEY_LETTERS = "acdefijklnopqrstuvwxyz"
# Управление микрофоном кнопкой мыши: 0 — выключено, 4 — XBUTTON1 (назад),
# 5 — XBUTTON2 (вперёд). По умолчанию выключено: эти кнопки часто заняты
# навигацией в браузере и проводнике.
MOUSE_PTT_OFF = 0
MOUSE_PTT_BACK = 4
MOUSE_PTT_FORWARD = 5
MOUSE_PTT_CHOICES = (MOUSE_PTT_OFF, MOUSE_PTT_BACK, MOUSE_PTT_FORWARD)
MOUSE_PTT_LABELS = {
    MOUSE_PTT_OFF: "Выкл",
    MOUSE_PTT_BACK: "Кнопка 4",
    MOUSE_PTT_FORWARD: "Кнопка 5",
}
MOUSE_PTT_VALUES = {label: value for value, label in MOUSE_PTT_LABELS.items()}
FIELD_NAMES = {
    "ptt_key": "Голос",
    "see_hotkey": "Экран",
    "clip_hotkey": "Буфер",
    "chat_key": "Диалог",
    "tts_volume": "Громкость",
    "ptt_mouse": "Микрофон мышью",
    "voice_id_enabled": "Узнавать хозяина по голосу",
    "ignore_other_voices": "Реагировать только на хозяина",
    "voice_threshold_low": "Порог «чужой»",
    "language": "Язык / Language",
    "auto_update": "Обновляться автоматически",
    "reasoning_effort": "Уровень рассуждений",
    "stt_model": "Модель распознавания",
    "stt_device": "Считать распознавание",
    "stt_compute": "Точность распознавания",
    "stt_engine": "Движок распознавания речи",
    "voice_threshold_high": "Порог «свой»",
    "access_mode": "Доступ Кары",
    "workdir": "Рабочая папка",
    "allow_outside_paths": "Выход из папки",
    "confirm_live_edit": "Спрашивать разрешение на запись в открытый документ",
    "harness_enabled": "Подключить Harness (сложные задачи)",
    "model_complex": "Модель для сложных задач",
    "confirm_sound": "Звук при запросе разрешения",
    "cursor_mode": "Управление курсором",
    "uia_mode": "Чтение интерфейсов окон",
    "browser_attach_user_edge": "Работать в Edge владельца (с перезапуском)",
    "avatar_mode": "Поведение окна Кары",
    "avatar_android": "Андроид-стиль аватара",
    "avatar_brightness": "Яркость аватара",
    "avatar_pale": "Бледность аватара",
    "avatar_scale": "Размер аватара",
    "avatar_led": "Вид LED-индикатора",
    "model": "Модель Кары",
    "local_voice": "Локальный голос (клон)",
    "local_voice_dir": "Папка локального голоса",
    "local_voice_idle": "Освобождать память после, мин",
    "local_voice_engine": "Движок локального голоса",
    "local_voice_speed": "Скорость речи локального голоса",
    "local_voice_timbre": "Тембр локального голоса",
    "sources_enabled": "След источников",
    "sources_depth": "Сколько источников показывать",
    "sources_keep_days": "Сколько дней хранить след",
    "sources_show_unverified": "Показывать «не подтверждено»",
}


def _voice_threshold_defaults() -> tuple:
    """Пороги по умолчанию — те же, что у модуля распознавания голоса.

    Дублировать числа нельзя: движок подбирает их по замерам (своя речь даёт
    0.86–0.88, чужая 0.22–0.31), и настройки обязаны стартовать с теми же
    значениями, что и сам модуль. Без модуля (нет numpy/onnxruntime) остаются
    прежние 0.60/0.75 — Кара просто работает без проверки голоса.
    """
    try:
        from . import voice_id

        return float(voice_id.DEFAULT_LOW), float(voice_id.DEFAULT_HIGH)
    except Exception:  # noqa: BLE001 — голос необязателен для остального ядра
        return 0.60, 0.75


VOICE_THRESHOLD_LOW, VOICE_THRESHOLD_HIGH = _voice_threshold_defaults()


def _as_flag(value):
    """Галочка приходит и bool из трея, и строкой из окна настроек.

    None — значение непонятное, вызывающий покажет ошибку.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "да", "yes", "on", "вкл", "включено"):
        return True
    if text in ("0", "false", "нет", "no", "off", "выкл", "выключено", ""):
        return False
    return None


#: Публичное имя: ядру тоже нужно разбирать галочки из настроек (например,
#: confirm_sound), а логика разбора должна остаться одна.
as_flag = _as_flag


def workdir_root_problem(value: str) -> str:
    """Почему путь не годится как рабочая папка (пустая строка — годится).

    Корень профиля и корень диска Windows не даёт использовать для работы, а
    служебная папка Кары (%LOCALAPPDATA%\\Kara) — это её данные: память, история,
    профили голоса. Рабочей папкой их делать нельзя, а смена рабочей папки их не
    касается: здесь только сравнение путей и никаких операций с диском.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        path = Path(text).expanduser()
    except (OSError, ValueError):
        return "путь не разобран"
    try:
        resolved = path.resolve()
    except OSError:
        resolved = Path(os.path.abspath(text))
    home = Path.home()
    try:
        home = home.resolve()
    except OSError:
        pass
    if resolved == home:
        return "это корень профиля — нужна папка внутри"
    if resolved.parent == resolved:
        return "это корень диска — нужна папка внутри"
    try:
        from . import paths

        data = paths.DATA_DIR.resolve()
    except Exception:  # noqa: BLE001 — без данных ядра проверяем только корни
        data = None
    if data is not None and resolved == data:
        return "это служебная папка Кары с памятью и историей"
    return ""


#: Что можно выбрать для распознавания речи. Пусто/auto — подобрать по компьютеру:
#: видеокарта есть — cuda и модель побольше, нет — процессор и small. Владелец
#: 09.12.2026: «Кара может оказаться и на слабом компьютере» — поэтому выбор её.
#: Уровни рассуждения модели. Пусто — «как в .env» (там medium). Шкала шлюза:
#: low/medium/high/max; числа не принимаются (проверено 22.11.2026).
REASONING_CHOICES = ("", "low", "medium", "high", "max")

STT_CHOICES = {
    "stt_model": ("", "small", "medium", "large-v3"),
    "stt_device": ("auto", "cpu", "cuda"),
    "stt_compute": ("auto", "int8", "int8_float16", "float32"),
    "stt_engine": ("whisper", "gigaam"),
}

DEFAULTS = {
    "ptt_key": PTT_KEY,
    "see_hotkey": SEE_HOTKEY,
    "clip_hotkey": CLIP_HOTKEY,
    "chat_key": "c",
    "tts_volume": 0.8,
    "ptt_mouse": MOUSE_PTT_OFF,
    # Распознавание говорящего: Кара понимает, хозяин обращается или чужой голос
    # (телевизор, коллега). Выключено — ведёт себя как раньше, без пометок.
    "voice_id_enabled": True,
    # «Реагировать только на хозяина»: речь не от хозяина не уходит в модель.
    # Включает ТОЛЬКО пользователь (трей/настройки), модель — нет.
    "ignore_other_voices": False,
    # Границы косинусной близости: ниже нижней — чужой, выше верхней — свой.
    #: Распознавание речи. Пусто/auto — подобрать по компьютеру (видеокарта и её
    #: объём). Владелец 09.12.2026: «Кара может оказаться и на слабом компьютере»
    #: — поэтому это НАСТРОЙКА, а не зашитое под одно железо значение.
    #: Уровень рассуждений: пусто — как в .env (medium). Владелец 15.12.2026
    #: попросил вынести в настройки: low — быстрее и дешевле, high/max — глубже.
    #: Автообновление с GitHub: при выходе новой версии Кара ставит её сама
    #: (просьба владельца 15.12.2026). Выключается галочкой в настройках.
    #: Язык: пусто — как при установке (KARA_LANGUAGE), иначе ru/en.
    "language": "",
    "auto_update": True,
    "reasoning_effort": "",
    "stt_model": "",
    "stt_device": "auto",
    "stt_compute": "auto",
    # Движок распознавания: "whisper" — faster-whisper (как у всех), "gigaam" —
    # GigaAM v3 (русская речь; модели ~200 МБ скачиваются отдельно). Если выбран
    # gigaam, а моделей нет — ядро тихо работает на Whisper.
    "stt_engine": "whisper",
    "voice_threshold_low": VOICE_THRESHOLD_LOW,
    "voice_threshold_high": VOICE_THRESHOLD_HIGH,
    # Доступ инструментов (команды и файлы). Режим переключает ТОЛЬКО пользователь
    # — в трее или настройках; у модели такого инструмента нет.
    # read → sandbox (рабочая папка) → workdir (полный доступ в рабочей папке).
    "access_mode": "sandbox",
    # Рабочая папка: внутри неё Кара работает свободно, выход — с разрешения.
    # Пусто — значит «Документы\Кара» (см. Kara._workdir).
    "workdir": "",
    # Разрешение выходить за рабочую папку. Включает ТОЛЬКО пользователь (трей):
    # ассистент не может расширить себе доступ сам.
    "allow_outside_paths": False,
    #: Спрашивать разрешение перед записью в ОТКРЫТЫЙ документ. Владелец
    #: может выключить (галочка в «Общих»), тогда Кара пишет сразу.
    "confirm_live_edit": True,
    #: Подключён ли движок Harness для сложных задач (галочка в «Общих»).
    "harness_enabled": False,
    #: Модель для многошаговых задач (со второго витка). Пусто — как основная.
    #: По умолчанию — «как основная» (пусто). Дорогая K3 тут стояла без
    #: доказанной пользы (в замерах отвечала так же, как DeepSeek), а платили
    #: за неё ×6 на каждом многошаговом ходу. Механизм оставлен: включается
    #: в настройках, если понадобится.
    "model_complex": "",
    # Короткий системный сигнал, когда Кара показывает панель подтверждения:
    # без него запрос легко пропустить, если окно скрыто или смотришь в другое.
    "confirm_sound": True,
    # Управление курсором (move/click/scroll). Включает ТОЛЬКО пользователь:
    # у модели переключателя нет. Поэтапное внедрение — по умолчанию «off»,
    # и только после включения владельцем клики идут без пошаговых вопросов.
    "cursor_mode": "off",
    # Чтение интерфейсов окон (ui_tree/ui_wait/ui_focus) и действия в них
    # (ui_click/ui_text/ui_scroll). Включает ТОЛЬКО пользователь: поэтапное
    # внедрение, по умолчанию «off».
    "uia_mode": "off",
    # Явная опция «работать в Edge владельца, перезапустив его»: по умолчанию
    # «off», потому что Edge 136+ блокирует отладку на основном профиле и
    # перезапуск ничего не даёт. Обычный путь — своё окно Кары с её профилем.
    "browser_attach_user_edge": "off",
    # Поведение окна аватара: «dialog» — Кара появляется на ход и сама уходит
    # через несколько секунд покоя; «manual» — висит на экране, пока её не
    # скроют руками. Раньше это жило ТОЛЬКО в настройках окна (клавиша M) и
    # терялось незаметно: одна случайная M — и Кара больше не исчезает
    # (жалоба владельца 17.11.2026). Теперь значение видно и меняется в
    # «Настройки…», а окно его слушается.
    "avatar_mode": "dialog",
    # Оформление окна аватара (просьба владельца 18.12.2026: вывести в «Настройки…»
    # вкладку «Аватар» — масштаб, яркость и прочее). Раньше это жило только в
    # user://settings.cfg окна и менялось клавишами, которые работали лишь при
    # фокусе на окне аватара; теперь одна правда в settings.json, вкладка
    # «Аватар» и живое применение через мост.
    "avatar_brightness": 0.49,   # множитель света (light_scale), 0.25–1.2
    "avatar_pale": 0.0,          # бледность кожи (pale_mix), 0–1
    "avatar_scale": 1.0,         # размер окна аватара: 600×900 × 0.8–1.5
    "avatar_android": True,      # андроид-стиль кожи (клавиша G в окне)
    # Личный вид LED-индикатора (25.12.2026): "ring" — кольцо с «К», как у всех;
    # "snowflake" — снежинка. Дефолт — ring: снежинка только у нашей Кары
    # (её settings.json); окно читает ключ из settings-сообщения.
    "avatar_led": "ring",
    # Модель Кары: выбор владельца в «Настройки…». Пусто — берём значение из
    # окружения (ZVENOAI_MODEL в .env), как было до появления настройки.
    # Список и подписи — MODEL_CHOICES; чужое значение не принимаем.
    "model": "",
    # Локальный голос (клон Светланы) — необязательная отдельная служба.
    # off — никогда; fallback — когда облако на предохранителе или отказало
    # (по умолчанию); always — только локальный, облако не трогаем вовсе.
    "local_voice": "fallback",
    # Папка компонента (пусто — %LOCALAPPDATA%\Kara\voice-local). Значение
    # читается в рантайме, каталог не проверяется на запись: компонент чужой.
    "local_voice_dir": "",
    # Через сколько минут простоя локальный голос освобождает память: модель
    # занимает 1,8 ГБ, а загрузка стоит 11–31 с (замеры 20.11.2026). Значение
    # уходит в компонент через POST /idle, а при начале хода Кара греет модель
    # заранее в фоне, чтобы пауза в разговоре не била по следующему ответу.
    "local_voice_idle": 5,
    # Движок локального голоса: f5-ru — выбор владельца по слуху (эталон 4 с, nfe 16,
    # RTF 0,67): по его оценке это ~85 % от оригинала, тогда как XTTS он назвал
    # неприемлемым. xtts-v2 остаётся доступным в списке (быстрее, RTF 0,50) — как
    # запасной, если модели F5 нет. Выбор уходит в компонент через POST /engine.
    "local_voice_engine": "f5-ru",
    # Скорость речи клона: 0.85 — текущий выбор владельца (он четыре раза просил
    # поменять темп руками). Значение уходит в компонент через POST /speed;
    # допустимые границы компонента — 0.5…1.5, поэтому своё число зажимаем.
    "local_voice_speed": 0.85,
    # Тембр (эталон) клона: energetic — выбор владельца по слуху. Имена — те,
    # что компонент знает в references; уходит через POST /reference.
    "local_voice_timbre": "energetic",
    # След источников: Кара помнит, ОТКУДА взято сказанное (поиск, открытые
    # страницы, страница из сообщения) и по просьбе «где это написано?»
    # показывает ссылки в окне. Сама ничего не показывает и в разговор не лезет.
    "sources_enabled": True,
    # Сколько источников показывать по просьбе.
    "sources_depth": 3,
    # Потолок хранения следа: и по числу записей, и по сроку. След — это история
    # ваших запросов, поэтому он не растёт бесконечно.
    "sources_keep_days": 30,
    # Показывать ли пометку «не подтверждено» человеку. По умолчанию — только по
    # просьбе: Кара не приговаривает это в каждой реплике.
    "sources_show_unverified": False,
}

#: Допустимые движки локального голоса (значения настройки local_voice_engine).
#: Порядок — как в списке окна: первым идёт выбор владельца (f5-ru), xtts-v2
#: остаётся запасным, если модели F5 нет.
LOCAL_VOICE_ENGINES = ("f5-ru", "xtts-v2")

#: Что предлагаем в списке скоростей: все проверены на целостность фраз.
#: Своё число из файла настроек не теряется — окно добавит его в список.
LOCAL_VOICE_SPEEDS = (0.80, 0.85, 0.90, 0.95, 1.00, 1.10)
#: Границы скорости у компонента (POST /speed): своё число зажимаем в них.
LOCAL_VOICE_SPEED_MIN = 0.5
LOCAL_VOICE_SPEED_MAX = 1.5
#: Имена эталонов (тембров) в компоненте — ровно как в его references.
LOCAL_VOICE_TIMBRES = ("even", "energetic", "calm", "question", "moderate")


def _known_modes() -> tuple:
    """Допустимые ступени доступа: из реестра инструментов, иначе — свои.

    Импорт ленивый: config.py подгружается очень рано, а реестр тянет за собой
    инструменты; заодно config остаётся рабочим без них (скрипты, установщик).
    """
    try:
        from .tools.registry import MODE_ORDER

        return tuple(MODE_ORDER)
    except Exception:  # noqa: BLE001 — без реестра живут те же три ступени
        return ("read", "sandbox", "workdir")


def apply_settings(patch, base=None):
    """Сливает патч с текущими настройками; возвращает (настройки, ошибки)."""
    s = dict(base if base is not None else DEFAULTS)
    errors = {}
    if not isinstance(patch, dict):
        return s, {"_": "Настройки должны быть объектом"}
    for field, raw in patch.items():
        if field not in DEFAULTS:
            continue
        if field in ("ptt_key", "see_hotkey", "clip_hotkey"):
            v = str(raw).strip().lower()
            if v in F_KEYS:
                s[field] = v
            else:
                errors[field] = "%s: клавиша F1–F12" % FIELD_NAMES[field]
        elif field == "chat_key":
            v = str(raw).strip().lower()
            if len(v) == 1 and v.isascii() and v.isalpha():
                if v in CHAT_KEY_BLOCKED:
                    errors[field] = "%s: буква занята аватаром (G, H, M, B)" % FIELD_NAMES[field]
                else:
                    s[field] = v
            else:
                errors[field] = "%s: одна латинская буква" % FIELD_NAMES[field]
        elif field == "tts_volume":
            try:
                v = float(raw)
            except (TypeError, ValueError):
                errors[field] = "%s: число от 0 до 1" % FIELD_NAMES[field]
            else:
                if 0.0 <= v <= 1.0:
                    s[field] = round(v, 2)
                else:
                    errors[field] = "%s: число от 0 до 1" % FIELD_NAMES[field]
        elif field == "ptt_mouse":
            try:
                v = int(raw)
            except (TypeError, ValueError):
                errors[field] = "%s: кнопка 4, 5 или «выкл»" % FIELD_NAMES[field]
            else:
                if v in MOUSE_PTT_CHOICES:
                    s[field] = v
                else:
                    errors[field] = "%s: только кнопка 4 или 5" % FIELD_NAMES[field]
        elif field in ("voice_id_enabled", "ignore_other_voices", "confirm_sound"):
            v = _as_flag(raw)
            if v is None:
                errors[field] = "%s: да или нет" % FIELD_NAMES[field]
            else:
                s[field] = v
        elif field in ("sources_enabled", "sources_show_unverified"):
            v = _as_flag(raw)
            if v is None:
                errors[field] = "%s: да или нет" % FIELD_NAMES[field]
            else:
                s[field] = v
        elif field == "sources_depth":
            try:
                v = int(raw)
            except (TypeError, ValueError):
                errors[field] = "%s: целое число от 1 до 5" % FIELD_NAMES[field]
            else:
                if 1 <= v <= 5:
                    s[field] = v
                else:
                    errors[field] = "%s: целое число от 1 до 5" % FIELD_NAMES[field]
        elif field == "sources_keep_days":
            # Потолок хранения следа: мусор и запредельные сроки не принимаем,
            # иначе история запросов разрастётся незаметно.
            try:
                v = int(raw)
            except (TypeError, ValueError):
                errors[field] = "%s: целое число дней от 1 до 365" % FIELD_NAMES[field]
            else:
                if 1 <= v <= 365:
                    s[field] = v
                else:
                    errors[field] = "%s: целое число дней от 1 до 365" % FIELD_NAMES[field]
        elif field in ("avatar_brightness", "avatar_pale", "avatar_scale"):
            # Оформление аватара: числа с границами; мусор не применяем и говорим.
            limits = {
                "avatar_brightness": (0.25, 1.2),
                "avatar_pale": (0.0, 1.0),
                "avatar_scale": (0.8, 2.5),
            }
            low, high = limits[field]
            try:
                v = float(raw)
            except (TypeError, ValueError):
                errors[field] = "%s: число от %.2f до %.2f" % (FIELD_NAMES[field], low, high)
            else:
                if low <= v <= high:
                    s[field] = round(v, 2)
                else:
                    errors[field] = "%s: число от %.2f до %.2f" % (FIELD_NAMES[field], low, high)
        elif field == "avatar_mode":
            # Как ведёт себя окно: само уходит в покое или висит, пока не скроют.
            # Непонятное значение не применяем — остаётся прежнее поведение.
            v = str(raw).strip().lower() if isinstance(raw, str) else ""
            if v in ("dialog", "manual"):
                s[field] = v
            else:
                errors[field] = "%s: диалоговый или ручной" % FIELD_NAMES[field]
        elif field in ("cursor_mode", "uia_mode", "browser_attach_user_edge"):
            v = str(raw).strip().lower() if isinstance(raw, str) else ""
            if v in ("off", "on"):
                s[field] = v
            else:
                errors[field] = "%s: выкл или вкл" % FIELD_NAMES[field]
        elif field in ("voice_threshold_low", "voice_threshold_high"):
            try:
                v = float(raw)
            except (TypeError, ValueError):
                errors[field] = "%s: число от -1 до 1" % FIELD_NAMES[field]
            else:
                if -1.0 <= v <= 1.0:
                    s[field] = round(v, 2)
                else:
                    errors[field] = "%s: число от -1 до 1" % FIELD_NAMES[field]
        elif field == "access_mode":
            # Ступень доступа выбирает только человек, и она обязана переживать
            # перезапуск: молчаливый сброс в песочницу РАСШИРЯЕТ права (был
            # выбран «только чтение» — стало «запись разрешена»), поэтому
            # непонятное значение не применяем, а оставляем прежнее и говорим.
            v = str(raw).strip().lower() if isinstance(raw, str) else ""
            if v in _known_modes():
                s[field] = v
            else:
                errors[field] = "%s: только чтение, песочница или полный доступ" % FIELD_NAMES[field]
                _log.warning(
                    "Настройка доступа не разобрана (%d символов) — оставляю %r",
                    len(str(raw)),
                    s.get(field, DEFAULTS[field]),
                )
        elif field == "workdir":
            if isinstance(raw, str) and raw.strip():
                value = raw.strip()
                problem = workdir_root_problem(value)
                if problem:
                    # Корень профиля/диска и служебная папка Кары рабочей быть не
                    # могут: там команды падают с «Отказано в доступе» (живая
                    # жалоба владельца), а данные Кары трогать нельзя.
                    errors[field] = "%s: %s" % (FIELD_NAMES[field], problem)
                    _log.warning("Рабочая папка не годится (%s) — оставляю прежнюю", problem)
                else:
                    s[field] = value
            elif raw not in ("", None):
                # Пустая строка — это «папка по умолчанию», а не ошибка;
                # а вот число или список в файле настроек — уже мусор.
                _log.warning("Рабочая папка в настройках не строка — оставляю прежнюю")
        elif field in ("allow_outside_paths", "confirm_live_edit", "harness_enabled", "auto_update", "avatar_android"):
            v = _as_flag(raw)
            if v is None:
                errors[field] = "%s: да или нет" % FIELD_NAMES[field]
            else:
                s[field] = v
        elif field == "avatar_led":
            v = str(raw or "").strip().lower()
            if v in ("ring", "snowflake"):
                s[field] = v
            else:
                errors[field] = "%s: ring или snowflake" % FIELD_NAMES[field]
        elif field == "language":
            text = str(raw or "").strip().lower()
            if text and text not in LANGUAGE_CHOICES:
                _log.warning("Язык: незнакомое «%s» — беру язык установки", raw)
                text = ""
            s[field] = text
        elif field == "reasoning_effort":
            text = str(raw or "").strip().lower()
            if text not in REASONING_CHOICES:
                _log.warning("Уровень рассуждений: незнакомое «%s» — беру как в .env", raw)
                text = ""
            s[field] = text
        elif field in ("stt_model", "stt_device", "stt_compute", "stt_engine"):
            #: Строка из известного набора. Незнакомое значение — не отказ, а «авто»:
            #: опечатка в файле настроек не должна лишать человека распознавания.
            text = str(raw or "").strip()
            if text and text not in STT_CHOICES.get(field, ()):
                _log.warning(
                    "%s: незнакомое значение «%s» — беру авто",
                    FIELD_NAMES.get(field, field), text,
                )
                text = ""
            s[field] = text
        elif field == "model":
            # Модель из списка MODEL_CHOICES; пусто — «как в .env». Чужое
            # значение не применяем: владелец видит ошибку, а не молча прежнюю
            # модель (и в журнал попадает понятная причина).
            v = str(raw).strip() if isinstance(raw, str) else ""
            if not v or v in MODEL_VALUES:
                s[field] = v
            else:
                errors[field] = "%s: выбери модель из списка" % FIELD_NAMES[field]
        elif field == "local_voice":
            # Три ступени голоса: облако → клон → встроенный. Непонятное
            # значение не применяем: остаётся прежнее поведение, и владелец видит
            # ошибку, а не молча получившийся «off».
            v = str(raw).strip().lower() if isinstance(raw, str) else ""
            if v in ("off", "fallback", "always"):
                s[field] = v
            else:
                errors[field] = "%s: выкл, запасной или всегда" % FIELD_NAMES[field]
        elif field == "local_voice_dir":
            # Папка компонента: пусто — «по умолчанию». Каталог не проверяем —
            # компонент необязателен, а его отсутствие штатно.
            if isinstance(raw, str):
                s[field] = raw.strip()
            elif raw in ("", None):
                s[field] = ""
            else:
                _log.warning("Папка локального голоса не строка — оставляю прежнюю")
        elif field == "local_voice_idle":
            # Минуты простоя локального голоса: целое 1…60. Непонятное значение
            # не применяем (остаётся прежнее), чтобы служба и настройка не
            # разъехались молча.
            try:
                v = int(raw)
            except (TypeError, ValueError):
                errors[field] = "%s: целое число минут от 1 до 60" % FIELD_NAMES[field]
            else:
                if 1 <= v <= 60:
                    s[field] = v
                else:
                    errors[field] = "%s: целое число минут от 1 до 60" % FIELD_NAMES[field]
        elif field == "local_voice_engine":
            # Движок локального голоса. Непонятное значение не применяем —
            # остаётся прежнее (по умолчанию быстрый XTTS), и владелец видит
            # ошибку, а не молча получившийся другой голос.
            v = str(raw).strip().lower() if isinstance(raw, str) else ""
            if v in LOCAL_VOICE_ENGINES:
                s[field] = v
            else:
                errors[field] = "%s: быстрый (XTTS) или красивый (F5)" % FIELD_NAMES[field]
        elif field == "local_voice_speed":
            # Скорость речи клона: число зажимаем в границы компонента (0.5…1.5),
            # мусор не применяем — остаётся прежнее значение.
            try:
                v = float(raw)
            except (TypeError, ValueError):
                errors[field] = "%s: число от 0,5 до 1,5" % FIELD_NAMES[field]
            else:
                s[field] = round(
                    min(max(v, LOCAL_VOICE_SPEED_MIN), LOCAL_VOICE_SPEED_MAX), 2
                )
        elif field == "local_voice_timbre":
            # Тембр: имя эталона из компонента. Непонятное не применяем —
            # остаётся прежнее, и владелец видит ошибку.
            v = str(raw).strip().lower() if isinstance(raw, str) else ""
            if v in LOCAL_VOICE_TIMBRES:
                s[field] = v
            else:
                errors[field] = "%s: выбери из списка тембров" % FIELD_NAMES[field]
    source = base if base is not None else DEFAULTS
    # Пороги проверяем вместе: по отдельности каждый может быть верным,
    # а вместе они бессмысленны (нижний обязан быть меньше верхнего).
    if float(s.get("voice_threshold_low", DEFAULTS["voice_threshold_low"])) >= float(
        s.get("voice_threshold_high", DEFAULTS["voice_threshold_high"])
    ):
        errors["voice_threshold_low"] = "Пороги: нижний должен быть меньше верхнего"
        errors["voice_threshold_high"] = "Пороги: верхний должен быть больше нижнего"
        s["voice_threshold_low"] = source.get("voice_threshold_low", DEFAULTS["voice_threshold_low"])
        s["voice_threshold_high"] = source.get("voice_threshold_high", DEFAULTS["voice_threshold_high"])
    seen = {}
    for field in ("ptt_key", "see_hotkey", "clip_hotkey"):
        # s.get(...) вместо s[...]: apply_settings вызывается и с неполным base
        seen.setdefault(s.get(field, DEFAULTS[field]), []).append(field)
    for fields in seen.values():
        if len(fields) > 1:
            for field in fields:
                errors[field] = "%s: клавиша занята другой функцией" % FIELD_NAMES[field]
                source = base if base is not None else DEFAULTS
                s[field] = source.get(field, DEFAULTS[field])
    return s, errors


def load_settings():
    """Настройки с диска (с кэшем по mtime+размеру файла).

    Кэш появился после аудита 27.11.2026: ``load_settings`` зовётся на каждом
    ходу (след источников) и из трея, а каждое чтение — это открытие файла и
    ``json.loads``. Ключ включает путь (проверки подменяют каталог данных) и
    пару (mtime, размер): правка файла снаружи кэш сбрасывает, а свой
    ``save_settings`` чистит его явно.
    """
    target = paths.resolve("settings.json")
    try:
        info = target.stat()
        key = (str(target), info.st_mtime_ns, info.st_size)
    except OSError:
        key = (str(target), None, None)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            return dict(cached)
    s = dict(DEFAULTS)
    raw = paths.read_text("settings.json")
    if raw is not None:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            s, _ = apply_settings(data, s)
    with _CACHE_LOCK:
        _CACHE.clear()
        _CACHE[key] = dict(s)
    return s


def save_settings(s):
    """Атомарная запись: обрыв не портит существующий файл."""
    target = paths.resolve("settings.json")
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(
        json.dumps(s, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temp, target)
    with _CACHE_LOCK:
        _CACHE.clear()
