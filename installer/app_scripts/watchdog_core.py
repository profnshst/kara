"""Сторож ядра Кары: поднимает его заново, если ядро упало, а окно живо.

Зачем нужен: крах в C-библиотеке (например, в звуковом стеке PortAudio) убивает
процесс целиком — окно остаётся на экране, но Кара не отвечает.

Почему на pythonw, а не на PowerShell: powershell.exe — консольная программа, и
любой её запуск создаёт окно консоли. В Windows 11 консоль отдаётся Windows
Terminal, а `-WindowStyle Hidden` её НЕ скрывает — рядом с Карой висело окно
«powershell.exe» (жалоба владельца 06.11.2026). У pythonw консоли нет вообще,
поэтому окно появиться не может.

Логика (та же, что была у скрипта):
* каждые ``--interval`` секунд проверяем, живо ли окно Кары: если закрылось —
  сторож завершается;
* если порт моста не отвечает (ядро ушло) — запускаем его заново;
* не больше ``--max-restarts`` перезапусков, иначе останавливаемся.
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

#: Как часто проверяем состояние.
INTERVAL = 5.0
#: Сколько ждём после перезапуска, прежде чем проверять снова.
WARMUP = 10.0
#: Сколько перезапусков допускаем за сеанс.
MAX_RESTARTS = 5
#: Первые полминуты не верим, что окна нет: лаунчер поднимает окно после ядра, и
#: на медленном старте сторож успевал решить «окно закрыто» и выйти (проверено
#: живьём 06.11.2026: запись «окно закрыто» через 5 с после запуска).
GRACE = 30.0
#: Столько проверок подряд без окна считаем реальным выходом пользователя.
MISSES_TO_EXIT = 3
#: Сколько ждём ответа порта.
PORT_TIMEOUT = 0.3


def logs_dir() -> Path:
    folder = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Kara" / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def write_log(text: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(logs_dir() / "watchdog.log", "a", encoding="utf-8") as handle:
            handle.write("%s %s\n" % (stamp, text))
    except OSError:
        pass


def port_alive(host: str, port: int) -> bool:
    """Отвечает ли мост ядра: это и есть признак живого ядра."""
    try:
        with socket.socket() as sock:
            sock.settimeout(PORT_TIMEOUT)
            return sock.connect_ex((host, port)) == 0
    except OSError:
        return False


def window_alive() -> bool:
    """Запущено ли окно Кары (Kara.exe)."""
    try:
        result = subprocess.run(
            ["tasklist", "/fi", "imagename eq Kara.exe", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:  # noqa: BLE001 — сбой проверки не повод выходить
        return True
    return "kara.exe" in (result.stdout or "").lower()


def start_core(root: Path, token: str, port: int) -> bool:
    """Поднимает ядро заново: pythonw, без окна, с логами в файлы."""
    pythonw = root / "python" / "pythonw.exe"
    if not pythonw.is_file():
        pythonw = root / "python" / "python.exe"
    if not pythonw.is_file():
        write_log("нет pythonw.exe — ядро поднять нечем")
        return False
    env = dict(os.environ)
    if token:
        env["KARA_BRIDGE_TOKEN"] = token
    env["KARA_BRIDGE_PORT"] = str(port)
    logs = logs_dir()
    try:
        with open(logs / "stdout.log", "a", encoding="utf-8") as out, open(
            logs / "stderr.log", "a", encoding="utf-8"
        ) as err:
            subprocess.Popen(
                [str(pythonw), "-u", "-m", "core.main"],
                cwd=str(root),
                env=env,
                stdout=out,
                stderr=err,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    except OSError as exc:
        write_log("ядро не запустилось: %s" % exc.__class__.__name__)
        return False
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Сторож ядра Кары")
    parser.add_argument("--root", required=True, help="папка установки Кары")
    parser.add_argument("--port", type=int, default=9876)
    parser.add_argument("--host", default="127.0.0.1")
    # Токен НЕ передаём аргументом командной строки: её видит любой процесс того
    # же пользователя (Get-CimInstance Win32_Process.CommandLine), а проект этот
    # токен в чужие глаза не отдаёт. Ядру он всё равно уходит через окружение —
    # берём его оттуда же и здесь.
    parser.add_argument("--token", default=os.environ.get("KARA_BRIDGE_TOKEN", ""))
    parser.add_argument("--interval", type=float, default=INTERVAL)
    parser.add_argument("--max-restarts", type=int, default=MAX_RESTARTS)
    parser.add_argument("--once", action="store_true", help="одна проверка (для тестов)")
    args = parser.parse_args(argv)

    root = Path(args.root)
    write_log("сторож запущен (root=%s, токен есть: %s)" % (root, bool(args.token)))
    restarts = 0
    missing = 0
    started = time.monotonic()
    while True:
        time.sleep(args.interval)
        # Признак жизни ядра — отвечающий порт моста. Окно проверяем вторым
        # признаком: в одном из живых запусков проверка окна через tasklist
        # ошибочно сказала «окна нет», и сторож уходил, оставив ядро без присмотра.
        if port_alive(args.host, args.port):
            missing = 0
            if args.once:
                return 0
            continue
        if not window_alive():
            missing += 1
            if time.monotonic() - started < GRACE or missing < MISSES_TO_EXIT:
                write_log("ни окна, ни ядра (проверка %d) — жду" % missing)
                continue
            write_log("окно закрыто и ядро не отвечает — сторож завершает работу")
            return 0
        # Окно живо, а ядро не отвечает — значит ядро упало: поднимаем заново.
        missing = 0
        if restarts >= args.max_restarts:
            write_log("ядро не поднимается после %d попыток — сторож останавливается" % restarts)
            return 1
        restarts += 1
        write_log("ядро не отвечает — перезапускаю (попытка %d из %d)" % (restarts, args.max_restarts))
        start_core(root, args.token, args.port)
        time.sleep(WARMUP)
        if args.once:
            return 0


if __name__ == "__main__":
    sys.exit(main())
