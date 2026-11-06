"""Загрузчик плагинов Кары: новый инструмент — файлом, без правок ядра.

Плагин — это обычный python-файл в каталоге плагинов (по умолчанию
``%LOCALAPPDATA%\\Kara\\plugins``, см. ``paths.DATA_DIR``). При старте ядро
импортирует каждый файл, а плагин регистрирует свои инструменты через
существующий реестр::

    # Kara/plugins/weather.py
    from core.tools.registry import ToolSpec, register, MODE_READ

    def forecast(args, ctx):
        return "Завтра солнце."

    register(ToolSpec(
        name="weather_forecast",
        description="Прогноз погоды на завтра.",
        parameters={"type": "object", "properties": {}},
        handler=forecast,
        mode=MODE_READ,
        category="plugins",
    ))

ВНИМАНИЕ: ПЛАГИНЫ — ЭТО КОД С ПРАВАМИ КАРЫ. Файл из каталога плагинов
исполняется в том же процессе, что и ядро: он видит файлы, рабочую папку, сеть и
всё, что есть в памяти. Каталог плагинов нужно открывать только своим — чужой
файл там равносилен запуску чужой программы. Загрузчик при этом:

* не качает и не исполняет ничего из интернета;
* не читает файлы за пределами каталога плагинов (в том числе через симлинки:
  путь после разворота обязан остаться внутри каталога);
* изолирует ошибки: один сломанный плагин не мешает остальным и не роняет ядро;
* не даёт плагину перекрыть уже зарегистрированный инструмент — кто зарегистрирован
  раньше, тот и побеждает; плагину в лог уходит отказ;
* при падении плагина на середине откатывает его частичные регистрации.

Регистрация инструментов — через ``core.tools.registry``; после загрузки ядро
может (и по плану docs/TOOLS.md должно) вызвать ``REGISTRY.freeze()``, чтобы
состав инструментов больше не менялся.
"""

import importlib.util
import itertools
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from .. import log
from . import registry as registry_module

_log = log.get("kara.tools.plugins")

#: Имя каталога плагинов внутри каталога данных Кары.
PLUGIN_DIR_NAME = "plugins"
#: Плагин — python-файл.
PLUGIN_SUFFIX = ".py"
#: Префикс имени модуля: плагин не должен затирать чужие модули в sys.modules.
MODULE_PREFIX = "kara_plugin_"
#: Файл плагина больше этого не грузим (защита от «случайно гигабайт»).
MAX_PLUGIN_BYTES = 256 * 1024
#: Файлы, которые не считаем плагинами (служебные, скрытые, «__init__»).
SKIP_PREFIXES = ("_", ".")

_UNSAFE_IN_NAME = re.compile(r"[^0-9a-zA-Z_]+")


@dataclass
class PluginRecord:
    """Что получилось с одним плагином (для describe и лога)."""

    name: str
    path: str
    tools: tuple = field(default_factory=tuple)
    error: str = ""

    @property
    def loaded(self) -> bool:
        return not self.error


#: Накопленный итог загрузок в этом процессе (для describe()).
_LOADED: List[PluginRecord] = []
#: Уже импортированные файлы: повторный вызов load_plugins их не трогает.
_LOADED_PATHS: set = set()
#: Счётчик имён модулей: уникальность внутри процесса без хешей и рандома.
_MODULE_SEQ = itertools.count(1)


def plugin_dir(directory=None) -> Path:
    """Каталог плагинов: явный или по умолчанию (в каталоге данных Кары)."""
    if directory is not None and str(directory).strip():
        return Path(str(directory))
    from .. import paths

    return Path(paths.DATA_DIR) / PLUGIN_DIR_NAME


def load_plugins(directory=None) -> list:
    """Импортирует плагины из каталога. Возвращает имена подключённых плагинов.

    Никогда не бросает: нет каталога — пустой список и тишина; сломанный
    плагин — предупреждение в лог, остальные загружаются.
    """
    connected: List[str] = []
    try:
        folder = plugin_dir(directory)
        files = _scan(folder)
    except Exception as e:  # noqa: BLE001 — загрузчик не имеет права падать
        _log.warning("Каталог плагинов не читается: %s", e.__class__.__name__)
        return connected
    for path in files:
        key = _key(path)
        if key in _LOADED_PATHS:
            continue
        record = _load_one(path)
        _LOADED.append(record)
        _LOADED_PATHS.add(key)
        if record.loaded:
            connected.append(record.name)
            _log.info(
                "Плагин %s подключён%s",
                record.name,
                (": инструменты " + ", ".join(record.tools)) if record.tools else " (без инструментов)",
            )
        else:
            _log.warning("Плагин %s не подключён: %s", record.name, record.error)
    return connected


def describe() -> str:
    """Человеческий список плагинов для трея/журнала (не путать с ошибкой)."""
    if not _LOADED:
        return "Плагинов нет."
    good = [record for record in _LOADED if record.loaded]
    lines = ["Плагинов подключено: %d." % len(good)]
    for record in _LOADED:
        if not record.loaded:
            lines.append("- %s — ошибка: %s" % (record.name, record.error))
        elif record.tools:
            lines.append("- %s — инструменты: %s" % (record.name, ", ".join(record.tools)))
        else:
            lines.append("- %s — без инструментов" % record.name)
    return "\n".join(lines)


# --- внутреннее -------------------------------------------------------------


def _registry():
    """Реестр берём в момент вызова: тесты подменяют registry.REGISTRY."""
    return registry_module.REGISTRY


def _key(path: Path) -> str:
    try:
        return str(path.resolve()).lower()
    except OSError:
        return str(path).lower()


def _scan(folder: Path) -> list:
    """Файлы-плагины каталога: только прямые потомки и только внутри каталога."""
    try:
        if not folder.is_dir():
            return []
        root = folder.resolve()
    except OSError:
        return []
    try:
        entries = sorted(folder.iterdir(), key=lambda item: item.name.lower())
    except OSError as e:
        _log.warning("Каталог плагинов не открывается: %s", e.__class__.__name__)
        return []
    files = []
    for entry in entries:
        name = entry.name
        if name.startswith(SKIP_PREFIXES) or not name.lower().endswith(PLUGIN_SUFFIX):
            continue
        try:
            if not entry.is_file():
                continue
            resolved = entry.resolve()
        except OSError:
            continue
        if resolved.parent != root:
            # Симлинк/переход наружу: плагин обязан лежать в своём каталоге.
            _log.warning("Плагин %s пропущен: путь ведёт вне каталога плагинов", name)
            continue
        files.append(entry)
    return files


def _module_name(stem: str, path: Path) -> str:
    """Уникальное имя модуля: не затирает чужие записи в sys.modules."""
    safe = _UNSAFE_IN_NAME.sub("_", stem).strip("_") or "plugin"
    return "%s%s_%d" % (MODULE_PREFIX, safe[:40], next(_MODULE_SEQ))


def _load_one(path: Path) -> PluginRecord:
    try:
        size = path.stat().st_size
    except OSError as e:
        return PluginRecord(name=path.stem, path=str(path),
                            error="файл не читается (%s)" % e.__class__.__name__)
    if size > MAX_PLUGIN_BYTES:
        return PluginRecord(
            name=path.stem, path=str(path),
            error="файл слишком большой (%d байт, лимит %d)" % (size, MAX_PLUGIN_BYTES),
        )
    module_name = _module_name(path.stem, path)
    before = set(_registry().names())
    spec = None
    try:
        spec = importlib.util.spec_from_file_location(module_name, str(path))
        if spec is None or spec.loader is None:
            return PluginRecord(name=path.stem, path=str(path), error="не удалось подготовить импорт")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    except Exception as e:  # noqa: BLE001 — ошибка плагина не должна никого ронять
        _rollback(before)
        sys.modules.pop(module_name, None)
        return PluginRecord(name=path.stem, path=str(path),
                            error=_short(e))
    new_tools = tuple(sorted(set(_registry().names()) - before))
    if not new_tools:
        _log.warning("Плагин %s загружен, но не зарегистрировал ни одного инструмента", path.stem)
    return PluginRecord(name=path.stem, path=str(path), tools=new_tools)


def _rollback(before: set) -> None:
    """Снимает то, что плагин успел зарегистрировать до падения."""
    added = set(_registry().names()) - before
    for name in sorted(added):
        try:
            if _registry().unregister(name):
                _log.warning("Откатила регистрацию инструмента %r из упавшего плагина", name)
        except Exception as e:  # noqa: BLE001 — откат не должен мешать остальным
            _log.debug("Регистрацию %r снять не удалось: %s", name, e.__class__.__name__)


def _short(error) -> str:
    text = " ".join(str(error).split())
    return text[:200] if text else error.__class__.__name__
