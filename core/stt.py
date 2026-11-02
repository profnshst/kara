import numpy

from faster_whisper import WhisperModel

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
                model.transcribe(_WARMUP, language="ru")
                self._model = model
                self.device = dev
                print(f"STT готов: {dev}/{comp}")
                break
            except Exception as e:
                print(f"STT {dev}/{comp} не работает ({e}); пробую запасной вариант")
        if self._model is None:
            raise RuntimeError("STT не инициализирован")

    def transcribe(self, path: str) -> str:
        segments, _info = self._model.transcribe(path, language="ru", vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()
