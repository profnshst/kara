"""Служба локального голоса: обрезка текста и «занято» (task-133).

Проверяем HTTP-поведение из находок аудита task-124: длинный текст больше не
обрезается молча (клиент получает заголовок X-Truncated), а занятый синтез
отвечает 503 с Retry-After, а не молчит до таймаута клиента.

СТРАХОВКА ДАННЫХ: каталог компонента уводится в %TEMP% ДО импорта службы —
тест не должен ни читать, ни писать в %LOCALAPPDATA%\\Kara. Служба поднимается
на 127.0.0.1 со свободным портом (0), рабочая служба владельца не затрагивается.
"""

import atexit
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import numpy

TOKEN = "test-token"

#: Каталог компонента — ТОЛЬКО временный, и строго до импорта службы.
_RUN_DIR = Path(tempfile.mkdtemp(prefix="kara_service_test_"))
(_RUN_DIR / "voice").mkdir(parents=True, exist_ok=True)
(_RUN_DIR / "token.txt").write_text(TOKEN, encoding="utf-8")
os.environ["KARA_LOCAL_VOICE_DIR"] = str(_RUN_DIR)
os.environ["KARA_LOCAL_VOICE_TOKEN_FILE"] = str(_RUN_DIR / "token.txt")
atexit.register(shutil.rmtree, _RUN_DIR, ignore_errors=True)

_LOCAL_DIR = Path(__file__).resolve().parent.parent / "voice-local"
if str(_LOCAL_DIR) not in sys.path:
    sys.path.insert(0, str(_LOCAL_DIR))

import server as service  # noqa: E402  (импорт строго после установки KARA_LOCAL_VOICE_DIR)

#: Служба запомнила пути при импорте — возвращаем окружение как было, чтобы наши
#: переменные не влияли на другие тесты.
os.environ.pop("KARA_LOCAL_VOICE_TOKEN_FILE", None)
os.environ.pop("KARA_LOCAL_VOICE_DIR", None)


class FakeService:
    """Двойник службы: тот же замок/интерфейс, что у VoiceService, без моделей."""

    def __init__(self):
        self._lock = threading.RLock()
        self.last_synth_seconds = 0.01
        self.texts = []

    def acquire(self, timeout=None):
        return self._lock.acquire(timeout=2.0 if timeout is None else float(timeout))

    def release(self):
        try:
            self._lock.release()
        except RuntimeError:
            pass

    def say(self, text):
        self.texts.append(text)
        return numpy.zeros(2400, dtype="float32"), 24000

    def state(self):
        return {"ok": True}


class ServiceHttpTests(unittest.TestCase):
    """Поведение /say: заголовок об обрезке и честное «занято»."""

    def setUp(self):
        self.fake = FakeService()
        patcher = mock.patch.object(service, "SERVICE", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _serve(self):
        httpd = service.ThreadingHTTPServer(("127.0.0.1", 0), service.Handler)
        httpd.daemon_threads = True
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2.0)

        self.addCleanup(stop)
        return httpd, "http://127.0.0.1:%d/say" % httpd.server_address[1]

    def _post(self, url, text):
        body = json.dumps({"text": text, "format": "pcm"}, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"X-Kara-Token": TOKEN, "Content-Type": "application/json"},
        )
        return urllib.request.urlopen(request, timeout=5)

    def test_long_text_is_reported_as_truncated(self):
        """Обрезка текста видна клиенту, а не происходит молча."""
        with mock.patch.object(service, "MAX_TEXT_CHARS", 10):
            _httpd, url = self._serve()
            with self._post(url, "это очень длинный текст для синтеза") as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get("X-Truncated"), "1")

    def test_short_text_has_no_truncated_header(self):
        with mock.patch.object(service, "MAX_TEXT_CHARS", 500):
            _httpd, url = self._serve()
            with self._post(url, "коротко") as response:
                self.assertEqual(response.status, 200)
                self.assertIsNone(response.headers.get("X-Truncated"))

    def test_busy_synthesis_answers_503_with_retry_after(self):
        """Второй /say не ждёт молча: 503 «занято» + Retry-After."""
        started = threading.Event()
        release = threading.Event()
        outer = self

        class Blocking(FakeService):
            def say(self, text):
                started.set()
                release.wait(5.0)
                return outer.fake.say(text)

        blocking = Blocking()
        with mock.patch.object(service, "SERVICE", blocking), mock.patch.object(
            service, "SAY_BUSY_TIMEOUT", 0.1
        ):
            _httpd, url = self._serve()
            first = {}

            def call():
                try:
                    with self._post(url, "первый") as response:
                        first["status"] = response.status
                except Exception as e:  # noqa: BLE001 — фиксируем и падаем в ассерте
                    first["error"] = e

            worker = threading.Thread(target=call, daemon=True)
            worker.start()
            self.assertTrue(started.wait(5.0), "первый синтез не начался")

            with self.assertRaises(urllib.error.HTTPError) as caught:
                self._post(url, "второй")

            self.assertEqual(caught.exception.code, 503)
            self.assertEqual(
                caught.exception.headers.get("Retry-After"),
                str(service.RETRY_AFTER_SECONDS),
            )

            release.set()
            worker.join(timeout=5.0)
            self.assertEqual(first.get("status"), 200, first.get("error"))


class CutTextTests(unittest.TestCase):
    """cut_text: обрезка с честной записью в журнал."""

    def test_long_text_is_cut_and_logged(self):
        with mock.patch.object(service, "MAX_TEXT_CHARS", 10):
            cut = service.cut_text("х" * 25)
        self.assertEqual(len(cut), 10)
        self.assertIn("обрезан", service.LOG_FILE.read_text(encoding="utf-8"))

    def test_short_text_is_kept(self):
        with mock.patch.object(service, "MAX_TEXT_CHARS", 100):
            self.assertEqual(service.cut_text("коротко"), "коротко")


if __name__ == "__main__":
    unittest.main()
