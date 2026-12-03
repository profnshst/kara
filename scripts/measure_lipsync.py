# -*- coding: utf-8 -*-
"""Измеряет точность меток липсинка на локальном голосе.

Зачем: локальный клон (F5) не отдаёт границы слов, поэтому метки мы ОЦЕНИВАЕМ.
Владелец сказал «липсинк попадает на 85 %» — на глаз. Здесь то же самое, но
числом: синтезируем фразу настоящим клоном, затем распознаём этот же звук
Whisper'ом с пословными метками (`word_timestamps=True`) — это независимый
эталон того, когда слово реально прозвучало, — и сравниваем с нашими метками.

Что печатает: среднюю и медианную ошибку начала слова, долю слов в допуске
±0,3 с («попадание») и ±0,5 с, а также сколько слов удалось сопоставить.

Запуск (нужна запущенная служба голоса; она поднимется сама при первом синтезе):

    .venv\\Scripts\\python.exe scripts\\measure_lipsync.py
    .venv\\Scripts\\python.exe scripts\\measure_lipsync.py --phrases 3 --verbose
"""

import argparse
import os
import pathlib
import re
import statistics
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

#: Каталог данных — временный: измерение не должно трогать память и настройки.
os.environ.setdefault("KARA_DATA_DIR", tempfile.mkdtemp(prefix="kara_lipsync_"))
#: Компонент голоса живёт в своём каталоге (не в данных Кары): без этого пути
#: клиент считает, что локального голоса нет.
os.environ.setdefault(
    "KARA_LOCAL_VOICE_DIR",
    str(pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Kara" / "voice-local"),
)

from core import config, tts as tts_mod  # noqa: E402

#: Реалистичные ответы Кары: разная длина, запятые, тире, числа.
PHRASES = (
    # Эмоциональные — чтобы было что сравнивать с нейтральными. Метку считает
    # сам код (core.tts.emotion_timbre), а не мы вручную: проверяем то, что
    # действительно влияет на синтез.
    "Спасибо тебе большое, я так тебе благодарна! ❤️",
    "Обнимаю тебя, отдохни немного~ 🤗",
    "Ты у меня умница, спасибо за помощь ❤️",
    "Ура! Наконец-то всё получилось, я так рада! 😄",
    "Мне очень жаль, это правда грустно... 😔",
    "Я подумала... может, отложим это на завтра?",
    "Сегодня я проверила обновления системы, всё на месте.",
    "Посмотрела расписание на завтра: утром встреча, после обеда свободное время.",
    "Напомню про список покупок — там осталось два пункта, хлеб и молоко.",
    "Заказ на тысяча двести пятьдесят рублей придёт пятого декабря, я проверю.",
    "Погода на завтра: плюс три градуса, ветер слабый, дождя не ожидается.",
    "Я нашла три письма от тебя, все прочитала и ответила коротко.",
    "В отчёте двадцать страниц, я разобрала главное и записала в память.",
    "Курс вырос на ноль целых пять десятых процента, это немного.",
    "Сначала проверю почту, потом посмотрю календарь, и только затем возьмусь за отчёт.",
    "Если хочешь, я напомню об этом завтра утром, часов в девять.",
)

#: Знаки, которые Whisper и мы приводим к пустой строке при сопоставлении.
_STRIP_RE = re.compile(r"[^\w\-]+", re.UNICODE)


def normalize_word(word: str) -> str:
    """Слово для сопоставления: без знаков, в нижнем регистре, без «ё»-различий."""
    value = _STRIP_RE.sub("", str(word or "").lower())
    return value.replace("ё", "е")


def synth(engine, text: str):
    """Синтез фразы локальным клоном: (звук float32, частота, наши метки, текст)."""
    import asyncio

    chunks = []
    rate = tts_mod.LOCAL_VOICE_RATE

    async def run():
        nonlocal rate
        async for pcm, sample_rate in engine.synth_stream(text):
            chunks.append(pcm)
            rate = sample_rate

    asyncio.run(run())
    import numpy

    audio = numpy.concatenate(chunks) if chunks else numpy.zeros(0, dtype="float32")
    marks = list(engine.last_stream_words or [])
    return audio, rate, marks


def speech_span(audio, rate: int, threshold: float = 0.01):
    """Где в звуке реально речь: (начало, конец) в секундах.

    Клон добавляет по краям тишину (замер: ~0,26 с спереди и ~1,0 с сзади), и она
    не речь. Именно из-за неё прежняя оценка растягивала слова на весь звук.
    """
    import numpy

    window = max(1, int(rate * 0.02))
    usable = (len(audio) // window) * window
    if usable <= 0:
        return 0.0, len(audio) / float(rate or 1)
    frames = audio[:usable].reshape(-1, window)
    loud = numpy.sqrt((frames ** 2).mean(axis=1)) > float(threshold)
    indexes = numpy.flatnonzero(loud)
    if indexes.size == 0:
        return 0.0, len(audio) / float(rate or 1)
    return float(indexes[0]) * window / rate, float(indexes[-1] + 1) * window / rate


def whisper_words(audio, rate: int):
    """Настоящие времена слов по версии Whisper (независимый эталон).

    ВАЖНО про шкалу: абсолютные времена Whisper на синтезированной речи врут —
    на фразе 4,34 с последнее слово «звучало» у него на 4,46 с, то есть за
    пределами звука. Поэтому шкалу эталона приводим к измеренной РЕЧИ (её границы
    даёт сам звук), а его относительные расстояния между словами сохраняем: это
    самая надёжная часть ответа Whisper.
    """
    import numpy
    from faster_whisper import WhisperModel

    model = WhisperModel("small", device="cpu", compute_type="int8_float32")
    segments, _info = model.transcribe(
        numpy.asarray(audio, dtype="float32"),
        language="ru",
        word_timestamps=True,
        vad_filter=False,
    )
    found = []
    for segment in segments:
        for word in getattr(segment, "words", None) or []:
            found.append((float(word.start), float(word.end), str(word.word)))
    if not found:
        return []
    # Приводим шкалу Whisper к измеренной речи: растяжение у него плавает.
    start, end = speech_span(audio, rate)
    first, last = found[0][0], found[-1][1]
    scale = (end - start) / (last - first) if last > first else 1.0
    return [(start + (word_start - first) * scale, word) for word_start, _word_end, word in found]


def compare(marks, truth):
    """Сопоставляет наши метки с эталоном по порядку слов.

    Возвращает (ошибки в секундах по сопоставленным словам, сколько сопоставлено).
    """
    ours = [(float(m.get("t") or 0.0), str(m.get("w") or "")) for m in marks]
    theirs = [(t, w) for t, w in truth]
    pairs = []
    index = 0
    for when, word in ours:
        key = normalize_word(word)
        if not key:
            continue
        # Whisper иногда склеивает или режет слова: ищем ближайшее совпадение
        # в пределах двух позиций, иначе пропускаем слово (честнее, чем врать).
        for shift in range(0, 3):
            if index + shift >= len(theirs):
                break
            if normalize_word(theirs[index + shift][1]) == key:
                pairs.append((when, theirs[index + shift][0]))
                index = index + shift + 1
                break
    errors = [abs(ours_t - truth_t) for ours_t, truth_t in pairs]
    return errors, len(pairs)


def main() -> int:
    parser = argparse.ArgumentParser(description="Точность меток липсинка на локальном голосе")
    parser.add_argument("--phrases", type=int, default=len(PHRASES), help="сколько фраз взять")
    parser.add_argument("--verbose", action="store_true", help="показать ошибки по словам")
    parser.add_argument("--whisper", action="store_true", help="сверить с Whisper (эталон)")
    parser.add_argument("--no-span", action="store_true",
                        help="считать метки по всему куску, а не по речи (для сравнения)")
    parser.add_argument("--pause", type=float, default=1.0,
                        help="пауза между фразами, с (служба может быть занята Карой)")
    args = parser.parse_args()

    engine = tts_mod.Tts(config.TTS_VOICE)
    #: Кэш выключен: иначе повторный замер вернул бы старые метки вместе со
    #: старым звуком и правка осталась бы незамеченной.
    engine.cache_enabled = False
    #: Мерим ИМЕННО локальный клон. В чистом каталоге данных режим голоса по
    #: умолчанию другой, и замер уходил на облако, у которого метки точные —
    #: тогда мы измеряли бы не свою оценку (на этом уже один раз обожглись).
    engine.cloud_allowed = lambda: False
    if args.no_span:
        #: Как было до правки: слова растянуты на весь кусок, вместе с тишиной.
        tts_mod.speech_span = lambda pcm, rate, threshold=0.01: (
            0.0, len(pcm) / float(rate or 1)
        )
    client = engine._local_client()
    if not client.available():
        print("Локальный голос недоступен — измерять нечего.")
        return 2

    all_errors = []
    matched = 0
    total_words = 0
    #: Ошибки по группам: эмоцию фразы считает сам код
    #: (core.tts.emotion_timbre), и отчёт показывает средние по группам.
    by_emotion: dict = {}
    for text in PHRASES[: args.phrases]:
        started = time.monotonic()
        audio, rate, marks = synth(engine, text)
        if len(audio) == 0:
            #: Служба бывает занята (владелец говорит с Карой) — тогда она честно
            #: отвечает 503, и звука не будет. Ждём и пробуем ещё раз.
            time.sleep(3.0)
            audio, rate, marks = synth(engine, text)
        seconds = len(audio) / float(rate or 1)
        spoken = getattr(client, "last_spoken_text", "") or text
        total_words += len(marks)
        label = tts_mod.emotion_timbre(text) or "нейтральная"
        line = "  [%-10s] %-50s звука %5.2f с | меток %3d" % (
            label, text[:50], seconds, len(marks)
        )
        start, end = speech_span(audio, rate)
        first_mark = marks[0]["t"] if marks else 0.0
        last_mark = (marks[-1]["t"] + marks[-1]["d"]) if marks else 0.0
        line += " | речь %.2f–%.2f с, метки %.2f–%.2f с" % (start, end, first_mark, last_mark)
        if args.whisper:
            truth = whisper_words(audio, rate)
            errors, pairs = compare(marks, truth)
            matched += pairs
            all_errors.extend(errors)
            by_emotion.setdefault(label, []).extend(errors)
            if errors:
                within = sum(1 for e in errors if e <= 0.3) / len(errors)
                line += " | эталон %3d | ошибка сред. %4.0f мс, медиана %4.0f мс, в ±0,3 с %3.0f%%" % (
                    len(truth), 1000 * statistics.mean(errors),
                    1000 * statistics.median(errors), 100 * within,
                )
                if args.verbose:
                    for (when, word), error in zip(
                        [(m["t"], m["w"]) for m in marks], errors
                    ):
                        print("      %-16s наша %5.2f  ошибка %4.0f мс" % (word, when, 1000 * error))
            else:
                line += " | эталон %3d | сопоставить не удалось" % len(truth)
        print(line + " | %.1f с" % (time.monotonic() - started))
        if args.pause > 0:
            time.sleep(args.pause)

    print()
    print("  слов в метках: %d | сопоставлено с эталоном: %d" % (total_words, matched))
    if all_errors:
        within30 = sum(1 for e in all_errors if e <= 0.3) / len(all_errors)
        within50 = sum(1 for e in all_errors if e <= 0.5) / len(all_errors)
        print("  средняя ошибка начала слова: %.0f мс" % (1000 * statistics.mean(all_errors)))
        print("  медианная ошибка:            %.0f мс" % (1000 * statistics.median(all_errors)))
        print("  попадание в ±0,3 с:          %.0f %%" % (100 * within30))
        print("  попадание в ±0,5 с:          %.0f %%" % (100 * within50))
        print("  самая большая ошибка:        %.0f мс" % (1000 * max(all_errors)))
        print()
        print("  По эмоциональным меткам (метку ставит сам код):")
        for name, errors in sorted(by_emotion.items(), key=lambda item: -len(item[1])):
            share = sum(1 for e in errors if e <= 0.3) / len(errors)
            note = "" if len(errors) >= 5 else "  (слов мало — только для порядка)"
            print("    %-12s слов %3d | средняя %4.0f мс | медиана %4.0f мс | в ±0,3 с %3.0f%%%s" % (
                name, len(errors), 1000 * statistics.mean(errors),
                1000 * statistics.median(errors), 100 * share, note,
            ))
        if not by_emotion:
            print("    нечего сравнивать: нужен ключ --whisper")
    return 0


if __name__ == "__main__":
    sys.exit(main())
