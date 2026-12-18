# -*- coding: utf-8 -*-
"""«Голос падает» 18.12.2026: эмодзи/знаки и калибровка темпа в службе клона.

Живой случай: ответы, кончавшиеся «🌿», роняли локальный голос. RUAccent вырезает
эмодзи и «пустые» знаки в пустую строку — F5 получал пустой текст, infer_process
возвращал None, и служба падала на len(audio) с 500. Ядро уходило на запасной
(встроенный) голос Windows — владелец слышал «голос падает».

Вторая находка: проверка темпа считала «быстрой» почти каждую фразу (замер был
занижен: 10 знаков/с вместо реальных 15,4–16,5) и синтезировала её дважды —
ответ звучал с провалами.
"""

import atexit
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import numpy

ROOT = Path(__file__).resolve().parents[1]

#: Каталог компонента — ТОЛЬКО временный, и строго до импорта службы.
_RUN_DIR = Path(tempfile.mkdtemp(prefix="kara_empty_test_"))
(_RUN_DIR / "voice").mkdir(parents=True, exist_ok=True)
(_RUN_DIR / "token.txt").write_text("test-token", encoding="utf-8")
os.environ["KARA_LOCAL_VOICE_DIR"] = str(_RUN_DIR)
os.environ["KARA_LOCAL_VOICE_TOKEN_FILE"] = str(_RUN_DIR / "token.txt")
atexit.register(shutil.rmtree, _RUN_DIR, ignore_errors=True)

_LOCAL_DIR = ROOT / "voice-local"
if str(_LOCAL_DIR) not in sys.path:
    sys.path.insert(0, str(_LOCAL_DIR))

import server as service  # noqa: E402  (импорт строго после установки KARA_LOCAL_VOICE_DIR)

os.environ.pop("KARA_LOCAL_VOICE_TOKEN_FILE", None)
os.environ.pop("KARA_LOCAL_VOICE_DIR", None)


class _AccentStub:
    """Как RUAccent: эмодзи и «пустые» знаки вырезает, слова оставляет."""

    def process_all(self, text):
        return "".join(ch for ch in str(text) if ch.isalnum() or ch in " .,!?-—:;()")


class _FakeF5:
    """Подставной F5: «синтезирует» звук нужной длительности и помнит вызовы."""

    def __init__(self, chars_per_second=15.5, rate=24000):
        self.chars_per_second = chars_per_second
        self.rate = rate
        self.calls = []

    def infer(self, **kwargs):
        text = kwargs.get("gen_text") or ""
        self.calls.append(text)
        n = max(1, int(len(text) / self.chars_per_second * self.rate))
        return numpy.zeros(n, dtype="float32"), self.rate, None


def make_engine(fake_f5):
    engine = service.F5Engine.__new__(service.F5Engine)
    engine._lock = threading.RLock()
    engine._f5 = fake_f5
    engine._accent = _AccentStub()
    engine.personal = {}
    engine.normalize_enabled = False
    engine.nfe = 16
    engine.speed = 0.95
    engine.reference_audio = Path("ref.wav")
    engine.reference_text = "эталон"
    engine.last_synth_seconds = None
    engine.last_audio_seconds = None
    engine.last_normalize_seconds = None
    engine.last_accent_seconds = None
    engine.last_text_chars = 0
    engine.last_spoken_text = ""
    return engine


class EmptyTextTests(unittest.TestCase):
    def test_emoji_only_returns_pause_instead_of_error(self):
        f5 = _FakeF5()
        engine = make_engine(f5)
        audio, rate = engine.say("🌿")
        self.assertEqual(rate, service.SAMPLE_RATE)
        self.assertGreater(len(audio), 0, "должна быть короткая пауза, а не исключение")
        self.assertLess(len(audio) / float(rate), 0.5, "пауза короткая")
        self.assertEqual(f5.calls, [], "пустой текст не должен уходить в F5")

    def test_punctuation_or_emoji_with_text_is_synthesized(self):
        f5 = _FakeF5()
        engine = make_engine(f5)
        audio, rate = engine.say("Рада, что пригодилось. 🌿")
        self.assertGreater(len(audio), 0)
        self.assertEqual(len(f5.calls), 1)


class PacingTests(unittest.TestCase):
    def test_normal_tempo_is_synthesized_once(self):
        f5 = _FakeF5(chars_per_second=15.5)
        engine = make_engine(f5)
        text = "я" * 155  # ожидание ~10 с при 15,5 знаков/с
        engine.say(text)
        self.assertEqual(len(f5.calls), 1, "обычный темп не должен синтезироваться дважды")

    def test_fast_tempo_is_retried_once(self):
        f5 = _FakeF5(chars_per_second=24.0)  # в 1,55 раза быстрее обычного
        engine = make_engine(f5)
        engine.say("я" * 155)
        self.assertEqual(len(f5.calls), 2, "«тараторящую» выборку повторяем один раз")

    def test_expectation_follows_speed_setting(self):
        fast = _FakeF5(chars_per_second=15.5 * 1.5 / 0.95)
        engine = make_engine(fast)
        engine.speed = 1.5  # владелец ускорил речь — ожидание тоже короче
        engine.say("я" * 155)
        self.assertEqual(len(fast.calls), 1, "при speed 1.5 темп 25 знаков/с — норма")

    def test_constants_match_measurement(self):
        self.assertGreaterEqual(service.CHARS_PER_SECOND, 14.0,
                                "замер 18.12.2026: 15,4–16,5 знаков/с")
        self.assertLessEqual(service.CHARS_PER_SECOND, 17.0)
        self.assertLess(service.PACING_MIN_SECONDS, 5.0)


if __name__ == "__main__":
    unittest.main()
