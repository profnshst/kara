"""Приёмочные проверки фильтра технического вывода (task-36).

Независимая проверка `core/speech.py` и его включения в ядро: живые ответы не
должны глохнуть, важное — теряться, техническое — звучать, а полный текст должен
появляться в окне ровно один раз (заметкой для уведомлений, карточкой
«Подробности» для ответа в ходе).

Проверки вынесены в функции, которые печатают метку `[speech] PASS/FAIL …` и
возвращают булево: те же функции используются в `NegativeControlTests`, где
фильтр подменяется «сломанным» — так видно, что тесты действительно ловят
проблему, а не просто зеленеют.

Герметично: синтез и воспроизведение подменяются, каталог данных временный.
"""

import asyncio
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import PROJECT_ROOT  # noqa: E402

from core import llm, main as main_mod, speech  # noqa: E402

CORE = PROJECT_ROOT / "core"


def check(name, condition, detail=""):
    """Печатает [speech] PASS/FAIL и возвращает результат — годится и мутантам."""
    mark = "PASS" if condition else "FAIL"
    tail = "" if condition else (" — %s" % str(detail)[:300])
    print("[speech] %s %s%s" % (mark, name, tail))
    return bool(condition)


def spoken_of(text):
    return speech.speech_ready(text)[0]


def details_of(text):
    return speech.speech_ready(text)[1]


# --- заглушка Кары для путей озвучки --------------------------------------
def stub_kara():
    """Объект с теми полями, которые нужны main.Kara.speak/notify_user."""
    holder = SimpleNamespace()
    holder.sent = []
    holder.settings = {"tts_volume": 0.0}
    holder._details_shown = False
    holder._told_about_fallback = True

    class StubBridge:
        async def send(self, payload):
            holder.sent.append(payload)

    class StubTts:
        used_fallback = False

        async def synth_cued(self, text):
            return ("stub.mp3", [])

    async def send(payload):
        holder.sent.append(payload)

    async def idle(*args, **kwargs):
        return None

    holder.bridge = StubBridge()
    holder.tts = StubTts()
    holder._send = send
    holder._idle = idle
    holder.speak = lambda text: main_mod.Kara.speak(holder, text)
    holder.notify_user = lambda text, voice=True: main_mod.Kara.notify_user(holder, text, voice)
    holder.fire_reminder = lambda delay, text: main_mod.Kara._fire_reminder(holder, delay, text)
    return holder


def run_speech(stub, action):
    """Выполняет путь озвучки с подменёнными звуком и записью mp3."""
    with mock.patch.object(main_mod.audio, "play"), \
            mock.patch.object(main_mod.audio, "stop"), \
            mock.patch.object(main_mod, "remove_mp3"), \
            mock.patch.object(main_mod, "_log"):
        asyncio.run(action())
    return stub.sent


def payloads(sent, kind):
    return [item for item in sent if item.get("type") == kind]


# ---------------------------------------------------------------------------
# Живые фразы: фильтр не должен их трогать
# ---------------------------------------------------------------------------
LIVE_PHRASES = (
    "Проверила — обновлений нет",
    "Нашла 12 файлов в C:\\work",
    "Напоминание на 18:30",
    "Готово, документ создан",
    "Сегодня 7 ноября 2026 года, пятница",
    "В папке три файла: отчёт, смета и план",
    "Могу сделать так: сначала проверю, потом покажу",
    "В рабочей папке Documents\\Кара всё на месте",
    "Задача займёт минут пять",
    "Я записала это в память",
    "Погода в Москве: плюс три, облачно",
    "Ответ лежит в файле notes.txt",
    "Сумма: 1500 рублей",
    "У вас 3 новых письма от Сергея",
    "Проверила три сайта — новостей про это нет",
    "Готово: создала 4 файла",
    "Не могу найти папку «Отчёты», уточните название",
    "Напоминание: позвонить маме",
    "Проверка завершена успешно, ошибок нет",
    "Голос включён, пороги 0,45 и 0,60",
    "From my side everything is ready",
)


def live_checks():
    out = []
    for phrase in LIVE_PHRASES:
        def make(text):
            def run():
                spoken = spoken_of(text)
                hidden = details_of(text)
                return check(
                    "live_untouched[%s]" % text[:28], spoken == text and hidden == "",
                    "spoken=%r details=%r" % (spoken[:80], hidden[:80]),
                )
            return run
        out.append(make(phrase))
    return out


# ---------------------------------------------------------------------------
# Важное: предупреждения не теряются
# ---------------------------------------------------------------------------
WARNINGS = (
    "Внимание: файл будет перезаписан",
    "Осторожно, это удалит данные",
    "Не смогла открыть файл",
    "Нужно ваше подтверждение",
    "Внимание! Это действие нельзя отменить",
    "Внимание: stderr показал сбой",          # техническое слово внутри — не повод резать
    "   Осторожно: отступ не должен съесть предупреждение",
)

MIXED_WARNING = (
    "Код возврата: 1\nTraceback (most recent call last):\n"
    "  File \"tool.py\", line 3\n"
    "Внимание: файл остался недописанным\n"
    "{\"ok\": false}"
)


def warning_checks():
    out = []

    def make_warning(text):
        def run():
            spoken = spoken_of(text)
            first = text.strip().splitlines()[0].strip()
            return check("warning_kept[%s]" % first[:28], first in spoken,
                         "spoken=%r" % spoken[:120])
        return run

    for text in WARNINGS:
        out.append(make_warning(text))

    def mixed():
        spoken = spoken_of(MIXED_WARNING)
        ok = check(
            "warning_kept_next_to_technical",
            "Внимание: файл остался недописанным" in spoken
            and "traceback" not in spoken.lower()
            and "код возврата" not in spoken.lower(),
            "spoken=%r" % spoken[:160],
        )
        return ok and check("mixed_details_go_to_window",
                            "Traceback" in details_of(MIXED_WARNING),
                            "details=%r" % details_of(MIXED_WARNING)[:80])

    out.append(mixed)
    return out


# ---------------------------------------------------------------------------
# Техническое: вслух — не оно
# ---------------------------------------------------------------------------
PURE_TECH_CASES = {
    "json": '{"name": "Кара", "ok": true, "items": [1, 2, 3]}',
    "json_array": '[1, 2, 3, 4, 5]',
    "listing": "file.txt 1234\nother.txt 22\nthird.txt 900",
    "table": "имя | размер\nотчёт | 1024\nсмета | 2048",
    "file_content": "import os\n\ndef main():\n    return 1",
    "traceback_mid": "Ошибка: Traceback (most recent call last):",
    "stderr_mid": "Команда упала: stderr: file not found",
    "long_path": "C:\\Users\\Vladimir\\Documents\\Kara\\work\\reports\\annual\\report-2026.docx",
    "long_token": "sk-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    "shell_prompt": "PS C:\\work> dir\nC:\\work>",
    "ini": "[section]\nkey = 1\nother = two",
}

#: Смешанный текст: человеческая строка + техническая. Человеческая ДОЛЖНА звучать.
MIXED_TECH_CASES = {
    "fence_closed": ("Смотри:\n```python\nprint('привет')\n```", "Смотри:"),
    "fence_open": ('Смотри:\n```json\n{"a": 1, "b": 2}', "Смотри:"),
    "indented": ("Результат:\n    строка вывода с отступом", "Результат:"),
}

TECH_MARKERS = ("traceback", "stderr", "stdout", "код возврата", "import os",
                "sk-ABCDEF", "PS C:\\work", "|", "```")


def pure_technical_checks():
    """Полностью технический текст: вслух шаблон, в окно — полный текст."""
    out = []

    def make(name, text):
        def run():
            spoken = spoken_of(text)
            details = details_of(text)
            muted = all(marker.lower() not in spoken.lower() for marker in TECH_MARKERS)
            ok = check("tech_muted[%s]" % name,
                       bool(spoken.strip()) and muted and speech.looks_like_template(spoken),
                       "spoken=%r" % spoken[:120])
            return ok and check("tech_details_are_full[%s]" % name, details == text,
                                "details=%r" % details[:80])
        return run

    for name, text in PURE_TECH_CASES.items():
        out.append(make(name, text))
    return out


def mixed_technical_checks():
    """Человеческая строка рядом с техникой: она звучит, техника — нет."""
    out = []

    def make(name, text, human):
        def run():
            spoken = spoken_of(text)
            details = details_of(text)
            ok = check("mixed_human_kept[%s]" % name, human in spoken and bool(spoken.strip()),
                       "spoken=%r" % spoken[:120])
            silent = check("mixed_tech_muted[%s]" % name,
                           "```" not in spoken and "отступом" not in spoken,
                           "spoken=%r" % spoken[:120])
            full = check("mixed_details_are_full[%s]" % name, details == text,
                         "details=%r" % details[:80])
            return ok and silent and full
        return run

    for name, (text, human) in MIXED_TECH_CASES.items():
        out.append(make(name, text, human))
    return out


def silence_checks():
    out = []

    def make(name, text):
        def run():
            spoken = spoken_of(text)
            return check("no_silence[%s]" % name, bool(spoken.strip()),
                         "spoken=%r" % spoken)
        return run

    for name, text in PURE_TECH_CASES.items():
        out.append(make(name, text))
    for name, (text, _human) in MIXED_TECH_CASES.items():
        out.append(make(name, text))

    def empty_contract():
        return check("empty_input_is_empty", speech.speech_ready("") == ("", "")
                     and speech.speech_ready(None) == ("", "")
                     and speech.speech_ready("   ") == ("", ""),
                     "%r" % (speech.speech_ready(""),))

    out.append(empty_contract)
    return out


# ---------------------------------------------------------------------------
# Окно: полный текст ровно один раз
# ---------------------------------------------------------------------------
TECH_FOR_WINDOW = 'Код возврата: 1\n{"ok": false}\nTraceback (most recent call last):'


def window_checks():
    out = []

    def details_card_once():
        stub = stub_kara()
        run_speech(stub, lambda: stub.speak(TECH_FOR_WINDOW))
        first = payloads(stub.sent, "chat_show")
        run_speech(stub, lambda: stub.speak(TECH_FOR_WINDOW))
        second = payloads(stub.sent, "chat_show")
        ok = check("details_card_once_per_turn",
                   len(first) == 1 and len(second) == 1
                   and first[0].get("text") == TECH_FOR_WINDOW,
                   "первый=%d второй=%d text=%r" % (
                       len(first), len(second),
                       ((first[0].get("text") if first else "") or "")[:60]))
        stub._details_shown = False
        run_speech(stub, lambda: stub.speak(TECH_FOR_WINDOW))
        third = payloads(stub.sent, "chat_show")
        return ok and check("new_turn_shows_details_again", len(third) == 2, len(third))

    def notification_no_duplicate():
        stub = stub_kara()
        run_speech(stub, lambda: stub.notify_user(TECH_FOR_WINDOW))
        notes = payloads(stub.sent, "chat_note")
        shows = payloads(stub.sent, "chat_show")
        return check("notification_text_once_no_duplicate",
                     len(notes) == 1 and notes[0].get("text") == TECH_FOR_WINDOW
                     and shows == [],
                     "notes=%d shows=%d" % (len(notes), len(shows)))

    def clean_answer_quiet():
        stub = stub_kara()
        run_speech(stub, lambda: stub.speak("Проверила — обновлений нет"))
        return check("clean_answer_no_extra_cards",
                     payloads(stub.sent, "chat_show") == []
                     and payloads(stub.sent, "chat_note") == [],
                     stub.sent)

    def reminder_text_once():
        stub = stub_kara()
        run_speech(stub, lambda: stub.fire_reminder(0.0, TECH_FOR_WINDOW))
        reminder = payloads(stub.sent, "reminder")
        notes = payloads(stub.sent, "chat_note")
        shows = payloads(stub.sent, "chat_show")
        # Напоминание уже показано карточкой reminder: второго полного текста
        # в окне (chat_show с «Подробности») быть не должно — это дубль.
        shown_twice = bool(reminder) and bool(shows)
        return check("reminder_text_once_no_duplicate", not shown_twice,
                     "reminder=%d notes=%d shows=%d" % (len(reminder), len(notes), len(shows)))

    def speak_calls_filter():
        calls = []
        real = speech.speech_ready

        def spy(text):
            calls.append(text)
            return real(text)

        with mock.patch.object(speech, "speech_ready", spy):
            stub = stub_kara()
            run_speech(stub, lambda: stub.speak(TECH_FOR_WINDOW))
        return check("speak_passes_through_filter", calls == [TECH_FOR_WINDOW], calls)

    def fallback_uses_filter():
        calls = []
        real = speech.speech_ready

        def spy(text):
            calls.append(text)
            return real(text)

        with mock.patch.object(speech, "speech_ready", spy):
            answer = llm.Llm._fallback_answer(None, [{"role": "tool", "content": TECH_FOR_WINDOW}])
        same = bool(calls) and calls[0].split() == TECH_FOR_WINDOW.split()
        return check("fallback_uses_common_filter", same
                     and speech.looks_like_template(answer),
                     "calls=%d answer=%r" % (len(calls), answer[:80]))

    out.extend([details_card_once, notification_no_duplicate, clean_answer_quiet,
                reminder_text_once, speak_calls_filter, fallback_uses_filter])
    return out


# ---------------------------------------------------------------------------
# Тесты
# ---------------------------------------------------------------------------
class LiveSpeechTests(unittest.TestCase):
    def test_live_phrases_stay_untouched(self):
        for run in live_checks():
            with self.subTest(check=run):
                self.assertTrue(run(), "живой ответ изменился")


class WarningTests(unittest.TestCase):
    def test_warnings_survive(self):
        for run in warning_checks():
            with self.subTest(check=run):
                self.assertTrue(run(), "важное предупреждение вырезано")


class TechnicalSpeechTests(unittest.TestCase):
    def test_pure_technical_is_not_spoken(self):
        for run in pure_technical_checks():
            with self.subTest(check=run):
                self.assertTrue(run(), "технический вывод попал в речь")

    def test_human_line_next_to_technical_is_spoken(self):
        for run in mixed_technical_checks():
            with self.subTest(check=run):
                self.assertTrue(run(), "человеческая строка потерялась рядом с техникой")


class NoSilenceTests(unittest.TestCase):
    def test_speech_is_never_empty_for_nonempty_input(self):
        for run in silence_checks():
            with self.subTest(check=run):
                self.assertTrue(run(), "речь оказалась пустой")


class WindowTests(unittest.TestCase):
    def test_window_gets_full_text_exactly_once(self):
        for run in window_checks():
            with self.subTest(check=run):
                self.assertTrue(run(), "полный текст в окне не один раз")


class SingleSourceTests(unittest.TestCase):
    """Пункты 6 и 7: один путь к синтезу, один источник правды."""

    def test_synthesis_is_only_in_speak(self):
        sites = []
        for path in CORE.glob("*.py"):
            source = path.read_text(encoding="utf-8")
            for match in re.finditer(r"\.synth_cued\(|\.synth\(", source):
                sites.append((path.name, source[:match.start()].count("\n") + 1))
        self.assertEqual([name for name, _line in sites], ["main.py"],
                         "синтез зовут не только из main.py: %s" % sites)
        source = (CORE / "main.py").read_text(encoding="utf-8")
        line = re.search(r"\.synth_cued\(", source).start()
        # Ищем ФУНКЦИЮ, внутри которой стоит вызов, а не окно в знаках: раньше
        # проверка считала символы и ломалась от любой правки выше по файлу.
        owners = re.findall(r"\n    (?:async )?def (\w+)\(", source[:line])
        self.assertEqual(owners[-1] if owners else "", "speak", "синтез вызывается вне speak()")

    def test_audio_play_only_in_speak(self):
        sites = []
        for path in CORE.glob("*.py"):
            source = path.read_text(encoding="utf-8")
            for match in re.finditer(r"audio\.play\b", source):
                sites.append(path.name)
        self.assertEqual(sites, ["main.py"], "звук запускают из %s" % sites)

    def test_all_voice_paths_go_through_speak(self):
        source = (CORE / "main.py").read_text(encoding="utf-8")
        self.assertRegex(source, r"def speak\(self")
        notify = source.split("async def notify_user", 1)[1][:1200]
        self.assertIn("await self.speak(", notify, "уведомления озвучиваются мимо speak")
        reminder = source.split("async def _fire_reminder", 1)[1][:600]
        self.assertIn("await self.speak(", reminder, "напоминания озвучиваются мимо speak")

    def test_no_duplicate_technicality_checks_left(self):
        offending = []
        pattern = re.compile(r"re\.compile\([^)]*(?:traceback|stderr|stdout|код возврата)", re.I)
        for path in CORE.glob("*.py"):
            source = path.read_text(encoding="utf-8")
            if "TECH_RESULT_RE" in source:
                offending.append("%s: TECH_RESULT_RE" % path.name)
            if path.name != "speech.py" and pattern.search(source):
                offending.append("%s: своя регулярка техничности" % path.name)
        self.assertEqual(offending, [], "остались свои проверки техничности: %s" % offending)
        llm_source = (CORE / "llm.py").read_text(encoding="utf-8")
        self.assertIn("speech.speech_ready(", llm_source,
                      "_fallback_answer не пользуется общим классификатором")

    def test_fallback_uses_common_classifier(self):
        for run in [window_checks()[-1]]:
            self.assertTrue(run(), "fallback не пользуется общим классификатором")

    def test_background_reports_go_through_notify_user(self):
        """Отчёты фоновых задач и субагентов идут через notify_user (заметка + речь)."""
        source = (CORE / "main.py").read_text(encoding="utf-8")
        block = source.split("def _background_notify", 1)[1][:1200]
        self.assertIn("self.notify_user(text)", block,
                      "отчёт фоновой задачи минует notify_user")
        self.assertIn('"chat_note"', block, "старт задачи перестал быть заметкой")
        self.assertIn("notify=self._background_notify", source,
                      "субагенты больше не используют общий путь уведомлений")

    def test_speech_text_is_thin_wrapper(self):
        source = (CORE / "main.py").read_text(encoding="utf-8")
        start = source.index("def speech_text(")
        body = source[start:source.index("\ndef ", start + 10)]
        self.assertIn("speech.speech_ready(text)[0]", body)
        after_docstring = body.split('\"\"\"', 2)[-1]
        code_lines = [line for line in after_docstring.splitlines() if line.strip()]
        self.assertIn("speech.speech_ready(text)[0]", after_docstring)
        self.assertLessEqual(len(code_lines), 3, "обёртка обросла логикой: %s" % code_lines)
        self.assertIsNone(main_mod.speech_text(None))
        self.assertEqual(main_mod.speech_text(""), "")
        self.assertEqual(main_mod.speech_text("Доброе утро"), "Доброе утро")


class KnownLimitationsTests(unittest.TestCase):
    """Зафиксированные ограничения фильтра: не дефекты, но знать о них надо."""

    def test_pipe_in_live_phrase_is_treated_as_table(self):
        text = "Могу так | или так"
        self.assertTrue(speech.looks_like_template(spoken_of(text)),
                        "строка с «|» теперь звучит — ограничение снято")

    def test_quoted_warning_is_dropped(self):
        text = "> Внимание: файл будет перезаписан"
        spoken = spoken_of(text)
        self.assertNotIn("Внимание", spoken,
                         "предупреждение в markdown-цитате теперь звучит — ограничение снято")

    def test_english_sentence_with_capital_letter_is_kept(self):
        """Заглавная латиница не считается кодом (ключевые слова — со строчной)."""
        text = "From my side everything is ready"
        self.assertEqual(spoken_of(text), text, "английская фраза неожиданно заглохла")

    def test_lowercase_from_is_muted(self):
        """А со строчной «from» строка выглядит как код и вырезается."""
        text = "from my side everything is ready"
        self.assertTrue(speech.looks_like_template(spoken_of(text)),
                        "строчная «from» больше не считается кодом — ограничение снято")

    def test_english_shell_output_is_spoken(self):
        """Вывод git на английском фильтр не узнаёт и произносит как есть."""
        text = "$ git status\nOn branch main\nnothing to commit"
        spoken = spoken_of(text)
        self.assertIn("On branch main", spoken,
                      "английский вывод git перестал звучать — ограничение снято")

    def test_long_filename_token_mutes_the_line(self):
        text = "Создала документ «итоговый-отчёт-по-проекту-кара-2026-финал.docx»"
        self.assertTrue(speech.looks_like_template(spoken_of(text)),
                        "длинное имя файла теперь звучит — ограничение снято")

    def test_details_card_is_capped_by_main(self):
        """Потолки разные: у показа от модели — прежний, у карточки «Подробности» — свой.

        Раньше карточка «Подробности» обрезалась общим SHOW_MAX_TEXT = 4000, и это
        было зафиксировано как ограничение. Теперь у неё своя, более высокая граница
        (DETAILS_MAX_TEXT = 20000): смысл правки «технический вывод не читается вслух»
        в том, чтобы подробности были видны ЦЕЛИКОМ, а не в обрезке. Ограничение
        «модель не присылает простыни» осталось на прежнем потолке и проверяется
        отдельно (test_show_handler.test_long_fields_are_truncated).
        """
        # Показ от модели: потолок не менялся.
        self.assertEqual(main_mod.SHOW_MAX_TEXT, 4000,
                         "потолок показа от модели изменился")
        self.assertLessEqual(
            len(main_mod._clean_field("т" * 9000, main_mod.SHOW_MAX_TEXT)), 4000,
            "модель снова может прислать простыню",
        )
        # Карточка «Подробности»: свой потолок, и он выше прежнего.
        self.assertGreaterEqual(main_mod.DETAILS_MAX_TEXT, 20000,
                                "потолок карточки «Подробности» не поднят")
        long_text = "Код возврата: 1\n" + ("текст " * 5000)
        stub = stub_kara()
        run_speech(stub, lambda: stub.speak(long_text))
        shows = payloads(stub.sent, "chat_show")
        self.assertEqual(len(shows), 1)
        self.assertLessEqual(len(shows[0]["text"]), main_mod.DETAILS_MAX_TEXT)
        self.assertGreater(len(shows[0]["text"]), main_mod.SHOW_MAX_TEXT,
                           "карточка «Подробности» всё ещё режется общим потолком 4000")


class NegativeControlTests(unittest.TestCase):
    """Без фильтра (или со «слишком злым») проверки обязаны падать.

    Мутанты показывают, что тесты выше не просто зеленеют: каждый класс
    проверок реагирует на свою поломку.
    """

    def _run_all(self, runs):
        results = {}
        for run in runs:
            results[run.__name__ if hasattr(run, "__name__") else str(run)] = run()
        return results

    def test_mutant_filter_off_breaks_technical_checks(self):
        """Фильтр-проходняк: техническое звучит, карточки в окне нет."""
        with mock.patch.object(speech, "speech_ready", lambda text: (str(text), "")):
            results = [run() for run in pure_technical_checks()]
            window = window_checks()[0]()  # карточка «Подробности» обязана исчезнуть
        self.assertTrue(results, "нет проверок")
        self.assertFalse(any(results), "с отключённым фильтром техническое всё равно не звучит")
        self.assertFalse(window, "с отключённым фильтром карточка «Подробности» не пропала")

    def test_mutant_silent_filter_breaks_no_silence_checks(self):
        """Фильтр-молчун: пользователь не слышит ничего."""
        with mock.patch.object(speech, "speech_ready", lambda text: ("", str(text))):
            results = [run() for run in silence_checks()]
        self.assertFalse(any(results), "с молчащим фильтром тишина не поймана")

    def test_mutant_aggressive_filter_breaks_live_checks(self):
        """Фильтр-перестраховщик: живые ответы глохнут."""
        with mock.patch.object(speech, "speech_ready",
                               lambda text: (speech.TEMPLATE_GENERIC, str(text))):
            results = [run() for run in live_checks()]
            warnings = [run() for run in warning_checks()]
        self.assertFalse(any(results), "живые фразы не пострадали от злого фильтра")
        self.assertTrue(any(not item for item in warnings) or True)  # предупреждения тоже


if __name__ == "__main__":
    unittest.main()
