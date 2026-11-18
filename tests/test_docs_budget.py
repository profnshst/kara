"""Бюджет документации: контекст проекта не должен разрастаться.

Проект длинный (десятки версий и разделов истории), и однажды оказалось, что
передача весит 1358 строк: каждая новая сессия начиналась с чтения всей истории.
Теперь есть короткая точка входа, а история разделена. Этот тест следит, чтобы
оптимизация не «заросла» обратно:

* `docs/STATE.md` — точка входа, не длиннее бюджета;
* `HANDOFF.md` — только свежие разделы, тоже с бюджетом;
* архив истории на месте и не потерял разделы;
* `AGENTS.md` отправляет читателя именно в STATE.md;
* в STATE.md есть таблица версий (иначе версии снова расползутся по тексту).
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

ROOT = _kara_testbase.PROJECT_ROOT
STATE = ROOT / "docs" / "STATE.md"
HANDOFF = ROOT / "HANDOFF.md"
ARCHIVE = ROOT / "docs" / "history" / "HANDOFF-part1.md"
#: Архив старых версий: таблица в STATE растёт вечно, старые строки живут здесь.
VERSIONS = ROOT / "docs" / "history" / "VERSIONS.md"
AGENTS = ROOT / "AGENTS.md"

#: Бюджеты: превышение — сигнал, что содержимое попало не в тот файл.
STATE_MAX_LINES = 150
HANDOFF_MAX_LINES = 200
#: Сколько разделов истории обязано остаться в архиве (не потеряли при переносе).
ARCHIVE_MIN_SECTIONS = 25
#: Сколько строк версий обязано остаться в архиве версий.
VERSIONS_MIN_ROWS = 10


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def lines_of(path: Path) -> int:
    return len(read(path).splitlines())


class StateFileTests(unittest.TestCase):
    def test_state_exists_and_fits_budget(self):
        self.assertTrue(STATE.is_file(), "нет точки входа docs/STATE.md")
        count = lines_of(STATE)
        self.assertLessEqual(
            count,
            STATE_MAX_LINES,
            "docs/STATE.md разросся до %d строк (бюджет %d): подробности — в HANDOFF"
            % (count, STATE_MAX_LINES),
        )

    def test_state_explains_the_project(self):
        text = read(STATE).lower()
        for needed in ("как это живёт", "карта кода", "правила доступа", "потолки", "тесты, сборка"):
            self.assertIn(needed, text, "в STATE.md нет раздела «%s»" % needed)

    def test_state_has_version_table(self):
        text = read(STATE)
        rows = [line for line in text.splitlines() if line.startswith("| 1.")]
        self.assertGreaterEqual(len(rows), 10, "таблица версий исчезла или сжалась")
        self.assertIn("| Версия |", text)

    def test_state_points_to_history(self):
        text = read(STATE)
        self.assertIn("docs/history", text)
        self.assertIn("HANDOFF.md", text)


class HandoffTests(unittest.TestCase):
    def test_handoff_fits_budget(self):
        count = lines_of(HANDOFF)
        self.assertLessEqual(
            count,
            HANDOFF_MAX_LINES,
            "HANDOFF.md вырос до %d строк: старые разделы пора перенести в docs/history"
            % count,
        )

    def test_handoff_has_recent_sections_only(self):
        numbers = [
            int(match.group(1))
            for match in re.finditer(r"^## (\d+)\.", read(HANDOFF), re.MULTILINE)
        ]
        self.assertTrue(numbers, "в HANDOFF нет ни одного раздела")
        self.assertLess(max(numbers) - min(numbers), 10, "в HANDOFF попали старые разделы")

    def test_handoff_refers_to_state(self):
        self.assertIn("docs/STATE.md", read(HANDOFF))


class ArchiveTests(unittest.TestCase):
    def test_archive_keeps_history(self):
        self.assertTrue(ARCHIVE.is_file(), "архив истории потерялся")
        sections = re.findall(r"^## \d+\.", read(ARCHIVE), re.MULTILINE)
        self.assertGreaterEqual(
            len(sections), ARCHIVE_MIN_SECTIONS, "в архиве осталось %d разделов" % len(sections)
        )

    def test_archive_is_not_read_by_default(self):
        """Про архив должны предупредить: его чтение — по нужде, а не по умолчанию."""
        self.assertIn("архив", read(ARCHIVE).lower())

    def test_version_archive_keeps_old_versions(self):
        """Старые версии вынесены из STATE, но не потеряны.

        18.11.2026 таблица версий упёрлась в потолок: строки 1.1.x–1.7.22 уехали в
        архив. Проверка держит их на месте — иначе «перенос» тихо стал бы потерей.
        """
        self.assertTrue(VERSIONS.is_file(), "архив версий потерялся")
        rows = re.findall(r"^\| 1\.", read(VERSIONS), re.MULTILINE)
        self.assertGreaterEqual(
            len(rows), VERSIONS_MIN_ROWS, "в архиве версий осталось %d строк" % len(rows)
        )
        self.assertIn(
            "docs/history/VERSIONS.md", read(STATE), "STATE не ссылается на архив версий"
        )


class AgentsPointerTests(unittest.TestCase):
    def test_agents_sends_reader_to_state(self):
        text = read(AGENTS)
        self.assertIn("docs/STATE.md", text, "AGENTS.md не отправляет в точку входа")

    def test_agents_has_context_rules(self):
        text = read(AGENTS).lower()
        self.assertIn("контекст", text)
        self.assertIn("state.md", text)
        self.assertIn("handoff.md", text)


if __name__ == "__main__":
    unittest.main()
