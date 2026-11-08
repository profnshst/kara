"""Тесты замера скорости голосового хода и тёплого синтеза (этап 1, task-51).

Герметично: часы подменяются, сеть и звук не нужны — синтез подменяется
заглушкой. Речь здесь не меняется ни на слово: проверяем только метки этапов,
формат строки журнала, прогрев и заранее синтезированную заполняющую реакцию.
"""

import asyncio
import os
import unittest
from unittest import mock

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import main as main_mod
from core import paths, speech, tts


class FakeClock:
    """Часы для тестов: время двигаем руками, ничего не ждём."""

    def __init__(self, start: float = 100.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def tick(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now


class FakeLogger:
    def __init__(self):
        self.records = []

    def info(self, fmt, *args):
        self.records.append(fmt % args if args else fmt)


def full_turn(clock):
    """Ход целиком: те же метки, что поставит main.py (этап 1)."""
    timer = speech.TurnTimer(clock=clock).start("голос")
    clock.tick(0.42)
    timer.mark("stt_done")
    clock.tick(0.01)
    timer.mark("llm_start")
    clock.tick(4.80)
    timer.mark("llm_first")
    clock.tick(0.51)
    timer.mark("llm_done")
    timer.mark("synth_start")
    clock.tick(1.20)
    timer.mark("first_audio")
    timer.chars = 283
    clock.tick(20.10)
    timer.mark("play_done")
    return timer


class TurnTimerTests(KaraTestCase, unittest.TestCase):
    """Метки этапов и одна строка журнала на ход."""

    def test_stage_order_is_fixed(self):
        """Список этапов — часть договора с main.py: порядок менять нельзя."""
        self.assertEqual(
            speech.STAGE_KEYS,
            (
                "record_end",
                "stt_done",
                "llm_start",
                "llm_first",
                "llm_done",
                "synth_start",
                "first_audio",
                "play_done",
            ),
        )

    def test_full_turn_line(self):
        clock = FakeClock()
        line = full_turn(clock).line()

        self.assertIn("STT 0.42 с", line)
        self.assertIn("модель 5.31 с (первый кусок 4.80 с)", line)
        self.assertIn("синтез 1.20 с", line)
        self.assertIn("воспроизведение 20.10 с", line)
        self.assertIn("до первого звука 6.94 с", line)
        self.assertIn("всего 27.04 с (283 симв.)", line)
        self.assertTrue(line.startswith(speech.LATENCY_PREFIX), line)

    def test_line_is_a_single_line(self):
        line = full_turn(FakeClock()).line()
        self.assertNotIn("\n", line)
        self.assertNotIn("\r", line)

    def test_first_sound_is_measured_from_turn_start(self):
        """«До первого звука» — главная цифра: сколько человек ждал тишину."""
        clock = FakeClock()
        timer = speech.TurnTimer(clock=clock).start()
        clock.tick(0.5)
        timer.mark("stt_done")
        clock.tick(5.0)
        timer.mark("llm_start")
        clock.tick(5.0)
        timer.mark("llm_done")
        timer.mark("synth_start")
        clock.tick(2.0)
        timer.mark("first_audio")
        self.assertIn("до первого звука 12.50 с", timer.line())

    def test_missing_stages_do_not_break_the_line(self):
        clock = FakeClock()
        timer = speech.TurnTimer(clock=clock).start()
        clock.tick(0.30)
        timer.mark("stt_done")
        line = timer.line()

        self.assertIn("STT 0.30 с", line)
        self.assertIn("всего 0.30 с", line)
        self.assertNotIn("модель", line)
        self.assertNotIn("синтез", line)
        self.assertNotIn("первый звук", line)

    def test_interrupted_turn_still_logs_what_happened(self):
        """Barge-in и «Стоп!» обрывают ход: замер не должен падать."""
        clock = FakeClock()
        timer = speech.TurnTimer(clock=clock).start()
        clock.tick(0.40)
        timer.mark("stt_done")
        clock.tick(3.00)
        timer.mark("llm_start")
        clock.tick(4.00)
        timer.mark("llm_done")
        timer.mark("synth_start")
        clock.tick(1.00)
        timer.mark("first_audio")
        # воспроизведение прервали — метки play_done нет
        line = timer.line()

        self.assertIn("до первого звука 8.40 с", line)
        self.assertNotIn("воспроизведение", line)
        self.assertIn("всего 8.40 с", line)

    def test_unknown_stage_is_ignored(self):
        clock = FakeClock()
        timer = speech.TurnTimer(clock=clock).start()
        clock.tick(1.0)
        timer.mark("нет-такого-этапа")  # опечатка в вызывающем коде не ломает ход

        self.assertIsNone(timer.at("нет-такого-этапа"))
        line = timer.line()
        # Метка не поставилась: в строке только начало хода.
        self.assertIn("всего 0.00 с", line)
        self.assertNotIn("нет-такого-этапа", line)

    def test_mark_without_start_works(self):
        clock = FakeClock()
        timer = speech.TurnTimer(clock=clock)
        timer.mark("stt_done")
        self.assertIsNotNone(timer.at("record_end"))
        self.assertIn("STT 0.00 с", timer.line())

    def test_at_returns_none_for_missing_stage(self):
        timer = speech.TurnTimer(clock=FakeClock()).start()
        self.assertIsNone(timer.at("play_done"))

    def test_non_streaming_model_has_no_first_chunk_number(self):
        """Клиент модели не отдаёт текст по кускам: отдельной цифры не выдумываем."""
        clock = FakeClock()
        timer = speech.TurnTimer(clock=clock).start()
        clock.tick(0.1)
        timer.mark("stt_done")
        timer.mark("llm_start")
        clock.tick(5.0)
        timer.mark("llm_first")
        timer.mark("llm_done")  # первый кусок = полный текст
        line = timer.line()
        self.assertIn("модель 5.00 с", line)
        self.assertNotIn("первый кусок", line)

    def test_log_writes_one_record(self):
        logger = FakeLogger()
        line = full_turn(FakeClock()).log(logger)

        self.assertEqual(len(logger.records), 1)
        self.assertEqual(logger.records[0], line)

    def test_line_without_marks(self):
        timer = speech.TurnTimer(clock=FakeClock())
        self.assertIn("меток нет", timer.line())

    def test_chars_are_optional(self):
        clock = FakeClock()
        timer = speech.TurnTimer(clock=clock).start()
        clock.tick(0.2)
        timer.mark("stt_done")
        self.assertNotIn("симв.", timer.line())
        timer.chars = 42
        self.assertIn("(42 симв.)", timer.line())


class TtsWarmupTests(KaraTestCase, unittest.TestCase):
    """Тёплый синтез: прогрев сеанса и заранее готовая заполняющая реакция."""

    def engine(self):
        return tts.Tts("ru-RU-SvetlanaNeural")

    def patch_synth(self, engine, calls=None, fail_on=()):
        """Подменяет воркер синтеза: без сети, файл создаётся, вызовы записываются.

        Патчим `_synth_to_file` — именно его зовут и прогрев, и публичный
        `synth_cued` (единственная точка синтеза речи Кары, её зовёт speak).
        """
        calls = calls if calls is not None else []

        async def fake(text, prefix="kara_"):
            calls.append((text, prefix))
            if text in fail_on:
                raise RuntimeError("сервис недоступен")
            path = paths.temp_file(prefix=prefix, suffix=".mp3")
            path.write_bytes(b"\xff\xf3" + b"\x00" * 64)
            return str(path), []

        patcher = mock.patch.object(engine, "_synth_to_file", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_warmup_prepares_filler(self):
        engine = self.engine()
        calls = self.patch_synth(engine)

        ok = asyncio.run(engine.warmup())

        self.assertTrue(ok)
        self.assertEqual([text for text, _prefix in calls], [tts.WARMUP_TEXT, tts.FILLER_TEXT])
        self.assertTrue(engine.filler_path)
        self.assertTrue(os.path.isfile(engine.filler_path))
        # Заполняющая реакция лежит под своим именем — видно в каталоге.
        self.assertTrue(os.path.basename(engine.filler_path).startswith("kara_filler_"))

    def test_warmup_is_idempotent(self):
        engine = self.engine()
        calls = self.patch_synth(engine)

        asyncio.run(engine.warmup())
        asyncio.run(engine.warmup())

        self.assertEqual(len(calls), 2, "повторный прогрев снова ходил в синтез")

    def test_warmup_never_raises_and_retries_later(self):
        engine = self.engine()
        state = {"fail": True}
        calls = []

        async def fake(text, prefix="kara_"):
            calls.append(text)
            if state["fail"]:
                state["fail"] = False  # сервис «отказал» только на первой попытке
                raise RuntimeError("сервис недоступен")
            path = paths.temp_file(prefix=prefix, suffix=".mp3")
            path.write_bytes(b"\xff\xf3" + b"\x00" * 64)
            return str(path), []

        with mock.patch.object(engine, "_synth_to_file", fake):
            # Прогрев не бросает исключение и честно говорит «не готова».
            self.assertFalse(asyncio.run(engine.warmup()))
            self.assertIsNone(engine.filler_path)

            # Сервис вернулся — следующий прогрев доводит дело до конца.
            self.assertTrue(asyncio.run(engine.warmup()))

        self.assertTrue(engine.filler_path)
        self.assertEqual(calls.count(tts.FILLER_TEXT), 1)

    def test_filler_failure_is_quiet(self):
        engine = self.engine()
        self.patch_synth(engine, fail_on=(tts.FILLER_TEXT,))

        self.assertFalse(asyncio.run(engine.warmup()))
        self.assertIsNone(engine.filler_path)

    def test_drop_filler_removes_file(self):
        engine = self.engine()
        self.patch_synth(engine)
        asyncio.run(engine.warmup())
        path = engine.filler_path

        engine.drop_filler()

        self.assertIsNone(engine.filler_path)
        self.assertFalse(os.path.exists(path))

    def test_synth_cued_uses_given_prefix(self):
        engine = self.engine()
        seen = []

        async def fake_once(text, out):
            seen.append(out.name)
            out.write_bytes(b"\xff\xf3" + b"\x00" * 32)
            return []

        with mock.patch.object(engine, "_synth_once", fake_once):
            path, _words = asyncio.run(engine.synth_cued("Проверка", prefix="kara_test_"))

        self.assertTrue(os.path.basename(path).startswith("kara_test_"))
        self.assertEqual(seen, [os.path.basename(path)])

    def test_filler_is_human_speech(self):
        """Заполняющая реакция — обычная человеческая фраза, фильтр её не режет."""
        spoken, details = speech.speech_ready(tts.FILLER_TEXT)
        self.assertEqual(spoken, tts.FILLER_TEXT)
        self.assertEqual(details, "")
        self.assertLessEqual(len(tts.FILLER_TEXT), 20, "заполняющая реакция должна быть короткой")

    def test_filler_delay_is_confirmed_value(self):
        """Задержка перед «Секунду…»: 0.7 с, иначе реакция накладывается на ответ."""
        self.assertAlmostEqual(tts.FILLER_DELAY, 0.7, places=3)
        self.assertGreater(tts.FILLER_DELAY, 0)

    def test_synth_cued_is_the_public_entry_point(self):
        """Публичная точка синтеза одна: speak() зовёт synth_cued, прогрев — воркер."""
        engine = self.engine()
        seen = []

        async def fake_worker(text, prefix="kara_"):
            seen.append(text)
            return "путь.mp3", []

        with mock.patch.object(engine, "_synth_to_file", fake_worker):
            self.assertEqual(asyncio.run(engine.synth_cued("Проверка")), ("путь.mp3", []))
        self.assertEqual(seen, ["Проверка"])

    def test_public_synth_sites_are_only_speak_and_warmup(self):
        """Страж: синтез речи Кары зовут только из speak(); прогрев — не речь Кары.

        Проверяем по исходникам ядра: `.synth_cued(` встречается только в main.py
        (внутри speak), а прогрев/заполняющая реакция идут через внутренний воркер.
        """
        import re as _re
        from pathlib import Path

        core = Path(paths.__file__).resolve().parent
        sites = []
        for path in sorted(core.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            for match in _re.finditer(r"\.synth_cued\(|\.synth\(", source):
                sites.append(path.name)
        self.assertEqual(sites, ["main.py"], "синтез речи зовут не только из speak(): %s" % sites)


class FillerOverlapTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Заполняющая реакция не накладывается на первую фразу ответа."""

    def make_kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = {"tts_volume": 0.0}
        kara.bridge = mock.Mock()
        kara.bridge.send = mock.AsyncMock()
        kara._details_shown = False
        kara._told_about_fallback = True
        kara._turn_timer = None
        kara._filler_played = False

        async def send(_payload):
            return None

        async def idle():
            return None

        kara._send = send
        kara._idle = idle

        class StubTts:
            used_fallback = False
            filler_path = "заполняющая.mp3"

            async def synth_cued(self, _text):
                return "ответ.mp3", []

        kara.tts = StubTts()
        return kara

    async def test_play_filler_marks_that_it_played(self):
        kara = self.make_kara()
        with mock.patch.object(main_mod, "_play_file", mock.AsyncMock()) as play:
            await kara.play_filler()
        play.assert_awaited_once()
        self.assertTrue(kara._filler_played)

    async def test_missing_filler_is_quiet(self):
        kara = self.make_kara()
        kara.tts.filler_path = None
        with mock.patch.object(main_mod, "_play_file", mock.AsyncMock()) as play:
            await kara.play_filler()
        play.assert_not_awaited()
        self.assertFalse(kara._filler_played)

    async def test_answer_silences_the_filler(self):
        """Если «Секунду…» звучало, перед ответом его глушим (и только тогда)."""
        kara = self.make_kara()
        kara._filler_played = True
        stops = []
        with mock.patch.object(main_mod.audio, "stop", lambda: stops.append(1)):
            with mock.patch.object(main_mod, "_play_file", mock.AsyncMock()):
                await kara.speak("Проверила — обновлений нет")

        self.assertEqual(len(stops), 2, "ожидался stop перед ответом и в finally")
        self.assertFalse(kara._filler_played)

    async def test_without_filler_no_extra_stop(self):
        """Когда заполняющей реакции не было, лишний stop не нужен."""
        kara = self.make_kara()
        stops = []
        with mock.patch.object(main_mod.audio, "stop", lambda: stops.append(1)):
            with mock.patch.object(main_mod, "_play_file", mock.AsyncMock()):
                await kara.speak("Проверила — обновлений нет")

        self.assertEqual(len(stops), 1, "stop должен быть только в finally")

    async def test_speak_puts_timer_marks(self):
        """speak() ставит синтез, первый звук и конец воспроизведения."""
        kara = self.make_kara()
        clock = FakeClock()
        timer = speech.TurnTimer(clock=clock).start("голос")
        kara._turn_timer = timer

        async def synth(_text):
            clock.tick(0.90)  # синтез занял 0.90 с
            return "ответ.mp3", []

        async def play(_path, _volume):
            clock.tick(2.00)  # воспроизведение заняло 2.00 с

        kara.tts.synth_cued = synth
        clock.tick(0.10)
        timer.mark("llm_done")
        with mock.patch.object(main_mod.audio, "stop", lambda: None):
            with mock.patch.object(main_mod, "_play_file", play):
                await kara.speak("Доброе утро")

        line = timer.line()
        self.assertIn("синтез 0.90 с", line)
        self.assertIn("воспроизведение 2.00 с", line)
        self.assertIn("до первого звука 1.00 с", line)
        self.assertIn("(11 симв.)", line)


#: Длинный ответ для этапа 2: шесть предложений, около девятисот символов.
LONG_SENTENCES = (
    "Проверила обновления системы — всё в порядке, новых версий не появилось, установка не требуется, и перезагружать компьютер тоже не нужно, можно продолжать работать.",
    "Заодно посмотрела, сколько свободного места осталось на диске, и сравнила с прошлой неделей, чтобы понимать, растёт ли занятое место и не пора ли что-то почистить.",
    "Свободно примерно сто двадцать гигабайт из пятисот, это чуть больше, чем было в прошлый раз, когда я проверяла то же самое и говорила тебе результат.",
    "Крупнее всего место занимают фотографии и видео за прошлый год, а ещё архивы старых проектов и установочные файлы давно забытых программ.",
    "Могу показать список самых больших папок, если тебе это сейчас интересно и полезно, — на это уйдёт всего пара секунд.",
    "Ещё могу почистить временные файлы, но перед этим обязательно спрошу разрешение, как мы и договаривались в прошлый раз.",
)
LONG_ANSWER = " ".join(LONG_SENTENCES)
SHORT_ANSWER = "Проверила — обновлений нет"
#: Технический ответ: он важнее сокращения (вслух — шаблон, в окно — полный текст).
TECH_LINE = '{"id": 1, "items": [1, 2, 3]}'


class VoiceSummaryTests(KaraTestCase, unittest.TestCase):
    """Страховка от длинного ответа: вслух — суть, полный текст — в окно."""

    def test_long_answer_is_shortened(self):
        self.assertGreater(len(LONG_ANSWER), 600, "ответ должен быть длинным")
        self.assertEqual(len(speech.split_sentences(LONG_ANSWER)), 6)

        spoken, details = speech.speech_ready(LONG_ANSWER)

        self.assertLess(len(spoken), len(LONG_ANSWER), "длинный ответ не сократился")
        self.assertGreaterEqual(len(spoken), 1)
        self.assertLessEqual(
            len(speech.split_sentences(spoken)), speech.VOICE_MAX_SENTENCES
        )
        # Вслух — начало ответа, слово в слово, без перестановок.
        self.assertTrue(LONG_ANSWER.startswith(spoken))
        # Полный текст уходит в окно.
        self.assertEqual(details, LONG_ANSWER)

    def test_summary_keeps_whole_sentences(self):
        spoken, _details = speech.speech_ready(LONG_ANSWER)
        self.assertTrue(spoken.endswith((".", "!", "?", "…")), spoken)
        for sentence in speech.split_sentences(spoken):
            self.assertIn(sentence, LONG_ANSWER)

    def test_summary_fits_the_budget(self):
        spoken, _details = speech.speech_ready(LONG_ANSWER)
        self.assertLessEqual(len(spoken), speech.VOICE_MAX_CHARS)

    def test_short_answer_is_untouched(self):
        spoken, details = speech.speech_ready(SHORT_ANSWER)
        self.assertEqual(spoken, SHORT_ANSWER)
        self.assertEqual(details, "", "для короткого ответа карточка не нужна")

    def test_short_answer_with_three_sentences_untouched(self):
        text = "Проверила. Всё в порядке. Обновлений нет."
        self.assertEqual(speech.speech_ready(text), (text, ""))

    def test_single_long_sentence_is_not_cut_midway(self):
        """Резать негде — лучше произнести целиком, чем оборвать на середине."""
        text = "Слово " * 100  # одно предложение без точек
        spoken, details = speech.speech_ready(text.strip())
        self.assertEqual(spoken, text.strip())
        self.assertEqual(details, "")

    def test_technical_filter_still_wins(self):
        """Длинный технический ответ по-прежнему глушится, а не пересказывается."""
        raw = TECH_LINE + "\n" + "файл.txt 100\n" * 5
        spoken, details = speech.speech_ready(raw)
        self.assertTrue(speech.looks_like_template(spoken), spoken)
        self.assertEqual(details, raw)

    def test_technical_part_dropped_and_human_part_shortened(self):
        raw = TECH_LINE + "\n" + LONG_ANSWER
        spoken, details = speech.speech_ready(raw)
        self.assertFalse(speech.looks_like_template(spoken))
        self.assertTrue(spoken.startswith(LONG_SENTENCES[0]), spoken)
        self.assertLess(len(spoken), len(LONG_ANSWER))
        self.assertNotIn('"id"', spoken)
        self.assertEqual(details, raw)

    def test_service_label_and_now_line_untouched(self):
        now_line = "Сейчас: суббота, 7 ноября 2026, 20:26 (UTC+03:00)."
        self.assertEqual(speech.speech_ready(now_line), (now_line, ""))
        label_talk = "Вижу: двадцать три десять, метка работает как надо."
        self.assertEqual(speech.strip_label_remarks(label_talk), speech.LABEL_TEMPLATE)
        # Прямой вопрос «когда это было?» время в ответе сохраняет.
        self.assertEqual(speech.strip_label_remarks(label_talk, asked_when=True), label_talk)

    def test_splitter_keeps_numbers_names_abbreviations(self):
        cases = {
            "Цена 4 560 руб. Второе предложение.": 2,
            "т.е. это одно предложение. Второе предложение.": 2,
            "г. Москва — большой город. Второе предложение.": 2,
            "А. С. Пушкин писал стихи. Второе предложение.": 2,
            "Это 4.5 рубля, не больше. Второе предложение.": 2,
            "Привет! Как дела? Всё хорошо.": 3,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(len(speech.split_sentences(text)), expected)
        self.assertEqual(
            speech.split_sentences("Цена 4 560 руб. Второе.")[0], "Цена 4 560 руб."
        )


class VoiceSummarySpeakTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Через speak(): вслух суть, полный текст в окно ровно один раз."""

    def make_kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = {"tts_volume": 0.0}
        kara.bridge = mock.Mock()
        kara.bridge.send = mock.AsyncMock()
        kara._details_shown = False
        kara._told_about_fallback = True
        kara._turn_timer = None
        kara._filler_played = False
        kara.sent = []
        kara.said = []

        async def send(payload):
            kara.sent.append(payload)

        async def idle():
            return None

        class StubTts:
            used_fallback = False
            filler_path = None

            async def synth_cued(self, text):
                kara.said.append(text)
                return "ответ.mp3", []

        kara._send = send
        kara._idle = idle
        kara.tts = StubTts()
        return kara

    async def speak(self, kara, text):
        with mock.patch.object(main_mod.audio, "stop", lambda: None):
            with mock.patch.object(main_mod, "_play_file", mock.AsyncMock()):
                await kara.speak(text)

    def shows(self, kara):
        return [item for item in kara.sent if item.get("type") == "chat_show"]

    async def test_long_answer_speaks_summary_and_shows_full_text(self):
        kara = self.make_kara()
        await self.speak(kara, LONG_ANSWER)

        self.assertEqual(len(kara.said), 1)
        spoken = kara.said[0]
        self.assertLess(len(spoken), len(LONG_ANSWER))
        self.assertTrue(LONG_ANSWER.startswith(spoken))

        shows = self.shows(kara)
        self.assertEqual(len(shows), 1, "полный текст должен уйти в окно один раз")
        self.assertEqual(shows[0]["title"], "Подробности")
        self.assertEqual(shows[0]["text"], LONG_ANSWER)

    async def test_long_answer_card_only_once_per_turn(self):
        kara = self.make_kara()
        await self.speak(kara, LONG_ANSWER)
        await self.speak(kara, LONG_ANSWER)
        self.assertEqual(len(self.shows(kara)), 1, "карточка продублировалась")

    async def test_short_answer_unchanged_and_no_card(self):
        kara = self.make_kara()
        await self.speak(kara, SHORT_ANSWER)

        self.assertEqual(kara.said, [SHORT_ANSWER])
        self.assertEqual(self.shows(kara), [])

    async def test_barge_in_still_silences_playback(self):
        """«Стоп!»/barge-in глушит мгновенно: заполняющая и ответ — одним stop."""
        kara = self.make_kara()
        kara._filler_played = True
        stopped = []
        with mock.patch.object(main_mod.audio, "stop", lambda: stopped.append(1)):
            with mock.patch.object(main_mod, "_play_file", mock.AsyncMock()):
                await kara.speak(LONG_ANSWER)
        self.assertTrue(stopped, "ответ должен глушить звук")
        self.assertFalse(kara._filler_played)


class SummaryNegativeControlTests(KaraTestCase, unittest.TestCase):
    """Негативный контроль: без страховки длинный ответ читается целиком."""

    def test_without_safety_net_long_answer_is_spoken_whole(self):
        with mock.patch.object(speech, "shorten_for_voice", lambda text: (text, False)):
            spoken, details = speech.speech_ready(LONG_ANSWER)

        self.assertEqual(spoken, LONG_ANSWER, "негативная проверка не сработала")
        self.assertEqual(details, "")
        with self.assertRaises(AssertionError):
            # Ровно то утверждение, которое проверяют основные тесты: без
            # страховки оно падает — значит тесты не пустые.
            self.assertLess(len(spoken), len(LONG_ANSWER))


if __name__ == "__main__":
    unittest.main()
