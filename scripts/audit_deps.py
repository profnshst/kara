"""Аудит зависимостей Kara.

Что проверяет:
  1. все импорты в core/*.py и scripts/*.py: стандартная библиотека / своё / стороннее;
  2. для каждого стороннего модуля — какая поставка (distribution) его даёт;
  3. объявлен ли этот пакет в requirements.txt;
  4. есть ли он в комплектном Python стенда установщика (installer/stage/Kara/python)
     и совпадает ли версия с рабочим .venv;
  5. модули, которые импортируются, но не установлены (или наоборот).

Запуск:
    .\\.venv\\Scripts\\python.exe scripts\\audit_deps.py [--stage <путь к python стенда>]
Код возврата 1, если найдены проблемы.
"""

import argparse
import ast
import importlib.metadata as md
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "core"
SCRIPTS = ROOT / "scripts"
REQUIREMENTS = ROOT / "requirements.txt"
DEFAULT_STAGE_PYTHON = ROOT / "installer" / "stage" / "Kara" / "python"

# Импорты, которые не являются внешними зависимостями.
LOCAL_PREFIXES = ("core",)


def parse_imports(path: Path) -> set:
    """Верхнеуровневые имена модулей, которые импортирует файл."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # относительный импорт внутри пакета
                continue
            if node.module:
                names.add(node.module.split(".")[0])
    return names


def declared_requirements() -> dict:
    """requirements.txt -> {нормализованное имя: версия или None}."""
    declared = {}
    if not REQUIREMENTS.exists():
        return declared
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([A-Za-z0-9._-]+)\s*(?:==\s*([^\s;#]+))?", line)
        if match:
            declared[normalize(match.group(1))] = match.group(2)
    return declared


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def stage_versions(stage_python: Path) -> dict:
    """Версии поставок в комплектном Python стенда (по каталогам *.dist-info)."""
    versions = {}
    site = stage_python / "Lib" / "site-packages"
    if not site.is_dir():
        return versions
    for entry in site.glob("*.dist-info"):
        stem = entry.name[: -len(".dist-info")]
        if "-" not in stem:
            continue
        name, _, version = stem.rpartition("-")
        versions[normalize(name)] = version
    return versions


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", default=str(DEFAULT_STAGE_PYTHON))
    args = parser.parse_args()
    stage_python = Path(args.stage)

    module_to_dists = {}
    for module, dists in md.packages_distributions().items():
        module_to_dists[module] = dists

    files = sorted(list(CORE.glob("*.py")) + [p for p in SCRIPTS.glob("*.py")])
    stdlib = set(sys.stdlib_module_names)
    external = {}   # модуль -> набор файлов
    for path in files:
        for name in parse_imports(path):
            if name in stdlib or name in LOCAL_PREFIXES:
                continue
            if name in module_to_dists or True:
                external.setdefault(name, set()).add(path.name)

    declared = declared_requirements()
    stage = stage_versions(stage_python)

    print("== импорты вне стандартной библиотеки ==")
    problems = []
    used_dists = {}
    for module in sorted(external):
        dists = module_to_dists.get(module, [])
        where = ", ".join(sorted(external[module]))
        if not dists:
            # Модуль не принадлежит ни одной установленной поставке.
            print("  %-14s <- %-28s ПОСТАВКА НЕ НАЙДЕНА (не установлен?)" % (module, where))
            problems.append("модуль %s импортируется, но не установлен" % module)
            continue
        for dist in dists:
            used_dists.setdefault(normalize(dist), module)
        shown = ", ".join(sorted(dists))
        try:
            version = md.version(dists[0])
        except Exception:
            version = "?"
        print("  %-14s <- %-28s %s %s" % (module, where, shown, version))

    print("\n== объявлено в requirements.txt ==")
    for dist, module in sorted(used_dists.items()):
        declared_version = declared.get(dist)
        if declared_version is None:
            # Пакет мог быть объявлен под другим именем (например, Pillow для PIL).
            problems.append("не объявлен в requirements.txt: %s (нужен для %s)" % (dist, module))
            print("  %-24s НЕТ В requirements.txt (модуль %s)" % (dist, module))
        else:
            actual = None
            try:
                actual = md.version(dist)
            except Exception:
                pass
            mark = "" if (declared_version is None or declared_version == actual) else "  <-- версия в requirements %s, установлена %s" % (declared_version, actual)
            print("  %-24s %s%s" % (dist, declared_version, mark))

    if declared:
        print("\n== объявлено, но не используется в коде ==")
        for dist in sorted(declared):
            if dist not in used_dists:
                print("  %-24s (возможно, нужен транзитивно)" % dist)

    print("\n== комплектный Python стенда: %s ==" % stage_python)
    if not stage:
        print("  стенд не найден — пропускаю проверку поставки")
    else:
        for dist, module in sorted(used_dists.items()):
            have = stage.get(dist)
            if have is None:
                problems.append("нет в комплектном Python стенда: %s (нужен для %s)" % (dist, module))
                print("  %-24s ОТСУТСТВУЕТ (нужен для %s)" % (dist, module))
            else:
                try:
                    venv_version = md.version(dist)
                except Exception:
                    venv_version = "?"
                mark = "" if have == venv_version else "  <-- в .venv %s" % venv_version
                print("  %-24s %s%s" % (dist, have, mark))

    print("\n== итог ==")
    if problems:
        for problem in problems:
            print("  ПРОБЛЕМА: %s" % problem)
        return 1
    print("  проблем не найдено")
    return 0


if __name__ == "__main__":
    sys.exit(main())
