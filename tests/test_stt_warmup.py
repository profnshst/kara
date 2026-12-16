"""Распознавание: процессор по умолчанию, честный лог, прогрев (task-89).

Решение владельца 16.11.2026: «пусть распознавание останется на процессоре, у
меня нет тензорных ядер». GTX 1070 Ti — Pascal: int8/dp4a там нет, CUDA-библиотек
в сборке нет, поэтому попытка GPU всё равно откатывалась на CPU, но писала в
журнал пугающий WARNING — как будто Кара сломалась.
"""

import asyncio
import pathlib
import subprocess
import sys
import threading
import unittest
from unittest import mock

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import config, main as main_mod, stt

#: core/stt.py импортирует faster_whisper лениво (в __init__),
#: поэтому подменяем класс у самого модуля.
import faster_whisper


class FakeWhisperModel:
    """Подмена faster_whisper.WhisperModel: без модели и без загрузки."""

    created = []
    fail = {}

    def __init__(self, model_size, device, compute_type):
        FakeWhisperModel.created.append((device, compute_type))
        error = FakeWhisperModel.fail.get((device, compute_type))
        if error is not None:
            raise error

    def transcribe(self, path, **kwargs):
        return iter([]), None


class SttDeviceTests(KaraTestCase, unittest.TestCase):
    """Какое устройство выбирается и что об этом пишется в журнал."""

    def patch_model(self, fail=None):
        FakeWhisperModel.created = []
        FakeWhisperModel.fail = fail or {}
        # Подмена библиотеки: заодно фиксируем возможность hotwords у заглушки.
        # Иначе ленивая проверка в core/stt.py посчитает её по FAKE и запомнит
        # результат — тест на подсказки в другом модуле упал бы от порядка прогона.
        flag = mock.patch.object(stt, "_SUPPORTS_HOTWORDS", False)
        flag.start()
        self.addCleanup(flag.stop)
        patcher = mock.patch.object(faster_whisper, "WhisperModel", FakeWhisperModel)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_default_device_is_cpu(self):
        """Без WHISPER_DEVICE в окружении считаем на процессоре."""
        env = {key: value for key, value in __import__("os").environ.items()
               if key != "WHISPER_DEVICE"}
        env["KARA_DATA_DIR"] = str(self.tempdir)
        code = (
            "import sys; sys.path.insert(0, r'%s'); "
            "from core import config; print(config.WHISPER_DEVICE)"
        ) % pathlib.Path(config.__file__).resolve().parent.parent
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, env=env
        )
        self.assertEqual(result.stdout.strip(), "cpu", result.stderr[-300:])
        # И сам дефолт в коде — процессор, а не auto.
        source = pathlib.Path(config.__file__).read_text(encoding="utf-8")
        self.assertIn('WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")', source)

    def test_auto_without_cuda_falls_back_quietly(self):
        """auto без CUDA — это норма: INFO про процессор, никакого WARNING."""
        self.patch_model({("auto", "int8"): RuntimeError("Library cublas64_12.dll not found")})

        with self.assertLogs("kara.stt", level="INFO") as logs:
            engine = stt.Stt("small", "auto", "int8")

        self.assertEqual(engine.device, "cpu")
        self.assertEqual(
            FakeWhisperModel.created, [("auto", "int8"), ("cpu", "int8")]
        )
        text = "\n".join(logs.output)
        self.assertIn("работаю на процессоре", text)
        self.assertNotIn("WARNING", text, "испуга в журнале быть не должно")
        self.assertIn("Распознавание: cpu/int8", text)

    def test_cpu_failure_stays_warning(self):
        """А вот отказ CPU — настоящая поломка, о ней предупреждаем."""
        self.patch_model({("cpu", "float32"): RuntimeError("модель не загрузилась")})

        with self.assertLogs("kara.stt", level="WARNING") as logs:
            engine = stt.Stt("small", "cpu", "float32")

        self.assertIsNotNone(engine)
        self.assertTrue(any("WARNING" in line for line in logs.output))

    def test_explicit_cuda_is_respected(self):
        """Кому GPU правда нужен — тот задаёт cuda и получает cuda."""
        self.patch_model()

        with self.assertLogs("kara.stt", level="INFO") as logs:
            engine = stt.Stt("small", "cuda", "int8")

        self.assertEqual(engine.device, "cuda")
        self.assertEqual(FakeWhisperModel.created, [("cuda", "int8")])
        self.assertIn("Распознавание: cuda/int8", "\n".join(logs.output))

    def test_all_candidates_failing_raises(self):
        self.patch_model(
            {
                ("cuda", "int8"): RuntimeError("нет CUDA"),
                ("cpu", "int8"): RuntimeError("нет модели"),
            }
        )
        with self.assertRaises(RuntimeError):
            stt.Stt("small", "cuda", "int8")


class SttWarmupTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Прогрев распознавания при старте: фоном, без падения и без дублей."""

    def stub_kara(self, ensure=None):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.stt = None
        kara._stt_lock = threading.Lock()
        if ensure is not None:
            kara.ensure_stt = ensure
        return kara

    async def test_warm_stt_calls_ensure_stt(self):
        calls = []

        def ensure():
            calls.append(1)
            return "модель"

        kara = self.stub_kara(ensure)
        await kara._warm_stt()

        self.assertEqual(calls, [1], "прогрев обязан создать модель")

    async def test_warm_stt_error_does_not_break_startup(self):
        calls = []

        def ensure():
            calls.append(1)
            raise RuntimeError("модели нет")

        kara = self.stub_kara(ensure)
        self.assertIsNone(await kara._warm_stt())  # не бросает: запуск важнее прогрева
        self.assertEqual(calls, [1], "прогрев даже не попытался создать модель")

    async def test_warm_stt_without_ensure_does_not_raise(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        self.assertIsNone(await kara._warm_stt())

    async def test_warmup_is_scheduled_at_start_and_does_not_block(self):
        """Прогрев ставится в очередь рядом с прогревом синтеза, а не ждётся."""
        source = pathlib.Path(main_mod.__file__).read_text(encoding="utf-8")
        self.assertIn("asyncio.create_task(self._warm_stt())", source)
        self.assertIn("asyncio.create_task(self._warm_tts())", source)
        # Между ними нет await: запуск не должен ждать создания модели.
        start_block = source.split("def _warm_stt", 1)[0]
        self.assertNotIn("await self._warm_stt()", start_block, "прогрев ждут, а не запускают фоном")

    def test_ensure_stt_builds_model_once_under_threads(self):
        """Прогрев и первый ход могут прийти одновременно — модель одна."""
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.stt = None
        kara._stt_lock = threading.Lock()
        created = []

        def build():
            created.append(1)
            return mock.Mock()

        #: 16.12.2026: Stt получает ещё и language=... — заглушка принимает параметры.
        with mock.patch.object(main_mod, "Stt", lambda *a, **k: build()):
            threads = [threading.Thread(target=kara.ensure_stt) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        self.assertEqual(len(created), 1, "модель создана больше одного раза")
        self.assertIsNotNone(kara.stt)


class EnvTemplatesTests(KaraTestCase, unittest.TestCase):
    """Шаблоны поставки не должны возвращать auto."""

    def test_env_example_and_installer_use_cpu(self):
        root = pathlib.Path(config.__file__).resolve().parent.parent
        example = (root / ".env.example").read_text(encoding="utf-8")
        self.assertIn("WHISPER_DEVICE=cpu", example)
        installer = (root / "installer" / "kara.iss").read_text(encoding="utf-8")
        self.assertIn("'WHISPER_DEVICE=cpu'", installer)
        self.assertNotIn("'WHISPER_DEVICE=auto'", installer)


if __name__ == "__main__":
    unittest.main()