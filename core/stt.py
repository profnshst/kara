import inspect
import re

import numpy

from faster_whisper import WhisperModel

from . import log

_log = log.get("kara.stt")

_WARMUP = numpy.zeros(16000, dtype="float32")

#: Имя ассистента — «горячее слово» для декодера: faster-whisper подмешивает его
#: в подсказку, и «Кара» перестаёт распознаваться как «Кари», «Карэ» и подобное.
HOTWORDS = "Кара"

#: Короткая естественная фраза с именем — второй, более мягкий намёк модели.
#: Держим её короткой: длинная подсказка иногда «протекает» в текст распознавания.
NAME_PROMPT = "Кара — голосовой ассистент."

#: Частые ослышки имени. Заменяем только то, что не является падежом «Кары»:
#: «Каре», «Кару», «Кары», «Карой» — нормальные формы, их не трогаем.
NAME_TYPOS = r"кари|карэ|карра|каррэ|кэрэ|кэра|караа|кара|kara"
_NAME_RE = re.compile(r"\b(?:" + NAME_TYPOS + r")\b", re.IGNORECASE)

#: Умеет ли установленная версия faster-whisper подсказывать горячие слова.
_SUPPORTS_HOTWORDS = "hotwords" in inspect.signature(WhisperModel.transcribe).parameters


def fix_name(text: str) -> str:
    """Приводит ослышки имени к «Кара», сохраняя только регистр «капсом».

    Модель всё равно иногда ошибается (акцент, шум, быстрая речь), поэтому
    подсказки декодеру дополняются детерминированной правкой: «Кари, послушай»
    → «Кара, послушай». Имя собственное пишем с большой буквы (в том числе если
    распозналось строчными). Падежи («Каре», «Кару», «Кары») не трогаем — это
    нормальные формы имени, и модель языка понимает их правильно.
    """
    if not text:
        return text

    def replace(match: "re.Match") -> str:
        return "КАРА" if match.group(0).isupper() else "Кара"

    return _NAME_RE.sub(replace, text)


class Stt:
    def __init__(self, model_size: str, device: str, compute: str):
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
                segments, _info = model.transcribe(_WARMUP, language="ru")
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
        kwargs = {"language": "ru", "vad_filter": True, "initial_prompt": NAME_PROMPT}
        if _SUPPORTS_HOTWORDS:
            kwargs["hotwords"] = HOTWORDS
        segments, _info = self._model.transcribe(path, **kwargs)
        text = " ".join(s.text.strip() for s in segments).strip()
        return fix_name(text)
