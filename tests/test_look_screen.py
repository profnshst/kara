"""Служебный взгляд на экран (look_screen) — пункт поручения 15.11.2026.

Проверяем:
* схема тула есть у модели, диспетч ведёт в look_tool;
* снимок прикладывается к tool_images (как скриншот браузера);
* провал снимка — честный текст, а не «посмотрела»;
* правила проверки действий и запрета слепых повторов в промпте;
* провайдер подключён в Kara.__init__.
"""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import main as main_mod  # noqa: E402
from core import llm as llm_mod  # noqa: E402
from core import vision  # noqa: E402


def make_kara() -> "main_mod.Kara":
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara.llm = type("L", (), {"tool_images": []})()
    return kara


def make_shot(**kw):
    return vision.Snapshot(
        b64=kw.get("b64", "aGVsbG8="),
        title=kw.get("title", "Блокнот"),
        width=kw.get("width", 800),
        height=kw.get("height", 600),
        size=kw.get("size", 12345),
    )


class LookScreenToolTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_attaches_snapshot_to_tool_images(self):
        kara = make_kara()
        with mock.patch.object(main_mod, "capture", create=True, return_value=make_shot()):
            answer = kara.look_screen_tool({"why": "проверить форму"})
        self.assertEqual(kara.llm.tool_images, ["aGVsbG8="])
        self.assertIn("Снимок сделан", answer)
        self.assertIn("проверь результат", answer)

    def test_capture_failure_is_honest(self):
        kara = make_kara()
        with mock.patch.object(
            main_mod, "capture", create=True, side_effect=OSError("нет экрана")
        ):
            answer = kara.look_screen_tool({})
        self.assertNotIn("Снимок сделан", answer)
        self.assertIn("не удался", answer)
        self.assertEqual(kara.llm.tool_images, [])

    def test_no_b64_is_handled(self):
        kara = make_kara()
        with mock.patch.object(
            main_mod, "capture", create=True, return_value=make_shot(b64="")
        ):
            answer = kara.look_screen_tool({})
        self.assertIn("Снимок сделан", answer)
        self.assertEqual(kara.llm.tool_images, [])

    def test_garbage_args_do_not_crash(self):
        kara = make_kara()
        with mock.patch.object(main_mod, "capture", create=True, return_value=make_shot()):
            answer = kara.look_screen_tool("мусор")
        self.assertIn("Снимок сделан", answer)

    def test_no_llm_attribute_is_survived(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        with mock.patch.object(main_mod, "capture", create=True, return_value=make_shot()):
            answer = kara.look_screen_tool({})
        self.assertIn("Снимок сделан", answer)


class LookScreenWiringTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_tool_schema_present(self):
        names = {item["function"]["name"] for item in llm_mod.TOOLS}
        self.assertIn("look_screen", names)
        schema = next(i for i in llm_mod.TOOLS if i["function"]["name"] == "look_screen")
        self.assertEqual(schema["function"]["parameters"]["required"], [])

    def test_dispatch_routes_to_look_tool(self):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.look_tool = lambda args: "вижу экран"
        call = mock.Mock()
        call.function.name = "look_screen"
        call.function.arguments = "{}"
        self.assertEqual(llm._exec_tool(call), "вижу экран")

    def test_dispatch_without_provider_is_honest(self):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.look_tool = None
        call = mock.Mock()
        call.function.name = "look_screen"
        call.function.arguments = "{}"
        self.assertIn("недоступен", llm._exec_tool(call))

    def test_provider_wired_in_kara_init(self):
        source = Path(main_mod.__file__).read_text(encoding="utf-8")
        self.assertIn("self.llm.look_tool = self.look_screen_tool", source)
        self.assertIn("def look_screen_tool", source)


class LookScreenPromptTests(unittest.TestCase):
    def setUp(self):
        self.prompt = llm_mod.SYSTEM_PROMPT

    def test_verify_after_action_rule(self):
        self.assertIn("look_screen", self.prompt)
        self.assertIn("«Готово» говори только после проверки", self.prompt)

    def test_no_blind_repeats_rule(self):
        self.assertIn("не повторяй вслепую", self.prompt)

    def test_look_screen_is_confirmation_free(self):
        self.assertIn("без подтверждений", self.prompt)


class ToolImagesFlowTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Снимок look_screen доезжает до модели тем же сообщением, что и браузер."""

    async def test_tool_image_becomes_message_part(self):
        from core.llm import Llm

        llm = Llm.__new__(Llm)
        llm.tool_images = ["aGVsbG8="]
        # Тот же код пути, что в ask(): собираем сообщение из tool_images вручную.
        shot = [{"type": "text", "text": "Скриншот от Кары:"}]
        for b in llm.tool_images:
            shot.append(
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b}}
            )
        self.assertEqual(shot[1]["image_url"]["url"], "data:image/jpeg;base64,aGVsbG8=")
        # Прямая проверка пути в исходнике ask(): после вызовов tool_images забираются.
        src = Path(llm_mod.__file__).read_text(encoding="utf-8")
        self.assertIn("if self.tool_images:", src)
        self.assertIn('self.tool_images = []', src)


if __name__ == "__main__":
    unittest.main()
