# -*- coding: utf-8 -*-
"""Правило об именах в системной инструкции Кары.

Живой случай 03.12.2026: Кара правильно нашла выпуск The Lancet (том 408, выпуск
10570, 28 ноября 2026 — сошлось с цитированием в PubMed), но названия переложила
выдуманными словами: «Izalontamab brengitecan» стало «Содамиаб — вкладантамаб»,
«Reframing disease elimination» — «Плевральное поражение лимитации болезней»,
«2026 World Health Summit Academic Alliance Declaration» — «Вкладарище
Академического алекса Немецкого саммита здоровья 2025» (и год поехал).

По выдуманному имени источник не найти, поэтому правило живёт в СИСТЕМНОЙ
инструкции (а не в личной душе): тогда оно уезжает в поставке всем и переживает
обновление. Здесь проверяем, что правило на месте и не потерялось при правках.
"""

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from core import llm  # noqa: E402


class PromptNameRuleTests(unittest.TestCase):
    def test_rule_is_in_the_system_prompt(self):
        text = llm.SYSTEM_PROMPT
        self.assertIn("В ОРИГИНАЛЕ", text, "правило об именах пропало из инструкции")
        self.assertIn("латиницей", text)
        self.assertIn("источник не найти", text, "потеряно объяснение, зачем правило")

    def test_rule_shows_a_real_example(self):
        """Пример взят из живого случая — по нему видно, что именно требуется."""
        self.assertIn("Izalontamab brengitecan", llm.SYSTEM_PROMPT)
        self.assertIn("PANKU-Breast01", llm.SYSTEM_PROMPT)

    def test_rule_keeps_signs_and_name(self):
        """Знаки «+/−» и имя исследования — часть примера: без них правило непонятно."""
        for fragment in ("HR+/HER2−", "PANKU-Breast01"):
            self.assertIn(fragment, llm.SYSTEM_PROMPT, "пропало: %s" % fragment)

    def test_rule_lives_in_the_shipped_prompt_not_only_in_soul(self):
        """Душа у людей своя — правило обязано быть в коде, иначе не доедет."""
        self.assertIn("Названия препаратов", llm.SYSTEM_PROMPT)

    def test_prompt_stays_within_a_sane_size(self):
        """Инструкция уходит в каждый запрос: следим, чтобы она не распухла."""
        self.assertLess(len(llm.SYSTEM_PROMPT), 30000, "инструкция выросла — проверь, нет ли дублей")


if __name__ == "__main__":
    unittest.main()
