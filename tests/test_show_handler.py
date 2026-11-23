"""Показ ссылок и текста в окне: обработчик ядра (core/main.py).

Проверяем то, что можно проверить без окна и без модели: очистку текста,
фильтр ссылок по схеме, лимит и дедупликацию, пометку о неподтверждённых
адресах, автоматический показ ссылок из ответа и вырезание адресов из речи.
"""

import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import main as main_mod  # noqa: E402
from core.main import Kara, SHOW_MAX_LINKS, speech_text  # noqa: E402


def make_kara(**settings):
    """Инстанс без конструктора: нужны только поля показа.

    Настройки передаются параметрами: от `sources_show_unverified` зависит,
    показывать ли адреса, которых не было в разговоре (по умолчанию — нет).
    """
    kara = Kara.__new__(Kara)
    kara._known_urls = set()
    kara._shown_urls = set()
    kara._loop = None
    kara.settings = dict(settings)
    kara.shown = []
    kara._schedule_show = lambda payload: kara.shown.append(payload)
    return kara


class SpeechTextTests(unittest.TestCase):
    def test_url_is_replaced_with_words(self):
        self.assertEqual(
            speech_text("Смотри https://example.com/page и скажи мнение"),
            "Смотри ссылка в окне и скажи мнение",
        )

    def test_several_urls_and_punctuation(self):
        text = speech_text("Первая https://a.example, вторая http://b.example/x?y=1.")
        self.assertEqual(text.count("ссылка в окне"), 2)
        self.assertNotIn("http", text)

    def test_plain_text_untouched(self):
        self.assertEqual(speech_text("Просто фраза без адресов."), "Просто фраза без адресов.")

    def test_empty_and_none(self):
        self.assertEqual(speech_text(""), "")
        self.assertIsNone(speech_text(None))


class ShowInChatTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_valid_links_are_passed_with_titles(self):
        # Проверяем старый полный путь: настройка «показывать неподтверждённое»
        # включена явно (по умолчанию она выключена — см. тесты ниже).
        kara = make_kara(sources_show_unverified=True)
        kara._known_urls = {"https://example.com/a"}
        result = kara.show_in_chat(
            {
                "title": "Заголовок",
                "text": "Пара слов",
                "links": [
                    {"url": "https://example.com/a", "title": "Ссылка А"},
                    {"url": "https://example.com/b"},
                ],
            }
        )
        payload = kara.shown[0]
        self.assertEqual(payload["type"], "chat_show")
        self.assertEqual(payload["title"], "Заголовок")
        self.assertEqual(payload["text"], "Пара слов")
        self.assertEqual(len(payload["links"]), 2)
        self.assertEqual(payload["links"][0]["title"], "Ссылка А")
        self.assertEqual(payload["links"][1]["title"], "https://example.com/b")
        self.assertIn("Показала в окне", result)

    def test_unverified_links_are_hidden_by_default(self):
        """По умолчанию выдуманный адрес в окно НЕ попадает, но и не прячется молча."""
        kara = make_kara()
        kara._known_urls = {"https://example.com/a"}
        result = kara.show_in_chat(
            {
                "title": "Заголовок",
                "links": [
                    {"url": "https://example.com/a"},
                    {"url": "https://выдумка.example/x"},
                ],
            }
        )
        payload = kara.shown[0]
        self.assertEqual(len(payload["links"]), 1, "непроверенный адрес показывать нельзя")
        self.assertEqual(payload["links"][0]["url"], "https://example.com/a")
        self.assertNotIn("note", payload, "помета «не подтверждено» в окне не нужна")
        self.assertIn("не подтверждены — не показываю", result)

    def test_unknown_links_are_hidden_by_default(self):
        kara = make_kara()
        result = kara.show_in_chat({"links": [{"url": "https://выдумка.example/x"}]})
        self.assertEqual(kara.shown, [], "выдуманный адрес в окно не уходит")
        self.assertIn("не подтверждены — не показываю", result)

    def test_unknown_links_get_note_when_enabled(self):
        kara = make_kara(sources_show_unverified=True)
        result = kara.show_in_chat({"links": [{"url": "https://выдумка.example/x"}]})
        payload = kara.shown[0]
        self.assertIn("note", payload)
        self.assertIn("1", payload["note"])
        self.assertIn("не подтверждена", result)

    def test_known_links_have_no_note(self):
        kara = make_kara()
        kara._known_urls = {"https://example.com/ok"}
        kara.show_in_chat({"links": [{"url": "https://example.com/ok"}]})
        self.assertNotIn("note", kara.shown[0])

    def test_dangerous_schemes_are_dropped(self):
        kara = make_kara()
        result = kara.show_in_chat(
            {
                "links": [
                    {"url": "file:///C:/Windows/system32/calc.exe"},
                    {"url": "javascript:alert(1)"},
                    {"url": "data:text/html,<script>1</script>"},
                    {"url": "ftp://example.com/x"},
                ]
            }
        )
        self.assertEqual(kara.shown, [], "ничего не должно показываться")
        self.assertIn("нечего", result.lower())

    def test_link_limit_and_dedup(self):
        # Лимит и дедупликацию проверяем на включённой настройке: иначе
        # неподтверждённые адреса просто не доходят до окна.
        kara = make_kara(sources_show_unverified=True)
        links = [{"url": "https://example.com/%d" % i} for i in range(10)]
        links.append({"url": "https://example.com/0"})  # дубль
        kara.show_in_chat({"links": links})
        shown = kara.shown[0]["links"]
        self.assertEqual(len(shown), SHOW_MAX_LINKS)
        self.assertEqual(len({item["url"] for item in shown}), SHOW_MAX_LINKS)

    def test_text_only(self):
        kara = make_kara()
        result = kara.show_in_chat({"title": "Список", "text": "раз\nдва\nтри"})
        payload = kara.shown[0]
        self.assertEqual(payload["links"], [])
        # Переводы строк — разметка окна (абзацы/список): доходят как есть.
        # Раньше здесь ожидалась одна строка — это и была причина «абзацы не
        # разделились» (жалоба владельца 14.11.2026).
        self.assertEqual(payload["text"], "раз\nдва\nтри")
        self.assertIn("текст", result)

    def test_brackets_are_cleaned(self):
        kara = make_kara()
        kara.show_in_chat({"title": "[b]жирный[/b]", "text": "код [url=x]y[/url]"})
        payload = kara.shown[0]
        self.assertNotIn("[", payload["title"])
        self.assertNotIn("[", payload["text"])

    def test_paragraphs_and_list_lines_survive_cleanup(self):
        """Абзацы и строки списка — разметка окна, а не мусор.

        Живая жалоба владельца 14.11.2026: «абзацы не разделились». Причина была
        здесь: текст шёл через _clean_field, который заменял переводы строк
        пробелами, и в окно уходила одна длинная строка.
        """
        body = (
            "Зарядка телефона — простая привычка.\n\n"
            "Что делать:\n"
            "1. Держи зарядку у рабочего места\n"
            "2. Ставь телефон на зарядку вечером\n\n"
            "Вот и всё."
        )
        kara = make_kara()
        kara.show_in_chat({"title": "Зарядка", "text": body})
        payload = kara.shown[0]
        self.assertEqual(payload["text"], body)
        self.assertEqual(payload["text"].count("\n\n"), 2)
        self.assertIn("1. Держи зарядку", payload["text"])

    def test_title_stays_one_line(self):
        """Заголовок — одна строка: переводы строк в нём не нужны."""
        kara = make_kara()
        kara.show_in_chat({"title": "Первая\nвторая", "text": "тело"})
        self.assertEqual(kara.shown[0]["title"], "Первая вторая")

    def test_runs_of_blank_lines_collapse(self):
        kara = make_kara()
        kara.show_in_chat({"text": "раз\n\n\n\n\nдва"})
        self.assertEqual(kara.shown[0]["text"], "раз\n\nдва")

    def test_long_fields_are_truncated(self):
        kara = make_kara()
        kara.show_in_chat({"title": "т" * 500, "text": "т" * 9000})
        payload = kara.shown[0]
        self.assertLessEqual(len(payload["title"]), 120)
        self.assertLessEqual(len(payload["text"]), 4000)

    def test_empty_and_broken_args(self):
        kara = make_kara()
        self.assertIn("нечего", kara.show_in_chat({}).lower())
        self.assertIn("не поняла", kara.show_in_chat("строка").lower())
        self.assertIn("нечего", kara.show_in_chat({"links": "https://example.com"}).lower())
        self.assertIn("нечего", kara.show_in_chat({"links": [1, None, []]}).lower())
        self.assertEqual(kara.shown, [], "на мусоре ничего не показываем")

    def test_url_from_string_link(self):
        kara = make_kara()
        kara._known_urls = {"https://example.com/s"}
        kara.show_in_chat({"links": ["https://example.com/s"]})
        self.assertEqual(kara.shown[0]["links"][0]["url"], "https://example.com/s")


class AutoShowTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_known_link_in_answer_is_shown(self):
        kara = make_kara()
        kara._known_urls = {"https://example.com/news"}
        kara._auto_show_answer_links("Главное тут: https://example.com/news — почитай.")
        self.assertEqual(len(kara.shown), 1)
        self.assertEqual(kara.shown[0]["type"], "chat_show")
        self.assertEqual(kara.shown[0]["links"][0]["url"], "https://example.com/news")

    def test_unknown_link_in_answer_is_not_shown(self):
        kara = make_kara()
        kara._auto_show_answer_links("Вот ссылка https://выдумка.example/x")
        self.assertEqual(kara.shown, [], "выдуманные адреса сами не показываем")

    def test_already_shown_link_is_not_repeated(self):
        kara = make_kara()
        kara._known_urls = {"https://example.com/a"}
        answer = "Ссылка: https://example.com/a"
        kara._auto_show_answer_links(answer)
        kara._auto_show_answer_links(answer)
        self.assertEqual(len(kara.shown), 1, "повторно не показываем")

    def test_empty_answer(self):
        kara = make_kara()
        kara._auto_show_answer_links("")
        kara._auto_show_answer_links(None)
        self.assertEqual(kara.shown, [])

    def test_note_known_urls_collects_from_texts(self):
        kara = make_kara()
        kara.note_known_urls("текст https://a.example/1", "и https://b.example/2/")
        self.assertIn("https://a.example/1", kara._known_urls)
        self.assertIn("https://b.example/2", kara._known_urls)


class KnownSourcesTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Адреса из результатов поиска — подтверждённый источник, из памяти — нет."""

    def make_kara_with_llm(self, search_text=""):
        kara = make_kara()
        kara.llm = types.SimpleNamespace(last_search_text=search_text)
        return kara

    def test_link_from_search_is_verified(self):
        kara = self.make_kara_with_llm("Смотри https://example.com/news — источник РБК")
        result = kara.show_in_chat({"links": [{"url": "https://example.com/news"}]})
        payload = kara.shown[0]
        self.assertNotIn("note", payload, "адрес из поиска не должен помечаться")
        self.assertNotIn("не подтверждена", result)

    def test_link_from_memory_is_hidden_by_default(self):
        """Из памяти — значит не подтверждено: в окно не идёт, но модель честна."""
        kara = self.make_kara_with_llm("")
        result = kara.show_in_chat({"links": [{"url": "https://example.com/recalled"}]})
        self.assertEqual(kara.shown, [], "адрес не из разговора показывать нельзя")
        self.assertIn("не подтверждены — не показываю", result)

    def test_link_from_memory_is_marked_when_enabled(self):
        kara = self.make_kara_with_llm("")
        kara.settings = {"sources_show_unverified": True}
        result = kara.show_in_chat({"links": [{"url": "https://example.com/recalled"}]})
        self.assertIn("note", kara.shown[0])
        self.assertIn("не подтверждена", result)

    def test_auto_show_picks_search_links(self):
        kara = self.make_kara_with_llm("Источник: https://example.com/found")
        kara._auto_show_answer_links("Подробнее: https://example.com/found")
        self.assertEqual(len(kara.shown), 1, "ссылка из поиска должна показаться сама")


class SpeechInSpeakTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_url_pattern_matches_module_regex(self):
        # Тот же шаблон, что использует speak(): адрес в речи не остаётся.
        self.assertFalse(main_mod.URL_IN_TEXT_RE.search(speech_text("https://example.com/x")))


class UnverifiedUrlInTextTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Непроверенный адрес не должен выглядеть подтверждённым и в ТЕКСТЕ блока.

    Окно делает кликабельным любой адрес — и в списке ссылок, и в прозе, поэтому
    фильтра одного массива links мало (нашла независимая проверка 23.11.2026).
    """

    def test_unverified_url_in_text_is_replaced(self):
        kara = make_kara()
        result = kara.show_in_chat({"text": "смотри https://выдумка.example/x"})
        payload = kara.shown[0]
        self.assertNotIn("выдумка.example", payload["text"], "выдуманный адрес ушёл в окно")
        self.assertIn("ссылка не подтверждена", payload["text"])
        self.assertIn("заменила пометкой", result)

    def test_unverified_url_in_title_is_replaced(self):
        kara = make_kara()
        kara.show_in_chat({"title": "Источник https://выдумка.example/t", "text": "т"})
        self.assertNotIn("выдумка.example", kara.shown[0]["title"])

    def test_known_url_in_text_survives(self):
        kara = make_kara()
        kara.note_known_urls("вот https://example.com/real")
        kara.show_in_chat({"text": "смотри https://example.com/real"})
        self.assertIn("https://example.com/real", kara.shown[0]["text"])

    def test_text_without_urls_is_untouched(self):
        kara = make_kara()
        kara.show_in_chat({"text": "просто текст без адресов"})
        self.assertEqual(kara.shown[0]["text"], "просто текст без адресов")

    def test_text_urls_are_kept_when_marking_is_enabled(self):
        kara = make_kara(sources_show_unverified=True)
        kara.show_in_chat({"text": "смотри https://выдумка.example/x"})
        self.assertIn("выдумка.example", kara.shown[0]["text"])

    def test_uppercase_scheme_is_hidden_too(self):
        """Регистр схемы не обходит фильтр: «HTTPS://…» — тот же адрес."""
        kara = make_kara()
        kara.show_in_chat({"text": "смотри HTTPS://выдумка.example/x"})
        self.assertNotIn("выдумка.example", kara.shown[0]["text"])

    def test_url_inside_link_caption_is_hidden(self):
        """Подпись подтверждённой ссылки — тоже текст: адрес в ней не показываем."""
        kara = make_kara()
        kara.note_known_urls("https://good.example/ok")
        kara.show_in_chat({
            "links": [{"url": "https://good.example/ok",
                       "title": "источник https://выдумка.example/в-подписи"}],
        })
        caption = kara.shown[0]["links"][0]["title"]
        self.assertNotIn("выдумка.example", caption)
        self.assertIn("ссылка не подтверждена", caption)


if __name__ == "__main__":
    unittest.main()
