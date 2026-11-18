"""Тесты core/voice_id.py: профили голоса, вердикты, приватность, тихий отказ.

Герметично: реальная модель не нужна и не трогается — движок подменяется
FakeEngine с детерминированными векторами. Каталог данных — временный
(KaraTestCase из _kara_testbase), реальный %LOCALAPPDATA%\\Kara не задевается.
"""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import paths, voice_id

#: Метки «голосов»: первое число записи выбирает вектор в FakeEngine.
MARK_OWNER = 0.11
MARK_OTHER = 0.22
MARK_UNSURE = 0.33
MARK_SPARE = 0.44
MARK_SPARE2 = 0.55

#: Угол, дающий косинус ровно 0.52 — между границами по умолчанию 0.45 и 0.60.
_COS_UNSURE = 0.52
_SIN_UNSURE = float(numpy.sqrt(1.0 - _COS_UNSURE ** 2))

#: Детерминированные векторы (dim = 4).
VEC_OWNER = [1.0, 0.0, 0.0, 0.0]
VEC_OTHER = [0.0, 1.0, 0.0, 0.0]
VEC_UNSURE = [_COS_UNSURE, _SIN_UNSURE, 0.0, 0.0]
#: Заметные значения: если вектор утечёт в лог или в текст ошибки — тест поймает.
VEC_AVG_A = [0.1234567, 0.7654321, 0.0, 0.0]
VEC_AVG_B = [0.7654321, 0.1234567, 0.0, 0.0]
VEC_AVG_C = [0.1234567, 0.7654321, 0.0, 0.0]

DEFAULT_TABLE = {
    MARK_OWNER: VEC_OWNER,
    MARK_OTHER: VEC_OTHER,
    MARK_UNSURE: VEC_UNSURE,
    MARK_SPARE: VEC_AVG_A,
    MARK_SPARE2: VEC_AVG_B,
}


class FakeEngine:
    """Движок с заранее заданными векторами: метка в звуке выбирает вектор."""

    name = "fake"
    dim = 4

    def __init__(self, table=None):
        self.table = dict(DEFAULT_TABLE if table is None else table)
        self.calls = []
        self.loads = 0
        self.error = None

    def load(self):
        self.loads += 1

    def embed(self, samples, rate):
        data = numpy.asarray(samples, dtype="float32").reshape(-1)
        self.calls.append((int(data.size), int(rate)))
        if self.error is not None:
            raise self.error
        marker = round(float(data[0]), 3)
        if marker not in self.table:
            raise RuntimeError("нет вектора для метки %s" % marker)
        return numpy.asarray(self.table[marker], dtype="float32")


def voice(marker=MARK_OWNER, seconds=2.0, rate=voice_id.SAMPLE_RATE):
    """Запись «речи»: первый сэмпл — метка, остальное тихий шум."""
    count = max(1, int(seconds * rate))
    data = numpy.full(count, float(marker), dtype="float32")
    data += (0.001 * numpy.sin(numpy.arange(count))).astype("float32")
    return data


def record(marker=MARK_OWNER, seconds=2.0, rate=voice_id.SAMPLE_RATE):
    return (voice(marker, seconds, rate), rate)


def write_profile(folder, name, vector, dim=None, samples=1, extra=None):
    """Кладёт профиль на диск напрямую — как будто его записали раньше."""
    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "name": name,
        "dim": int(dim if dim is not None else len(vector)),
        "vector": [float(value) for value in vector],
        "samples": samples,
        "created": "2026-01-01T00:00:00+03:00",
        "engine": "fake",
    }
    if extra:
        payload.update(extra)
    path = folder / (voice_id._safe_stem(name) + ".json")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class VoiceIdTestCase(KaraTestCase):
    """Общая обвязка: свой каталог данных, чистые кэши движков."""

    def setUp(self):
        super().setUp()
        voice_id.reset_engine_cache()
        voice_id._SHARED.clear()
        self.addCleanup(voice_id.reset_engine_cache)
        self.addCleanup(voice_id._SHARED.clear)

    def make(self, engine=None, enabled=True, data_dir=None):
        return voice_id.VoiceId(
            engine=engine if engine is not None else FakeEngine(),
            enabled=enabled,
            data_dir=self.data if data_dir is None else data_dir,
        )

    @property
    def voice_dir(self):
        return self.data / "voice"


# --- регистрация голоса ---------------------------------------------------


class EnrollTests(VoiceIdTestCase, unittest.TestCase):
    def test_enroll_three_records_creates_profile(self):
        device = self.make()
        text = device.enroll("Хозяин", [record() for _ in range(3)])

        self.assertEqual(text, "Запомнила голос: Хозяин (3 записи)")
        profiles = device.profiles()
        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0]["name"], "Хозяин")
        self.assertEqual(profiles[0]["samples"], 3)
        self.assertTrue(profiles[0]["created"])
        files = sorted(p.name for p in self.voice_dir.glob("*.json"))
        self.assertEqual(files, ["Хозяин.json"])

    def test_enroll_averages_and_normalizes_vectors(self):
        engine = FakeEngine(
            {
                MARK_OWNER: VEC_AVG_A,
                MARK_OTHER: VEC_AVG_B,
                MARK_UNSURE: VEC_AVG_C,
            }
        )
        device = self.make(engine=engine)
        device.enroll("Хозяин", [record(MARK_OWNER), record(MARK_OTHER), record(MARK_UNSURE)])

        stored = json.loads((self.voice_dir / "Хозяин.json").read_text(encoding="utf-8"))
        raw = numpy.asarray(stored["vector"], dtype="float32")
        expected = numpy.mean(
            [numpy.asarray(v, dtype="float32") for v in (VEC_AVG_A, VEC_AVG_B, VEC_AVG_C)],
            axis=0,
        )
        expected = expected / numpy.linalg.norm(expected)
        self.assertEqual(stored["dim"], 4)
        self.assertEqual(stored["samples"], 3)
        self.assertTrue(numpy.allclose(raw, expected, atol=1e-6))
        self.assertAlmostEqual(float(numpy.linalg.norm(raw)), 1.0, places=5)

    def test_single_record_is_allowed(self):
        device = self.make()
        self.assertIn("(1 запись)", device.enroll("Один", [record()]))

    def test_more_than_five_records_refused(self):
        device = self.make()
        with self.assertRaises(voice_id.VoiceIdError) as ctx:
            device.enroll("Много", [record() for _ in range(6)])
        self.assertIn("Слишком много записей", str(ctx.exception))
        self.assertEqual(device.profiles(), [])

    def test_empty_samples_refused(self):
        device = self.make()
        for samples in ([], None):
            with self.assertRaises(voice_id.VoiceIdError):
                device.enroll("Пусто", samples)

    def test_blank_name_refused(self):
        device = self.make()
        for name in ("", "   ", None, "\n\t"):
            with self.assertRaises(voice_id.VoiceIdError) as ctx:
                device.enroll(name, [record()])
            self.assertIn("имя", str(ctx.exception).lower())

    def test_short_record_refused_with_hint(self):
        device = self.make()
        with self.assertRaises(voice_id.VoiceIdError) as ctx:
            device.enroll("Короткий", [record(seconds=0.5)])
        text = str(ctx.exception)
        self.assertIn("короткая", text)
        self.assertIn("1.0", text)
        self.assertEqual(device.profiles(), [])

    def test_wrong_sample_shape_refused(self):
        device = self.make()
        with self.assertRaises(voice_id.VoiceIdError):
            device.enroll("Кривой", [voice()])  # без частоты

    def test_sixth_new_profile_refused(self):
        device = self.make()
        for index in range(voice_id.MAX_PROFILES):
            device.enroll("Гость %d" % index, [record()])
        self.assertEqual(len(device.profiles()), voice_id.MAX_PROFILES)

        with self.assertRaises(voice_id.VoiceIdError) as ctx:
            device.enroll("Лишний", [record()])
        self.assertIn("предел", str(ctx.exception))
        self.assertEqual(len(device.profiles()), voice_id.MAX_PROFILES)

    def test_overwrite_existing_name_at_limit_is_allowed(self):
        device = self.make()
        for index in range(voice_id.MAX_PROFILES):
            device.enroll("Гость %d" % index, [record()])
        text = device.enroll("Гость 0", [record(), record(), record()])

        self.assertIn("(3 записи)", text)
        profiles = {item["name"]: item["samples"] for item in device.profiles()}
        self.assertEqual(len(profiles), voice_id.MAX_PROFILES)
        self.assertEqual(profiles["Гость 0"], 3)

    def test_same_name_overwrites_file_not_adds_profile(self):
        device = self.make()
        device.enroll("Хозяин", [record()])
        first = sorted(p.name for p in self.voice_dir.glob("*.json"))
        device.enroll("Хозяин", [record(), record()])
        second = sorted(p.name for p in self.voice_dir.glob("*.json"))

        self.assertEqual(first, second)
        self.assertEqual(len(device.profiles()), 1)
        self.assertEqual(device.profiles()[0]["samples"], 2)

    def test_name_identity_is_case_insensitive(self):
        device = self.make()
        device.enroll("Хозяин", [record()])
        device.enroll("хозяин", [record(), record()])
        self.assertEqual(len(device.profiles()), 1)

    def test_enroll_without_engine_gives_readable_error(self):
        device = self.make()
        device._engine_error = "Не установлен onnxruntime — распознавание говорящего недоступно."
        with self.assertRaises(voice_id.VoiceIdError) as ctx:
            device.enroll("Хозяин", [record()])
        self.assertIn("onnxruntime", str(ctx.exception))


# --- вердикты -------------------------------------------------------------


class IdentifyTests(VoiceIdTestCase, unittest.TestCase):
    def enrolled(self, engine=None):
        device = self.make(engine=engine)
        device.enroll("Хозяин", [record(MARK_OWNER) for _ in range(3)])
        return device

    def test_owner_other_unsure(self):
        device = self.enrolled()

        owner = device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
        self.assertEqual(owner.verdict, voice_id.VERDICT_OWNER)
        self.assertEqual(owner.name, "Хозяин")
        self.assertAlmostEqual(owner.score, 1.0, places=4)

        other = device.identify(voice(MARK_OTHER), voice_id.SAMPLE_RATE)
        self.assertEqual(other.verdict, voice_id.VERDICT_OTHER)
        self.assertEqual(other.name, "")
        self.assertAlmostEqual(other.score, 0.0, places=4)

        unsure = device.identify(voice(MARK_UNSURE), voice_id.SAMPLE_RATE)
        self.assertEqual(unsure.verdict, voice_id.VERDICT_UNSURE)
        # «Неуверенно» тоже называет БЛИЖАЙШИЙ профиль — как гипотезу. Раньше имя
        # терялось, и модель не знала, кто говорит, а фактов о двух людях в памяти
        # много: она гадала и путала их (живая жалоба владельца 18.11.2026).
        self.assertEqual(unsure.name, "Хозяин")
        self.assertIn("ближайший профиль", unsure.reason)
        self.assertAlmostEqual(unsure.score, _COS_UNSURE, places=3)

    def test_verdict_reason_has_no_vectors(self):
        device = self.enrolled()
        match = device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
        self.assertIn("Хозяин", match.reason)
        for value in VEC_OWNER:
            self.assertNotIn(repr(value), match.reason)

    def test_no_profiles_is_none_not_other(self):
        device = self.make()
        match = device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertNotEqual(match.verdict, voice_id.VERDICT_OTHER)
        self.assertEqual(match.score, 0.0)
        self.assertIn("Профилей", match.reason)

    def test_no_profiles_with_ignore_others_stays_none(self):
        """Главное правило: без профилей «чужой» не выносим, иначе Кара онемеет."""
        device = self.make()
        device.set_enabled(True)
        for marker in (MARK_OWNER, MARK_OTHER, MARK_UNSURE):
            self.assertEqual(
                device.identify(voice(marker), voice_id.SAMPLE_RATE).verdict,
                voice_id.VERDICT_NONE,
            )

    def test_boundaries_are_inclusive(self):
        device = self.make()
        low, high = device.thresholds()
        self.assertEqual((low, high), (voice_id.DEFAULT_LOW, voice_id.DEFAULT_HIGH))
        self.assertEqual(device._decide(high), voice_id.VERDICT_OWNER)
        self.assertEqual(device._decide(high + 0.0001), voice_id.VERDICT_OWNER)
        self.assertEqual(device._decide(low), voice_id.VERDICT_OTHER)
        self.assertEqual(device._decide(low - 0.0001), voice_id.VERDICT_OTHER)
        self.assertEqual(device._decide((low + high) / 2), voice_id.VERDICT_UNSURE)
        self.assertEqual(device._decide(high - 0.0001), voice_id.VERDICT_UNSURE)

    def test_set_thresholds_changes_verdict(self):
        device = self.enrolled()
        device.set_thresholds(0.9, 0.95)
        self.assertEqual(device.thresholds(), (0.9, 0.95))
        match = device.identify(voice(MARK_UNSURE), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_OTHER)
        device.set_thresholds(0.1, 0.2)
        match = device.identify(voice(MARK_UNSURE), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_OWNER)

    def test_bad_thresholds_refused(self):
        device = self.make()
        for low, high in ((0.8, 0.6), (0.6, 0.6), (-2, 0.5), (0.5, 2), ("a", 0.5), (None, None)):
            with self.assertRaises(voice_id.VoiceIdError):
                device.set_thresholds(low, high)
        self.assertEqual(device.thresholds(), (voice_id.DEFAULT_LOW, voice_id.DEFAULT_HIGH))

    def test_two_profiles_are_told_apart(self):
        engine = FakeEngine({MARK_OWNER: VEC_OWNER, MARK_OTHER: VEC_OTHER})
        device = self.make(engine=engine)
        device.enroll("Хозяин", [record(MARK_OWNER)])
        device.enroll("Гость", [record(MARK_OTHER)])

        first = device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
        second = device.identify(voice(MARK_OTHER), voice_id.SAMPLE_RATE)
        self.assertEqual((first.verdict, first.name), (voice_id.VERDICT_OWNER, "Хозяин"))
        self.assertEqual((second.verdict, second.name), (voice_id.VERDICT_OWNER, "Гость"))

    def test_dim_mismatch_is_none(self):
        write_profile(self.voice_dir, "Старый", [1.0, 0.0, 0.0], dim=3)
        device = self.make()  # движок dim=4
        match = device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertIn("не подходят", match.reason)

    def test_identify_never_raises_on_garbage(self):
        device = self.enrolled()
        bad_inputs = [
            (None, 16000),
            ([], 16000),
            ("не звук", 16000),
            (numpy.array([], dtype="float32"), 16000),
            (voice(), 0),
            (voice(), -5),
            (voice(), None),
            (voice(), "частота"),
            (numpy.full(16000, numpy.nan, dtype="float32"), 16000),
            (numpy.full(16000, numpy.inf, dtype="float32"), 16000),
            (voice(seconds=0.2), 16000),
            (numpy.zeros((16000, 2), dtype="float32"), 16000),
            (numpy.zeros(16000, dtype="float64"), 16000),
        ]
        for samples, rate in bad_inputs:
            with self.subTest(rate=rate, kind=type(samples).__name__):
                match = device.identify(samples, rate)
                self.assertIsInstance(match, voice_id.Match)
                self.assertIn(match.verdict, voice_id.VERDICT_NONE)

    def test_identify_never_raises_when_engine_explodes(self):
        engine = FakeEngine()
        device = self.enrolled(engine=engine)
        engine.error = RuntimeError("движок сломался")  # ломается уже после регистрации
        match = device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertNotIn("сломался", match.reason)

    def test_stereo_is_downmixed(self):
        device = self.enrolled()
        stereo = numpy.stack([voice(MARK_OWNER), voice(MARK_OWNER)], axis=1)
        match = device.identify(stereo, voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_OWNER)

    def test_short_recording_is_none(self):
        device = self.enrolled()
        match = device.identify(voice(MARK_OWNER, seconds=0.4), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertIn("короткая", match.reason)

    def test_model_unavailable_with_profiles_is_none_not_other(self):
        """Профили есть, а модель не поднялась -> «нечем проверять», не «чужой»."""
        write_profile(self.voice_dir, "Хозяин", VEC_OWNER)
        device = voice_id.VoiceId(engine="resemblyzer", data_dir=self.data)
        match = device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertNotEqual(match.verdict, voice_id.VERDICT_OTHER)
        self.assertTrue(match.reason)


# --- выключенный модуль ---------------------------------------------------


class DisabledTests(VoiceIdTestCase, unittest.TestCase):
    def test_disabled_identify_is_none(self):
        device = self.make(enabled=False)
        match = device.identify(voice(), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertIn("выключено", match.reason)
        self.assertFalse(device.enabled)

    def test_disabled_enroll_refused(self):
        device = self.make(enabled=False)
        with self.assertRaises(voice_id.VoiceIdError) as ctx:
            device.enroll("Хозяин", [record()])
        self.assertIn("выключено", str(ctx.exception))
        self.assertFalse(self.voice_dir.exists())

    def test_disabled_is_not_ready_with_reason(self):
        device = self.make(enabled=False)
        self.assertFalse(device.ready)
        self.assertIn("выключено", device.reason)

    def test_disabled_with_profiles_is_none_not_other(self):
        """С выключенным модулем профили есть, но вердикт — «нечем проверять»."""
        write_profile(self.voice_dir, "Хозяин", VEC_OWNER)
        device = self.make(enabled=False)
        self.assertEqual(device.profiles()[0]["name"], "Хозяин")
        match = device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertNotEqual(match.verdict, voice_id.VERDICT_OTHER)

    def test_engine_is_not_touched_while_disabled(self):
        """core-security: при выключенном модуле движок не должен даже импортироваться."""
        device = voice_id.VoiceId(engine="auto", data_dir=self.data, enabled=False)
        with mock.patch.object(voice_id, "_load_engine") as loader:
            loader.side_effect = AssertionError("движок трогать нельзя")
            self.assertFalse(device.ready)
            self.assertTrue(device.reason)
            self.assertEqual(device.identify(voice(), voice_id.SAMPLE_RATE).verdict,
                             voice_id.VERDICT_NONE)
            self.assertEqual(device.profiles(), [])
            with self.assertRaises(voice_id.VoiceIdError):
                device.enroll("Хозяин", [record()])
            self.assertEqual(loader.call_count, 0)

    def test_toggle_back_on(self):
        device = self.make(enabled=False)
        device.set_enabled(True)
        self.assertTrue(device.enabled)
        device.enroll("Хозяин", [record()])
        self.assertEqual(device.identify(voice(), voice_id.SAMPLE_RATE).verdict,
                         voice_id.VERDICT_OWNER)

    def test_forget_works_while_disabled(self):
        """Удаление биометрии не должно зависеть от выключенного переключателя."""
        write_profile(self.voice_dir, "Хозяин", VEC_OWNER)
        device = self.make(enabled=False)
        text = device.forget("Хозяин")
        self.assertIn("Забыла", text)
        self.assertEqual(list(self.voice_dir.glob("*.json")), [])


# --- движок ---------------------------------------------------------------


class EngineTests(VoiceIdTestCase, unittest.TestCase):
    def test_model_loads_once_for_many_checks(self):
        engine = FakeEngine()
        device = self.make(engine=engine)
        device.enroll("Хозяин", [record()])
        for _ in range(5):
            device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
        self.assertEqual(engine.loads, 1)
        self.assertEqual(len(engine.calls), 6)  # 1 регистрация + 5 проверок

    def test_ready_after_engine_loaded(self):
        device = self.make()
        self.assertTrue(device.ready)
        self.assertEqual(device.reason, "")

    def test_unsupported_engine_is_not_ready(self):
        device = voice_id.VoiceId(engine="resemblyzer", data_dir=self.data)
        self.assertFalse(device.ready)
        self.assertIn("не поддерживается", device.reason)
        self.assertEqual(device.identify(voice(), voice_id.SAMPLE_RATE).verdict,
                         voice_id.VERDICT_NONE)
        with self.assertRaises(voice_id.VoiceIdError):
            device.enroll("Хозяин", [record()])

    def test_missing_onnx_module_is_quiet(self):
        """Импорт движка падает -> модуль просто не готов, без исключений."""
        voice_id.reset_engine_cache()
        with mock.patch.dict(sys.modules, {"core.voice_engine_onnx": None}):
            device = voice_id.VoiceId(engine="auto", data_dir=self.data)
            self.assertFalse(device.ready)
            self.assertIn("недоступен", device.reason.lower())
            self.assertEqual(device.identify(voice(), voice_id.SAMPLE_RATE).verdict,
                             voice_id.VERDICT_NONE)
            with self.assertRaises(voice_id.VoiceIdError):
                device.enroll("Хозяин", [record()])

    def test_engine_load_failure_is_quiet(self):
        engine = FakeEngine()

        def boom():
            raise RuntimeError("модель не читается")

        engine.load = boom
        device = self.make(engine=engine)
        self.assertFalse(device.ready)
        # Отказ при загрузке модели векторов содержать не может — показываем текст.
        self.assertIn("модель не читается", device.reason)
        self.assertEqual(device.identify(voice(), voice_id.SAMPLE_RATE).verdict,
                         voice_id.VERDICT_NONE)

    def test_engine_error_text_is_shown_for_engine_errors(self):
        engine = FakeEngine()
        engine.load = lambda: (_ for _ in ()).throw(
            type("EngineError", (RuntimeError,), {})("Нет модели голоса.")
        )
        device = self.make(engine=engine)
        self.assertFalse(device.ready)
        self.assertIn("Нет модели голоса", device.reason)

    def test_profiles_do_not_need_engine(self):
        write_profile(self.voice_dir, "Хозяин", VEC_OWNER, samples=3)
        device = voice_id.VoiceId(engine="resemblyzer", data_dir=self.data)
        self.assertFalse(device.ready)
        self.assertEqual([p["name"] for p in device.profiles()], ["Хозяин"])


# --- хранение профилей ----------------------------------------------------


class StorageTests(VoiceIdTestCase, unittest.TestCase):
    def test_profiles_dir_is_voice_under_data_dir(self):
        device = self.make()
        device.enroll("Хозяин", [record()])
        self.assertEqual(device._voice_dir(), self.data / "voice")
        self.assertTrue((self.data / "voice" / "Хозяин.json").is_file())

    def test_default_data_dir_uses_paths(self):
        device = voice_id.VoiceId(engine=FakeEngine())
        device.enroll("Хозяин", [record()])
        self.assertTrue((Path(paths.DATA_DIR) / "voice" / "Хозяин.json").is_file())

    def test_atomic_write_leaves_no_temp_files(self):
        device = self.make()
        device.enroll("Хозяин", [record()])
        leftovers = [p.name for p in self.voice_dir.iterdir() if p.name != "Хозяин.json"]
        self.assertEqual(leftovers, [])
        self.assertEqual(list(self.voice_dir.glob("*" + voice_id.TEMP_SUFFIX)), [])

    def test_failed_write_cleans_temp_and_raises(self):
        device = self.make()
        with mock.patch.object(voice_id.os, "replace", side_effect=OSError("диск полон")):
            with self.assertRaises(voice_id.VoiceIdError) as ctx:
                device.enroll("Хозяин", [record()])
        self.assertIn("сохранить", str(ctx.exception))
        self.assertEqual(list(self.voice_dir.glob("*")), [])
        self.assertEqual(device.profiles(), [])

    def test_unicode_name_is_sanitized_for_file(self):
        device = self.make()
        device.enroll("Влади мир", [record()])
        files = sorted(p.name for p in self.voice_dir.glob("*.json"))
        self.assertEqual(files, ["Влади_мир.json"])
        self.assertEqual(device.profiles()[0]["name"], "Влади мир")

    def test_path_traversal_in_name_stays_inside(self):
        device = self.make()
        device.enroll("../../злой", [record()])
        for path in self.voice_dir.glob("*.json"):
            self.assertEqual(path.parent.resolve(), self.voice_dir.resolve())
        self.assertFalse((self.data.parent / "злой.json").exists())
        self.assertFalse((self.voice_dir.parent.parent / "злой.json").exists())

    def test_similar_names_get_different_files(self):
        device = self.make()
        device.enroll("Влади-мир", [record()])
        device.enroll("Влади_мир", [record()])
        files = sorted(p.name for p in self.voice_dir.glob("*.json"))
        self.assertEqual(len(files), 2)
        self.assertEqual(len(device.profiles()), 2)

    def test_original_name_survives_long_names(self):
        device = self.make()
        long_name = "В" * 80
        device.enroll(long_name, [record()])
        stem = next(self.voice_dir.glob("*.json")).stem
        self.assertLessEqual(len(stem), voice_id.MAX_STEM)
        self.assertEqual(device.profiles()[0]["name"], long_name)

    def test_corrupt_json_does_not_break_identify(self):
        device = self.make()
        device.enroll("Хозяин", [record(MARK_OWNER)])
        (self.voice_dir / "мусор.json").write_text("{это не json", encoding="utf-8")
        (self.voice_dir / "пустой.json").write_text("{}", encoding="utf-8")
        (self.voice_dir / "чужое.json").write_text("[1, 2, 3]", encoding="utf-8")

        match = device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_OWNER)
        self.assertEqual([p["name"] for p in device.profiles()], ["Хозяин"])

    def test_profile_with_zero_vector_is_skipped(self):
        write_profile(self.voice_dir, "Ноль", [0.0, 0.0, 0.0, 0.0])
        device = self.make()
        self.assertEqual(device.profiles(), [])
        self.assertEqual(device.identify(voice(), voice_id.SAMPLE_RATE).verdict,
                         voice_id.VERDICT_NONE)

    def test_profiles_do_not_expose_vectors(self):
        device = self.make()
        device.enroll("Хозяин", [record()])
        item = device.profiles()[0]
        self.assertEqual(sorted(item.keys()), ["created", "name", "samples"])
        self.assertNotIn("vector", json.dumps(device.profiles(), ensure_ascii=False))

    def test_onnx_model_file_is_not_a_profile(self):
        """Модель и профили делят каталог voice: .onnx не должен считаться профилем."""
        self.voice_dir.mkdir(parents=True, exist_ok=True)
        (self.voice_dir / "ecapa.onnx").write_bytes(b"\x00\x01\x02")
        device = self.make()
        self.assertEqual(device.profiles(), [])

    def test_forget_removes_profile_and_file(self):
        device = self.make()
        device.enroll("Хозяин", [record()])
        text = device.forget("Хозяин")
        self.assertIn("Забыла", text)
        self.assertIn("Хозяин", text)
        self.assertEqual(device.profiles(), [])
        self.assertEqual(list(self.voice_dir.glob("*.json")), [])

    def test_forget_unknown_name_is_gentle(self):
        device = self.make()
        text = device.forget("Никто")
        self.assertIn("Не нашла", text)
        self.assertNotIn("Traceback", text)

    def test_forget_blank_name_is_gentle(self):
        device = self.make()
        self.assertIn("Не поняла", device.forget("   "))

    def test_forget_does_not_touch_files_outside(self):
        outside = self.data / "чужой.json"
        write_profile(self.data, "чужой", VEC_OWNER)
        self.assertTrue(outside.is_file())
        device = self.make()
        text = device.forget("чужой")
        self.assertIn("Не нашла", text)
        self.assertTrue(outside.is_file())


# --- ресемплинг -----------------------------------------------------------


class ResampleTests(VoiceIdTestCase, unittest.TestCase):
    def test_resample_length_and_values(self):
        source = numpy.linspace(0.0, 1.0, num=8000, endpoint=False).astype("float32")
        result = voice_id._resample(source, 8000)
        self.assertEqual(result.size, 16000)
        self.assertEqual(result.dtype, numpy.float32)
        self.assertTrue(numpy.allclose(result[::2], source, atol=1e-6))

    def test_resample_is_noop_at_16k(self):
        source = numpy.zeros(16000, dtype="float32")
        self.assertIs(voice_id._resample(source, 16000), source)

    def test_8k_recording_is_resampled_and_accepted(self):
        engine = FakeEngine()
        device = self.make(engine=engine)
        text = device.enroll("Телефон", [record(MARK_OWNER, seconds=2.0, rate=8000)])
        self.assertIn("Запомнила", text)
        self.assertEqual(engine.calls, [(32000, 16000)])

    def test_8k_identify_works(self):
        device = self.make()
        device.enroll("Хозяин", [record(MARK_OWNER, rate=8000)])
        match = device.identify(voice(MARK_OWNER, rate=8000), 8000)
        self.assertEqual(match.verdict, voice_id.VERDICT_OWNER)

    def test_short_8k_recording_refused(self):
        device = self.make()
        with self.assertRaises(voice_id.VoiceIdError) as ctx:
            device.enroll("Короткий", [record(MARK_OWNER, seconds=0.5, rate=8000)])
        self.assertIn("короткая", str(ctx.exception))

    def test_44100_recording_is_resampled(self):
        engine = FakeEngine()
        device = self.make(engine=engine)
        device.enroll("Домашний", [record(MARK_OWNER, seconds=2.0, rate=44100)])
        self.assertEqual(engine.calls, [(32000, 16000)])


# --- чтение wav -----------------------------------------------------------


class WavTests(VoiceIdTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.engine = FakeEngine()
        patcher = mock.patch.object(
            voice_id, "_load_engine", lambda kind: (self.engine, "")
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_wav(self, path, marker=MARK_OWNER, rate=16000):
        import soundfile

        soundfile.write(str(path), voice(marker, 2.0, rate), rate)
        return path

    def test_identify_wav_owner(self):
        device = self.make(engine=self.engine)
        device.enroll("Хозяин", [record(MARK_OWNER)])
        path = self.write_wav(self.tmp / "voice.wav")

        match = voice_id.identify_wav(str(path), engine="auto")
        self.assertEqual(match.verdict, voice_id.VERDICT_OWNER)
        self.assertEqual(match.name, "Хозяин")

    def test_identify_wav_uses_shared_instance(self):
        device = self.make(engine=self.engine)
        device.enroll("Хозяин", [record(MARK_OWNER)])
        voice_id._SHARED["auto"] = device
        path = self.write_wav(self.tmp / "voice.wav")

        first = voice_id.identify_wav(str(path), engine="auto")
        second = voice_id.identify_wav(str(path), engine="auto")
        self.assertEqual(first.verdict, second.verdict)
        self.assertEqual(self.engine.loads, 1)

    def test_identify_wav_missing_file_is_none(self):
        match = voice_id.identify_wav(str(self.tmp / "нет-такого.wav"), engine="auto")
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertIn("прочитать", match.reason)

    def test_identify_wav_garbage_file_is_none(self):
        bad = self.tmp / "мусор.wav"
        bad.write_bytes("это не звук".encode("utf-8"))
        match = voice_id.identify_wav(str(bad), engine="auto")
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)

    def test_identify_wav_directory_is_none(self):
        match = voice_id.identify_wav(str(self.tmp), engine="auto")
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)

    def test_stdlib_wave_fallback_reads_pcm16(self):
        import wave

        path = self.tmp / "pcm16.wav"
        data = (voice(MARK_OWNER, 2.0, 16000) * 32767).astype("<i2")
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(16000)
            handle.writeframes(data.tobytes())

        with mock.patch.dict(sys.modules, {"soundfile": None}):
            samples, rate = voice_id._read_wav(path)
        self.assertEqual(rate, 16000)
        self.assertEqual(samples.size, 32000)
        self.assertAlmostEqual(float(samples[0]), MARK_OWNER, places=3)

    def test_read_wav_stereo_is_downmixed(self):
        import soundfile

        path = self.tmp / "stereo.wav"
        mono = voice(MARK_OWNER, 2.0, 16000)
        soundfile.write(str(path), numpy.stack([mono, mono], axis=1), 16000)
        samples, rate = voice_id._read_wav(path)
        self.assertEqual(rate, 16000)
        self.assertEqual(samples.ndim, 1)
        self.assertEqual(samples.size, 32000)


# --- приватность ----------------------------------------------------------


class PrivacyTests(VoiceIdTestCase, unittest.TestCase):
    def test_vectors_never_reach_the_log(self):
        engine = FakeEngine(
            {MARK_OWNER: VEC_AVG_A, MARK_OTHER: VEC_AVG_B, MARK_UNSURE: VEC_AVG_C}
        )
        device = self.make(engine=engine)
        with self.assertLogs("kara.voice", level="DEBUG") as logs:
            device.enroll("Хозяин", [record(MARK_OWNER), record(MARK_OTHER)])
            device.identify(voice(MARK_OWNER), voice_id.SAMPLE_RATE)
            device.identify(voice(MARK_UNSURE), voice_id.SAMPLE_RATE)
            device.forget("Хозяин")
            device.profiles()

        text = "\n".join(logs.output)
        self.assertNotIn("0.1234567", text)
        self.assertNotIn("0.7654321", text)
        self.assertNotIn("vector", text.lower())
        # Профиль при этом записан — вектор на диске, а не в журнале.
        self.assertIn("Запомнила голос", text)

    def test_vector_stays_on_disk(self):
        device = self.make(engine=FakeEngine({MARK_OWNER: VEC_AVG_A}))
        device.enroll("Хозяин", [record(MARK_OWNER)])
        payload = json.loads((self.voice_dir / "Хозяин.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["dim"], 4)
        self.assertEqual(len(payload["vector"]), 4)

    def test_engine_error_with_vector_does_not_leak(self):
        engine = FakeEngine()
        engine.error = RuntimeError("вектор [0.1234567, 0.7654321] не сошёлся")
        device = self.make(engine=engine)

        with self.assertRaises(voice_id.VoiceIdError) as ctx:
            device.enroll("Хозяин", [record()])
        self.assertNotIn("0.1234567", str(ctx.exception))
        self.assertNotIn("0.7654321", str(ctx.exception))

        match = device.identify(voice(), voice_id.SAMPLE_RATE)
        self.assertEqual(match.verdict, voice_id.VERDICT_NONE)
        self.assertNotIn("0.1234567", match.reason)
        self.assertNotIn("0.7654321", match.reason)

    def test_module_has_no_network_imports(self):
        import ast

        source = Path(voice_id.__file__).read_text(encoding="utf-8")
        forbidden = {
            "socket", "ssl", "urllib", "http", "requests", "ftplib", "smtplib",
            "telnetlib", "xmlrpc", "aiohttp", "httpx", "websockets", "asyncio",
        }
        found = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                found.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module.split(".")[0])
        self.assertEqual(found & forbidden, set(), "в voice_id нет сетевых импортов")

    def test_module_level_imports_are_stdlib_and_numpy(self):
        import ast

        source = Path(voice_id.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        heavy = {"soundfile", "onnxruntime", "torch", "torchaudio", "numpy"}
        module_level = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                module_level.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                module_level.add(node.module.split(".")[0])
        self.assertEqual(module_level & (heavy - {"numpy"}), set())
        self.assertIn("numpy", module_level)

    def test_engine_import_is_lazy(self):
        """Импорт движка лежит внутри функции: пока модуль выключен, он не тянется."""
        import ast

        tree = ast.parse(Path(voice_id.__file__).read_text(encoding="utf-8"))
        module_level = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                module_level.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                module_level.add(node.module.split(".")[0])
        self.assertNotIn("voice_engine_onnx", module_level)
        nested = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "voice_engine_onnx"
        ]
        self.assertTrue(nested, "импорт движка должен быть в коде")


if __name__ == "__main__":
    unittest.main()
