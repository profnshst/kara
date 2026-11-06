"""Инструмент voice_profile: статус, регистрация и удаление голосовых профилей.

Зачем отдельный инструмент, а не пункт трея: владелец просит голосом («запомни
мой голос»), и Кара сама зовёт `voice_profile`. Регистрация пишет профиль в
каталог данных, а не в файлы пользователя, поэтому режим MODE_READ и
подтверждение не спрашивается: о регистрации просит сам владелец.

Голос — биометрия: инструмент показывает модели только имена профилей, число
записей и даты. Сами векторы не покидают voice/*.json и в ответ инструмента не
попадают (это же правило соблюдает core/voice_id.py).

Сбор трёх записей «с микрофона» делает ядро: инструмент только просит его
начать и сразу отвечает модели. Ждать 90 секунд внутри вызова инструмента
нельзя — модель должна успеть сказать «жду первую фразу».

Модуль обязан работать и без движка: любая проблема voice_id превращается в
понятный текст, исключений наружу нет.
"""

from pathlib import Path

from .. import log
from .registry import MODE_READ, REGISTRY, ToolSpec, register

_log = log.get("kara.tools.voice")

#: Имя профиля по умолчанию — так зовут владельца.
DEFAULT_NAME = "Хозяин"
#: Сколько записей просим с микрофона (совпадает с задумкой «три подхода»).
ENROLL_SAMPLES = 3
#: Ответ, когда модуля распознавания нет вовсе.
UNAVAILABLE = "Распознавание голоса недоступно."

#: Ядро Кары: у него берём общий объект VoiceId и просим собрать записи.
_CORE = None
#: Свой объект VoiceId, когда инструмент зовут без ядра (тесты, отладка).
_OWN_INSTANCE = None


def set_core(core) -> None:
    """Регистрирует ядро (у него инструмент спрашивает про записи с микрофона).

    Импорт voice_id и создание VoiceId живут в ядре: движок эмбеддингов должен
    быть один на процесс, иначе модель 80 МБ грузилась бы дважды.
    """
    global _CORE
    _CORE = core


def voice_module():
    """Модуль распознавания говорящего: одна точка загрузки (её подменяют тесты)."""
    from importlib import import_module

    return import_module("..voice_id", __package__)


def _settings() -> dict:
    core = _CORE
    settings = getattr(core, "settings", None)
    return settings if isinstance(settings, dict) else {}


def _instance(module):
    """Общий объект VoiceId: у ядра — свой, иначе свой на этот модуль."""
    core = _CORE
    getter = getattr(core, "voice_id_instance", None)
    if callable(getter):
        try:
            return getter()
        except Exception as e:  # noqa: BLE001 — без профилей инструмент живой
            _log.warning("Объект голоса недоступен: %s", e.__class__.__name__)
            return None
    global _OWN_INSTANCE
    if _OWN_INSTANCE is None:
        try:
            _OWN_INSTANCE = module.VoiceId()
        except Exception as e:  # noqa: BLE001
            _log.warning("Объект голоса не создался: %s", e.__class__.__name__)
            return None
    return _OWN_INSTANCE


def read_wav_pair(path):
    """(mono float32, частота) из wav или None. Как в voice_id: soundfile, иначе wave.

    Нужен ядру: проверка говорящего должна идти через ТОТ ЖЕ объект VoiceId, что
    хранит пороги из настроек. Модульный identify_wav берёт свой внутренний
    экземпляр с порогами по умолчанию, и настройки владельца ему были бы не указ.
    """
    try:
        import numpy
        import soundfile

        data, rate = soundfile.read(str(path), dtype="float32", always_2d=True)
        mono = data.mean(axis=1) if data.ndim > 1 else data
        return (numpy.ascontiguousarray(mono.reshape(-1), dtype="float32"), int(rate))
    except Exception:  # noqa: BLE001 — дальше пробуем стандартной библиотекой
        pass
    try:
        import wave

        import numpy

        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate()
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            raw = handle.readframes(handle.getnframes())
    except Exception as e:  # noqa: BLE001 — битый файл не роняет инструмент
        _log.warning("Не читается запись %s: %s", Path(str(path)).name, e.__class__.__name__)
        return None
    if not raw:
        return None
    if width == 2:
        data = numpy.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0
    elif width == 1:
        data = (numpy.frombuffer(raw, dtype="u1").astype("float32") - 128.0) / 128.0
    elif width == 4:
        data = numpy.frombuffer(raw, dtype="<i4").astype("float32") / 2147483648.0
    else:
        return None
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return numpy.ascontiguousarray(data.reshape(-1), dtype="float32"), int(rate)


def _clean_name(raw, module) -> str:
    """Имя профиля: короткое человеческое, а не путь.

    Модель иногда кладёт в name путь к файлу («C:\\…\\Проверка.wav»): живая проверка
    дала профиль с именем «C:\\Users\\user\\Documents\\Кара\\Проверка-Т» — обрезанный
    путь вместо имени. Поэтому если в имени есть признаки пути (слэш, обратный слэш
    или двоеточие — в именах файлов Windows их быть не может), берём последний
    компонент без расширения. Пустое имя заменяем умолчанием.
    """
    text = " ".join(str(raw or "").split()).strip("\"'")
    if any(mark in text for mark in ("\\", "/", ":")):
        text = Path(text.strip().rstrip("\\/")).stem or Path(text).name
        text = text.strip()
    limit = int(getattr(module, "MAX_STEM", 40) or 40)
    return text[:limit] or DEFAULT_NAME


def _status_text(module) -> str:
    """Человеческий статус: включено ли, готов ли движок, профили и пороги."""
    if module is None:
        return UNAVAILABLE
    settings = _settings()
    enabled = bool(settings.get("voice_id_enabled", True))
    ignore = bool(settings.get("ignore_other_voices", False))
    lines = ["Узнавать хозяина по голосу: %s." % ("включено" if enabled else "выключено")]
    lines.append(
        "Чужой голос: %s."
        % ("не выполняю, отвечаю отказом" if ignore else "выполняю как обычно")
    )
    instance = _instance(module)
    if instance is None:
        lines.append(UNAVAILABLE)
        return "\n".join(lines)
    try:
        lines.append("Движок: %s" % ("готов" if instance.ready else instance.reason))
        low, high = instance.thresholds()
        lines.append("Пороги: свой от %.2f, чужой ниже %.2f." % (high, low))
        profiles = instance.profiles()
    except Exception as e:  # noqa: BLE001 — статус не важнее ответа
        _log.warning("Статус голоса не собрался: %s", e.__class__.__name__)
        return "\n".join(lines + [UNAVAILABLE])
    if profiles:
        lines.append(
            "Профили: %s."
            % ", ".join(
                "%s (%s, %d зап.)" % (item["name"], item["created"][:10], item["samples"])
                for item in profiles
            )
        )
    else:
        lines.append("Профилей нет — скажи «запомни мой голос».")
    if getattr(_CORE, "_enroll", None) is not None:
        lines.append("Сейчас идёт запись голоса.")
    return "\n".join(lines)


def _list_text(module) -> str:
    if module is None:
        return UNAVAILABLE
    instance = _instance(module)
    if instance is None:
        return UNAVAILABLE
    try:
        names = [item["name"] for item in instance.profiles()]
    except Exception as e:  # noqa: BLE001
        _log.warning("Список профилей не собрался: %s", e.__class__.__name__)
        return UNAVAILABLE
    if not names:
        return "Записанных голосов нет."
    return "Записанные голоса: %s." % ", ".join(names)


def _begin_enroll(module, name) -> str:
    """Просит ядро собрать три записи: сам вызов инструмента не ждёт."""
    core = _CORE
    starter = getattr(core, "start_voice_enrollment", None)
    if not callable(starter):
        return "Запись голоса с микрофона сейчас недоступна (ядро не запущено)."
    try:
        return str(starter(_clean_name(name, module)))
    except Exception as e:  # noqa: BLE001 — модели нужен текст, а не трейсбек
        _log.warning("Не удалось начать запись голоса: %s", e.__class__.__name__)
        return "Не смогла начать запись голоса (%s)." % e.__class__.__name__


def _enroll_file(module, name, paths) -> str:
    """Профиль из готовых wav-файлов: нужно для приёмки и тестов без микрофона."""
    if module is None:
        return UNAVAILABLE
    raw_paths = [str(item) for item in (paths or []) if str(item or "").strip()]
    if not raw_paths:
        return "Нужны wav-файлы с записью голоса (paths) — минимум один."
    limit = int(getattr(module, "MAX_SAMPLES", 5) or 5)
    pairs = []
    for raw in raw_paths[:limit]:
        pair = read_wav_pair(raw)
        if pair is None:
            return "Не смогла прочитать файл: %s" % Path(raw).name
        pairs.append(pair)
    instance = _instance(module)
    if instance is None:
        return UNAVAILABLE
    try:
        result = instance.enroll(_clean_name(name, module), pairs)
    except Exception as e:  # noqa: BLE001 — VoiceIdError и прочее объясняем словами
        text = str(e).strip() or "не получилось"
        _log.warning("Профиль не сохранён: %s", e.__class__.__name__)
        return "Голос не сохранён: %s" % text
    extra = ""
    if len(raw_paths) > limit:
        extra = " (взяла первые %d файлов)" % limit
    return str(result) + extra


def _forget(module, name) -> str:
    """Удаление работает и при выключенном модуле — профили не должны залипать."""
    if module is None:
        return UNAVAILABLE
    instance = _instance(module)
    if instance is None:
        return UNAVAILABLE
    try:
        return str(instance.forget(_clean_name(name, module)))
    except Exception as e:  # noqa: BLE001
        _log.warning("Не удалось забыть голос: %s", e.__class__.__name__)
        return "Не смогла удалить профиль (%s)." % e.__class__.__name__


def voice_profile(args, ctx=None) -> str:
    """Обработчик инструмента: action = status | enroll | enroll_file | forget | list."""
    data = args if isinstance(args, dict) else {}
    action = str(data.get("action") or "status").strip().lower()
    try:
        module = voice_module()
    except Exception as e:  # noqa: BLE001 — без модуля инструмент отвечает текстом
        _log.warning("Модуль голоса недоступен: %s", e.__class__.__name__)
        module = None
    name = data.get("name")
    if action == "status":
        return _status_text(module)
    if action == "list":
        return _list_text(module)
    if action == "enroll":
        return _begin_enroll(module, name)
    if action == "enroll_file":
        return _enroll_file(module, name, data.get("paths"))
    if action == "forget":
        return _forget(module, name)
    return "Не поняла действие с голосом: нужно status, enroll, enroll_file, forget или list."


def register_voice() -> None:
    """Регистрирует инструмент голоса (повторный вызов безопасен)."""
    if REGISTRY.get("voice_profile") is not None:
        return
    register(
        ToolSpec(
            name="voice_profile",
            description=(
                "Голосовые профили: узнать состояние распознавания говорящего, "
                "запомнить голос хозяина (три записи по 3–5 секунд с микрофона), "
                "собрать профиль из готовых wav-файлов, забыть профиль, показать "
                "список записанных голосов. Векторы голоса наружу не отдаются."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["status", "enroll", "enroll_file", "forget", "list"],
                        "description": (
                            "status — что с распознаванием голоса; enroll — записать "
                            "голос с микрофона; enroll_file — из готовых wav-файлов; "
                            "forget — удалить профиль; list — имена профилей."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": (
                            "Короткое имя человека, чей это голос, например «Хозяин». "
                            "НЕ путь к файлу. По умолчанию «%s»" % DEFAULT_NAME
                        ),
                    },
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Пути к wav-файлам для enroll_file",
                    },
                },
                "required": [],
            },
            handler=voice_profile,
            mode=MODE_READ,
            category="voice",
        )
    )
    _log.info("Инструмент голоса зарегистрирован")
