"""Сторож: в core/*.py не должно быть обращений к несуществующим именам.

Какой дефект ловит
------------------
Инструмент ссылался на несуществующее имя ``PDF_EXTS`` в ветке, которую тесты
не задевали: ветка вызывалась в живом ходе и падала, а набор оставался зелёным —
падение дожило до живой проверки владельца (27.11.2026, task-93). Обычные тесты
такую ветку просто не выполняют. Этот сторож смотрит на ИСХОДНИКИ: если функция
обращается к имени, которого нет ни в модуле, ни среди builtins, ни среди
импортов, — тест падает до запуска Кары.

Почему symtable, а не ast
-------------------------
``symtable`` даёт области видимости: имя, объявленное локально, в параметрах или
импортом, «внешним» не считается. Остаются ровно те обращения, которые Python
будет искать в globals и не найдёт (опечатка, переименование, забытый импорт).

Границы применимости
--------------------
Динамика вне области: ``getattr(module, "имя")``, ``globals()["имя"]``,
``setattr`` — их статически не видно. Сторож ловит именно опечатки и забытые
импорты, то есть класс PDF_EXTS, а не все мыслимые способы ошибиться.
"""

import builtins
import pathlib
import symtable
import tempfile
import unittest

CORE = pathlib.Path(__file__).resolve().parents[1] / "core"

#: Имена, которые Python подставляет в модуль сам, — их не объявляют руками.
ALLOWED = frozenset({
    "__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__",
    "__builtins__", "__annotations__", "__debug__", "__cached__",
})


def undefined_names(path: pathlib.Path) -> list:
    """(файл, функция, имя, строка) для обращений к именам, которых нет."""
    source = path.read_text(encoding="utf-8")
    top = symtable.symtable(source, str(path), "exec")
    module_names = set(top.get_identifiers())
    found = []

    def walk(table) -> None:
        for child in table.get_children():
            if child.get_type() == "function":
                for symbol in child.get_symbols():
                    name = symbol.get_name()
                    if (symbol.is_referenced()
                            and not symbol.is_assigned()
                            and not symbol.is_parameter()
                            and not symbol.is_imported()
                            and not symbol.is_local()
                            and not symbol.is_free()
                            and name not in module_names
                            and name not in ALLOWED
                            and not hasattr(builtins, name)):
                        found.append((path.name, child.get_name(), name, child.get_lineno()))
            walk(child)

    walk(top)
    return found


class SourceHygieneTests(unittest.TestCase):
    def test_no_undefined_names_in_core(self):
        """Ни один модуль ядра не обращается к несуществующему имени."""
        problems = []
        for path in sorted(CORE.rglob("*.py")):
            problems.extend(undefined_names(path))
        self.assertEqual(
            problems, [],
            "обращения к несуществующим именам (ловим класс PDF_EXTS): %s" % problems[:8],
        )

    def test_scanner_notices_undefined_name(self):
        """Сторож проверяется сам: на подделанном модуле он обязан упасть.

        Без этой проверки тест выше мог бы «зеленеть» просто потому, что
        сканер ничего не находит в принципе.
        """
        with tempfile.TemporaryDirectory(prefix="kara_hygiene_") as folder:
            broken = pathlib.Path(folder) / "broken_module.py"
            broken.write_text(
                "import os\n\n\n"
                "def convert(path):\n"
                "    return open(path, PDF_EXTS)\n",
                encoding="utf-8",
            )
            found = undefined_names(broken)
            self.assertTrue(found, "сканер не заметил несуществующее имя")
            names = [item[2] for item in found]
            self.assertIn("PDF_EXTS", names)
            self.assertNotIn("open", names, "builtins не должны считаться ошибкой")
            self.assertNotIn("os", names, "импортированное имя не должно считаться ошибкой")

    def test_scanner_accepts_correct_module(self):
        """Обратная сторона: корректный модуль не даёт ложных срабатываний."""
        with tempfile.TemporaryDirectory(prefix="kara_hygiene_") as folder:
            good = pathlib.Path(folder) / "good_module.py"
            good.write_text(
                "import os\n\nCONST = 1\n\n\n"
                "def run(path):\n"
                "    local = os.path.join(path, 'x')\n"
                "    return local + str(CONST) + str(len(path))\n",
                encoding="utf-8",
            )
            self.assertEqual(undefined_names(good), [])


if __name__ == "__main__":
    unittest.main()
