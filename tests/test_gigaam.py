# -*- coding: utf-8 -*-
"""GigaAM: русское распознавание речи + диаризация («кто что сказал»), 26.12.2026.

Владелец: «подключить диаризацию с GigaAM. Кара при инсталляции у других людей
должна работать корректно».

Проверяем:
* дефолт для всех — прежний Whisper (stt_engine = "whisper"), GigaAM — по выбору;
* модели (~200 МБ) НЕ в поставке: без них модуль/инструмент честно говорят «не
  установлена», а ядро откатывается на Whisper — никаких падений;
* установка моделей (ensure_models) скачивает недостающее и раскладывает по
  каталогу данных;
* диаризация склеивает соседние реплики одного спикера и одно-голосый оверлап;
* инструмент transcribe_audio зарегистрирован, читает файл и отдаёт «[мм:сс]
  Спикер N: …»;
* sherpa-onnx едет в поставке (requirements.txt), а движок — sherpa-onnx
  (from_transducer, nemo_transducer, feature_dim=64).
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import PROJECT_ROOT, KaraTestCase  # noqa: E402

GIGAAM_SRC = PROJECT_ROOT / "core" / "gigaam.py"
TOOL_SRC = PROJECT_ROOT / "core" / "tools" / "audio_transcribe.py"
MAIN_SRC = PROJECT_ROOT / "core" / "main.py"


class GigaamDefaultsTests(KaraTestCase, unittest.TestCase):
    def test_whisper_is_default_for_everyone(self):
        from core import config

        self.assertEqual(config.DEFAULTS.get("stt_engine"), "whisper",
                         "у других людей по умолчанию должен остаться прежний Whisper")
        self.assertEqual(config.STT_CHOICES.get("stt_engine"), ("whisper", "gigaam"))
        self.assertIn("stt_engine", config.FIELD_NAMES)

    def test_validation_accepts_gigaam_and_rejects_garbage(self):
        from core import config

        s, e = config.apply_settings({"stt_engine": "gigaam"})
        self.assertEqual(s.get("stt_engine"), "gigaam")
        self.assertEqual(e, {})
        s2, _ = config.apply_settings({"stt_engine": "bogus"})
        self.assertEqual(s2.get("stt_engine"), "", "чужое значение → «авто», не падаем")

    def test_sherpa_onnx_is_shipped(self):
        req = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("sherpa-onnx==2.0.4", req)


class GigaamHelpersTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from core import gigaam

        self.g = gigaam

    def test_ts_format(self):
        self.assertEqual(self.g._ts(0), "00:00")
        self.assertEqual(self.g._ts(65), "01:05")
        self.assertEqual(self.g._ts(3599), "59:59")

    def test_merge_turns_same_speaker_and_other(self):
        segs = [
            {"start": 0.0, "end": 2.0, "speaker": 0},
            {"start": 2.3, "end": 3.0, "speaker": 0},
            {"start": 3.4, "end": 5.0, "speaker": 1},
        ]
        out = self.g._merge_turns(segs)
        self.assertEqual([(round(x["start"], 1), round(x["end"], 1), x["speaker"]) for x in out],
                         [(0.0, 3.0, 0), (3.4, 5.0, 1)])

    def test_cos(self):
        import numpy as np

        a = np.array([1.0, 0.0], dtype="float32")
        self.assertAlmostEqual(self.g._cos(a, a), 1.0)
        self.assertAlmostEqual(self.g._cos(a, np.array([-1.0, 0.0], dtype="float32")), -1.0)

    def test_centroid_merges_same_voice_and_keeps_different(self):
        import numpy as np

        samples = np.zeros(16000 * 4, dtype="float32")
        segs = [
            {"start": 0.0, "end": 1.5, "speaker": 0},
            {"start": 1.7, "end": 3.0, "speaker": 1},
        ]
        v = np.array([1.0, 0.0], dtype="float32")
        with mock.patch.object(self.g, "embed_samples", lambda s: v):
            out = self.g._merge_by_centroid([dict(x) for x in segs], samples)
        self.assertEqual(len(out), 1, "один голос — оверлап-кластер должен слиться")
        self.assertEqual(out[0]["speaker"], 0)

        w = np.array([0.0, 1.0], dtype="float32")
        seq = iter([v, w])
        with mock.patch.object(self.g, "embed_samples", lambda s: next(seq)):
            out2 = self.g._merge_by_centroid([dict(x) for x in segs], samples)
        self.assertEqual(len(out2), 2, "разные голоса (cos 0) сливать нельзя")

    def test_models_missing_by_default_in_clean_data_dir(self):
        # KaraTestCase уводит DATA_DIR во временную папку — моделей там нет.
        self.assertFalse(self.g.available())
        self.assertEqual(sorted(self.g.missing()),
                         ["asr", "embedding", "segmentation", "vad"])
        st = self.g.status()
        self.assertFalse(st["ready"])

    def test_ensure_models_downloads_missing(self):
        g = self.g
        dl = []
        with tempfile.TemporaryDirectory(prefix="giga_models_") as root:
            with mock.patch.dict(os.environ, {"KARA_GIGAAM_DIR": root}):
                def fake_download(url, dest, on_progress=None, name=""):
                    dl.append(dest.name)
                    Path(dest).parent.mkdir(parents=True, exist_ok=True)
                    Path(dest).write_bytes(b"x" * 2000)

                def fake_unpack(archive, target):
                    Path(target).mkdir(parents=True, exist_ok=True)
                    key = "asr" if str(target).endswith("asr") else "segmentation"
                    for n in g._EXPECT[key]:
                        (Path(target) / n).write_bytes(b"x")

                with mock.patch.object(g, "_download", fake_download), \
                     mock.patch.object(g, "_unpack", fake_unpack):
                    st = g.ensure_models()
                    self.assertTrue(st["ready"], st)
                    self.assertEqual(g.missing(), [])
                    self.assertEqual(len(dl), 4)


class GigaamToolTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from core.tools import audio_transcribe as at

        self.at = at
        at.register_audio_transcribe()

    def test_tool_registered_readonly(self):
        from core.tools.registry import REGISTRY, MODE_READ

        spec = REGISTRY.get("transcribe_audio")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.mode, MODE_READ)

    def test_status_when_not_installed(self):
        text = self.at.transcribe_audio_tool({"action": "status"}, None)
        self.assertIn("не установлена", text)

    def test_transcribe_without_models_is_honest(self):
        text = self.at.transcribe_audio_tool({"path": "whatever.wav"}, None)
        self.assertIn("не установлены", text)
        self.assertIn("установи GigaAM", text)

    def test_empty_path_raises(self):
        from core.tools.registry import ToolError

        with self.assertRaises(ToolError):
            self.at.transcribe_audio_tool({"action": "transcribe"}, None)


class GigaamIntegrationTests(KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.src = GIGAAM_SRC.read_text(encoding="utf-8")
        self.main = MAIN_SRC.read_text(encoding="utf-8")

    def test_engine_uses_sherpa_on_gigaam(self):
        for needle in ("from_transducer", "nemo_transducer", "feature_dim=64",
                       "encoder.int8.onnx", "OfflineSpeakerDiarization",
                       "SpeakerEmbeddingExtractor", "class GigaamStt"):
            self.assertIn(needle, self.src, needle)

    def test_main_registers_tool_and_builds_stt(self):
        self.assertIn("audio_tools.set_core(self)", self.main,
                      "инструменту нужно ядро — иначе имена спикеров не узнать")
        self.assertIn("audio_tools.register_audio_transcribe()", self.main)
        self.assertIn("def _build_stt(self)", self.main)
        self.assertIn("gigaam_mod.GigaamStt()", self.main)
        self.assertIn("работаю на Whisper", self.main)

    def test_build_stt_chooses_gigaam_or_falls_back(self):
        from core import main as main_mod
        from core import gigaam as gmod

        class FakeWhisper:
            def __init__(self, *a, **k):
                self.kind = "whisper"

        class FakeGigaam:
            def __init__(self):
                self.kind = "gigaam"

        class Dummy:
            settings = {"stt_engine": "gigaam"}

        orig_stt = main_mod.Stt
        orig_avail = gmod.available
        orig_giga = gmod.GigaamStt
        try:
            main_mod.Stt = FakeWhisper
            gmod.GigaamStt = FakeGigaam
            # Моделей нет → откат на Whisper, без исключения.
            gmod.available = lambda: False
            got = main_mod.Kara._build_stt(Dummy())
            self.assertEqual(got.kind, "whisper")
            # Модели на месте → GigaAM.
            gmod.available = lambda: True
            got = main_mod.Kara._build_stt(Dummy())
            self.assertEqual(got.kind, "gigaam")
            # whisper в настройках → Whisper, даже если GigaAM готова.
            class Dummy2:
                settings = {"stt_engine": "whisper"}

            got = main_mod.Kara._build_stt(Dummy2())
            self.assertEqual(got.kind, "whisper")
        finally:
            main_mod.Stt = orig_stt
            gmod.available = orig_avail
            gmod.GigaamStt = orig_giga

    def test_gigaam_is_optional_for_other_install(self):
        # Импорт модуля и статус без моделей/движка не должны бросать.
        from core import gigaam

        st = gigaam.status()
        self.assertIn("models_dir", st)
        self.assertIsInstance(st["ready"], bool)



class _FakeMatch:
    def __init__(self, verdict, name="", score=0.0):
        self.verdict = verdict
        self.name = name
        self.score = score


class GigaamNamingTests(KaraTestCase, unittest.TestCase):
    """Диаризация → имена из голосовых профилей (вариант А, 26.12.2026)."""

    def setUp(self):
        super().setUp()
        from core.tools import audio_transcribe as at
        from core import gigaam

        self.at = at
        self.g = gigaam
        self._orig_core = at._CORE
        self.addCleanup(lambda: at.set_core(self._orig_core))

    def test_cluster_samples_joins_each_speaker(self):
        import numpy as np

        s = np.arange(16000 * 3, dtype="float32")
        turns = [
            {"start": 0.0, "end": 1.0, "speaker": 0},
            {"start": 1.5, "end": 2.5, "speaker": 1},
            {"start": 2.6, "end": 3.0, "speaker": 0},
        ]
        out = self.g.cluster_samples(s, turns)
        self.assertEqual(sorted(out), [0, 1])
        self.assertEqual(len(out[0]), 16000 + 6400)
        self.assertEqual(len(out[1]), 16000)

    def test_format_diarized_with_labels(self):
        turns = [
            {"start": 0.0, "end": 2.0, "speaker": 0, "text": "Привет"},
            {"start": 3.0, "end": 5.0, "speaker": 1, "text": "Здравствуй"},
        ]
        anon = self.g.format_diarized(turns)
        self.assertIn("[00:00] Спикер 1: Привет", anon)
        self.assertIn("[00:03] Спикер 2: Здравствуй", anon)
        named = self.g.format_diarized(turns, {1: "Владимир"})
        self.assertIn("[00:03] Владимир: Здравствуй", named)
        self.assertIn("[00:00] Спикер 1: Привет", named)

    def _run_tool(self, verdict="owner", name="Владимир", score=0.73, enabled=True,
                  use_core=True):
        import numpy as np
        from unittest import mock

        g = self.g
        turns = [
            {"start": 0.0, "end": 1.3, "speaker": 0, "text": "Привет"},
            {"start": 1.4, "end": 2.4, "speaker": 1, "text": "Здравствуй"},
        ]
        samples = np.zeros(16000 * 3, dtype="float32")

        class V:
            def profiles(self):
                return [{"name": "Владимир"}]

            def identify(self, audio, rate):
                # спикер 0: 1.3 с → спрашиваем профиль; спикер 1: 1.0 с → мимо
                if len(audio) >= int(1.25 * rate):
                    return _FakeMatch(verdict, name, score)
                return _FakeMatch("other", "", 0.2)

        class C:
            settings = {"voice_id_enabled": enabled}

            def voice_id_instance(self):
                return V()

        self.at.set_core(C() if use_core else None)
        res = {"text": g.format_diarized(turns), "speakers": 2, "turns": turns,
               "duration": 3.0, "seconds": 0.1, "file": "x.wav"}
        with mock.patch.object(g, "available", lambda: True), \
             mock.patch.object(g, "transcribe_diarized", lambda *a, **k: res), \
             mock.patch.object(g, "read_audio", lambda path: (samples, 3.0)):
            return self.at.transcribe_audio_tool({"path": "x.wav"}, None)

    def test_owner_verdict_gives_profile_name(self):
        out = self._run_tool(verdict="owner", name="Владимир", score=0.73)
        self.assertIn("[00:00] Владимир: Привет", out)
        self.assertIn("[00:01] Спикер 2: Здравствуй", out, "чужой голос остаётся анонимным")
        self.assertIn("Узнаны по сохранённым профилям: Владимир (сходство 0.73)", out)

    def test_unsure_verdict_is_a_hypothesis(self):
        out = self._run_tool(verdict="unsure", name="Владимир", score=0.53)
        self.assertIn("[00:00] Владимир (неуверенно): Привет", out)
        self.assertIn("— неуверенно", out)

    def test_without_core_or_disabled_voice_id_is_anonymous(self):
        out = self._run_tool(verdict="owner", use_core=False)
        self.assertNotIn("Владимир", out)
        out = self._run_tool(verdict="owner", enabled=False)
        self.assertNotIn("Владимир", out)


if __name__ == "__main__":
    unittest.main()
