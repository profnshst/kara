import numpy

from faster_whisper import WhisperModel

from . import log

_log = log.get("kara.stt")

_WARMUP = numpy.zeros(16000, dtype="float32")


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
                _log.info("STT готов: %s/%s", dev, comp)
                break
            except Exception as e:
                _log.warning("STT %s/%s не работает (%s); пробую запасной вариант", dev, comp, e)
        if self._model is None:
            raise RuntimeError("STT не инициализирован")

    def transcribe(self, path: str) -> str:
        segments, _info = self._model.transcribe(path, language="ru", vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()
