import asyncio
import base64
import hashlib
import http.client
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy

from . import log, paths

_log = log.get("kara.tts")

# Сервис edge-tts периодически закрывает поток без единого байта аудио
# (NoAudioReceived): это транзиентный сбой сервиса, а не ошибка текста.
# Файловый путь: ДВЕ попытки, а не три (замер 20.11.2026: при приступе отказ
# приходит за ~3 с — третья попытка это ещё ~3 с тишины впустую). Пауза 0,6 с:
# за 0,2 с сервис не успевает очнуться, а 0,5–0,7 — успевает (повтор проходил).
ATTEMPTS = 2
RETRY_PAUSE = 0.6

# --- предохранитель против приступов облака --------------------------------
# edge-tts — бесплатная неофициальная конечная точка: отказывает приступами
# (20.11.2026: 8 отказов NoAudioReceived на 8 фраз, при этом в здоровом
# состоянии ответ 0,8–1,3 с). Долбить сервис и ждать в такой приступ
# бессмысленно: два отказа в коротком окне — значит дальше будет только
# тишина, поэтому уходим на встроенный голос Windows и BREAKER_HOLD секунд
# облако не трогаем. Это штатное поведение: в журнал пишем INFO, не WARNING.
BREAKER_WINDOW = 30.0   # за какое окно считаем отказы облака, секунды
#: Порог: ОДИН отказ выключает облако на BREAKER_HOLD секунд. Раньше стояло 2, и
#: первая неудачная фраза тратила время на повторы внутри библиотеки, прежде чем
#: вторая выключала облако (живой замер 30.11.2026: полосы обрывов по 5–10 минут).
#: Теперь откат дешёвый и на ТОМ ЖЕ голосе — клон Светланы по фрагментам, — так
#: что ждать повторов незачем: лучше сразу уйти на локальный голос.
BREAKER_THRESHOLD = 1
BREAKER_HOLD = 60.0     # сколько не трогаем облако, секунды


def _is_service_outage(error) -> bool:
    """Сбой СЛУЖБЫ (повтор и предохранитель уместны) или «голосу нечего сказать»?

    edge-tts 7.4 различает два вида ``NoAudioReceived`` и кладёт в исключение
    ``close_code`` (оборванное соединение — служба бросила нас) либо ничего (служба
    ответила штатно, но аудио нет: тексту или голосу нечего сказать). Первое —
    транзиентный сбой, второе повтором не лечится и не должно выключать облако
    для всех остальных фраз.

    ``None`` (пустой ответ без исключения) считаем сбоем: причина неизвестна, а
    предохранитель защищает от лавины.
    """
    if error is None:
        return True
    if getattr(error, "close_code", None) is not None:
        return True
    name = error.__class__.__name__
    if name == "ConnectionClosedBeforeAudio":
        return True
    if name == "NoAudioReceived":
        return False
    return True  # сеть, таймаут, обрыв websocket — сбой службы

# --- обрывы потока: СВОИ таймауты вместо штатных секунд-минут ----------------
# Причина задержек, найденная 20.11.2026: у edge_tts.Communicate по умолчанию
# connect_timeout=10 и receive_timeout=60, а Кара эти параметры не задавала.
# Поэтому «сервис не прислал аудио» означало зависание до минуты, а попыток
# потока было три — в живой сессии это дало медиану синтеза 9,2 с и максимум
# 57,9 с. Замер того же сервиса с этой машины: поток отдаёт ПЕРВЫЙ кусок за
# 0,78–4,05 с (весь поток 1,1–8,5 с), файловый путь готов за 1,16–1,31 с.
# Значит свои пределы — секунды: подключение 5 с, чтение 6 с.
STREAM_CONNECT_TIMEOUT = 5
STREAM_RECEIVE_TIMEOUT = 6
#: Сколько раз edge-tts САМ повторяет оборванное соединение и с какой паузой.
#: До 7.4 библиотека повторов не умела вовсе: каждый обрыв службы (а они идут
#: окнами — так и написано в её TROUBLESHOOTING) становился отказом Кары, и
#: предохранитель щёлкал постоянно. Живая жалоба владельца 30.11.2026: «часто
#: облачный голос отваливается». Повтор внутри библиотеки — самый дешёвый способ:
#: он не тратит наш виток и не выключает облако.
CLOUD_RETRIES = 2
CLOUD_RETRY_DELAY = 0.8
#: Повторы внутри библиотеки для ПОТОКОВОГО пути: ноль. Поток — быстрая проба:
#: сорвался — сразу берём локальный клон по фрагментам (тот же голос, звук через
#: секунды), а не ждём повторов. Файловому пути повторы оставляем: он последняя
#: попытка облака перед встроенным голосом Windows.
STREAM_RETRIES = 0

# --- кэш коротких фраз ------------------------------------------------------
#: Кэшируем ТОЛЬКО короткие реплики. Смысл: служебные и повторяющиеся фразы
#: («Готово.», «Сейчас: …», «Секунду…») синтезируются один раз, а содержимое
#: разговора (пересказы писем, ответы по существу) в кэш не попадает вовсе.
CACHE_MAX_CHARS = 160
#: Сколько файлов держим: кэш лежит в KARA_TEMP_DIR и не должен расти бесконечно.
CACHE_MAX_FILES = 50
#: Имя каталога кэша внутри KARA_TEMP_DIR.
CACHE_FOLDER = "tts-cache"

#: Фраза для прогрева: её никто не слышит, важен только поднятый сеанс связи.
#: Первый синтез в сессии платит за установку соединения — по замерам это
#: секунды, и платить их в момент ответа пользователю незачем.
WARMUP_TEXT = "Ага."

# Запасной голос — встроенный синтез Windows (System.Speech). Он работает без
# интернета, поэтому Кара не замолкает, когда облако отказывает. Так было
# 04.11.2026: сервис Microsoft три минуты на каждую фразу отвечал «No audio was
# received», и Кара молчала, хотя распознавание и ответы работали.
SAPI_TIMEOUT = 90.0

_SAPI_SCRIPT = """
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  $lang = 'ru'
  if ($env:KARA_SAPI_LANG) { $lang = $env:KARA_SAPI_LANG }
  $voice = $synth.GetInstalledVoices() |
    Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like ($lang + '*') } |
    Select-Object -First 1
  if ($voice) { $synth.SelectVoice($voice.VoiceInfo.Name) }
  $synth.SetOutputToWaveFile($env:KARA_SAPI_OUT)
  $synth.Speak($env:KARA_SAPI_TEXT)
} finally {
  $synth.Dispose()
}
"""


def sapi_available() -> bool:
    """Есть ли встроенный голос Windows (запасной путь озвучки)."""
    return sys.platform == "win32"


def sapi_wav(text: str, out: Path, language: str = "ru") -> bool:
    """Пишет речь встроенным голосом Windows в WAV. Возвращает успех.

    Текст передаём переменной окружения: так кириллица доходит без возни с
    кавычками и кодировкой командной строки.
    """
    if not sapi_available():
        return False
    env = dict(os.environ)
    env["KARA_SAPI_TEXT"] = text
    env["KARA_SAPI_OUT"] = str(out)
    if language:
        env["KARA_SAPI_LANG"] = "en" if str(language).strip().lower() == "en" else "ru"
    else:
        env.setdefault("KARA_SAPI_LANG", "ru")
    try:
        done = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-Command",
                _SAPI_SCRIPT,
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=SAPI_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as e:
        _log.warning("Встроенный голос Windows не сработал: %s", e.__class__.__name__)
        return False
    if done.returncode != 0 or not out.exists() or out.stat().st_size <= 0:
        _log.warning("Встроенный голос Windows не дал звука (код %s)", done.returncode)
        return False
    return True


def remove(path) -> None:
    """Удаляет mp3 после воспроизведения — временные файлы не копятся."""
    if not path:
        return
    try:
        Path(path).unlink()
    except OSError:
        pass


# --- локальный голос (клон Светланы) ----------------------------------------
# Необязательная отдельная служба на 127.0.0.1. Порядок голоса в Каре:
# облако (быстро, ~1 с) → этот клон → встроенный голос Windows.
# Общение — штатным urllib: новых зависимостей в Каре не появляется.
LOCAL_VOICE_HOST = "127.0.0.1"
LOCAL_VOICE_PORT = 8756
#: Имя папки компонента внутри данных Кары (переопределяется KARA_LOCAL_VOICE_DIR).
LOCAL_VOICE_DIRNAME = "voice-local"
#: Токен службы лежит в этой папке; без него /health отдаёт только {"ok":true}.
LOCAL_VOICE_TOKEN = "token.txt"
#: Частота локального PCM: служба отдаёт float32le, моно, 24 кГц.
LOCAL_VOICE_RATE = 24000
#: Проба живости: короткая, чтобы мёртвая служба не задерживала ход.
LOCAL_VOICE_PROBE_TIMEOUT = 1.5
#: Синтез фрагмента. Замер 21.11.2026 (живая жалоба владельца): после выгрузки по
#: простою модель грузится до 30 с, плюс синтез до 3 с — прежние 25 с обрывали
#: именно загрузку, и Кара падала на встроенный голос Windows (в режиме «только
#: локальный» владелец сразу слышал чужой голос). Поэтому:
#: первый фрагмент ждём щедро (он и платит за загрузку), следующие — меньше:
#: модель уже в памяти, и такая пауза означала бы настоящую поломку.
LOCAL_VOICE_SAY_TIMEOUT = 60.0
LOCAL_VOICE_SAY_TIMEOUT_WARM = 45.0
#: Через сколько секунд ожидания объяснить в журнале, что клон грузит модель:
#: иначе по журналу виден только таймаут, а причина — загрузка.
LOCAL_VOICE_SLOW_WARN = 3.0
#: Прогрев грузит модель (16 с) — это фоновая задача, предел щедрый.
LOCAL_VOICE_WARM_TIMEOUT = 90.0
#: Как часто можно спрашивать /health «загружена ли модель» при начале хода:
#: дёргать службу на каждом ходу незачем (замеры: загрузка 11–31 с, простой
#: 181–183 с — пауза в разговоре не должна наказывать следующий ответ).
LOCAL_VOICE_HEALTH_INTERVAL = 5.0
#: Сколько раз пробовать /say, если служба ответила 503 «занято»: второй раз
#: после короткого ожидания. Больше нельзя — это уже задержка ответа.
LOCAL_VOICE_BUSY_ATTEMPTS = 2
#: Как часто ядру разрешено ПОДНИМАТЬ упавшую службу клона. Живой случай
#: 28.11.2026: обновление штатно гасит службу и поднимает обратно, но если
#: подъём не удался, клон молчал до перезагрузки — Кара отвечала встроенным
#: голосом Windows. Теперь ядро замечает «служба не отвечает» и поднимает её
#: само, но не чаще раза в пять минут: молотить процессами нельзя.
#: Сколько ждём подъёма службы клона при прогреве на старте (секунды).
#: start.ps1 сам ждёт готовности до 120 с, здесь — с запасом.
LOCAL_VOICE_BOOT_WAIT = 150.0
LOCAL_VOICE_START_COOLDOWN = 300.0
#: Предел фрагмента локального синтеза, знаков: длинное предложение режем по
#: запятым, чтобы первый кусок был коротким и звук пошёл почти сразу.
LOCAL_STREAM_MAX_FRAGMENT = 200

# --- свой пул потоков для локальной службы -----------------------------------
# Зачем отдельный пул. asyncio.wait_for отменяет future, но НЕ убивает поток в
# ThreadPoolExecutor: блокирующий urllib продолжает ждать ответ, а служба в это
# время честно синтезирует (до 45–60 с). В общем пуле такие «зависшие» синтезы
# вычерпывали потоки у STT (main.py), воспроизведения и player.close — и весь
# голосовой ход вставал (находка аудита task-124). Свои два потока изолируют
# сбой локали от остального тракта; при обрыве запроса поток освобождается
# быстрее (см. LocalVoice.abort).
LOCAL_VOICE_POOL_WORKERS = 2
_LOCAL_POOL = None
_LOCAL_POOL_LOCK = threading.Lock()


def _local_pool() -> ThreadPoolExecutor:
    """Пул для обращений к локальной службе (создаётся один раз)."""
    global _LOCAL_POOL
    with _LOCAL_POOL_LOCK:
        if _LOCAL_POOL is None:
            _LOCAL_POOL = ThreadPoolExecutor(
                max_workers=LOCAL_VOICE_POOL_WORKERS,
                thread_name_prefix="kara-local-voice",
            )
        return _LOCAL_POOL


def _retry_after_seconds(error) -> float:
    """Сколько просила подождать служба (заголовок Retry-After у 503 «занято»)."""
    try:
        value = float(error.headers.get("Retry-After") or 0)
    except (TypeError, ValueError, AttributeError):
        value = 0.0
    return min(max(value, 0.5), 3.0)


def _abort_local(client) -> bool:
    """Обрывает незавершённый запрос к службе, если клиент это умеет."""
    abort = getattr(client, "abort", None)
    if not callable(abort):
        return False
    try:
        return bool(abort())
    except Exception:  # noqa: BLE001 — обрыв не важнее ответа
        return False


def _discard_task(task) -> None:
    """Гасит заранее запущенную задачу: отменяет и «съедает» её исключение.

    Иначе отменённый синтез продолжает занимать поток, а asyncio пишет «Task
    exception was never retrieved» (находка аудита task-124: выброшенный фрагмент
    досинтезировался на GPU).
    """
    if task is None:
        return
    if not task.done():
        task.cancel()
        return
    if task.cancelled():
        return
    try:
        task.exception()
    except Exception:  # noqa: BLE001 — задача уже мертва
        pass


#: Границы предложений (разделитель остаётся в конце фрагмента).
_SENTENCE_END_RE = re.compile(r"(?<=[.!?…])[ \t\n]+")
#: Внутри длинного предложения режем по запятым, точкам с запятой и двоеточиям.
_CLAUSE_END_RE = re.compile(r"(?<=[,;:])[ \t\n]+")
#: Слова во фрагменте: всё, что не пробел (знаки препинания остаются при слове —
#: окно берёт из них буквы для артикуляции, а нечитаемые сводит к покою).
_WORD_RE = re.compile(r"[^\s]+")
#: Минимум на слово в приблизительных метках, секунды: короткие слова не должны
#: пролетать мгновенно — губы не успевают за ними.
LOCAL_WORD_MIN_SECONDS = 0.06
#: Гласные — по ним считаем слоги. Слог ближе к длительности произнесения, чем
#: буква: «Здравствуйте» длиннее «да», но не в пять раз, а примерно в два.
_VOWELS = set("аеёиоуыэюяАЕЁИОУЫЭЮЯ")
#: Паузы на знаках препинания, секунды. Локальный синтез действительно молчит на
#: них (проверено по звуку), и эти паузы надо вычитать из речи — иначе слова
#: «уезжают» вперёд и к концу фразы расходятся со звуком тем сильнее, чем больше
#: в ней знаков.
PAUSE_SECONDS = {
    ",": 0.20, ";": 0.25, ":": 0.25, "—": 0.30, "–": 0.30, "-": 0.25,
    ".": 0.35, "!": 0.35, "?": 0.35, "…": 0.40,
}


def syllable_count(word: str) -> int:
    """Число слогов = число гласных (как минимум один)."""
    return max(1, sum(1 for char in word if char in _VOWELS))


def trailing_pause(word: str) -> float:
    """Пауза после слова: самая длинная из знаков в его хвосте."""
    pause = 0.0
    for char in reversed(word):
        if char in PAUSE_SECONDS:
            pause = max(pause, PAUSE_SECONDS[char])
        elif char.isalnum():
            break
    return pause


def speech_span(pcm, rate: int, threshold: float = 0.01) -> tuple:
    """Где в куске звука реально речь: (начало, конец) в секундах.

    Клон добавляет по краям тишину — замер 03.12.2026: около 0,26 с спереди и
    1,0 с сзади на каждый кусок. Она не речь, и метки слов по ней растягивать
    нельзя: первое слово начинало двигать губами за 0,16 с до звука, а последнее
    тянулось в тишину. Границы берём по громкости (окна по 20 мс).

    Если речи не нашли вовсе — возвращаем весь кусок: пусть лучше метки будут
    как раньше, чем пропадут.
    """
    try:
        import numpy
    except Exception:  # noqa: BLE001 — без numpy работаем по-старому
        return 0.0, (len(pcm) / float(rate or 1) if rate else 0.0)
    try:
        audio = numpy.frombuffer(pcm, dtype="<f4") if isinstance(pcm, (bytes, bytearray)) else numpy.asarray(pcm, dtype="float32")
    except Exception:  # noqa: BLE001
        return 0.0, (len(pcm) / float(rate or 1) if rate else 0.0)
    total = len(audio) / float(rate or 1)
    window = max(1, int(rate * 0.02))
    usable = (len(audio) // window) * window
    if usable <= 0 or not rate:
        return 0.0, total
    frames = audio[:usable].reshape(-1, window)
    loud = numpy.sqrt((frames ** 2).mean(axis=1)) > float(threshold)
    indexes = numpy.flatnonzero(loud)
    if indexes.size == 0:
        return 0.0, total
    return float(indexes[0]) * window / rate, float(indexes[-1] + 1) * window / rate


def approximate_word_marks(text: str, duration: float, offset: float = 0.0) -> list:
    """Приблизительные метки слов для локального синтеза.

    Локальные движки (XTTS, F5) не отдают WordBoundary, поэтому точной шкалы слов
    у нас нет. Делим длительность звука фрагмента между словами:

    * вес слова — число СЛОГОВ (гласных), а не букв: так ближе к произнесению;
    * на знаках препинания вычитаем отдельную паузу (запятая ~0,2 с, точка
      ~0,35 с), потому что синтез на них молчит, а слова — нет;
    * сумма всех `d` по-прежнему сходится с длительностью аудио: окно считает по
      ней конец речи.

    Формат тот же, что у облачных меток: `t` — смещение от НАЧАЛА ОТВЕТА
    (накапливается по фрагментам), `d` — длительность, `w` — слово.

    Точность: сверка с пословными метками Whisper дала среднюю ошибку начала
    слова 198 мс против 269 мс у прежней формулы по буквам (по 27 словам трёх
    фраз). Точнее может быть только выравнивание по Whisper
    (`word_timestamps=True`) — оно стоит ~3 с процессорного времени на фразу.
    """
    words = _WORD_RE.findall(str(text or ""))
    duration = max(0.0, float(duration or 0.0))
    if not words or duration <= 0.0:
        return []

    pauses = [trailing_pause(word) for word in words]
    pauses[-1] = 0.0                     # в конце фрагмента пауза не нужна
    wanted = float(sum(pauses))
    # Паузы не могут съесть больше половины звука — иначе режем их пропорционально
    # (бывает, если движок сказал быстрее, чем мы ждали).
    budget = min(wanted, duration * 0.5)
    if wanted > 0:
        scale = budget / wanted
        pauses = [pause * scale for pause in pauses]

    speech = max(0.0, duration - sum(pauses))
    weights = [float(syllable_count(word)) for word in words]
    # Минимум на слово, но не больше, чем позволяет сама речь.
    minimum = min(LOCAL_WORD_MIN_SECONDS, speech / len(words))
    free = max(0.0, speech - minimum * len(words))
    total = float(sum(weights)) or 1.0

    marks = []
    cursor = float(offset or 0.0)
    for word, weight, pause in zip(words, weights, pauses):
        length = minimum + free * (weight / total)
        marks.append({"t": round(cursor, 3), "d": round(length, 3), "w": word})
        cursor += length + pause
    # Округления копят крошечный зазор — подгоняем хвост, чтобы сумма `d`
    # сошлась с длительностью звука.
    drift = (float(offset or 0.0) + duration) - (marks[-1]["t"] + marks[-1]["d"])
    marks[-1]["d"] = round(marks[-1]["d"] + drift, 3)
    return marks


#: Эмоция фразы → тембр компонента (имена эталонов из voice-local/config.json).
#: Просьба владельца 01.12.2026: «здорово, если локальный синтезатор реагирует на
#: её эмодзи». Компонент умеет менять эталон на ходу, модель не перезагружается.
EMOTION_TIMBRES = (
    #: Тёплый — первым: сердечки и мягкие знаки говорят о нежности сильнее, чем
    #: восклицание. Проверка идёт по порядку, поэтому при «Ура! ❤️» победит тепло.
    (re.compile(r"[❤🧡💛💚💙💜🩷💖💗💓💞💕💌🥰😍🤗☺]"), "warm"),
    #: Мягкие знаки: тильда и тёплые слова. Букву «ь» сюда НЕ берём — она есть
#: почти в каждом слове, и «тёплым» стал бы любой ответ.
(re.compile(r"~|\bобнимаю\b|\bобнимашки\b"), "warm"),
    (re.compile(r"[😄😊😃😁🎉🥳👍✨🔥💪🙌]"), "energetic"),
    (re.compile(r"[😔😢😞😟🥺💔😴😩🙁]"), "calm"),
    (re.compile(r"\.\.\.|…"), "calm"),
)
#: Вопрос в конце фразы: у компонента есть отдельный эталон с подъёмом в конце.
#: Какому ЭТАЛОНУ компонента соответствует эмоция. Отдельного «тёплого» эталона
#: нет и выдумать его нельзя — эталон обязан быть записью голоса владельца.
#: Поэтому тёплый — это мягкий голос (calm) плюс чуть более медленный темп:
#: так он отличается от спокойного и проверяемо отличается от весёлого.
EMOTION_REFERENCE = {"warm": "calm"}
#: Поправка темпа для эмоции (к темпу владельца).
EMOTION_SPEED_DELTA = {"warm": -0.05}
#: Границы темпа компонента (POST /speed принимает 0.5…1.5).
LOCAL_SPEED_MIN = 0.5
LOCAL_SPEED_MAX = 1.5
#: Темп по умолчанию, если настройка не приходила.
LOCAL_SPEED_DEFAULT = 0.85


def emotion_timbre(text: str) -> str:
    """Какой тон просит сама фраза: тепло, радость, грусть или многоточие.

    Пусто — «как выбрал владелец»: нейтральные фразы не трогаем вовсе.

    Правило «вопрос в конце» убрано 03.12.2026: Кара задаёт вопросы постоянно, и
    эталон менялся по нескольку раз за ответ. А эталоны разной длины меняют ТЕМП
    речи (3,9 с против 4,4 с) — владелец слышал это как «тараторит».
    """
    value = str(text or "")
    for pattern, name in EMOTION_TIMBRES:
        if pattern.search(value):
            return name
    return ""


#: Есть ли в тексте что ПРОИЗНОСИТЬ: буквы или цифры (кириллица/латиница).
#: Один эмодзи, многоточие или тире речью не являются, а локальный клон (RUAccent)
#: вырезает их в пустую строку — служба отвечала 500, и голос «падал»
#: (живой случай 18.12.2026: ответы, кончающиеся «🌿»). Такие куски не отправляем.
_SPEAKABLE_RE = re.compile(r"[0-9A-Za-zА-Яа-яЁё]")


def speakable(text) -> bool:
    """Есть ли в тексте слова/цифры (а не только эмодзи и знаки)."""
    return bool(_SPEAKABLE_RE.search(str(text or "")))


def split_for_local_stream(text: str, limit: int = LOCAL_STREAM_MAX_FRAGMENT) -> list:
    """Режет ответ на фрагменты для пофрагментного локального синтеза.

    Сначала по границам предложений: первое предложение уходит в синтез
    немедленно, и звук начинается, пока остальные ещё считаются. Длинные
    предложения (> limit знаков) дробим по запятым — первый фрагмент должен быть
    коротким. Совсем длинный кусок без разделителей режем по словам.
    """
    fragments = []
    for sentence in _SENTENCE_END_RE.split(str(text or "").strip()):
        sentence = sentence.strip()
        if not sentence:
            continue
        #: «🌿», «…», «—» — не речь: RUAccent на стороне клона их вырезает,
        #: и служба отвечала 500 (см. speakable выше).
        if not speakable(sentence):
            continue
        if len(sentence) <= limit:
            fragments.append(sentence)
            continue
        current = ""
        for clause in _CLAUSE_END_RE.split(sentence):
            clause = clause.strip()
            if not clause:
                continue
            if current and len(current) + len(clause) + 1 > limit:
                fragments.append(current)
                current = clause
            else:
                current = (current + " " + clause).strip() if current else clause
            # Кусок без запятых сам длиннее предела — режем по словам.
            while len(current) > limit:
                cut = current.rfind(" ", 0, limit)
                if cut <= 0:
                    break
                fragments.append(current[:cut].strip())
                current = current[cut:].strip()
        if current:
            fragments.append(current)
    return fragments


def _local_voice_dir(directory=None) -> Path:
    """Папка компонента: настройка → KARA_LOCAL_VOICE_DIR → данные Кары."""
    text = str(directory or os.environ.get("KARA_LOCAL_VOICE_DIR") or "").strip()
    return Path(text) if text else (paths.DATA_DIR / LOCAL_VOICE_DIRNAME)


def _local_voice_python(directory: Path):
    """Есть ли чем запускать компонент: свой venv или внешний python.

    У компонента может не быть своего venv (сейчас он ходит в чужой через
    KARA_LOCAL_VOICE_PYTHON). Это нормально; если не нашлось ни того, ни
    другого — компонента для нас нет, и Кара молча работает как раньше.
    """
    candidates = []
    external = str(os.environ.get("KARA_LOCAL_VOICE_PYTHON") or "").strip()
    if external:
        candidates.append(Path(external))
    candidates += [
        directory / "venv" / "Scripts" / "python.exe",
        directory / ".venv" / "Scripts" / "python.exe",
        directory / "venv" / "bin" / "python",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


class LocalVoice:
    """Клиент локального компонента голоса (XTTS-клон Светланы).

    Компонент необязателен: нет папки/токена/python или служба молчит — просто
    отвечаем «нет», и Кара идёт следующей ступенью. Никаких новых зависимостей:
    только штатный urllib.
    """

    def __init__(self, directory=None, port=None):
        self.directory = _local_voice_dir(directory)
        env_port = str(os.environ.get("KARA_LOCAL_VOICE_PORT") or "").strip()
        self.port = int(port or env_port or LOCAL_VOICE_PORT)
        self._token = None
        #: Текст, который прозвучал в последнем синтезе (для меток липсинка).
        self.last_spoken_text = ""
        #: Ответы службы «в полёте»: их закрывает abort() (таймаут фрагмента).
        self._responses = set()
        self._abort_lock = threading.Lock()

    def abort(self) -> bool:
        """Обрывает незавершённые запросы к службе: их ответ уже не нужен.

        Отменить поток пула нельзя, поэтому таймаут фрагмента закрывает сам
        ответ: urllib выходит сразу, поток освобождается под следующий фрагмент,
        а не ждёт конца синтеза (находка аудита task-124).
        """
        with self._abort_lock:
            responses = list(self._responses)
            self._responses.clear()
        for response in responses:
            try:
                response.close()
            except Exception:  # noqa: BLE001 — ответ мог закрыться сам
                pass
        if responses:
            _log.info("Локальный голос: оборван запрос — ответ больше не нужен")
        return bool(responses)

    def token(self) -> str:
        """Токен службы из token.txt (читается один раз за жизнь объекта)."""
        if self._token is None:
            try:
                self._token = (
                    self.directory / LOCAL_VOICE_TOKEN
                ).read_text(encoding="utf-8").strip()
            except OSError:
                self._token = ""
        return self._token

    def available(self) -> bool:
        """Есть ли компонент: папка, токен и python (свой venv или внешний)."""
        if not self.directory.is_dir():
            _log.debug("Локальный голос: нет папки %s", self.directory)
            return False
        if not self.token():
            _log.debug("Локальный голос: нет %s", LOCAL_VOICE_TOKEN)
            return False
        if _local_voice_python(self.directory) is None:
            _log.debug(
                "Локальный голос: нет python (ни venv в папке, ни KARA_LOCAL_VOICE_PYTHON)"
            )
            return False
        return True

    def _request(self, path: str, payload=None, timeout=LOCAL_VOICE_PROBE_TIMEOUT):
        """Один запрос к службе: (код, заголовки, тело). Ошибки — наружу.

        На время чтения ответ регистрируется: ``abort()`` может закрыть его из
        другого потока, и тогда чтение выходит сразу, не дожидаясь конца ответа
        (нужно таймауту фрагмента — поток пула отменить нельзя).
        """
        url = "http://%s:%d%s" % (LOCAL_VOICE_HOST, self.port, path)
        headers = {"X-Kara-Token": self.token()}
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(
            url, data=data, headers=headers, method="POST" if data is not None else "GET"
        )
        response = urllib.request.urlopen(request, timeout=timeout)
        with self._abort_lock:
            self._responses.add(response)
        try:
            return response.status, dict(response.headers), response.read()
        finally:
            with self._abort_lock:
                self._responses.discard(response)
            try:
                response.close()
            except Exception:  # noqa: BLE001 — закрытие не важнее ответа
                pass

    def health(self, timeout=LOCAL_VOICE_PROBE_TIMEOUT) -> dict:
        """Подробности службы; пусто — если недоступна или ответила не 200."""
        try:
            status, _headers, body = self._request("/health", timeout=timeout)
            if status != 200:
                return {}
            payload = json.loads(body.decode("utf-8") or "{}")
            return payload if isinstance(payload, dict) else {}
        except (OSError, http.client.HTTPException, ValueError) as e:
            _log.debug("Локальный голос: /health не ответил (%s)", e.__class__.__name__)
            return {}

    def say_pcm(self, text: str, timeout=LOCAL_VOICE_SAY_TIMEOUT):
        """Синтез в сырой float32le mono. Возвращает (массив, частота) или None.

        Ноль конвертаций: служба отдаёт ровно тот формат, который принимает
        core/audio.py (float32 little-endian, моно, 24 кГц).

        Если служба занята (503 «занято»), коротко ждём столько, сколько она
        просила в Retry-After, и пробуем ещё раз: переключать голос на встроенный
        посреди ответа нельзя — владелец услышит два разных голоса (находка
        аудита task-124).
        """
        payload = {"text": text, "format": "pcm"}
        for attempt in range(LOCAL_VOICE_BUSY_ATTEMPTS):
            try:
                status, headers, body = self._request("/say", payload, timeout=timeout)
                break
            except urllib.error.HTTPError as e:
                if e.code == 503 and attempt + 1 < LOCAL_VOICE_BUSY_ATTEMPTS:
                    wait = _retry_after_seconds(e)
                    _log.info("Локальный голос занят (503) — повтор через %.1f с", wait)
                    time.sleep(wait)
                    continue
                _log.info("Локальный голос ответил %s — иду следующей ступенью", e.code)
                return None
            except (OSError, http.client.HTTPException, ValueError) as e:
                # ValueError — в том числе «токен не влез в заголовок»: компонент
                # необязателен, поэтому это просто следующая ступень, а не падение.
                _log.info(
                    "Локальный голос не ответил (%s) — иду следующей ступенью",
                    e.__class__.__name__,
                )
                return None
        else:
            # Все попытки — 503: служба занята дольше, чем мы готовы ждать.
            _log.info("Локальный голос всё время занят — иду следующей ступенью")
            return None
        if status != 200 or not body:
            _log.info("Локальный голос не дал звука (%s) — иду следующей ступенью", status)
            return None
        if str(headers.get("X-Truncated") or "").strip() == "1":
            # Служба честно сказала, что озвучила только начало текста: молчать
            # об этом нельзя — владелец слышит обрывок без предупреждения
            # (находка аудита task-124).
            _log.warning("Локальный голос озвучил только начало текста — служба его обрезала")
        raw = numpy.frombuffer(body, dtype="<f4")
        if raw.size == 0:
            _log.info("Локальный голос вернул пустой звук — иду следующей ступенью")
            return None
        rate = LOCAL_VOICE_RATE
        try:
            rate = int(headers.get("X-Audio-Rate") or LOCAL_VOICE_RATE)
        except (TypeError, ValueError):
            rate = LOCAL_VOICE_RATE
        #: Текст, который РЕАЛЬНО прозвучал (служба развернула цифры словами).
        #: Нужен для меток липсинка: по исходному тексту они расходятся.
        self.last_spoken_text = ""
        encoded = str(headers.get("X-Spoken-B64") or "").strip()
        if encoded:
            try:
                self.last_spoken_text = base64.b64decode(encoded).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 — метки не важнее звука
                self.last_spoken_text = ""
        return numpy.ascontiguousarray(raw, dtype="float32"), rate

    def engine(self, name: str, timeout=LOCAL_VOICE_PROBE_TIMEOUT) -> bool:
        """POST /engine: выбирает движок синтеза (xtts-v2 / f5-ru).

        Старый компонент может не знать эндпоинта (404) — это не ошибка: голос
        останется на его движке по умолчанию, настройка у Кары сохранится.
        """
        try:
            status, _headers, _body = self._request(
                "/engine", {"name": str(name)}, timeout=timeout
            )
        except urllib.error.HTTPError as e:
            _log.debug("Компонент не знает /engine (%s) — оставляю его движок как есть", e.code)
            return False
        except (OSError, http.client.HTTPException, ValueError) as e:
            _log.debug("Движок локального голоса не выбран (%s)", e.__class__.__name__)
            return False
        ok = status == 200
        _log.info(
            "Движок локального голоса: %s%s",
            name,
            "" if ok else " (компонент ответил %s)" % status,
        )
        return ok

    def speed(self, value, timeout=LOCAL_VOICE_PROBE_TIMEOUT) -> bool:
        """POST /speed: скорость речи клона (0.5…1.5 у компонента)."""
        try:
            status, _headers, _body = self._request(
                "/speed", {"value": float(value)}, timeout=timeout
            )
        except urllib.error.HTTPError as e:
            _log.debug("Компонент не знает /speed (%s) — оставляю его темп как есть", e.code)
            return False
        except (OSError, http.client.HTTPException, ValueError, TypeError) as e:
            _log.debug("Скорость локального голоса не выбрана (%s)", e.__class__.__name__)
            return False
        ok = status == 200
        _log.info("Скорость локального голоса: %.2f%s", float(value), "" if ok else " (отказ %s)" % status)
        return ok

    def reference(self, name: str, timeout=LOCAL_VOICE_PROBE_TIMEOUT) -> bool:
        """POST /reference: тембр (эталон) клона по имени из его references."""
        try:
            status, _headers, _body = self._request(
                "/reference", {"name": str(name)}, timeout=timeout
            )
        except urllib.error.HTTPError as e:
            _log.debug("Компонент не знает /reference (%s) — оставляю его тембр как есть", e.code)
            return False
        except (OSError, http.client.HTTPException, ValueError) as e:
            _log.debug("Тембр локального голоса не выбран (%s)", e.__class__.__name__)
            return False
        ok = status == 200
        _log.info("Тембр локального голоса: %s%s", name, "" if ok else " (отказ %s)" % status)
        return ok

    def warm(self, timeout=LOCAL_VOICE_WARM_TIMEOUT) -> bool:
        """Грузит модель заранее: первый ответ не платит 13–16 с за загрузку."""
        try:
            status, _headers, _body = self._request("/warm", {}, timeout=timeout)
        except urllib.error.HTTPError as e:
            _log.info("Прогрев локального голоса: отказ %s — работаю как обычно", e.code)
            return False
        except (OSError, http.client.HTTPException) as e:
            _log.info(
                "Прогрев локального голоса не удался (%s) — работаю как обычно",
                e.__class__.__name__,
            )
            return False
        ok = status == 200
        _log.info("Прогрев локального голоса: %s", "готов" if ok else "отказ")
        return ok

    def idle(self, seconds: int, timeout=LOCAL_VOICE_PROBE_TIMEOUT) -> bool:
        """POST /idle: через сколько секунд простоя освобождать память.

        Старый компонент может не знать этого эндпоинта (404) — это не ошибка:
        просто оставляем его политику как есть и живём дальше.
        """
        try:
            status, _headers, _body = self._request(
                "/idle", {"seconds": int(seconds)}, timeout=timeout
            )
        except urllib.error.HTTPError as e:
            _log.debug("Компонент не знает /idle (%s) — оставляю его простой как есть", e.code)
            return False
        except (OSError, http.client.HTTPException, ValueError) as e:
            _log.debug("Простой локального голоса не выставлен (%s)", e.__class__.__name__)
            return False
        ok = status == 200
        _log.info(
            "Простой локального голоса: %d с%s",
            int(seconds),
            "" if ok else " (компонент ответил %s)" % status,
        )
        return ok


def _mp3_decoder():
    """Инкрементальный декодер MP3.

    PyAV уже в поставке (78 МБ), поэтому новый вес не появляется. Важно, что он
    умеет `parse()` — то есть принимает ЧАСТЬ файла и отдаёт готовые кадры:
    именно так куски сети превращаются в звук по мере прихода.
    """
    import av  # noqa: PLC0415 — тяжёлый импорт, нужен только на потоковом пути

    return av.CodecContext.create("mp3", "r")


def _frame_to_pcm(frame):
    """Кадр PyAV -> mono float32 (в диапазоне [-1, 1]).

    `to_ndarray()` в этой версии PyAV не принимает format=, поэтому приводим тип
    сами: edge-tts отдаёт mp3, который декодируется в int16 (s16p).
    """
    data = frame.to_ndarray()
    if data.dtype == numpy.int16:
        data = data.astype("float32") / 32768.0
    elif data.dtype == numpy.int32:
        data = data.astype("float32") / 2147483648.0
    elif data.dtype == numpy.uint8:
        data = (data.astype("float32") - 128.0) / 128.0
    else:
        data = data.astype("float32")
    if data.ndim == 2 and data.shape[0] > 1:
        data = data.mean(axis=0)
    else:
        data = data.reshape(-1)
    return numpy.ascontiguousarray(data, dtype="float32")


def _decode_mp3_file(path):
    """MP3-файл (например, из кэша) -> куски PCM mono float32."""
    import av  # noqa: PLC0415 — тяжёлый импорт, нужен только на пути звука

    container = av.open(str(path))
    try:
        for frame in container.decode(audio=0):
            pcm = _frame_to_pcm(frame)
            if pcm.size:
                yield pcm, int(frame.sample_rate)
    finally:
        container.close()


class _CloudSkipped(RuntimeError):
    """Облако не трогаем: предохранитель открыт или голос выключен настройкой."""


class Tts:
    def __init__(
        self,
        voice: str,
        local_voice: str = "fallback",
        local_voice_dir: str = "",
        local_voice_port: int = None,
        language: str = "ru",
    ):
        self._voice = voice
        #: Русский голос облака (из настройки TTS_VOICE) — вернём при переключении.
        self._voice_ru = voice
        self._language = "en" if str(language or "").strip().lower() == "en" else "ru"
        #: True, если последний синтез сделан запасным голосом Windows.
        self.used_fallback = False
        #: Прогревали ли синтез в этой сессии (повторный прогрев не нужен).
        self._warmed = False
        #: Кэш коротких фраз можно выключить (проверки, отладка).
        self.cache_enabled = True
        #: Слова (WordBoundary) последнего ПОТОКОВОГО синтеза — для липсинка.
        self.last_stream_words = []
        #: Оборвался ли последний поток ПОСЛЕ того, как уже пошёл звук: тогда
        #: вызывающий дополняет остаток фразы из файла.
        self.last_stream_broken = False
        #: Что из текста осталось не озвученным потоком (пусто — озвучено всё):
        #: по этому остатку speak() добирает звук файловым путём, без повторов.
        self.last_stream_remainder = ""
        #: Предохранитель облака: времена последних отказов (монотонные секунды).
        self._fail_times: list = []
        #: До какого монотонного времени облако не трогаем (0.0 — можно звать).
        self._blocked_until = 0.0
        #: Политика локального голоса (клон Светланы): off | fallback | always.
        self.local_voice = str(local_voice or "fallback").strip().lower()
        #: Папка компонента (пусто — %LOCALAPPDATA%\Kara\voice-local).
        self.local_voice_dir = str(local_voice_dir or "")
        self.local_voice_port = local_voice_port
        #: Клиент компонента создаётся лениво: пока он не нужен, сети нет.
        self._local = None
        #: Тембр, выбранный владельцем в настройках, и последний отправленный.
        #: Нужны, чтобы эмоция фразы меняла эталон, а нейтральная возвращала выбор
        #: владельца (просьба 01.12.2026: «здорово, если клон реагирует на эмодзи»).
        self._local_timbre = ""
        self._applied_timbre = ""
        #: Темп, выбранный владельцем, и фактически выставленный службе.
        self._local_speed = 0.0
        self._applied_speed = 0.0
        #: Тембр, выбранный для ТЕКУЩЕГО ответа (None — ещё не решали).
        self._turn_timbre = None
        #: Когда последний раз спрашивали /health «загружена ли модель».
        self._local_checked_at = 0.0
        #: Идёт ли фоновый прогрев прямо сейчас (второй не запускаем).
        self._local_warming = False
        #: Когда последний раз ПОДНИМАЛИ упавшую службу клона (монотонные секунды).
        self._local_start_at = 0.0

    def set_language(self, language: str = "ru") -> None:
        """Язык озвучки: ru — русский голос, en — английский.

        Голос облака (edge-tts) переключаем между русским и английским. Локальный
        клон (F5-TTS_RUSSIAN) — русский; в английском режиме политику клона
        выключает ядро (apply_voice_policy), а встроенный голос Windows получает
        KARA_SAPI_LANG и выбирает английский голос, если он установлен.
        """
        from .config import TTS_VOICE_EN

        self._language = "en" if str(language or "").strip().lower() == "en" else "ru"
        self._voice = TTS_VOICE_EN if self._language == "en" else self._voice_ru
        #: Встроенный голос Windows читает KARA_SAPI_LANG из окружения (sapi_wav
        #: наследует его дочернему процессу): en → английский голос, ru → русский.
        try:
            os.environ["KARA_SAPI_LANG"] = self._language
        except Exception:  # noqa: BLE001 — окружение не важнее голоса
            pass
        _log.info("Язык озвучки: %s (голос %s)", self._language, self._voice)

    def apply_local_voice(self, mode, directory: str = "", port=None) -> None:
        """Применяет настройки голоса на ходу (без перезапуска Кары)."""
        mode = str(mode or "fallback").strip().lower()
        if mode not in ("off", "fallback", "always"):
            mode = "fallback"
        directory = str(directory or "")
        if (mode, directory, port) != (self.local_voice, self.local_voice_dir, self.local_voice_port):
            # Папка или порт могли измениться — клиент собираем заново.
            self._local = None
        self.local_voice = mode
        self.local_voice_dir = directory
        self.local_voice_port = port

    def _local_client(self) -> "LocalVoice":
        if self._local is None:
            self._local = LocalVoice(self.local_voice_dir or None, self.local_voice_port)
        return self._local

    def local_available(self) -> bool:
        """Включён ли локальный голос и есть ли компонент (без обращения к сети)."""
        return self.local_voice != "off" and self._local_client().available()

    def cloud_allowed(self) -> bool:
        """Можно ли идти в облако: голос не «always» и предохранитель закрыт."""
        return self.local_voice != "always" and not self.cloud_blocked()

    # --- прогрев клона и его простой ----------------------------------------

    def kick_local_warmup(self) -> bool:
        """Греет модель клона в ФОНЕ, если она выгружена. Не ждёт и не бросает.

        Вызывается в начале хода: ответ уходит облаком за секунду-две, а модель
        (загрузка 11–31 с) успевает подняться к моменту, когда клон реально
        понадобится — при приступе облака. Службу спрашиваем не чаще, чем раз в
        LOCAL_VOICE_HEALTH_INTERVAL секунд: на каждом ходу дёргать незачем.
        """
        try:
            if not self.local_available():
                return False
            now = time.monotonic()
            if now - self._local_checked_at < LOCAL_VOICE_HEALTH_INTERVAL:
                return False
            if self._local_warming:
                return False
            self._local_checked_at = now
            self._local_warming = True
        except Exception as e:  # noqa: BLE001 — прогрев не важнее ответа
            _log.debug("Проверка прогрева клона не удалась: %s", e.__class__.__name__)
            return False
        threading.Thread(
            target=self._warm_local_if_needed, name="kara-local-warm", daemon=True
        ).start()
        return True

    def _start_local_service(self) -> bool:
        """Поднимает службу клона, если её погасили (обновление, сбой, перезапуск).

        Живой случай 28.11.2026: установка обновления штатно гасит службу, чтобы
        заменить её файлы, и поднимает обратно по метке. Если подъём не удался,
        клон молчал до следующего входа в Windows, а Кара честно уходила на
        встроенный голос. Теперь ядро само замечает «служба не отвечает» и
        поднимает её — не чаще раза в LOCAL_VOICE_START_COOLDOWN секунд.

        Запуск фоновый: модель грузится 4–16 с, ждать её в голосовом ходу
        нельзя. Текущий ответ уйдёт следующей ступенью, а следующий — клоном.
        """
        now = time.monotonic()
        if now - self._local_start_at < LOCAL_VOICE_START_COOLDOWN:
            return False
        script = self._local_client().directory / "start.ps1"
        if not script.is_file():
            _log.debug("Служба клона не отвечает, а start.ps1 нет — поднимать нечем")
            return False
        self._local_start_at = now
        try:
            subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(script),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as e:  # noqa: BLE001 — подъём не важнее ответа
            _log.warning("Службу клона поднять не удалось: %s", e.__class__.__name__)
            return False
        _log.info("Служба локального голоса не отвечала — поднимаю её сама (фон)")
        return True

    def _warm_local_if_needed(self) -> None:
        """Тело фонового прогрева: /health → подъём службы → /warm."""
        try:
            client = self._local_client()
            health = client.health()
            if not health:
                # Служба не ответила вовсе. Раньше это молча игнорировалось
                # (пустой ответ не False) — и клон не работал до перезагрузки.
                self._start_local_service()
                return
            if health.get("loaded") is not False:
                # Модель уже в памяти (или компонент не сообщает состояние) —
                # грузить 1,8 ГБ заново не нужно.
                return
            _log.info("Модель клона выгружена — грею в фоне, ответ не ждёт")
            if not client.warm():
                _log.debug("Фоновый прогрев клона не удался")
        except Exception as e:  # noqa: BLE001 — прогрев не важнее ответа
            _log.debug("Фоновый прогрев клона не удался: %s", e.__class__.__name__)
        finally:
            self._local_warming = False

    def push_local_idle(self, minutes) -> bool:
        """Выставляет компоненту простой (минуты → секунды). Не бросает.

        Компонента может не быть, а старый может не знать /idle — тогда просто
        живём дальше: настройка уже сохранена, а служба останется со своей
        политикой простоя.
        """
        try:
            seconds = int(round(float(minutes) * 60))
        except (TypeError, ValueError):
            return False
        if seconds <= 0:
            return False
        try:
            if not self.local_available():
                return False
            return bool(self._local_client().idle(seconds))
        except Exception as e:  # noqa: BLE001 — настройка важнее службы
            _log.debug("Простой локального голоса не выставлен: %s", e.__class__.__name__)
            return False

    def push_local_idle_async(self, minutes) -> None:
        """То же, но в фоне: сохранение настроек не должно ждать сеть."""
        threading.Thread(
            target=self.push_local_idle, args=(minutes,), name="kara-local-idle", daemon=True
        ).start()

    def push_local_engine(self, name) -> bool:
        """Выбирает движок в компоненте. Не бросает: компонент необязателен."""
        engine = str(name or "").strip().lower()
        if not engine:
            return False
        try:
            if not self.local_available():
                return False
            return bool(self._local_client().engine(engine))
        except Exception as e:  # noqa: BLE001 — настройка важнее службы
            _log.debug("Движок локального голоса не выбран: %s", e.__class__.__name__)
            return False

    def push_local_engine_async(self, name) -> None:
        """То же, но в фоне: сохранение настроек не должно ждать сеть."""
        threading.Thread(
            target=self.push_local_engine, args=(name,), name="kara-local-engine", daemon=True
        ).start()

    def push_local_tuning(self, speed, timbre) -> bool:
        """Отправляет компоненту скорость речи и тембр. Не бросает.

        Оба запроса — к необязательной службе: нет компонента, старый без /speed
        и /reference, таймаут — просто живём дальше, настройка у Кары сохранена.
        """
        if not self.local_available():
            return False
        client = self._local_client()
        sent = False
        try:
            sent = bool(client.speed(float(speed))) or sent
        except (TypeError, ValueError):
            pass
        try:
            sent = bool(client.reference(str(timbre or "").strip().lower())) or sent
        except Exception as e:  # noqa: BLE001 — служба не важнее настроек
            _log.debug("Тембр не отправлен: %s", e.__class__.__name__)
        else:
            # Запоминаем выбор владельца: к нему возвращаем нейтральные фразы
            # после эмоциональных (см. _apply_emotion_timbre).
            self._local_timbre = str(timbre or "").strip().lower()
            self._applied_timbre = self._local_timbre
        try:
            self._local_speed = float(speed)
        except (TypeError, ValueError):
            self._local_speed = 0.0
        return sent

    def begin_utterance(self) -> None:
        """Новый ответ: тембр выбираем заново (см. _apply_emotion_timbre).

        Зовётся из speak()/speak_pieces() перед озвучкой ответа. Без этого
        решение осталось бы от прошлого ответа.
        """
        self._turn_timbre = None

    def _apply_emotion_timbre(self, client, text: str) -> None:
        """Подбирает эталон под эмоцию — ОДИН РАЗ на ответ.

        Компонент меняет тембр на ходу (модель не перезагружается), но эталоны
        разной длины меняют и ТЕМП речи: 3,9 с против 4,4 с. Пока решение
        принималось на каждое предложение, голос метался по нескольку раз за
        ответ, и на длинных ответах это звучало как «тараторит» (живая жалоба
        03.12.2026). Теперь решает ПЕРВОЕ предложение ответа, дальше — стабильно.
        """
        if self._turn_timbre is not None:
            return
        wanted = emotion_timbre(text) or str(self._local_timbre or "")
        self._turn_timbre = wanted
        reference = EMOTION_REFERENCE.get(wanted, wanted)
        if reference and reference != self._applied_timbre:
            try:
                if client.reference(reference):
                    _log.debug("Эталон под фразу: %s (эмоция %s)", reference, wanted or "нет")
                    self._applied_timbre = reference
            except Exception as e:  # noqa: BLE001 — тембр не важнее речи
                _log.debug("Эталон под фразу не переключился: %s", e.__class__.__name__)
        target_speed = self._emotion_speed(wanted)
        if abs(target_speed - self._applied_speed) > 0.001:
            try:
                if client.speed(target_speed):
                    _log.debug("Темп под фразу: %.2f (эмоция %s)", target_speed, wanted or "нет")
                    self._applied_speed = target_speed
            except Exception as e:  # noqa: BLE001 — темп не важнее речи
                _log.debug("Темп под фразу не переключился: %s", e.__class__.__name__)

    def _emotion_speed(self, name: str) -> float:
        """Темп для эмоции: темп владельца плюс поправка (тёплый — медленнее)."""
        base = float(self._local_speed or LOCAL_SPEED_DEFAULT)
        value = base + float(EMOTION_SPEED_DELTA.get(name, 0.0))
        # Округляем: 0.85 − 0.05 в двоичной дроби даёт 0.7999999999999999, а
        # службе незачем видеть такое число.
        return round(max(LOCAL_SPEED_MIN, min(LOCAL_SPEED_MAX, value)), 3)

    def push_local_tuning_async(self, speed, timbre) -> None:
        """То же, но в фоне: сохранение настроек не должно ждать сеть."""
        threading.Thread(
            target=self.push_local_tuning,
            args=(speed, timbre),
            name="kara-local-tuning",
            daemon=True,
        ).start()

    def _communicate(self, text: str, retries: int = None):
        """Клиент сервиса с НАШИМИ таймаутами (штатные — 10 и 60 секунд).

        Одно место создания клиента: и файловый путь, и поток получают один и
        тот же предел ожидания. Именно из-за штатного receive_timeout=60 попытка
        без аудио висела до минуты. ``retries`` — сколько раз библиотека сама
        повторит оборванное соединение (поток просит ноль: см. STREAM_RETRIES).
        """
        # edge_tts (и его aiohttp) импортируются ЛЕНИВО: это ~150 мс и десятки
        # модулей на старте ядра, а нужны только к первому облачному синтезу.
        # Python кэширует модуль, поэтому дальше вызов ничего не стоит.
        import edge_tts

        options = dict(
            boundary="WordBoundary",
            connect_timeout=STREAM_CONNECT_TIMEOUT,
            receive_timeout=STREAM_RECEIVE_TIMEOUT,
            max_retries=CLOUD_RETRIES if retries is None else int(retries),
            retry_delay=CLOUD_RETRY_DELAY,
        )
        # edge-tts до 7.4 повторов не знает. Убираем неподдерживаемые параметры
        # ЗАРАНЕЕ, по подписи: клиент обязан создаваться ровно в одном месте
        # (на это есть отдельный тест — иначе таймауты снова разъедутся).
        try:
            parameters = inspect.signature(edge_tts.Communicate.__init__).parameters
            free = any(
                item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters.values()
            )
            if not free:  # при **kwargs отдаём всё: лишнее отбросит сама библиотека
                options = {key: value for key, value in options.items() if key in parameters}
        except (TypeError, ValueError):  # подпись недоступна — отдаём как есть
            pass
        return edge_tts.Communicate(text, self._voice, **options)

    # --- кэш коротких фраз --------------------------------------------------

    def _cache_dir(self) -> Path:
        return paths.TEMP_DIR / CACHE_FOLDER

    def _cache_key(self, text: str) -> str:
        """Ключ кэша: текст + голос (голос не меняется, но пусть будет в ключе)."""
        raw = ("%s\x00%s" % (self._voice, text)).encode("utf-8")
        return hashlib.sha1(raw).hexdigest()

    def _cache_paths(self, text: str):
        base = self._cache_dir() / self._cache_key(text)
        return base.with_suffix(".mp3"), base.with_suffix(".json")

    def _cache_lookup(self, text: str):
        """(путь, слова) из кэша или None. Только короткие фразы."""
        if not self.cache_enabled or len(text) > CACHE_MAX_CHARS:
            return None
        try:
            mp3, meta = self._cache_paths(text)
            if not mp3.is_file() or mp3.stat().st_size == 0:
                return None
            words = json.loads(meta.read_text(encoding="utf-8")) if meta.is_file() else []
            os.utime(mp3, None)  # отмечаем как «свежий»: чистим давно не нужное
            return mp3, list(words)
        except Exception:  # noqa: BLE001 — кэш не важнее синтеза
            return None

    def _cache_store(self, text: str, data: bytes, words: list) -> None:
        """Кладёт КОРОТКУЮ фразу в кэш. Любая беда — просто не кэшируем."""
        if not self.cache_enabled or len(text) > CACHE_MAX_CHARS or not data:
            return
        try:
            folder = self._cache_dir()
            folder.mkdir(parents=True, exist_ok=True)
            mp3, meta = self._cache_paths(text)
            mp3.write_bytes(data)
            meta.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
            self._cache_prune()
        except Exception as e:  # noqa: BLE001 — кэш не важнее ответа
            _log.debug("Кэш фраз не записался: %s", e.__class__.__name__)

    def _cache_prune(self) -> None:
        """Держим не больше CACHE_MAX_FILES фраз, начиная с самых старых."""
        try:
            files = sorted(
                self._cache_dir().glob("*.mp3"), key=lambda item: item.stat().st_mtime
            )
            for old in files[:-CACHE_MAX_FILES] if len(files) > CACHE_MAX_FILES else []:
                old.unlink(missing_ok=True)
                old.with_suffix(".json").unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 — чистка не важнее работы
            pass

    async def warmup(self) -> bool:
        """Готовит синтез заранее: сеанс облака и модель локального голоса.

        Зачем: первый синтез в сессии платит за установку соединения (по замерам
        — секунды), а локальный компонент после простоя — ещё и 13–16 с за
        загрузку модели. Платить это в момент ответа пользователю незачем.

        Никогда не бросает исключение: прогрев не важнее самой работы Кары.
        Возвращает True, если голос готов. Вызывать лучше фоновой задачей при
        старте, чтобы не задерживать запуск.
        """
        if self._warmed:
            return True
        started = time.monotonic()
        local_ready = await self._warm_local()
        if self.local_voice == "always":
            # Облако выключено настройкой: греем только клон.
            self._warmed = local_ready
            _log.info(
                "Прогрев синтеза (локальный голос): %.2f с (%s)",
                time.monotonic() - started,
                "готов" if local_ready else "не удался",
            )
            return local_ready
        if self.cloud_blocked():
            # Облако на предохранителе: прогревать нечего, сеанс не поднимем.
            _log.debug("Прогрев синтеза пропущен: облако на предохранителе")
            return False
        warmed = False
        try:
            path, _words = await self._synth_to_file(WARMUP_TEXT)
            remove(path)
            warmed = True
        except Exception as e:  # noqa: BLE001 — прогрев не должен ничего ломать
            _log.warning("Прогрев синтеза не удался: %s", e.__class__.__name__)
        self._warmed = warmed
        _log.info(
            "Прогрев синтеза: %.2f с (%s)",
            time.monotonic() - started,
            "готов" if warmed else "не удался",
        )
        return warmed

    async def _warm_local(self) -> bool:
        """Греет локальный компонент в фоне: первый ответ не платит 13–16 с.

        Живой случай 15.12.2026: после перезапуска Кары служба клона не была
        запущена, а прогрев лишь попробовал /warm и сдался. Служба поднялась только
        в момент первого ответа и не успела (загрузка ударений 33 с при занятом
        процессоре) — Кара ушла на встроенный голос Windows. Поэтому теперь прогрев
        САМ поднимает службу и ждёт её готовности, а потом греет модель: к первому
        голосовому ходу клон уже на месте.
        """
        if not self.local_available():
            return False
        loop = asyncio.get_running_loop()
        client = self._local_client()

        def prepare() -> bool:
            if not client.health():
                self._start_local_service()
                deadline = time.monotonic() + LOCAL_VOICE_BOOT_WAIT
                while time.monotonic() < deadline:
                    if client.health():
                        break
                    time.sleep(1.0)
                else:
                    _log.info("Служба локального голоса не поднялась за %.0f с", LOCAL_VOICE_BOOT_WAIT)
                    return False
            return bool(client.warm())

        try:
            return bool(await loop.run_in_executor(_local_pool(), prepare))
        except Exception as e:  # noqa: BLE001 — компонент необязателен
            _log.info("Прогрев локального голоса не удался (%s)", e.__class__.__name__)
            return False

    async def _synth_once(self, text: str, out: Path) -> list:
        """Одна попытка синтеза; файл каждый раз перезаписывается с нуля."""
        words = []
        communicate = self._communicate(text)
        with open(out, "wb") as f:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    f.write(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    words.append(
                        {
                            "t": round(chunk["offset"] / 1e7, 3),
                            "d": round(chunk["duration"] / 1e7, 3),
                            "w": chunk["text"],
                        }
                    )
        return words

    # --- предохранитель от приступов облака ----------------------------------

    def cloud_blocked(self) -> bool:
        """Открыт ли предохранитель: облако сейчас не трогаем."""
        return self._blocked_until > time.monotonic()

    def reset_breaker(self) -> None:
        """Сбрасывает предохранитель и счётчик отказов (проверки, ручной сброс)."""
        self._fail_times = []
        self._blocked_until = 0.0

    def _note_cloud_failure(self, error=None) -> None:
        """Считает отказ облака: два отказа в окне — предохранитель на минуту.

        Считаем только СБОИ СЛУЖБЫ. У edge-tts 7.4 два разных вида
        ``NoAudioReceived``: оборванное соединение (служба бросила нас —
        транзиентный сбой, повтор помогает) и «служба ответила без аудио» (тексту
        или голосу нечего сказать — повтор бесполезен). Из-за второго выключать
        облако на минуту для ВСЕХ фраз нельзя: это не сбой, а одна неудачная
        фраза. Пустой ответ без исключения по-прежнему считаем отказом: там
        причина неизвестна, а предохранитель — защита от лавины.
        """
        if not _is_service_outage(error):
            _log.info(
                "Облако не озвучило фразу (%s) — это не сбой службы, предохранитель не трогаю",
                error.__class__.__name__,
            )
            return
        now = time.monotonic()
        self._fail_times = [t for t in self._fail_times if now - t <= BREAKER_WINDOW]
        self._fail_times.append(now)
        if len(self._fail_times) < BREAKER_THRESHOLD or self._blocked_until > now:
            return
        self._blocked_until = now + BREAKER_HOLD
        _log.info(
            "Облачный синтез отключён на %.0f с: %d отказа за %.0f с — отвечаю "
            "встроенным голосом Windows",
            BREAKER_HOLD,
            len(self._fail_times),
            BREAKER_WINDOW,
        )

    def _note_cloud_success(self) -> None:
        """Успех облака: счётчик отказов сброшен, предохранитель закрыт."""
        was_blocked = self._blocked_until > 0.0
        self._fail_times = []
        self._blocked_until = 0.0
        if was_blocked:
            _log.info("Облачный синтез снова работает — возвращаюсь к облачному голосу")

    async def synth_cued(self, text: str, prefix: str = "kara_") -> tuple:
        """Синтезирует РЕЧЬ КАРЫ в наш временный каталог; возвращает (путь, слова).

        Это единственная публичная точка синтеза: её зовёт speak() ядра, поэтому
        весь пользовательский текст проходит один путь. Прогрев и заполняющая
        реакция пользуются внутренним воркером напрямую — их фразы не речь Кары,
        а служебные (см. warmup).
        """
        return await self._synth_to_file(text, prefix)

    async def _synth_to_file(self, text: str, prefix: str = "kara_") -> tuple:
        """Синтез в файл: повторы, запасной голос Windows, чистка при отмене.

        Транзиентный сбой повторяется. Пустой ответ сервиса (0 байт аудио, но
        без исключения) — тоже сбой: иначе наружу ушёл бы пустой mp3, который
        потом не проигрывается (LibsndfileError). Пустой текст отсекаем сразу,
        чтобы не ходить в сеть и не создавать временный файл.

        ``prefix`` позволяет пометить файл по назначению (например, заполняющая
        реакция) — по имени в каталоге сразу видно, что это.
        """
        if not text or not text.strip():
            raise ValueError("нечего синтезировать: пустой текст")
        # Кэш: одинаковую короткую фразу не синтезируем дважды. Из кэша файл
        # КОПИРУЕМ — speak() удаляет полученный mp3 после проигрывания, и кэш
        # нельзя отдавать ему «в руки».
        cached = self._cache_lookup(text)
        if cached is not None:
            cached_path, cached_words = cached
            try:
                out = paths.temp_file(prefix=prefix, suffix=".mp3")
                shutil.copyfile(str(cached_path), str(out))
                _log.info("Синтез из кэша: %d символов", len(text))
                return str(out), cached_words
            except Exception as e:  # noqa: BLE001 — не вышло, синтезируем как обычно
                _log.debug("Кэш не отдался: %s", e.__class__.__name__)
        out = paths.temp_file(prefix=prefix, suffix=".mp3")
        try:
            if not self.cloud_allowed():
                # Облако не трогаем: предохранитель открыт или голос выключен
                # настройкой — сразу следующая ступень, без тишины.
                _log.debug("Облако пропущено (режим голоса %s)", self.local_voice)
                raise _CloudSkipped("облачный синтез пропущен")
            last = None
            for attempt in range(1, ATTEMPTS + 1):
                if not self.cloud_allowed():
                    # Предохранитель открылся на предыдущем отказе: не тратим
                    # ещё ~3 с тишины на заведомо мёртвый сервис.
                    break
                try:
                    words = await self._synth_once(text, out)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    last = e
                    self._note_cloud_failure(e)
                else:
                    if out.stat().st_size > 0:
                        self._note_cloud_success()
                        if self.used_fallback:
                            # Облако вернулось — возвращаемся к основному голосу,
                            # чтобы Кара не осталась «на запасном» до перезапуска.
                            _log.info("Облачный голос снова работает — возвращаюсь к нему")
                            self.used_fallback = False
                        try:
                            self._cache_store(text, out.read_bytes(), words)
                        except Exception:  # noqa: BLE001 — кэш не важнее ответа
                            pass
                        return str(out), words
                    last = RuntimeError("сервис вернул ответ без аудио")
                    self._note_cloud_failure()
                _log.warning(
                    "Синтез не удался (попытка %d/%d): %s", attempt, ATTEMPTS, last
                )
                if attempt < ATTEMPTS and self.cloud_allowed():
                    await asyncio.sleep(RETRY_PAUSE)
            if last is None:
                raise _CloudSkipped("облачный синтез пропущен")
            raise last
        except asyncio.CancelledError:
            remove(out)
            raise
        except BaseException as e:  # noqa: BLE001 — облако не отдало аудио
            # Вторая ступень: локальный клон Светланы (если включён и доступен).
            local = await self._try_local(text)
            if local is not None:
                remove(out)
                return local
            # Третья ступень: встроенный голос Windows. Без него Кара молчит
            # ровно тогда, когда сервис недоступен, — а это самое обидное.
            wav = paths.temp_file(prefix="kara_sapi_", suffix=".wav")
            loop = asyncio.get_running_loop()
            ok = False
            if sapi_available():
                try:
                    ok = await loop.run_in_executor(None, sapi_wav, text, wav)
                except Exception as se:  # noqa: BLE001
                    _log.warning("Запасная озвучка не сработала: %s", se.__class__.__name__)
            if ok:
                if isinstance(e, _CloudSkipped):
                    # Штатное поведение предохранителя: не пугаем владельца WARNING.
                    _log.info("Говорю встроенным голосом Windows: облако пропущено")
                else:
                    _log.warning(
                        "Облачный голос недоступен (%s) — говорю встроенным голосом Windows",
                        e,
                    )
                self.used_fallback = True
                remove(out)
                return str(wav), []
            remove(out)
            remove(wav)
            raise

    async def _try_local(self, text: str):
        """Вторая ступень: локальный клон. None — не вышло, идём к встроенному.

        Компонент необязателен и может быть мёртв: сначала короткая проба
        живости (мёртвая служба не должна задерживать ход), потом сам синтез.
        """
        if self.local_voice == "off":
            return None
        client = self._local_client()
        if not client.available():
            return None
        loop = asyncio.get_running_loop()
        try:
            health = await asyncio.wait_for(
                loop.run_in_executor(_local_pool(), client.health),
                LOCAL_VOICE_PROBE_TIMEOUT + 1.0,
            )
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001 — необязательный компонент
            _log.info("Локальный голос не отвечает — иду на встроенный голос Windows")
            return None
        if not health.get("ok", False):
            _log.info("Локальный голос нездоров — иду на встроенный голос Windows")
            return None
        try:
            # Режем на фрагменты и СКЛЕИВАЕМ звук: один запрос на весь длинный
            # ответ занимает десятки секунд и упирается в предел ожидания — так
            # Кара и скатывалась во встроенный голос (живой разбор 01.12.2026:
            # «Синтез 41,71 с» на 855 знаков, клиент рвёт связь по таймауту).
            # Первому фрагменту щедрый предел (он платит за загрузку модели
            # после простоя), остальным хватает меньшего.
            # Эмоция фразы — ДО синтеза: эталон меняется на ходу, модель не
            # перезагружается. Один раз на фразу: иначе переключение попадало бы
            # в конвейер (следующий фрагмент уже синтезируется, пока играет звук).
            self._apply_emotion_timbre(client, text)
            fragments = split_for_local_stream(text) or [str(text or "")]
            pieces = []
            rate = LOCAL_VOICE_RATE
            for index, fragment in enumerate(fragments):
                limit = (
                    LOCAL_VOICE_SAY_TIMEOUT if index == 0 else LOCAL_VOICE_SAY_TIMEOUT_WARM
                )
                piece = await self._synth_local_fragment(client, fragment, limit)
                if not piece:
                    if pieces:
                        _log.info(
                            "Локальный голос отдал %d фрагментов из %d — говорю что есть",
                            len(pieces),
                            len(fragments),
                        )
                        break
                    _log.info("Локальный голос не дал звука — иду на встроенный голос Windows")
                    return None
                pcm_piece, piece_rate = piece
                pieces.append(pcm_piece)
                rate = int(piece_rate or LOCAL_VOICE_RATE)
            result = (
                (numpy.concatenate(pieces), rate) if len(pieces) > 1 else (pieces[0], rate)
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — необязательный компонент
            _log.info(
                "Локальный голос не дал звука (%s) — иду на встроенный голос Windows",
                e.__class__.__name__,
            )
            return None
        if not result:
            _log.info("Локальный голос не дал звука — иду на встроенный голос Windows")
            return None
        pcm, rate = result
        rate = int(rate or LOCAL_VOICE_RATE)
        out = paths.temp_file(prefix="kara_local_", suffix=".wav")
        try:
            import soundfile as sf  # noqa: PLC0415 — уже в поставке, тяжёлый импорт

            sf.write(str(out), pcm, rate, subtype="FLOAT")
        except Exception as e:  # noqa: BLE001 — не записалось, значит дальше
            _log.info(
                "Локальный звук не записался (%s) — иду на встроенный голос",
                e.__class__.__name__,
            )
            remove(out)
            return None
        _log.info(
            "Говорю локальным голосом (клон Светланы): %.1f с звука, %d Гц",
            len(pcm) / float(rate or 1),
            rate,
        )
        return str(out), []

    async def _stream_once(self, text: str):
        """Один проход потока edge-tts: отдаёт (PCM mono, частота) и копит слова.

        Тот же голос и та же интонация, что у файлового пути: это тот же поток
        сервиса, просто мы не ждём конца файла. Пустой чанк аудио (у edge-tts
        бывает) пропускаем; если аудио не пришло вовсе — это ошибка, наверх.

        Заодно складывает байты mp3 в кэш: короткая фраза второй раз возьмётся
        оттуда, без сети.
        """
        self.last_stream_words = []
        codec = _mp3_decoder()
        communicate = self._communicate(text, retries=STREAM_RETRIES)
        raw = bytearray()
        got_audio = False
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                data = chunk["data"]
                if not data:
                    continue
                raw += data
                for packet in codec.parse(data):
                    for frame in codec.decode(packet):
                        pcm = _frame_to_pcm(frame)
                        if pcm.size:
                            got_audio = True
                            yield pcm, int(frame.sample_rate)
            elif chunk["type"] == "WordBoundary":
                self.last_stream_words.append(
                    {
                        "t": round(chunk["offset"] / 1e7, 3),
                        "d": round(chunk["duration"] / 1e7, 3),
                        "w": chunk["text"],
                    }
                )
        if not got_audio:
            raise RuntimeError("сервис вернул поток без аудио")
        self._cache_store(text, bytes(raw), list(self.last_stream_words))

    async def synth_stream(self, text: str):
        """Отдаёт речь КУСКАМИ по мере прихода: (PCM mono float32, частота).

        Зачем: файловый путь ждёт весь mp3 и только потом начинает говорить —
        отсюда секунды тишины. Здесь первый кусок играется сразу.

        Порядок: кэш короткой фразы → поток текущей ступени (облако; если облако
        не используем — локальный клон по фрагментам) → файловый путь (его решает
        speak()). Сбои не выходят наружу исключением: генератор просто
        заканчивается. Если часть уже сыграна и поток оборвался, вызывающий
        дополнит остаток из файла (`last_stream_broken` и
        `last_stream_remainder`).
        """
        if not text or not text.strip():
            raise ValueError("нечего синтезировать: пустой текст")
        self.last_stream_broken = False
        self.last_stream_remainder = ""
        # Кэш: короткая фраза уже синтезировалась — отдаём её без сети.
        cached = self._cache_lookup(text)
        if cached is not None:
            cached_path, cached_words = cached
            self.last_stream_words = list(cached_words)
            try:
                for pcm, rate in _decode_mp3_file(cached_path):
                    yield pcm, rate
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — битый кэш не повод молчать
                _log.debug("Кэш не прочитался: %s", e.__class__.__name__)
                self.last_stream_words = []
        if not self.cloud_allowed():
            # Облако не трогаем (предохранитель или режим «always»): отдаём звук
            # локальным клоном ПО ФРАГМЕНТАМ — первый играется, пока остальные
            # синтезируются (медленный движок перестаёт быть тишиной).
            _log.debug("Поток облака пропущен: голос %s", self.local_voice)
            async for chunk in self._local_stream(text):
                yield chunk
            return
        # РОВНО ОДНА попытка потока, без повторов. Обоснование: после неудачи
        # файловый путь (core/tts.py::_synth_to_file) даёт ТОТ ЖЕ голос за
        # ~1,3 с, а вторая потоковая попытка стоила бы ещё до 6 с. Прежние три
        # попытки с штатным receive_timeout=60 с и давали хвосты 20–57 с
        # (живая сессия 20.11.2026: медиана синтеза 9,2 с, максимум 57,9 с).
        produced = False
        yielded = 0.0
        agen = self._stream_once(text)
        try:
            async for pcm, rate in agen:
                produced = True
                yielded += len(pcm) / float(rate or 1)
                yield pcm, rate
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — облако шумит: идём локальным клоном
            self._note_cloud_failure(e)
            if produced:
                # Часть уже звучит: остаток отдаём клоном ПО ФРАГМЕНТАМ. Раньше
                # остаток уходил в файловый путь, а там один запрос на весь
                # длинный текст: 41,7 с синтеза на 855 знаков при пределе 60 с —
                # и Кара скатывалась во встроенный голос (разбор 01.12.2026,
                # пять таких случаев за сутки).
                remainder = self._spoken_remainder(text, yielded)
                if remainder.strip():
                    self.last_stream_remainder = remainder
                    self.last_stream_broken = False
                    _log.info(
                        "Поток оборвался (%s) — остаток %d знаков локальным клоном по фрагментам",
                        e.__class__.__name__,
                        len(remainder),
                    )
                    async for chunk in self._local_stream(remainder):
                        yield chunk
                else:
                    # Границы прозвучавшего не знаем — пусть добирает файловый
                    # путь: он повторит текст, но уже сыгранное пропустит.
                    self.last_stream_broken = True
                    _log.info(
                        "Поток синтеза оборвался (%s) — дополню остаток",
                        e.__class__.__name__,
                    )
            else:
                # Ничего не сыграно: отдаём ВЕСЬ текст локальным клоном ПО
                # ФРАГМЕНТАМ. Раньше остаток уходил в файловый путь, а там клон
                # синтезирует текст целиком: 85,3 с звука за 81,6 с (живой замер
                # 30.11.2026) — отсюда «молчит полторы минуты». Фрагментами
                # первый кусок зазвучит через секунды, и голос тот же.
                _log.info(
                    "Поток синтеза не удался (%s) — говорю локальным клоном по фрагментам",
                    e.__class__.__name__,
                )
                async for chunk in self._local_stream(text):
                    yield chunk
        else:
            if produced:
                self._note_cloud_success()
        finally:
            try:
                await agen.aclose()
            except Exception:  # noqa: BLE001 — закрытие не важнее ответа
                pass
        return

    def _spoken_remainder(self, text: str, yielded_seconds: float) -> str:
        """Что из текста ещё НЕ прозвучало — по меткам слов от службы.

        Метки (offset/duration) приходят от edge-tts вместе со звуком, поэтому
        границу видно точно: идём по словам ВПЕРЁД и режем текст сразу после
        последнего прозвучавшего.

        Почему вперёд, а не поиском последнего вхождения: слова в ответе
        повторяются («Привет, это Кара. Привет ещё раз…»), и поиск последнего
        вхождения обрезал бы остаток слишком далеко — Кара теряла бы середину
        ответа (живой разбор 03.12.2026: остаток «снова.» вместо целой фразы).
        Ошибиться в сторону повтора безопаснее, чем потерять текст.

        Пустая строка значит «границу определить не удалось» — тогда вызывающий
        добирает остаток файловым путём, как раньше.
        """
        words = list(self.last_stream_words or [])
        if not words:
            return ""
        # Небольшой запас: последнее слово могло прозвучать не полностью.
        safe = max(0.0, float(yielded_seconds) - 0.15)
        cursor = 0
        spoken_end = 0
        for word in words:
            if float(word.get("t") or 0.0) > safe:
                break
            token = str(word.get("w") or "").strip()
            if not token:
                continue
            found = text.find(token, cursor)
            if found < 0:
                # Служба нормализовала слово (цифры словами, знаки) — пропускаем
                # его, но НЕ двигаем курсор: лишний повтор лучше пропуска.
                continue
            cursor = found + len(token)
            spoken_end = cursor
        if not spoken_end:
            return ""
        # Режем сразу после слова, поэтому впереди остаются знак конца фразы и
        # пробел («. Привет ещё раз…») — для синтеза это мусор, убираем.
        return text[spoken_end:].lstrip(" \t\r\n.,;:!?")

    # --- локальный поток по фрагментам --------------------------------------

    async def _synth_local_fragment(self, client, fragment: str, timeout: float = None):
        """Один фрагмент через локальный компонент: (pcm, rate) или None.

        Долгое ожидание объясняем в журнале: после простоя клон грузит модель до
        30 с, и без такой строки в логе виден только таймаут, а причина — нет.
        """
        limit = float(timeout or LOCAL_VOICE_SAY_TIMEOUT)
        loop = asyncio.get_running_loop()
        # Свой пул, а не общий: см. комментарий у LOCAL_VOICE_POOL_WORKERS —
        # «зависший» синтез иначе вычерпывал потоки у STT и воспроизведения.
        future = loop.run_in_executor(_local_pool(), client.say_pcm, fragment)

        async def _explain_wait() -> None:
            await asyncio.sleep(LOCAL_VOICE_SLOW_WARN)
            if not future.done():
                _log.info(
                    "Клон загружает модель — жду (после простоя это до 30 с), ответ не потерян"
                )

        watcher = asyncio.ensure_future(_explain_wait())
        try:
            return await asyncio.wait_for(future, limit)
        except asyncio.TimeoutError:
            # Поток пула отменить нельзя, поэтому обрываем сам запрос: иначе он
            # занимает поток до конца ответа службы (до 60 с), а служба
            # досинтезирует звук, который уже никому не нужен. Говорим об этом
            # честно — WARNING, а не тихая деградация.
            aborted = _abort_local(client)
            _log.warning(
                "Локальный синтез не ответил за %.0f с (модель так и не загрузилась?) — "
                "иду следующей ступенью%s",
                limit,
                ", запрос к службе оборван" if aborted else "",
            )
            raise
        finally:
            watcher.cancel()

    async def _local_stream(self, text: str):
        """Поток локального клона: синтез по фрагментам, звук — сразу.

        Пока играет фрагмент N, синтез N+1 уже идёт: следующий фрагмент ставим в
        работу ДО того, как отдадим звук текущего. Служба сериализует синтез
        замком, но первый фрагмент зазвучит, не дожидаясь остальных, — именно
        это убирает тишину в начале ответа.

        Порядок строгий (ждём ровно свой фрагмент), проигрыватель один — его
        ведёт вызывающий. Сбой на фрагменте не бросает исключение: остаток
        кладём в `last_stream_remainder`, и speak() доберёт его файловым путём
        (облако или встроенный голос).
        """
        self.last_stream_words = []
        self._local_word_offset = 0.0
        fragments = split_for_local_stream(text)
        if not fragments:
            return
        if not self.local_available():
            self.last_stream_remainder = str(text or "")
            return
        client = self._local_client()
        pending = None
        try:
            # Тембр под эмоцию фразы: в потоке это блокирующий запрос к службе,
            # поэтому уводим его в пул — цикл событий ждать не должен.
            await asyncio.get_running_loop().run_in_executor(
                _local_pool(), self._apply_emotion_timbre, client, text
            )
            for index, fragment in enumerate(fragments):
                # Первый фрагмент может платить за загрузку модели после простоя —
                # ему щедрый предел; остальным хватает меньшего (модель уже в памяти).
                limit = (
                    LOCAL_VOICE_SAY_TIMEOUT if index == 0 else LOCAL_VOICE_SAY_TIMEOUT_WARM
                )
                if pending is None:
                    pending = asyncio.ensure_future(
                        self._synth_local_fragment(client, fragment, limit)
                    )
                try:
                    result = await pending
                except asyncio.CancelledError:
                    pending.cancel()
                    raise
                except Exception as e:  # noqa: BLE001 — компонент необязателен
                    self.last_stream_remainder = " ".join(fragments[index:])
                    self.last_stream_broken = bool(index)
                    _log.info(
                        "Локальный синтез сорвался на фрагменте %d/%d (%s) — остаток "
                        "доберу следующей ступенью",
                        index + 1,
                        len(fragments),
                        e.__class__.__name__,
                    )
                    return
                # Следующий фрагмент — в работу заранее: он поедет, пока играет этот.
                if index + 1 < len(fragments):
                    pending = asyncio.ensure_future(
                        self._synth_local_fragment(
                            client, fragments[index + 1], LOCAL_VOICE_SAY_TIMEOUT_WARM
                        )
                    )
                else:
                    pending = None
                if not result:
                    self.last_stream_remainder = " ".join(fragments[index:])
                    _log.info(
                        "Локальный синтез вернул пустой фрагмент — остаток следующей ступенью"
                    )
                    return
                pcm, rate = result
                if pcm is None or len(pcm) == 0:
                    self.last_stream_remainder = " ".join(fragments[index:])
                    _log.info("Локальный синтез вернул пустой звук — остаток следующей ступенью")
                    return
                # Метки слов: локальный движок их не отдаёт, поэтому даём окну
                # приблизительные (см. approximate_word_marks) — иначе губы двигались
                # бы случайной «болтовнёй». Смещения копим от НАЧАЛА ОТВЕТА: окно
                # дописывает порции через append и точку отсчёта не сбрасывает.
                #
                # Берём текст, который РЕАЛЬНО прозвучал (служба возвращает его в
                # заголовке): она разворачивает «1 250» в «тысяча двести пятьдесят»,
                # и по исходному тексту метки расходились — на числительных это
                # особенно заметно (живая жалоба 03.12.2026: «липсинк сбивается»).
                seconds = len(pcm) / float(rate or LOCAL_VOICE_RATE)
                mark_text = getattr(client, "last_spoken_text", "") or fragment
                # Метки — по РЕЧИ, а не по всему куску: клон добавляет по краям
                # тишину (~0,26 с спереди и ~1,0 с сзади), и по ней первое слово
                # двигало губами до звука, а последнее тянулось в тишину.
                speech_start, speech_end = speech_span(pcm, rate or LOCAL_VOICE_RATE)
                self.last_stream_words.extend(
                    approximate_word_marks(
                        mark_text,
                        max(0.05, speech_end - speech_start),
                        self._local_word_offset + speech_start,
                    )
                )
                self._local_word_offset += seconds
                yield pcm, rate
        finally:
            # Выход по ошибке, пустому фрагменту или из-за barge-in (потребитель
            # бросил генератор): заранее запущенный следующий синтез больше не
            # нужен. Отменяем задачу и обрываем запрос — иначе служба досинтезирует
            # выброшенный звук (до 45 с на GPU), а поток пула занят (находка
            # аудита task-124).
            if pending is not None and not pending.done():
                _discard_task(pending)
                _abort_local(client)
            else:
                _discard_task(pending)
