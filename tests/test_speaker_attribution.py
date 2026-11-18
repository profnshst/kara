"""Кто обращается: Кара обязана называть человека, а не «хозяина».

Живая жалоба владельца 18.11.2026: «Путает» — Кара принимала жену за него.
Причина оказалась в вердикте: `owner` означает «голос уверенно совпал с одним из
СОХРАНЁННЫХ ПРОФИЛЕЙ», а не «говорит хозяин». Профилей два (Хозяин и Анна),
вердикт считается по абсолютному сходству, поэтому говорящая Анна получала
вердикт `owner`, и промпт уходил с противоречием:

    Обращается хозяин (уверенно), профиль: Анна

Модель не знала, к кому относить факты из памяти, и путала людей. Плюс журнал
печатал только вердикт (`Голос: owner`) — по нему нельзя было понять, КТО опознан.

Теперь строка называет человека и прямо запрещает переносить на него чужие факты,
а в журнал идёт имя профиля.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402
from core import voice_id  # noqa: E402

PROJECT_ROOT = _kara_testbase.PROJECT_ROOT


def match(verdict, name="", score=0.0):
    return voice_id.Match(verdict, name=name, score=score)


def kara_with(speaker):
    kara = main_mod.Kara.__new__(main_mod.Kara)
    kara._speaker = speaker
    return kara


class SpeakerTextTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_owner_profile_is_named_by_person(self):
        text = kara_with(match("owner", "Хозяин", 0.78))._speaker_text()
        self.assertIn("Хозяин", text)
        self.assertNotIn("хозяин", text.lower(), "нельзя звать хозяином любого опознанного")

    def test_wife_is_named_and_not_called_the_owner(self):
        """Тот самый случай: говорила Анна, а промпт звал её хозяином."""
        text = kara_with(match("owner", "Анна", 0.74))._speaker_text()
        self.assertIn("Анна", text)
        self.assertNotIn("хозяин", text.lower())
        self.assertIn("не переноси", text, "нужен прямой запрет переносить чужие факты")

    def test_facts_of_other_people_are_not_transferred(self):
        for name in ("Хозяин", "Анна"):
            with self.subTest(name=name):
                text = kara_with(match("owner", name, 0.80))._speaker_text()
                self.assertIn(name, text)
                self.assertIn("факты о других людях", text.lower())

    def test_nameless_profile_falls_back_to_owner(self):
        """Профиль без имени (старые записи) — прежнее поведение, но без имени."""
        text = kara_with(match("owner", "", 0.70))._speaker_text()
        self.assertIn("хозяин", text.lower())

    def test_other_voice_is_not_called_the_owner(self):
        text = kara_with(match("other", "", 0.30))._speaker_text()
        self.assertIn("не совпал", text.lower())
        self.assertIn("не хозяин", text.lower())

    def test_unsure_reports_the_score(self):
        text = kara_with(match("unsure", "", 0.52))._speaker_text()
        self.assertIn("0.52", text)

    def test_unsure_names_the_closest_profile_as_a_guess(self):
        """Раньше при «неуверенно» имя терялось — и модель гадала.

        171 такой ход в журнале владельца, сходство 0.40–0.60: при пороге «свой»
        0.60 туда попадала и его собственная речь. Гипотеза лучше молчания, но
        обязана быть названа гипотезой.
        """
        text = kara_with(match("unsure", "Анна", 0.52))._speaker_text()
        self.assertIn("Анна", text)
        self.assertIn("неуверенно", text)
        self.assertIn("Не утверждай", text)

    def test_no_speaker_means_no_block(self):
        self.assertEqual(kara_with(None)._speaker_text(), "")

    def test_unknown_verdict_is_silent(self):
        self.assertEqual(kara_with(match("нечто", "", 0.5))._speaker_text(), "")


class PromptBlockTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Строка обязана доехать до промпта — иначе исправление бессмысленно."""

    def prompt_for(self, speaker) -> str:
        obj = llm_mod.Llm.__new__(llm_mod.Llm)
        obj.speaker_provider = kara_with(speaker)._speaker_text
        for name in ("soul_provider", "capabilities_provider", "workdir_provider"):
            setattr(obj, name, None)
        return obj._system_prompt("привет")

    def test_prompt_names_the_person(self):
        prompt = self.prompt_for(match("owner", "Анна", 0.75))
        self.assertIn("Анна", prompt)
        self.assertIn("Кто обращается", prompt)

    def test_prompt_without_speaker_has_no_block(self):
        self.assertNotIn("Кто обращается", self.prompt_for(None))


class DiagnosisTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Журнал обязан называть профиль: без этого жалобу не разобрать."""

    def test_log_line_carries_the_profile_name(self):
        source = (PROJECT_ROOT / "core" / "main.py").read_text(encoding="utf-8")
        self.assertIn("профиль «%s»", source, "в журнале снова нет имени профиля")
        self.assertIn("log.content(speaker_name)", source,
                      "имя профиля — личные данные: только через log.content")

    def test_verdict_meaning_is_documented(self):
        """Имя константы обманчиво — про это должна быть памятка в коде."""
        source = (PROJECT_ROOT / "core" / "voice_id.py").read_text(encoding="utf-8")
        self.assertIn("НЕ «говорит хозяин»", source)


class SpeakerBriefTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Пометка говорящего в САМОЙ реплике — сильнее инструкции в промпте.

    Живой случай 18.11.2026: голос опознали верно («профиль [8 символов]»,
    сходство 0.74), но Кара ответила «Спасибо, Анна!» — её тянула история
    разговора, где так обращались раньше. Инструкция в промпте тонет в 14 000
    токенов, а пометка стоит рядом с вопросом.
    """

    def test_owner_brief_names_the_person(self):
        self.assertEqual(
            kara_with(match("owner", "Хозяин", 0.74))._speaker_brief(),
            "говорит Хозяин",
        )

    def test_wife_brief_names_her(self):
        self.assertEqual(
            kara_with(match("owner", "Анна", 0.77))._speaker_brief(),
            "говорит Анна",
        )

    def test_unsure_brief_is_marked_as_a_guess(self):
        brief = kara_with(match("unsure", "Хозяин", 0.55))._speaker_brief()
        self.assertIn("Хозяин", brief)
        self.assertIn("неуверенно", brief)

    def test_silent_cases(self):
        for speaker in (None, match("other", "", 0.2), match("owner", "", 0.7),
                        match("unsure", "", 0.5)):
            with self.subTest(speaker=speaker):
                self.assertEqual(kara_with(speaker)._speaker_brief(), "")


class RequestMarkTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Сквозная проверка: пометка доезжает до сообщения, которое уходит модели."""

    def make_llm(self, speaker):
        from core import llm as llm_mod

        obj = llm_mod.Llm.__new__(llm_mod.Llm)
        kara = kara_with(speaker)
        obj.speaker_brief_provider = kara._speaker_brief
        return obj

    def message(self, speaker, ts="2026-11-18T22:32:00+03:00"):
        return self.make_llm(speaker)._request_message(
            {"role": "user", "content": "мне тоже понравился третий вариант", "ts": ts}
        )["content"]

    def test_time_and_speaker_are_both_in_the_mark(self):
        text = self.message(match("owner", "Хозяин", 0.74))
        self.assertIn("18.11.2026 22:32", text)
        self.assertIn("говорит Хозяин", text)
        self.assertTrue(text.endswith("мне тоже понравился третий вариант"))

    def test_without_speaker_only_time_stays(self):
        text = self.message(None)
        self.assertIn("18.11.2026 22:32", text)
        self.assertNotIn("говорит", text)

    def test_without_ts_the_speaker_still_marks_the_turn(self):
        text = self.message(match("owner", "Анна", 0.8), ts=None)
        self.assertIn("говорит Анна", text)
        self.assertNotIn("()", text)

    def test_broken_provider_does_not_break_the_request(self):
        from core import llm as llm_mod

        obj = llm_mod.Llm.__new__(llm_mod.Llm)
        obj.speaker_brief_provider = lambda: 1 / 0
        item = obj._request_message({"role": "user", "content": "привет", "ts": None})
        self.assertEqual(item["content"], "привет")


class ClockMarkTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def test_mark_keeps_working_without_note(self):
        from core import clock

        self.assertEqual(clock.mark("текст", None), "текст")
        self.assertEqual(
            clock.mark("текст", "2026-11-18T22:32:00+03:00"), "(18.11.2026 22:32) текст"
        )

    def test_mark_with_note(self):
        from core import clock

        self.assertEqual(
            clock.mark("текст", "2026-11-18T22:32:00+03:00", "говорит Хозяин"),
            "(18.11.2026 22:32, говорит Хозяин) текст",
        )

    def test_empty_note_is_not_shown(self):
        from core import clock

        self.assertEqual(
            clock.mark("текст", "2026-11-18T22:32:00+03:00", "   "),
            "(18.11.2026 22:32) текст",
        )


if __name__ == "__main__":
    unittest.main()
