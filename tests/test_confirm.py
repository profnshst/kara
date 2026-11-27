"""Подтверждения пользователя: «записать файл?» / «отправить форму?».

Владелец выбрал вариант «спрашивать перед записью и отправкой», поэтому запись
файла и отправка формы невозможны без явного ответа. Ответ приходит из окна
кнопками (confirm_result), а инструменты модели выполняются в рабочем потоке —
значит, проверяем и работу через поток, и поведение при таймауте.
"""

import asyncio
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import main as main_mod  # noqa: E402


class FakeBridge:
    """Мост-двойник: запоминает отправленное и умеет отвечать на подтверждение."""

    def __init__(self, clients: bool = True):
        self.sent = []
        self._clients = clients
        self.on_send = None

    def has_clients(self) -> bool:
        return self._clients

    async def send(self, payload: dict) -> None:
        self.sent.append(payload)
        if self.on_send is not None:
            self.on_send(payload)


def make_kara(bridge: FakeBridge) -> "main_mod.Kara":
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara.bridge = bridge
    kara._loop = None
    kara._confirm_waiters = {}
    return kara


class ConfirmAsyncTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_request_is_sent_and_true_answer_wins(self):
        bridge = FakeBridge()

        async def scenario():
            kara = make_kara(bridge)
            kara._loop = asyncio.get_running_loop()

            def answer(payload):
                if payload.get("type") == "confirm_request":
                    # Отвечаем так же, как это сделает окно.
                    kara._resolve_confirm({"id": payload["id"], "ok": True})

            bridge.on_send = answer
            result = await kara._confirm_async("Записать файл?", "file_write", 5.0)
            return result

        self.assertTrue(asyncio.run(scenario()))
        request = bridge.sent[0]
        self.assertEqual(request["type"], "confirm_request")
        self.assertEqual(request["kind"], "file_write")
        self.assertEqual(request["text"], "Записать файл?")
        self.assertIn("id", request)
        self.assertIn("Разрешить", request["ok_text"])
        self.assertIn("Отмена", request["cancel_text"])

    def test_false_answer_is_refusal(self):
        bridge = FakeBridge()

        async def scenario():
            kara = make_kara(bridge)
            kara._loop = asyncio.get_running_loop()
            bridge.on_send = lambda p: kara._resolve_confirm({"id": p["id"], "ok": False})
            return await kara._confirm_async("Отправить форму?", "form_submit", 5.0)

        self.assertFalse(asyncio.run(scenario()))

    def test_timeout_is_refusal(self):
        bridge = FakeBridge()  # никто не отвечает

        async def scenario():
            kara = make_kara(bridge)
            kara._loop = asyncio.get_running_loop()
            return await kara._confirm_async("Записать файл?", "file_write", 0.2)

        self.assertFalse(asyncio.run(scenario()), "без ответа должно быть «нет»")

    def test_unknown_id_is_ignored(self):
        kara = make_kara(FakeBridge())
        kara._resolve_confirm({"id": "нет-такого", "ok": True})  # не должно падать
        self.assertEqual(kara._confirm_waiters, {}, "чужой id создал ожидание")

    def test_waiter_is_cleared_after_answer(self):
        bridge = FakeBridge()

        async def scenario():
            kara = make_kara(bridge)
            kara._loop = asyncio.get_running_loop()
            bridge.on_send = lambda p: kara._resolve_confirm({"id": p["id"], "ok": True})
            await kara._confirm_async("Записать файл?", "file_write", 5.0)
            return kara._confirm_waiters

        self.assertEqual(asyncio.run(scenario()), {}, "ожидание не убрано после ответа")


class ConfirmThreadingTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Инструменты модели вызывают подтверждение из рабочего потока."""

    def test_request_confirm_works_from_thread(self):
        bridge = FakeBridge()
        result = {}

        def worker(kara):
            result["ok"] = kara.request_confirm("Записать файл «отчёт.docx»?", "file_write", 5.0)

        async def scenario():
            kara = make_kara(bridge)
            kara._loop = asyncio.get_running_loop()
            bridge.on_send = lambda p: kara._resolve_confirm({"id": p["id"], "ok": True})
            thread = threading.Thread(target=worker, args=(kara,), daemon=True)
            thread.start()
            for _ in range(200):
                await asyncio.sleep(0.01)
                if not thread.is_alive():
                    break
            thread.join(timeout=2.0)
            return thread.is_alive()

        alive = asyncio.run(scenario())
        self.assertFalse(alive, "поток не дождался подтверждения")
        self.assertTrue(result.get("ok"), "подтверждение из потока не сработало")

    def test_no_window_means_refusal_without_waiting(self):
        bridge = FakeBridge(clients=False)
        kara = make_kara(bridge)
        kara._loop = None
        import time

        started = time.monotonic()
        self.assertFalse(kara.request_confirm("Записать файл?", "file_write", 30.0))
        # Десятая доля запрошенного таймаута: «ждали 30 с» ловится, медленная
        # машина (прежние 1.0 с) больше не роняет проверку.
        self.assertLess(time.monotonic() - started, 3.0, "ждали таймаут, хотя окна нет")
        self.assertEqual(bridge.sent, [], "некому спрашивать — запрос слать не нужно")


class ConfirmHonestyTextTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """П.3: Кара не обещает вопрос словами — вопрос показывает система.

    Правило живёт в промпте, явный текст — на вкладке «Доступ»: человек должен
    знать, что панель «Разрешить/Отмена» открывается сама и её нельзя отключить.
    """

    def test_prompt_never_promises_the_question(self):
        from core import llm

        prompt = llm.SYSTEM_PROMPT
        self.assertIn("панель «Разрешить/Отмена» открывается сама", prompt)
        self.assertIn("Не обещай спросить разрешение", prompt)

    def test_access_tab_explains_the_question(self):
        from core import settings_ui

        note = settings_ui.ACCESS_NOTE
        self.assertIn("панель «Разрешить/Отмена» открывается", note)
        self.assertIn("поверх всех окон", note)
        self.assertIn("не обещает этот вопрос", note)


if __name__ == "__main__":
    unittest.main()
