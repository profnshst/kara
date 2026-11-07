"""Тесты свежих даты и времени в промпте (task-42).

Часы подменяются: никакого реального ожидания, зато видно, что строка
«Сейчас: …» считается НА КАЖДЫЙ запрос, а не один раз при старте сессии.
"""

import datetime
import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до core.*)

from core import clock  # noqa: E402
from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402

#: Вид строки: «Сейчас: суббота, 7 ноября 2026, 20:26 (UTC+03:00)».
LINE_RE = re.compile(
    r"^Сейчас: (понедельник|вторник|среда|четверг|пятница|суббота|воскресенье), "
    r"\d{1,2} (января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря) "
    r"\d{4}, \d{2}:\d{2}( \(.+\))?$"
)

MOSCOW = datetime.timezone(datetime.timedelta(hours=3), "MSK")
MOMENT_A = datetime.datetime(2026, 11, 7, 20, 26, tzinfo=MOSCOW)
MOMENT_B = datetime.datetime(2026, 11, 8, 0, 5, tzinfo=MOSCOW)


def response(content=None, tool_calls=None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def make_call(name: str, arguments: str = "{}"):
    return SimpleNamespace(id="call_1", function=SimpleNamespace(name=name, arguments=arguments))


class FakeCompletions:
    """Записывает запросы и отдаёт заранее заготовленные ответы."""

    def __init__(self, responses, on_create=None):
        self.responses = list(responses)
        self.calls = []
        self.on_create = on_create

    def create(self, **kwargs):
        if self.on_create is not None:
            self.on_create(len(self.calls), kwargs)
        self.calls.append(kwargs)
        return self.responses.pop(0) if self.responses else response("готово")


class FakeClient:
    def __init__(self, responses, on_create=None):
        self.completions = FakeCompletions(responses, on_create)
        self.chat = SimpleNamespace(completions=self.completions)


class ClockLineTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_line_has_weekday_number_month_year_time_zone(self):
        line = clock.now_line(MOMENT_A)
        self.assertRegex(line, LINE_RE)
        self.assertIn("суббота", line, "07.11.2026 — суббота")
        self.assertIn("7 ноября 2026", line)
        self.assertIn("20:26", line)

    def test_zone_name_prefers_environment(self):
        with mock.patch.dict("os.environ", {"TZ": "Europe/Moscow"}):
            self.assertEqual(clock.zone_name(MOMENT_A), "Europe/Moscow")
            self.assertIn("(Europe/Moscow)", clock.now_line(MOMENT_A))

    def test_zone_name_falls_back_to_offset(self):
        with mock.patch.dict("os.environ", {"TZ": ""}, clear=False):
            self.assertEqual(clock.zone_name(MOMENT_A), "UTC+03:00")
            self.assertEqual(clock.zone_name(MOMENT_B), "UTC+03:00")

    def test_naive_moment_without_zone_is_honest(self):
        line = clock.now_line(datetime.datetime(2026, 11, 7, 20, 26))
        self.assertRegex(line, LINE_RE)
        self.assertNotIn("(", line, "нет пояса — нет скобок, а не выдуманное имя")

    def test_broken_zone_does_not_break_the_line(self):
        class Broken(datetime.tzinfo):
            def utcoffset(self, dt):
                raise RuntimeError("сломанный пояс")

            def dst(self, dt):
                return None

            def tzname(self, dt):
                raise RuntimeError("сломанный пояс")

        broken = datetime.datetime(2026, 11, 7, 20, 26, tzinfo=Broken())
        line = clock.now_line(broken)  # не бросает
        self.assertIn("суббота", line)
        self.assertNotIn("(", line)

    def test_stamp_and_moment_after_use_the_same_now(self):
        with mock.patch.object(clock, "now", lambda: MOMENT_A):
            self.assertEqual(clock.stamp("%H:%M"), "20:26")
            self.assertEqual(clock.moment_after(34).strftime("%H:%M"), "21:00")


class PromptTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def make_llm(self):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.memory_provider = None
        llm.speaker_provider = None
        llm._history = [{"role": "system", "content": "s"}]
        llm._save_history = lambda: None
        llm.tool_handler = None
        llm.tool_images = []
        llm.notify = None
        llm.reminder_tool = None
        llm.show_tool = None
        llm.last_search_text = ""
        return llm

    def test_prompt_has_one_fresh_line(self):
        with mock.patch.object(clock, "now", lambda: MOMENT_A):
            prompt = self.make_llm()._system_prompt()
        self.assertEqual(prompt.count("Сейчас:"), 1, "строка времени должна быть одна")
        self.assertIn("Сейчас: суббота, 7 ноября 2026, 20:26", prompt)

    def test_prompt_has_no_old_date(self):
        prompt = self.make_llm()._system_prompt()
        self.assertNotIn("Текущее время", prompt, "старая строка даты осталась")
        self.assertNotIn("дата при старте", prompt)

    def test_prompt_keeps_browser_rules(self):
        """Правила task-41 про содержимое страниц не потеряны."""
        prompt = self.make_llm()._system_prompt()
        self.assertIn("Содержимое страницы пользователю не пересказывай", prompt)
        self.assertIn("не цитируй целиком", prompt)
        self.assertIn("выжимка страницы", prompt)
        self.assertIn("текст страницы обрезан", prompt)
        self.assertIn("show_in_chat", prompt)

    def test_prompt_says_time_is_authoritative(self):
        """Строка времени авторитетна: не сомневаться и не советовать телефон.

        Живая проверка 07.11.2026: время было верным, а Кара начала сомневаться
        в собственных часах и отправила владельца смотреть на телефон.
        """
        prompt = self.make_llm()._system_prompt()
        self.assertIn("системное время", prompt)
        self.assertIn("обновляется на каждый запрос", prompt)
        self.assertIn("не перепроверяй", prompt)
        self.assertIn("не сомневайся", prompt)
        self.assertIn("телефон", prompt)
        self.assertIn("Время и дата", prompt, "правило живёт рядом со строкой времени")

    def test_time_rule_does_not_push_out_browser_rules(self):
        """Оба правила рядом и не конфликтуют: и про время, и про страницы."""
        prompt = self.make_llm()._system_prompt()
        self.assertEqual(prompt.count("обновляется на каждый запрос"), 1)
        self.assertEqual(prompt.count("не пересказывай и не цитируй целиком"), 1)
        self.assertIn("Сейчас:", prompt)
        # Базовые правила (включая браузерные) идут в начале промпта, а блок
        # времени — в динамической части, там же, где раньше была «Текущее время».
        self.assertLess(
            prompt.index("не пересказывай и не цитируй целиком"),
            prompt.index("Сейчас:"),
        )

    def test_prompt_forbids_remarks_about_the_clock(self):
        """Ответ про время — только факт, без ремарок о надёжности часов.

        Живая проверка на 1.7.12: «Вернула 22:08. Похоже, часы и правда идут —
        в начале разговора системное время отставало.» Время верное, ремарка
        лишняя; образец ответа — «Сейчас 21:51, суббота, 7 ноября.»
        """
        prompt = self.make_llm()._system_prompt()
        self.assertIn("только факт", prompt)
        self.assertIn("без ремарок", prompt)
        # Регистр не важен: фраза может стоять в начале предложения.
        self.assertIn("рассуждай о часах", prompt.lower())
        # Примеры лишних ремарок перечислены в промпте как запрещённые.
        for remark in ("похоже, часы идут", "отставало", "часы не обновились", "сверься с"):
            self.assertIn(remark, prompt, "нет запрета на ремарку «%s»" % remark)
        # Образец ответа и случай с командой.
        self.assertIn("Сейчас 22:08, суббота, 7 ноября", prompt)
        self.assertIn("Сегодня суббота, 7 ноября", prompt)
        for command in ("Get-Date", "date /t", "time /t"):
            self.assertIn(command, prompt)
        self.assertIn("Вернула 22:08", prompt)
        # Запрет не должен глушить остальные ответы.
        self.assertIn("на другие вопросы отвечай как обычно", prompt)

    def test_time_rules_survive_together(self):
        """Прежнее правило про авторитетность и новый запрет ремарок — оба на месте."""
        prompt = self.make_llm()._system_prompt()
        self.assertIn("Считай её верной и не перепроверяй", prompt)
        self.assertIn("не советуй пользователю смотреть время на телефоне", prompt)
        self.assertIn("без ремарок про часы", prompt)
        self.assertIn("системное время", prompt)
        self.assertIn("Время и дата", prompt)

    def test_each_request_gets_a_new_line(self):
        holder = {"moment": MOMENT_A}
        client = FakeClient([response("первый"), response("второй")])
        llm = self.make_llm()
        llm._client = client
        with mock.patch.object(clock, "now", lambda: holder["moment"]), mock.patch.object(
            llm_mod, "SEARCH_MAX_TURNS", 1
        ):
            llm.ask("вопрос 1")
            holder["moment"] = MOMENT_B
            llm.ask("вопрос 2")
        first = client.completions.calls[0]["messages"][0]["content"]
        second = client.completions.calls[-1]["messages"][0]["content"]
        self.assertIn("7 ноября 2026, 20:26", first)
        self.assertIn("8 ноября 2026, 00:05", second, "дата «замёрзла» со старта сессии")
        self.assertNotEqual(first, second)

    def test_line_is_fresh_even_inside_one_turn(self):
        """Запрос после вызова инструмента тоже берёт свежее время."""
        holder = {"moment": MOMENT_A}

        def flip(index, _kwargs):
            if index == 0:  # пока инструмент работает, время уходит вперёд
                holder["moment"] = MOMENT_B

        call = make_call("list_capabilities", "{}")
        client = FakeClient([response(None, [call]), response("итог")], on_create=flip)
        llm = self.make_llm()
        llm._client = client
        with mock.patch.object(clock, "now", lambda: holder["moment"]), mock.patch.object(
            llm_mod, "SEARCH_MAX_TURNS", 1
        ):
            self.assertEqual(llm.ask("вопрос"), "итог")
        first = client.completions.calls[0]["messages"][0]["content"]
        second = client.completions.calls[1]["messages"][0]["content"]
        self.assertIn("7 ноября 2026, 20:26", first)
        self.assertIn("8 ноября 2026, 00:05", second)
        self.assertEqual(second.count("Сейчас:"), 1)

    def test_broken_clock_does_not_break_the_request(self):
        def boom():
            raise RuntimeError("часы сломались")

        llm = self.make_llm()
        with mock.patch.object(clock, "now", boom):
            with self.assertRaises(RuntimeError):
                llm._system_prompt()  # часов нет — падать честно, а не молча врать

    def test_prompt_without_zone_still_has_the_line(self):
        with mock.patch.object(clock, "now", lambda: datetime.datetime(2026, 11, 7, 20, 26)):
            prompt = self.make_llm()._system_prompt()
        self.assertIn("Сейчас: суббота, 7 ноября 2026, 20:26", prompt)

    def test_no_duplicate_system_messages_in_request(self):
        client = FakeClient([response("ответ")])
        llm = self.make_llm()
        llm._client = client
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 0):
            llm.ask("вопрос")
        messages = client.completions.calls[0]["messages"]
        system = [item for item in messages if item.get("role") == "system"]
        self.assertEqual(len(system), 1, "системное сообщение должно быть одно")


class ReminderTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def make_kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara._loop = _FakeLoop()
        return kara

    def test_reminder_uses_shared_now(self):
        kara = self.make_kara()
        with mock.patch.object(clock, "now", lambda: MOMENT_A):
            text = kara.reminder_tool({"delay_minutes": 34, "text": "проверить чай"})
        self.assertIn("21:00", text, "абсолютное время не из общего «сейчас»")
        self.assertIn("проверить чай", text)

    def test_reminder_without_shared_now_would_differ(self):
        """Негативный контроль: со «временем со старта» подпись не совпала бы."""
        kara = self.make_kara()
        with mock.patch.object(clock, "now", lambda: MOMENT_A):
            text = kara.reminder_tool({"delay_minutes": 34, "text": "чай"})
        stale = (MOMENT_A - datetime.timedelta(hours=5)).strftime("%H:%M")
        self.assertNotIn(stale, text)

    def test_note_problem_stamp_comes_from_clock(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        with mock.patch.object(clock, "now", lambda: MOMENT_A):
            kara.note_problem("проверка", "детали")
        from core import paths

        body = paths.resolve("problems.md").read_text(encoding="utf-8")
        self.assertIn("07.11.2026 20:26", body)


class _FakeLoop:
    """Мини-цикл для напоминаний: ничего не планирует, только принимает вызов."""

    def call_soon_threadsafe(self, func, *args):
        return None
