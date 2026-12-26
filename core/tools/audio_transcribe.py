# -*- coding: utf-8 -*-
"""Инструмент «расшифровать запись» — GigaAM + диаризация: кто что сказал.

Владелец 26.12.2026: «подключить диаризацию с GigaAM».

Что умеет:
  * action="transcribe" (по умолчанию) — файл (wav/flac/ogg; mp3/m4a — если есть
    ffmpeg) → текст с подписями «[мм:сс] Спикер N: …»: GigaAM распознаёт русскую
    речь, pyannote+CAM++ делят её по голосам;
  * action="install" — скачать недостающие модели (~200 МБ) в данные Кары;
  * action="status" — что установлено.

Честно, если моделей нет: не падаем и не молчим, а говорим, что нужно скачать
(«установи GigaAM»). Для других людей Кара без моделей работает как раньше —
Whisper и ECAPA никуда не деваются.
"""

from .. import gigaam, log
from .registry import MODE_READ, REGISTRY, ToolError, ToolSpec, register

_log = log.get("kara.tools.audio")

_NAMES = {
    "asr": "распознавание речи (GigaAM)",
    "segmentation": "разделение голосов (pyannote)",
    "embedding": "отпечаток голоса (CAM++)",
    "vad": "поиск речи (Silero VAD)",
}


def _status_text() -> str:
    st = gigaam.status()
    if st["ready"]:
        return "GigaAM установлена: %s (%.0f МБ). Диаризация и распознавание готовы." % (
            st["models_dir"], st["installed_mb"],
        )
    miss = ", ".join(_NAMES.get(k, k) for k in st["missing"]) or "движок sherpa-onnx"
    return (
        "GigaAM не установлена: нет %s. Скажи «установи GigaAM» — скачаю модели (~200 МБ) "
        "и включу." % miss
    )


def _install() -> str:
    if gigaam.available():
        return "GigaAM уже установлена — всё на месте."
    try:
        st = gigaam.ensure_models()
    except gigaam.GigaamError as exc:
        return "Не смогла установить GigaAM: %s" % exc
    except Exception as exc:  # noqa: BLE001
        return "Не смогла установить GigaAM: %s" % type(exc).__name__
    return (
        "GigaAM установлена: %s (%.0f МБ). Теперь могу расшифровывать записи — "
        "скажи: «расшифруй файл …»." % (st["models_dir"], st["installed_mb"])
    )


def transcribe_audio_tool(args, ctx) -> str:
    """Точка входа инструмента «расшифровать запись»."""
    action = str(args.get("action") or "transcribe").strip().lower()
    if action == "status":
        return _status_text()
    if action in ("install", "setup", "download"):
        return _install()

    path = str(args.get("path") or "").strip()
    if not path:
        raise ToolError("Укажи файл для расшифровки: путь к wav, mp3, m4a, ogg или flac.")
    if not gigaam.available():
        return (
            "Модели GigaAM не установлены — расшифровать нечем. Скажи «установи GigaAM»: "
            "скачаю модели (~200 МБ, один раз) — и попробуем снова."
        )
    want = args.get("speakers")
    try:
        num = int(want) if want not in (None, "", 0, "0") else -1
    except (TypeError, ValueError):
        num = -1
    if num > 0:
        num = max(1, min(num, 20))
    try:
        res = gigaam.transcribe_diarized(path, num_speakers=num)
    except gigaam.GigaamError as exc:
        return "Не получилось расшифровать: %s" % exc
    except Exception as exc:  # noqa: BLE001 — инструмент не должен ронять ход
        _log.warning("Расшифровка не удалась: %s", type(exc).__name__)
        return "Не получилось расшифровать (%s)." % type(exc).__name__
    if not res["turns"]:
        return "В записи «%s» не нашлось речи." % res["file"]
    head = "Запись «%s»: %.0f с, спикеров — %d, реплик — %d.\n\n" % (
        res["file"], res["duration"], res["speakers"], len(res["turns"]),
    )
    return head + res["text"]


def register_audio_transcribe() -> None:
    """Регистрирует инструмент (повторный вызов безопасен)."""
    if REGISTRY.get("transcribe_audio") is not None:
        return
    register(
        ToolSpec(
            name="transcribe_audio",
            description=(
                "Расшифровать аудиофайл и разделить по голосам («кто что сказал»): "
                "wav, flac, ogg (mp3/m4a — если в системе есть ffmpeg). Движок — "
                "GigaAM (русская речь) + диаризация pyannote/CAM++. Вызывай, когда "
                "человек просит расшифровать запись, разобрать аудио, понять, кто "
                "что говорил в разговоре. action=transcribe — расшифровать (по "
                "умолчанию, нужен path); action=status — установлены ли модели; "
                "action=install — скачать модели (~200 МБ, один раз). Работает "
                "локально, звук никуда не уходит."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["transcribe", "status", "install"],
                        "description": "transcribe (по умолчанию) — расшифровать файл; "
                                       "status — что установлено; install — скачать модели",
                    },
                    "path": {
                        "type": "string",
                        "description": "Путь к аудиофайлу (wav, mp3, m4a, ogg, flac)",
                    },
                    "speakers": {
                        "type": "integer",
                        "description": "Сколько спикеров в записи, если известно "
                                       "(иначе определяется само)",
                    },
                },
                "required": [],
            },
            handler=transcribe_audio_tool,
            mode=MODE_READ,
            timeout=900.0,
            max_output=20000,
            category="system",
            examples=("расшифруй запись C:\\Users\\…\\встреча.m4a и скажи, кто что говорил",),
        )
    )
