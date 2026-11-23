"""Тесты чистки ответа от рассказов о служебной метке (task-49).

Правило в промпте (task-48) снизило частоту, но живая проверка 1.7.15 показала,
что модель по-прежнему комментирует метку словами. Поэтому ответ чистится кодом
в одной точке — до озвучки и до окна.
"""

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до core.*)

from core import config, speech  # noqa: E402
from core import main as main_mod  # noqa: E402

#: Дословный ответ из живой проверки 1.7.15.
LIVE_ANSWER = (
    "Вижу: двадцать три десять, ровно минута после предыдущей. "
    "Метка работает как надо. Всё, проверки прошли…"
)
#: Фраза-ложное-срабатывание: «метка» здесь про карту, а не про время.
MAP_MARK = "Поставь метку на карте."
MAP_MARK_2 = "Метка на карте стоит верно."


class StripLabelTests(unittest.TestCase):
    def test_live_answer_is_cleaned(self):
        cleaned = speech.strip_label_remarks(LIVE_ANSWER)
        self.assertNotIn("метк", cleaned.lower())
        self.assertNotIn("минута после", cleaned.lower())
        self.assertIn("проверки прошли", cleaned, "осмысленная часть должна остаться")

    def test_single_sentence_about_label_becomes_neutral(self):
        cleaned = speech.strip_label_remarks("Метка работает как надо.")
        self.assertEqual(cleaned, speech.LABEL_TEMPLATE)
        self.assertTrue(cleaned.strip(), "пустоты быть не должно")

    def test_map_mark_is_not_touched(self):
        """Ложное срабатывание запрещено: «метка» бывает и на карте."""
        for text in (MAP_MARK, MAP_MARK_2, "Метка часто встречается на карте."):
            with self.subTest(text=text):
                self.assertEqual(speech.strip_label_remarks(text), text)

    def test_literal_label_is_cut(self):
        cleaned = speech.strip_label_remarks("Вижу метку (07.11.2026 22:41) у первой реплики.")
        self.assertNotIn("07.11.2026", cleaned)
        self.assertNotIn("22:41", cleaned)
        self.assertEqual(cleaned, speech.LABEL_TEMPLATE)

    def test_label_phrase_without_word_is_cut(self):
        cleaned = speech.strip_label_remarks("Да, ровно минута после предыдущей. Всё хорошо.")
        self.assertNotIn("минута после", cleaned)
        self.assertIn("Всё хорошо", cleaned)

    def test_clean_answer_untouched(self):
        for text in (
            "Слышно хорошо, разборчиво. И паузу я теперь различаю.",
            "Готово. Подробности в окне.",
            "Нашла 3 записи, показываю в окне",
        ):
            with self.subTest(text=text):
                self.assertEqual(speech.strip_label_remarks(text), text)

    def test_empty_input(self):
        self.assertEqual(speech.strip_label_remarks(""), "")
        self.assertIsNone(speech.strip_label_remarks(None))
        self.assertEqual(speech.strip_label_remarks("   "), "   ")

    def test_asks_when_keeps_time_in_answer(self):
        question = "Когда я это сказал?"
        self.assertTrue(speech.asks_when(question))
        answer = "Ты сказал это в 22:41, минут двадцать назад."
        self.assertEqual(
            speech.strip_label_remarks(answer, asked_when=True), answer
        )

    def test_asks_when_is_false_for_other_questions(self):
        for question in (MAP_MARK, "Сколько сейчас времени?", "Что на экране?"):
            with self.subTest(question=question):
                self.assertFalse(speech.asks_when(question))

    def test_time_question_without_marks_is_untouched(self):
        """«Когда» не про метку, а про дело: ответ с временем остаётся."""
        answer = "Ты говорил это час назад."
        self.assertEqual(speech.strip_label_remarks(answer), answer)

    def test_negative_control_without_cleanup(self):
        """Без вызова чистки метка остаётся — позитивный тест упал бы."""
        raw = LIVE_ANSWER
        self.assertIn("метк", raw.lower())
        with mock.patch.object(speech, "strip_label_remarks", lambda text, **kw: text):
            kept = main_mod.speech.strip_label_remarks(raw)
        self.assertIn("метк", kept.lower())

    def test_technical_filter_untouched(self):
        """Технический фильтр speech.py работает как раньше."""
        spoken, details = speech.speech_ready("код возврата: 1 (общая ошибка команды)")
        self.assertNotIn("код возврата", spoken)
        self.assertIn("Подробности в окне", spoken)

    def test_prompt_rules_untouched(self):
        from core import llm as llm_mod

        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.memory_provider = None
        llm.speaker_provider = None
        prompt = llm._system_prompt()
        self.assertEqual(prompt.count("Сейчас:"), 1, "строка «Сейчас:» на месте")
        self.assertIn("служебная метка", prompt, "правило task-48 на месте")


class CorePathTests(_kara_testbase.KaraTestCase, unittest.IsolatedAsyncioTestCase):
    """Одна точка применения: и озвучка, и окно получают очищенный ответ."""

    def make_kara(self, answer=LIVE_ANSWER):
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = dict(config.DEFAULTS)
        kara.bridge = FakeBridge()
        kara.llm = SimpleNamespace(looks_like_tool_markup=None)
        kara._speaker = None
        kara._details_shown = False
        kara._known_urls = set()
        kara._shown_urls = set()
        kara.pending_shot = None
        kara._user_asked = False
        kara.spoken = []

        async def ask_llm(*args, **kwargs):
            return answer

        async def speak(text):
            kara.spoken.append(text)

        async def idle(*args, **kwargs):
            return None

        kara.ask_llm = ask_llm
        kara.speak = speak
        kara._idle = idle
        return kara

    def window_texts(self, kara):
        out = []
        for payload in kara.bridge.sent:
            if payload.get("type") in ("chat_assistant", "chat_note"):
                out.append(str(payload.get("text", "")))
        return out

    async def test_speech_and_window_are_the_same_clean_text(self):
        kara = self.make_kara()
        with mock.patch.object(main_mod, "build_attachments", lambda files: ([], [], [])):
            await kara.do_chat({"text": "проверка", "files": [], "voice": True})
        spoken = " ".join(kara.spoken)
        window = " ".join(self.window_texts(kara))
        self.assertNotIn("метк", spoken.lower(), "метка осталась в озвучке")
        self.assertNotIn("метк", window.lower(), "метка осталась в окне")
        self.assertNotIn("минута после", spoken.lower())
        self.assertIn("проверки прошли", spoken)
        self.assertIn("проверки прошли", window)
        self.assertEqual(spoken.strip(), window.strip(), "слышно и видно должно совпадать")

    async def test_voice_turn_is_cleaned_too(self):
        kara = self.make_kara()
        with mock.patch.object(main_mod, "remove_wav", lambda path: None):
            await kara.converse("проверка")

        spoken = " ".join(kara.spoken)
        self.assertNotIn("метк", spoken.lower())

    async def test_direct_time_question_keeps_time(self):
        answer = "Ты сказал это в 22:41, двадцать минут назад."
        kara = self.make_kara(answer=answer)
        with mock.patch.object(main_mod, "build_attachments", lambda files: ([], [], [])):
            await kara.do_chat({"text": "Когда я это сказал?", "files": [], "voice": True})
        self.assertIn("22:41", " ".join(kara.spoken))


class FakeBridge:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)

    def has_clients(self):
        return True

    async def send_except_current(self, payload):
        self.sent.append(payload)


if __name__ == "__main__":
    unittest.main()
