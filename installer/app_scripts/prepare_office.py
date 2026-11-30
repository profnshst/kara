"""Предзагрузка локального офисного движка (≈300 МБ) при установке.

Зачем: движок скачивается при ПЕРВОМ обращении к Word/Excel, и это выглядело как
«Кара зависла» — живая жалоба владельца 30.11.2026: «тупит в Word и Excel».
Качаем заранее, чтобы первое «посчитай формулы» было мгновенным.

Запускает установщик (необязательная галочка). Отказ ничего не ломает: движок
скачается при первом обращении, как раньше. Ключ, память и настройки не трогаем.
"""

import pathlib
import sys

APP = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))


def main() -> int:
    try:
        from core import office
    except Exception as e:  # noqa: BLE001 — установка не должна падать из-за этого
        print("Офисный движок: модуль не поднялся (%s)." % e.__class__.__name__)
        return 1
    if office.runtime_ready():
        print("Офисный движок уже готов — качать нечего.")
        return 0
    print("Готовлю офисный движок (скачивание ~300 МБ, это один раз)…")
    try:
        path = office.download_runtime()
    except Exception as e:  # noqa: BLE001 — не ошибка установки
        print("Не удалось подготовить движок: %s" % e.__class__.__name__)
        print("Это не ошибка: движок скачается при первом обращении к Word/Excel.")
        return 1
    print("Офисный движок готов: %s" % path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
