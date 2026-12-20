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


if __name__ == "__main__":
    unittest.main()
