"""ONNX-движок распознавания говорящего (без PyTorch).

Модель — SpeechBrain ECAPA-TDNN (spkrec-ecapa-voxceleb), экспортированная в ONNX
скриптом ``scripts/export_voice_model.py`` **вместе с извлечением признаков**:
на вход графа идёт сырой звук (16 кГц, mono, float32), на выходе — эмбеддинг
говорящего (192 числа, L2-норма). Поэтому в поставке не нужен ни torch, ни
torchaudio — только onnxruntime и файл модели (владелец просил не тащить
PyTorch: сотни мегабайт).

Приватность
-----------
Модуль **не делает сетевых вызовов вообще**: модель — локальный файл, onnxruntime
работает офлайн. Ни звук, ни эмбеддинг никуда не отправляются (аудит — task-24).

Поведение при проблемах
-----------------------
Если onnxruntime или модель недоступны, движок бросает :class:`EngineError` с
понятным текстом, а ``core/voice_id.py`` превращает это в «модуль не готов» и
тихо работает как раньше: распознавание говорящего — необязательная надстройка.
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path

import numpy

from . import log

_log = log.get("kara.voice.engine")

#: Частота, на которой обучена модель и которую ждёт граф.
SAMPLE_RATE = 16000
#: Короче этого модель не успевает «услышать» тембр — считаем запись непригодной.
MIN_SPEECH_SECONDS = 1.0
#: Длиннее этого не нужно: тембр слышен и в коротком фрагменте, а время растёт.
MAX_SPEECH_SECONDS = 20.0
MODEL_FILE_NAME = "ecapa.onnx"
#: Размерность эмбеддинга ECAPA-TDNN (spkrec-ecapa-voxceleb).
DIM = 192
#: Окно входа модели в секундах. Граф экспортирован с ФИКСИРОВАННОЙ длиной входа
#: (внутри Fbank STFT reshape не выводится при динамической оси), поэтому звук
#: нарезается окнами такого размера, а короткий — добивается нулями. Значение
#: можно переопределить в voice/model.json (window_seconds) или переменной
#: окружения KARA_VOICE_WINDOW.
WINDOW_SECONDS = 5.0
#: Шаг окон при длинной записи: перекрытие нужно, чтобы не потерять тембр на стыке.
HOP_SECONDS = 2.5
#: Порог тишины при обрезке краёв записи (RMS кадра 20 мс).
SILENCE_RMS = 0.004
#: Запас вокруг найденной речи, секунды.
TRIM_MARGIN = 0.15
#: Степень, в которой энергия окна определяет его вес при усреднении эмбеддингов.
#:
#: Зачем вообще веса. Живая запись длиннее 5 секунд режется на окна, и раньше они
#: усреднялись поровну. Но окно, попавшее в паузу или в фоновый шум, даёт эмбеддинг
#: «не того» — и поровну он портит отпечаток ровно так же, как окно с речью.
#: Замер на реальной речи (F:\kara_tts_lab\corpus\wav\0005.wav, профиль — 4 с чистой
#: речи, «было» — простое среднее): + 2 с паузы внутри -> 0,762; + 6 с паузы -> 0,639;
#: + 8 с фонового шума (rms 0,01) в хвосте -> 0,623. После правки — 0,768 / 0,712 /
#: 0,977. Живое сходство владельца со своим профилем падало с 0,86-0,88 до медианы
#: 0,70 именно из-за равноправных «пустых» окон.
#:
#: Почему rms^4, а не выбрасывание тихих окон. Выбрасывать окна нельзя: на короткой
#: записи окно может быть одно, и тогда выбрасывать нечего; к тому же жёсткий порог
#: «тихо/не тихо» — ступенька, которая на тихой речи выкидывает ВСЮ запись. Вес по
#: энергии — плавный: окно с речью весит много, окно с паузой — почти ноль, но
#: остаётся в среднем (не теряем тембр на стыках). Степень проверена замером: на шуме
#: в хвосте p=2 даёт 0,963, p=4 — 0,977, p=8 — 0,981 (разница 4 и 8 ничтожна), а на
#: длинной паузе внутри p=8 уже проигрывает (0,697 против 0,712 при p=4). Поэтому 4.
#: Веса нормируются к сумме 1, поэтому абсолютная громкость записи на результат не
#: влияет (тихая и громкая речь дают одинаковые веса).
WINDOW_WEIGHT_POWER = 4.0
_FRAME = 0.02


class EngineError(RuntimeError):
    """Движок недоступен: нет onnxruntime, нет модели или модель не читается."""


def model_candidates() -> list:
    """Где искать модель: явный путь, каталог данных, затем поставка."""
    items: list = []
    override = os.environ.get("KARA_VOICE_MODEL")
    if override:
        items.append(Path(override))
    try:
        from . import paths

        items.append(Path(paths.DATA_DIR) / "voice" / MODEL_FILE_NAME)
    except Exception:  # noqa: BLE001 — каталог данных не важнее попытки найти модель
        pass
    here = Path(__file__).resolve().parent
    items.append(here.parent / "voice" / MODEL_FILE_NAME)  # корень проекта/поставки
    items.append(here / "voice" / MODEL_FILE_NAME)
    return items


def find_model() -> Path | None:
    """Первый существующий файл модели (или None)."""
    for candidate in model_candidates():
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        except OSError:
            continue
    return None


def _verify_hash(model: Path) -> None:
    """Если рядом лежит .sha256 — сверяем: подменённая модель не должна работать."""
    sidecar = model.with_suffix(model.suffix + ".sha256")
    try:
        if not sidecar.is_file():
            return
        text = sidecar.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if not text:
        # Пустой файл-сумма (например, остался от неудачной сборки) — не повод
        # падать: проверять нечего, работаем как без него.
        return
    expected = text.split()[0].upper()
    if not expected:
        return
    digest = hashlib.sha256()
    try:
        with open(model, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError as exc:
        raise EngineError("Модель голоса не читается: %s" % exc.__class__.__name__) from exc
    if digest.hexdigest().upper() != expected:
        raise EngineError(
            "Файл модели голоса не совпал по контрольной сумме — использую запасной "
            "вариант (распознавание говорящего отключено)."
        )


def resample(samples: "numpy.ndarray", rate: int) -> "numpy.ndarray":
    """Приводит звук к 16 кГц линейной интерполяцией (без внешних зависимостей)."""
    data = numpy.asarray(samples, dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    data = numpy.ascontiguousarray(data.reshape(-1), dtype="float32")
    if rate <= 0 or rate == SAMPLE_RATE or data.size == 0:
        return data
    count = int(round(data.size * SAMPLE_RATE / float(rate)))
    if count <= 1:
        return data[:1]
    source = numpy.linspace(0.0, 1.0, num=data.size, endpoint=False)
    target = numpy.linspace(0.0, 1.0, num=count, endpoint=False)
    return numpy.interp(target, source, data).astype("float32")


def trim_silence(samples: "numpy.ndarray") -> "numpy.ndarray":
    """Обрезает тишину по краям записи (простой RMS-конверт, без VAD-библиотек)."""
    data = numpy.asarray(samples, dtype="float32").reshape(-1)
    frame = max(1, int(SAMPLE_RATE * _FRAME))
    if data.size < frame * 3:
        return data
    usable = data.size - (data.size % frame)
    frames = data[:usable].reshape(-1, frame)
    rms = numpy.sqrt(numpy.mean(frames * frames, axis=1) + 1e-12)
    loud = numpy.flatnonzero(rms >= SILENCE_RMS)
    if loud.size == 0:
        return data
    margin = int(SAMPLE_RATE * TRIM_MARGIN)
    start = max(0, int(loud[0]) * frame - margin)
    stop = min(data.size, (int(loud[-1]) + 1) * frame + margin)
    return data[start:stop]


def window_seconds(model: Path | None = None) -> float:
    """Размер окна входа модели: переменная окружения, манифест, затем умолчание."""
    override = os.environ.get("KARA_VOICE_WINDOW")
    if override:
        try:
            value = float(override)
            if value >= MIN_SPEECH_SECONDS:
                return value
        except ValueError:
            pass
    if model is not None:
        manifest = model.parent / "model.json"
        try:
            if manifest.is_file():
                import json

                data = json.loads(manifest.read_text(encoding="utf-8"))
                value = float(data.get("window_seconds") or 0.0)
                if value >= MIN_SPEECH_SECONDS:
                    return value
        except (OSError, ValueError):
            pass
    return WINDOW_SECONDS


def pad_repeat(data: "numpy.ndarray", window: int) -> "numpy.ndarray":
    """Добивает короткую запись повтором сигнала, а не тишиной.

    Модель ждёт фиксированные 5 секунд, а живая фраза часто короче. Тишина
    сдвигает статистику нормализации ECAPA (mean_var_norm считается по всей
    записи), и отпечаток «размывается». Замер на 2-секундных фрагментах: свой
    голос 0.78 → 0.83, худший чужой 0.32 → 0.25 — повтор и своих усиливает, и
    чужих отдаляет.
    """
    values = numpy.asarray(data, dtype="float32").reshape(-1)
    if values.size == 0:
        return numpy.zeros(window, dtype="float32")
    if values.size >= window:
        return values[:window]
    repeats = int(numpy.ceil(window / float(values.size)))
    return numpy.tile(values, repeats)[:window].astype("float32")


def window_rms(chunk: "numpy.ndarray") -> float:
    """RMS окна — сколько в нём энергии, то есть речи, а не тишины."""
    values = numpy.asarray(chunk, dtype="float32").reshape(-1)
    if values.size == 0:
        return 0.0
    return float(numpy.sqrt(numpy.mean(values * values) + 1e-12))


def window_weights(chunks) -> "numpy.ndarray":
    """Веса окон для усреднения эмбеддингов: ``rms^WINDOW_WEIGHT_POWER``, сумма 1.

    Окна НЕ выбрасываются: даже самое тихое остаётся в среднем с крошечным весом.
    Одно окно всегда получает вес 1.0 — результат совпадает с прежним поведением.

    Громкость записи не важна: перед возведением в степень rms делится на
    максимум, поэтому общий множитель громкости сокращается при нормировке.
    Полностью тихая запись (все rms = 0) даёт равные веса — то есть ровно то же
    среднее, что было раньше, и прежний честный отказ на пустом эмбеддинге.
    """
    values = [window_rms(chunk) for chunk in chunks]
    if not values:
        return numpy.array([], dtype="float64")
    rms = numpy.asarray(values, dtype="float64")
    peak = float(rms.max())
    if peak <= 0.0:
        # Сплошная тишина: взвешивать нечем — ведём себя как прежнее простое среднее.
        return numpy.full(rms.size, 1.0 / rms.size, dtype="float64")
    weights = (rms / peak) ** WINDOW_WEIGHT_POWER
    total = float(weights.sum())
    if total <= 0.0:  # pragma: no cover — защита от переполнения/недополнения
        return numpy.full(rms.size, 1.0 / rms.size, dtype="float64")
    return weights / total


class OnnxEngine:
    """Движок на onnxruntime: загрузка модели ленивая и однократная."""
    name = "onnx"
    dim = DIM

    def __init__(self, model_path=None):
        self._path = Path(model_path) if model_path else None
        self._session = None
        self._window = None
        self._lock = threading.Lock()

    @property
    def window(self) -> float:
        """Размер окна входа (из манифеста модели, если он есть)."""
        if self._window is None:
            self._window = window_seconds(self._path or find_model())
        return self._window

    # --- загрузка ---------------------------------------------------------

    @property
    def loaded(self) -> bool:
        return self._session is not None

    def load(self) -> None:
        """Загружает модель (один раз, потокобезопасно)."""
        if self._session is not None:
            return
        with self._lock:
            if self._session is not None:
                return
            try:
                import onnxruntime
            except ImportError as exc:
                raise EngineError(
                    "Не установлен onnxruntime — распознавание говорящего недоступно."
                ) from exc
            model = self._path or find_model()
            if model is None or not model.is_file():
                # Явно указанный, но отсутствующий файл — та же понятная причина,
                # а не «не загрузилась (NoSuchFile)» из недр onnxruntime.
                raise EngineError(
                    "Файл модели голоса не найден — распознавание говорящего недоступно."
                )
            _verify_hash(model)
            try:
                options = onnxruntime.SessionOptions()
                # Замер на этой машине: 1 поток — 316 мс на 3-секундном фрагменте,
                # 2 потока — 197 мс, 4 — 140 мс. Четыре потока заметно укладывают
                # отпечаток в требование «меньше 0,3 с» и при этом не занимают
                # процессор целиком (диалог важнее).
                options.intra_op_num_threads = max(1, min(4, os.cpu_count() or 1))
                options.log_severity_level = 3
                session = onnxruntime.InferenceSession(
                    str(model), sess_options=options, providers=["CPUExecutionProvider"]
                )
            except Exception as exc:  # noqa: BLE001 — любая беда = движок недоступен
                raise EngineError(
                    "Модель голоса не загрузилась (%s)." % exc.__class__.__name__
                ) from exc
            self._session = session
            _log.info("Движок голоса готов: %s", model.name)

    # --- работа -----------------------------------------------------------

    def embed(self, samples: "numpy.ndarray", rate: int) -> "numpy.ndarray":
        """Считает L2-нормированный эмбеддинг. Бросает EngineError, если нельзя."""
        self.load()
        data = trim_silence(resample(samples, rate))
        seconds = data.size / float(SAMPLE_RATE)
        if seconds < MIN_SPEECH_SECONDS:
            raise EngineError(
                "Запись слишком короткая (%.1f с) — для отпечатка голоса нужно "
                "не меньше %.1f с речи." % (seconds, MIN_SPEECH_SECONDS)
            )
        if seconds > MAX_SPEECH_SECONDS:
            data = data[: int(SAMPLE_RATE * MAX_SPEECH_SECONDS)]
        window = int(SAMPLE_RATE * self.window)
        chunks = list(self._windows(data, window))
        vectors = [self._embed_window(chunk) for chunk in chunks]
        if not vectors:
            raise EngineError("Отпечаток голоса получился пустым.")
        # Длинную запись усредняем по окнам, но с весом по энергии окна: паузы и
        # фоновый шум не должны размывать отпечаток (обоснование и цифры —
        # у WINDOW_WEIGHT_POWER). Одно окно — вес 1.0, поведение прежнее.
        weights = window_weights(chunks)
        mean = numpy.average(numpy.stack(vectors), axis=0, weights=weights)
        norm = float(numpy.linalg.norm(mean))
        if norm <= 1e-9:
            raise EngineError("Отпечаток голоса получился пустым.")
        return (mean / norm).astype("float32")

    @staticmethod
    def _windows(data: "numpy.ndarray", window: int):
        """Окна фиксированной длины: короткое добиваем повтором, длинное режем с шагом."""
        if data.size <= window:
            yield pad_repeat(data, window)
            return
        hop = max(1, int(SAMPLE_RATE * HOP_SECONDS))
        start = 0
        while start + window <= data.size:
            yield data[start : start + window]
            start += hop
        # Хвост добавляем, если он не совпал с последним окном (иначе дублирование).
        if (data.size - window) % hop != 0:
            yield data[-window:]

    def _embed_window(self, chunk: "numpy.ndarray") -> "numpy.ndarray":
        feed = numpy.ascontiguousarray(chunk.reshape(1, -1), dtype="float32")
        session = self._session
        if session is None:  # pragma: no cover — защита от гонки
            raise EngineError("Движок голоса не готов.")
        try:
            output = session.run(None, {"wav": feed})[0]
        except Exception as exc:  # noqa: BLE001 — модель не должна ронять диалог
            raise EngineError("Не удалось посчитать отпечаток голоса.") from exc
        vector = numpy.asarray(output, dtype="float32").reshape(-1)
        norm = float(numpy.linalg.norm(vector))
        if norm <= 1e-9:
            raise EngineError("Отпечаток голоса получился пустым.")
        return (vector / norm).astype("float32")


def get_engine(model_path=None) -> OnnxEngine:
    """Движок по умолчанию (создание дешёвое: модель грузится при первом вызове)."""
    return OnnxEngine(model_path)
