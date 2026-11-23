"""Проводка следа источников: поиск, браузер, страница из сообщения, вложение.

Зачем: владелец попросил, чтобы Кара помнила, откуда взято сказанное, и по
просьбе показывала источник в окне — не мешая разговору. Фундамент
(`core/sources.py`) пишет след; здесь проверяем ПРОВОДКУ: кто именно кладёт
источник, когда ход уходит в след и что показывает инструмент `show_sources`.

Герметично: сеть не трогаем (клиент поиска подменён), каталог данных временный.
"""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до импорта core)

from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402
from core import sources  # noqa: E402
from core.tools import sources as sources_tool_mod  # noqa: E402


class FakeCompletions:
    """Подмена клиента модели: один поисковый ответ, без сети."""

    def __init__(self, text):
        self._text = text
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self._text))]
        )


class FakeClient:
    def __init__(self, text):
        self.chat = SimpleNamespace(completions=FakeCompletions(text))


def make_llm(text="Смотри https://example.com/news — там об этом написано"):
    llm = llm_mod.Llm.__new__(llm_mod.Llm)
    llm._client = FakeClient(text)
    llm.last_search_text = ""
    llm.source_hook = None
    return llm


def make_kara(**settings):
    """Ядро-заглушка: нужны только след, настройки и показ в окне."""
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara.settings = dict(settings)
    kara.shown = []
    kara._known_urls = set()
    kara._shown_urls = set()

    def send_show(payload, wait=True):
        kara.shown.append(payload)
        return "Показала в окне"

    kara._send_chat_show = send_show
    return kara


class SourceBufferCase(_kara_testbase.KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        sources.clear()
        sources.reset_buffer()
        self.addCleanup(sources.clear)
        self.addCleanup(sources.reset_buffer)

    def records(self):
        """Записи следа с диска (сколько ходов записано)."""
        path = sources.store_path()
        if not path.is_file():
            return []
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


class SearchHookTests(SourceBufferCase):
    """Поиск кладёт источник через хук llm.source_hook."""

    def test_search_calls_hook_with_query_and_text(self):
        llm = make_llm()
        seen = []
        llm.source_hook = lambda kind, **kw: seen.append((kind, kw))
        out = llm._search("погода в Твери")
        self.assertIn("example.com/news", out)
        self.assertEqual(len(seen), 1)
        kind, kwargs = seen[0]
        self.assertEqual(kind, "search")
        self.assertEqual(kwargs.get("query"), "погода в Твери")
        self.assertIn("example.com/news", kwargs.get("text", ""))

    def test_search_survives_broken_hook(self):
        """След не важнее ответа: сломанный хук поиск не ломает."""

        def boom(*args, **kwargs):
            raise RuntimeError("след сломался")

        llm = make_llm()
        llm.source_hook = boom
        out = llm._search("что-нибудь")
        self.assertIn("example.com/news", out)

    def test_hook_records_into_trace_through_core(self):
        """Тот же путь, что в ядре: хук = Kara._note_source, затем commit."""
        kara = make_kara(sources_enabled=True)
        llm = make_llm()
        llm.source_hook = kara._note_source
        llm._search("курс валют")
        record = sources.commit()
        self.assertIsNotNone(record, "источник поиска не записался")
        entries = sources.last_turn()
        self.assertEqual(entries[0]["kind"], "search")
        self.assertEqual(entries[0]["query"], "курс валют")
        self.assertIn("https://example.com/news", entries[0]["urls"])


class NoteSourceTests(SourceBufferCase):
    """Каждый вид источника: браузер, страница из сообщения, файл-вложение."""

    def test_browser_page_is_recorded(self):
        kara = make_kara(sources_enabled=True)
        kara._browser_page = {
            "url": "https://example.com/article",
            "title": "Статья",
        }
        browser = SimpleNamespace(
            text=lambda chars: "Заголовок статьи. Первый абзац с подробностями."
        )
        answer = kara._browser_action(browser, "text", {})
        self.assertIn("Первый абзац", answer)
        sources.commit()
        entries = sources.last_turn()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "browser")
        self.assertEqual(entries[0]["title"], "Статья")
        self.assertIn("https://example.com/article", entries[0]["urls"])
        self.assertIn("Первый абзац", entries[0]["excerpt"])

    def test_message_page_is_recorded(self):
        kara = make_kara(sources_enabled=True)
        kara._note_source(
            "page",
            url="https://example.com/page",
            text="Текст страницы https://example.com/inside",
        )
        sources.commit()
        entry = sources.last_turn()[0]
        self.assertEqual(entry["kind"], "page")
        self.assertIn("https://example.com/page", entry["urls"])
        self.assertIn("https://example.com/inside", entry["urls"], "адреса из текста тоже")
        self.assertIn("Текст страницы", entry["excerpt"])

    def test_attachment_file_is_recorded(self):
        kara = make_kara(sources_enabled=True)
        kara._note_source("file", title="Отчёт.docx", text="Файл Отчёт.docx:\nСодержимое отчёта.")
        sources.commit()
        entry = sources.last_turn()[0]
        self.assertEqual(entry["kind"], "file")
        self.assertEqual(entry["title"], "Отчёт.docx")
        self.assertIn("Содержимое отчёта", entry["excerpt"])

    def test_disabled_setting_writes_nothing(self):
        kara = make_kara(sources_enabled=False)
        kara._note_source("search", query="что-то", text="https://example.com/x")
        self.assertIsNone(sources.commit(), "выключенный след писать не должен")
        self.assertEqual(self.records(), [])

    def test_excerpt_is_capped(self):
        kara = make_kara(sources_enabled=True)
        kara._note_source("page", url="https://example.com/x", text="я" * 5000)
        sources.commit()
        entry = sources.last_turn()[0]
        self.assertLessEqual(len(entry["excerpt"]), sources.EXCERPT_LIMIT)

    def test_call_sites_are_wired_in_chat(self):
        """Страница из сообщения, вложение и браузер зовут _note_source."""
        source = Path(main_mod.__file__).read_text(encoding="utf-8")
        self.assertGreaterEqual(
            source.count("self._note_source("), 3, "ждали три точки вызова в ядре"
        )
        for kind in ("page", "file", "browser"):
            with self.subTest(kind=kind):
                self.assertRegex(source, r'_note_source\(\s*"%s"' % kind)


class CommitTests(SourceBufferCase):
    """Ход заканчивается ОДНОЙ записью: повторный commit ничего не пишет."""

    def test_turn_is_committed_once(self):
        kara = make_kara(sources_enabled=True)
        kara._note_source("search", query="раз", text="https://example.com/1")
        kara._note_source("browser", url="https://example.com/2", text="страница")
        first = sources.commit()
        second = sources.commit()
        self.assertIsNotNone(first)
        self.assertIsNone(second, "второй commit не должен писать ещё раз")
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(len(first["entries"]), 2, "оба источника — в одной записи")

    def test_duplicates_inside_turn_are_collapsed(self):
        kara = make_kara(sources_enabled=True)
        kara._note_source("search", query="раз", text="https://example.com/1")
        kara._note_source("search", query="раз", text="https://example.com/1")
        record = sources.commit()
        self.assertEqual(len(record["entries"]), 1)

    def test_trace_is_written_at_turn_end_only(self):
        """За ход `_idle` зовётся дважды: писать след должен ТОЛЬКО конец хода.

        `speak()` тоже заканчивается `_idle()`, и если писать след там же, второй
        вызов писал бы ПУСТУЮ запись и стирал источники только что отвеченного
        хода — «поиск → где это написано?» переставал работать (нашла независимая
        проверка 23.11.2026). Поэтому `_idle` пишет след лишь при `end_turn`.
        """
        source = (_kara_testbase.PROJECT_ROOT / "core" / "main.py").read_text(encoding="utf-8")
        self.assertEqual(
            source.count("sources.commit("), 1,
            "след пишется больше чем из одного места — второй писатель затрёт ход",
        )
        idle = source[source.index("async def _idle"):]
        idle = idle[: idle.index("maybe_snapshot_memory")]
        self.assertIn("end_turn", idle)
        self.assertIn("sources.commit(keep_empty=True)", idle)
        self.assertEqual(
            source.count("await self._idle(end_turn=True)"), 3,
            "не все концы пользовательских ходов помечены end_turn",
        )


class ShowSourcesTests(SourceBufferCase):
    """Инструмент show_sources: «где это написано?»."""

    def test_without_trace_no_window(self):
        kara = make_kara(sources_enabled=True)
        result = kara.show_sources({})
        self.assertEqual(kara.shown, [], "окно без следа трогать нельзя")
        self.assertIn("Не нашла, откуда это взято", result)

    def test_disabled_setting_answers_honestly(self):
        kara = make_kara(sources_enabled=False)
        result = kara.show_sources({})
        self.assertEqual(kara.shown, [])
        self.assertIn("выключен", result.lower())

    def test_with_trace_shows_payload_and_text(self):
        kara = make_kara(sources_enabled=True, sources_depth=3)
        kara._note_source("search", query="погода", text="https://example.com/1 https://example.com/2")
        sources.commit()
        result = kara.show_sources({})
        self.assertEqual(len(kara.shown), 1)
        payload = kara.shown[0]
        self.assertEqual(payload["title"], "Откуда это взято")
        self.assertIn("погода", payload["text"])
        self.assertIn("Поиск", payload["text"])
        self.assertLessEqual(len(payload["links"]), 3)
        self.assertIn("https://example.com/1", [link["url"] for link in payload["links"]])
        self.assertIn("Показала в окне 1 источников", result)
        self.assertIn("голосом не читай", result)

    def test_links_are_capped_by_depth(self):
        kara = make_kara(sources_enabled=True, sources_depth=2)
        kara._note_source(
            "page",
            url="https://example.com/a",
            text="https://example.com/b https://example.com/c https://example.com/d",
        )
        sources.commit()
        kara.show_sources({})
        payload = kara.shown[0]
        self.assertLessEqual(len(payload["links"]), 2)
        urls = [link["url"] for link in payload["links"]]
        self.assertEqual(len(urls), len(set(urls)), "повторов быть не должно")

    def test_tool_handler_uses_core(self):
        """Инструмент из реестра зовёт ядро и возвращает его текст."""
        kara = make_kara(sources_enabled=True)
        kara._note_source("file", title="Отчёт.docx", text="Содержимое")
        sources.commit()
        sources_tool_mod.set_core(kara)
        try:
            result = sources_tool_mod.sources_tool({})
        finally:
            sources_tool_mod.set_core(None)
        self.assertIn("Показала в окне", result)
        self.assertEqual(len(kara.shown), 1)

    def test_tool_without_core_answers_by_text(self):
        sources_tool_mod.set_core(None)
        result = sources_tool_mod.sources_tool({})
        self.assertIn("Не нашла, откуда это взято", result)


if __name__ == "__main__":
    unittest.main()
