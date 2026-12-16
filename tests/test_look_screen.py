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
        #: 16.12.2026: правило проверки перед «готово» стало строже — с перечнем
        #: «файл перечитай / экран посмотри свежим снимком».
        self.assertIn("ПЕРЕД СЛОВОМ «готово»", self.prompt)
        self.assertIn("НЕ говори «готово»", self.prompt)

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


class LookScreenGeometryTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Ответ модели должен содержать числа для пересчёта координат (task-85)."""

    def shot(self, **kw):
        return vision.Snapshot(
            "aGVsbG8=",
            kw.get("title", vision.SCREEN_TITLE),
            kw.get("width", 1280),
            kw.get("height", 720),
            kw.get("size", 12345),
            origin=kw.get("origin", (0, 0)),
            screen_width=kw.get("screen_width", 2560),
            screen_height=kw.get("screen_height", 1440),
        )

    def test_full_screen_report_has_numbers(self):
        kara = make_kara()
        with mock.patch.object(main_mod, "capture", create=True, return_value=self.shot()):
            answer = kara.look_screen_tool({})
        self.assertIn("экран 2560×1440", answer)
        self.assertIn("картинка 1280×720", answer)
        self.assertIn("коэффициент 2.00", answer)
        self.assertIn("область от (0, 0)", answer)
        self.assertIn('units="image"', answer)

    def test_window_report_has_origin(self):
        kara = make_kara()
        shot = self.shot(title="Блокнот", width=800, height=600,
                         origin=(100, 50), screen_width=800, screen_height=600)
        with mock.patch.object(main_mod, "capture", create=True, return_value=shot):
            answer = kara.look_screen_tool({})
        self.assertIn("область «Блокнот» 800×600", answer)
        self.assertIn("коэффициент 1.00", answer)
        self.assertIn("область от (100, 50)", answer)

    def test_region_is_passed_to_capture_region(self):
        kara = make_kara()
        fragment = self.shot(title=vision.FRAGMENT_TITLE, width=300, height=80,
                             origin=(1000, 700), screen_width=300, screen_height=80)
        region = {"x": 1000, "y": 700, "w": 300, "h": 80}
        with mock.patch.object(main_mod, "capture_region", create=True,
                               return_value=fragment) as grab, \
                mock.patch.object(main_mod, "capture", create=True) as full:
            answer = kara.look_screen_tool({"region": region, "why": "мелкий текст"})
        grab.assert_called_once()
        self.assertEqual(grab.call_args[0][0], region)
        full.assert_not_called()
        self.assertIn("фрагмент", answer)
        self.assertIn("область от (1000, 700)", answer)

    def test_region_failure_is_honest(self):
        kara = make_kara()
        with mock.patch.object(main_mod, "capture_region", create=True,
                               side_effect=vision.RegionError("слишком маленькая область")):
            answer = kara.look_screen_tool({"region": {"x": 0, "y": 0, "w": 2, "h": 2}})
        self.assertIn("Не вижу", answer)
        self.assertNotIn("Снимок сделан", answer)
        self.assertEqual(kara.llm.tool_images, [])

    def test_upscaled_fragment_report_mentions_zoom(self):
        kara = make_kara()
        fragment = self.shot(title=vision.FRAGMENT_TITLE, width=600, height=160,
                             origin=(1000, 700), screen_width=300, screen_height=80)
        with mock.patch.object(main_mod, "capture_region", create=True, return_value=fragment):
            answer = kara.look_screen_tool({"region": {"x": 1000, "y": 700, "w": 300, "h": 80}})
        self.assertIn("увеличена ×2", answer)
        self.assertIn("коэффициент 0.50", answer)

    def test_tiny_fragment_suggests_more_zoom(self):
        kara = make_kara()
        fragment = self.shot(title=vision.FRAGMENT_TITLE, width=300, height=80,
                             origin=(1000, 700), screen_width=150, screen_height=40)
        with mock.patch.object(main_mod, "capture_region", create=True, return_value=fragment):
            answer = kara.look_screen_tool({"region": {"x": 1000, "y": 700, "w": 150, "h": 40}})
        self.assertIn("увеличена ×2", answer)
        self.assertIn("zoom=", answer)

    def test_flat_fragment_report_suggests_zoom(self):
        """Явный zoom=1 на мелком участке: подсказать, что можно увеличить."""
        kara = make_kara()
        fragment = self.shot(title=vision.FRAGMENT_TITLE, width=300, height=80,
                             origin=(1000, 700), screen_width=300, screen_height=80)
        with mock.patch.object(main_mod, "capture_region", create=True, return_value=fragment):
            answer = kara.look_screen_tool({"region": {"x": 1000, "y": 700, "w": 300, "h": 80,
                                                       "zoom": 1}})
        self.assertIn("zoom=2", answer)
        self.assertNotIn("увеличена", answer)

    def test_wide_fragment_has_no_zoom_talk(self):
        kara = make_kara()
        fragment = self.shot(title=vision.FRAGMENT_TITLE, width=800, height=300,
                             origin=(1000, 700), screen_width=800, screen_height=300)
        with mock.patch.object(main_mod, "capture_region", create=True, return_value=fragment):
            answer = kara.look_screen_tool({"region": {"x": 1000, "y": 700, "w": 800, "h": 300}})
        self.assertIn("коэффициент 1.00", answer)
        self.assertNotIn("увеличена", answer)
        self.assertNotIn("zoom=", answer)

    def test_auto_zoom_settings_are_passed_to_capture_region(self):
        """Без явного zoom решение об увеличении принимает capture_region по конфигу."""
        kara = make_kara()
        fragment = self.shot(title=vision.FRAGMENT_TITLE, width=600, height=160,
                             origin=(1000, 700), screen_width=300, screen_height=80)
        with mock.patch.object(main_mod, "capture_region", create=True,
                               return_value=fragment) as grab:
            kara.look_screen_tool({"region": {"x": 1000, "y": 700, "w": 300, "h": 80}})
        kwargs = grab.call_args[1]
        self.assertEqual(kwargs["max_zoom"], main_mod.VISION_FRAGMENT_MAX_ZOOM)
        self.assertEqual(kwargs["small_width"], main_mod.VISION_FRAGMENT_SMALL_WIDTH)

    def test_region_and_capture_are_separate_tools(self):
        """Без region снимается обычный снимок — фрагмент не выпрашивается."""
        kara = make_kara()
        with mock.patch.object(main_mod, "capture_region", create=True) as grab, \
                mock.patch.object(main_mod, "capture", create=True, return_value=self.shot()):
            kara.look_screen_tool({})
        grab.assert_not_called()


class ScreenSharePromptTests(unittest.TestCase):
    def setUp(self):
        self.prompt = llm_mod.SYSTEM_PROMPT

    def test_prompt_explains_units(self):
        self.assertIn('units="image"', self.prompt)
        self.assertIn('units="screen"', self.prompt)
        self.assertIn("ui_tree", self.prompt)

    def test_prompt_explains_fragment(self):
        self.assertIn("region", self.prompt)
        self.assertIn("zoom", self.prompt)
        self.assertIn("увеличивает вдвое", self.prompt)
        self.assertIn("мелкий текст", self.prompt.lower())

    def test_schemas_have_new_arguments(self):
        look = next(i for i in llm_mod.TOOLS if i["function"]["name"] == "look_screen")
        self.assertIn("region", look["function"]["parameters"]["properties"])
        self.assertEqual(look["function"]["parameters"]["required"], [])
        cursor = next(i for i in llm_mod.TOOLS if i["function"]["name"] == "cursor")
        units = cursor["function"]["parameters"]["properties"]["units"]
        self.assertEqual(units["enum"], ["image", "screen"])

    def test_config_has_fragment_limits(self):
        from core import config as config_mod

        self.assertGreaterEqual(config_mod.VISION_FRAGMENT_MAX_ZOOM, 2)
        self.assertLessEqual(config_mod.VISION_FRAGMENT_MAX_ZOOM, 3)
        self.assertEqual(config_mod.VISION_FRAGMENT_SMALL_WIDTH, 400)


if __name__ == "__main__":
    unittest.main()
