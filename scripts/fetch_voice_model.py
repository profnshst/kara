"""Получение файла модели распознавания говорящего (ONNX) на машине сборки.

Зачем отдельный скрипт
----------------------
Файл модели весит десятки мегабайт и в репозиторий не коммитится (см.
``.gitignore``). Чтобы у сборки и у разработчика получалась **одна и та же**
модель, её контрольная сумма закреплена в манифесте ``voice/model.json``
(маленький файл, он как раз коммитится).

Два режима:

* ``--from-file <путь>`` — взять уже экспортированный локально файл
  (см. ``scripts/export_voice_model.py``), проверить/записать сумму в манифест;
* без аргументов — скачать модель по адресу из манифеста и сверить SHA256 и
  размер. Несовпадение — жёсткая ошибка: подменённая модель не должна попасть
  ни в сборку, ни в работу Кары (голос — биометрия).

Куда кладётся
-------------
По умолчанию — в каталог данных Кары (``%LOCALAPPDATA%\\Kara\\voice``), откуда
его берёт движок. Для сборки указывайте ``--out F:\\Кара\\voice\\ecapa.onnx``:
этот файл build.ps1 кладёт в стенд.

Сеть нужна только этому скрипту на машине сборки. Само ядро Кары сеть для
распознавания говорящего не использует вообще.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MANIFEST = PROJECT_ROOT / "voice" / "model.json"
DEFAULT_NAME = "ecapa.onnx"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def read_manifest() -> dict:
    if not MANIFEST.is_file():
        raise SystemExit(
            "Нет манифеста %s. Сначала экспортируйте модель и запишите манифест:\n"
            "  .build-voice\\Scripts\\python.exe scripts\\export_voice_model.py\n"
            "  .venv\\Scripts\\python.exe scripts\\fetch_voice_model.py --from-file voice\\%s --write-manifest"
            % (MANIFEST, DEFAULT_NAME)
        )
    try:
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit("Манифест модели не читается: %s" % exc)


def write_manifest(data: dict) -> None:
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("Манифест записан: %s" % MANIFEST)


def default_target() -> Path:
    try:
        sys.path.insert(0, str(PROJECT_ROOT))
        from core import paths

        return Path(paths.DATA_DIR) / "voice" / DEFAULT_NAME
    except Exception:  # noqa: BLE001 — без ядра тоже должны уметь скачать
        return Path.home() / "AppData" / "Local" / "Kara" / "voice" / DEFAULT_NAME


def verify(path: Path, expected_hash: str = "", expected_size: int = 0) -> None:
    size = path.stat().st_size
    if expected_size and size != expected_size:
        raise SystemExit(
            "Размер модели не совпал: ожидали %d байт, получили %d." % (expected_size, size)
        )
    if expected_hash:
        got = sha256(path)
        if got != expected_hash.upper():
            raise SystemExit(
                "SHA256 модели не совпал:\n  ожидали %s\n  получили %s\n"
                "Файл не использую." % (expected_hash.upper(), got)
            )


def copy_from_file(source: Path, target: Path, manifest: dict, write: bool) -> int:
    if not source.is_file() or source.stat().st_size == 0:
        raise SystemExit("Файл модели не найден или пуст: %s" % source)
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() != target.resolve():
        shutil.copy2(source, target)
    size = target.stat().st_size
    digest = sha256(target)
    print("Модель: %s" % target)
    print("Размер: %.1f МБ" % (size / 1048576))
    print("SHA256: %s" % digest)
    if write:
        manifest.update({"file": target.name, "sha256": digest, "size": size})
        write_manifest(manifest)
    return 0


def download(url: str, target: Path, manifest: dict) -> int:
    if not url:
        raise SystemExit(
            "В манифесте нет адреса модели (поле url). Скачайте файл вручную и "
            "укажите --from-file, либо допишите url."
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".part")
    print("Скачиваю %s …" % url)
    try:
        with urllib.request.urlopen(url, timeout=60) as response, open(temp, "wb") as out:
            shutil.copyfileobj(response, out, length=1 << 20)
    except Exception as exc:  # noqa: BLE001 — понятная ошибка вместо трейсбека
        temp.unlink(missing_ok=True)
        raise SystemExit("Не удалось скачать модель: %s" % exc)
    verify(temp, manifest.get("sha256", ""), int(manifest.get("size") or 0))
    temp.replace(target)
    print("Готово: %s (%.1f МБ)" % (target, target.stat().st_size / 1048576))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Получить ONNX-модель голоса")
    parser.add_argument("--from-file", help="взять локально экспортированный файл")
    parser.add_argument("--out", help="куда положить модель (по умолчанию каталог данных)")
    parser.add_argument("--write-manifest", action="store_true", help="записать SHA256 и размер")
    parser.add_argument("--check", action="store_true", help="только проверить наличие и сумму")
    args = parser.parse_args(argv)

    try:
        manifest = read_manifest()
    except SystemExit:
        manifest = {}
    target = Path(args.out) if args.out else default_target()

    if args.check:
        if not target.is_file():
            raise SystemExit("Модели нет: %s" % target)
        verify(target, manifest.get("sha256", ""), int(manifest.get("size") or 0))
        print("Модель на месте и совпадает по сумме: %s" % target)
        return 0

    if args.from_file:
        return copy_from_file(Path(args.from_file), target, manifest, args.write_manifest)
    return download(manifest.get("url", ""), target, manifest)


if __name__ == "__main__":
    raise SystemExit(main())
