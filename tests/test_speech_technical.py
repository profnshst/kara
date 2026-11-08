"""Регрессия 09.11.2026: Кара читает разметку вызова и код со страницы.

Причина жалобы «опять читает код с сайта»: модель присылает разметку вызова
инструмента ОБЫЧНЫМ ТЕКСТОМ, причём с ПОЛНОШИРИННЫМИ разделителями —
«<｜DSML｜ calls>» (U+FF5C вместо ASCII «|») и «<｜tool▁calls｜>» (U+2581 вместо
«_»). Прежние шаблоны пускали после «<» только ASCII-черту, поэтому совпадения
не было вовсе, и разметка уходила и в окно, и в голос.

Второй слой — инлайновый код со страницы: «onclick="…"», «GET /api/…», CSS в
одну строку и ОБОРВАННЫЙ тег на границе чтения страницы.
"""

import re
import unittest
from unittest import mock

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import llm, speech

#: U+FF5C — полноширинная вертикальная черта, которой модель пишет разметку.
FW = "\uff5c"
#: U+2581 — маркер начала слова, он же заменяет «_» в именах.
MK = "\u2581"

#: Реальный образец из истории диалога (сообщения #39/#41/#45).
OWNER_MARKUP_CALLS = "<%sDSML%s calls>" % (FW, FW)
OWNER_MARKUP_INVOKE = '<%sDSML%s invoke name="browser">' % (FW, FW)
OWNER_MARKUP_PARAM = (
    '<%sDSML%s parameter name="action" string="true">text</%sDSML%s parameter>'
    % (FW, FW, FW, FW)
)
OWNER_MARKUP_CLOSE = "</%sDSML%s invoke>\n</%sDSML%s calls>" % (FW, FW, FW, FW)
OWNER_MARKUP_UNDERSCORE = "<%stool%scalls%s>" % (FW, MK, FW)

OWNER_SAMPLES = (
    OWNER_MARKUP_CALLS,
    OWNER_MARKUP_INVOKE,
    OWNER_MARKUP_PARAM,
    OWNER_MARKUP_CLOSE,
    OWNER_MARKUP_UNDERSCORE,
)

HUMAN = "Сегодня в Москве ясно и прохладно, без осадков."

#: Страница поиска, обрезанная на 600 КБ посреди тега — как настоящий обрыв.
TRUNCATED_PAGE = (
    "<h1>Результаты поиска</h1>\n"
    '<div class="serp-item" data-cid="123" onclick="return go(this)">'
    '<a href="/link?url=abc">Первый результат про погоду</a></div>\n'
    "<p>Сегодня в Москве ясно и прохладно, без осадков.</p>\n"
    '<div class="serp-item" data-cid="124'
)


class FullwidthMarkupTests(KaraTestCase, unittest.TestCase):
    """Полноширинные разделители ловятся и в речи, и в окне, и в llm."""

    def test_every_owner_sample_is_recognized(self):
        for sample in OWNER_SAMPLES:
            with self.subTest(sample=sample):
                self.assertTrue(speech.has_tool_markup(sample), "разметка не найдена")

    def test_every_owner_sample_is_muted_in_speech(self):
        for sample in OWNER_SAMPLES:
            with self.subTest(sample=sample):
                spoken, _details = speech.speech_ready(sample)
                self.assertTrue(
                    speech.looks_like_template(spoken),
                    "в голос ушло %r вместо короткой фразы" % spoken,
                )
                # Ни одного символа разметки в речи.
                for marker in (FW, MK, "DSML", "invoke"):
                    self.assertNotIn(marker, spoken)

    def test_markup_only_reply_becomes_short_phrase(self):
        """Ответ из одной разметки — короткая фраза, а не пустота и не «text»."""
        spoken, details = speech.speech_ready(OWNER_MARKUP_PARAM)

        self.assertTrue(spoken.strip(), "Кара не должна молчать")
        self.assertTrue(speech.looks_like_template(spoken))
        self.assertNotEqual(spoken.strip().lower(), "text")
        self.assertIn("окне", spoken)  # «подробности в окне»
        self.assertIn("text", details)  # в окно — что было вырезано

    def test_human_text_is_not_touched(self):
        self.assertEqual(speech.speech_ready(HUMAN), (HUMAN, ""))
        self.assertFalse(speech.has_tool_markup(HUMAN))

    def test_ascii_and_legacy_forms_still_work(self):
        for sample in (
            '<|DSML|invoke name="browser">',
            "<|tool_calls|>",
            '<invoke_name="read_file">',
            "<｜DSML｜ calls>".replace(FW, "|"),
        ):
            with self.subTest(sample=sample):
                self.assertTrue(speech.has_tool_markup(sample), sample)
                spoken, _details = speech.speech_ready(sample)
                self.assertTrue(speech.looks_like_template(spoken), spoken)

    def test_tool_name_is_logged_but_not_executed(self):
        """Политику не меняем: имя инструмента — в журнал, вызов не исполняем."""
        tools = speech.tool_markup_tools(OWNER_MARKUP_INVOKE)
        self.assertEqual(tools, ["browser"])

    def test_llm_uses_the_same_rule(self):
        """У llm своя копия шаблона была дырявой — теперь правило одно."""
        for sample in OWNER_SAMPLES:
            with self.subTest(sample=sample):
                self.assertTrue(llm.Llm.looks_like_tool_markup(None, sample))
        self.assertEqual(
            llm.Llm.strip_tool_markup(None, OWNER_MARKUP_PARAM).strip(), "text"
        )

    def test_markup_does_not_reach_the_window(self):
        spoken, details = speech.speech_ready(OWNER_MARKUP_INVOKE)
        self.assertNotIn(FW, details)
        self.assertNotIn("DSML", details)
        self.assertTrue(speech.looks_like_template(spoken))


class PageCodeTests(KaraTestCase, unittest.TestCase):
    """Инлайновый код со страницы не читается вслух (второй слой)."""

    CASES = (
        (
            'Нажмите на кнопку с атрибутом onclick="openMenu()" и выберите пункт.',
            "openMenu",
        ),
        ('Добавьте класс class="nav-item active" в разметку меню.', "nav-item"),
        ("Запрос GET /api/v1/users возвращает список пользователей.", "api"),
        ("В стилях укажите body { margin: 0; padding: 0; }", "margin"),
        ('document.getElementById("menu").style.display = "none";', "display"),
        ("<h1>Документация</h1>", "<"),
        ('Кнопка задаётся так: <button type="button" id="send">Отправить</button>', "button"),
    )

    def test_inline_code_is_not_spoken(self):
        for text, marker in self.CASES:
            with self.subTest(text=text):
                spoken, _details = speech.speech_ready(text)
                self.assertNotIn(marker, spoken, "в голос ушло: %r" % spoken)
                self.assertNotIn("{", spoken)
                self.assertNotIn("</", spoken)

    def test_human_words_survive_inline_code(self):
        spoken, _details = speech.speech_ready(self.CASES[0][0])
        self.assertIn("Нажмите", spoken)
        self.assertIn("выберите пункт", spoken)

    def test_tag_text_survives(self):
        """Из «<h1>Документация</h1>» человек должен услышать слово."""
        spoken, _details = speech.speech_ready("<h1>Документация</h1>")
        self.assertIn("Документация", spoken)

    def test_truncated_page_tag_is_not_spoken(self):
        """Оборванный тег на границе чтения страницы — ровно этот случай был живьём."""
        spoken, _details = speech.speech_ready(TRUNCATED_PAGE)

        self.assertNotIn("<div", spoken)
        self.assertNotIn("data-cid", spoken)
        self.assertNotIn(FW, spoken)
        # Человеческое при этом осталось.
        self.assertIn("Результаты поиска", spoken)
        self.assertIn("ясно и прохладно", spoken)

    def test_truncated_page_goes_to_window_as_details(self):
        _spoken, details = speech.speech_ready(TRUNCATED_PAGE)
        self.assertIn("serp-item", details)  # в окне подробности целые


class MarkupNegativeControlTests(KaraTestCase, unittest.TestCase):
    """Негативный контроль: со снятой защитой разметка читается вслух."""

    NEVER = re.compile(r"(?!x)x")

    def test_without_rule_fullwidth_markup_is_spoken(self):
        with mock.patch.object(speech, "_TOOL_TAG_RE", self.NEVER), \
                mock.patch.object(speech, "strip_inline_code", lambda text: text):
            spoken, _details = speech.speech_ready(OWNER_MARKUP_CALLS)

        self.assertIn(FW, spoken, "негативная проверка не сработала")
        self.assertIn("DSML", spoken)
        with self.assertRaises(AssertionError):
            self.assertNotIn("DSML", spoken)

    def test_without_inline_cleaner_page_code_is_spoken(self):
        with mock.patch.object(speech, "strip_inline_code", lambda text: text):
            spoken, _details = speech.speech_ready(TRUNCATED_PAGE)

        self.assertIn("data-cid", spoken, "негативная проверка не сработала")
        with self.assertRaises(AssertionError):
            self.assertNotIn("data-cid", spoken)


if __name__ == "__main__":
    unittest.main()
