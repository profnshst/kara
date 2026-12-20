# -*- coding: utf-8 -*-
"""Локальная резидентная служба голоса Кары (XTTS v2, клон голоса Светланы).

Назначение: держать модель в памяти и отдавать готовый звук по HTTP, чтобы
Каре не загружать 2 ГБ модели на каждый ответ. По простою модель выгружается,
видеопамять возвращается владельцу, процесс остаётся жить.

API (по нему подключается Кара)
------------------------------
GET  /health
    Без токена: {"ok": true}
    С заголовком X-Kara-Token: полное состояние —
      {"ok", "model", "voice", "device", "loaded", "sample_rate",
       "idle_seconds", "unload_after_seconds", "last_load_seconds",
       "last_synth_seconds", "last_audio_seconds", "last_text_chars",
       "pid", "torch", "gpu", "vram_allocated_mib"}
POST /say
    Заголовок X-Kara-Token обязателен.
    Тело: {"text": "...", "format": "wav"|"pcm"}
    Ответ: аудио. Для "wav" — Content-Type: audio/wav (PCM 16 бит, 24 кГц, моно).
    Для "pcm" — Content-Type: application/octet-stream, СЫРОЙ float32
    LITTLE-ENDIAN, моно, 24 кГц (ровно то, что принимает core/audio.py).
    Заголовки: X-Audio-Rate: 24000, X-Audio-Channels: 1,
               X-Audio-Format: f32le, X-Audio-Seconds: <длительность>.
POST /warm
    Заголовок X-Kara-Token обязателен. Тело не нужно. Грузит модель заранее
    (работает и когда модель выгружена) и делает пробный синтез для замера.
POST /idle
    Заголовок X-Kara-Token обязателен. Тело: {"seconds": 300}
    Ответ: {"ok": true, "unload_after_seconds": 300}
    Меняет порог простоя на ходу: 30…3600 секунд, только целые.
    Мусор и выход за границы → 400 с понятным текстом. Сторож и /health
    видят новое значение сразу, перезапуск не нужен.
POST /shutdown
    Заголовок X-Kara-Token обязателен. Останавливает службу.

Сколько модель живёт в памяти: по умолчанию 300 с тишины (переопределяется
KARA_LOCAL_VOICE_IDLE и на ходу — через POST /idle).

Запуск: python server.py [--selftest]
"""
import argparse
import base64
import gc
import hmac
import io
import json
import os
import re
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

#: Нормализация текста перед синтезом (символы и сокращения → слова).
#: Порядок в синтезе: нормализация → RUAccent (ударения и «ё») → генерация.
from normalize import normalize_text
#: Личный список ударений: накладывается ПОВЕРХ RUAccent и всегда выигрывает.
#: protect_marks/restore_marks — чтобы метки, присланные Карой, пережили RUAccent.
from stress_personal import apply_personal, load_personal, protect_marks, restore_marks

# --- пути: компонент живёт отдельно от Кары ---------------------------------
DEFAULT_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "Kara" / "voice-local"
BASE = Path(os.environ.get("KARA_LOCAL_VOICE_DIR") or DEFAULT_DIR)
VOICE_DIR = BASE / "voice"
REF_AUDIO = VOICE_DIR / "reference.wav"
REF_TEXT_FILE = VOICE_DIR / "reference.txt"
TOKEN_FILE = Path(os.environ.get("KARA_LOCAL_VOICE_TOKEN_FILE") or (BASE / "token.txt"))
LOG_DIR = BASE / "logs"
LOG_FILE = LOG_DIR / "service.log"
#: Настройки компонента (какой движок по умолчанию, параметры F5). Пояснения — в README.
CONFIG_FILE = BASE / "config.json"

HOST = "127.0.0.1"
PORT = int(os.environ.get("KARA_LOCAL_VOICE_PORT", "8756"))
#: Сколько секунд тишины терпим, прежде чем выгрузить модель из видеопамяти.
#: 300 с (пять минут): замеры показали, что прежние 180 с срабатывали на
#: 181–183 с, а каждая загрузка модели стоит 11–31 с (в среднем 15,6) — любая
#: пауза в разговоре дольше трёх минут наказывала следующий ответ.
#: Значение можно поменять на ходу через POST /idle (Кара выставляет его из
#: своих настроек).
IDLE_SECONDS = float(os.environ.get("KARA_LOCAL_VOICE_IDLE", "300"))
#: Разумные границы для смены таймаута на ходу: меньше 30 с — служба будет
#: грузить модель почти на каждый ответ, больше часа — смысл выгрузки теряется.
IDLE_MIN = 30.0
IDLE_MAX = 3600.0
#: Границы темпа речи для POST /speed. Меньше 0.5 — речь «жуёт» и синтез очень
#: долгий, больше 1.5 — F5 захлёбывается и глотает окончания.
#: Сколько знаков в секунду читает клон при обычном темпе. Замер 18.12.2026 на
#: РЕАЛЬНО произносимом (после нормализации и ударений) тексте: 15,4–16,5 знаков/с
#: при speed 0,95. Прежние 10,0 были занижены: проверка темпа считала «быстрой»
#: почти КАЖДУЮ фразу и синтезировала её дважды — ответ звучал с провалами
#: (живой случай 18.12.2026: «голос падает»; на 131 знак — 18,35 с речи и
#: ~25 с синтеза вместо ~12).
CHARS_PER_SECOND = 15.5
#: Темп (speed), при котором снят замер: ожидание пересчитывается пропорционально.
PACING_SPEED_BASE = 0.95
#: Короче этого текста темп не проверяем: на коротких фразах доля случайности выше.
PACING_MIN_SECONDS = 4.0
#: Если звук короче ожидаемого во столько раз — синтез повторяем (реально
#: «тараторящие» выборки F5 — на 20+ % быстрее обычного).
PACING_MIN_RATIO = 0.85
#: Сколько раз повторяем (больше — только дольше ждать).
PACING_RETRIES = 1

SPEED_MIN = 0.5
SPEED_MAX = 1.5
#: Как часто проверяем простой.
IDLE_TICK = 5.0
SAMPLE_RATE = 24000
MODEL_ID = "xtts-v2"
VERSION = "1.0.0"
TOKEN_HEADER = "X-Kara-Token"
MAX_TEXT_CHARS = 2000
#: Сколько ждём освобождения синтеза, прежде чем честно ответить «занято».
#: Синтез сериализован (ни XTTS, ни F5 не потокобезопасны), и раньше второй
#: /say молча ждал первого до таймаута клиента (находка аудита task-124).
SAY_BUSY_TIMEOUT = 2.0
#: Прогрев — длинная операция, ему ждать дольше: он и так запускается фоном.
WARM_BUSY_TIMEOUT = 10.0
#: Что посоветовать клиенту в Retry-After, секунды.
RETRY_AFTER_SECONDS = 2
#: Пробная фраза: её синтез при прогреве даёт честную скорость на этой машине.
WARM_PROBE_TEXT = "Проверка голоса. Раз, два, три."

_log_lock = threading.Lock()


def log(message: str) -> None:
    """Пишет строку в журнал и в stderr (у службы нет консоли — только файл)."""
    line = "%s  %s" % (time.strftime("%d.%m.%Y %H:%M:%S"), message)
    with _log_lock:
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with open(LOG_FILE, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass
        try:
            print(line, file=sys.stderr, flush=True)
        except Exception:
            pass


def read_token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def cut_text(text: str) -> str:
    """Обрезает слишком длинный текст и ЧЕСТНО пишет об этом в журнал.

    Молчаливая обрезка означала, что владелец слышит только начало ответа и не
    знает, что остальное не озвучено (находка аудита task-124). Клиенту об этом
    сообщает обработчик заголовком X-Truncated.
    """
    if len(text) > MAX_TEXT_CHARS:
        log("Текст обрезан для синтеза: %d знаков вместо %d" % (MAX_TEXT_CHARS, len(text)))
        return text[:MAX_TEXT_CHARS]
    return text


def save_idle_to_config(seconds: int) -> None:
    """Записывает порог простоя в config.json, чтобы он пережил перезапуск службы.

    Раньше POST /idle менял порог ТОЛЬКО в памяти: после перезапуска служба
    читала старое значение из config.json и настройка владельца терялась
    (так порог дважды сбрасывался на 300 с). Теперь он ещё и сохраняется.

    Меняем ТОЛЬКО значение idle_seconds, текст файла не переформатируем:
    в config.json лежат человеческие пояснения, и json.dump переписал бы их
    в одну нечитаемую строку. Ошибка записи не должна ломать синтез —
    она только пишется в журнал.
    """
    try:
        text = CONFIG_FILE.read_text(encoding="utf-8")
        pattern = re.compile(r'("idle_seconds"\s*:\s*)[0-9]+(?:\.[0-9]+)?')
        new_text, count = pattern.subn(
            lambda match: match.group(1) + str(int(seconds)), text, count=1)
        if count == 0:
            log("В config.json нет поля idle_seconds — порог не сохранён")
            return
        tmp = CONFIG_FILE.with_suffix(".json.tmp")
        tmp.write_text(new_text, encoding="utf-8")
        os.replace(tmp, CONFIG_FILE)
        log("Порог простоя записан в config.json: %d с" % int(seconds))
    except Exception as e:  # noqa: BLE001 — запись настроек не важнее работы службы
        log("Не удалось записать порог простоя в config.json (%s)" % e.__class__.__name__)



# --- точность вычислений ------------------------------------------------------
# Замер 20.12.2026 (RTX 3060, Ampere): F5-модель и так идёт в float16 (f5_tts
# выбирает fp16 на CUDA с compute ≥ 7), поэтому TF32 для неё даёт ~2 %
# (1,73 → 1,68 с — в пределах шума), а звук чуть меняется (тот же seed:
# корреляция 0,913). Для fp32-частей (вокодер Vocos, движок XTTS) TF32 —
# штатный ускоритель Ampere+. Поэтому режим выбираем по видеокарте:
#   sm ≥ 8.0 (Ampere+)        → tf32: fp32-матмулы/свёртки через тензорные ядра;
#   sm 7.x (Volta/Turing)     → fp16: fp16-ядра быстрые, TF32 в железе нет;
#   sm < 7 (Pascal и старше)  → fp32: fp16 там медленный и портит звук;
#   CUDA нет                  → cpu.
# Переопределить: KARA_VOICE_PRECISION=tf32|fp16|fp32|cpu (по умолчанию auto).

_PRECISION_TEXT = {
    "tf32": "TF32 (Ampere+): fp32-части через тензорные ядра; F5 — float16",
    "fp16": "FP16 (Volta/Turing): fp16-ядра, TF32 нет — fp32 без TF32; F5 — float16",
    "fp32": "FP32 (Pascal и старше): только float32, без TF32",
    "cpu": "CPU: float32 на процессоре (CUDA недоступна)",
}


def precision_policy(capability, override=None) -> str:
    """Режим точности по compute capability видеокарты: tf32 | fp16 | fp32 | cpu.

    ``capability`` — пара (major, minor) от torch.cuda.get_device_capability()
    или None, если CUDA недоступна. Непонятное значение → безопасный fp32.
    """
    forced = str(override if override is not None
                 else os.environ.get("KARA_VOICE_PRECISION", "")).strip().lower()
    if forced in ("tf32", "fp16", "fp32", "cpu"):
        return forced
    if capability is None:
        return "cpu"
    try:
        major = int(capability[0])
    except (TypeError, ValueError, IndexError, KeyError):
        return "fp32"
    if major >= 8:
        return "tf32"
    if major >= 7:
        return "fp16"
    return "fp32"


def apply_precision(torch_mod=None, capability=None, override=None) -> dict:
    """Выставляет точность matmul/conv под видеокарту (перед загрузкой модели).

    Возвращает {"mode", "tf32", "capability"}. Ошибка настройки не мешает
    работе: флаги остаются как есть. Повторный вызов безопасен.
    """
    if torch_mod is None:
        import torch as torch_mod
    if capability is None:
        try:
            capability = (tuple(torch_mod.cuda.get_device_capability(0))
                          if torch_mod.cuda.is_available() else None)
        except Exception:  # noqa: BLE001 — нет CUDA/драйвера — работаем без неё
            capability = None
    mode = precision_policy(capability, override)
    tf32 = mode == "tf32"
    try:
        torch_mod.backends.cuda.matmul.allow_tf32 = tf32
        torch_mod.backends.cudnn.allow_tf32 = tf32
        torch_mod.set_float32_matmul_precision("high" if tf32 else "highest")
    except Exception as e:  # noqa: BLE001 — точность не важнее ответа
        log("Точность: не удалось выставить (%s) — оставляю по умолчанию" % e.__class__.__name__)
    log("Точность: %s — %s" % (mode, _PRECISION_TEXT.get(mode, mode)))
    return {"mode": mode, "tf32": tf32, "capability": capability}


class XttsEngine:
    """Модель XTTS v2 в памяти: загрузка, выгрузка, синтез.

    Синтез и загрузка сериализованы замком: XTTS не потокобезопасна, а
    одновременных запросов от Кары может быть несколько (ответ и уведомление).
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tts = None
        self._device = "cuda" if self._cuda_ready() else "cpu"
        self._precision = {}
        self.last_used = 0.0
        self.last_load_seconds = None
        self.last_synth_seconds = None
        self.last_audio_seconds = None
        self.last_text_chars = None
        self.voice_name = "Светлана (клон)"
        #: Эталон XTTS — 12 с: у него длина эталона на скорость почти не влияет.
        self.nfe = None
        #: Текущий порог простоя (можно менять на ходу через POST /idle).
        self.idle_seconds = IDLE_SECONDS

    def set_idle(self, seconds) -> float:
        """Меняет порог простоя на ходу. Возвращает новое значение.

        Проверяем строго: bool — не число (в Python True/False — это int),
        дробное — не «секунды простоя» (нормализуем только целые), диапазон
        держим в IDLE_MIN…IDLE_MAX. Сторож и /health читают self.idle_seconds,
        поэтому изменение действует сразу, без перезапуска службы.
        """
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise ValueError(
                "seconds должен быть целым числом секунд от %d до %d" % (IDLE_MIN, IDLE_MAX)
            )
        value = float(seconds)
        if value != int(value):
            raise ValueError("seconds должен быть целым числом секунд (доли не поддерживаются)")
        if value < IDLE_MIN or value > IDLE_MAX:
            raise ValueError(
                "seconds вне границ: допустимо от %d до %d секунд (получено %d)"
                % (IDLE_MIN, IDLE_MAX, int(value))
            )
        self.idle_seconds = value
        # Продлеваем отсчёт от «сейчас»: иначе после уменьшения порога модель
        # выгрузится мгновенно, хотя разговор только что шёл.
        if self.loaded:
            self.last_used = max(self.last_used, time.monotonic())
        log("Порог простоя изменён: %.0f с" % value)
        return value

    @staticmethod
    def _cuda_ready() -> bool:
        try:
            import torch

            return bool(torch.cuda.is_available())
        except Exception:
            return False

    @property
    def loaded(self) -> bool:
        return self._tts is not None

    @property
    def device(self) -> str:
        return self._device

    def _patch_audio_loader(self) -> None:
        """Обход: в torch 2.9 torchaudio.load идёт через torchcodec, а тому нужны
        FFmpeg 4-8 с DLL. У нас эталон — обычный WAV, поэтому грузим soundfile.
        """
        try:
            import soundfile
            import torch
            import torchaudio

            def _load(path, **kwargs):
                data, rate = soundfile.read(str(path), dtype="float32", always_2d=True)
                return torch.from_numpy(data.T.copy()), rate

            torchaudio.load = _load
        except Exception as e:  # noqa: BLE001 — если не вышло, проверим ниже
            log("Не удалось подменить torchaudio.load: %s" % e.__class__.__name__)

    def load(self) -> None:
        """Грузит модель, если её ещё нет. Блокирует вызывающего на ~15 секунд."""
        with self._lock:
            if self._tts is not None:
                self.last_used = time.monotonic()
                return
            import torch
            from TTS.api import TTS

            token = os.environ.get("COQUI_TOS_AGREED")
            if token != "1":
                # CPML: некоммерческая лицензия. Согласие даёт install.ps1.
                log("ВНИМАНИЕ: COQUI_TOS_AGREED не задан — ставлю 1 (личное использование CPML)")
                os.environ["COQUI_TOS_AGREED"] = "1"
            self._patch_audio_loader()
            self._maybe_upgrade_to_cuda("XTTS")
            self._precision = apply_precision(torch)
            started = time.perf_counter()
            tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2").to(self._device)
            # FP32: на Pascal (compute 6.1) FP16 идёт 1/64 и портит звук.
            tts.synthesizer.tts_model.float()
            self._tts = tts
            self.last_load_seconds = round(time.perf_counter() - started, 2)
            self.last_used = time.monotonic()
            log("Модель загружена за %.1f с (устройство: %s)" % (self.last_load_seconds, self._device))


    def _maybe_upgrade_to_cuda(self, label: str) -> None:
        """Перед загрузкой модели перепроверяем видеокарту.

        20.12.2026: после замены видеокарты служба стартовала через ~80 с после
        загрузки Windows, когда CUDA ещё не поднялась, — torch.cuda.is_available()
        вернул False, и F5 остался на CPU: 26–44 с на фразу вместо 1,5 с («голос
        не поднимается»). Устройство выбиралось один раз в __init__ и больше не
        проверялось. Теперь перед КАЖДОЙ загрузкой модели смотрим снова: если
        CUDA уже доступна — переключаемся на неё (и пишем в журнал).
        """
        try:
            if self._device != "cuda" and self._cuda_ready():
                self._device = "cuda"
                log("%s: CUDA стала доступна — переключаюсь с CPU на видеокарту" % label)
        except Exception as e:  # noqa: BLE001 — перепроверка не важнее загрузки
            log("%s: перепроверка CUDA не удалась: %s" % (label, e.__class__.__name__))

    def unload(self, reason: str = "") -> bool:
        """Выгружает модель, освобождает видеопамять. Процесс остаётся жить."""
        with self._lock:
            if self._tts is None:
                return False
            self._tts = None
            gc.collect()
            try:
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                    torch.cuda.ipc_collect()
            except Exception:  # noqa: BLE001 — не важнее самой выгрузки
                pass
            log("Модель выгружена%s" % ((" (%s)" % reason) if reason else ""))
            return True

    def idle_watch(self) -> None:
        """Фоновый сторож: выгружает модель после self.idle_seconds тишины.

        Порог читаем КАЖДЫЙ такт, поэтому POST /idle действует сразу.
        """
        while True:
            time.sleep(IDLE_TICK)
            if not self.loaded:
                continue
            idle = time.monotonic() - self.last_used
            if idle >= self.idle_seconds:
                self.unload("простой %.0f с (порог %.0f с)" % (idle, self.idle_seconds))

    def say(self, text: str):
        """Синтез. Возвращает (numpy float32 mono, sample_rate)."""
        if not text or not text.strip():
            raise ValueError("пустой текст")
        text = cut_text(text.strip())
        with self._lock:
            self.load()
            started = time.perf_counter()
            wav = self._tts.tts(text=text, speaker_wav=str(REF_AUDIO), language="ru")
            self.last_synth_seconds = round(time.perf_counter() - started, 2)
            self.last_used = time.monotonic()
            import numpy

            audio = numpy.asarray(wav, dtype="float32")
            self.last_audio_seconds = round(len(audio) / float(SAMPLE_RATE), 2)
            self.last_text_chars = len(text)
            return audio, SAMPLE_RATE

    @property
    def reference_seconds(self) -> float:
        try:
            import soundfile

            return round(float(soundfile.info(str(REF_AUDIO)).duration), 1)
        except Exception:
            return 0.0

    def state(self) -> dict:
        data = {
            "ok": True,
            "model": MODEL_ID,
            "nfe": self.nfe,
            "reference_seconds": self.reference_seconds,
            "spoken": getattr(self, "last_spoken_text", "") or "",
            "voice": self.voice_name,
            "device": self._device,
            "precision": getattr(self, "_precision", {}).get("mode"),
            "loaded": self.loaded,
            "sample_rate": SAMPLE_RATE,
            "idle_seconds": round(time.monotonic() - self.last_used, 1) if self.last_used else None,
            "unload_after_seconds": int(self.idle_seconds),
            "last_load_seconds": self.last_load_seconds,
            "last_synth_seconds": self.last_synth_seconds,
            "last_audio_seconds": self.last_audio_seconds,
            "last_text_chars": self.last_text_chars,
            "pid": os.getpid(),
            "version": VERSION,
        }
        try:
            import torch

            data["torch"] = torch.__version__
            if torch.cuda.is_available():
                data["gpu"] = torch.cuda.get_device_name(0)
                data["vram_allocated_mib"] = round(torch.cuda.memory_allocated() / 1024 ** 2)
        except Exception:  # noqa: BLE001 — состояние важнее подробностей
            pass
        return data


class F5Engine:
    """Движок F5-TTS (русский чекпойнт + наше дообучение), эталон 4 с.

    Скорость F5 определяется nfe (число шагов генерации) и длиной эталона:
    по замерам (task-103) эталон 4 с + nfe 16 даёт RTF ~0,76 и разборчивость
    78,7 % — это и выбрал владелец на слух. Короткий эталон ускоряет синтез
    примерно вдвое при том же качестве: 12 с-эталон на том же nfe давал 5,76 с
    на фразу вместо 2,65 с.
    """

    NAME = "f5-ru"
    LABEL = "F5-TTS (клон Светланы, эталон 4 с)"

    def __init__(self, config: dict) -> None:
        self._lock = threading.RLock()
        self._f5 = None
        self._device = "cuda" if self._cuda_ready() else "cpu"
        self._precision = {}

        def _resolve(value) -> Path:
            """Относительные пути в конфиге считаем от папки компонента.

            Так config.json можно носить вместе с моделью (models/f5-ru/…),
            не завися от того, из какого каталога запущена служба.
            """
            path = Path(str(value)).expanduser()
            return path if path.is_absolute() else (BASE / path)

        self.checkpoint = _resolve(config["checkpoint"])
        self.vocab = _resolve(config["vocab"])
        #: Набор тембров (эталонов): имя → (путь к образцу, что в нём сказано).
        #: Тембр — это МАНЕРА эталона, поэтому «другой голос» получается простой
        #: сменой образца, без переобучения. Меняется на ходу (POST /reference).
        self.references = {}
        for name, spec in (config.get("references") or {}).items():
            try:
                audio = _resolve((spec or {}).get("audio") or "")
                text = ((spec or {}).get("text") or "").strip()
                if not text:
                    sibling = audio.with_suffix(".txt")
                    text = sibling.read_text(encoding="utf-8").strip() if sibling.is_file() else ""
                if audio.is_file() and text:
                    self.references[str(name)] = (audio, text)
            except Exception:  # noqa: BLE001 — битый эталон не должен мешать остальным
                continue
        self.reference_name = str(config.get("reference") or "")
        if self.references:
            if self.reference_name not in self.references:
                self.reference_name = next(iter(sorted(self.references)))
            self.reference_audio, self.reference_text = self.references[self.reference_name]
        else:
            #: Прежний одиночный эталон — работает, если набор не задан.
            self.reference_audio = _resolve(config["reference_audio"])
            self.reference_text = str(config["reference_text"])
            self.reference_name = "default"
        self.nfe = int(config.get("nfe", 16))
        #: Текст, который прозвучал (после нормализации и ударений) — для липсинка.
        self.last_spoken_text = ""
        #: Темп речи. F5 при speed=1.0 «спешит» и глотает окончания коротких фраз
        #: (замер: «На двери висит замок.» — 1,15 с против 2,52 с у облака, конец
        #: фразы пропадал). 0,8 возвращает целые фразы и остаётся быстрым.
        self.speed = float(config.get("speed", 0.8))
        #: Нормализация текста: «°C» → «градусов», «+3» → «плюс три», цифры → слова.
        #: Выключатель на случай, если что-то испортится: normalize=false в конфиге.
        self.normalize_enabled = bool(config.get("normalize", True))
        self.last_normalize_seconds = None
        #: Расстановка ударений и «ё» (RUAccent, CPU). Даёт «Свёкла» вместо
        #: «Светлый» и верное ударение в омографах; стоит 0,004–0,1 с на фразу.
        self.accent_enabled = bool(config.get("accent", True))
        self.accent_model = str(config.get("accent_model", "turbo2"))
        self.accent_dictionary = bool(config.get("accent_dictionary", True))
        self.accent_workdir = _resolve(config.get("accent_workdir", "models/ruaccent"))
        #: Свой словарик: {'слово': 'сл+ово'} — имена и словечки владельца.
        self.custom_dict = dict(config.get("custom_dict") or {})
        #: Свой список слов с ударениями (личные слова и частые промахи). Применяется
        #: ПОВЕРХ RUAccent, потому что для 19 741 «омографа» из его списка нейросеть
        #: перебивает и встроенный словарь, и custom_dict, и предразметку текста.
        self.personal = load_personal(_resolve(
            config.get("stress_personal", "models/stress-dict/personal.tsv")))
        #: Большой открытый словарь (дамп openrussian) — по умолчанию ВЫКЛЮЧЕН: замер
        #: показал 98 % совпадения со встроенным словарём RUAccent, то есть памяти
        #: просит много, а пользы почти не даёт. Путь можно задать в конфиге.
        self.big_dictionary = str(config.get("stress_dictionary") or "")
        self._accent = None
        self.last_accent_seconds = None
        self.voice_name = "Светлана (клон F5)"
        self.last_load_seconds = None
        self.last_synth_seconds = None
        self.last_audio_seconds = None
        self.last_text_chars = None

    @staticmethod
    def _cuda_ready() -> bool:
        try:
            import torch

            return bool(torch.cuda.is_available())
        except Exception:
            return False

    @property
    def loaded(self) -> bool:
        return self._f5 is not None

    @property
    def device(self) -> str:
        return self._device

    @property
    def reference_seconds(self) -> float:
        try:
            import soundfile

            return round(float(soundfile.info(str(self.reference_audio)).duration), 1)
        except Exception:
            return 0.0

    def set_speed(self, value) -> float:
        """Меняет темп на ходу. Модель при этом не перезагружается."""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("value должен быть числом от %.1f до %.1f (например 0.9)"
                             % (SPEED_MIN, SPEED_MAX))
        speed = float(value)
        if not (SPEED_MIN <= speed <= SPEED_MAX):
            raise ValueError("value вне границ: допустимо от %.1f до %.1f (получено %s)"
                             % (SPEED_MIN, SPEED_MAX, value))
        with self._lock:
            self.speed = speed
        log("F5: темп речи изменён на %.2f" % speed)
        return speed

    def set_reference(self, name) -> str:
        """Переключает тембр (эталон). Модель не выгружается: образец читается
        на каждый синтез, поэтому смена мгновенная."""
        if not isinstance(name, str) or not name:
            raise ValueError("нужно поле name — имя тембра (%s)" % ", ".join(self.reference_names))
        if name not in self.references:
            raise ValueError("неизвестный тембр «%s»; доступны: %s"
                             % (name, ", ".join(self.reference_names)))
        with self._lock:
            self.reference_name = name
            self.reference_audio, self.reference_text = self.references[name]
        log("F5: тембр переключён на «%s» (эталон %.1f с)"
            % (name, self.reference_seconds))
        return name

    @property
    def reference_names(self) -> list:
        return sorted(self.references) if self.references else [self.reference_name]

    def _patch_audio_loader(self) -> None:
        """torchaudio.load в torch 2.9 идёт через torchcodec, а тому нужны
        FFmpeg 4–8 с DLL. Эталон — обычный WAV, поэтому грузим soundfile."""
        try:
            import soundfile
            import torch
            import torchaudio

            def _load(path, **kwargs):
                data, rate = soundfile.read(str(path), dtype="float32", always_2d=True)
                return torch.from_numpy(data.T.copy()), rate

            torchaudio.load = _load
        except Exception as e:  # noqa: BLE001
            log("F5: не удалось подменить torchaudio.load: %s" % e.__class__.__name__)

    def load(self) -> None:
        with self._lock:
            if self._f5 is not None:
                return
            for path, what in ((self.checkpoint, "чекпойнт"), (self.vocab, "словарь"),
                               (self.reference_audio, "эталон")):
                if not path.is_file():
                    raise RuntimeError("F5: нет файла (%s): %s" % (what, path))
            self._patch_audio_loader()
            import torch
            from f5_tts.api import F5TTS

            self._maybe_upgrade_to_cuda("F5")
            self._precision = apply_precision(torch)
            started = time.perf_counter()
            self._f5 = F5TTS(model="F5TTS_v1_Base", ckpt_file=str(self.checkpoint),
                             vocab_file=str(self.vocab), device=self._device)
            self.last_load_seconds = round(time.perf_counter() - started, 2)
            log("F5: модель загружена за %.1f с (nfe %d, эталон %s)"
                % (self.last_load_seconds, self.nfe, self.reference_audio.name))


    def _maybe_upgrade_to_cuda(self, label: str) -> None:
        """Перед загрузкой модели перепроверяем видеокарту.

        20.12.2026: после замены видеокарты служба стартовала через ~80 с после
        загрузки Windows, когда CUDA ещё не поднялась, — torch.cuda.is_available()
        вернул False, и F5 остался на CPU: 26–44 с на фразу вместо 1,5 с («голос
        не поднимается»). Устройство выбиралось один раз в __init__ и больше не
        проверялось. Теперь перед КАЖДОЙ загрузкой модели смотрим снова: если
        CUDA уже доступна — переключаемся на неё (и пишем в журнал).
        """
        try:
            if self._device != "cuda" and self._cuda_ready():
                self._device = "cuda"
                log("%s: CUDA стала доступна — переключаюсь с CPU на видеокарту" % label)
        except Exception as e:  # noqa: BLE001 — перепроверка не важнее загрузки
            log("%s: перепроверка CUDA не удалась: %s" % (label, e.__class__.__name__))

    def unload(self, reason: str = "") -> bool:
        with self._lock:
            if self._f5 is None:
                return False
            self._f5 = None
            gc.collect()
            try:
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                    torch.cuda.ipc_collect()
            except Exception:  # noqa: BLE001
                pass
            log("F5: модель выгружена%s" % ((" (%s)" % reason) if reason else ""))
            return True

    def _load_accent(self):
        """RUAccent (ударения + «ё») на CPU: видеокарту не трогаем, она нужна владельцу."""
        if self._accent is not None:
            return self._accent or None
        if not self.accent_enabled:
            return None
        try:
            from ruaccent import RUAccent

            started = time.perf_counter()
            accent = RUAccent()
            accent.load(omograph_model_size=self.accent_model,
                        use_dictionary=self.accent_dictionary,
                        custom_dict=self.custom_dict or {},
                        device="CPU",
                        workdir=str(self.accent_workdir) if self.accent_workdir.is_dir() else None)
            #: Заплатка под баг RUAccent 1.5.8.3: модель омографов (onnx) требует вход
            #: token_type_ids, а её же токенизатор его не подаёт — на длинных фразах
            #: падает ValueError, и ударения молча пропадали. Подставляем нули той же
            #: формы, что input_ids (для BERT-подобной модели это корректно: одна
            #: последовательность без парного предложения).
            try:
                import numpy as _np

                session = getattr(getattr(accent, "accent_model", None), "session", None)
                if session is not None:
                    required = [item.name for item in session.get_inputs()]
                    original_run = session.run

                    def patched_run(output_names, input_feed, run_options=None, _need=required,
                                    _orig=original_run):
                        for name in _need:
                            if name not in input_feed:
                                reference = input_feed.get("input_ids")
                                shape = reference.shape if reference is not None else (1, 1)
                                input_feed[name] = _np.zeros(shape, dtype="int64")
                        return _orig(output_names, input_feed, run_options)

                    session.run = patched_run
                    log("RUAccent: подставлены отсутствующие входы %s (обход бага с token_type_ids)"
                        % ", ".join(n for n in required if n == "token_type_ids"))
            except Exception as e:  # noqa: BLE001 — без заплатки просто останется старое поведение
                log("RUAccent: заплатку поставить не удалось (%s)" % e.__class__.__name__)
            self._accent = accent
            log("F5: ударения включены (RUAccent %s, словарь %s, свой словарик: %d слов) за %.1f с"
                % (self.accent_model, "да" if self.accent_dictionary else "нет",
                   len(self.custom_dict), time.perf_counter() - started))
        except Exception as e:  # noqa: BLE001 — без ударений служба обязана работать
            self._accent = False
            log("F5: ударения недоступны (%s: %s) — синтез без обработки"
                % (e.__class__.__name__, str(e)[:120]))
        return self._accent or None

    def say(self, text: str):
        """Синтез. Возвращает (numpy float32 mono, sample_rate)."""
        if not text or not text.strip():
            raise ValueError("пустой текст")
        text = cut_text(text.strip())
        with self._lock:
            self.load()
            import numpy

            #: 1) нормализация символов и чисел, 2) ударения и «ё», 3) синтез.
            #: Порядок важен: если расставить ударения раньше, нормализация их съест.
            if self.normalize_enabled:
                try:
                    started_norm = time.perf_counter()
                    text = normalize_text(text)
                    self.last_normalize_seconds = round(time.perf_counter() - started_norm, 4)
                except Exception as e:  # noqa: BLE001
                    self.last_normalize_seconds = None
                    log("F5: нормализация не удалась (%s) — синтез как есть" % e.__class__.__name__)
            else:
                self.last_normalize_seconds = None

            #: Ударения и «ё» (это дёшево — миллисекунды), потом синтез.
            accent = self._load_accent()
            if accent is not None:
                try:
                    started_accent = time.perf_counter()
                    #: 1) Метки, присланные Карой (омографы вроде «п+исала»), прячем:
                    #:    модель омографов RUAccent их перебивает своими вариантами.
                    #: 2) Гоняем остальной текст через RUAccent.
                    #: 3) Возвращаем спрятанное и только потом накладываем личный
                    #:    список — он пропускает слова с готовыми метками.
                    protected, hidden = protect_marks(text)
                    text = accent.process_all(protected)
                    #: Личный список — до возврата спрятанных слов: метки RUAccent
                    #: он вправе исправлять, а вот метки, присланные Карой, лежат
                    #: в заглушках и потому остаются нетронутыми.
                    if self.personal:
                        text = apply_personal(text, self.personal)
                    text = restore_marks(text, hidden)
                    self.last_accent_seconds = round(time.perf_counter() - started_accent, 3)
                except Exception as e:  # noqa: BLE001
                    self.last_accent_seconds = None
                    log("F5: обработка ударений не удалась (%s: %s) — синтез как есть"
                        % (e.__class__.__name__, str(e)[:180]))
            else:
                self.last_accent_seconds = None

            #: RUAccent вырезает эмодзи и «пустые» знаки (🌿, «…», «—»): после него
            #: текст может стать пустым. Раньше такой текст уходил в F5, infer_process
            #: возвращал None, и служба падала на len(audio) с 500 — Кара уходила на
            #: запасной (встроенный) голос. Живой случай 18.12.2026: ответы,
            #: кончающиеся «🌿», роняли голос. Теперь — короткая пауза, без ошибки.
            if not text.strip():
                pause = numpy.zeros(int(SAMPLE_RATE * 0.12), dtype="float32")
                self.last_synth_seconds = 0.0
                self.last_audio_seconds = round(len(pause) / float(SAMPLE_RATE), 2)
                self.last_text_chars = 0
                self.last_spoken_text = ""
                log("F5: после обработки не осталось текста (эмодзи/знаки) — короткая пауза")
                return pause, SAMPLE_RATE

            started = time.perf_counter()
            wav, rate, _spec = self._f5.infer(
                ref_file=str(self.reference_audio), ref_text=self.reference_text,
                gen_text=text, show_info=lambda *a, **k: None, nfe_step=self.nfe,
                speed=self.speed,
            )
            self.last_synth_seconds = round(time.perf_counter() - started, 2)
            audio = numpy.asarray(wav, dtype="float32")
            #: Темп F5 выбирает случайно: один и тот же текст то звучит ровно, то
            #: «тараторит» (замер 03.12.2026: 13,4–17,2 с на одном и том же
            #: тексте, ±12 %). Если выборка вышла заметно быстрее обычного —
            #: пробуем ещё раз: у модели другое зерно, и темп обычно нормальный.
            expected = len(text) / float(CHARS_PER_SECOND) * (PACING_SPEED_BASE / self.speed)
            tries = 0
            while (
                expected > PACING_MIN_SECONDS
                and len(audio) / float(rate) < expected * PACING_MIN_RATIO
                and tries < PACING_RETRIES
            ):
                tries += 1
                log("F5: темп вышел быстрым (%.2f с вместо ~%.2f) — синтез заново (%d)"
                    % (len(audio) / float(rate), expected, tries))
                wav, rate, _spec = self._f5.infer(
                    ref_file=str(self.reference_audio), ref_text=self.reference_text,
                    gen_text=text, show_info=lambda *a, **k: None, nfe_step=self.nfe,
                    speed=self.speed,
                )
                audio = numpy.asarray(wav, dtype="float32")
            if wav is None or audio.ndim == 0:
                #: infer_process вернул None (пустой gen_text/батчи) — не роняемся
                #: на len() скаляра, а честно отвечаем 400: клиент пойдёт дальше.
                raise ValueError("F5 не дал звука (пустой текст после обработки)")
            self.last_audio_seconds = round(len(audio) / float(rate), 2)
            self.last_text_chars = len(text)
            #: Текст, который РЕАЛЬНО прозвучал (после нормализации и ударений).
            #: Каре он нужен для липсинка: по исходному тексту с цифрами метки
            #: расходятся — «1 250» проговаривается четырьмя словами, а метка одна.
            self.last_spoken_text = text
            return audio, int(rate)

    def state(self) -> dict:
        data = {
            "ok": True,
            "model": self.NAME,
            "voice": self.voice_name,
            "device": self._device,
            "precision": getattr(self, "_precision", {}).get("mode"),
            "loaded": self.loaded,
            "sample_rate": SAMPLE_RATE,
            "nfe": self.nfe,
            "reference_seconds": self.reference_seconds,
            "reference_name": self.reference_name,
            "references": self.reference_names,
            "speed": self.speed,
            "normalize": bool(self.normalize_enabled),
            "last_normalize_seconds": self.last_normalize_seconds,
            "accent": bool(self.accent_enabled),
            "accent_loaded": bool(self._accent),
            "last_accent_seconds": self.last_accent_seconds,
            "last_load_seconds": self.last_load_seconds,
            "last_synth_seconds": self.last_synth_seconds,
            "last_audio_seconds": self.last_audio_seconds,
            "last_text_chars": self.last_text_chars,
            "pid": os.getpid(),
            "version": VERSION,
        }
        try:
            import torch

            data["torch"] = torch.__version__
            if torch.cuda.is_available():
                data["gpu"] = torch.cuda.get_device_name(0)
                data["vram_allocated_mib"] = round(torch.cuda.memory_allocated() / 1024 ** 2)
        except Exception:  # noqa: BLE001
            pass
        return data


class VoiceService:
    """Служба целиком: несколько движков, но модель в памяти — ОДНА.

    Текущий движок выбирается через POST /engine. При смене старая модель
    выгружается (освобождает видеопамять), новая грузится по требованию.
    Синтез сериализован общим замком: ни XTTS, ни F5 не потокобезопасны.
    """

    def __init__(self, engines: dict, default: str, config: dict = None) -> None:
        self._lock = threading.RLock()
        self._engines = engines
        config = config or {}
        self.current = default if default in engines else next(iter(engines))
        #: Порог простоя: приоритет у config.json (иначе он не выживал перезапуск
        #: службы — настройка сбрасывалась на значение по умолчанию), затем
        #: переменная окружения, затем встроенные 300 с.
        self.idle_seconds = IDLE_SECONDS
        self.last_used = 0.0
        self.apply_idle_from_config(config)

    @property
    def last_spoken_text(self) -> str:
        """Текст, который РЕАЛЬНО прозвучал (развёрнутые цифры, ударения).

        Знает его движок — служба лишь делегирует синтез. Без этого свойства
        заголовок X-Spoken-B64 уходил пустым: атрибут ставился движку, а
        читался у службы (разбор 03.12.2026).
        """
        engine = self._engines.get(self.current)
        return str(getattr(engine, "last_spoken_text", "") or "")

    def apply_idle_from_config(self, config: dict) -> None:
        """Берёт idle_seconds из конфига, если он там есть и корректен."""
        value = config.get("idle_seconds")
        if value is None:
            log("Порог простоя из конфига не задан — беру %d с" % int(self.idle_seconds))
            return
        try:
            seconds = float(value)
            if seconds != int(seconds) or not (IDLE_MIN <= seconds <= IDLE_MAX):
                raise ValueError("вне границ %d…%d" % (IDLE_MIN, IDLE_MAX))
        except Exception as e:  # noqa: BLE001 — плохое значение не должно мешать запуску
            log("Порог простоя в конфиге неверен (%s) — оставляю %d с"
                % (e.__class__.__name__, int(self.idle_seconds)))
            return
        self.idle_seconds = seconds
        log("Порог простоя из конфига: %d с (переживёт перезапуск службы)" % int(seconds))

    # --- движки ---------------------------------------------------------
    @property
    def engine(self):
        return self._engines[self.current]

    @property
    def engines(self) -> list:
        return sorted(self._engines)

    def set_engine(self, name) -> str:
        """Переключает движок. Неизвестное имя — ValueError (в HTTP это 400)."""
        if not isinstance(name, str) or name not in self._engines:
            raise ValueError(
                "неизвестный движок «%s»; доступны: %s" % (name, ", ".join(self.engines))
            )
        with self._lock:
            if name != self.current:
                was = self.current
                if self._engines[was].loaded:
                    self._engines[was].unload("смена движка на %s" % name)
                self.current = name
                log("Движок переключён: %s -> %s" % (was, name))
            self.last_used = time.monotonic()
        return self.current

    # --- общие свойства (совместимы с прежним VoiceEngine) --------------
    @property
    def loaded(self) -> bool:
        return self.engine.loaded

    @property
    def device(self) -> str:
        return getattr(self.engine, "device", "cuda")

    @property
    def last_load_seconds(self):
        return getattr(self.engine, "last_load_seconds", None)

    @property
    def last_synth_seconds(self):
        return getattr(self.engine, "last_synth_seconds", None)

    def set_idle(self, seconds) -> float:
        """Меняет порог простоя на ходу (проверки — как раньше в движке)."""
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise ValueError(
                "seconds должен быть целым числом секунд от %d до %d" % (IDLE_MIN, IDLE_MAX)
            )
        value = float(seconds)
        if value != int(value):
            raise ValueError("seconds должен быть целым числом секунд (доли не поддерживаются)")
        if value < IDLE_MIN or value > IDLE_MAX:
            raise ValueError(
                "seconds вне границ: допустимо от %d до %d секунд (получено %d)"
                % (IDLE_MIN, IDLE_MAX, int(value))
            )
        self.idle_seconds = value
        if self.loaded:
            self.last_used = max(self.last_used, time.monotonic())
        # Сохраняем в config.json: иначе перезапуск службы вернёт старое значение
        # и настройка владельца потеряется (так порог дважды сбрасывался на 300 с).
        save_idle_to_config(int(value))
        log("Порог простоя изменён: %.0f с" % value)
        return value

    def load(self) -> None:
        with self._lock:
            self.engine.load()
            self.last_used = time.monotonic()

    def unload(self, reason: str = "") -> bool:
        with self._lock:
            return self.engine.unload(reason)

    def say(self, text: str):
        with self._lock:
            audio, rate = self.engine.say(text)
            self.last_used = time.monotonic()
            return audio, rate

    # --- занятость синтеза ------------------------------------------------
    def acquire(self, timeout: float = None) -> bool:
        """Занимает синтез на время запроса. False — занято дольше ``timeout``.

        Замок у службы один (синтез сериализован), но раньше занятость была
        невидимой: второй запрос молча ждал. Обработчик берёт замок ЗАРАНЕЕ с
        пределом ожидания и отвечает 503, если не дождался (находка аудита
        task-124). Замок реентрантный, поэтому say() внутри работает как раньше.
        """
        limit = SAY_BUSY_TIMEOUT if timeout is None else float(timeout)
        return self._lock.acquire(timeout=limit)

    def release(self) -> None:
        """Освобождает синтез после acquire(). Вызывать в finally."""
        try:
            self._lock.release()
        except RuntimeError:  # noqa: BLE001 — замок уже отпущен
            pass

    def set_speed(self, value) -> float:
        """Темп речи текущего движка (без перезагрузки модели)."""
        if not hasattr(self.engine, "set_speed"):
            raise ValueError("движок %s не поддерживает смену темпа" % self.current)
        with self._lock:
            return self.engine.set_speed(value)

    @property
    def reference_names(self) -> list:
        return getattr(self.engine, "reference_names", [])

    @property
    def reference_seconds(self) -> float:
        return getattr(self.engine, "reference_seconds", 0.0)

    def set_reference(self, name) -> str:
        """Тембр (эталон) текущего движка (без перезагрузки модели)."""
        if not hasattr(self.engine, "set_reference"):
            raise ValueError("движок %s не поддерживает смену тембра" % self.current)
        with self._lock:
            return self.engine.set_reference(name)

    def idle_watch(self) -> None:
        """Сторож простоя: выгружает модель ТЕКУЩЕГО движка после тишины."""
        while True:
            time.sleep(IDLE_TICK)
            if not self.loaded:
                continue
            idle = time.monotonic() - self.last_used
            if idle >= self.idle_seconds:
                self.unload("простой %.0f с (порог %.0f с, движок %s)"
                            % (idle, self.idle_seconds, self.current))

    def state(self) -> dict:
        data = self.engine.state()
        data["engine"] = self.current
        data["engines"] = self.engines
        data["unload_after_seconds"] = int(self.idle_seconds)
        data["idle_seconds"] = round(time.monotonic() - self.last_used, 1) if self.last_used else None
        if "nfe" not in data:
            data["nfe"] = None
        if "reference_seconds" not in data:
            data["reference_seconds"] = None
        return data


def load_config() -> dict:
    """Настройки компонента: config.json рядом со службой + значения по умолчанию.

    По умолчанию и чекпойнт F5, и словарь берутся ИЗ ПАПКИ КОМПОНЕНТА
    (models/f5-ru) — служба не должна зависеть от временной папки лаборатории.
    Пути переопределяются полями config.json и переменными окружения
    KARA_LOCAL_VOICE_ENGINE / _F5_CKPT / _F5_VOCAB / _F5_NFE.
    """
    ref_audio = VOICE_DIR / "reference-4s.wav"
    ref_text_file = VOICE_DIR / "reference-4s.txt"
    ref_text = ref_text_file.read_text(encoding="utf-8").strip() if ref_text_file.is_file() else ""
    models_dir = BASE / "models" / "f5-ru"
    config = {
        "engine": os.environ.get("KARA_LOCAL_VOICE_ENGINE", "xtts-v2"),
        "f5-ru": {
            "enabled": True,
            "checkpoint": os.environ.get("KARA_LOCAL_VOICE_F5_CKPT",
                                        str(models_dir / "model_1800_ema.pt")),
            "vocab": os.environ.get("KARA_LOCAL_VOICE_F5_VOCAB",
                                    str(models_dir / "vocab.txt")),
            "reference_audio": str(ref_audio),
            "reference_text": ref_text,
            "nfe": int(os.environ.get("KARA_LOCAL_VOICE_F5_NFE", "16")),
        },
    }
    if CONFIG_FILE.is_file():
        try:
            user = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(user, dict):
                if isinstance(user.get("engine"), str):
                    config["engine"] = user["engine"]
                if isinstance(user.get("f5-ru"), dict):
                    config["f5-ru"].update(user["f5-ru"])
                idle = user.get("idle_seconds")
                if isinstance(idle, (int, float)) and not isinstance(idle, bool):
                    config["idle_seconds"] = idle
        except Exception as e:  # noqa: BLE001 — битый конфиг не должен валить службу
            log("config.json не прочитан (%s) — работаю на значениях по умолчанию"
                % e.__class__.__name__)
    return config


def build_engines(config: dict) -> dict:
    """Собирает движки из конфига компонента."""
    engines = {}
    try:
        engines["xtts-v2"] = XttsEngine()
    except Exception as e:  # noqa: BLE001 — без XTTS служба всё равно живёт
        log("XTTS недоступен: %s" % e.__class__.__name__)
    f5_config = config.get("f5-ru") or {}
    try:
        if f5_config.get("enabled", True):
            engines["f5-ru"] = F5Engine(f5_config)
    except Exception as e:  # noqa: BLE001
        log("F5 недоступен: %s" % e.__class__.__name__)
    return engines


#: Настройки читаем один раз при старте: движок по умолчанию и параметры F5.
CONFIG = load_config()
CONFIG_DEFAULT_ENGINE = str(CONFIG.get("engine", "xtts-v2"))
SERVICE = VoiceService(build_engines(CONFIG), CONFIG_DEFAULT_ENGINE, CONFIG)


def wav_bytes(audio, rate: int) -> bytes:
    """float32 -> WAV (16 бит) в память."""
    import soundfile as sf

    buffer = io.BytesIO()
    sf.write(buffer, audio, rate, format="WAV", subtype="PCM_16")
    return buffer.getvalue()


class Handler(BaseHTTPRequestHandler):
    server_version = "KaraLocalVoice/" + VERSION
    protocol_version = "HTTP/1.1"

    # --- вспомогательное -------------------------------------------------
    def _token_ok(self) -> bool:
        expected = read_token()
        if not expected:
            return False
        given = self.headers.get(TOKEN_HEADER, "")
        return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, message: str) -> None:
        self._json(code, {"ok": False, "error": message})

    def _busy(self, what: str) -> None:
        """503 «занято»: синтез занят другим запросом — клиенту есть что сделать.

        Раньше второй /say просто ждал под замком и упирался в таймаут клиента:
        ни причины, ни совета. Теперь честный код, Retry-After и строка в журнале
        (находка аудита task-124).
        """
        body = json.dumps(
            {"ok": False, "error": "занято: %s" % what, "retry_after": RETRY_AFTER_SECONDS},
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(503)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Retry-After", str(int(RETRY_AFTER_SECONDS)))
        self.end_headers()
        self.wfile.write(body)
        log("Занято (%s) — ответил 503, повтор через %d с" % (what, RETRY_AFTER_SECONDS))

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise ValueError("тело должно быть JSON")
        if not isinstance(data, dict):
            raise ValueError("ожидался JSON-объект")
        return data

    def log_message(self, fmt, *args):  # noqa: D401 — глушим шум http.server
        return

    # --- методы ----------------------------------------------------------
    def do_GET(self):  # noqa: N802 — имя задаёт http.server
        if self.path.split("?")[0] != "/health":
            self._error(404, "неизвестный путь")
            return
        if not self._token_ok():
            self._json(200, {"ok": True})
            return
        self._json(200, SERVICE.state())

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path not in ("/say", "/warm", "/idle", "/engine", "/speed", "/reference", "/shutdown"):
            self._error(404, "неизвестный путь")
            return
        if not self._token_ok():
            self._error(401, "неверный или отсутствующий токен (заголовок %s)" % TOKEN_HEADER)
            return
        try:
            if path == "/speed":
                # Темп речи на ходу: владелец крутит его в настройках Кары.
                payload = self._body()
                if "value" not in payload:
                    self._error(400, "нужно поле value — число от %.1f до %.1f (например 0.9)"
                                % (SPEED_MIN, SPEED_MAX))
                    return
                speed = SERVICE.set_speed(payload.get("value"))
                self._json(200, {"ok": True, "speed": round(float(speed), 2)})
                return
            if path == "/reference":
                # Тембр на ходу: меняем эталон, модель не перезагружаем.
                payload = self._body()
                if "name" not in payload:
                    self._error(400, "нужно поле name — имя тембра (%s)"
                                % ", ".join(SERVICE.reference_names))
                    return
                name = SERVICE.set_reference(payload.get("name"))
                self._json(200, {"ok": True, "reference": name,
                                 "reference_seconds": SERVICE.reference_seconds})
                return
            if path == "/engine":
                # Выбор движка на ходу: старая модель выгружается, новая
                # загрузится при первом синтезе. Формат звука не меняется.
                payload = self._body()
                if "name" not in payload:
                    self._error(400, "нужно поле name — имя движка (%s)"
                                % ", ".join(SERVICE.engines))
                    return
                name = SERVICE.set_engine(payload.get("name"))
                self._json(200, {"ok": True, "engine": name, "sample_rate": SAMPLE_RATE})
                return
            if path == "/idle":
                # Смена порога простоя на ходу: Кара выставляет его из настроек.
                payload = self._body()
                if "seconds" not in payload:
                    self._error(400, "нужно поле seconds — целое число секунд")
                    return
                seconds = SERVICE.set_idle(payload.get("seconds"))
                # Отдаём ЦЕЛОЕ число: по контракту unload_after_seconds — секунды,
                # и Каре не придётся разбираться с «300.0» вместо 300.
                self._json(200, {"ok": True, "unload_after_seconds": int(seconds)})
                return
            if path == "/warm":
                if not SERVICE.acquire(WARM_BUSY_TIMEOUT):
                    self._busy("прогрев")
                    return
                try:
                    SERVICE.load()
                    # Пробный синтез: записываем реальную скорость на этой машине,
                    # чтобы status показывал её сразу, а не после первого ответа.
                    probe_seconds = None
                    try:
                        audio, rate = SERVICE.say(WARM_PROBE_TEXT)
                        probe_seconds = SERVICE.last_synth_seconds
                        del audio, rate
                    except Exception as e:  # noqa: BLE001 — прогрев не важнее службы
                        log("Пробный синтез не удался: %s" % e)
                finally:
                    SERVICE.release()
                self._json(200, {"ok": True, "loaded": True,
                                 "load_seconds": SERVICE.last_load_seconds,
                                 "probe_synth_seconds": probe_seconds,
                                 "probe_text": WARM_PROBE_TEXT,
                                 "loaded_after_probe": SERVICE.loaded})
                return
            if path == "/shutdown":
                self._json(200, {"ok": True, "stopping": True})
                log("Получена команда остановки")
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            payload = self._body()
            text = str(payload.get("text") or "")
            fmt = str(payload.get("format") or "wav").lower()
            if fmt not in ("wav", "pcm"):
                self._error(400, "format должен быть wav или pcm")
                return
            left_whole = len(text) <= MAX_TEXT_CHARS
            # Занимаем синтез ЗАРАНЕЕ и с пределом: если служба занята другим
            # запросом, честно отвечаем 503, а не ждём молча до таймаута клиента.
            if not SERVICE.acquire(SAY_BUSY_TIMEOUT):
                self._busy("синтез")
                return
            try:
                audio, rate = SERVICE.say(text)
            finally:
                SERVICE.release()
            if fmt == "wav":
                body = wav_bytes(audio, rate)
                content_type = "audio/wav"
            else:
                # ровно то, что принимает core/audio.py: float32 little-endian
                body = audio.astype("<f4").tobytes()
                content_type = "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Audio-Rate", str(rate))
            self.send_header("X-Audio-Channels", "1")
            self.send_header("X-Audio-Format", "f32le" if fmt == "pcm" else "pcm_s16le")
            self.send_header("X-Audio-Seconds", "%.2f" % (len(audio) / float(rate)))
            self.send_header("X-Synth-Seconds", "%.2f" % (SERVICE.last_synth_seconds or 0))
            #: Текст, который РЕАЛЬНО прозвучал (цифры развёрнуты словами и т.д.).
            #: Кириллица в заголовок не влезает, поэтому base64. Каре он нужен для
            #: липсинка: по исходному тексту с числительными метки расходятся.
            spoken = getattr(SERVICE, "last_spoken_text", "") or ""
            if spoken:
                self.send_header(
                    "X-Spoken-B64",
                    base64.b64encode(spoken.encode("utf-8")).decode("ascii"),
                )
            if not left_whole:
                # Клиент обязан узнать, что услышал только начало текста.
                self.send_header("X-Truncated", "1")
            self.end_headers()
            self.wfile.write(body)
            log("Синтез %.2f с (%.2f с речи, %d знаков, %s)%s"
                % (SERVICE.last_synth_seconds or 0, len(audio) / float(rate), len(text), fmt,
                   "" if left_whole else "; текст был обрезан"))
        except ValueError as e:
            self._error(400, str(e))
        except Exception as e:  # noqa: BLE001 — служба не должна падать от запроса
            log("Ошибка запроса %s: %s\n%s" % (path, e, traceback.format_exc()))
            self._error(500, "ошибка синтеза: %s" % e.__class__.__name__)


def selftest() -> int:
    """Проверка на месте: загрузка модели, синтез, время."""
    print("Проверка локального голоса…")
    if not REF_AUDIO.is_file():
        print("НЕТ эталона голоса: %s" % REF_AUDIO)
        return 2
    started = time.perf_counter()
    SERVICE.load()
    print("  модель загружена за %.1f с (устройство: %s)" % (time.perf_counter() - started, SERVICE.device))
    audio, rate = SERVICE.say("Проверка голоса. Раз, два, три.")
    print("  синтез: %.2f с, звук %.2f с, частота %d Гц"
          % (SERVICE.last_synth_seconds, len(audio) / float(rate), rate))
    out = LOG_DIR / "selftest.wav"
    out.write_bytes(wav_bytes(audio, rate))
    print("  образец: %s" % out)
    state = SERVICE.state()
    print("  видеопамять под моделью: %s МиБ" % state.get("vram_allocated_mib", "?"))
    SERVICE.unload("после проверки")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Локальный голос Кары (XTTS v2)")
    parser.add_argument("--selftest", action="store_true", help="проверить модель и синтез, затем выйти")
    args = parser.parse_args()
    if args.selftest:
        return selftest()

    if not REF_AUDIO.is_file():
        log("НЕТ эталона голоса: %s — служба не сможет синтезировать" % REF_AUDIO)
    if not read_token():
        log("НЕТ файла токена %s — все запросы будут отклоняться" % TOKEN_FILE)
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as e:
        log("Порт %d занят (%s) — похоже, служба уже запущена" % (PORT, e))
        return 2
    server.daemon_threads = True
    threading.Thread(target=SERVICE.idle_watch, daemon=True).start()
    log("Служба запущена: http://%s:%d, движок %s, устройство %s, выгрузка по простою %.0f с, токен: %s"
        % (HOST, PORT, SERVICE.current, SERVICE.device, SERVICE.idle_seconds, TOKEN_FILE))
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        SERVICE.unload("остановка службы")
        log("Служба остановлена")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())









