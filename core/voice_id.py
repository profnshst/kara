"""Распознавание говорящего по голосу: «свой», «чужой», «неуверен».

Зачем
-----
Кара должна понимать, кто к ней обращается: хозяин (Хозяин), другой человек из
дома или посторонний источник (телевизор, колонки, радио). Модуль считает
отпечаток голоса (эмбеддинг) выбранным движком и сравнивает его с сохранёнными
профилями косинусной близостью.

Тихий отказ — главное правило
-----------------------------
Если профилей нет, модуль выключен или модель не загрузилась, ``identify``
возвращает ``VERDICT_NONE`` («проверять нечем»), а НЕ «чужой». Иначе с включённым
«игнорировать чужих» Кара перестала бы отвечать вообще всем. ``identify`` вообще
никогда не бросает исключение: он в горячем пути диалога, где молчание важнее
диагностики.

Приватность
-----------
Голос — биометрия. Векторы живут только в файлах ``paths.DATA_DIR/voice/*.json``
и НИКОГДА не попадают ни в лог, ни в тексты исключений. Сетевых вызовов нет ни в
одном пути модуля. Профиль можно удалить командой «забудь голос»; удаление
работает даже когда модуль выключен или модель недоступна.

Зависимости
-----------
Модуль импортирует только стандартную библиотеку и numpy. Движок эмбеддингов
спрятан за протоколом :class:`Engine` и подгружается лениво: поставка использует
ONNX (``core/voice_engine_onnx.py``), тесты — свой FakeEngine. Чтение wav
(``identify_wav``) берёт soundfile, только если он есть, иначе stdlib ``wave``.
"""

from __future__ import annotations

import datetime
import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy

from . import log, paths

_log = log.get("kara.voice")

#: Движок выбирается сам (сейчас это ONNX-движок из поставки).
ENGINE_AUTO = "auto"
#: Имена движков, которые модуль умеет поднимать сам.
ENGINE_ONNX = "onnx"

#: Голос уверенно совпал с ОДНИМ ИЗ СОХРАНЁННЫХ ПРОФИЛЕЙ.
#: Имя обманчиво: это НЕ «говорит хозяин». Профилей может быть несколько (у
#: владельца — свой и жены), и вердикт считается по абсолютному сходству, не
#: сравнивая людей между собой. Кто именно опознан — в поле ``Match.name``;
#: текст для промпта обязан называть человека, а не говорить «хозяин»
#: (живая жалоба владельца 18.11.2026: Кара путала его с женой).
VERDICT_OWNER = "owner"
#: Голос не совпал ни с одним сохранённым профилем.
VERDICT_OTHER = "other"
#: Сходство между границами — решать по остальным признакам.
VERDICT_UNSURE = "unsure"
#: Проверять нечем: модуль выключен, профилей нет или модель не загрузилась.
VERDICT_NONE = "none"

#: Границы косинусной близости для ECAPA-TDNN.
#: Замер на реальном движке (два диктора, по три фразы, усреднённый профиль):
#: свои фразы дают 0.86–0.88, чужие 0.22–0.31 — зазор 0.55. Прежние 0.60/0.75
#: из брифа для нашей связки высоковаты: часть своих фраз уходила бы в
#: «неуверенно». Итоговые значения подберёт приёмка на живых записях владельца
#: (task-25), поэтому пороги остаются настраиваемыми через set_thresholds().
DEFAULT_LOW = 0.45
DEFAULT_HIGH = 0.60

#: Частота, к которой приводим звук (на ней обучена модель).
SAMPLE_RATE = 16000
#: Короче этого запись непригодна для отпечатка.
MIN_SECONDS = 1.0
#: Больше пяти профилей владелец не просил.
MAX_PROFILES = 5
#: Записей на один профиль: 1..5 (владелец называет три подхода по 3–5 с).
MAX_SAMPLES = 5
#: Ограничение на длину имени файла профиля.
MAX_STEM = 40

#: Подкаталог каталога данных, где лежат профили (там же может лежать модель).
VOICE_DIR_NAME = "voice"
FILE_SUFFIX = ".json"
#: Хвост временного файла: `*.json` его не видит, значит не примет за профиль.
TEMP_SUFFIX = ".kara-tmp"


class VoiceIdError(RuntimeError):
    """Понятная пользователю ошибка регистрации/удаления голоса."""


class Engine(Protocol):
    """Движок эмбеддингов: подменяется в тестах и при смене модели."""

    name: str
    dim: int

    def embed(self, samples: "numpy.ndarray", rate: int) -> "numpy.ndarray":
        """L2-нормированный float32-вектор голоса для mono-звука."""
        ...


@dataclass
class Match:
    """Результат проверки говорящего."""

    verdict: str
    name: str = ""
    score: float = 0.0
    reason: str = ""


# --- вспомогательные функции ---------------------------------------------


def _now_iso() -> str:
    """Момент создания профиля в местном времени со смещением (для показа)."""
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def _safe_stem(name: str) -> str:
    """Имя профиля -> безопасное имя файла (буквы/цифры/дефис/подчёркивание).

    Пробелы становятся подчёркиваниями, всё остальное (точки, слэши, кавычки)
    выбрасывается — заодно отпадает возня с «..\\..» в имени.
    """
    kept = []
    for char in str(name).strip():
        if char.isalnum() or char in "-_":
            kept.append(char)
        elif char.isspace():
            kept.append("_")
    return "".join(kept).strip("-_")[:MAX_STEM]


def _clean_name(name) -> str:
    """Имя для хранения: без управляющих символов и лишних пробелов."""
    text = "".join(" " if ch.isspace() else ch for ch in str(name or ""))
    text = "".join(ch for ch in text if ch.isprintable())
    return " ".join(text.split()).strip()


def _as_mono_float32(samples):
    """Приводит что угодно к mono float32 1-D. None — если это не звук."""
    if samples is None:
        return None
    try:
        data = numpy.asarray(samples, dtype="float32")
    except (TypeError, ValueError):
        return None
    if data.size == 0:
        return None
    if data.ndim > 1:
        data = data.mean(axis=1)
    data = numpy.ascontiguousarray(data.reshape(-1), dtype="float32")
    if not bool(numpy.all(numpy.isfinite(data))):
        return None
    return data


def _resample(data, rate: int):
    """Линейная интерполяция к 16 кГц — своими руками, без внешних зависимостей."""
    if rate <= 0 or rate == SAMPLE_RATE or data.size == 0:
        return data
    count = int(round(data.size * SAMPLE_RATE / float(rate)))
    if count <= 1:
        return data[:1]
    source = numpy.linspace(0.0, 1.0, num=data.size, endpoint=False)
    target = numpy.linspace(0.0, 1.0, num=count, endpoint=False)
    return numpy.interp(target, source, data).astype("float32")


def _normalize(vector):
    """L2-нормировка. None, если вектор пустой или нечисловой."""
    try:
        data = numpy.asarray(vector, dtype="float32").reshape(-1)
    except (TypeError, ValueError):
        return None
    if data.size == 0 or not bool(numpy.all(numpy.isfinite(data))):
        return None
    norm = float(numpy.linalg.norm(data))
    if norm <= 1e-9:
        return None
    return (data / norm).astype("float32")


def _load_failure_text(exc: Exception) -> str:
    """Причина отказа при загрузке модели — векторов тут быть не может.

    Загрузка идёт до всякого звука, поэтому человеческий текст движка
    («не установлен onnxruntime», «файл модели не найден») безопасно показать:
    пользователю важно понимать, чего не хватает.
    """
    text = str(exc).strip()
    if text:
        return text[:200]
    return "Модель голоса не загрузилась (%s)." % type(exc).__name__


def _engine_failure_text(exc: Exception) -> str:
    """Причина отказа при вычислении отпечатка — БЕЗ векторов.

    Движок поставки бросает EngineError с готовым человеческим текстом, его и
    показываем. Любое другое исключение может тащить в сообщении значения
    массива (то есть биометрию), поэтому наружу уходит только имя класса.
    """
    if type(exc).__name__ == "EngineError" and str(exc).strip():
        return str(exc).strip()
    return "Движок голоса не смог посчитать отпечаток (%s)." % type(exc).__name__


def _plural_records(count: int) -> str:
    """«1 запись», «3 записи», «5 записей» — как в тексте для пользователя."""
    tail = count % 100
    if 11 <= tail <= 14:
        return "записей"
    tail = count % 10
    if tail == 1:
        return "запись"
    if 2 <= tail <= 4:
        return "записи"
    return "записей"


# --- загрузка движка ------------------------------------------------------

_ENGINE_LOCK = threading.Lock()
_ENGINE_CACHE: dict = {}


def _load_engine(kind: str):
    """Лениво поднимает движок по имени. Возвращает (движок, причина отказа).

    Импорт ONNX-движка делается здесь, а не на уровне модуля: пока голосовой
    модуль выключен, ни onnxruntime, ни модель не трогаются вообще.
    """
    if kind not in (ENGINE_AUTO, ENGINE_ONNX):
        return None, "Движок голоса «%s» не поддерживается." % kind
    with _ENGINE_LOCK:
        cached = _ENGINE_CACHE.get(kind)
        if cached is None:
            try:
                from .voice_engine_onnx import get_engine

                cached = (get_engine(), "")
            except Exception as exc:  # noqa: BLE001 — движок необязателен
                cached = (
                    None,
                    "Движок голоса недоступен: %s." % type(exc).__name__,
                )
            _ENGINE_CACHE[kind] = cached
        return cached


def reset_engine_cache() -> None:
    """Сбрасывает кэш движков (нужно тестам и смене модели на ходу)."""
    with _ENGINE_LOCK:
        _ENGINE_CACHE.clear()


# --- чтение wav -----------------------------------------------------------


def _read_wav(path):
    """(mono float32, частота) из wav. Бросает исключение, если не вышло."""
    target = Path(path)
    try:
        import soundfile  # noqa: PLC0415 — уже зависимость проекта (mic/audio)
    except Exception:  # noqa: BLE001 — обойдёмся стандартной библиотекой
        soundfile = None
    if soundfile is not None:
        data, rate = soundfile.read(str(target), dtype="float32", always_2d=True)
        mono = data.mean(axis=1) if data.ndim > 1 else data
        return numpy.asarray(mono, dtype="float32").reshape(-1), int(rate)

    import wave  # noqa: PLC0415

    with wave.open(str(target), "rb") as handle:
        rate = handle.getframerate()
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        raw = handle.readframes(handle.getnframes())
    if width == 2:
        data = numpy.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0
    elif width == 1:
        data = (numpy.frombuffer(raw, dtype="u1").astype("float32") - 128.0) / 128.0
    elif width == 4:
        data = numpy.frombuffer(raw, dtype="<i4").astype("float32") / 2147483648.0
    else:
        raise ValueError("неподдерживаемая разрядность wav: %s" % width)
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return numpy.ascontiguousarray(data.reshape(-1), dtype="float32"), int(rate)


# --- основной класс -------------------------------------------------------


class VoiceId:
    """Профили голосов и проверка «свой/чужой» на косинусной близости.

    ``engine`` — имя движка (``ENGINE_AUTO``) либо готовый объект с методами
    :class:`Engine`: второй вариант нужен тестам и встраиванию, строковый
    интерфейс при этом не меняется.
    """

    def __init__(self, *, engine: str = ENGINE_AUTO, data_dir=None, enabled: bool = True) -> None:
        self._engine_kind = engine
        self._data_dir = Path(data_dir) if data_dir else None
        self._enabled = bool(enabled)
        self._low = DEFAULT_LOW
        self._high = DEFAULT_HIGH
        self._engine = None
        self._engine_error = ""
        self._lock = threading.Lock()

    # --- состояние --------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, value: bool) -> None:
        """Включает/выключает модуль. Профили при этом не трогаются."""
        self._enabled = bool(value)

    @property
    def ready(self) -> bool:
        """Модель загружена, профили читаются и модуль включён."""
        return self._ready_reason() == ""

    @property
    def reason(self) -> str:
        """Человеческое объяснение, почему модуль не готов (без секретов)."""
        return self._ready_reason()

    def _voice_dir(self):
        """Каталог профилей ``<данные>/voice``. None, если его не создать."""
        base = self._data_dir if self._data_dir is not None else Path(paths.DATA_DIR)
        folder = base / VOICE_DIR_NAME
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        return folder

    def _ready_reason(self) -> str:
        if not self._enabled:
            return "Распознавание говорящего выключено."
        if self._voice_dir() is None:
            return "Каталог профилей голоса недоступен."
        engine, error = self._ensure_engine()
        if engine is None:
            return error or "Движок голоса недоступен."
        return ""

    # --- движок -----------------------------------------------------------

    def _make_engine(self):
        """Готовый объект-движок или его имя -> (движок, причина отказа)."""
        kind = self._engine_kind
        if not isinstance(kind, str):
            return kind, ""
        return _load_engine(kind)

    def _ensure_engine(self):
        """(движок, причина). Модель грузится один раз и только под блокировкой."""
        if self._engine is not None:
            return self._engine, ""
        if self._engine_error:
            return None, self._engine_error
        with self._lock:
            if self._engine is not None:
                return self._engine, ""
            if self._engine_error:
                return None, self._engine_error
            engine, error = self._make_engine()
            if engine is None:
                self._engine_error = error or "Движок голоса недоступен."
                _log.warning("%s", self._engine_error)
                return None, self._engine_error
            loader = getattr(engine, "load", None)
            if callable(loader):
                try:
                    loader()
                except Exception as exc:  # noqa: BLE001 — модель не должна ронять диалог
                    self._engine_error = _load_failure_text(exc)
                    _log.warning("Модель голоса не загрузилась: %s", self._engine_error)
                    return None, self._engine_error
            self._engine = engine
            _log.info("Распознавание говорящего готово (движок %s).", getattr(engine, "name", "?"))
            return engine, ""

    # --- профили на диске -------------------------------------------------

    def _profile_files(self):
        folder = self._voice_dir()
        if folder is None:
            return []
        try:
            return sorted(folder.glob("*" + FILE_SUFFIX))
        except OSError:
            return []

    def _read_profile(self, path: Path):
        """Профиль с диска или None. Битый файл не должен ронять диалог."""
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _log.warning("Профиль голоса не читается (%s) — пропускаю.", path.name)
            return None
        if not isinstance(payload, dict):
            return None
        name = _clean_name(payload.get("name"))
        vector = _normalize(payload.get("vector"))
        if not name or vector is None:
            _log.warning("Профиль голоса повреждён (%s) — пропускаю.", path.name)
            return None
        try:
            samples = max(1, int(payload.get("samples") or 1))
        except (TypeError, ValueError):
            samples = 1
        created = payload.get("created")
        return {
            "name": name,
            "vector": vector,
            "dim": int(vector.size),
            "samples": samples,
            "created": created if isinstance(created, str) else "",
            "engine": payload.get("engine") if isinstance(payload.get("engine"), str) else "",
            "path": path,
        }

    def _load_profiles(self) -> list:
        items = []
        for path in self._profile_files():
            profile = self._read_profile(path)
            if profile is not None:
                items.append(profile)
        return items

    def _inside_voice_dir(self, path: Path) -> bool:
        """Страховка: модуль удаляет файлы только внутри своего каталога."""
        folder = self._voice_dir()
        if folder is None:
            return False
        try:
            resolved = Path(path).resolve()
            root = folder.resolve()
        except OSError:
            return False
        return resolved.parent == root

    def _free_path(self, name: str, existing: list) -> Path:
        """Свободное имя файла: чужой профиль одноимённым файлом не перетрём."""
        folder = self._voice_dir()
        stem = _safe_stem(name) or "profile"
        taken = {item["path"].name.lower() for item in existing}
        candidate = stem + FILE_SUFFIX
        if candidate.lower() not in taken:
            return folder / candidate
        for number in range(2, MAX_PROFILES + 2):
            candidate = "%s-%d%s" % (stem, number, FILE_SUFFIX)
            if candidate.lower() not in taken:
                return folder / candidate
        return folder / ("%s-%s%s" % (stem, os.urandom(3).hex(), FILE_SUFFIX))

    def _write_profile(self, path: Path, payload: dict) -> None:
        """Атомарная запись: временный файл рядом + os.replace."""
        temp = path.with_name(path.name + TEMP_SUFFIX)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
        except OSError as exc:
            try:
                temp.unlink()
            except OSError:
                pass
            raise VoiceIdError(
                "Не удалось сохранить профиль голоса (%s)." % type(exc).__name__
            ) from exc

    # --- публичный интерфейс ---------------------------------------------

    def profiles(self) -> list:
        """Список профилей без векторов: имя, число записей, дата создания."""
        try:
            items = self._load_profiles()
        except Exception:  # noqa: BLE001 — список не важнее работы Кары
            return []
        return [
            {"name": item["name"], "samples": item["samples"], "created": item["created"]}
            for item in sorted(items, key=lambda item: (item["created"], item["name"]))
        ]

    def thresholds(self) -> tuple:
        return (self._low, self._high)

    def set_thresholds(self, low: float, high: float) -> None:
        """Меняет границы. Мусор не принимаем: иначе решение станет случайным."""
        try:
            bottom = float(low)
            top = float(high)
        except (TypeError, ValueError):
            raise VoiceIdError("Пороги должны быть числами.") from None
        if not (-1.0 <= bottom < top <= 1.0):
            raise VoiceIdError(
                "Пороги должны идти по возрастанию и лежать в диапазоне от -1 до 1: "
                "нижний меньше верхнего."
            )
        self._low = bottom
        self._high = top

    def enroll(self, name: str, samples) -> str:
        """Запоминает голос: усредняет эмбеддинги записей в один профиль."""
        if not self._enabled:
            raise VoiceIdError(
                "Распознавание говорящего выключено — включи его в настройках и повтори."
            )
        clean = _clean_name(name)
        if not clean:
            raise VoiceIdError("Не поняла имя: назови его, например «Хозяин».")
        if self._voice_dir() is None:
            raise VoiceIdError("Каталог профилей голоса недоступен — запомнить не смогла.")

        items = list(samples or [])
        if not items:
            raise VoiceIdError("Нужна хотя бы одна запись голоса (лучше три по 3–5 секунд).")
        if len(items) > MAX_SAMPLES:
            raise VoiceIdError(
                "Слишком много записей (%d): для одного голоса хватит %d."
                % (len(items), MAX_SAMPLES)
            )

        engine, error = self._ensure_engine()
        if engine is None:
            raise VoiceIdError(error or "Движок голоса недоступен.")

        vectors = []
        for item in items:
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                raise VoiceIdError("Запись голоса должна быть парой (звук, частота).")
            vector, why = self._vector(item[0], item[1])
            if vector is None:
                raise VoiceIdError(why)
            vectors.append(vector)

        averaged = _normalize(numpy.mean(numpy.stack(vectors), axis=0))
        if averaged is None:
            raise VoiceIdError("Отпечаток голоса получился пустым — попробуй записать ещё раз.")

        existing = self._load_profiles()
        key = clean.casefold()
        same = next((item for item in existing if item["name"].casefold() == key), None)
        if same is None and len(existing) >= MAX_PROFILES:
            raise VoiceIdError(
                "Уже запомнено %d голосов — это предел. Сначала забудь один: «забудь голос»."
                % MAX_PROFILES
            )
        path = same["path"] if same is not None else self._free_path(clean, existing)
        if not self._inside_voice_dir(path):
            raise VoiceIdError("Отказалась писать профиль вне каталога голосов.")

        self._write_profile(
            path,
            {
                "name": clean,
                "dim": int(averaged.size),
                "vector": [float(value) for value in averaged],
                "samples": len(vectors),
                "created": _now_iso(),
                "engine": str(getattr(engine, "name", "") or ""),
            },
        )
        _log.info(
            "Запомнила голос %s (%d %s).",
            log.content(clean),
            len(vectors),
            _plural_records(len(vectors)),
        )
        return "Запомнила голос: %s (%d %s)" % (clean, len(vectors), _plural_records(len(vectors)))

    def forget(self, name: str) -> str:
        """Удаляет профиль и его файл. Работает и при выключенном модуле."""
        clean = _clean_name(name)
        if not clean:
            return "Не поняла, какой голос забыть — назови имя."
        key = clean.casefold()
        found = None
        for item in self._load_profiles():
            if item["name"].casefold() == key:
                found = item
                break
        if found is None:
            return "Не нашла голос с именем «%s» — возможно, он уже забыт." % clean
        if not self._inside_voice_dir(found["path"]):
            return "Не трогаю файл вне каталога голосов."
        try:
            found["path"].unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise VoiceIdError(
                "Не удалось удалить профиль голоса (%s)." % type(exc).__name__
            ) from exc
        _log.info("Забыла голос %s.", log.content(found["name"]))
        return "Забыла голос: %s" % found["name"]

    def _vector(self, samples, rate):
        """(вектор, причина). Причина непустая, если отпечаток не получился."""
        data = _as_mono_float32(samples)
        if data is None:
            return None, "Запись пустая или это не звук."
        try:
            rate = int(rate)
        except (TypeError, ValueError):
            return None, "Непонятная частота записи."
        if rate <= 0:
            return None, "Непонятная частота записи."
        if rate != SAMPLE_RATE:
            data = _resample(data, rate)
        seconds = data.size / float(SAMPLE_RATE)
        if seconds < MIN_SECONDS:
            return None, (
                "Запись слишком короткая (%.1f с) — для отпечатка нужно не меньше %.1f с речи."
                % (seconds, MIN_SECONDS)
            )
        engine, error = self._ensure_engine()
        if engine is None:
            return None, error or "Движок голоса недоступен."
        try:
            vector = engine.embed(data, SAMPLE_RATE)
        except Exception as exc:  # noqa: BLE001 — движок не должен ронять диалог
            return None, _engine_failure_text(exc)
        normalized = _normalize(vector)
        if normalized is None:
            return None, "Отпечаток голоса получился пустым."
        return normalized, ""

    def _decide(self, score: float) -> str:
        if score >= self._high:
            return VERDICT_OWNER
        if score <= self._low:
            return VERDICT_OTHER
        return VERDICT_UNSURE

    def identify(self, samples, rate: int) -> Match:
        """Проверяет говорящего. НИКОГДА не бросает исключение."""
        try:
            if not self._enabled:
                return Match(VERDICT_NONE, reason="Распознавание говорящего выключено.")
            profiles = self._load_profiles()
            if not profiles:
                return Match(VERDICT_NONE, reason="Профилей голоса ещё нет.")
            vector, why = self._vector(samples, rate)
            if vector is None:
                return Match(VERDICT_NONE, reason=why)
            engine, _error = self._ensure_engine()
            dim = int(getattr(engine, "dim", 0) or 0)
            usable = [item for item in profiles if dim <= 0 or item["vector"].size == dim]
            if not usable:
                return Match(
                    VERDICT_NONE,
                    reason="Сохранённые профили не подходят к текущей модели голоса.",
                )
            best = max(usable, key=lambda item: float(numpy.dot(item["vector"], vector)))
            score = float(numpy.dot(best["vector"], vector))
            verdict = self._decide(score)
            if verdict == VERDICT_OWNER:
                _log.debug("Голос опознан: %s.", log.content(best["name"]))
                return Match(
                    verdict,
                    name=best["name"],
                    score=round(score, 4),
                    reason="голос совпал с профилем «%s»" % best["name"],
                )
            if verdict == VERDICT_OTHER:
                reason = "голос не похож ни на один сохранённый профиль"
                return Match(verdict, name="", score=round(score, 4), reason=reason)
            # «Неуверенно» тоже называет ближайший профиль — как ГИПОТЕЗУ.
            # Раньше имя терялось, и модель не знала, кто говорит, а фактов в
            # памяти о двух людях много: она гадала и путала их (живая жалоба
            # владельца 18.11.2026: «Путает»). 171 такой ход в журнале, сходство
            # 0.40–0.60 — при пороге «свой» 0.60 туда попадала и речь хозяина.
            # Вызывающий обязан сказать словами, что это догадка.
            reason = "сходство между границами — ближайший профиль «%s»" % best["name"]
            _log.debug("Проверка говорящего: %s (ближайший профиль есть).", verdict)
            return Match(verdict, name=best["name"], score=round(score, 4), reason=reason)
        except Exception as exc:  # noqa: BLE001 — горячий путь: молчание важнее диагностики
            _log.warning("Проверка говорящего не удалась: %s.", type(exc).__name__)
            return Match(VERDICT_NONE, reason="Не удалось проверить голос.")


# --- обёртка для ядра -----------------------------------------------------

_SHARED_LOCK = threading.Lock()
_SHARED: dict = {}


def _shared(engine) -> VoiceId:
    """Общий экземпляр на движок: модель грузится один раз, а не на каждый wav."""
    if not isinstance(engine, str):
        return VoiceId(engine=engine)
    with _SHARED_LOCK:
        instance = _SHARED.get(engine)
        if instance is None:
            instance = VoiceId(engine=engine)
            _SHARED[engine] = instance
        return instance


def identify_wav(path, *, engine: str = ENGINE_AUTO) -> Match:
    """Проверяет говорящего в wav-файле. Никогда не бросает исключение."""
    try:
        samples, rate = _read_wav(path)
    except Exception as exc:  # noqa: BLE001 — битый файл не должен ронять диалог
        _log.warning("Запись голоса не читается: %s.", type(exc).__name__)
        return Match(VERDICT_NONE, reason="Не удалось прочитать запись голоса.")
    return _shared(engine).identify(samples, rate)


__all__ = [
    "ENGINE_AUTO",
    "ENGINE_ONNX",
    "VERDICT_OWNER",
    "VERDICT_OTHER",
    "VERDICT_UNSURE",
    "VERDICT_NONE",
    "DEFAULT_LOW",
    "DEFAULT_HIGH",
    "VoiceIdError",
    "Engine",
    "Match",
    "VoiceId",
    "identify_wav",
    "reset_engine_cache",
]
