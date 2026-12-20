# -*- coding: utf-8 -*-
"""CUDA-самолечение голосовой службы (20.12.2026).

После замены видеокарты служба стартовала через ~80 с после загрузки Windows,
когда CUDA ещё не поднялась: `torch.cuda.is_available()` вернул False, а
устройство выбиралось один раз в `__init__` — F5 остался на CPU: 26–44 с на
фразу вместо 1,5 с («голос не поднимается»). Теперь перед загрузкой модели
CUDA перепроверяется: стала доступна — переключаемся на видеокарту.
"""

import atexit
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: Каталог компонента — ТОЛЬКО временный, и строго до импорта службы.
_RUN_DIR = Path(tempfile.mkdtemp(prefix="kara_cuda_test_"))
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


class CudaSelfHealTests(unittest.TestCase):
    def _stub(self, device="cpu", cuda=True):
        class Stub:
            pass

        stub = Stub()
        stub._device = device
        stub._cuda_ready = staticmethod(lambda: cuda)
        return stub

    def test_cpu_switches_to_cuda_when_available(self):
        stub = self._stub("cpu", True)
        service.F5Engine._maybe_upgrade_to_cuda(stub, "F5")
        self.assertEqual(stub._device, "cuda")

    def test_stays_cpu_when_cuda_missing(self):
        stub = self._stub("cpu", False)
        service.F5Engine._maybe_upgrade_to_cuda(stub, "F5")
        self.assertEqual(stub._device, "cpu")

    def test_cuda_is_not_downgraded(self):
        stub = self._stub("cuda", False)
        service.F5Engine._maybe_upgrade_to_cuda(stub, "F5")
        self.assertEqual(stub._device, "cuda")

    def test_xtts_also_heals(self):
        stub = self._stub("cpu", True)
        service.XttsEngine._maybe_upgrade_to_cuda(stub, "XTTS")
        self.assertEqual(stub._device, "cuda")

    def test_broken_check_does_not_break_load(self):
        stub = self._stub("cpu", False)

        def boom():
            raise RuntimeError("нет CUDA")

        stub._cuda_ready = staticmethod(boom)
        service.F5Engine._maybe_upgrade_to_cuda(stub, "F5")  # не должно бросить
        self.assertEqual(stub._device, "cpu")

    def test_source_contract(self):
        text = (_LOCAL_DIR / "server.py").read_text(encoding="utf-8")
        self.assertIn('self._maybe_upgrade_to_cuda("F5")', text)
        self.assertIn('self._maybe_upgrade_to_cuda("XTTS")', text)
        self.assertIn("устройство %s", text, "в логе старта должно быть устройство")
        self.assertNotIn("SERVICE.device()", text, "device — property, не метод")


class PrecisionPolicyTests(unittest.TestCase):
    """Автовыбор точности по видеокарте (20.12.2026).

    F5-модель f5_tts сам грузит в float16 на CUDA с compute ≥ 7; TF32 — для
    fp32-частей (вокодер, XTTS) и только на Ampere+. На старых картах —
    безопасные fp16/fp32; без CUDA — cpu.
    """

    def test_no_cuda_is_cpu(self):
        self.assertEqual(service.precision_policy(None), "cpu")

    def test_pascal_and_older_is_fp32(self):
        for cap in ((5, 2), (6, 0), (6, 1)):
            self.assertEqual(service.precision_policy(cap), "fp32", cap)

    def test_volta_turing_is_fp16(self):
        for cap in ((7, 0), (7, 5)):
            self.assertEqual(service.precision_policy(cap), "fp16", cap)

    def test_ampere_and_newer_is_tf32(self):
        for cap in ((8, 0), (8, 6), (8, 9), (12, 0)):
            self.assertEqual(service.precision_policy(cap), "tf32", cap)

    def test_unknown_capability_is_safe(self):
        self.assertEqual(service.precision_policy(("x",)), "fp32")
        self.assertEqual(service.precision_policy(()), "fp32")

    def test_override(self):
        self.assertEqual(service.precision_policy((8, 6), "fp16"), "fp16")
        self.assertEqual(service.precision_policy((6, 1), "tf32"), "tf32")
        self.assertEqual(service.precision_policy(None, "fp32"), "fp32")

    @staticmethod
    def _fake():
        from types import SimpleNamespace

        calls = []
        ft = SimpleNamespace(
            backends=SimpleNamespace(
                cuda=SimpleNamespace(matmul=SimpleNamespace(allow_tf32=None)),
                cudnn=SimpleNamespace(allow_tf32=None),
            )
        )
        ft.set_float32_matmul_precision = lambda p: calls.append(p)
        return ft, calls

    def test_apply_tf32_on_ampere(self):
        ft, calls = self._fake()
        res = service.apply_precision(ft, capability=(8, 6))
        self.assertEqual(res["mode"], "tf32")
        self.assertTrue(ft.backends.cuda.matmul.allow_tf32)
        self.assertTrue(ft.backends.cudnn.allow_tf32)
        self.assertEqual(calls, ["high"])

    def test_apply_no_tf32_older(self):
        for cap, mode in (((7, 5), "fp16"), ((6, 1), "fp32"), (None, "cpu")):
            ft, calls = self._fake()
            res = service.apply_precision(ft, capability=cap)
            self.assertEqual(res["mode"], mode)
            self.assertFalse(ft.backends.cuda.matmul.allow_tf32, cap)
            self.assertFalse(ft.backends.cudnn.allow_tf32, cap)
            self.assertEqual(calls, ["highest"])

    def test_source_contract(self):
        text = (_LOCAL_DIR / "server.py").read_text(encoding="utf-8")
        self.assertEqual(text.count("apply_precision(torch)"), 2, "оба движка (F5, XTTS)")
        self.assertNotIn(
            "torch.backends.cuda.matmul.allow_tf32 = False", text,
            "жёсткого выключения TF32 в load() больше нет — решает политика",
        )
        self.assertIn('"precision"', text)
        self.assertIn("KARA_VOICE_PRECISION", text)


if __name__ == "__main__":
    unittest.main()
