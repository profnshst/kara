"""Тесты метки даты и времени у реплик пользователя (task-47).

Метка живёт ТОЛЬКО во внутреннем контексте модели: в истории она отдельным
полем `ts`, в запрос подставляется на лету форматом «(07.11.2026 22:41) текст»,
а в окно и в озвучку уходит чистый текст.
"""

import asyncio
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

from core import clock, config, paths  # noqa: E402
from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402

#: «(07.11.2026 22:41)» — ДД.ММ.ГГГГ ЧЧ:ММ, без секунд.
MARK_RE = re.compile(r"^\((\d{2})\.(\d{2})\.(\d{4}) (\d{2}):(\d{2})\) ")

MOMENT_A = datetime.datetime(2026, 11, 7, 22, 41, tzinfo=datetime.timezone(datetime.timedelta(hours=3), "MSK"))
MOMENT_B = datetime.datetime(2026, 11, 7, 23, 58, tzinfo=datetime.timezone(datetime.timedelta(hours=3), "MSK"))


def response(text):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))])


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0) if self.responses else response("готово")


class FakeClient:
    def __init__(self, responses=()):
        self.completions = FakeCompletions(responses)
        self.chat = SimpleNamespace(completions=self.completions)


class FakeBridge:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)

    def has_clients(self):
        return True


def make_llm(responses=()):
    llm = llm_mod.Llm.__new__(llm_mod.Llm)
    llm.memory_provider = None
    llm.speaker_provider = None
    llm.tool_handler = None
    llm._history = [{"role": "system", "content": "s"}]
    llm._save_history = lambda: None
    llm.tool_images = []
    llm.notify = None
    llm.reminder_tool = None
    llm.show_tool = None
    llm.last_search_text = ""
    llm._client = FakeClient(responses)
    return llm


def user_texts(payload):
    """Тексты реплик пользователя в том виде, в каком их видит модель."""
    found = []
    for item in payload.get("messages", []):
        if item.get("role") != "user":
            continue
        content = item.get("content")
        if isinstance(content, str):
            found.append(content)
        elif isinstance(content, list):
            found.extend(part.get("text", "") for part in content if isinstance(part, dict))
    return found


class MarkHelperTests(unittest.TestCase):
    def test_label_format_without_seconds(self):
        self.assertEqual(clock.mark_label("2026-11-07T22:41:00+03:00"), "07.11.2026 22:41")

    def test_mark_wraps_text(self):
        self.assertEqual(clock.mark("привет", "2026-11-07T22:41:00+03:00"), "(07.11.2026 22:41) привет")

    def test_mark_without_ts_or_broken_ts(self):
        for ts in (None, "", "не дата", 42):
            with self.subTest(ts=ts):
                self.assertEqual(clock.mark("привет", ts), "привет", "ни скобок, ни заглушек")

    def test_now_iso_has_zone_and_no_microseconds(self):
        value = clock.now_iso()
        self.assertRegex(value, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")
        self.assertEqual(clock.mark_label(value), clock.stamp("%d.%m.%Y %H:%M"))


class RequestMarkTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_each_reply_has_its_own_mark(self):
        llm = make_llm([response("первый"), response("второй")])
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 0):
            llm.ask("привет", ts="2026-11-07T22:41:00+03:00")
            llm.ask("а сейчас?", ts="2026-11-07T23:58:00+03:00")
        texts = user_texts(llm._client.completions.calls[1])
        self.assertEqual(len(texts), 2, texts)
        self.assertTrue(MARK_RE.match(texts[0]), texts[0])
        self.assertTrue(MARK_RE.match(texts[1]), texts[1])
        self.assertIn("(07.11.2026 22:41) привет", texts[0])
        self.assertIn("(07.11.2026 23:58) а сейчас?", texts[1])
        self.assertNotEqual(texts[0][:20], texts[1][:20], "метки должны различаться")

    def test_mark_only_on_user_messages(self):
        llm = make_llm([response("ответ Кары"), response("ещё ответ")])
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 0):
            llm.ask("вопрос", ts="2026-11-07T22:41:00+03:00")
            llm.ask("второй вопрос", ts="2026-11-07T23:58:00+03:00")
        for item in llm._client.completions.calls[1]["messages"]:
            if item.get("role") == "assistant":
                self.assertFalse(
                    MARK_RE.match(str(item.get("content"))),
                    "у ответов Кары метки быть не должно: %r" % item.get("content"),
                )

    def test_mark_comes_from_receipt_not_from_send(self):
        """Часы успели уйти вперёд — метка остаётся от момента приёма."""
        llm = make_llm([response("ответ")])
        received = "2026-11-07T22:41:00+03:00"
        with mock.patch.object(clock, "now_iso", lambda: "2026-11-07T23:59:00+03:00"):
            with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 0):
                llm.ask("вопрос", ts=received)  # ts пришёл от ядра в момент приёма
        texts = user_texts(llm._client.completions.calls[0])
        self.assertIn("(07.11.2026 22:41) вопрос", texts[0])
        self.assertNotIn("23:59", texts[0])

    def test_history_keeps_ts_but_not_in_request_payload(self):
        llm = make_llm([response("ответ")])
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 0):
            llm.ask("вопрос", ts="2026-11-07T22:41:00+03:00")
        stored = llm._history[1]
        self.assertEqual(stored["ts"], "2026-11-07T22:41:00+03:00")
        self.assertEqual(stored["content"], "вопрос", "текст реплики в истории не меняется")
        for item in llm._client.completions.calls[0]["messages"]:
            self.assertNotIn("ts", item, "служебное поле не должно уходить в модель")

    def test_marks_survive_history_round_trip(self):
        llm = make_llm([response("ответ")])
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 0):
            llm.ask("вопрос", ts="2026-11-07T22:41:00+03:00")
        llm_mod.Llm._save_history(llm)  # настоящая запись на диск, без заглушки
        saved = json.loads(paths.resolve("history.json").read_text(encoding="utf-8"))
        self.assertEqual(saved[0]["ts"], "2026-11-07T22:41:00+03:00")

        again = llm_mod.Llm.__new__(llm_mod.Llm)
        again._history = [{"role": "system", "content": "s"}]
        again.__dict__.update({"notify": None, "reminder_tool": None, "show_tool": None, "tool_handler": None})
        again._load_history()
        self.assertEqual(again._history[1]["ts"], "2026-11-07T22:41:00+03:00")

    def test_old_history_without_ts_is_quiet(self):
        (self.data / "history.json").write_text(
            json.dumps([{"role": "user", "content": "старая реплика"},
                        {"role": "assistant", "content": "старый ответ"}]),
            encoding="utf-8",
        )
        llm = make_llm([response("новый ответ")])
        llm._load_history()
        self.assertEqual(llm._history[1]["content"], "старая реплика")
        self.assertNotIn("ts", llm._history[1])
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 0):
            llm.ask("новая реплика", ts="2026-11-07T22:41:00+03:00")
        texts = user_texts(llm._client.completions.calls[0])
        self.assertIn("старая реплика", texts[0])
        self.assertFalse(MARK_RE.match(texts[0]), "у старой реплики метки нет")
        self.assertNotIn("()", texts[0], "и пустых скобок тоже")

    def test_broken_ts_does_not_break_the_request(self):
        (self.data / "history.json").write_text(
            json.dumps([{"role": "user", "content": "реплика", "ts": "не дата"}]),
            encoding="utf-8",
        )
        llm = make_llm([response("ответ")])
        llm._load_history()
        with mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 0):
            llm.ask("вопрос", ts="тоже не дата")
        texts = user_texts(llm._client.completions.calls[0])
        self.assertIn("реплика", texts[0])
        self.assertIn("вопрос", texts[1])
        self.assertNotIn("(", texts[0])

    def test_negative_control_without_marks(self):
        """Если формирование метки убрать, метки исчезают — позитивный тест упал бы."""
        llm = make_llm([response("ответ")])
        # Подпись двойника обязана повторять живую: у clock.mark теперь есть
        # третий аргумент — пометка говорящего (note), и жёсткая лямбда на два
        # аргумента ломала запрос.
        with mock.patch.object(
            llm_mod.clock, "mark", lambda text, ts, note="": text
        ), mock.patch.object(llm_mod, "SEARCH_MAX_TURNS", 0):
            llm.ask("привет", ts="2026-11-07T22:41:00+03:00")
        texts = user_texts(llm._client.completions.calls[0])
        self.assertEqual(texts[0], "привет")
        self.assertFalse(MARK_RE.match(texts[0]), "без метки тест на разные метки не пройдёт")


class CorePathTests(_kara_testbase.KaraTestCase, unittest.IsolatedAsyncioTestCase):
    def make_kara(self):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = dict(config.DEFAULTS)
        kara.bridge = FakeBridge()
        # Ядро обращается к llm за проверкой разметки ответа (_clean_answer).
        kara.llm = SimpleNamespace(looks_like_tool_markup=None)
        kara._speaker = None
        kara._enroll = None
        kara._turn = None
        kara._details_shown = False
        kara._known_urls = set()
        kara._shown_urls = set()
        kara._tools_stopped = False
        kara.pending_shot = None
        kara._user_asked = False
        kara.captured = {}
        kara.spoken = []

        async def ask_llm(*args, **kwargs):
            kara.captured["args"] = args
            kara.captured["kwargs"] = kwargs
            return "ответ Кары"

        async def speak(text):
            kara.spoken.append(text)

        async def idle(*args, **kwargs):
            return None

        kara.ask_llm = ask_llm
        kara.speak = speak
        kara._idle = idle
        return kara

    async def test_chat_turn_takes_time_at_receipt(self):
        kara = self.make_kara()
        receipt = "2026-11-07T22:41:00+03:00"
        with mock.patch.object(main_mod.clock, "now_iso", lambda: receipt), mock.patch.object(
            main_mod, "build_attachments", lambda files: ([], [], [])
        ):
            await kara.do_chat({"text": "привет", "files": [], "voice": True})
        self.assertEqual(kara.captured["kwargs"].get("ts"), receipt, "метка не от приёма")

    async def test_mark_does_not_leak_into_window_or_speech(self):
        kara = self.make_kara()
        with mock.patch.object(main_mod.clock, "now_iso", lambda: "2026-11-07T22:41:00+03:00"), mock.patch.object(
            main_mod, "build_attachments", lambda files: ([], [], [])
        ):
            await kara.do_chat({"text": "привет", "files": [], "voice": True})
        payloads = json.dumps(kara.bridge.sent, ensure_ascii=False)
        self.assertNotIn("07.11.2026", payloads, "метка утекла в окно")
        self.assertNotIn("(0", payloads, "в окне не должно быть скобок с датой")
        spoken = " ".join(kara.spoken)
        self.assertNotIn("07.11.2026", spoken, "метка утекла в озвучку")
        self.assertEqual(spoken.strip(), "ответ Кары")

    async def test_voice_turn_takes_time_before_transcribe(self):
        kara = self.make_kara()
        receipt = "2026-11-07T22:41:00+03:00"
        later = "2026-11-07T22:59:00+03:00"
        calls = {"n": 0}

        def fake_now_iso():
            calls["n"] += 1
            return receipt if calls["n"] == 1 else later

        async def transcribe(path):
            return "распознанный текст"

        async def converse(text, ts=None):
            kara.captured["ts"] = ts
            kara.captured["text"] = text

        async def no_speaker(path):
            return None

        kara.transcribe = transcribe
        kara.converse = converse
        kara.identify_speaker = no_speaker
        with mock.patch.object(main_mod.clock, "now_iso", fake_now_iso), mock.patch.object(
            main_mod, "remove_wav", lambda path: None
        ):
            await kara.voice_turn(str(self.tempdir / "фраза.wav"))
        self.assertEqual(kara.captured["ts"], receipt, "метка должна быть от приёма записи")

    def test_prompt_says_mark_is_service_only(self):
        """Метка реплики — служебная: в ответе о ней не рассказывать (task-48).

        Живая проверка 1.7.14: Кара отвечала «метку вижу: двадцать два пятьдесят
        семь» и «ровно минута после первой» — то есть проговаривала метку словами.
        Поэтому проверяем правило в промпте, а не только цифры.
        """
        prompt = make_llm()._system_prompt()
        self.assertIn("служебная метка", prompt)
        low = prompt.lower()
        self.assertIn("не упоминай метку", low)
        self.assertIn("не сообщай пользователю время его реплик", low)
        # Примеры-запреты из живого ответа.
        self.assertIn("вижу метку", low)
        self.assertIn("ровно минута после первой", low)
        self.assertIn("время идёт", low)
        # Разрешение: только прямой вопрос «когда я это сказал?».
        self.assertIn("когда он это сказал", low)
        # Понимать время по существу правило не запрещает.
        self.assertIn("ты говорил это час назад", low)

    def test_earlier_time_and_browser_rules_survived(self):
        """Правила task-41 (страницы), task-43 (время авторитетно) и task-46 (сухо) на месте."""
        prompt = make_llm()._system_prompt()
        # task-43: время авторитетно.
        self.assertIn("Считай её верной и не перепроверяй", prompt)
        self.assertIn("не советуй пользователю смотреть время на телефоне", prompt)
        # task-46: ответ про время — только факт, без ремарок.
        self.assertIn("только факт", prompt)
        self.assertIn("без ремарок", prompt)
        self.assertIn("Вернула 22:08", prompt)
        # task-41: страницы не пересказывать целиком.
        self.assertIn("Содержимое страницы пользователю не пересказывай", prompt)
        self.assertIn("выжимка страницы", prompt)
        # Метка — только у реплик пользователя, строка «Сейчас:» одна.
        self.assertEqual(prompt.count("Сейчас:"), 1)

    def test_service_mark_rule_is_next_to_time_block(self):
        """Правило про метку живёт в том же блоке «Время и дата», а не в копии."""
        prompt = make_llm()._system_prompt()
        self.assertIn("## Время и дата", prompt)
        start = prompt.index("## Время и дата")
        end = prompt.find("## Инструменты")  # блока инструментов может и не быть
        block = prompt[start:] if end < 0 else prompt[start:end]
        self.assertIn("служебная метка", block)

    def test_prompt_still_has_current_time_and_reminder_format_unchanged(self):
        llm = make_llm()
        prompt = llm._system_prompt()
        self.assertEqual(prompt.count("Сейчас:"), 1)
        self.assertIn("Время и дата", prompt)
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara._loop = SimpleNamespace(call_soon_threadsafe=lambda *a: None)
        with mock.patch.object(clock, "now", lambda: MOMENT_A):
            text = kara.reminder_tool({"delay_minutes": 34, "text": "чай"})
        # 22:41 + 34 мин = 23:15 — формат напоминания не менялся (task-42).
        self.assertIn("Напоминание установлено (через 34 мин, в 23:15)", text)


if __name__ == "__main__":
    unittest.main()
