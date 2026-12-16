"""Тесты фильтра речи: технический вывод не читается вслух, подробности — в окно.

Проверяется одна точка правды — core/speech.py — и её подключение к озвучке
(core/main.py) и к запасному ответу (core/llm.py). Герметично: сеть, звук и
модель не нужны, мост и синтез подменяются.

Отдельно есть негативная проверка: она показывает, что тесты не пустые — если
фильтр отключить, тот же технический текст уходит в синтез дословно.
"""

import json
import re
import unittest
from unittest import mock

import _kara_testbase  # noqa: F401  (ставит KARA_DATA_DIR до core.*)
from _kara_testbase import KaraTestCase

from core import llm as llm_mod
from core import main as main_mod
from core import speech

#: Настоящий технический вывод — такой в голос попадать не должен.
TECH_JSON = '{"id": 1, "name": "Кара", "items": [1, 2, 3], "size": 42}'
TECH_JSON_MULTILINE = '{\n  "name": "Кара",\n  "items": [1, 2, 3]\n}'
TECH_LISTING = "a.txt 100\nb.txt 200\nc.txt 300"
TECH_TABLE = "| имя | размер |\n| a.txt | 100 |"
TECH_TRACEBACK = 'Traceback (most recent call last):\n  File "main.py", line 42'
TECH_STDERR_MIDDLE = "Команда упала: stderr: доступ запрещён"
TECH_TRACEBACK_MIDDLE = "Ошибка: Traceback (most recent call last)"
TECH_PATH = r"C:\Users\user\Documents\Кара\history.json"
TECH_FILE_BODY = "# Настройки Кары\n[tts]\nvolume = 0.8\nvoice = ru-RU-SvetlanaNeural"
TECH_FENCE = "Смотри:\n```powershell\nGet-Date\n```\nготово"
TECH_LONG_TOKEN = "hash a3f5c9d1e8b7a6f4c2d0e9b8a7f6c5d4e3b2a1f0c9d8e7b6a5f4c3d2e1b0a9f8"

#: Точный пример владельца (07.11.2026): модель написала вызов инструмента ТЕКСТОМ,
#: Кара приняла это за ответ, показала в окне и прочитала вслух.
OWNER_TOOL_MARKUP = (
    "<tool_calls>\n"
    '<invoke_name="read_file">\n'
    '<parameter_name="path">C:\\Users\\user\\AppData\\Local\\zapret\\run.ps1</parameter_>\n'
    "</invoke_>\n"
    '<invoke_name="read_file">\n'
    '<parameter_name="path">C:\\Users\\user\\AppData\\Local\\zapret\\telegram-ipset.txt</parameter_>\n'
    "</invoke_>\n"
    "</tool_calls>"
)
#: Та же разметка внутри человеческой фразы: человек должен звучать, теги — нет.
MIXED_TOOL_MARKUP = 'Сейчас посмотрю: <invoke_name="read_file"> и скажу'

#: Варианты разметки: каждый проверяется отдельно.
TOOL_MARKUP_VARIANTS = {
    "одиночный <tool_call>": '<tool_call>{"name": "read_file"}</tool_call>',
    "antml:invoke": 'antml:invoke name="read_file"',
    "закрывающие теги": "</tool_calls></invoke_></parameter_>",
    "<function_call>": '<function_call name="browser">открой</function_call>',
    "DSML": '<|DSML|invoke name="browser">',
    "<|tool_call|>": "<|tool_call|>read_file<|/tool_call|>",
    "только открывающий": "<tool_calls",
    "внутри фразы": 'Готово. <parameter_name="path">C:\\temp\\a.txt</parameter_> Всё.',
}

TECH_CASES = {
    "JSON одной строкой": TECH_JSON,
    "JSON многострочный": TECH_JSON_MULTILINE,
    "листинг": TECH_LISTING,
    "таблица": TECH_TABLE,
    "содержимое файла": TECH_FILE_BODY,
    "traceback": TECH_TRACEBACK,
    "stderr в середине строки": TECH_STDERR_MIDDLE,
    "Traceback в середине строки": TECH_TRACEBACK_MIDDLE,
    "длинный путь": TECH_PATH,
    "блок кода": TECH_FENCE,
    "длинный токен": TECH_LONG_TOKEN,
}

#: Живые человеческие фразы: их трогать нельзя (защита от ложных срабатываний).
HUMAN_CASES = (
    "Проверила — обновлений нет",
    r"Нашла 12 файлов в C:\work",
    "Внимание: файл будет перезаписан",
    "Осторожно: удалю файл без спроса",
    "Не смогла открыть документ",
    "Нужно подтверждение",
    "Доброе утро, Олег.",
    "Сегодня хорошая погода, +5 градусов.",
)


class FakeTts:
    """Синтез-заглушка: запоминает, что именно собирались произнести."""

    def __init__(self, path):
        self.said = []
        self.used_fallback = False
        self._path = path

    async def synth_cued(self, text):
        self.said.append(text)
        return str(self._path), [{"t": 0.0, "d": 0.1, "w": "тест"}]


class SpeechReadyTests(KaraTestCase, unittest.TestCase):
    """Сам фильтр: что вырезается, что остаётся, что уходит в окно."""

    def test_technical_is_not_spoken(self):
        for label, raw in TECH_CASES.items():
            with self.subTest(case=label):
                spoken, details = speech.speech_ready(raw)
                self.assertNotEqual(spoken, raw, "технический текст ушёл в речь")
                self.assertEqual(details, raw, "подробности потерялись")
                self.assertTrue(spoken.strip(), "речь не должна быть пустой")

    def test_human_phrases_are_untouched(self):
        for phrase in HUMAN_CASES:
            with self.subTest(phrase=phrase):
                spoken, details = speech.speech_ready(phrase)
                self.assertEqual(spoken, phrase)
                self.assertEqual(details, "", "нечего показывать — нечего и присылать")

    def test_no_silence_when_everything_cut(self):
        for label, raw in TECH_CASES.items():
            with self.subTest(case=label):
                spoken, _ = speech.speech_ready(raw)
                self.assertTrue(spoken.strip(), "молчания быть не должно")

    def test_human_part_survives_next_to_technical(self):
        raw = "Проверила обновления, новых нет.\n" + TECH_LISTING
        spoken, details = speech.speech_ready(raw)
        self.assertIn("обновления", spoken)
        self.assertNotIn("a.txt 100", spoken)
        self.assertEqual(details, raw)

    def test_important_warning_is_never_cut(self):
        """«Внимание» проходит, даже если внутри техническое."""
        raw = "Внимание: файл будет перезаписан\n" + TECH_JSON
        spoken, details = speech.speech_ready(raw)
        self.assertIn("Внимание: файл будет перезаписан", spoken)
        self.assertNotIn('"id"', spoken)
        self.assertEqual(details, raw)

    def test_templates(self):
        self.assertEqual(
            speech.speech_ready(TECH_TRACEBACK)[0], speech.TEMPLATE_ERROR
        )
        self.assertEqual(
            speech.speech_ready('{"status": "ok", "items": []}')[0],
            speech.TEMPLATE_DONE,
        )
        self.assertEqual(
            speech.speech_ready('{"found": 12, "items": []}')[0],
            "Нашла 12 записей, показываю в окне",
        )
        self.assertEqual(speech.speech_ready(TECH_JSON)[0], speech.TEMPLATE_GENERIC)

    def test_templates_are_recognised(self):
        for text in (
            speech.TEMPLATE_ERROR,
            speech.TEMPLATE_DONE,
            speech.TEMPLATE_GENERIC,
            "Нашла 12 записей, показываю в окне",
        ):
            self.assertTrue(speech.looks_like_template(text))
        self.assertFalse(speech.looks_like_template("Проверила — обновлений нет"))

    def test_empty_and_none(self):
        self.assertEqual(speech.speech_ready(""), ("", ""))
        self.assertEqual(speech.speech_ready("   "), ("", ""))
        self.assertEqual(speech.speech_ready(None), ("", ""))

    def test_url_becomes_words(self):
        spoken, details = speech.speech_ready("Смотри https://example.com/page и скажи")
        self.assertEqual(spoken, "Смотри ссылка в окне и скажи")
        self.assertNotIn("http", spoken)
        self.assertEqual(details, "")

    def test_multiline_becomes_one_phrase(self):
        raw = "Купить хлеб\nПозвонить маме\n" + TECH_JSON
        spoken, details = speech.speech_ready(raw)
        self.assertNotIn("\n", spoken)
        self.assertIn("Купить хлеб", spoken)
        self.assertEqual(details, raw)

    def test_unclosed_code_fence_is_cut(self):
        raw = "Смотри:\n```python\nsecret = 1"
        spoken, _ = speech.speech_ready(raw)
        self.assertNotIn("secret", spoken)


class ToolMarkupTests(KaraTestCase, unittest.TestCase):
    """Разметка вызова инструмента, пришедшая текстом: не звучит и не видна."""

    def test_owner_example_is_not_spoken_and_not_shown(self):
        spoken, details = speech.speech_ready(OWNER_TOOL_MARKUP)

        self.assertTrue(spoken.strip(), "молчания быть не должно")
        self.assertFalse(speech.has_tool_markup(spoken), "теги ушли в речь")
        self.assertFalse(speech.has_tool_markup(details), "теги ушли в окно")
        for tag in ("<tool_calls", "<invoke", "<parameter", "</tool_calls>"):
            self.assertNotIn(tag, spoken)
            self.assertNotIn(tag, details)
        self.assertNotIn("invoke_name", details)

    def test_markup_inside_human_phrase_keeps_the_human_part(self):
        spoken, details = speech.speech_ready(MIXED_TOOL_MARKUP)

        self.assertIn("Сейчас посмотрю", spoken, "человеческая часть потерялась")
        self.assertFalse(speech.has_tool_markup(spoken))
        self.assertFalse(speech.has_tool_markup(details))

    def test_only_markup_gives_short_phrase(self):
        for raw in ("<tool_calls></tool_calls>", "</invoke_>", "<|DSML|invoke>"):
            with self.subTest(case=raw):
                spoken, _ = speech.speech_ready(raw)
                self.assertTrue(spoken.strip(), "пустота вместо фразы")
                self.assertTrue(speech.looks_like_template(spoken), spoken)

    def test_tag_variants_are_never_spoken_or_shown(self):
        for label, raw in TOOL_MARKUP_VARIANTS.items():
            with self.subTest(case=label):
                spoken, details = speech.speech_ready(raw)
                self.assertTrue(spoken.strip(), label)
                self.assertFalse(speech.has_tool_markup(spoken), label)
                self.assertFalse(speech.has_tool_markup(details), label)

    def test_helpers(self):
        self.assertTrue(speech.has_tool_markup(OWNER_TOOL_MARKUP))
        self.assertTrue(speech.has_tool_markup(MIXED_TOOL_MARKUP))
        self.assertFalse(speech.has_tool_markup("Проверила — обновлений нет"))
        self.assertEqual(speech.tool_markup_tools(OWNER_TOOL_MARKUP), ["read_file"])
        self.assertEqual(speech.tool_markup_tools("просто текст"), [])
        stripped = speech.strip_tool_markup(OWNER_TOOL_MARKUP)
        self.assertFalse(speech.has_tool_markup(stripped))
        self.assertNotIn("=", stripped, "от тега остался мусор вида =\"read_file\"")

    def test_human_phrases_are_not_mistaken_for_markup(self):
        for phrase in HUMAN_CASES:
            with self.subTest(phrase=phrase):
                self.assertFalse(speech.has_tool_markup(phrase))


class CleanAnswerMarkupTests(KaraTestCase, unittest.TestCase):
    """Ответ модели с разметкой: в окне — без тегов, и ничего не исполняем."""

    def kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.llm = llm_mod.Llm.__new__(llm_mod.Llm)
        kara.problems = []
        kara.note_problem = lambda what, detail="": kara.problems.append(what)
        return kara

    def test_owner_example_is_cleaned_for_window(self):
        kara = self.kara()
        with self.assertLogs("kara.main", level="WARNING") as logs:
            cleaned = kara._clean_answer(OWNER_TOOL_MARKUP)

        self.assertFalse(speech.has_tool_markup(cleaned))
        self.assertEqual(cleaned, main_mod.TOOL_MARKUP_REPLY)
        self.assertTrue(cleaned.strip(), "в окне не должно быть пустоты")
        # Имя инструмента видно в журнале — такие случаи надо замечать.
        self.assertIn("read_file", "\n".join(logs.output))
        self.assertTrue(kara.problems)

    def test_mixed_answer_keeps_human_text(self):
        kara = self.kara()
        with self.assertLogs("kara.main", level="WARNING"):
            cleaned = kara._clean_answer(MIXED_TOOL_MARKUP)

        self.assertIn("Сейчас посмотрю", cleaned)
        self.assertFalse(speech.has_tool_markup(cleaned))

    def test_human_answer_is_untouched(self):
        kara = self.kara()
        self.assertEqual(
            kara._clean_answer("Проверила — обновлений нет"), "Проверила — обновлений нет"
        )

    def test_no_tools_are_executed(self):
        """Разметку не парсим и не исполняем: модель могла выдумать вызов."""
        kara = self.kara()
        calls = []
        kara.run_tool = lambda name, args=None: calls.append((name, args))
        with self.assertLogs("kara.main", level="WARNING"):
            kara._clean_answer(OWNER_TOOL_MARKUP)
        self.assertEqual(calls, [], "разметку нельзя исполнять")

    def test_note_path_is_cleaned_too(self):
        """Разметка не должна попадать в окно и заметкой (отчёты фоновых задач)."""
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.sent = []

        async def send(payload):
            kara.sent.append(payload)

        kara._send = send

        async def idle(*args, **kwargs):
            return None

        kara._idle = idle
        kara._details_shown = False
        import asyncio

        with self.assertLogs("kara.main", level="WARNING"):
            asyncio.run(kara.notify_user(OWNER_TOOL_MARKUP, voice=False))

        notes = [item for item in kara.sent if item.get("type") == "chat_note"]
        self.assertEqual(len(notes), 1)
        self.assertFalse(speech.has_tool_markup(notes[0]["text"]))
        self.assertEqual(notes[0]["text"], main_mod.TOOL_MARKUP_REPLY)


class MarkupNegativeControlTests(KaraTestCase, unittest.TestCase):
    """Негативный контроль: без правила разметка уходит в речь и в окно."""

    #: Шаблон, который не совпадает ни с чем: «правило выключено».
    NEVER = re.compile(r"(?!x)x")

    def test_without_rule_markup_would_be_spoken(self):
        # Защиты теперь два слоя: правило разметки вызова И вырезание инлайновой
        # разметки (теги). «Снять защиту» = снять оба, иначе проверка пустая.
        #: 16.12.2026: кроме _TOOL_TAG_RE появились правила на произвольные
        #: XML-теги, поэтому «выключить защиту» = выключить их все разом.
        with mock.patch.object(speech, "_TOOL_TAG_RE", self.NEVER), \
                mock.patch.object(speech, "_XML_TAG_RE", self.NEVER), \
                mock.patch.object(speech, "_JUNK_TAG_RE", self.NEVER), \
                mock.patch.object(speech, "strip_inline_code", lambda text: text):
            spoken, _details = speech.speech_ready(OWNER_TOOL_MARKUP)

        self.assertIn("<tool_calls", spoken, "негативная проверка не сработала")
        self.assertIn("invoke_name", spoken)
        with self.assertRaises(AssertionError):
            # Ровно то утверждение, которое проверяют основные тесты: без правила
            # оно падает — значит тесты не пустые.
            self.assertNotIn("<tool_calls", spoken)

    def test_without_rule_markup_would_reach_the_window(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.llm = llm_mod.Llm.__new__(llm_mod.Llm)
        kara.note_problem = lambda what, detail="": None

        with mock.patch.object(speech, "_TOOL_TAG_RE", self.NEVER), \
                mock.patch.object(speech, "_XML_TAG_RE", self.NEVER), \
                mock.patch.object(speech, "_JUNK_TAG_RE", self.NEVER):
            cleaned = kara._clean_answer(OWNER_TOOL_MARKUP)

        # Старая проверка llm.py эту форму не знает (после «invoke» идёт «_»,
        # а не граница слова) — поэтому без нового правила мусор доходит до окна.
        self.assertIn("<tool_calls", cleaned)
        self.assertIn("invoke_name", cleaned)


class SpeechTextWrapperTests(KaraTestCase, unittest.TestCase):
    """Обёртка в main.py сохранена: на неё смотрят прежние проверки."""

    def test_wrapper_delegates(self):
        self.assertEqual(
            main_mod.speech_text("Смотри https://example.com/page и скажи мнение"),
            "Смотри ссылка в окне и скажи мнение",
        )
        self.assertIsNone(main_mod.speech_text(None))
        self.assertEqual(main_mod.speech_text(""), "")
        self.assertEqual(
            main_mod.speech_text("Доброе утро, Олег."), "Доброе утро, Олег."
        )

    def test_wrapper_hides_technical(self):
        spoken = main_mod.speech_text(TECH_JSON)
        self.assertNotIn('"id"', spoken)
        self.assertEqual(spoken, speech.TEMPLATE_GENERIC)

    def test_url_regex_is_shared(self):
        self.assertIs(main_mod.URL_IN_TEXT_RE, speech.URL_RE)


class SpeakTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Озвучка: техническое не звучит, подробности уходят в окно."""

    def setUp(self):
        super().setUp()
        self.mp3 = self.tempdir / "fake.mp3"
        self.mp3.write_bytes(b"\xff\xf3" + b"\x00" * 32)

    def make_kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.tts = FakeTts(self.mp3)
        kara.settings = {"tts_volume": 0.0}
        kara.bridge = mock.Mock()
        kara.bridge.send = mock.AsyncMock()
        kara._details_shown = False
        kara._told_about_fallback = True
        kara.sent = []

        async def record(payload):
            kara.sent.append(payload)

        kara._send = record
        return kara

    def payloads(self, kara, kind):
        """Всё, что ушло в окно: и через _send, и напрямую через мост."""
        items = list(kara.sent)
        for call in kara.bridge.send.await_args_list:
            if call.args:
                items.append(call.args[0])
        return [
            item
            for item in items
            if isinstance(item, dict) and item.get("type") == kind
        ]

    async def speak(self, kara, text):
        with mock.patch.object(main_mod.audio, "play", lambda *a, **k: None):
            await kara.speak(text)

    async def test_technical_answer_not_spoken_but_shown(self):
        kara = self.make_kara()
        await self.speak(kara, TECH_JSON)

        self.assertEqual(kara.tts.said, [speech.TEMPLATE_GENERIC])
        shows = self.payloads(kara, "chat_show")
        self.assertEqual(len(shows), 1)
        self.assertEqual(shows[0]["title"], "Подробности")
        self.assertEqual(shows[0]["text"], TECH_JSON)
        self.assertEqual(shows[0]["links"], [])

    async def test_human_answer_not_shown_in_window(self):
        kara = self.make_kara()
        await self.speak(kara, "Проверила — обновлений нет")

        self.assertEqual(kara.tts.said, ["Проверила — обновлений нет"])
        self.assertEqual(self.payloads(kara, "chat_show"), [])

    async def test_details_shown_once_per_turn(self):
        kara = self.make_kara()
        await self.speak(kara, TECH_TRACEBACK)
        await self.speak(kara, TECH_TRACEBACK)
        self.assertEqual(len(self.payloads(kara, "chat_show")), 1)

        kara._details_shown = False  # начался новый ход
        await self.speak(kara, TECH_TRACEBACK)
        self.assertEqual(len(self.payloads(kara, "chat_show")), 2)

    async def test_every_turn_starts_with_reset(self):
        kara = self.make_kara()
        kara._details_shown = True
        kara.pending_shot = None
        kara.llm = mock.Mock()
        kara.llm.ask = mock.Mock(return_value="ок")
        kara.note_known_urls = lambda text: None
        # question — реплика пользователя: нужна чистке служебной метки (task-49).
        kara._clean_answer = lambda text, question="": text
        kara._auto_show_answer_links = lambda text: None

        async def fake_ask(*args, **kwargs):
            return "Проверила — обновлений нет"

        kara.ask_llm = fake_ask
        with mock.patch.object(main_mod.audio, "play", lambda *a, **k: None):
            await kara.converse("привет")
        self.assertFalse(kara._details_shown)

    async def test_empty_text_is_not_synthesised(self):
        kara = self.make_kara()
        await self.speak(kara, "")
        self.assertEqual(kara.tts.said, [])
        self.assertEqual(self.payloads(kara, "chat_show"), [])

    async def test_background_report_goes_to_window(self):
        """Отчёт фоновой задачи/субагента: вслух шаблон, в окне — заметка.

        Для уведомлений chat_show не нужен: полный текст уже ушёл заметкой,
        второй показ того же текста был бы дублем (решение лида).
        """
        kara = self.make_kara()
        raw = json.dumps(
            {"task": "backup", "status": "ok", "files": ["a.txt", "b.txt"], "duration": 1.2},
            ensure_ascii=False,
        )
        with mock.patch.object(main_mod.audio, "play", lambda *a, **k: None):
            await kara.notify_user(raw)

        spoken = kara.tts.said[0]
        self.assertTrue(speech.looks_like_template(spoken), spoken)
        self.assertNotIn("backup", spoken)

        notes = self.payloads(kara, "chat_note")
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["text"], raw)
        self.assertEqual(self.payloads(kara, "chat_show"), [], "дубль в окне")

        # Ровно одно сообщение в окне несёт полный текст.
        with_full_text = [
            item
            for item in self.payloads(kara, "chat_note") + self.payloads(kara, "chat_show")
            if item.get("text") == raw
        ]
        self.assertEqual(len(with_full_text), 1)

    async def test_turn_answer_shows_details_in_window(self):
        """Ответ в ходе в окно не пишется, поэтому подробности обязаны уйти chat_show."""
        kara = self.make_kara()
        kara.pending_shot = None
        kara.llm = mock.Mock()
        kara.note_known_urls = lambda text: None
        kara._clean_answer = lambda text, question="": text
        kara._auto_show_answer_links = lambda text: None

        async def fake_ask(*args, **kwargs):
            return TECH_JSON

        kara.ask_llm = fake_ask
        with mock.patch.object(main_mod.audio, "play", lambda *a, **k: None):
            await kara.converse("привет")

        self.assertEqual(kara.tts.said, [speech.TEMPLATE_GENERIC])
        shows = self.payloads(kara, "chat_show")
        self.assertEqual(len(shows), 1)
        self.assertEqual(shows[0]["title"], "Подробности")
        self.assertEqual(shows[0]["text"], TECH_JSON)

    async def test_reminder_multiline_is_one_phrase(self):
        kara = self.make_kara()
        raw = "Купить хлеб\nПозвонить маме\n" + TECH_JSON
        with mock.patch.object(main_mod.audio, "play", lambda *a, **k: None):
            await kara._fire_reminder(0.0, raw)

        spoken = kara.tts.said[0]
        self.assertNotIn("\n", spoken)
        self.assertIn("Купить хлеб", spoken)
        self.assertNotIn('"id"', spoken)
        reminders = self.payloads(kara, "reminder")
        self.assertEqual(reminders[0]["text"], raw)

    async def test_reminder_shows_full_text_only_once(self):
        """Карточка напоминания уже несёт текст — chat_show был бы дублем."""
        kara = self.make_kara()
        raw = '{"task": "напоминание", "items": [1, 2, 3]}'
        with mock.patch.object(main_mod.audio, "play", lambda *a, **k: None):
            await kara._fire_reminder(0.0, raw)

        self.assertTrue(speech.looks_like_template(kara.tts.said[0]))
        self.assertEqual(self.payloads(kara, "chat_show"), [], "дубль в окне")
        with_full_text = [
            item
            for item in self.payloads(kara, "reminder")
            + self.payloads(kara, "chat_show")
            if item.get("text") == raw
        ]
        self.assertEqual(len(with_full_text), 1)

    async def test_long_technical_text_reaches_window_whole(self):
        """~8000 символов технического текста уходят в окно целиком.

        Потолок подробностей (DETAILS_MAX_TEXT) намеренно отдельный от
        SHOW_MAX_TEXT: последний ограничивает ещё и инструмент показа от модели,
        у которого своя защита от простыней.
        """
        kara = self.make_kara()
        raw = '{"data": "' + "a" * 8000 + '"}'
        self.assertGreater(len(raw), 8000)
        self.assertGreaterEqual(main_mod.DETAILS_MAX_TEXT, 20000)
        self.assertLess(len(raw), main_mod.DETAILS_MAX_TEXT)

        await self.speak(kara, raw)

        shows = self.payloads(kara, "chat_show")
        self.assertEqual(len(shows), 1)
        self.assertEqual(len(shows[0]["text"]), len(raw))
        self.assertEqual(shows[0]["text"], raw)
        self.assertNotIn("обрезано", shows[0]["text"])
        self.assertTrue(speech.looks_like_template(kara.tts.said[0]))


class FallbackAnswerTests(KaraTestCase, unittest.TestCase):
    """Запасной ответ не цитирует технический результат инструмента."""

    def llm(self):
        return llm_mod.Llm.__new__(llm_mod.Llm)

    def test_technical_result_becomes_short_phrase(self):
        text = self.llm()._fallback_answer([{"role": "tool", "content": TECH_JSON}])
        self.assertNotIn('"id"', text)
        self.assertNotIn("{", text)
        self.assertTrue(speech.looks_like_template(text), text)

    def test_legacy_technical_line_becomes_short_phrase(self):
        text = self.llm()._fallback_answer(
            [{"role": "tool", "content": "Код возврата: 1 (общая ошибка команды)"}]
        )
        self.assertNotIn("Код возврата", text)
        self.assertNotIn("общая ошибка", text)

    def test_human_result_is_quoted(self):
        text = self.llm()._fallback_answer(
            [{"role": "tool", "content": "Открыла Яндекс: заголовок «Яндекс»"}]
        )
        self.assertTrue(text.startswith("Готово"))
        self.assertIn("Яндекс", text)

    def test_empty_draft(self):
        self.assertEqual(self.llm()._fallback_answer([]), "Готово.")
        self.assertEqual(
            self.llm()._fallback_answer([{"role": "assistant", "content": None}]),
            "Готово.",
        )

    def test_long_human_result_is_truncated(self):
        text = self.llm()._fallback_answer([{"role": "tool", "content": "слово " * 200}])
        self.assertLessEqual(len(text), 300)
        self.assertTrue(text.endswith("…"))

    def test_no_duplicate_check_left_in_llm(self):
        """Логика одна: своей копии проверок в llm.py больше нет."""
        self.assertFalse(hasattr(llm_mod.Llm, "TECH_RESULT_RE"))


class NegativeControlTests(KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Негативная проверка: без фильтра технический текст уходит в синтез."""

    def setUp(self):
        super().setUp()
        self.mp3 = self.tempdir / "fake.mp3"
        self.mp3.write_bytes(b"\xff\xf3" + b"\x00" * 32)

    def make_kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.tts = FakeTts(self.mp3)
        kara.settings = {"tts_volume": 0.0}
        kara.bridge = mock.Mock()
        kara.bridge.send = mock.AsyncMock()
        kara._details_shown = False
        kara._told_about_fallback = True
        kara.sent = []

        async def record(payload):
            kara.sent.append(payload)

        kara._send = record
        return kara

    async def test_without_filter_window_gets_nothing(self):
        """Без фильтра подробности в окно не уходят — гарантия окна держится на нём."""
        raw = TECH_JSON
        kara = self.make_kara()
        with mock.patch.object(speech, "speech_ready", lambda text: (text, "")):
            await self.speak(kara, raw)
        self.assertEqual([p for p in kara.sent if p.get("type") == "chat_show"], [])

        # С фильтром тот же текст в окно попадает.
        kara2 = self.make_kara()
        await self.speak(kara2, raw)
        shows = [p for p in kara2.sent if p.get("type") == "chat_show"]
        self.assertEqual(len(shows), 1)
        self.assertEqual(shows[0]["text"], raw)

    async def speak(self, kara, text):
        with mock.patch.object(main_mod.audio, "play", lambda *a, **k: None):
            await kara.speak(text)

    async def test_without_filter_technical_text_leaks_into_speech(self):
        raw = '{"id": 1, "secret": "технический вывод"}'
        kara = self.make_kara()

        # Фильтр отключён — техвывод уходит в синтез дословно.
        with mock.patch.object(speech, "speech_ready", lambda text: (text, "")):
            await self.speak(kara, raw)
        self.assertEqual(kara.tts.said, [raw], "негативная проверка не сработала")
        self.assertIn('"id"', kara.tts.said[0])
        with self.assertRaises(AssertionError):
            # Ровно то утверждение, которое проверяют основные тесты:
            # без фильтра оно падает — значит тесты не пустые.
            self.assertNotIn('"id"', kara.tts.said[0])

        # Фильтр включён — того же текста в речи нет.
        kara2 = self.make_kara()
        await self.speak(kara2, raw)
        self.assertNotEqual(kara2.tts.said[0], raw)
        self.assertNotIn('"id"', kara2.tts.said[0])
        self.assertTrue(speech.looks_like_template(kara2.tts.said[0]))


class BridgeOutgoingMarkupTests(KaraTestCase, unittest.TestCase):
    """Мост — последний рубеж: разметка не уходит клиенту и здесь.

    Своего шаблона у моста быть не должно: правило одно на проект, в core/speech.
    Прежняя местная копия требовала границы слова после «invoke» и форму
    владельца («<invoke_name=…>») не ловила.
    """

    def test_owner_example_is_cleaned(self):
        from core import bridge

        payload = {"type": "chat_assistant", "text": OWNER_TOOL_MARKUP}
        cleaned = bridge._clean_outgoing(payload)

        self.assertNotEqual(cleaned, payload)
        self.assertFalse(speech.has_tool_markup(cleaned["text"]))
        self.assertTrue(cleaned["text"].strip(), "в окне не должно быть пустоты")
        # Исходный payload не портим: мост отдаёт копию.
        self.assertEqual(payload["text"], OWNER_TOOL_MARKUP)

    def test_tag_variants_are_cleaned(self):
        from core import bridge

        for label, raw in TOOL_MARKUP_VARIANTS.items():
            with self.subTest(case=label):
                payload = {"type": "chat_assistant", "text": raw}
                cleaned = bridge._clean_outgoing(payload)
                self.assertFalse(speech.has_tool_markup(cleaned["text"]), label)

    def test_normal_answer_and_other_types_untouched(self):
        from core import bridge

        payload = {"type": "chat_assistant", "text": "Готово: открыла Яндекс."}
        self.assertIs(bridge._clean_outgoing(payload), payload)
        note = {"type": "chat_note", "text": OWNER_TOOL_MARKUP}
        self.assertIs(bridge._clean_outgoing(note), note)
        self.assertEqual(bridge._clean_outgoing("строка"), "строка")

    def test_bridge_has_no_own_markup_regex(self):
        """Страж: копия правила разметки в мосте не должна появиться снова."""
        import ast
        from pathlib import Path

        from core import bridge

        self.assertFalse(hasattr(bridge, "_TOOL_MARKUP_RE"), "в мосте своя копия шаблона")
        source = Path(bridge.__file__).read_text(encoding="utf-8")
        self.assertNotIn("_TOOL_MARKUP_RE", source)
        self.assertIn("speech", source, "мост должен использовать общий фильтр")

        markup_words = re.compile(r"tool_calls?|invoke|parameter|dsml|antml", re.IGNORECASE)
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = getattr(func, "attr", "") or getattr(func, "id", "")
            if name != "compile" or not node.args:
                continue
            try:
                pattern = ast.literal_eval(node.args[0])
            except (ValueError, SyntaxError):
                continue
            self.assertIsInstance(pattern, str)
            self.assertIsNone(
                markup_words.search(pattern),
                "в bridge.py снова завели свой шаблон разметки: %r" % pattern,
            )


class MarkdownIsNotSpokenTests(KaraTestCase, unittest.TestCase):
    """Разметку вслух не читаем: синтезатор говорит «звёздочка» вместо «**».

    Живая жалоба владельца 18.11.2026: «Кара постоянно произносит звездочка,
    звездочка». Причина — модель пишет **жирный** и *курсив*, а в синтез текст
    уходил как есть. В окне разметка остаётся: её рисует интерфейс.
    """

    def spoken(self, text: str) -> str:
        return speech.speech_ready(text)[0]

    def test_bold_is_not_spoken_as_stars(self):
        self.assertEqual(
            self.spoken("**Ты**: Иван Иванов, 55 лет."),
            "Ты: Иван Иванов, 55 лет.",
        )

    def test_italic_and_bold_together(self):
        self.assertEqual(self.spoken("**Жирный** и *курсив* вместе."), "Жирный и курсив вместе.")

    def test_asterisk_bullets_are_dropped(self):
        self.assertEqual(self.spoken("Список: * молоко, * хлеб"), "Список: молоко, хлеб")

    def test_headings_and_bullets(self):
        self.assertEqual(self.spoken("## Итог\n* первый\n* второй"), "Итог первый второй")

    def test_underscore_bold(self):
        self.assertEqual(self.spoken("__подчёркнутое__ слово"), "подчёркнутое слово")

    def test_underscores_inside_a_word_are_kept(self):
        """my_var_name — это имя, а не разметка: вырезать нельзя."""
        self.assertEqual(
            self.spoken("Имя файла my_var_name не трогать"),
            "Имя файла my_var_name не трогать",
        )

    def test_multiply_is_read_as_words(self):
        self.assertEqual(self.spoken("Цена 5 * 4 рубля"), "Цена 5 умножить на 4 рубля")

    def test_no_asterisk_survives_in_speech(self):
        for text in (
            "**Ты**: факт",
            "Список: * раз, * два",
            "Звёздочка * отдельно",
            "2 * 3 = 6",
            "### Заголовок",
            "`код` и *текст*",
        ):
            with self.subTest(text=text):
                self.assertNotIn("*", self.spoken(text))

    def test_plain_text_is_untouched(self):
        for text in (
            "Обычный текст без разметки.",
            "Цена 320 рублей, в наличии 3 упаковки.",
            "Ты: Олег. Кошки: Барсик, Пушинка и Мурка.",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.spoken(text), text)

    def test_link_keeps_text_and_drops_brackets(self):
        spoken = self.spoken("Ссылка [Яндекс](https://ya.ru) тут.")
        self.assertNotIn("[", spoken)
        self.assertNotIn("]", spoken)
        self.assertIn("Яндекс", spoken)


if __name__ == "__main__":
    unittest.main()
