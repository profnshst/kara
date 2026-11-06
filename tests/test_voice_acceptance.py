"""Тесты инструмента приёмки голоса (scripts/voice_acceptance.py).

Герметично: движок подменён FakeEngine с детерминированными векторами, звук —
сгенерированные wav во временных каталогах, каталог данных владельца не
затрагивается. Проверяем математику метрик (в том числе «неуверенно» отдельно),
устойчивость к мусорным файлам и ветку «нечем проверять».
"""

import importlib.util
import json
import sys
import unittest
import wave
from pathlib import Path

import numpy

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase, PROJECT_ROOT  # noqa: E402


def load_acceptance():
    """Импорт scripts/voice_acceptance.py по пути (scripts/ — не пакет)."""
    path = PROJECT_ROOT / "scripts" / "voice_acceptance.py"
    spec = importlib.util.spec_from_file_location("kara_voice_acceptance", path)
    module = importlib.util.module_from_spec(spec)
    # Регистрация в sys.modules обязательна: @dataclass ищет модуль по имени.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


VA = load_acceptance()

# --- детерминированные «голоса» для FakeEngine ----------------------------
MARK_OWNER = 0.11
MARK_OTHER = 0.22
MARK_UNSURE = 0.33

VEC_OWNER = [1.0, 0.0, 0.0, 0.0]
VEC_OTHER = [0.0, 1.0, 0.0, 0.0]
#: Косинус 0.52 — между границами 0.45 и 0.60.
_COS_UNSURE = 0.52
VEC_UNSURE = [_COS_UNSURE, float(numpy.sqrt(1.0 - _COS_UNSURE ** 2)), 0.0, 0.0]


class FakeEngine:
    """Вектор выбирается по первому сэмплу записи (метка диктора)."""

    name = "fake"
    dim = 4

    def __init__(self, table=None):
        self.table = dict(table or {
            MARK_OWNER: VEC_OWNER,
            MARK_OTHER: VEC_OTHER,
            MARK_UNSURE: VEC_UNSURE,
        })
        self.loads = 0

    def load(self):
        self.loads += 1

    def embed(self, samples, rate):
        data = numpy.asarray(samples, dtype="float32").reshape(-1)
        marker = round(float(data[0]), 3)
        if marker not in self.table:
            raise RuntimeError("нет вектора для метки %s" % marker)
        return numpy.asarray(self.table[marker], dtype="float32")


def write_wav(path, marker=MARK_OWNER, seconds=2.0, rate=16000, channels=1):
    """Пишет настоящий wav: первый сэмпл — метка, дальше тихий звук."""
    count = max(1, int(seconds * rate))
    tone = 0.02 * numpy.sin(2.0 * numpy.pi * 220.0 * numpy.arange(count) / rate)
    data = tone.astype("float32")
    data[0] = float(marker)
    pcm = numpy.clip(data * 32767.0, -32768, 32767).astype("<i2")
    if channels == 2:
        pcm = numpy.repeat(pcm, 2)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())
    return path


class MetricMathTests(KaraTestCase, unittest.TestCase):
    """Математика метрик — на чистых числах, без звука."""

    def test_ten_of_ten_is_hundred_percent(self):
        metrics = VA.metrics_at([0.9] * 10, [0.1] * 20, 0.45, 0.60)
        self.assertEqual(metrics["own_hit"], 10)
        self.assertEqual(metrics["own_rate"], 100.0)
        self.assertTrue(metrics["own_ok"])

    def test_one_false_of_twenty_is_five_percent(self):
        other = [0.9] + [0.1] * 19
        metrics = VA.metrics_at([0.9] * 10, other, 0.45, 0.60)
        self.assertEqual(metrics["other_false"], 1)
        self.assertEqual(metrics["false_rate"], 5.0)
        self.assertTrue(metrics["false_ok"], "1 из 20 = 5% — критерий «не чаще 1 из 20» выполнен")

    def test_two_false_of_twenty_breaks_criterion(self):
        other = [0.9, 0.85] + [0.1] * 18
        metrics = VA.metrics_at([0.9] * 10, other, 0.45, 0.60)
        self.assertEqual(metrics["other_false"], 2)
        self.assertFalse(metrics["false_ok"])

    def test_unsure_is_counted_separately(self):
        own = [0.9] * 9 + [0.52]
        metrics = VA.metrics_at(own, [0.1] * 20, 0.45, 0.60)
        self.assertEqual(metrics["own_hit"], 9)
        self.assertEqual(metrics["own_unsure"], 1)
        self.assertEqual(metrics["own_rate"], 90.0)
        self.assertTrue(metrics["own_ok"], "9 из 10 — ровно критерий владельца")

    def test_unsure_is_not_counted_as_own(self):
        metrics = VA.metrics_at([0.52] * 10, [0.1] * 20, 0.45, 0.60)
        self.assertEqual(metrics["own_hit"], 0)
        self.assertEqual(metrics["own_unsure"], 10)
        self.assertFalse(metrics["own_ok"])

    def test_other_unsure_is_not_false_accept(self):
        metrics = VA.metrics_at([0.9] * 10, [0.52] * 20, 0.45, 0.60)
        self.assertEqual(metrics["other_false"], 0)
        self.assertEqual(metrics["other_unsure"], 20)

    def test_missing_score_is_none_bucket(self):
        metrics = VA.metrics_at([None, 0.9], [None, 0.1], 0.45, 0.60)
        self.assertEqual(metrics["own_total"], 2)
        self.assertEqual(metrics["own_hit"], 1)
        self.assertEqual(metrics["own_none"], 1)
        self.assertEqual(metrics["other_none"], 1)

    def test_verdict_boundaries(self):
        self.assertEqual(VA.verdict_for(0.60, 0.45, 0.60), "owner")
        self.assertEqual(VA.verdict_for(0.45, 0.45, 0.60), "other")
        self.assertEqual(VA.verdict_for(0.50, 0.45, 0.60), "unsure")
        self.assertEqual(VA.verdict_for(None, 0.45, 0.60), "none")

    def test_sweep_window_and_drop(self):
        # свои 0.88, чужие 0.30: при 0.90 свои уже не проходят — видно «обрыв».
        rows = VA.sweep_thresholds([0.88] * 10, [0.3] * 20, 0.45, 0.90, 0.05)
        self.assertEqual(len(rows), 10)
        window = VA.sweep_window(rows)
        self.assertEqual(window["first_ok"], 0.45)
        self.assertEqual(window["last_ok"], 0.85)
        last = rows[-1]
        self.assertEqual(last["threshold"], 0.90)
        self.assertEqual(last["own_rate"], 0.0, "при 0.90 свои фразы (0.88) не проходят")
        self.assertFalse(last["own_ok"])

    def test_sweep_with_no_good_threshold(self):
        # Свои ниже чужих: ни один порог не даёт одновременно 90% и 5%.
        rows = VA.sweep_thresholds([0.5] * 10, [0.9] * 20, 0.45, 0.90, 0.05)
        window = VA.sweep_window(rows)
        self.assertIsNone(window["first_ok"])
        self.assertIsNone(window["last_ok"])

    def test_propose_pair_from_distributions(self):
        proposal = VA.propose_pair([0.86, 0.87, 0.88], [0.22, 0.30, 0.31])
        self.assertEqual(proposal["low"], 0.45)
        self.assertEqual(proposal["high"], 0.75)
        self.assertLess(proposal["low"], proposal["high"])
        self.assertLess(proposal["other_max"], proposal["low"])
        self.assertGreater(proposal["own_min"], proposal["high"])

    def test_propose_pair_without_other(self):
        proposal = VA.propose_pair([0.9], [])
        self.assertTrue(proposal["notes"])
        self.assertLess(proposal["low"], proposal["high"])

    def test_format_table_has_columns(self):
        rows = VA.sweep_thresholds([0.9] * 10, [0.1] * 20, 0.45, 0.50, 0.05)
        text = VA.format_table(rows)
        self.assertIn("порог", text)
        self.assertIn("свои узнаны", text)
        self.assertIn("ложные «свой»", text)
        self.assertIn("неуверенно", text)
        self.assertIn("10/10", text)


class LoadSamplesTests(KaraTestCase, unittest.TestCase):
    """Чтение каталогов: мусор не должен ронять замер."""

    def setUp(self):
        super().setUp()
        self.own = self.tmp / "own"
        self.own.mkdir()

    def test_missing_dir_gives_note(self):
        items = VA.load_samples(self.tmp / "нет-такого")
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].ok)
        self.assertIn("каталога нет", items[0].note)

    def test_empty_dir_gives_note(self):
        items = VA.load_samples(self.own)
        self.assertEqual(len(items), 1)
        self.assertIn("нет файлов", items[0].note)

    def test_good_wav_is_read(self):
        write_wav(self.own / "a.wav")
        items = VA.load_samples(self.own)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].ok, items[0].note)
        self.assertAlmostEqual(items[0].seconds, 2.0, places=1)

    def test_stereo_is_downmixed(self):
        write_wav(self.own / "stereo.wav", channels=2)
        items = VA.load_samples(self.own)
        self.assertTrue(items[0].ok, items[0].note)
        self.assertEqual(items[0].samples.ndim, 1)

    def test_eight_kilohertz_is_accepted(self):
        write_wav(self.own / "low.wav", rate=8000)
        items = VA.load_samples(self.own)
        self.assertTrue(items[0].ok, items[0].note)
        self.assertEqual(items[0].rate, 8000)

    def test_short_wav_is_noted(self):
        write_wav(self.own / "short.wav", seconds=0.5)
        items = VA.load_samples(self.own)
        self.assertFalse(items[0].ok)
        self.assertIn("короче", items[0].note)

    def test_corrupted_wav_is_noted(self):
        (self.own / "broken.wav").write_bytes(b"RIFF\x00\x00\x00\x00WAVEjunkjunk")
        items = VA.load_samples(self.own)
        self.assertFalse(items[0].ok)
        self.assertTrue(items[0].note)

    def test_not_a_wav_extension_is_skipped(self):
        (self.own / "voice.mp3").write_bytes(b"ID3\x03\x00\x00")
        items = VA.load_samples(self.own)
        self.assertFalse(items[0].ok)
        self.assertIn("не wav", items[0].note)

    def test_one_file_only(self):
        write_wav(self.own / "only.wav")
        items = VA.load_samples(self.own)
        enroll, verify, weak = VA.split_own(items)
        self.assertEqual(len(enroll), 1)
        self.assertEqual(len(verify), 1)
        self.assertTrue(weak, "проверка по записи регистрации — слабое место замера")

    def test_split_prefers_other_records(self):
        for index in range(5):
            write_wav(self.own / ("a%d.wav" % index))
        enroll, verify, weak = VA.split_own(VA.load_samples(self.own))
        self.assertEqual(len(enroll), 3)
        self.assertEqual(len(verify), 2)
        self.assertFalse(weak)


class AcceptanceRunTests(KaraTestCase, unittest.TestCase):
    """Сквозной прогон на FakeEngine: метрики, свип, ветки «нечем проверять»."""

    def make_dirs(self, own=10, other=20, own_seconds=2.0):
        own_dir = self.tmp / "own"
        other_dir = self.tmp / "other"
        for index in range(own):
            write_wav(own_dir / ("own_%02d.wav" % index), MARK_OWNER, own_seconds)
        for index in range(other):
            write_wav(other_dir / ("other_%02d.wav" % index), MARK_OTHER)
        return own_dir, other_dir

    def test_end_to_end_metrics(self):
        own_dir, other_dir = self.make_dirs()
        report = VA.run_acceptance(own_dir=own_dir, other_dir=other_dir,
                                   engine=FakeEngine(), sweep=True)
        self.assertTrue(report["ok"], report.get("reason"))
        self.assertEqual(report["samples"]["own_enrolled"], 3)
        self.assertEqual(report["samples"]["own_verified"], 7)
        self.assertFalse(report["samples"]["verify_overlaps_enroll"])
        metrics = report["metrics"]
        self.assertEqual(metrics["own_hit"], 7)
        self.assertEqual(metrics["own_rate"], 100.0)
        self.assertEqual(metrics["other_false"], 0)
        self.assertEqual(metrics["false_rate"], 0.0)
        self.assertTrue(metrics["own_ok"] and metrics["false_ok"])
        self.assertEqual(report["sweep_window"]["first_ok"], 0.45)
        self.assertGreaterEqual(report["proposed"]["high"], report["proposed"]["low"])
        self.assertLess(report["latency"]["max_ms"], 1000.0)

    def test_end_to_end_with_unsure_scores(self):
        own_dir = self.tmp / "own"
        other_dir = self.tmp / "other"
        for index in range(3):
            write_wav(own_dir / ("e%d.wav" % index), MARK_OWNER)
        write_wav(own_dir / "u1.wav", MARK_UNSURE)
        write_wav(own_dir / "u2.wav", MARK_UNSURE)
        for index in range(4):
            write_wav(other_dir / ("o%d.wav" % index), MARK_OTHER)
        report = VA.run_acceptance(own_dir=own_dir, other_dir=other_dir, engine=FakeEngine())
        metrics = report["metrics"]
        self.assertEqual(metrics["own_total"], 2)
        self.assertEqual(metrics["own_hit"], 0)
        self.assertEqual(metrics["own_unsure"], 2)
        self.assertFalse(metrics["own_ok"])

    def test_disabled_module_is_not_ready(self):
        own_dir, other_dir = self.make_dirs(own=4, other=4)
        report = VA.run_acceptance(own_dir=own_dir, other_dir=other_dir,
                                   engine=FakeEngine(), enabled=False)
        self.assertFalse(report["ok"])
        self.assertIn("нечем проверять", report["reason"])
        self.assertIn("выключено", report["reason"])

    def test_missing_model_is_not_ready(self):
        own_dir, other_dir = self.make_dirs(own=4, other=4)
        report = VA.run_acceptance(own_dir=own_dir, other_dir=other_dir,
                                   model_path=self.tmp / "нет-модели.onnx")
        self.assertFalse(report["ok"])
        self.assertIn("нечем проверять", report["reason"])

    def test_empty_own_dir_is_not_ready(self):
        other_dir = self.tmp / "other"
        write_wav(other_dir / "o.wav", MARK_OTHER)
        report = VA.run_acceptance(own_dir=self.tmp / "пусто", other_dir=other_dir,
                                   engine=FakeEngine())
        self.assertFalse(report["ok"])
        self.assertIn("нечем проверять", report["reason"])

    def test_no_other_dir_is_not_ready(self):
        own_dir = self.tmp / "own"
        for index in range(4):
            write_wav(own_dir / ("o%d.wav" % index), MARK_OWNER)
        report = VA.run_acceptance(own_dir=own_dir, other_dir=self.tmp / "пусто",
                                   engine=FakeEngine())
        self.assertFalse(report["ok"])
        self.assertIn("чужих", report["reason"])

    def test_weak_overlap_is_reported(self):
        own_dir = self.tmp / "own"
        other_dir = self.tmp / "other"
        for index in range(2):
            write_wav(own_dir / ("o%d.wav" % index), MARK_OWNER)
        write_wav(other_dir / "x.wav", MARK_OTHER)
        report = VA.run_acceptance(own_dir=own_dir, other_dir=other_dir, engine=FakeEngine())
        self.assertTrue(report["samples"]["verify_overlaps_enroll"])
        self.assertTrue(any("слабое место" in note for note in report["notes"]))

    def test_probes_run_with_fake_engine(self):
        own_dir, other_dir = self.make_dirs(own=4, other=20)
        report = VA.run_acceptance(own_dir=own_dir, other_dir=other_dir,
                                   engine=FakeEngine(), probe=True)
        probes = report["probes"]
        self.assertEqual(probes["tv_noise"]["total"], 20)
        self.assertEqual(probes["tv_noise"]["owner"], 0,
                         "чужой голос не должен опознаваться как свой")
        self.assertIn("short_own", probes)
        self.assertEqual(probes["short_own"]["owner"], 0, "короткая запись не может быть «свой»")
        self.assertGreaterEqual(probes["short_own"]["none"], 1)
        self.assertIn("quiet_own", probes)
        self.assertIn("cold_own", probes)
        self.assertIn("clipped_start_own", probes)

    def test_main_returns_usage_code_for_bad_thresholds(self):
        own_dir, other_dir = self.make_dirs(own=4, other=4)
        code = VA.main(["--own", str(own_dir), "--other", str(other_dir),
                        "--low", "0.7", "--high", "0.2"])
        self.assertEqual(code, VA.EXIT_USAGE)

    def test_main_returns_not_ready_code(self):
        code = VA.main(["--own", str(self.tmp / "нет"), "--other", str(self.tmp / "нет2")])
        self.assertEqual(code, VA.EXIT_NOT_READY)

    def test_report_is_json_serializable(self):
        own_dir, other_dir = self.make_dirs(own=6, other=6)
        report = VA.run_acceptance(own_dir=own_dir, other_dir=other_dir,
                                   engine=FakeEngine(), sweep=True, probe=True)
        text = json.dumps(report, ensure_ascii=False)
        data = json.loads(text)
        self.assertTrue(data["ok"])
        self.assertIn("metrics", data)
        self.assertIn("own_scores", data)
        self.assertIn("proposed", data)


class SafetyTests(KaraTestCase, unittest.TestCase):
    """Скрипт не ходит в сеть и не трогает данные владельца."""

    SOURCE = (PROJECT_ROOT / "scripts" / "voice_acceptance.py").read_text(encoding="utf-8")

    def test_no_network_imports(self):
        for forbidden in ("import socket", "import urllib", "import requests",
                          "import httpx", "import aiohttp", "import edge_tts",
                          "from urllib"):
            with self.subTest(name=forbidden):
                self.assertNotIn(forbidden, self.SOURCE)

    def test_uses_temp_directory_for_profiles(self):
        self.assertIn("tempfile.mkdtemp(prefix=\"kara_voice_accept_\")", self.SOURCE)
        self.assertIn("data_dir=data_dir", self.SOURCE)
        self.assertNotIn("paths.DATA_DIR", self.SOURCE)

    def test_pure_functions_exist(self):
        for name in ("load_samples", "sweep_thresholds", "format_table",
                     "run_acceptance", "metrics_at", "propose_pair"):
            with self.subTest(name=name):
                self.assertTrue(callable(getattr(VA, name)), name)

    def test_cli_arguments_documented(self):
        parser = VA.build_parser()
        options = {action.dest for action in parser._actions}
        for name in ("own", "other", "model", "sweep", "json"):
            with self.subTest(name=name):
                self.assertIn(name, options)


if __name__ == "__main__":
    unittest.main()
