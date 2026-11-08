"""Потоковый синтез речи (task-54).

Герметично: сеть и звук подменены. MP3-байты вшиты в файл (реальные, кусок
фразы из edge-tts), поэтому проверяется и настоящий декодер PyAV.
"""

import asyncio
import base64
import unittest
from unittest import mock

import numpy

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import main as main_mod
from core import speech, tts

#: Реальный кусок mp3 от edge-tts (2,6 КБ ≈ 0,43 с, 24 кГц): нужен, чтобы
#: проверять настоящий инкрементальный декодер, а не заглушку.
MP3 = base64.b64decode("//NkxAAAAANIAAAAAExBTUVVVVVMQU1FMy4xMDBVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVV//NkxHwAAANIAAAAAFVVVVVVVVVMQU1FMy4xMDBVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVV//NkxHwAAANIAAAAAFVVVVVVVVXwDmwFmngZkWBtQfhpAARf8Bl4jUA4/+BKYsIWzC5f/jMht4c8c0Lq//w+45oeuLeTInf//Nh/FLlssjJmn//5DyJjsJs3GgT5cE+f///kXLgohJkED6EKLgEaFsZgWD/////LZBBoFYcAthsQQbBPDMCiFYXANA2///////NkxHwAAANIAUAAAP/8nCEJoXALYbDgHgvC4B2GRBC0ZEQPGREJQLQlqkiqy0nEomiClw4IOeZ28TWoegd/JmGY5E9yqqCQycaJMEs0QaIWiJxPr03LI0MlirRIuqgljMMXExmRMQj9NJyyHtyb8adrTLb0NmZlFUJt6BOFM43JBPWEc5RVpDNiNRau1J2g//NkxP8l/DnIAZSYAC8Ec0CMuUTZpG65sRTvsJTRXqODxXHWlrppS11EyraNDpGVRRHKIPIxNy83yfOGdaKJZLDuKm4K4/bII8gTQvs6iieOGGWnHljDlmKOa05DJdZbolkKFhGQN02+oOlBfV9M0lKMyRuoH5oKPMEYRsgFgfXclr73a+u3LCWlGQJr7ra7//NkxOo0ZDokNZlIAJnkcF73Racpu6Oet8VbLD0J0kTKmGWssglWNk2KeITftXvRI+flJtN/t8Pemu8W61rf/jaeWaz38s4Uzjg9eljJVX+NPNV12fxVpRyus9+plrD9VQhav/5jRDFlDuSCU1KG1hljrXfx73LtvLWG88q3hrTTkhzQGPbJfTpiE7+whhcQ//NkxJsayDowC9gYAdoREaorD5m7Jx/hb7rQU8YyMN4ObyjEQ4Ompmaz3RfKYxWPe6ncIfJ9E8hyRz7q86Td5OXeOXNtRzx3z73KnGb5r/5+0z87v63/+37s1a+f///8yeze8iEM6gt7+u4XfLvrgO/8gNTaBHZJpdNoNdqLQJJAEyiocQyw4XTOnmMaeNfI//NkxLIlO6I49VgwAWLgaD/X+/AiLNcVqhsG8BnIGkIYL6h3mh0gQbkBRYuQAK90EFitRxi3EyZCWA3YA08MCBaZUtM1NxziAkuMsO0kwxmHsBZQAwMlBBD+SRrUzuA0sagpQaZDCCFJ1qWpVJSmU5okmeRFaDgIYKAFwECEFDQUB//bt+Wi+MwakXHAUSDm//NkxKA11DqmX5mYAqRdIk/////8uGhMHifJAgZEyyQdyfSJwtkU/qU3//+q3/yoTBEHIIYkTHYUyDl0n5PuxfTl8+eqggACaagUAMOC03ZyC0BqvSmAByZDzhj88mmgCYYL5qYJGDiAZiDpg0QAoAmHgS/gkn26A2cEnADEP1DtB/At/GyI7Jwti0jLDJkQ//NkxEsvwp54VZyQABjRqOXSSHQBgIoEc4PTDfCDCbSobkHNg9YniJk8TY5gy4iIwCyYmpmL8iKzQ8aEImo3Iiy6lmbVaKb1UbJLWRJE1SOKSOkaWy6jaqYFtJWXklJJKS6K////5kpJ0j51SzUSrdlTvd/LDAoDQNHSs6CtFX/rMAHWbUCMBYCUBAJFI46F//NkxA8gmbZwX91AAPMXAzMFgBFQLMuxeMHgVDgJLumDwhGA4AI5YmAoAIi00IFADkLssxEAAsGa0oZWiRBEWrCYss1w8EpIwPYtw9a1RV7Vaa4OLTGls5xLMVft8ztfHOzMvwxTMLSKqUf5U6mul4TYNaGjAKpg0slMZUSt/2VVH70DBEPTBMEgQCZgizx1//NkxA8g8kZYFV1YAEEWYCCUHBACTXGiwIgGGgdKgUGKAZgIHHTQOMmgdFgYU2aWTAMyeQo7lrmp3CeMTr0x9Om5LASGswD4Npa46TX6JcXQrc9x8NjY0610Xb4bbXVEuu5v/m5iN0/N95oy3tl8//9////N72V8Vdm50CVGVneqTZHs9rtdpsxIJBaLBYBT//NkxA4gS+r+X49oA/h3xw0tmIQlYGEQ58XxWIlkUQ1bGibuS6hYjLBZ63IZIGiA5lGpo/oJopoJoD3S/2snPkmaEicS/uq25k5qiicb/26dkCkukPRA2Ov/+1v+tkdak3ZTf//ZTWf/pLpmhqYJ/pI///////6Bo33XWyjcUK6qQAXxizCUu3qkGl+s+YtJ//NkxA8hK/7GL9lQAS9L84p/mvGYwQ9W8gUAdN2rKAhvbdNzQfheqVJEJheTl3JyNDSUCwQBCPgvhEKpU81KWR7udqdRWJ7pTt1fo3PpPvICRND898+anNZaHmf//////SYmf1/5/b/T///M6n3LHnueYfKISFGNJzHUjJzxPFerWj3DCAK6ejdCqD2r5BIA//NkxA0ccS7NlgvWGN1mcT5QhQvH4PspuuE4hkKJFTl28p+Vb+Cy7QDIucuw3OXzFalbOF7pF6/atRZseFKttbgoOkSokaJQKQU4Qg2HAsKyhfElP0OUFFHpKE9Fxa8gba3MO/+5pA0wWNnjwlMuza+5MykQBiL2X6/4yfALfG5RSiVMI9xrPbMnYx5psSz2//NkxB4c8era3nsGcM2Sz2FYsevzw2gQHizWXYcGqMtO1pUM4KpigQk1VD8m+f+X2U+H+jy/z3QiKIdg1ZIfy6gHef//1vioqHwwWMB8qLigfIJQn/+/ZBUFRLAoCBp4CKCRiUgpJtdvv9Z4lvzvWdxEmpp8w1DF8NifZY04zbID2123dxnhDWOdt/dq2KZj//NkxC0cszbWHnmE9HOxIbXZJ1FkdhsqHzHQiI+8639UZGaiWbXmLMHR2BKqrpZQdlDFLImjNTo3///vUrO6Ppaq91UGwkNP/az/8giQuGMJC7nMNEhMtm+2orUFoEtrgFHS9fDwnNxJtsJGGHhy6pnwz3FChYAHZ6vu2/FvHJVHYLoFFA6CAFJsvU+fP/5n//NkxD0dClbKHnmGOCNnYZrJ5aH/Gek2q5S90MY6ajvk4jEhAUYAFIIeqqsjDSH7Q2sBEiSBUBeWim38XVCqWveMUokqx04DAhRya1RN68D6S0EYIiK0NHSQhNqypjFAma0ENVUmkaCMrs6x1Q9JCoNJzfmItlrmpkVFTjnafuqreo0ZateJ45Dslufq/r+d//NkxEsdCjI=")


class FakeCommunicate:
    """Подмена edge_tts.Communicate: отдаёт заранее заданные чанки.

    ``served`` считает, сколько чанков сервис уже отдал — по нему видно, что
    мы не вычитываем весь поток перед первым звуком.
    """

    chunks = []
    instances = 0
    served = 0
    error_after = None

    def __init__(self, text, voice, boundary=None):
        self.text = text
        self.voice = voice
        self.boundary = boundary
        FakeCommunicate.instances += 1

    async def stream(self):
        for index, item in enumerate(FakeCommunicate.chunks):
            if FakeCommunicate.error_after is not None and index >= FakeCommunicate.error_after:
                raise RuntimeError("сеть отвалилась")
            FakeCommunicate.served += 1
            yield item

    @classmethod
    def reset(cls, chunks, error_after=None):
        cls.chunks = chunks
        cls.instances = 0
        cls.served = 0
        cls.error_after = error_after


def audio_chunk():
    return {"type": "audio", "data": MP3}


def word_chunk(text="привет", offset=1234567, duration=5000000):
    return {"type": "WordBoundary", "offset": offset, "duration": duration, "text": text}


def three_chunks():
    """Три куска mp3: первый содержит готовые кадры (иначе декодеру нечего дать)."""
    return [
        {"type": "audio", "data": MP3[:1200]},
        {"type": "audio", "data": MP3[1200:2000]},
        {"type": "audio", "data": MP3[2000:]},
    ]


async def collect(agen):
    return [item async for item in agen]


class StreamSynthTests(KaraTestCase, unittest.TestCase):
    """Поток синтеза: куски по мере прихода, слова для липсинка, повторы."""

    def engine(self):
        return tts.Tts("ru-RU-SvetlanaNeural")

    def patch(self, chunks, error_after=None):
        FakeCommunicate.reset(chunks, error_after=error_after)
        patcher = mock.patch.object(tts.edge_tts, "Communicate", FakeCommunicate)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_stream_decodes_mp3_into_pcm(self):
        self.patch(three_chunks())
        engine = self.engine()

        got = asyncio.run(collect(engine.synth_stream("Привет")))

        self.assertTrue(got, "поток не дал ни одного куска PCM")
        total = sum(len(pcm) for pcm, _rate in got)
        self.assertGreater(total, 5000, "декодер отдал слишком мало сэмплов")
        self.assertEqual({rate for _pcm, rate in got}, {24000})
        self.assertEqual({str(pcm.dtype) for pcm, _rate in got}, {"float32"})
        # float32 в диапазоне [-1, 1], а не сырые int16
        self.assertLessEqual(float(numpy.abs(got[0][0]).max()), 1.0)

    def test_first_chunk_does_not_wait_for_the_rest(self):
        """Первый звук берётся из первого куска, а не после всего потока."""
        self.patch(three_chunks())
        engine = self.engine()

        async def go():
            agen = engine.synth_stream("Привет")
            first = await agen.__anext__()
            served = FakeCommunicate.served
            await agen.aclose()
            return first, served

        first, served = asyncio.run(go())

        self.assertIsNotNone(first)
        self.assertLess(served, 3, "поток вычитан целиком до первого звука")
        self.assertEqual(served, 1, "звук должен прийти с первого куска")

    def test_empty_stream_is_retried_then_gives_up(self):
        self.patch([])  # сервис не прислал ни байта
        engine = self.engine()

        got = asyncio.run(collect(engine.synth_stream("Привет")))

        self.assertEqual(got, [])
        self.assertEqual(
            FakeCommunicate.instances, tts.ATTEMPTS, "пустой поток надо повторить"
        )

    def test_break_after_audio_marks_stream_broken(self):
        self.patch(three_chunks(), error_after=1)  # звук был, потом обрыв
        engine = self.engine()

        got = asyncio.run(collect(engine.synth_stream("Привет")))

        self.assertTrue(got, "то, что успело прийти, терять нельзя")
        self.assertTrue(engine.last_stream_broken, "обрыв после звука должен быть заметен")
        self.assertEqual(FakeCommunicate.instances, 1, "после звука повторять нельзя — будет дубль")

    def test_break_before_audio_is_retried(self):
        self.patch([{"type": "audio", "data": b""}], error_after=0)
        engine = self.engine()

        got = asyncio.run(collect(engine.synth_stream("Привет")))

        self.assertEqual(got, [])
        self.assertEqual(FakeCommunicate.instances, tts.ATTEMPTS)

    def test_words_are_collected_for_lip_sync(self):
        self.patch([word_chunk("привет", 1234567, 5000000)] + three_chunks())
        engine = self.engine()

        asyncio.run(collect(engine.synth_stream("Привет")))

        self.assertEqual(
            engine.last_stream_words, [{"t": 0.123, "d": 0.5, "w": "привет"}]
        )

    def test_empty_text_is_an_error(self):
        self.patch(three_chunks())
        engine = self.engine()
        with self.assertRaises(ValueError):
            asyncio.run(collect(engine.synth_stream("   ")))


class FakePlayer:
    """Подмена audio.StreamPlayer: куски копятся, первый звук — сразу."""

    instances = []

    def __init__(self, volume=1.0, on_first_audio=None):
        self.volume = volume
        self.on_first_audio = on_first_audio
        self.feeds = []
        self.wrote_any = False
        self.played_seconds = 0.0
        self.error = None
        self.closed = False
        FakePlayer.instances.append(self)

    def feed(self, pcm, rate):
        self.feeds.append((len(pcm), int(rate)))
        self.wrote_any = True
        self.played_seconds += len(pcm) / float(rate)
        if len(self.feeds) == 1 and self.on_first_audio is not None:
            self.on_first_audio()

    def close(self, timeout=600.0):
        self.closed = True


def pcm(seconds, rate=24000):
    return numpy.full(int(rate * seconds), 0.1, dtype="float32")


class SpeakStreamingTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """speak(): поток вперёд, файловый путь — запасной."""

    def stub_kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = {"tts_volume": 0.0}
        kara.bridge = mock.Mock()
        kara.bridge.send = mock.AsyncMock()
        kara._details_shown = False
        kara._told_about_fallback = True
        kara.sent = []
        kara.said = []
        kara.order = []

        async def send(payload):
            kara.sent.append(payload)

        async def idle():
            return None

        kara._send = send
        kara._idle = idle
        return kara

    def stub_tts(self, kara, word_batches=(3, 3), broken=False, chunk_seconds=0.2):
        """Заглушка движка: куски потока и слова, приходящие вместе с ними.

        ``word_batches`` — сколько НОВЫХ слов приходит с каждым куском: у
        edge-tts WordBoundary идёт вперемешку с аудио, поэтому слова набегают
        постепенно.
        """

        class StubTts:
            used_fallback = False

            def __init__(self):
                self.cued = 0
                self.last_stream_words = []
                self.last_stream_broken = broken

            async def synth_stream(self, text):
                index = 0
                for count in word_batches:
                    for _ in range(count):
                        index += 1
                        self.last_stream_words.append(
                            {"t": round(0.6 * index, 3), "d": 0.5, "w": "слово%d" % index}
                        )
                    kara.order.append("кусок")
                    yield pcm(chunk_seconds), 24000
                kara.order.append("поток-конец")

            async def synth_cued(self, text):
                self.cued += 1
                kara.order.append("файл")
                return "файл.mp3", [{"t": 0.1, "d": 0.2, "w": "файл-слово"}]

        kara.tts = StubTts()
        return kara.tts

    def states(self, kara):
        return [
            call.args[0]
            for call in kara.bridge.send.await_args_list
            if call.args and call.args[0].get("type") == "state"
        ]

    async def speak_stream(self, kara, text="Проверила — обновлений нет"):
        with mock.patch.object(main_mod.audio, "StreamPlayer", FakePlayer):
            await kara.speak(text)
        await asyncio.sleep(0)

    async def test_speak_streams_without_downloading_the_file(self):
        kara = self.stub_kara()
        stub = self.stub_tts(kara)
        timer = speech.TurnTimer().start("голос")
        kara._turn_timer = timer
        FakePlayer.instances = []

        await self.speak_stream(kara)

        self.assertEqual(stub.cued, 0, "файл качать не должны: сыграли потоком")
        self.assertEqual(kara.order, ["кусок", "кусок", "поток-конец"])
        player = FakePlayer.instances[-1]
        self.assertTrue(player.closed)
        self.assertEqual(len(player.feeds), 2)
        # Мгновенный старт не пострадал: метка на первом звуке.
        self.assertIsNotNone(timer.at("first_audio"))
        self.assertLessEqual(timer.at("first_audio"), timer.at("play_done"))

    async def test_first_message_arms_and_later_ones_append(self):
        """Первое сообщение — как раньше (якорит речь), дальше — только append."""
        kara = self.stub_kara()
        self.stub_tts(kara, word_batches=(3, 3, 3))

        await self.speak_stream(kara)

        states = self.states(kara)
        self.assertGreaterEqual(len(states), 2, "порций слов должно быть несколько")
        self.assertNotIn("append", states[0], "первое сообщение — прежнее поведение")
        for state in states[1:]:
            self.assertIs(state.get("append"), True, "досылка обязана быть append")

    async def test_long_phrase_gets_several_word_updates(self):
        kara = self.stub_kara()
        self.stub_tts(kara, word_batches=(3, 3, 3, 3))  # 12 слов

        await self.speak_stream(kara)

        states = self.states(kara)
        self.assertGreater(len(states), 1, "на длинной фразе нужно несколько обновлений")

    async def test_word_portions_are_complete_without_gaps_or_duplicates(self):
        kara = self.stub_kara()
        stub = self.stub_tts(kara, word_batches=(3, 1, 2, 3, 1))  # 10 слов, рвано

        await self.speak_stream(kara)

        words = [word for state in self.states(kara) for word in state["words"]]
        self.assertEqual(words, stub.last_stream_words, "слова обязаны дойти все и по порядку")
        times = [word["t"] for word in words]
        self.assertEqual(times, sorted(times), "порции должны идти по возрастанию")
        self.assertEqual(len(set(times)), len(times), "в порциях не должно быть дублей")

    async def test_portions_are_three_words_at_a_time(self):
        """Порция — 3 слова (обоснование: ~1 с речи вперёд по таймлайну)."""
        kara = self.stub_kara()
        self.stub_tts(kara, word_batches=(3, 3, 3), chunk_seconds=0.05)

        await self.speak_stream(kara)

        sizes = [len(state["words"]) for state in self.states(kara)]
        self.assertEqual(sizes, [3, 3, 3], "порции должны быть по три слова")

    async def test_remainder_is_sent_at_the_end_of_the_stream(self):
        kara = self.stub_kara()
        self.stub_tts(kara, word_batches=(3, 1, 1), chunk_seconds=0.05)  # 5 слов

        await self.speak_stream(kara)

        sizes = [len(state["words"]) for state in self.states(kara)]
        self.assertEqual(sizes, [3, 2], "остаток досылается одной порцией в конце")

    async def test_empty_stream_falls_back_to_file_path(self):
        kara = self.stub_kara()
        stub = self.stub_tts(kara, word_batches=())
        played = []

        with mock.patch.object(main_mod.audio, "StreamPlayer", FakePlayer), \
                mock.patch.object(main_mod.audio, "play", lambda *a: played.append(a)), \
                mock.patch.object(main_mod.audio, "stop", lambda: None):
            await kara.speak("Проверила — обновлений нет")

        self.assertEqual(stub.cued, 1, "пустой поток — откат на файл")
        self.assertEqual(len(played), 1)
        self.assertEqual(len(played[0]), 2, "играем файл с начала, без пропуска")

    async def test_fallback_sends_one_full_message_without_append(self):
        """Откат на файл: одно сообщение с полным списком, без append."""
        kara = self.stub_kara()
        self.stub_tts(kara, word_batches=())

        with mock.patch.object(main_mod.audio, "StreamPlayer", FakePlayer), \
                mock.patch.object(main_mod.audio, "play", lambda *a: None), \
                mock.patch.object(main_mod.audio, "stop", lambda: None):
            await kara.speak("Проверила — обновлений нет")

        states = self.states(kara)
        self.assertEqual(len(states), 1, "при откате — ровно одно сообщение")
        self.assertNotIn("append", states[0])
        self.assertEqual(states[0]["words"], [{"t": 0.1, "d": 0.2, "w": "файл-слово"}])

    async def test_partial_stream_plays_only_the_remainder(self):
        kara = self.stub_kara()
        stub = self.stub_tts(kara, broken=True)  # два куска, потом «обрыв»
        played = []

        with mock.patch.object(main_mod.audio, "StreamPlayer", FakePlayer), \
                mock.patch.object(main_mod.audio, "play", lambda *a: played.append(a)), \
                mock.patch.object(main_mod.audio, "stop", lambda: None):
            await kara.speak("Проверила — обновлений нет")

        self.assertEqual(stub.cued, 1, "остаток берём из файла")
        self.assertEqual(len(played), 1)
        # Уже сыгранное не повторяем: пропуск равен тому, что ушло в устройство.
        self.assertAlmostEqual(played[0][2], 0.4, delta=0.01)

    async def test_cancelled_turn_sends_no_more_portions(self):
        """«Стоп!»/barge-in: досылка слов прекращается немедленно."""
        kara = self.stub_kara()
        started = asyncio.Event()

        class SlowTts:
            used_fallback = False
            last_stream_broken = False
            last_stream_words = [{"t": 0.1, "d": 0.2, "w": "раз"}]

            def __init__(self):
                self.cued = 0

            async def synth_stream(self, text):
                yield pcm(0.2), 24000
                started.set()
                await asyncio.sleep(30)
                yield pcm(0.2), 24000

            async def synth_cued(self, text):
                self.cued += 1
                return "файл.mp3", []

        kara.tts = SlowTts()
        with mock.patch.object(main_mod.audio, "StreamPlayer", FakePlayer):
            task = asyncio.ensure_future(kara.speak("длинная фраза"))
            await started.wait()
            before = len(self.states(kara))
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.assertGreaterEqual(before, 1, "первое сообщение должно успеть уйти")
        self.assertEqual(len(self.states(kara)), before, "после отмены порций быть не должно")

    async def test_negative_control_single_message_at_start(self):
        """Негативный контроль: со «одним сообщением в начале» порций нет.

        Показываем, что тест на несколько обновлений не пустой: если досылку
        отключить (как было до правки), он падает.
        """
        kara = self.stub_kara()
        self.stub_tts(kara, word_batches=(3, 3, 3))
        original = main_mod.send_talking

        async def only_first(bridge, spoken, words, append, at=None):
            if append:
                return
            await original(bridge, spoken, words, append, at=at)

        with mock.patch.object(main_mod, "send_talking", only_first):
            await self.speak_stream(kara)

        states = self.states(kara)
        self.assertEqual(len(states), 1)
        with self.assertRaises(AssertionError):
            self.assertGreater(len(states), 1, "порций должно быть больше одной")

    async def test_negative_control_file_path_waits_for_the_whole_file(self):
        """Без потока звук начинается только после всего файла — ровно то, что чиним."""
        kara = self.stub_kara()
        self.stub_tts(kara, word_batches=())
        kara._stream_speak = mock.AsyncMock(return_value=("none", 0.0))

        with mock.patch.object(main_mod.audio, "play", lambda *a: kara.order.append("звук")), \
                mock.patch.object(main_mod.audio, "stop", lambda: None):
            await kara.speak("Проверила — обновлений нет")

        self.assertEqual(kara.order, ["файл", "звук"])

if __name__ == "__main__":
    unittest.main()
