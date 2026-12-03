"""Реестр инструментов Кары: одно описание на инструмент, схема — автоматически.

Зачем: раньше каждый инструмент описывался в двух местах (список `TOOLS` в llm.py и
обработчик в main.py), и добавление нового требовало правок в нескольких файлах и в
промпте. Теперь инструмент регистрируется один раз — описанием `ToolSpec`, — а схема
для модели, список для промпта и запись в журнал делаются из него.

Границы доступа задаются ЗДЕСЬ ЖЕ (минимальный режим и признак разрушительности),
чтобы их нельзя было «забыть» в обработчике: диспетчер проверяет их до вызова.
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

#: Режимы доступа. Переключает ТОЛЬКО пользователь (настройки/трей), не ассистент.
#: Чтение свободно во всех режимах — режим говорит про ЗАПИСЬ (владелец 14.11.2026).
MODE_READ = "read"  # только чтение (запись запрещена совсем)
MODE_SANDBOX = "sandbox"  # запись в рабочей папке; вне — по разрешению человека
MODE_WORKDIR = "workdir"  # запись в рабочей папке + полный набор инструментов

MODE_ORDER = {MODE_READ: 0, MODE_SANDBOX: 1, MODE_WORKDIR: 2}

MODE_TITLES = {
    MODE_READ: "только чтение (писать нельзя)",
    MODE_SANDBOX: "запись в рабочую папку (вне — с разрешения)",
    MODE_WORKDIR: "работа с файлами: чтение везде, запись в рабочую папку",
}


class ToolError(RuntimeError):
    """Отказ инструмента, который видит модель (текстом, без трейсбека)."""


@dataclass(frozen=True)
class ToolSpec:
    """Описание одного инструмента.

    * ``name`` — как инструмент зовётся моделью;
    * ``description`` — человекочитаемое описание, идёт и модели, и в документацию;
    * ``parameters`` — JSON-схема параметров (как в OpenAI tools);
    * ``handler`` — вызывается как ``handler(args, ctx)`` и возвращает строку;
    * ``mode`` — минимальный режим доступа (MODE_READ по умолчанию);
    * ``requires_confirm`` — спрашивать пользователя ВСЕГДА (разрушительное);
    * ``destructive`` — может изменить/удалить данные (для журнала и политики);
    * ``timeout`` / ``max_output`` — потолки конкретного вызова;
    * ``category`` — группа для документации и журнала.
    """

    name: str
    description: str
    parameters: dict
    handler: Callable
    mode: str = MODE_READ
    requires_confirm: bool = False
    #: Имя настройки, которая может отключить вопрос (False — не спрашивать).
    #: Нужно для «разрешать сразу»: у одного человека вопрос есть, у другого нет.
    confirm_setting: str = ""
    destructive: bool = False
    timeout: float = 30.0
    max_output: int = 4000
    category: str = "general"
    examples: tuple = field(default_factory=tuple)

    def schema(self) -> dict:
        """Форма для модели (OpenAI tools)."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class Registry:
    """Хранилище инструментов: имя → описание."""

    def __init__(self):
        self._items: Dict[str, ToolSpec] = {}
        self._frozen = False

    def register(self, spec: ToolSpec) -> ToolSpec:
        if self._frozen:
            raise ToolError("Реестр инструментов уже заморожен (идёт работа)")
        if not spec.name or not callable(spec.handler):
            raise ToolError("У инструмента должно быть имя и обработчик")
        if spec.name in self._items:
            raise ToolError("Инструмент %r уже зарегистрирован" % spec.name)
        if spec.mode not in MODE_ORDER:
            raise ToolError("Неизвестный режим доступа: %r" % spec.mode)
        self._items[spec.name] = spec
        return spec

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._items.get(name)

    def has(self, name: str) -> bool:
        """Есть ли такой инструмент (проверка без исключения)."""
        return name in self._items

    def unregister(self, name: str) -> bool:
        """Снимает инструмент с регистрации; True — если он там был.

        Нужен загрузчику плагинов для отката: если плагин упал на середине,
        его частичные регистрации не должны остаться в реестре.
        """
        if self._frozen:
            raise ToolError("Реестр инструментов уже заморожен (идёт работа)")
        return self._items.pop(name, None) is not None

    def names(self) -> List[str]:
        return sorted(self._items)

    def all(self) -> List[ToolSpec]:
        return [self._items[name] for name in self.names()]

    def schemas(self, allowed: Optional[set] = None) -> list:
        """Схемы для модели; `allowed` ограничивает набор (например, у субагента)."""
        items = self.all() if allowed is None else [self._items[n] for n in self.names() if n in allowed]
        return [spec.schema() for spec in items]

    def summary(self) -> str:
        """Короткий список «что я умею» для промпта — собирается автоматически."""
        lines = []
        for spec in self.all():
            lines.append("- %s (%s): %s" % (spec.name, spec.category, spec.description.split(".")[0]))
        return "\n".join(lines)

    def freeze(self) -> None:
        """После загрузки плагинов реестр закрывается: менять состав на ходу нельзя."""
        self._frozen = True


#: Единственный реестр приложения.
REGISTRY = Registry()


def register(spec: ToolSpec) -> ToolSpec:
    return REGISTRY.register(spec)


def tool(name: str, description: str, parameters: dict, **kwargs):
    """Декоратор: `@tool(...)` над функцией-обработчиком."""

    def wrapper(func):
        register(ToolSpec(name=name, description=description, parameters=parameters, handler=func, **kwargs))
        return func

    return wrapper
