"""Предзагрузка модели распознавания речи (~500 МБ) при установке.

Зачем: faster-whisper качает её при ПЕРВОМ обращении, и первый разговор с Карой
начинался с ожидания (жалоба владельца 02.12.2026: «Кара должна работать из
коробки»). Качаем заранее — как офисный движок.

Кладём в тот же кэш Hugging Face, откуда модель берёт ядро: `core/stt.py` зовёт
`WhisperModel("small", ...)` без `download_root`, то есть faster-whisper сам
скачивает `Systran/faster-whisper-small` в общий кэш. Здесь делаем ровно то же,
но без загрузки модели в память — установщику незачем тратить гигабайты.

Отказ ничего не ломает: модель скачается при первом обращении, как раньше.
"""

import sys

REPO = "Systran/faster-whisper-small"


def main() -> int:
    try:
        from huggingface_hub import snapshot_download
    except Exception as e:  # noqa: BLE001 — установка не должна падать из-за этого
        print("Распознавание: нет huggingface_hub (%s)." % e.__class__.__name__)
        return 1
    print("Готовлю модель распознавания речи (скачивание ~500 МБ, это один раз)…")
    try:
        path = snapshot_download(REPO)
    except Exception as e:  # noqa: BLE001 — не ошибка установки
        print("Не удалось скачать модель распознавания: %s" % e.__class__.__name__)
        print("Это не ошибка: модель скачается при первом обращении к Каре.")
        return 1
    print("Модель распознавания готова: %s" % path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
