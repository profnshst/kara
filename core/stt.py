import inspect
import re
import threading
import time

import subprocess

import numpy

#: faster-whisper импортируется ЛЕНИВО (см. Stt.__init__): ctranslate2 и av
#: тянут ~0,2 с на старте, а модель нужна только к первой фразе.

from . import log

_log = log.get("kara.stt")

_WARMUP = numpy.zeros(16000, dtype="float32")

#: Имя ассистента — «горячее слово» для декодера: faster-whisper подмешивает его
#: в подсказку, и «Кара» перестаёт распознаваться как «Кари», «Карэ» и подобное.
def normalize_language(value) -> str:
    """Язык распознавания: «en» → en, всё остальное → ru."""
    return "en" if str(value or "").strip().lower() == "en" else "ru"


HOTWORDS = "Кара"
#: Английский режим: имя для горячих слов и подсказка декодеру.
HOTWORDS_EN = "Kara"
NAME_PROMPT_EN = "Kara — voice assistant."

#: Короткая естественная фраза с именем — второй, более мягкий намёк модели.
#: Держим её короткой: длинная подсказка иногда «протекает» в текст распознавания.
NAME_PROMPT = "Кара — голосовой ассистент."

# --- правка ослышек имени ----------------------------------------------------
#: Явные искажения: таких слов в русском нет, поэтому правим где угодно.
NAME_TYPOS_ALWAYS = r"кари|карэ|карра|каррэ|кэрэ|кэра|караа|kara"
#: «Кара» — ещё и обычное слово («кара» = наказание), поэтому его правим ТОЛЬКО
#: как обращение: в начале реплики или в запятых-выделении. Иначе «это кара за
#: грехи» превращалось бы в «это Кара за грехи» (находка аудита task-124).
NAME_TYPOS_ADDRESS = r"кара"
_ALWAYS_RE = re.compile(r"\b(?:" + NAME_TYPOS_ALWAYS + r")\b", re.IGNORECASE)
_ADDRESS_RE = re.compile(r"\b(?:" + NAME_TYPOS_ADDRESS + r")\b", re.IGNORECASE)

#: Сколько разумно ждать распознавание одной реплики. Дольше — это уже не «долго»,
#: а сбой: процессор занят чужим или модель деградировала. Владелец должен
#: услышать «не расслышала», а не тишину (находка аудита task-124).
TRANSCRIBE_TIMEOUT = 25.0
#: С какого момента писать в журнал «всё ещё распознаю» — чтобы долгое ожидание
#: было видно, а не выглядело зависанием.
TRANSCRIBE_SLOW_WARN = 8.0

#: Умеет ли установленная версия faster-whisper подсказывать горячие слова.
#: Считается при ПЕРВОМ обращении: сама библиотека теперь импортируется лениво
#: (ctranslate2 и av — это ~0,2 с и десятки модулей на старте ядра), а проверка
#: нужна только к первой фразе. Значение остаётся атрибутом модуля, поэтому
#: подмена в тестах работает как раньше.
_SUPPORTS_HOTWORDS = None


def supports_hotwords() -> bool:
    """Кэшированная проверка параметра hotwords в faster-whisper."""
    global _SUPPORTS_HOTWORDS
    if _SUPPORTS_HOTWORDS is None:
        from faster_whisper import WhisperModel

        _SUPPORTS_HOTWORDS = (
            "hotwords" in inspect.signature(WhisperModel.transcribe).parameters
        )
    return bool(_SUPPORTS_HOTWORDS)


class TranscriptionTimeout(TimeoutError):
    """Распознавание не уложилось в отведённый предел.

    Наследник встроенного TimeoutError (в Python 3.11+ это же и
    ``asyncio.TimeoutError``), поэтому вызывающий может ловить любой из них.
    """


def _name_case(match: "re.Match") -> str:
    """«КАРИ» → «КАРА», «Кари» → «Кара»: регистр исходного слова сохраняем."""
    return "КАРА" if match.group(0).isupper() else "Кара"


def _is_address(text: str, match: "re.Match") -> bool:
    """Похоже ли «кара» на обращение к ассистенту, а не на слово «наказание»."""
    prefix = text[: match.start()].rstrip()
    suffix = text[match.end() :].lstrip()
    if not prefix or prefix[-1] in ".!?…":
        # Начало реплики или предложения: «Кара, включи музыку», «кара включи».
        return True
    if match.group(0)[:1].isupper() and (prefix.endswith(",") or suffix.startswith(",")):
        # Выделение запятыми: «Слушай, Кара, который час».
        return True
    return False


def fix_name(text: str) -> str:
    """Приводит ослышки имени к «Кара», сохраняя только регистр «капсом».

    Модель всё равно иногда ошибается (акцент, шум, быстрая речь), поэтому
    подсказки декодеру дополняются детерминированной правкой: «Кари, послушай»
    → «Кара, послушай». Имя собственное пишем с большой буквы (в том числе если
    распозналось строчными). Падежи («Каре», «Кару», «Кары», «Карой») не трогаем —
    это нормальные формы имени, и модель языка понимает их правильно.
    """
    if not text:
        return text
    original = text
    text = _ADDRESS_RE.sub(
        lambda match: _name_case(match) if _is_address(original, match) else match.group(0),
        original,
    )
    return _ALWAYS_RE.sub(_name_case, text)



def _gpu_memory_gb() -> float:
    """Объём видеопамяти NVIDIA в ГБ; 0.0 — карты нет или nvidia-smi молчит."""
    try:
        done = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0
    if done.returncode != 0:
        return 0.0
    text = (done.stdout or b"").decode("utf-8", "replace").strip().splitlines()
    try:
        return float(text[0].strip()) / 1024.0
    except (IndexError, ValueError):
        return 0.0


def _has_cuda_libs() -> bool:
    """Есть ли у CTranslate2 библиотеки CUDA (cuBLAS и cuDNN).

    Torch со своей CUDA здесь НЕ помогает: распознавание идёт через CTranslate2, и
    ему нужны именно эти библиотеки. Их отсутствие — самая частая причина, по
    которой «карта есть, а считает процессор».
    """
    import importlib.util

    for name in ("nvidia.cublas", "nvidia.cudnn"):
        try:
            if importlib.util.find_spec(name) is None:
                return False
        except (ImportError, ModuleNotFoundError, ValueError):
            #: Нет даже родительского пакета `nvidia` — значит библиотек нет.
            #: ВАЖНО: find_spec в этом случае БРОСАЕТ исключение, а не возвращает
            #: None (поймано живьём 10.12.2026) — без этой ловушки проверка
            #: уронила бы запуск распознавания целиком.
            return False
    return True


def _cuda_ready() -> bool:
    """Готов ли GPU-путь распознавания: есть карта И библиотеки CUDA."""
    return _gpu_memory_gb() > 0 and _has_cuda_libs()


def resolve(settings=None) -> tuple:
    """Что использовать для распознавания: (модель, устройство, точность).

    Пусто/auto — подбираем ПО КОМПЬЮТЕРУ. Владелец 09.12.2026: «Кара может
    оказаться и на слабом компьютере» — поэтому настройка, а не зашитое значение:
    без видеокарты остаётся small на процессоре, с картой берётся крупная модель.

    Точность на видеокарте — int8_float32: у Pascal (GTX 10xx) fp16 медленный,
    и «int8_float16» там только вредит.
    """
    values = settings or {}
    device = str(values.get("stt_device") or "auto").strip().lower()
    model = str(values.get("stt_model") or "").strip().lower()
    compute = str(values.get("stt_compute") or "auto").strip().lower()
    if device not in ("cpu", "cuda"):
        device = "auto"
    memory = _gpu_memory_gb()
    ready = _cuda_ready()
    if device == "auto":
        device = "cuda" if ready else "cpu"
    if device == "cuda" and not ready:
        #: Просили видеокарту, но GPU-путь не готов (нет карты или нет библиотек
        #: CUDA для CTranslate2): считаем на процессоре — и тогда берём модель
        #: поменьше, иначе распознавание становится в разы медленнее и не
        #: укладывается в предел («не расслышала», живой случай 10.12.2026).
        _log.warning(
            "Распознавание: видеокарта недоступна для CTranslate2 "
            "(карта %.1f ГБ, библиотеки CUDA: %s) — считаю на процессоре",
            memory, "есть" if _has_cuda_libs() else "нет",
        )
        device = "cpu"
        if not model:
            model = "small"
    if not model:
        if device == "cuda":
            model = "large-v3" if memory >= 6 else "medium"
        else:
            model = "small"
    if compute not in ("int8", "int8_float16", "int8_float32", "float32"):
        compute = "int8_float32" if device == "cuda" else "int8"
    return model, device, compute

class Stt:
    #: Предел ожидания распознавания: экземпляр может переопределить.
    timeout = TRANSCRIBE_TIMEOUT

    def __init__(self, model_size: str, device: str, compute: str, language: str = "ru"):
        #: Язык распознавания: ru (по умолчанию) или en — выбирается в настройках.
        self.language = normalize_language(language)
        # faster-whisper (и ctranslate2 с av) импортируются ЛЕНИВО: это ~0,2 с и
        # десятки модулей на старте ядра, а модель нужна только к первой фразе.
        from faster_whisper import WhisperModel

        candidates = [(device, compute)]
        if (device, compute) != ("cpu", "int8"):
            candidates.append(("cpu", "int8"))
        self._model = None
        self.device = device
        for dev, comp in candidates:
            try:
                model = WhisperModel(model_size, device=dev, compute_type=comp)
                # faster-whisper отдаёт ленивый генератор: без итерации модель
                # не проверяется вообще, и сбой вылезает только на первой фразе
                # пользователя — уже без запасного варианта. Поэтому прогреваем
                # по-настоящему, до конца.
                segments, _info = model.transcribe(_WARMUP, language=getattr(self, "language", "ru"))
                for _segment in segments:
                    pass
                self._model = model
                self.device = dev
                # Одна строка при старте: сразу видно, где считаем (решение
                # владельца 16.11.2026 — распознавание остаётся на процессоре).
                _log.info("Распознавание: %s/%s", dev, comp)
                break
            except Exception as e:
                if dev != "cpu":
                    #: Откатываемся на процессор — и берём модель поменьше: с крупной
                    #: распознавание не укладывается в предел и Кара «не расслышит».
                    if model_size in ("medium", "large-v2", "large-v3"):
                        _log.warning(
                            "Распознавание: %s на процессоре слишком медленная — беру small",
                            model_size,
                        )
                        model_size = "small"
                    # GPU-путь недоступен — это норма, а не поломка: на машине без
                    # тензорных ядер (GTX 1070 Ti, Pascal) он и не заработает.
                    # Раньше здесь был WARNING, и журнал выглядел как сбой.
                    _log.info(
                        "Видеокарта недоступна (%s/%s: %s) — работаю на процессоре",
                        dev,
                        comp,
                        e,
                    )
                else:
                    _log.warning("STT %s/%s не работает (%s)", dev, comp, e)
        if self._model is None:
            raise RuntimeError("STT не инициализирован")

    def transcribe(self, path: str) -> str:
        """Распознаёт запись, ожидая не дольше ``timeout`` секунд.

        Дольше ждать нельзя: faster-whisper отдаёт ленивый генератор, поэтому
        «зависнуть» может и обход сегментов, а поток Python отменить невозможно.
        Поэтому считаем в отдельном потоке-демоне, а ждём ограниченное время:
        голосовой ход всегда заканчивается (вызывающий скажет «не расслышала»),
        даже если модель застряла (находка аудита task-124).
        """
        limit = float(getattr(self, "timeout", TRANSCRIBE_TIMEOUT) or TRANSCRIBE_TIMEOUT)
        outcome = {}

        def work() -> None:
            try:
                outcome["text"] = self._transcribe_now(path)
            except BaseException as error:  # noqa: BLE001 — вернём ошибку вызывающему
                outcome["error"] = error

        worker = threading.Thread(target=work, name="kara-stt", daemon=True)
        worker.start()
        started = time.monotonic()
        warned = False
        while worker.is_alive():
            worker.join(timeout=0.1)
            waited = time.monotonic() - started
            if not warned and waited >= TRANSCRIBE_SLOW_WARN:
                warned = True
                _log.info("Распознавание идёт дольше %.0f с — жду до %.0f с", waited, limit)
            if waited >= limit:
                break
        if worker.is_alive():
            _log.warning("Распознавание не уложилось в %.1f с — прекращаю ждать", limit)
            raise TranscriptionTimeout("распознавание не уложилось в %.1f с" % limit)
        if "error" in outcome:
            raise outcome["error"]
        return outcome.get("text") or ""

    def _transcribe_now(self, path: str) -> str:
        """Собственно распознавание: без ограничения по времени (см. transcribe)."""
        language = getattr(self, "language", "ru")
        prompt = NAME_PROMPT_EN if language == "en" else NAME_PROMPT
        kwargs = {"language": language, "vad_filter": True, "initial_prompt": prompt}
        if supports_hotwords():
            kwargs["hotwords"] = HOTWORDS_EN if language == "en" else HOTWORDS
        segments, _info = self._model.transcribe(path, **kwargs)
        text = " ".join(s.text.strip() for s in segments).strip()
        return fix_name(text)
