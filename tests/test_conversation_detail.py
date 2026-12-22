# -*- coding: utf-8 -*-
"""Развёрнутость разговорных ответов Кары (владелец 22.12.2026).

«В разговорах Кара слишком лаконична… сделать ответы развёрнутее». В душе
(soul.md) написано «Коротко и живым языком, обычно одна–три фразы» — файл души
принадлежит владельцу, его не трогаем. Вместо этого в промпт добавлен слой
CONVERSATION_DETAIL_LAYER: он стоит ПОСЛЕ блока души (позже по промпту — весомее)
и задаёт объём разговорных ответов, оставляя короткие ответы там, где они к месту
(подтверждение действия, простой факт, команда).
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402


def _engine():
    from core import llm

    return llm.Llm({"harness_enabled": True})


class ConversationDetailTests(KaraTestCase, unittest.TestCase):
    def test_layer_exists_and_asks_for_more_detail(self):
        from core import llm

        layer = llm.CONVERSATION_DETAIL_LAYER
        self.assertIn("развёрнуто", layer.lower())
        self.assertIn("4–7 предложений", layer)
        self.assertIn("2–3 абзаца", layer)
        self.assertIn("Не лей воду", layer)

    def test_layer_comes_after_the_soul(self):
        prompt = _engine()._system_prompt("Как дела?")
        soul_at = prompt.rfind("## Кто я (моя душа)")
        layer_at = prompt.find("Насколько развёрнуто отвечать")
        self.assertGreater(soul_at, 0, "блок души не в промпте")
        self.assertGreater(layer_at, soul_at,
                           "слой развёрнутости стоит раньше души — «одна–три фразы» перевесит")

    def test_layer_overrides_the_soul_brevity_line(self):
        prompt = _engine()._system_prompt("Как дела?")
        # строка души «одна–три фразы» на месте (душу не трогаем)…
        self.assertIn("одна–три фразы", prompt)
        # …а слой развёрнутости прямо оговаривает, что это про манеру, не про объём.
        self.assertIn("это про манеру и лёгкость языка, а не про объём", prompt)

    def test_short_replies_stay_for_confirmations_and_commands(self):
        from core import llm

        layer = llm.CONVERSATION_DETAIL_LAYER
        self.assertIn("Коротко (1–3 фразы) — только там, где это к месту", layer)
        self.assertIn("подтверждение действия", layer)
        self.assertIn("команда", layer)

    def test_prompt_still_within_budget(self):
        from core import llm

        self.assertLess(len(llm.SYSTEM_PROMPT), 30000)
        self.assertLess(len(_engine()._system_prompt("привет")), 40000)


if __name__ == "__main__":
    unittest.main()
