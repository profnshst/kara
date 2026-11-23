"""Тесты замера скорости голосового хода и тёплого синтеза (task-51).

Герметично: часы подменяются, сеть и звук не нужны — синтез подменяется
заглушкой. Проверяем метки этапов, формат строки журнала, прогрев синтеза и то,
что вслух идёт ТОТ ЖЕ ответ, что показан в окне (нарезки и «тихой» части нет).

Ускорители ответа (короткая суть вслух, заполняющая реакция) владелец откатил:
значимого прироста они не дали, а «Секунду…» при частом повторении раздражала.
Замер и прогрев оставлены — они безвредны и дают цифры.
"""

import asyncio
import os
import unittest
from unittest import mock

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import main as main_mod
from core import paths, speech, tts

#: Длинный ответ: шесть предложений, около девятисот символов.
LONG_ANSWER = (
    "Проверила обновления системы — всё в порядке, новых версий не появилось, "
    "установка не требуется, и перезагружать компьютер тоже не нужно. "
    "Заодно посмотрела, сколько свободного места осталось на диске, и сравнила "
    "с прошлой неделей, чтобы понимать, растёт ли занятое место. "
    "Свободно примерно сто двадцать гигабайт из пятисот, это чуть больше, чем "
    "было в прошлый раз, когда я проверяла то же самое. "
    "Крупнее всего место занимают фотографии и видео за прошлый год, а ещё "
    "архивы старых проектов и установочные файлы давно забытых программ. "
    "Могу показать список самых больших папок, если тебе это сейчас интересно "
    "и полезно, — на это уйдёт всего пара секунд. "
    "Ещё могу почистить временные файлы, но перед этим обязательно спрошу "
    "разрешение, как мы и договаривались в прошлый раз."
)
SHORT_ANSWER = "Проверила — обновлений нет"
#: Технический ответ: вслух — шаблон, в окно — полный текст.
TECH_LINE = '{"id": 1, "items": [1, 2, 3]}'
TECH_DUMP = TECH_LINE + "\nфайл.txt 100\nвторой.txt 200\nтретий.txt 300"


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
    """Ход целиком: те же метки, что поставит main.py."""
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


def stub_kara():
    """Заглушка Кары для путей озвучки: окно, синтез и звук подменены."""
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara.settings = {"tts_volume": 0.0}
    kara.bridge = mock.Mock()
    kara.bridge.send = mock.AsyncMock()
    kara._details_shown = False
    kara._told_about_fallback = True
    kara._turn_timer = None
    kara.sent = []
    kara.said = []

    async def send(payload):
        kara.sent.append(payload)

    async def idle(*args, **kwargs):
        return None

    class StubTts:
        used_fallback = False

        async def synth_cued(self, text):
            kara.said.append(text)
            return "ответ.mp3", []

    kara._send = send
    kara._idle = idle
    kara.tts = StubTts()
    return kara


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
    """Тёплый синтез: прогрев сеанса холостой фразой (без заполняющей реакции)."""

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

    def test_warmup_warms_synthesis(self):
        engine = self.engine()
        calls = self.patch_synth(engine)

        ok = asyncio.run(engine.warmup())

        self.assertTrue(ok)
        self.assertEqual([text for text, _prefix in calls], [tts.WARMUP_TEXT])
        # Холостую фразу никто не слышит: файл сразу удаляется.
        leftovers = [name for name in os.listdir(self.tempdir) if name.endswith(".mp3")]
        self.assertEqual(leftovers, [])

    def test_warmup_is_idempotent(self):
        engine = self.engine()
        calls = self.patch_synth(engine)

        asyncio.run(engine.warmup())
        asyncio.run(engine.warmup())

        self.assertEqual(len(calls), 1, "повторный прогрев снова ходил в синтез")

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
            # Прогрев не бросает исключение и честно говорит «не удался».
            self.assertFalse(asyncio.run(engine.warmup()))

            # Сервис вернулся — следующий прогрев доводит дело до конца.
            self.assertTrue(asyncio.run(engine.warmup()))

        self.assertEqual(calls.count(tts.WARMUP_TEXT), 2)

    def test_no_filler_api_left(self):
        """Заполняющей реакции нет ни в движке синтеза, ни в ядре: откатили."""
        self.assertFalse(hasattr(tts, "FILLER_TEXT"))
        self.assertFalse(hasattr(tts, "FILLER_DELAY"))
        self.assertFalse(hasattr(tts.Tts, "filler_path"))
        self.assertFalse(hasattr(tts.Tts, "drop_filler"))
        self.assertFalse(hasattr(main_mod.Kara, "play_filler"))
        self.assertFalse(hasattr(main_mod, "FILLER_TEXT"))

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

    def test_public_synth_sites_are_only_speak(self):
        """Страж: синтез речи Кары зовут только из speak(); прогрев — не речь Кары.

        Проверяем по исходникам ядра: `.synth_cued(` встречается только в main.py
        (внутри speak), а прогрев идёт через внутренний воркер.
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


class SpeakAudioTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Озвучка: один стоп на ход, метки этапов, отмена глушит звук."""

    async def test_speak_stops_audio_once(self):
        """Один audio.stop() на ход — инвариант, закреплённый проверками."""
        kara = stub_kara()
        stops = []
        with mock.patch.object(main_mod.audio, "stop", lambda: stops.append(1)):
            with mock.patch.object(main_mod.audio, "play", lambda *a, **k: None):
                await kara.speak(SHORT_ANSWER)

        self.assertEqual(len(stops), 1, "стоп должен быть ровно один")
        self.assertEqual(kara.said, [SHORT_ANSWER])

    async def test_speak_puts_timer_marks(self):
        """speak() ставит синтез, первый звук и конец воспроизведения."""
        kara = stub_kara()
        clock = FakeClock()
        timer = speech.TurnTimer(clock=clock).start("голос")
        kara._turn_timer = timer

        async def synth(_text):
            clock.tick(0.90)  # синтез занял 0.90 с
            return "ответ.mp3", []

        def play(_path, _volume):
            clock.tick(2.00)  # воспроизведение заняло 2.00 с

        kara.tts.synth_cued = synth
        clock.tick(0.10)
        timer.mark("llm_done")
        with mock.patch.object(main_mod.audio, "stop", lambda: None):
            with mock.patch.object(main_mod.audio, "play", play):
                await kara.speak("Доброе утро")

        line = timer.line()
        self.assertIn("синтез 0.90 с", line)
        self.assertIn("воспроизведение 2.00 с", line)
        self.assertIn("до первого звука 1.00 с", line)
        self.assertIn("(11 симв.)", line)

    async def test_barge_in_silences_audio_and_cancels_turn(self):
        """«Стоп!»/barge-in глушит звук немедленно и отменяет ход."""
        kara = stub_kara()
        started = asyncio.Event()

        async def long_turn():
            started.set()
            await asyncio.sleep(30)

        turn = asyncio.ensure_future(long_turn())
        kara._turn = turn
        await started.wait()

        stopped = []
        with mock.patch.object(main_mod.audio, "stop", lambda: stopped.append(1)):
            await kara.barge_in()

        self.assertTrue(turn.cancelled())
        self.assertEqual(len(stopped), 1)
        self.assertIsNone(kara._turn)


class AnswerSpokenInFullTests(KaraTestCase, unittest.TestCase):
    """Вслух идёт тот же ответ, что в окне: нарезки и «тихой» части нет."""

    def test_long_answer_is_spoken_in_full(self):
        self.assertGreater(len(LONG_ANSWER), 600, "ответ должен быть длинным")

        spoken, details = speech.speech_ready(LONG_ANSWER)

        self.assertEqual(spoken, LONG_ANSWER, "длинный ответ нарезан")
        self.assertEqual(details, "", "для длинного ответа карточка не нужна")

    def test_short_answer_untouched(self):
        self.assertEqual(speech.speech_ready(SHORT_ANSWER), (SHORT_ANSWER, ""))

    def test_no_voice_budget_left(self):
        """Бюджет голоса и нарезку откатили — их в модуле быть не должно."""
        self.assertFalse(hasattr(speech, "VOICE_MAX_CHARS"))
        self.assertFalse(hasattr(speech, "VOICE_MAX_SENTENCES"))
        self.assertFalse(hasattr(speech, "shorten_for_voice"))
        self.assertFalse(hasattr(speech, "split_sentences"))

    def test_technical_answer_still_muted(self):
        spoken, details = speech.speech_ready(TECH_LINE)
        self.assertTrue(speech.looks_like_template(spoken), spoken)
        self.assertEqual(details, TECH_LINE)

    def test_technical_dump_still_muted(self):
        spoken, details = speech.speech_ready(TECH_DUMP)
        self.assertTrue(speech.looks_like_template(spoken), spoken)
        self.assertEqual(details, TECH_DUMP)

    def test_service_label_untouched(self):
        label_talk = "Вижу: двадцать три десять, метка работает как надо."
        self.assertEqual(speech.strip_label_remarks(label_talk), speech.LABEL_TEMPLATE)
        self.assertEqual(
            speech.strip_label_remarks(label_talk, asked_when=True), label_talk
        )

    def test_now_line_untouched(self):
        now_line = "Сейчас: суббота, 7 ноября 2026, 20:26 (UTC+03:00)."
        self.assertEqual(speech.speech_ready(now_line), (now_line, ""))


class AnswerSpeakTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Через speak(): длинный ответ звучит целиком и карточки не шлёт."""

    async def speak(self, kara, text):
        with mock.patch.object(main_mod.audio, "stop", lambda: None):
            with mock.patch.object(main_mod.audio, "play", lambda *a, **k: None):
                await kara.speak(text)

    def shows(self, kara):
        return [item for item in kara.sent if item.get("type") == "chat_show"]

    async def test_long_answer_spoken_in_full_without_card(self):
        kara = stub_kara()
        await self.speak(kara, LONG_ANSWER)

        self.assertEqual(kara.said, [LONG_ANSWER])
        self.assertEqual(self.shows(kara), [], "длинному ответу карточка не нужна")

    async def test_technical_answer_gets_details_card(self):
        kara = stub_kara()
        await self.speak(kara, TECH_LINE)

        self.assertTrue(speech.looks_like_template(kara.said[0]))
        shows = self.shows(kara)
        self.assertEqual(len(shows), 1)
        self.assertEqual(shows[0]["title"], "Подробности")
        self.assertEqual(shows[0]["text"], TECH_LINE)


class TechnicalNegativeControlTests(KaraTestCase, unittest.TestCase):
    """Негативный контроль: без технического фильтра мусор читается вслух."""

    def test_without_technical_filter_dump_is_spoken(self):
        # Технику теперь режут два слоя: классификатор строк И вырезание
        # инлайнового кода/разметки. Негативный контроль снимает оба.
        with mock.patch.object(speech, "_line_is_technical", lambda line: False), \
                mock.patch.object(speech, "_whole_text_is_structured", lambda text: False), \
                mock.patch.object(speech, "_listing_indexes", lambda lines: set()), \
                mock.patch.object(speech, "strip_inline_code", lambda text: text):
            spoken, details = speech.speech_ready(TECH_DUMP)

        self.assertFalse(speech.looks_like_template(spoken), "негативная проверка не сработала")
        self.assertIn('"id"', spoken)
        self.assertIn("файл.txt 100", spoken)
        self.assertEqual(details, "")
        with self.assertRaises(AssertionError):
            # Ровно то утверждение, которое проверяют основные тесты: без фильтра
            # оно падает — значит тесты не пустые.
            self.assertNotIn('"id"', spoken)


if __name__ == "__main__":
    unittest.main()
