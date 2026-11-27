"""Локальный офисный движок: формулы, PDF, картинки страниц.

Проверяем две вещи. Первая — что Кара не ломается, когда движка нет: пакет не
установлен, ресурсы не скачаны, движок отказал. Вторая — что результат и ошибки
объясняются человеку словами, а файл владельца не трогается: движок пишет только
в НОВЫЙ путь, и это его свойство мы используем намеренно.

Живой движок здесь не поднимается (295 МБ и сеть): SDK подменяется заглушкой с
тем же интерфейсом. Живая проверка — отдельным сценарием на машине.
"""

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402
from core import office as office_mod  # noqa: E402


class FakeResult:
    def __init__(self, output_path=None, missing=None, images=None, page_count=0):
        self.output_path = Path(output_path) if output_path else None
        self.missing_fonts = list(missing or [])
        self.images = list(images or [])
        self.page_count = page_count


class FakeEngineError(Exception):
    """Ошибка движка с кодом и текстом — как у настоящего OfficeError."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class FakeOffice:
    """Заглушка deepseek_harness.office с тем же публичным интерфейсом."""

    def __init__(self, result=None, error=None):
        self.calls = []
        self.result = result if result is not None else FakeResult("out.xlsx")
        self.error = error

    def OfficeOptions(self, **kwargs):
        self.calls.append(("options", kwargs))
        return types.SimpleNamespace(**kwargs)

    def _do(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        if self.error is not None:
            raise self.error
        return self.result

    def recalculate(self, source, target, **kwargs):
        return self._do("recalculate", source, target, **kwargs)

    def convert(self, source, target, **kwargs):
        return self._do("convert", source, target, **kwargs)

    def render_images(self, source, target, **kwargs):
        return self._do("render", source, target, **kwargs)


def with_engine(result=None, error=None, ready=True):
    """Подставляет заглушку движка вместо настоящего SDK."""
    fake = FakeOffice(result, error)
    patches = [
        mock.patch.object(office_mod, "_modules", lambda: (fake, lambda: Path("cache"))),
        mock.patch.object(office_mod, "runtime_ready", lambda: ready),
    ]
    return fake, patches


class AvailabilityTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_missing_package_is_explained(self):
        with mock.patch.object(
            office_mod, "_modules", side_effect=office_mod.OfficeError("нет пакета deepseek-harness-sdk")
        ):
            ok, why = office_mod.available()
        self.assertFalse(ok)
        self.assertIn("deepseek-harness-sdk", why)

    def test_operations_refuse_without_runtime(self):
        fake, patches = with_engine(ready=False)
        for call in (
            lambda: office_mod.recalculate("a.xlsx", "b.xlsx"),
            lambda: office_mod.convert("a.docx", "b.pdf"),
            lambda: office_mod.render_images("a.docx", "dir"),
        ):
            with self.subTest(call=call):
                for patch in patches:
                    patch.start()
                try:
                    with self.assertRaises(office_mod.OfficeError) as caught:
                        call()
                    self.assertIn("295 МБ", str(caught.exception))
                finally:
                    for patch in patches:
                        patch.stop()

    def test_missing_file_is_human(self):
        self.assertIn("Файл не найден", office_mod._human_error(
            Exception("ENOENT: no such file or directory, open 'C:\\нет.docx'")))

    def test_engine_error_is_human(self):
        error = types.SimpleNamespace(code="failed", message="плохой файл")
        text = office_mod._human_error(error)
        self.assertIn("failed", text)
        self.assertIn("плохой файл", text)


class OperationTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_recalculate_names_the_new_file(self):
        fake, patches = with_engine(FakeResult(self.data / "итог.xlsx"))
        for patch in patches:
            patch.start()
        try:
            text = office_mod.recalculate("смета.xlsx", "итог.xlsx")
        finally:
            for patch in patches:
                patch.stop()
        self.assertIn("Формулы пересчитаны", text)
        self.assertIn("итог.xlsx", text)
        self.assertIn("не тронут", text, "человек должен знать, что исходник цел")

    def test_timeout_is_passed_to_the_engine(self):
        fake, patches = with_engine(FakeResult())
        for patch in patches:
            patch.start()
        try:
            office_mod.recalculate("a.xlsx", "b.xlsx", timeout=45.0)
        finally:
            for patch in patches:
                patch.stop()
        options = [c for c in fake.calls if c[0] == "options"]
        self.assertEqual(options[0][1]["timeout_ms"], 45000)

    def test_missing_fonts_are_reported_honestly(self):
        fake, patches = with_engine(FakeResult(self.data / "акт.pdf", missing=["Courier"]))
        for patch in patches:
            patch.start()
        try:
            text = office_mod.convert("акт.docx", "акт.pdf")
        finally:
            for patch in patches:
                patch.stop()
        self.assertIn("Courier", text)
        self.assertIn("может отличаться", text)

    def test_render_reports_the_directory(self):
        images = [types.SimpleNamespace(path=self.data / "превью" / "page-0001.png")]
        fake, patches = with_engine(FakeResult(images=images, page_count=2))
        for patch in patches:
            patch.start()
        try:
            text = office_mod.render_images("акт.docx", str(self.data / "превью"))
        finally:
            for patch in patches:
                patch.stop()
        self.assertIn("1 из 2", text)
        self.assertIn("превью", text)

    def test_engine_refusal_becomes_office_error(self):
        error = FakeEngineError("failed", "движок упал")
        fake, patches = with_engine(error=error)
        for patch in patches:
            patch.start()
        try:
            with self.assertRaises(office_mod.OfficeError) as caught:
                office_mod.convert("a.docx", "b.pdf")
        finally:
            for patch in patches:
                patch.stop()
        self.assertIn("движок упал", str(caught.exception))

    def test_existing_target_is_refused_before_starting_the_engine(self):
        """Результат пишется в НОВЫЙ файл: занятый путь — отказ, не перезапись."""
        fake, patches = with_engine(FakeResult(self.data / "итог.xlsx"))
        target = self.data / "уже_есть.xlsx"
        target.write_bytes("ФАЙЛ ВЛАДЕЛЬЦА".encode("utf-8"))
        for patch in patches:
            patch.start()
        try:
            with self.assertRaises(office_mod.OfficeError) as caught:
                office_mod.recalculate("смета.xlsx", str(target))
        finally:
            for patch in patches:
                patch.stop()
        self.assertIn("уже занят", str(caught.exception))
        self.assertEqual(
            target.read_bytes(), "ФАЙЛ ВЛАДЕЛЬЦА".encode("utf-8"), "файл владельца изменён"
        )
        self.assertEqual(fake.calls, [], "движок запущен, хотя результат некуда писать")

    def test_existing_output_dir_is_refused(self):
        fake, patches = with_engine(FakeResult())
        folder = self.data / "превью-уже-есть"
        folder.mkdir()
        for patch in patches:
            patch.start()
        try:
            with self.assertRaises(office_mod.OfficeError) as caught:
                office_mod.render_images("акт.docx", str(folder))
        finally:
            for patch in patches:
                patch.stop()
        self.assertIn("уже занят", str(caught.exception))
        self.assertEqual(fake.calls, [], "движок запущен в занятый каталог")


class ToolTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Инструмент office: имена, отказы и то, что исходник не перезаписывается."""

    def make_kara(self, source: Path):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara._resolve_file = lambda name, allowed: (source, "")
        kara._unique_path = lambda folder, name: folder / name
        kara._loop = None
        return kara

    def test_tool_is_visible_to_the_model(self):
        names = [t["function"]["name"] for t in llm_mod.TOOLS]
        self.assertIn("office", names)

    def test_prompt_tells_the_model_about_the_engine(self):
        """Инструменты перечислены в промпте текстом — без этого модель их не берёт.

        Живой случай 19.11.2026: инструмент был в списке, но в промпте о нём не
        было ни слова — и Кара вместо вызова ответила «офисный движок недоступен»,
        хотя движок стоял и работал.
        """
        prompt = llm_mod.SYSTEM_PROMPT
        self.assertIn("- office —", prompt)
        self.assertIn("action=to_pdf", prompt)
        self.assertNotIn("считает их Excel при открытии", prompt)

    def test_limits_do_not_invite_a_refusal(self):
        """Строка в «чего не умею» раньше подсказывала отказ вместо вызова.

        Живой случай 19.11.2026: Кара отвечала «офисный движок недоступен», хотя
        он стоял и работал. В промпте было «первый раз движок скачивается, и до
        этого формулы покажу как записаны» — модель читала это как «сейчас не
        умею» и не вызывала инструмент.
        """
        from core import capabilities

        limits = " ".join(capabilities.LIMITS).lower()
        self.assertNotIn("до этого формулы покажу как записаны", limits)
        details = " ".join(item["details"] for item in capabilities.CAPABILITIES).lower()
        self.assertIn("инструментом office", details)
        self.assertIn("скачаю", details, "в возможностях должно быть, что движок досчитает")

    def test_every_tool_can_actually_be_dispatched(self):
        """Инструмент из списка обязан быть кому-то поручен.

        Живой случай 19.11.2026: office был и в TOOLS, и в промпте, но забыт в
        DELEGATED_TOOLS — модель получала «Неизвестный инструмент» и отвечала
        человеку «офисный движок недоступен». Три пересборки ушло на то, чтобы
        найти одну строчку.
        """
        from core.tools import REGISTRY

        explicit = {"web_search", "set_reminder", "show_in_chat", "look_screen"}
        known = set(llm_mod.DELEGATED_TOOLS) | explicit
        known |= {spec["function"]["name"] for spec in REGISTRY.schemas()}
        for tool in llm_mod.TOOLS:
            name = tool["function"]["name"]
            self.assertIn(name, known, "инструмент %s некому исполнить" % name)

    def test_unknown_action(self):
        kara = self.make_kara(self.data / "a.xlsx")
        self.assertIn("Не поняла действие", kara._tool_office({"action": "телепорт"}))

    def test_missing_name(self):
        kara = self.make_kara(None)
        kara._resolve_file = lambda name, allowed: (None, "Не поняла, какой файл нужен — назови имя.")
        self.assertIn("назови имя", kara._tool_office({"action": "recalculate"}))

    def test_recalculate_writes_a_new_file(self):
        source = self.data / "смета.xlsx"
        source.write_bytes(b"x")
        kara = self.make_kara(source)
        fake, patches = with_engine(FakeResult(self.data / "смета (посчитано).xlsx"))
        for patch in patches:
            patch.start()
        try:
            text = kara._tool_office({"action": "recalculate", "name": "смета.xlsx"})
        finally:
            for patch in patches:
                patch.stop()
        called = [c for c in fake.calls if c[0] == "recalculate"][0]
        self.assertTrue(str(called[1][1]).endswith("смета (посчитано).xlsx"), called)
        self.assertIn("Формулы пересчитаны", text)

    def test_to_pdf_puts_pdf_next_to_the_source(self):
        source = self.data / "акт.docx"
        source.write_bytes(b"x")
        kara = self.make_kara(source)
        fake, patches = with_engine(FakeResult(self.data / "акт.pdf"))
        for patch in patches:
            patch.start()
        try:
            kara._tool_office({"action": "to_pdf", "name": "акт.docx"})
        finally:
            for patch in patches:
                patch.stop()
        called = [c for c in fake.calls if c[0] == "convert"][0]
        self.assertTrue(str(called[1][1]).endswith("акт.pdf"), called)

    def test_preview_uses_a_separate_folder(self):
        source = self.data / "акт.docx"
        source.write_bytes(b"x")
        kara = self.make_kara(source)
        images = [types.SimpleNamespace(path=self.data / "акт — страницы" / "page-0001.png")]
        fake, patches = with_engine(FakeResult(images=images, page_count=1))
        for patch in patches:
            patch.start()
        try:
            text = kara._tool_office({"action": "preview", "name": "акт.docx", "dpi": 110})
        finally:
            for patch in patches:
                patch.stop()
        called = [c for c in fake.calls if c[0] == "render"][0]
        self.assertIn("страницы", str(called[1][1]))
        self.assertEqual(called[2]["dpi"], 110)
        self.assertIn("1 из 1", text)

    def test_engine_absence_is_explained_not_raised(self):
        source = self.data / "смета.xlsx"
        source.write_bytes(b"x")
        kara = self.make_kara(source)
        fake, patches = with_engine(ready=False)
        for patch in patches:
            patch.start()
        try:
            text = kara._tool_office({"action": "recalculate", "name": "смета.xlsx"})
        finally:
            for patch in patches:
                patch.stop()
        self.assertIn("295 МБ", text)
        self.assertIn("download", text)

    def test_download_without_loop_is_honest(self):
        kara = self.make_kara(self.data / "a.xlsx")
        fake, patches = with_engine(ready=False)
        for patch in patches:
            patch.start()
        try:
            with mock.patch.object(office_mod, "available", lambda: (True, "ок")):
                text = kara._tool_office({"action": "download"})
        finally:
            for patch in patches:
                patch.stop()
        self.assertIn("после перезапуска", text)

    def test_run_tool_dispatches_office(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        called = []
        kara._tool_office = lambda args: called.append(args) or "ок"
        kara._tools = lambda: None
        with mock.patch("core.tools.REGISTRY", {}):
            result = kara.run_tool("office", {"action": "recalculate"})
        self.assertEqual(result, "ок")
        self.assertEqual(called, [{"action": "recalculate"}])


if __name__ == "__main__":
    unittest.main()
