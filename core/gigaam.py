# -*- coding: utf-8 -*-
"""GigaAM — русское распознавание речи и диаризация («кто что сказал»).

Владелец 26.12.2026: «подключить диаризацию с GigaAM».

Стек — sherpa-onnx (ONNX, без PyTorch):
  * GigaAM v3 transducer + пунктуация (MIT) — русская речь в текст;
  * pyannote segmentation-3.0 (MIT) — где и когда кто говорит;
  * CAM++ VoxCeleb (Apache-2.0) — «отпечаток» голоса (512 чисел);
  * Silero VAD (MIT) — где вообще есть речь.

Модели (~200 МБ) НЕ входят в поставку: ``ensure_models()`` кладёт их в
%LOCALAPPDATA%\\Kara\\gigaam (переопределяется KARA_GIGAAM_DIR). Без моделей
модуль честно отвечает «не установлены», а Кара работает как раньше (Whisper,
ECAPA): ни импорт, ни голосовой ход от этого не ломаются.

Потокобезопасность: движки грузятся лениво под замком (первый вызов ~1 с,
дальше 0.2–0.4 с на фразу — проверено на CPU).
"""

from __future__ import annotations

import os
import pathlib
import shutil
import tarfile
import tempfile
import threading
import time
import urllib.request

import numpy

from . import log, paths

_log = log.get("kara.gigaam")

#: Частота, на которой работают все модели (sherpa-onnx, 16 кГц моно).
SAMPLE_RATE = 16000
#: Сколько потоков отдаём onnxruntime (CPU; у владельца 4+ ядра).
THREADS = 4
#: Порог кластеризации диаризации. 1.0 (дефолт пайплайна) на живой паре голосов
#: сливал двух разных спикеров в одного; 0.3–0.7 их разделяет. Ставим 0.6.
DEFAULT_THRESHOLD = 0.6
#: Косинус между центроидами двух кластеров, выше которого это ОДИН голос:
#: лечит переразбиение одного говорящего (оверлап-сегмент pyannote).
MERGE_COS = 0.55
#: Минимальная длина реплики для голоса и для расшифровки.
MIN_TURN_SECONDS = 0.3
#: Короче этого диаризацию не запускаем (нечего кластеризовать).
MIN_DIARIZE_SECONDS = 1.0
#: Максимум символов текста, который отдаём наружу (защита от простыней).
MAX_TEXT_CHARS = 20000

#: Описание моделей: ключ → откуда и куда. Архивы распаковываются в свою папку.
MODELS = (
    {
        "key": "asr",
        "title": "GigaAM v3 (распознавание русской речи)",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
               "sherpa-onnx-nemo-transducer-punct-giga-am-v3-russian-2025-12-16.tar.bz2",
        "target": "asr",
        "archive": True,
        "size_mb": 162.3,
        "license": "MIT",
    },
    {
        "key": "segmentation",
        "title": "pyannote segmentation-3.0 (кто когда говорит)",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
               "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
        "target": "segmentation",
        "archive": True,
        "size_mb": 6.6,
        "license": "MIT",
    },
    {
        "key": "embedding",
        "title": "CAM++ VoxCeleb (отпечаток голоса)",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
               "speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
        "target": "embedding/campplus_voxceleb.onnx",
        "archive": False,
        "size_mb": 28.2,
        "license": "Apache-2.0",
    },
    {
        "key": "vad",
        "title": "Silero VAD (где речь)",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx",
        "target": "vad/silero_vad.onnx",
        "archive": False,
        "size_mb": 0.6,
        "license": "MIT",
    },
)

#: Что должно лежать внутри папок после распаковки.
_EXPECT = {
    "asr": ("encoder.int8.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"),
    "segmentation": ("model.int8.onnx",),
    "embedding": ("campplus_voxceleb.onnx",),
    "vad": ("silero_vad.onnx",),
}

_LOCK = threading.Lock()
_RECOGNIZER = None
_EMBEDDER = None
_DIARIZERS: dict = {}


class GigaamError(RuntimeError):
    """Понятная человеку причина, по которой GigaAM не сработала."""


def models_dir() -> pathlib.Path:
    """Где лежат модели: данные Кары (или KARA_GIGAAM_DIR — для проверок)."""
    override = os.environ.get("KARA_GIGAAM_DIR", "").strip()
    if override:
        return pathlib.Path(override)
    try:
        return pathlib.Path(paths.resolve("gigaam"))
    except Exception:  # noqa: BLE001 — без каталога данных просто «не установлено»
        return pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Kara" / "gigaam"


def _asr_dir() -> pathlib.Path:
    return models_dir() / "asr"


def _seg_model() -> pathlib.Path:
    return models_dir() / "segmentation" / "model.int8.onnx"


def _emb_model() -> pathlib.Path:
    return models_dir() / "embedding" / "campplus_voxceleb.onnx"


def _vad_model() -> pathlib.Path:
    return models_dir() / "vad" / "silero_vad.onnx"


def missing() -> list:
    """Какие модели не установлены (ключи из MODELS; пусто — всё на месте)."""
    out = []
    for item in MODELS:
        key = item["key"]
        folder = models_dir() / key
        for name in _EXPECT[key]:
            if not (folder / name).is_file():
                out.append(key)
                break
    return out


def _sherpa():
    try:
        import sherpa_onnx  # noqa: PLC0415 — тяжёлый импорт, только по требованию
        return sherpa_onnx
    except Exception as exc:  # noqa: BLE001
        raise GigaamError("sherpa-onnx не установлен: %s" % type(exc).__name__)


def status() -> dict:
    """Что с GigaAM: готов ли, что лежит, сколько места занимает."""
    miss = missing()
    size_mb = 0.0
    root = models_dir()
    try:
        for f in root.rglob("*"):
            if f.is_file():
                size_mb += f.stat().st_size / 1024 / 1024
    except OSError:
        pass
    return {
        "ready": not miss,
        "missing": miss,
        "models_dir": str(root),
        "installed_mb": round(size_mb, 1),
        "sherpa": _has_sherpa(),
    }


def _has_sherpa() -> bool:
    try:
        import sherpa_onnx  # noqa: F401,PLC0415
        return True
    except Exception:  # noqa: BLE001
        return False


def available() -> bool:
    """Готова ли GigaAM к работе: движок есть и все модели на месте."""
    return _has_sherpa() and not missing()


# --- установка моделей -------------------------------------------------------

def _curl_fetch(url: str, dest: pathlib.Path) -> bool:
    """Скачать через curl.exe (есть в Windows 10+). False — не вышло, пробуем urllib."""
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        return False
    import subprocess  # noqa: PLC0415 — только на время загрузки моделей

    try:
        done = subprocess.run(
            [curl, "-L", "--fail", "-sS", "--connect-timeout", "30", "--max-time", "1800",
             "-o", str(dest), url],
            timeout=1810, check=False,
        )
        return done.returncode == 0 and dest.is_file() and dest.stat().st_size > 1000
    except Exception:  # noqa: BLE001
        return False


def _download(url: str, dest: pathlib.Path, on_progress=None, name: str = "") -> None:
    """Скачать файл: сначала curl.exe, иначе urllib (с прогрессом). Ошибка — GigaamError."""
    dest = pathlib.Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if _curl_fetch(url, dest):
        return
    req = urllib.request.Request(url, headers={"User-Agent": "Kara/1.0 (Windows)"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            got = 0
            last = time.monotonic()
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                out.write(chunk)
                got += len(chunk)
                if on_progress is not None and time.monotonic() - last >= 0.5:
                    last = time.monotonic()
                    try:
                        on_progress(name, got, total)
                    except Exception:  # noqa: BLE001 — прогресс не важнее загрузки
                        pass
        if dest.stat().st_size < 1000:
            raise GigaamError("скачался пустой файл: %s" % name)
    except GigaamError:
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            if dest.exists():
                dest.unlink()
        except OSError:
            pass
        raise GigaamError("не удалось скачать %s (%s)" % (name, type(exc).__name__))


def _unpack(archive: pathlib.Path, target: pathlib.Path) -> None:
    """Распаковать tar.bz2 с одной папкой верхнего уровня в target."""
    target.mkdir(parents=True, exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="giga_unpack_"))
    try:
        with tarfile.open(archive, "r:bz2") as tar:
            tar.extractall(tmp, filter="data")
        roots = [p for p in tmp.iterdir()]
        src = roots[0] if len(roots) == 1 and roots[0].is_dir() else tmp
        for item in src.iterdir():
            dst = target / item.name
            if dst.exists():
                if dst.is_dir():
                    shutil.rmtree(dst)
                else:
                    dst.unlink()
            shutil.move(str(item), str(dst))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def ensure_models(on_progress=None) -> dict:
    """Скачать недостающие модели. Возвращает status() после установки.

    ``on_progress(name, got_bytes, total_bytes)`` — необязательный приёмник.
    """
    miss = set(missing())
    if not miss:
        return status()
    root = models_dir()
    root.mkdir(parents=True, exist_ok=True)
    for item in MODELS:
        key = item["key"]
        if key not in miss:
            continue
        target = root / item["target"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if item["archive"]:
            with tempfile.TemporaryDirectory(prefix="giga_dl_") as td:
                arc = pathlib.Path(td) / (key + ".tar.bz2")
                _download(item["url"], arc, on_progress, item["title"])
                _unpack(arc, target)
        else:
            _download(item["url"], target, on_progress, item["title"])
        _log.info("GigaAM: установлено — %s (%.1f МБ)", item["title"], item["size_mb"])
    st = status()
    if not st["ready"]:
        raise GigaamError("модели не установились: нет %s" % ", ".join(st["missing"]))
    return st


# --- загрузка движков --------------------------------------------------------

def _recognizer():
    global _RECOGNIZER
    if _RECOGNIZER is not None:
        return _RECOGNIZER
    with _LOCK:
        if _RECOGNIZER is not None:
            return _RECOGNIZER
        s = _sherpa()
        asr = _asr_dir()
        try:
            _RECOGNIZER = s.OfflineRecognizer.from_transducer(
                encoder=str(asr / "encoder.int8.onnx"),
                decoder=str(asr / "decoder.onnx"),
                joiner=str(asr / "joiner.onnx"),
                tokens=str(asr / "tokens.txt"),
                num_threads=THREADS,
                feature_dim=64,
                model_type="nemo_transducer",
                decoding_method="greedy_search",
            )
        except Exception as exc:  # noqa: BLE001
            raise GigaamError("GigaAM не загрузилась: %s" % type(exc).__name__)
        return _RECOGNIZER


def _embedder():
    global _EMBEDDER
    if _EMBEDDER is not None:
        return _EMBEDDER
    with _LOCK:
        if _EMBEDDER is not None:
            return _EMBEDDER
        s = _sherpa()
        try:
            _EMBEDDER = s.SpeakerEmbeddingExtractor(
                s.SpeakerEmbeddingExtractorConfig(model=str(_emb_model()), num_threads=THREADS)
            )
        except Exception as exc:  # noqa: BLE001
            raise GigaamError("CAM++ не загрузилась: %s" % type(exc).__name__)
        return _EMBEDDER


def _diarizer(threshold: float, num_clusters: int):
    key = (round(float(threshold), 2), int(num_clusters))
    cached = _DIARIZERS.get(key)
    if cached is not None:
        return cached
    with _LOCK:
        cached = _DIARIZERS.get(key)
        if cached is not None:
            return cached
        s = _sherpa()
        cfg = s.OfflineSpeakerDiarizationConfig(
            segmentation=s.OfflineSpeakerSegmentationModelConfig(
                pyannote=s.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(_seg_model())),
                num_threads=THREADS,
            ),
            embedding=s.SpeakerEmbeddingExtractorConfig(
                model=str(_emb_model()), num_threads=THREADS
            ),
            clustering=s.FastClusteringConfig(
                num_clusters=int(num_clusters), threshold=float(threshold)
            ),
            min_duration_on=0.3,
            min_duration_off=0.5,
        )
        if not cfg.validate():
            raise GigaamError("диаризация: модель сегментации или эмбеддингов не подходит")
        try:
            sd = s.OfflineSpeakerDiarization(cfg)
        except Exception as exc:  # noqa: BLE001
            raise GigaamError("диаризация не загрузилась: %s" % type(exc).__name__)
        _DIARIZERS[key] = sd
        return sd


def _reset_cache() -> None:
    """Сбросить загруженные движки (проверки, смена моделей)."""
    global _RECOGNIZER, _EMBEDDER
    _RECOGNIZER = None
    _EMBEDDER = None
    _DIARIZERS.clear()


# --- звук --------------------------------------------------------------------

def _resample(data: numpy.ndarray, rate: int) -> numpy.ndarray:
    if rate == SAMPLE_RATE or len(data) == 0:
        return data
    n = int(round(len(data) * SAMPLE_RATE / float(rate)))
    if n <= 1:
        return data[:n]
    return numpy.interp(
        numpy.linspace(0, len(data) - 1, n), numpy.arange(len(data)), data
    ).astype("float32")


def read_audio(path: str):
    """Прочитать аудио → (float32 mono 16 кГц, длительность в секундах).

    wav/flac/ogg — через soundfile; если файл не читается (mp3/m4a и прочее) и в
    системе есть ffmpeg — декодируем им. Иначе честная ошибка.
    """
    p = pathlib.Path(str(path))
    if not p.is_file():
        raise GigaamError("файл не найден: %s" % p.name)
    data = None
    rate = 0
    try:
        import soundfile as sf  # noqa: PLC0415

        data, rate = sf.read(str(p), dtype="float32", always_2d=False)
    except Exception:  # noqa: BLE001 — попробуем ffmpeg
        data = None
    if data is None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise GigaamError(
                "формат не читается (%s): нужен wav/flac/ogg или ffmpeg в системе" % p.suffix
            )
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="giga_ff_")) / "in.wav"
        import subprocess  # noqa: PLC0415

        try:
            subprocess.run(
                [ffmpeg, "-y", "-loglevel", "error", "-i", str(p), "-ac", "1",
                 "-ar", str(SAMPLE_RATE), "-f", "wav", str(tmp)],
                timeout=300, check=True,
            )
            import soundfile as sf  # noqa: PLC0415

            data, rate = sf.read(str(tmp), dtype="float32", always_2d=False)
        except Exception as exc:  # noqa: BLE001
            raise GigaamError("не удалось декодировать звук: %s" % type(exc).__name__)
        finally:
            shutil.rmtree(tmp.parent, ignore_errors=True)
    arr = numpy.asarray(data, dtype="float32")
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    arr = _resample(arr, int(rate or SAMPLE_RATE))
    return numpy.ascontiguousarray(arr, dtype="float32"), len(arr) / float(SAMPLE_RATE)


# --- распознавание -----------------------------------------------------------

def transcribe_samples(samples) -> str:
    """GigaAM: звук 16 кГц mono → текст."""
    s = numpy.asarray(samples, dtype="float32")
    if s.size == 0:
        return ""
    rec = _recognizer()
    stream = rec.create_stream()
    stream.accept_waveform(SAMPLE_RATE, s)
    rec.decode_stream(stream)
    return str(getattr(stream.result, "text", "") or "").strip()


def transcribe(path: str) -> str:
    samples, _sec = read_audio(path)
    return transcribe_samples(samples)


# --- отпечаток голоса --------------------------------------------------------

def embed_samples(samples) -> numpy.ndarray:
    """CAM++ (512 чисел) — вектор голоса для сравнения «свой/чужой»."""
    s = numpy.asarray(samples, dtype="float32")
    need = SAMPLE_RATE  # минимум 1 с
    if 0 < s.size < need:
        s = numpy.tile(s, int(numpy.ceil(need / float(s.size))))[:need]
    ex = _embedder()
    stream = ex.create_stream()
    stream.accept_waveform(SAMPLE_RATE, s)
    if not ex.is_ready(stream):
        return numpy.zeros(int(getattr(ex, "dim", 0) or 0), dtype="float32")
    return numpy.asarray(ex.compute(stream), dtype="float32")


def _cos(a, b) -> float:
    na = float(numpy.linalg.norm(a))
    nb = float(numpy.linalg.norm(b))
    if na <= 0 or nb <= 0:
        return 0.0
    return float(numpy.dot(a, b) / (na * nb))


def _merge_turns(segs, gap: float = 0.7):
    out = []
    for seg in sorted(segs, key=lambda x: x["start"]):
        if out and out[-1]["speaker"] == seg["speaker"] and seg["start"] <= out[-1]["end"] + gap:
            out[-1]["end"] = max(out[-1]["end"], seg["end"])
        else:
            out.append(dict(seg))
    return out


def _merge_by_centroid(segs, samples):
    """Слить кластеры, чьи центроиды голоса почти совпали (это один человек)."""
    if len(segs) <= 1:
        return segs
    vecs = {}
    for i, seg in enumerate(segs):
        a = max(0, int(seg["start"] * SAMPLE_RATE))
        b = min(len(samples), int(seg["end"] * SAMPLE_RATE))
        if b - a < int(MIN_TURN_SECONDS * SAMPLE_RATE):
            continue
        v = embed_samples(samples[a:b])
        if v.size and float(numpy.linalg.norm(v)) > 0:
            vecs.setdefault(seg["speaker"], []).append(v)
    cents = {}
    for sp, items in vecs.items():
        m = numpy.mean(numpy.stack(items), axis=0)
        n = float(numpy.linalg.norm(m))
        if n > 0:
            cents[sp] = m / n
    alias = {}
    ids = list(cents)
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            a, b = ids[i], ids[j]
            if _cos(cents[a], cents[b]) >= MERGE_COS:
                alias[b] = alias.get(a, a)
    if not alias:
        return segs
    out = []
    for seg in segs:
        sp = seg["speaker"]
        sp = alias.get(sp, sp)
        out.append({**seg, "speaker": sp})
    return _merge_turns(out)


def diarize_samples(samples, num_speakers: int = -1, threshold: float = DEFAULT_THRESHOLD):
    """Кто когда говорит: [{start, end, speaker}] (секунды от начала файла)."""
    s = numpy.asarray(samples, dtype="float32")
    if s.size < int(MIN_DIARIZE_SECONDS * SAMPLE_RATE):
        return [{"start": 0.0, "end": len(s) / float(SAMPLE_RATE), "speaker": 0}]
    sd = _diarizer(threshold, num_speakers)
    try:
        res = sd.process(s).sort_by_start_time()
    except Exception as exc:  # noqa: BLE001
        raise GigaamError("диаризация не удалась: %s" % type(exc).__name__)
    segs = [{"start": float(r.start), "end": float(r.end), "speaker": int(r.speaker)} for r in res]
    segs = _merge_turns(segs)
    try:
        segs = _merge_by_centroid(segs, s)
    except Exception as exc:  # noqa: BLE001 — склейка не обязательна
        _log.debug("GigaAM: склейка по центроидам не удалась (%s)", type(exc).__name__)
    return segs


def diarize(path: str, num_speakers: int = -1, threshold: float = DEFAULT_THRESHOLD):
    samples, _sec = read_audio(path)
    return diarize_samples(samples, num_speakers=num_speakers, threshold=threshold)


class GigaamStt:
    """Движок распознавания с тем же интерфейсом, что core/stt.Stt (Whisper).

    Ядро (main.ensure_stt) выбирает его, когда в настройках stt_engine = "gigaam"
    и модели установлены. Первая фраза грузит модель (~1 с), дальше 0.2–0.4 с.
    """

    #: Предел ожидания хода (main.release ждёт STT_TURN_TIMEOUT); GigaAM быстрая.
    timeout = 90.0

    def __init__(self, language: str = "ru"):
        self.language = "ru"
        self.device = "cpu"
        _recognizer()

    def transcribe(self, path: str) -> str:
        return transcribe(path)


def _ts(seconds: float) -> str:
    total = int(round(max(0.0, seconds)))
    return "%02d:%02d" % (total // 60, total % 60)


def cluster_samples(samples, turns) -> dict:
    """Звук каждого спикера из его реплик: {speaker: float32-массив}.

    Нужен, чтобы спросить голосовые профили «кто это» — по всему, что сказал
    спикер (а не по одной короткой реплике).
    """
    s = numpy.asarray(samples, dtype="float32")
    buckets = {}
    for turn in turns or ():
        a = max(0, int(turn["start"] * SAMPLE_RATE))
        b = min(len(s), int(turn["end"] * SAMPLE_RATE))
        if b > a:
            buckets.setdefault(int(turn["speaker"]), []).append(s[a:b])
    return {k: numpy.concatenate(v) for k, v in buckets.items()}


def format_diarized(turns, labels=None) -> str:
    """Текст «кто что сказал»: [мм:сс] Имя / Спикер N: реплика.

    ``labels`` — имена из голосовых профилей ({speaker: "Владимир"}); без них
    спикеры анонимные — «Спикер 1», «Спикер 2»… по порядку появления.
    """
    order = {}
    lines = []
    for turn in turns or ():
        sp = turn["speaker"]
        if sp not in order:
            order[sp] = len(order) + 1
        who = (labels or {}).get(sp) or ("Спикер %d" % order[sp])
        lines.append("[%s] %s: %s" % (_ts(turn["start"]), who, turn["text"]))
    text = "\n".join(lines)
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + "\n… (обрезано)"
    return text


def transcribe_diarized(path: str, num_speakers: int = -1,
                        threshold: float = DEFAULT_THRESHOLD, labels=None) -> dict:
    """Расшифровка «кто что сказал»: GigaAM + диаризация.

    ``labels`` — имена спикеров из профилей ({speaker: "Владимир"}, см.
    format_diarized). Возвращает {"text": готовый текст с подписями,
    "speakers": n, "turns": [...], "duration": сек, "seconds": сколько шло,
    "file": имя}.
    """
    t0 = time.monotonic()
    samples, duration = read_audio(path)
    if samples.size == 0:
        raise GigaamError("в файле нет звука")
    segs = diarize_samples(samples, num_speakers=num_speakers, threshold=threshold)
    turns = []
    for seg in segs:
        a = max(0, int((seg["start"] - 0.1) * SAMPLE_RATE))
        b = min(len(samples), int((seg["end"] + 0.1) * SAMPLE_RATE))
        if b - a < int(MIN_TURN_SECONDS * SAMPLE_RATE):
            continue
        try:
            text = transcribe_samples(samples[a:b])
        except Exception as exc:  # noqa: BLE001
            _log.warning("GigaAM: реплика не распозналась (%s)", type(exc).__name__)
            text = ""
        if text:
            turns.append({
                "start": float(seg["start"]),
                "end": float(seg["end"]),
                "speaker": int(seg["speaker"]),
                "text": text,
            })
    # Номера спикеров — по порядку первого появления: «Спикер 1», «Спикер 2»…;
    # если инструмент узнал кого-то по профилю — вместо номера имя (labels).
    text = format_diarized(turns, labels)
    return {
        "text": text,
        "speakers": len({t["speaker"] for t in turns}),
        "turns": turns,
        "duration": round(duration, 1),
        "seconds": round(time.monotonic() - t0, 1),
        "file": pathlib.Path(str(path)).name,
    }


__all__ = [
    "GigaamStt", "GigaamError", "MODELS", "DEFAULT_THRESHOLD", "available", "status", "missing",
    "models_dir", "ensure_models", "read_audio", "transcribe", "transcribe_samples",
    "diarize", "diarize_samples", "transcribe_diarized", "embed_samples",
    "cluster_samples", "format_diarized",
]
