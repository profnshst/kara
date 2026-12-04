"""Пакет инструментов Кары: реестр, диспетчер, границы доступа, журнал.

Состав:
* ``registry`` — что за инструмент (описание, схема, обработчик, требуемый режим);
* ``dispatch`` — единственная дорога от модели к исполнителям (режимы, лимиты,
  подтверждения, журнал, аварийный стоп);
* ``guard`` — проверки путей и команд (пишет core-security);
* ``journal`` — читаемый журнал действий и копии для отката (пишет core-runtime);
* ``builtin`` — инструменты этапа 1: run_command, read_file, write_file, list_dir.

Порядок регистрации: инструменты описываются здесь, а схемы для модели собираются
из реестра — новый инструмент не требует правок промпта.
"""

from .builtin import register_builtin  # noqa: F401,E402 — регистрация инструментов этапа 1
from .sources import register_sources  # noqa: F401,E402 — «где это написано?» (task-118)
from .office_live import register_live_office  # noqa: F401,E402 — работа в открытом Word/Excel
from .harness_tool import register_harness  # noqa: F401,E402 — сложные задачи движку Harness
from .registry import (  # noqa: F401
    MODE_ORDER,
    MODE_READ,
    MODE_SANDBOX,
    MODE_TITLES,
    MODE_WORKDIR,
    REGISTRY,
    Registry,
    ToolError,
    ToolSpec,
    register,
    tool,
)

__all__ = [
    "MODE_ORDER",
    "MODE_READ",
    "MODE_SANDBOX",
    "MODE_TITLES",
    "MODE_WORKDIR",
    "REGISTRY",
    "Registry",
    "ToolError",
    "ToolSpec",
    "register",
    "tool",
]
