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


if __name__ == "__main__":
    unittest.main()
