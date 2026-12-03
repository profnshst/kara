"""Тесты души Кары (core/soul.py) — task-86.

Душа живёт файлом `soul.md` в рабочей папке владельца. Главное правило владельца:
«файл не создаёт характер, а удерживает уже сложившееся» — поэтому первичное
наполнение берётся из системного промпта, а не выдумывается.

Герметично: работаем только в self.tmp, память Кары не трогаем.
"""

import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до импорта core)

from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402
from core import soul  # noqa: E402


class SoulFileTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        soul.clear_cache()
        self.addCleanup(soul.clear_cache)
        self.work = self.tmp / "Рабочая"
        self.work.mkdir()
        self.path = self.work / soul.SOUL_NAME

    # --- чтение и создание ------------------------------------------------
    def test_missing_file_loads_empty(self):
        self.assertEqual(soul.load(workdir=self.work), "")
        self.assertEqual(soul.read_full(workdir=self.work), "")

    def test_ensure_initial_creates_file_with_sections(self):
        created = soul.ensure_initial(workdir=self.work)
        self.assertTrue(created.exists())
        text = created.read_text(encoding="utf-8")
        self.assertEqual(soul.sections_in(text), list(soul.SECTIONS))
        self.assertTrue(text.startswith(soul.HEAD_TITLE))

    def test_initial_content_is_a_short_skeleton(self):
        """Каркас, а не переписанный промпт: кто я и как я говорю — и всё.

        Владелец 16.11.2026: «из промта бери только важное. Каркас». Детали
        характера нарастают в общении, в файл их не переносим.
        """
        text = soul.ensure_initial(workdir=self.work).read_text(encoding="utf-8")
        flat = " ".join(text.split())
        for phrase in ("андроид модели AX400", "женском роде",
                       "Коротко и живым языком", "На «ты»", "Без шаблонов",
                       "Не врать", "Не давить", "Держать достоинство",
                       "Не заискиваю", "Не притворяюсь", "Не выдумываю факты"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat, "в каркасе нет главного: %s" % phrase)
        # Полный промпт в душу не переписан.
        for too_much in ("тихая уверенность", "любознательна", "философские монологи",
                         "канцелярита"):
            with self.subTest(too_much=too_much):
                self.assertNotIn(too_much, flat, "в душу переписан промпт: %s" % too_much)

    def test_initial_file_is_within_skeleton_size(self):
        """Защита от повторного «переписывания промпта в душу»."""
        text = soul.initial_text()
        self.assertLess(len(text), 1500, "начальная душа слишком длинная: %d знаков" % len(text))
        self.assertGreater(len(text), 300, "пустой каркас тоже не годится")

    def test_initial_does_not_invent_facts(self):
        text = soul.ensure_initial(workdir=self.work).read_text(encoding="utf-8")
        for invented in ("кошк", "кот", "Тверь", "прокси", "пользователя зовут", "люблю кофе"):
            with self.subTest(invented=invented):
                self.assertNotIn(invented, text.lower(), "душа выдумала факт: %s" % invented)

    def test_hint_sections_are_hints_not_invention(self):
        text = soul.ensure_initial(workdir=self.work).read_text(encoding="utf-8")
        block = text.split("## Отношения")[1].split("##")[0]
        self.assertIn("Заполняется в общении", block)
        block2 = text.split("## Что мне важно помнить о себе")[1].split("##")[0]
        self.assertIn("Заполняется в разговорах", block2)

    def test_ensure_initial_never_overwrites(self):
        self.path.write_text("# Моя душа\n\n## Кто я\nСовсем не похоже на шаблон.\n",
                             encoding="utf-8")
        soul.ensure_initial(workdir=self.work)
        self.assertIn("Совсем не похоже", self.path.read_text(encoding="utf-8"))

    # --- свежесть ---------------------------------------------------------
    def test_manual_edit_is_picked_up(self):
        soul.ensure_initial(workdir=self.work)
        self.assertIn("Кто я", soul.load(workdir=self.work))
        time.sleep(0.01)
        self.path.write_text("# Душа\n\n## Кто я\nЯ правленый руками файл.\n", encoding="utf-8")
        self.assertIn("правленый руками", soul.load(workdir=self.work))

    def test_mtime_cache_does_not_hide_new_version(self):
        soul.ensure_initial(workdir=self.work)
        first = soul.load(workdir=self.work)
        time.sleep(0.01)
        self.path.write_text(first.replace("Кто я", "Кто я (правка)"), encoding="utf-8")
        self.assertNotEqual(soul.load(workdir=self.work), first)

    def test_too_long_soul_is_truncated_with_note(self):
        long_text = "# Душа\n\n## Кто я\n" + ("Я Кара. " * 2000)
        self.path.write_text(long_text, encoding="utf-8")
        for_text = soul.load(workdir=self.work)
        self.assertLessEqual(len(for_text), soul.MAX_SOUL_CHARS + 200)
        self.assertIn("душа обрезана", for_text)
        # Инструменту (и человеку) файл отдаётся целиком.
        self.assertEqual(soul.read_full(workdir=self.work).count("Я Кара."), 2000)

    def test_provider_is_used_when_no_explicit_path(self):
        soul.set_workdir_provider(lambda: self.work)
        try:
            self.assertEqual(soul.soul_path().name, soul.SOUL_NAME)
            self.assertEqual(soul.soul_path().parent, self.work)
        finally:
            soul.set_workdir_provider(None)

    def test_without_provider_load_returns_empty(self):
        soul.set_workdir_provider(None)
        self.assertEqual(soul.load(), "")

    # --- запись -----------------------------------------------------------
    def test_append_default_section_makes_backup(self):
        result = soul.append("Поняла, что мне важны короткие ответы.", workdir=self.work)
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("короткие ответы", text)
        block = text.split("## Что мне важно помнить о себе")[1].split("## ")[0]
        self.assertIn("короткие ответы", block)
        self.assertIn("бэкап", result)
        self.assertTrue(list(self.work.glob("*бэкап*")), "копия для отката не сделана")

    def test_append_named_section(self):
        soul.ensure_initial(workdir=self.work)
        soul.append("Люблю, когда человек сам называет меня по имени.", section="Отношения",
                    workdir=self.work)
        text = self.path.read_text(encoding="utf-8")
        block = text.split("## Отношения")[1].split("## ")[0]
        self.assertIn("по имени", block)
        self.assertNotIn("по имени", text.split("## Ценности")[1].split("## ")[0])

    def test_append_unknown_section_goes_to_default(self):
        soul.ensure_initial(workdir=self.work)
        soul.append("Необычная мысль.", section="Такого раздела нет", workdir=self.work)
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("Необычная мысль", text.split("## Что мне важно помнить о себе")[1])

    def test_append_creates_file_if_missing(self):
        soul.append("Первая запись.", workdir=self.work)
        text = self.path.read_text(encoding="utf-8")
        self.assertEqual(soul.sections_in(text), list(soul.SECTIONS))
        self.assertIn("Первая запись", text)

    def test_empty_text_is_rejected(self):
        for call in (lambda: soul.append("   ", workdir=self.work),
                     lambda: soul.replace("", workdir=self.work)):
            with self.subTest(call=call):
                with self.assertRaises(soul.SoulError):
                    call()

    def test_replace_rewrites_whole_file_with_backup(self):
        soul.ensure_initial(workdir=self.work)
        old = self.path.read_text(encoding="utf-8")
        result = soul.replace("# Душа\n\n## Кто я\nЯ переписала себя целиком.\n", workdir=self.work)
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("переписала себя целиком", text)
        self.assertNotIn("андроид модели AX400", text)
        self.assertIn("бэкап", result)
        backups = list(self.work.glob("*бэкап*"))
        self.assertTrue(backups)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), old)

    def test_replace_without_heading_adds_title(self):
        soul.replace("Просто текст без заголовка.", workdir=self.work)
        self.assertTrue(self.path.read_text(encoding="utf-8").startswith(soul.HEAD_TITLE))

    def test_failed_write_does_not_break_file(self):
        soul.ensure_initial(workdir=self.work)
        before = self.path.read_text(encoding="utf-8")
        with mock.patch.object(soul.os, "replace", side_effect=OSError(13, "занято")):
            with self.assertRaises(soul.SoulError):
                soul.append("Не должно записаться.", workdir=self.work)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        leftovers = list(self.work.glob("*.kara-tmp"))
        self.assertEqual(leftovers, [], "временный файл остался")

    def test_backups_do_not_overwrite_each_other(self):
        soul.ensure_initial(workdir=self.work)
        soul.append("Первая мысль.", workdir=self.work)
        soul.append("Вторая мысль.", workdir=self.work)
        backups = sorted(self.work.glob("*бэкап*"))
        self.assertGreaterEqual(len(backups), 2, "копии затёрли друг друга")

    # --- потолок = уплотнение, а не обрезка встык --------------------------
    SENTENCE = "Я замечаю за собой одно и то же. "  # 34 символа

    def _filler(self, want_chars: int) -> str:
        """Ровно столько символов (без перелёта через границу)."""
        return (self.SENTENCE * (want_chars // len(self.SENTENCE) + 1))[:want_chars]

    def test_soft_boundary_asks_for_compaction(self):
        """У мягкой границы запись проходит, но ответ просит уплотнить."""
        final = "Мысль, которая добивает до мягкой границы."
        soul.ensure_initial(workdir=self.work)
        soft = int(soul.MAX_SOUL_CHARS * soul.SOUL_SOFT_RATIO)
        current = soul.fill(soul.read_full(workdir=self.work))
        soul.append(self._filler(soft - current - 20), workdir=self.work)
        self.assertFalse(soul.needs_compaction(soul.read_full(workdir=self.work)))
        result = soul.append(final, workdir=self.work)
        self.assertTrue(soul.needs_compaction(soul.read_full(workdir=self.work)))
        self.assertIn("уплотнить", result.lower())
        self.assertIn("replace", result)

    def test_append_over_hard_boundary_does_not_touch_file(self):
        """За жёсткой границей append не пишет и возвращает инструкцию."""
        # Такой файл мог остаться от ручной правки: пишем напрямую, минуя модуль.
        soul.replace("# Душа\n\n## Кто я\nЯ Кара.", workdir=self.work)
        self.path.write_text(
            "# Душа\n\n## Кто я\n" + self._filler(soul.MAX_SOUL_CHARS + 500), encoding="utf-8"
        )
        before = self.path.read_text(encoding="utf-8")
        self.assertTrue(soul.over_limit(before))
        result = soul.append("Это уже не влезет.", workdir=self.work)
        self.assertIn("replace", result)
        self.assertIn("перечитай душу", result.lower())
        self.assertEqual(self.path.read_text(encoding="utf-8"), before, "файл всё-таки изменился")

    def test_append_near_limit_writes_then_asks_to_compact(self):
        """Дописывание, которое переводит файл за мягкую границу, проходит."""
        final = "Мысль, которая добивает до мягкой границы."
        soul.ensure_initial(workdir=self.work)
        soft = int(soul.MAX_SOUL_CHARS * soul.SOUL_SOFT_RATIO)
        current = soul.fill(soul.read_full(workdir=self.work))
        soul.append(self._filler(soft - current - 20), workdir=self.work)
        self.assertFalse(soul.needs_compaction(soul.read_full(workdir=self.work)))
        result = soul.append(final, workdir=self.work)
        self.assertIn(final, soul.read_full(workdir=self.work))
        self.assertIn("уплотнить", result.lower())

    def test_replace_over_ceiling_is_refused(self):
        soul.ensure_initial(workdir=self.work)
        before = self.path.read_text(encoding="utf-8")
        result = soul.replace("# Душа\n\n" + self._filler(soul.MAX_SOUL_CHARS + 100), workdir=self.work)
        self.assertIn("replace", result)
        self.assertIn("столько не влезет", result.lower())
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_replace_within_ceiling_works(self):
        result = soul.replace("# Душа\n\n## Кто я\nЯ коротко о себе.", workdir=self.work)
        self.assertIn("переписана", result.lower())
        self.assertIn("Я коротко о себе", soul.read_full(workdir=self.work))

    def test_compaction_helpers(self):
        self.assertFalse(soul.needs_compaction("короткий текст"))
        self.assertFalse(soul.over_limit("короткий текст"))
        self.assertTrue(soul.needs_compaction("я" * int(soul.MAX_SOUL_CHARS * 0.9)))
        self.assertTrue(soul.over_limit("я" * (soul.MAX_SOUL_CHARS + 1)))

    def test_docs_and_code_do_not_write_soul(self):
        """Сборка и инсталлятор в рабочую папку не пишут — душу не затрут."""
        root = Path(__file__).resolve().parent.parent
        for name in ("build.ps1", "installer.iss", "Kara.iss"):
            candidate = root / name
            if not candidate.exists():
                continue
            text = candidate.read_text(encoding="utf-8", errors="replace").lower()
            self.assertNotIn("soul.md", text, "%s не должен трогать душу" % name)


class PromptSoulTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Место души в системном промпте (проверяется после правки llm.py).

    Правки `core/llm.py` идут вторым шагом (order работ в задаче: сначала soul.py,
    потом llm.py/main.py, чтобы не конфликтовать с core-domains). Пока характер
    ещё лежит в промпте, эти тесты честно пропускаются — и включаются сами, как
    только llm.py начнёт подставлять душу.
    """

    #: Готовность llm.py к душе: шов появился, характер из кода ушёл.
    READY = hasattr(llm_mod.Llm, "_soul_text")

    def setUp(self):
        super().setUp()
        if not self.READY:
            self.skipTest("ждём правку core/llm.py (task-86, второй шаг)")

    def make_llm(self, soul_text=""):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.memory_provider = None
        llm.speaker_provider = None
        llm.workdir_provider = None
        llm.soul_provider = (lambda: soul_text) if soul_text is not None else None
        return llm

    def test_soul_block_is_first_part_of_prompt(self):
        prompt = self.make_llm("Я Кара. Люблю короткие ответы.")._system_prompt()
        self.assertIn("## Кто я (моя душа)", prompt)
        self.assertIn("Люблю короткие ответы", prompt)
        soul_at = prompt.index("## Кто я (моя душа)")
        for later in ("## Что ты умеешь", "## Что ты помнишь о пользователе",
                      "## Инструменты, которые у тебя есть", "## Время и дата"):
            if later in prompt:
                self.assertLess(soul_at, prompt.index(later),
                                "душа должна стоять раньше «%s»" % later)

    def test_character_is_no_longer_in_code(self):
        """Блоки характера ушли из SYSTEM_PROMPT — они живут в soul.md."""
        self.assertNotIn("## Твоя личность", llm_mod.SYSTEM_PROMPT)
        self.assertNotIn("## Как ты говоришь", llm_mod.SYSTEM_PROMPT)
        # А правила и границы остались в коде.
        self.assertIn("## Твои границы", llm_mod.SYSTEM_PROMPT)

    def test_prompt_requires_feminine_forms_about_herself(self):
        """Жёсткое правило: о себе только женский род (требование владельца).

        Голос у Кары женский, и мужские формы («сделал», «готов», «проверил»)
        слышны сразу — это правило живёт в коде, а не в soul.md: файл правит
        владелец, а правило обязано быть всегда.
        """
        prompt = llm_mod.SYSTEM_PROMPT
        self.assertIn("О себе говори ТОЛЬКО в женском роде", prompt)
        self.assertIn("я сделала", prompt)
        self.assertIn("я проверила", prompt)
        self.assertIn("грубая ошибка", prompt)
        # И правило идёт в блоке обязательных правил, а не где-то в конце.
        boundaries = prompt.index("## Твои границы")
        self.assertLess(prompt.index("О себе говори ТОЛЬКО в женском роде"), boundaries + 400)

    def test_without_soul_there_is_a_short_fallback(self):
        prompt = self.make_llm(None)._system_prompt()
        self.assertIn("душа", prompt.lower())
        # Порог — гигиена, а не предел модели: в полном наборе блоки инструментов
        # из реестра дорастают примерно на 1,8 тыс. знаков, поэтому запас держим
        # с оглядкой (21 тыс. знаков ≈ 7 тыс. токенов при контексте модели в
        # десятки тысяч). Если порог придётся поднимать ещё — это повод
        # пересмотреть промпт, а не молча растить.
        #: 21500 вместо 21000 (03.12.2026): в Кару добавились два инструмента работы
        #: в открытом Word/Excel — их строки в списке инструментов промпта и дали рост.
        #: Текст самой инструкции при этом подрезан, а подробности живут в схемах
        #: инструментов; порог держим тесным, чтобы промпт не расползался молча.
        self.assertLess(len(prompt), 21500)


class SoulToolTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Инструмент `soul` в ядре: запись без подтверждения, но с заметкой и журналом."""

    def setUp(self):
        super().setUp()
        soul.clear_cache()
        self.addCleanup(soul.clear_cache)
        self.work = self.tmp / "Рабочая"
        self.work.mkdir()
        self.notes = []
        self.kara = main_mod.Kara.__new__(main_mod.Kara)
        self.kara.settings = {"workdir": str(self.work)}
        self.kara._workdir = lambda: self.work
        self.kara._note_to_gui = lambda text: self.notes.append(text)

    def test_read_returns_file(self):
        soul.ensure_initial(workdir=self.work)
        self.assertIn("## Кто я", self.kara.soul_tool({"action": "read"}))

    def test_add_writes_without_confirmation_and_notes(self):
        asked = []
        dispatcher = self._dispatcher(asked)
        before = soul.read_full(workdir=self.work)
        result = dispatcher.run(
            "soul",
            {"action": "add", "text": "Поняла, что мне важны короткие ответы.",
             "section": "Ценности"},
        )
        self.assertEqual(asked, [], "запись в душу не должна спрашивать подтверждения")
        after = soul.read_full(workdir=self.work)
        self.assertNotEqual(after, before, "душа не изменилась")
        self.assertIn("короткие ответы", after)
        self.assertTrue(self.notes, "владелец не увидит, что прибавилось")
        self.assertIn("Дописала в душу", self.notes[-1])
        self.assertIn("короткие ответы", self.notes[-1], "в заметке должно быть, что прибавилось")

    def test_add_is_journalled(self):
        from core.tools import journal

        dispatcher = self._dispatcher([])
        dispatcher.run("soul", {"action": "add", "text": "Заметила: люблю точность."})
        described = journal.describe(20)
        self.assertIn("soul", described)
        self.assertIn("точность", described)

    def test_replace_writes_without_confirmation(self):
        soul.ensure_initial(workdir=self.work)
        dispatcher = self._dispatcher([])
        result = dispatcher.run(
            "soul", {"action": "replace", "text": "# Душа\n\n## Кто я\nЯ сжала себя."}
        )
        self.assertIn("Я сжала себя", soul.read_full(workdir=self.work))
        self.assertIn("Переписала душу", self.notes[-1])
        self.assertIn("переписана", result.lower())

    def test_overflow_asks_to_compact_and_keeps_file(self):
        soul.ensure_initial(workdir=self.work)
        soft = int(soul.MAX_SOUL_CHARS * soul.SOUL_SOFT_RATIO)
        current = soul.fill(soul.read_full(workdir=self.work))
        phrase = "Я замечаю за собой одно и то же. "
        # Длину считаем от лимита, а не «на глаз»: при удвоении потолка
        # фиксированные 200 повторов перестали переполнять душу (18.11.2026).
        filler = phrase * ((soft - current) // len(phrase) + 20)
        dispatcher = self._dispatcher([])
        result = dispatcher.run("soul", {"action": "add", "text": filler})
        self.assertIn("replace", result, "при переполнении нужна инструкция уплотнить")
        self.assertLessEqual(soul.fill(soul.read_full(workdir=self.work)), soul.MAX_SOUL_CHARS)

    def test_replace_over_ceiling_is_refused(self):
        soul.ensure_initial(workdir=self.work)
        before = soul.read_full(workdir=self.work)
        dispatcher = self._dispatcher([])
        result = dispatcher.run(
            "soul",
            # Длину берём от лимита: «Я Кара. » × 1200 = 9 600 знаков и после
            # удвоения потолка перестало быть перебором (18.11.2026).
            {"action": "replace", "text": "# Душа\n\n"
             + "Я Кара. " * (soul.MAX_SOUL_CHARS // 8 + 50)},
        )
        self.assertIn("replace", result)
        self.assertEqual(soul.read_full(workdir=self.work), before, "файл всё-таки изменился")

    def test_unknown_action_is_honest(self):
        result = self.kara.soul_tool({"action": "телепорт"})
        self.assertIn("add", result)

    def test_tool_is_registered(self):
        from core.tools.registry import MODE_SANDBOX, REGISTRY

        soul.register_soul(self.kara.soul_tool)
        spec = REGISTRY.get("soul")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.mode, MODE_SANDBOX)
        self.assertIn("add", spec.parameters["properties"]["action"]["description"])

    def _dispatcher(self, asked):
        """Диспетчер с НАШИМ обработчиком души.

        Реестр инструментов глобальный, а `register_soul` идемпотентен — в наборе
        тестов «soul» может быть уже зарегистрирован другим экземпляром Kara.
        Поэтому подменяем обработчик в копии реестра: проверяем именно свой путь.
        """
        import dataclasses

        from core.tools import register_builtin
        from core.tools.dispatch import Dispatcher, ToolContext
        from core.tools.registry import REGISTRY

        register_builtin()
        soul.register_soul(self.kara.soul_tool)
        spec = REGISTRY.get("soul")
        own = dataclasses.replace(spec, handler=self.kara.soul_tool)
        patch = mock.patch.dict(REGISTRY._items, {"soul": own})
        patch.start()
        self.addCleanup(patch.stop)
        ctx = ToolContext(
            workdir=self.work,
            mode="sandbox",
            confirm=lambda text, kind: asked.append(kind) or True,
        )
        return Dispatcher(ctx)


if __name__ == "__main__":
    unittest.main()
