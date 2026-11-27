"""Помощник установщика: положить API-ключ в DPAPI или удалить его.

Использование (ключ НИКОГДА не передаётся аргументом командной строки):
    python set_key.py "<путь к временному файлу с ключом>"   # сохранить и удалить файл
    python set_key.py --clear                               # удалить сохранённый ключ

Запускается с рабочим каталогом установленного приложения, чтобы был доступен пакет core.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import secret  # noqa: E402


def main(argv: list) -> int:
    if "--clear" in argv:
        secret.clear_key()
        return 0
    if len(argv) < 2:
        return 2
    source = Path(argv[1])
    try:
        key = source.read_text(encoding="utf-8").strip()
    except OSError:
        return 3
    if not key:
        return 4
    # Сохраняем ДО удаления исходника. Раньше удаление стояло в finally и при
    # сбое DPAPI ключ пропадал молча: мастер рапортовал «готово», а Кара потом
    # не отвечала, и ключ было уже неоткуда взять.
    try:
        secret.store_key(key)
    except Exception as exc:  # noqa: BLE001 — отказ должен дойти до установщика
        print("ключ не сохранён: %s" % exc.__class__.__name__, file=sys.stderr)
        return 5
    try:
        source.unlink()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
