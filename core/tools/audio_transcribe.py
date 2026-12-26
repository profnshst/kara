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

#: Ядро Кары (main.Kara) — из него берём голосовые профили: кто из спикеров кто.
_CORE = None


def set_core(core) -> None:
    """Отдать инструменту ядро (голосовые профили, настройки)."""
    global _CORE
    _CORE = core


def _speaker_labels(turns, path):
    """Кто из спикеров — кто: сверяем голос каждого кластера с профилями Кары.

    Тот же VoiceId, что и в живом диалоге (ECAPA + пороги из настроек): verdict
    "owner" → имя; "unsure" → «Имя (неуверенно)»; иначе остаётся «Спикер N».
    Нет ядра / профилей / voice_id выключен → анонимно, как раньше. Никогда не
    роняет ход. Возвращает ({speaker: подпись}, [детали по спикерам]).
    """
    core = _CORE
    if core is None:
        return {}, []
    try:
        settings = getattr(core, "settings", None) or {}
        if not bool(settings.get("voice_id_enabled", True)):
            return {}, []
        instance = core.voice_id_instance()
        if not instance.profiles():
            return {}, []
    except Exception as exc:  # noqa: BLE001 — без профилей просто анонимно
        _log.debug("Имена спикеров: профили недоступны (%s)", type(exc).__name__)
        return {}, []
    try:
        samples, _sec = gigaam.read_audio(path)
        clusters = gigaam.cluster_samples(samples, turns)
    except Exception as exc:  # noqa: BLE001
        _log.debug("Имена спикеров: звук не разобрать (%s)", type(exc).__name__)
        return {}, []
    labels = {}
    details = []
    for sp, audio in sorted(clusters.items()):
        secs = len(audio) / float(gigaam.SAMPLE_RATE)
        item = {"speaker": int(sp), "seconds": round(secs, 1),
                "verdict": "", "name": "", "score": 0.0}
        if secs >= 1.0:
            try:
                m = instance.identify(audio, gigaam.SAMPLE_RATE)
                item.update(verdict=str(m.verdict), name=str(m.name or ""),
                            score=float(m.score or 0.0))
                if m.verdict == "owner" and m.name:
                    labels[int(sp)] = str(m.name)
                elif m.verdict == "unsure" and m.name:
                    labels[int(sp)] = "%s (неуверенно)" % m.name
            except Exception as exc:  # noqa: BLE001
                _log.debug("Имена спикеров: identify не удался (%s)", type(exc).__name__)
        details.append(item)
    return labels, details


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
    labels, details = _speaker_labels(res["turns"], path)
    text = gigaam.format_diarized(res["turns"], labels) if labels else res["text"]
    head = "Запись «%s»: %.0f с, спикеров — %d, реплик — %d.\n" % (
        res["file"], res["duration"], res["speakers"], len(res["turns"]),
    )
    named = {}
    for d in details:
        nm = d.get("name") if d.get("verdict") in ("owner", "unsure") else ""
        if not nm:
            continue
        best = named.get(nm)
        if best is None or d["score"] > best["score"]:
            named[nm] = d
    if named:
        bits = []
        for d in named.values():
            mark = "" if d["verdict"] == "owner" else " — неуверенно"
            bits.append("%s (сходство %.2f%s)" % (d["name"], d["score"], mark))
        head += "Узнаны по сохранённым профилям: " + "; ".join(bits) + ".\n"
    return head + "\n" + text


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
