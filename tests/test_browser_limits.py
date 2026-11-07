# -*- coding: utf-8 -*-
"""Тесты ограничения текста страницы из инструмента browser (task-41).

Герметично: ни Edge, ни сети. Проверяются чистые функции выжимки и обёртка
Browser.text() через подставной Browser без CDP.
"""

import unittest
from unittest import mock

import _kara_testbase  # noqa: F401
from _kara_testbase import KaraTestCase

from core import browser
from core import llm

# Реалистичный макет страницы заказов: меню сверху и снизу, заголовок,
# контентный блок, cookie-баннер и подвал.
AUTODOC_PAGE = """Мои заказы
Каталог
Корзина
Войти
Избранное
Мой профиль
Заказы
Гараж
Помощь
Заказ № 1234567
Оформлен 03.11.2026
Статус: готов к выдаче
Заберите до 20:00 по адресу: Москва, ул. Ленина, 1
Сумма: 4 560 ₽
Оплата: картой при получении
Товар: Колодки тормозные передние, артикул 113-42
Количество: 1
Мы используем файлы cookie, чтобы сайт работал лучше. Принять все
Продолжая пользоваться сайтом, вы соглашаетесь с политикой конфиденциальности.
Каталог
Корзина
Войти
Избранное
Мой профиль
© 2026 Автодок. Все права защищены.
"""

ARTICLE_PAGE = """Главная
Новости
Статьи
Как выбрать winter-шины: полный гид
Выбор зимних шин — это не только про рисунок протектора и цену. Нужно смотреть на индекс скорости, тип шипов и рекомендации производителя автомобиля.
Дополнительный абзац, который в выжимку обычно не попадает.
Подписаться на рассылку
© 2026 Журнал. Все права защищены.
"""


class FakeBrowser(browser.Browser):
    """Подставной Browser: отдаёт заданный текст вместо CDP."""

    def __init__(self, page_text=""):
        self.page = page_text
        self.expressions = []

    def _ensure_session(self):
        return "fake-session"

    def _eval_string(self, expression, session_id=None):
        self.expressions.append(expression)
        return self.page


# --- лимиты и обрезка -------------------------------------------------------


class LimitsTests(KaraTestCase, unittest.TestCase):
    def test_tool_limit_constants(self):
        self.assertEqual(browser.MAX_TOOL_TEXT_CHARS, 2000)
        self.assertEqual(browser.MAX_TOOL_TEXT_CHARS_HARD, 4000)
        self.assertEqual(browser.DIGEST_TEXT_CHARS, 1200)
        self.assertLessEqual(browser.MAX_TOOL_TEXT_CHARS, browser.MAX_TOOL_TEXT_CHARS_HARD)

    def test_default_limit(self):
        self.assertEqual(browser.tool_text_limit(), 2000)

    def test_requested_limit_is_clamped_to_ceiling(self):
        self.assertEqual(browser.tool_text_limit(9000), 2000)
        self.assertEqual(browser.tool_text_limit(500), 500)
        self.assertEqual(browser.tool_text_limit(6), 6)

    def test_zero_negative_and_garbage_mean_default(self):
        for bad in (0, -1, None, "abc", object()):
            with self.subTest(bad=bad):
                self.assertEqual(browser.tool_text_limit(bad), 2000)

    def test_hard_ceiling_limits_even_huge_running_constant(self):
        with mock.patch.object(browser, "MAX_TOOL_TEXT_CHARS", 10 ** 6):
            self.assertEqual(browser.tool_text_limit(), browser.MAX_TOOL_TEXT_CHARS_HARD)

    def test_cut_with_note_marks_and_fits(self):
        text = "я" * 5000
        result = browser.cut_with_note(text, 500)
        self.assertEqual(len(result), 500)
        self.assertIn("текст страницы обрезан", result)
        self.assertIn("показаны первые", result)

    def test_cut_with_short_text_untouched(self):
        self.assertEqual(browser.cut_with_note("коротко", 500), "коротко")

    def test_cut_with_tiny_limit_just_slices(self):
        self.assertEqual(browser.cut_with_note("Видимый текст страницы: привет", 6), "Видимы")
        self.assertEqual(browser.cut_with_note("текст", 0), "")


# --- огромная страница ------------------------------------------------------


class HugePageTests(KaraTestCase, unittest.TestCase):
    def huge_page(self):
        return "Заголовок страницы\n" + ("Осмысленный текст про заказ и доставку. " * 7000)

    def test_browser_text_is_capped_and_marked(self):
        page = self.huge_page()
        self.assertGreater(len(page), 200_000)
        browser_stub = FakeBrowser(page)
        result = browser_stub.text()
        self.assertLessEqual(len(result), browser.DIGEST_TEXT_CHARS)
        self.assertLessEqual(len(result), browser.MAX_TOOL_TEXT_CHARS)
        self.assertIn("текст страницы обрезан", result)
        self.assertIn("показаны первые", result)

    def test_two_hundred_thousand_chars_do_not_reach_model(self):
        page = "Заголовок\n" + ("Строка содержательного текста про доставку. " * 5000)
        self.assertGreater(len(page), 200_000)
        result = FakeBrowser(page).text(9000)  # main.py передаёт 9000
        self.assertLessEqual(len(result), 2000, "полотно дошло до модели")
        self.assertIn("обрезан", result)

    def test_negative_control_without_limits_no_marker(self):
        """Негативный контроль: с отключёнными лимитами обрезки нет (тест не пустой)."""
        page = self.huge_page()
        with mock.patch.object(browser, "MAX_TOOL_TEXT_CHARS", 10 ** 9), \
                mock.patch.object(browser, "MAX_TOOL_TEXT_CHARS_HARD", 10 ** 9), \
                mock.patch.object(browser, "DIGEST_TEXT_CHARS", 10 ** 9):
            result = FakeBrowser(page).text(max_chars=10 ** 9)
        self.assertGreater(len(result), 2000, "с отключённым лимитом текст обязан быть длинным")
        self.assertNotIn("обрезан", result)

    def test_negative_control_exceeds_default_limit_materially(self):
        page = self.huge_page()
        with mock.patch.object(browser, "MAX_TOOL_TEXT_CHARS", 10 ** 9), \
                mock.patch.object(browser, "MAX_TOOL_TEXT_CHARS_HARD", 10 ** 9), \
                mock.patch.object(browser, "DIGEST_TEXT_CHARS", 10 ** 9):
            unlimited = len(FakeBrowser(page).text(max_chars=10 ** 9))
        limited = len(FakeBrowser(page).text())
        self.assertGreater(unlimited, limited * 3, "лимит почти ничего не отсекает")


# --- выжимка вместо полотна -------------------------------------------------


class DigestTests(KaraTestCase, unittest.TestCase):
    def test_orders_page_gives_status_block(self):
        result = FakeBrowser(AUTODOC_PAGE).text()
        self.assertIn("Мои заказы", result, "заголовок потерян")
        self.assertIn("готов к выдаче", result)
        self.assertIn("20:00", result)
        self.assertLessEqual(len(result), browser.DIGEST_TEXT_CHARS)
        # Владелец хочет ровно такую фразу по смыслу: статус и срок без полотна.
        self.assertIn("Статус", result)

    def test_orders_page_has_no_menu_banner_or_footer(self):
        result = FakeBrowser(AUTODOC_PAGE).text()
        for junk in ("Каталог", "Корзина", "Избранное", "Войти", "Гараж",
                     "cookie", "политик", "©", "Все права защищены"):
            with self.subTest(junk=junk):
                self.assertNotIn(junk, result)

    def test_menu_is_not_the_content_block(self):
        result = FakeBrowser(AUTODOC_PAGE).text()
        self.assertFalse(result.startswith("Каталог"))

    def test_article_page_gives_heading_and_first_paragraph(self):
        result = FakeBrowser(ARTICLE_PAGE).text()
        self.assertIn("Как выбрать winter-шины", result)
        self.assertIn("индекс скорости", result)
        self.assertNotIn("Дополнительный абзац", result,
                         "выжимка не должна тянуть весь текст статьи")
        self.assertNotIn("Главная", result)
        self.assertNotIn("Подписаться", result)

    def test_digest_is_recognized_block_not_whole_page(self):
        result = browser.digest_page_text(AUTODOC_PAGE)
        self.assertLess(len(result), len(browser.clean_page_text(AUTODOC_PAGE)))
        self.assertLess(len(result), 400, "выжимка заказа должна быть короткой")

    def test_single_line_page_survives_as_is(self):
        # Совместимость с test_browser_module: текст из одной строки не меняется.
        self.assertEqual(browser.digest_page_text("Видимый текст страницы: привет"),
                         "Видимый текст страницы: привет")

    def test_unrecognized_page_gets_title_first_paragraph_and_note(self):
        page = "Очень странная страница\nсовсем без смысла\nи без всякой пользы\n"
        result = browser.digest_page_text(page)
        self.assertIn("Очень странная страница", result)
        self.assertIn("не удалось распознать блок", result)

    def test_menu_only_page_does_not_dump_menu(self):
        result = browser.digest_page_text("Каталог\nКорзина\nВойти\nИзбранное")
        self.assertIn("не удалось распознать блок", result)
        self.assertNotIn("Корзина", result)

    def test_empty_page(self):
        for empty in ("", "   ", "\n\n\t  \n", None):
            with self.subTest(empty=empty):
                self.assertEqual(browser.digest_page_text(empty), "")

    def test_browser_text_of_empty_page_is_empty_main_says_no_text(self):
        # main.py:2166 сам подставляет «На странице нет текста.» — здесь пусто.
        self.assertEqual(FakeBrowser("   \n ").text(), "")

    def test_junk_only_page_is_not_empty(self):
        result = browser.digest_page_text(
            "<div class='x'>\n[ref=e12]\n© 2026\nМы используем cookie. Принять\n"
        )
        self.assertNotIn("<div", result)
        self.assertNotIn("ref=", result)


# --- чистка мусора ----------------------------------------------------------


class CleanupTests(KaraTestCase, unittest.TestCase):
    def test_html_tags_removed(self):
        cleaned = browser.clean_page_text("<div class='wrap'>Текст</div><br/>Ещё")
        self.assertNotIn("<div", cleaned)
        self.assertNotIn("<br", cleaned)
        self.assertIn("Текст", cleaned)
        self.assertIn("Ещё", cleaned)

    def test_playwright_and_markup_artifacts_removed(self):
        page = (
            "button \"Принять\" [ref=e12]\n"
            "link \"Заказы\" [ref=e15]\n"
            "class=\"menu\" id=main\n"
            "data-qa=\"order\" aria-label='Статус'\n"
            "Статус: готов к выдаче\n"
        )
        cleaned = browser.clean_page_text(page)
        for junk in ("[ref=", "ref=", "class=", "id=", "data-qa", "aria-label"):
            with self.subTest(junk=junk):
                self.assertNotIn(junk, cleaned)
        self.assertIn("готов к выдаче", cleaned)

    def test_cookie_banners_removed(self):
        page = (
            "Контент заказа: готов к выдаче.\n"
            "Мы используем файлы cookie, чтобы сайт работал лучше. Принять все\n"
            "Продолжая пользоваться сайтом, вы соглашаетесь с политикой конфиденциальности.\n"
            "Accept all cookies\n"
        )
        cleaned = browser.clean_page_text(page)
        self.assertIn("готов к выдаче", cleaned)
        for junk in ("cookie", "Продолжая", "Accept", "политик"):
            with self.subTest(junk=junk):
                self.assertNotIn(junk, cleaned)

    def test_footer_and_copyright_removed(self):
        page = "Статус: готов к выдаче\n© 2026 Автодок. Все права защищены.\nAll rights reserved\n"
        cleaned = browser.clean_page_text(page)
        self.assertIn("готов к выдаче", cleaned)
        self.assertNotIn("©", cleaned)
        self.assertNotIn("rights", cleaned)

    def test_repeated_lines_removed(self):
        page = "Заказ № 5\nКаталог\nКаталог\nКаталог\nКорзина\nКорзина\n"
        cleaned = browser.clean_page_text(page)
        self.assertEqual(cleaned.count("Каталог"), 1)
        self.assertEqual(cleaned.count("Корзина"), 1)

    def test_repeated_data_lines_with_digits_kept(self):
        # Одинаковые строки с цифрами — это данные, а не меню (если они не подряд).
        page = "Итого: 100 ₽\nДоставка: 0 ₽\nИтого: 100 ₽\n"
        self.assertEqual(browser.clean_page_text(page).count("Итого"), 2)

    def test_consecutive_identical_lines_removed_even_with_digits(self):
        page = "Итого: 100 ₽\nИтого: 100 ₽\n"
        self.assertEqual(browser.clean_page_text(page).count("Итого"), 1)

    def test_empty_lines_removed(self):
        cleaned = browser.clean_page_text("Строка один\n\n\n\nСтрока два\n   \n")
        self.assertNotIn("\n\n", cleaned)
        self.assertEqual(cleaned, "Строка один\nСтрока два")

    def test_control_chars_and_tabs_normalized(self):
        cleaned = browser.clean_page_text("Текст\x07 с\tтабом\r\nи переводом\rстроки")
        self.assertNotIn("\x07", cleaned)
        self.assertNotIn("\t", cleaned)
        self.assertNotIn("\r", cleaned)
        self.assertIn("Текст", cleaned)


# --- ссылки -----------------------------------------------------------------


class LinkTests(KaraTestCase, unittest.TestCase):
    def test_links_are_capped_at_ten(self):
        page = "\n".join("Ссылка https://shop.example/item-%d" % i for i in range(15))
        cleaned = browser.clean_page_text(page)
        self.assertEqual(len(browser._URL_RE.findall(cleaned)), browser.MAX_LINKS)
        self.assertIn("ссылок не показано: 5", cleaned)

    def test_duplicate_links_removed(self):
        page = "Сайт https://a.example/x и ещё https://a.example/x"
        cleaned = browser.clean_page_text(page)
        self.assertEqual(len(browser._URL_RE.findall(cleaned)), 1)

    def test_tracking_parameters_stripped(self):
        cleaned = browser.clean_page_text(
            "Смотри https://shop.example/item?utm_source=mail&utm_medium=email&q=1"
        )
        url = browser._URL_RE.findall(cleaned)[0]
        self.assertNotIn("utm_", url)
        self.assertIn("q=1", url)

    def test_tracking_only_query_disappears(self):
        cleaned = browser.clean_page_text("Ссылка https://a.example/x?utm_source=mail&yclid=42")
        self.assertEqual(browser._URL_RE.findall(cleaned), ["https://a.example/x"])

    def test_clean_link_rejects_long_and_non_http(self):
        self.assertEqual(browser.clean_link("https://a.example/" + "x" * 400), "")
        self.assertEqual(browser.clean_link("javascript:alert(1)"), "")
        self.assertEqual(browser.clean_link("file:///C:/secret.txt"), "")
        self.assertEqual(browser.clean_link("просто текст"), "")

    def test_links_survive_in_digest_without_duplicates(self):
        page = (
            "Статус заказа\nЗаказ готов к выдаче, подробности: "
            "https://shop.example/order/1?utm_source=mail\n"
            "https://shop.example/order/1?utm_source=mail\n"
        )
        result = browser.digest_page_text(page)
        urls = browser._URL_RE.findall(result)
        self.assertEqual(len(urls), 1)
        self.assertNotIn("utm_", result)


# --- обёртка Browser.text() -------------------------------------------------


class BrowserTextTests(KaraTestCase, unittest.TestCase):
    def test_text_uses_only_inner_text_expression(self):
        stub = FakeBrowser(AUTODOC_PAGE)
        stub.text()
        self.assertEqual(stub.expressions, [browser._JS_TEXT])

    def test_text_honours_small_limit_and_keeps_contract(self):
        self.assertEqual(FakeBrowser("Видимый текст страницы: привет").text(max_chars=6), "Видимы")
        self.assertEqual(FakeBrowser("Видимый текст страницы: привет").text(),
                         "Видимый текст страницы: привет")

    def test_page_text_is_capped_too(self):
        result = FakeBrowser("x" * 10_000).page_text()
        self.assertLessEqual(len(result), browser.MAX_TOOL_TEXT_CHARS)

    def test_page_text_does_not_clean_but_stays_short(self):
        result = FakeBrowser(AUTODOC_PAGE).page_text()
        self.assertIn("cookie", result.lower(), "page_text — сырой текст для отладки")
        self.assertLessEqual(len(result), browser.MAX_TOOL_TEXT_CHARS)

    def test_browser_response_never_exceeds_hard_ceiling(self):
        for page in (AUTODOC_PAGE, ARTICLE_PAGE, "я" * 300_000):
            with self.subTest(title=page[:20]):
                self.assertLessEqual(len(FakeBrowser(page).text(9000)),
                                     browser.MAX_TOOL_TEXT_CHARS)


# --- правило в промпте ------------------------------------------------------


class PromptTests(KaraTestCase, unittest.TestCase):
    def test_prompt_forbids_retelling_page(self):
        prompt = llm.SYSTEM_PROMPT
        self.assertIn("не пересказывай", prompt)
        self.assertIn("не цитируй целиком", prompt)

    def test_prompt_requires_one_two_sentences_about_result(self):
        prompt = llm.SYSTEM_PROMPT
        self.assertIn("одна-две фразы итога", prompt)

    def test_prompt_sends_details_to_show_in_chat(self):
        prompt = llm.SYSTEM_PROMPT
        self.assertIn("Подробности — только в show_in_chat", prompt)
        self.assertIn("явно попросил", prompt)

    def test_prompt_explains_truncation_marker(self):
        prompt = llm.SYSTEM_PROMPT
        self.assertIn("текст страницы обрезан", prompt)
        self.assertIn("не проси полный текст", prompt)

    def test_prompt_example_matches_owner_language(self):
        self.assertIn("Заказ нашла, готов к выдаче, забрать до 20:00", llm.SYSTEM_PROMPT)

    def test_browser_tool_description_mentions_digest(self):
        tool = [item for item in llm.TOOLS if item["function"]["name"] == "browser"]
        self.assertEqual(len(tool), 1)
        description = tool[0]["function"]["description"]
        self.assertIn("выжимк", description)
        self.assertIn("2000", description)

    def test_text_action_description_mentions_digest(self):
        tool = [item for item in llm.TOOLS if item["function"]["name"] == "browser"][0]
        action = tool["function"]["parameters"]["properties"]["action"]["description"]
        self.assertIn("выжимка", action)
        self.assertIn("1200", action)


if __name__ == "__main__":
    unittest.main()
