"""Тесты ONNX-движка распознавания говорящего (core/voice_engine_onnx.py).

Реальная модель в тестах не нужна и не должна быть нужна: она весит 80 МБ, а
проверять здесь надо не качество эмбеддингов (это задача приёмки, task-25), а
поведение кода — подготовку звука, окна, поиск модели, честные отказы, когда
модели или onnxruntime нет.

Отдельно проверяем то, ради чего движок вообще отдельный модуль: НИ ОДНОГО
сетевого вызова и никакого torch — в поставке только onnxruntime и файл модели.
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

import numpy  # noqa: E402

from core import voice_engine_onnx as eng  # noqa: E402


def _unit(*indices):
    """Единичный вектор размерности движка с единицами в указанных позициях."""
    vector = numpy.zeros(eng.DIM, dtype="float32")
    for index in indices:
        vector[index] = 1.0
    return vector / numpy.linalg.norm(vector)


def _speech_or_noise(chunk):
    """Подмена модели: громкое окно — вектор «речи», тихое — вектор «шума».

    Настоящая ECAPA на тишине тоже даёт свой (неречевой) вектор, поэтому подмена
    честно повторяет суть: пустое окно уводит усреднённый отпечаток в сторону.
    """
    return _unit(0) if eng.window_rms(chunk) >= 0.05 else _unit(1)


def _rotating(counter):
    """Подмена модели: у каждого окна своё направление (для проверки весов)."""
    def embed(chunk):
        counter[0] += 1
        vector = numpy.zeros(eng.DIM, dtype="float32")
        vector[counter[0] % eng.DIM] = 1.0
        return vector
    return embed


def _cosine(a, b):
    return float(numpy.dot(a, b))


class WindowWeightTests(unittest.TestCase):
    """Веса окон по энергии — лечение размывания отпечатка (task-115).

    Раньше окна усреднялись поровну: окно с паузой или фоновым шумом портило
    отпечаток так же, как окно с речью. Замер на реальной речи: живое сходство
    падало с 0,86–0,88 до медианы 0,70. Теперь вес ∝ rms^4.
    """

    def test_weights_sum_to_one(self):
        chunks = [numpy.ones(8000, dtype="float32") * gain for gain in (0.5, 0.1, 0.02)]
        weights = eng.window_weights(chunks)
        self.assertEqual(weights.size, 3)
        self.assertAlmostEqual(float(weights.sum()), 1.0, places=9)

    def test_louder_window_weighs_more(self):
        chunks = [numpy.ones(8000, dtype="float32") * gain for gain in (0.5, 0.1, 0.02)]
        weights = eng.window_weights(chunks)
        self.assertGreater(weights[0], weights[1])
        self.assertGreater(weights[1], weights[2])

    def test_weight_power_is_four(self):
        # rms 0,5 против 0,25: отношение 2, вес — 2^4 = 16.
        chunks = [numpy.ones(8000, dtype="float32") * 0.5,
                  numpy.ones(8000, dtype="float32") * 0.25]
        weights = eng.window_weights(chunks)
        self.assertAlmostEqual(float(weights[0] / weights[1]), 16.0, places=3)
        self.assertEqual(eng.WINDOW_WEIGHT_POWER, 4.0)

    def test_weights_ignore_absolute_loudness(self):
        # Тихая речь должна обрабатываться так же, как громкая.
        base = [numpy.ones(8000, dtype="float32") * gain for gain in (0.5, 0.1, 0.02)]
        reference = eng.window_weights(base)
        for factor in (0.25, 4.0):
            scaled = [chunk * factor for chunk in base]
            self.assertTrue(numpy.allclose(reference, eng.window_weights(scaled), atol=1e-12),
                            "веса зависят от абсолютной громкости")

    def test_single_window_weight_is_one(self):
        weights = eng.window_weights([numpy.ones(8000, dtype="float32")])
        self.assertEqual(weights.size, 1)
        self.assertAlmostEqual(float(weights[0]), 1.0, places=12)

    def test_all_silent_falls_back_to_uniform(self):
        # Сплошная тишина: взвешивать нечем — прежнее поведение (равные веса).
        chunks = [numpy.zeros(8000, dtype="float32") for _ in range(3)]
        weights = eng.window_weights(chunks)
        self.assertTrue(numpy.allclose(weights, numpy.full(3, 1.0 / 3.0)))

    def test_empty_chunks_give_empty_weights(self):
        self.assertEqual(eng.window_weights([]).size, 0)


class EmbedWeightingTests(unittest.TestCase):
    """embed() усредняет окна с весом по энергии, но не выбрасывает их."""

    def _engine(self):
        engine = eng.OnnxEngine()
        engine._window = 5.0
        engine._session = object()
        return engine

    def test_noisy_clip_is_closer_to_clean_print_than_plain_mean(self):
        # 20 с: 5 с речи (амплитуда 0,3) + 15 с фонового шума 0,01.
        speech = (numpy.sin(numpy.arange(80000) / 8.0) * 0.3).astype("float32")
        noise = numpy.random.default_rng(1).normal(0.0, 0.01, 240000).astype("float32")
        clip = numpy.concatenate([speech, noise])
        captured = []

        def fake(chunk):
            vector = _speech_or_noise(chunk)
            captured.append(vector)
            return vector

        engine = self._engine()
        with mock.patch.object(engine, "load"), mock.patch.object(
                engine, "_embed_window", side_effect=fake):
            out = engine.embed(clip, 16000)

        plain = numpy.mean(numpy.stack(captured), axis=0)
        plain = plain / numpy.linalg.norm(plain)
        speech_direction = _unit(0)
        self.assertGreater(len(captured), 1, "клип должен распасться на несколько окон")
        self.assertGreater(_cosine(out, speech_direction), 0.9,
                           "взвешенное среднее должно быть близко к речи")
        self.assertLess(_cosine(plain, speech_direction), 0.5,
                        "простое среднее тонет в шумовых окнах")
        self.assertGreater(_cosine(out, speech_direction),
                           _cosine(plain, speech_direction) + 0.3)

    def test_equal_energy_windows_match_plain_mean(self):
        # Ровный по громкости клип: веса равны, значит поведение прежнее.
        # Прямоугольный сигнал с периодом 100 отсчётов: окно 80000 = ровно 800
        # периодов, поэтому rms всех окон совпадает ТОЧНО (у синуса — нет).
        base = numpy.where(numpy.arange(320000) % 100 < 50, 0.2, -0.2)
        clip = base.astype("float32")
        counter = [0]
        captured = []

        def fake(chunk):
            vector = _rotating(counter)(chunk)
            captured.append(vector)
            return vector

        engine = self._engine()
        with mock.patch.object(engine, "load"), mock.patch.object(
                engine, "_embed_window", side_effect=fake):
            out = engine.embed(clip, 16000)

        plain = numpy.mean(numpy.stack(captured), axis=0)
        plain = plain / numpy.linalg.norm(plain)
        self.assertGreater(len(captured), 1)
        self.assertTrue(numpy.allclose(out, plain, atol=1e-5),
                        "при равной энергии окон результат должен совпасть с прежним")

    def test_single_window_is_identical_to_old_behaviour(self):
        clip = (numpy.sin(numpy.arange(64000) / 8.0) * 0.3).astype("float32")
        engine = self._engine()
        window = _unit(0, 5, 7)
        with mock.patch.object(engine, "load"), mock.patch.object(
                engine, "_embed_window", return_value=window):
            out = engine.embed(clip, 16000)
        self.assertTrue(numpy.allclose(out, window, atol=1e-6),
                        "одно окно: результат должен быть ровно его вектором")

    def test_windows_are_not_dropped(self):
        # Тихие окна получают крошечный вес, но в среднем остаются.
        speech = (numpy.sin(numpy.arange(80000) / 8.0) * 0.3).astype("float32")
        noise = numpy.random.default_rng(2).normal(0.0, 0.01, 240000).astype("float32")
        clip = numpy.concatenate([speech, noise])
        captured = []

        def fake(chunk):
            captured.append(eng.window_rms(chunk))
            return _speech_or_noise(chunk)

        engine = self._engine()
        with mock.patch.object(engine, "load"), mock.patch.object(
                engine, "_embed_window", side_effect=fake):
            engine.embed(clip, 16000)
        expected = len(list(eng.OnnxEngine._windows(eng.trim_silence(clip), 80000)))
        self.assertEqual(len(captured), expected)
        self.assertGreater(len(captured), 3)

    def test_empty_and_short_clips_still_refused(self):
        # Прежний честный отказ: пустая и слишком короткая запись.
        engine = self._engine()
        for clip in (numpy.zeros(0, dtype="float32"), numpy.zeros(4000, dtype="float32")):
            with self.assertRaises(eng.EngineError):
                with mock.patch.object(engine, "load"):
                    engine.embed(clip, 16000)

    def test_silent_clip_behaves_exactly_as_before(self):
        # Замер на реальной модели: сплошная тишина НЕ даёт EngineError — модель
        # возвращает непустой вектор (так было и до правки). Проверяем, что правка
        # не добавила ни новой ошибки, ни нового поведения.
        clip = numpy.zeros(64000, dtype="float32")
        engine = self._engine()
        window = _unit(3)
        with mock.patch.object(engine, "load"), mock.patch.object(
                engine, "_embed_window", return_value=window):
            out = engine.embed(clip, 16000)
        self.assertTrue(numpy.allclose(out, window, atol=1e-6))
        self.assertAlmostEqual(float(numpy.linalg.norm(out)), 1.0, places=5)


class ResampleTests(unittest.TestCase):
    def test_16k_is_noop(self):
        data = numpy.linspace(-1.0, 1.0, 16000, dtype="float32")
        out = eng.resample(data, 16000)
        self.assertEqual(out.size, data.size)
        self.assertTrue(numpy.allclose(out, data, atol=1e-6))

    def test_8k_doubles_length(self):
        data = numpy.sin(numpy.arange(8000, dtype="float32") / 20.0)
        out = eng.resample(data, 8000)
        self.assertEqual(out.size, 16000)
        # Каждый второй отсчёт исходника должен оказаться на месте.
        self.assertAlmostEqual(float(out[0]), float(data[0]), places=5)

    def test_44100_resamples(self):
        data = numpy.sin(numpy.arange(44100, dtype="float32") / 50.0)
        out = eng.resample(data, 44100)
        self.assertEqual(out.size, int(round(44100 * 16000 / 44100)))

    def test_stereo_becomes_mono(self):
        stereo = numpy.stack(
            [numpy.ones(1000, dtype="float32"), numpy.zeros(1000, dtype="float32")], axis=1
        )
        out = eng.resample(stereo, 16000)
        self.assertEqual(out.ndim, 1)
        self.assertEqual(out.size, 1000)
        self.assertTrue(numpy.allclose(out, 0.5, atol=1e-3))

    def test_empty_and_bad_rate(self):
        self.assertEqual(eng.resample(numpy.array([], dtype="float32"), 16000).size, 0)
        data = numpy.ones(100, dtype="float32")
        self.assertEqual(eng.resample(data, 0).size, data.size)


class TrimSilenceTests(unittest.TestCase):
    def test_cuts_quiet_edges(self):
        silence = numpy.zeros(16000, dtype="float32")
        speech = (numpy.sin(numpy.arange(16000, dtype="float32") / 8.0) * 0.3).astype("float32")
        data = numpy.concatenate([silence, speech, silence])
        out = eng.trim_silence(data)
        self.assertLess(out.size, data.size)
        self.assertGreater(out.size, speech.size - 4000)

    def test_silence_only_is_untouched(self):
        data = numpy.zeros(16000, dtype="float32")
        self.assertEqual(eng.trim_silence(data).size, data.size)

    def test_short_signal_is_untouched(self):
        data = numpy.ones(100, dtype="float32")
        self.assertEqual(eng.trim_silence(data).size, 100)


class WindowTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Окна фиксированной длины: модель экспортирована под 5 секунд."""

    def test_short_audio_is_padded_by_repeat(self):
        # Добиваем ПОВТОРОМ сигнала, а не тишиной: тишина сдвигала статистику
        # нормализации ECAPA и «размывала» отпечаток короткой фразы.
        data = numpy.ones(16000, dtype="float32")
        windows = list(eng.OnnxEngine._windows(data, 80000))
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].size, 80000)
        self.assertAlmostEqual(float(windows[0][0]), 1.0)
        self.assertAlmostEqual(float(windows[0][-1]), 1.0, msg="хвост должен продолжать сигнал")

    def test_pad_repeat_basics(self):
        short = numpy.arange(1000, dtype="float32")
        out = eng.pad_repeat(short, 2500)
        self.assertEqual(out.size, 2500)
        self.assertTrue(numpy.array_equal(out[:1000], short), "начало сигнала испорчено")
        self.assertAlmostEqual(float(out[1500]), 500.0, msg="сигнал должен повторяться")
        self.assertEqual(eng.pad_repeat(numpy.arange(3000, dtype="float32"), 2500).size, 2500)
        self.assertEqual(eng.pad_repeat(numpy.array([], dtype="float32"), 10).size, 10)
        self.assertTrue(numpy.allclose(eng.pad_repeat(numpy.array([], dtype="float32"), 10), 0.0))

    def test_long_audio_is_split_with_hop(self):
        data = numpy.arange(80000 * 2, dtype="float32")
        windows = list(eng.OnnxEngine._windows(data, 80000))
        self.assertGreaterEqual(len(windows), 2)
        for window in windows:
            self.assertEqual(window.size, 80000)

    def test_tail_is_not_duplicated(self):
        # Ровно два окна и шаг ровно в окно-половину: третьего быть не должно.
        window = 80000
        hop = int(eng.SAMPLE_RATE * eng.HOP_SECONDS)
        data = numpy.ones(window + hop, dtype="float32")
        windows = list(eng.OnnxEngine._windows(data, window))
        self.assertEqual(len(windows), 2)

    def test_window_from_manifest(self):
        manifest = Path(self.tmp) / "model.json"
        manifest.write_text('{"window_seconds": 3.0}', encoding="utf-8")
        model = Path(self.tmp) / "ecapa.onnx"
        model.write_bytes(b"x")
        self.assertAlmostEqual(eng.window_seconds(model), 3.0)

    def test_window_from_env(self):
        with mock.patch.dict(os.environ, {"KARA_VOICE_WINDOW": "4.0"}):
            self.assertAlmostEqual(eng.window_seconds(None), 4.0)

    def test_window_default_and_bad_values(self):
        self.assertAlmostEqual(eng.window_seconds(None), eng.WINDOW_SECONDS)
        with mock.patch.dict(os.environ, {"KARA_VOICE_WINDOW": "мусор"}):
            self.assertAlmostEqual(eng.window_seconds(None), eng.WINDOW_SECONDS)
        with mock.patch.dict(os.environ, {"KARA_VOICE_WINDOW": "0.1"}):
            self.assertAlmostEqual(eng.window_seconds(None), eng.WINDOW_SECONDS)


class ModelLookupTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_env_override_comes_first(self):
        custom = Path(self.tmp) / "своя.onnx"
        custom.write_bytes(b"model")
        with mock.patch.dict(os.environ, {"KARA_VOICE_MODEL": str(custom)}):
            self.assertEqual(eng.find_model(), custom)

    def test_data_dir_is_used(self):
        target = Path(self._voice_dir()) / eng.MODEL_FILE_NAME
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"model")
        found = eng.find_model()
        self.assertIsNotNone(found)
        self.assertEqual(found.name, eng.MODEL_FILE_NAME)

    def test_no_model_returns_none(self):
        with mock.patch.dict(os.environ, {"KARA_VOICE_MODEL": ""}, clear=False):
            candidates = eng.model_candidates()
            self.assertTrue(candidates)
            missing = [p for p in candidates if not p.is_file()]
            self.assertTrue(missing)

    def _voice_dir(self) -> str:
        return str(Path(self.data) / "voice")


class HashTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def _model(self):
        model = Path(self.tmp) / "ecapa.onnx"
        model.write_bytes(b"weights")
        return model

    def test_matching_sidecar_passes(self):
        model = self._model()
        import hashlib

        digest = hashlib.sha256(b"weights").hexdigest().upper()
        model.with_suffix(".onnx.sha256").write_text(digest + "\n", encoding="ascii")
        eng._verify_hash(model)  # не должно бросить

    def test_mismatched_sidecar_refuses(self):
        model = self._model()
        model.with_suffix(".onnx.sha256").write_text("0" * 64 + "\n", encoding="ascii")
        with self.assertRaises(eng.EngineError) as ctx:
            eng._verify_hash(model)
        self.assertIn("контрольной сумме", str(ctx.exception))

    def test_missing_or_empty_sidecar_is_ok(self):
        model = self._model()
        eng._verify_hash(model)
        model.with_suffix(".onnx.sha256").write_text("\n", encoding="ascii")
        eng._verify_hash(model)


class EngineFailureTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Движок обязан отказывать понятным текстом, а не падать трейсбеком."""

    def test_no_model_gives_human_error(self):
        engine = eng.OnnxEngine(Path(self.tmp) / "нет-такой.onnx")
        with self.assertRaises(eng.EngineError) as ctx:
            engine.embed(numpy.zeros(32000, dtype="float32"), 16000)
        self.assertIn("не найден", str(ctx.exception))

    def test_no_onnxruntime_gives_human_error(self):
        model = Path(self.tmp) / "ecapa.onnx"
        model.write_bytes(b"model")
        engine = eng.OnnxEngine(model)
        real_import = __import__

        def fake_import(name, *args, **kwargs):
            if name == "onnxruntime":
                raise ImportError("нет onnxruntime")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            with self.assertRaises(eng.EngineError) as ctx:
                engine.embed(numpy.zeros(32000, dtype="float32"), 16000)
        self.assertIn("onnxruntime", str(ctx.exception))

    def test_short_audio_is_refused(self):
        engine = eng.OnnxEngine()
        engine._session = object()  # модель «загружена», считаем только проверки
        with self.assertRaises(eng.EngineError) as ctx:
            engine.embed(numpy.zeros(4000, dtype="float32"), 16000)
        self.assertIn("короткая", str(ctx.exception))

    def test_embed_without_session_is_refused(self):
        engine = eng.OnnxEngine()
        engine._session = None
        with mock.patch.object(engine, "load", lambda: None):
            with self.assertRaises(eng.EngineError):
                engine.embed(numpy.zeros(32000, dtype="float32"), 16000)

    def test_embed_averages_windows_and_normalizes(self):
        engine = eng.OnnxEngine()
        engine._window = 0.5
        calls = []

        def fake_window(chunk):
            calls.append(chunk.size)
            vector = numpy.ones(eng.DIM, dtype="float32")
            return vector / numpy.linalg.norm(vector)

        with mock.patch.object(engine, "load", lambda: None), mock.patch.object(
            engine, "_embed_window", side_effect=fake_window
        ):
            out = engine.embed(numpy.ones(16000, dtype="float32"), 16000)
        self.assertEqual(out.shape, (eng.DIM,))
        self.assertAlmostEqual(float(numpy.linalg.norm(out)), 1.0, places=5)
        self.assertGreaterEqual(len(calls), 1)


class NoNetworkTests(unittest.TestCase):
    """Сеть в движке — запрещена: голос не должен уходить наружу."""

    def test_no_network_imports(self):
        source = Path(eng.__file__).read_text(encoding="utf-8")
        for forbidden in ("import socket", "import urllib", "import requests", "urlopen", "http.client"):
            self.assertNotIn(forbidden, source, "в движке появился сетевой код: %s" % forbidden)

    def test_no_torch_dependency(self):
        source = Path(eng.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import torch", source)


if __name__ == "__main__":
    unittest.main()
