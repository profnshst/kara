"""Разбор minidump без отладчика: где упало и в каком модуле стек.

Зачем: у pythonw.exe нет консоли, а нативный крах (например, в PortAudio) не
оставляет ни трейсбека, ни записи в логе. Windows кладёт дампы в
%LOCALAPPDATA%\\CrashDumps, и этот скрипт показывает по ним:
  * код исключения и адрес (с привязкой к модулю);
  * упавший поток и его стек, сопоставленный с загруженными модулями
    (грубый стек: адреса возврата; без символов, но видно, кто виноват).

Запуск:
    .\\.venv\\Scripts\\python.exe scripts\\analyze_crash_dump.py <файл.dmp> [--top N]
    .\\.venv\\Scripts\\python.exe scripts\\analyze_crash_dump.py --list
"""

import argparse
import collections
import re
import struct
from pathlib import Path

#: Модули, которые обычно и есть виновники (звук, TLS, сеть, модель).
INTERESTING = re.compile(
    r"portaudio|cffi|winmm|libcrypto|_ssl|asyncio|socket|select|ctypes|threading|"
    r"rpcrt4|av\.dll|ctranslate|onnxruntime|sounddevice|sndfile|python3",
    re.I,
)

CRASH_DIR = Path.home() / "AppData" / "Local" / "CrashDumps"


class Dump:
    def __init__(self, path: Path):
        self.path = path
        self.data = path.read_bytes()
        if self.data[:4] != b"MDMP":
            raise ValueError("это не minidump")
        self.modules = []          # (base, size, name)
        self.streams = {}
        self._read_directory()
        self._read_modules()

    # --- низкоуровневые чтения -------------------------------------------
    def u32(self, off: int) -> int:
        return struct.unpack_from("<I", self.data, off)[0]

    def u64(self, off: int) -> int:
        return struct.unpack_from("<Q", self.data, off)[0]

    def utf16(self, off: int) -> str:
        length = self.u32(off)
        return self.data[off + 4 : off + 4 + length].decode("utf-16-le", "replace")

    def module_of(self, address: int):
        for base, size, name in self.modules:
            if base <= address < base + size:
                return "%s+0x%x" % (name.split("\\")[-1], address - base)
        return None

    def _read_directory(self) -> None:
        count, rva = self.u32(8), self.u32(12)
        for i in range(count):
            stype, size, stream_rva = struct.unpack_from("<III", self.data, rva + i * 12)
            self.streams[stype] = (size, stream_rva)

    def _read_modules(self) -> None:
        if 4 not in self.streams:
            return
        _, rva = self.streams[4]
        for index in range(self.u32(rva)):
            off = rva + 4 + index * 108
            self.modules.append((self.u64(off), self.u32(off + 8), self.utf16(self.u32(off + 20))))

    # --- данные -----------------------------------------------------------
    def exception(self):
        _, rva = self.streams[6]
        return {
            "thread_id": self.u32(rva),
            "code": self.u32(rva + 8),
            "address": self.u64(rva + 24),
            "context_rva": self.u32(rva + 164),
        }

    def stack_of(self, thread_id: int):
        _, rva = self.streams[3]
        for index in range(self.u32(rva)):
            off = rva + 4 + index * 48
            if self.u32(off) == thread_id:
                return self.u64(off + 24), self.u32(off + 32), self.u32(off + 36)
        return None

    def thread_count(self) -> int:
        _, rva = self.streams[3]
        return self.u32(rva)

    def frames(self, start: int, size: int, stack_rva: int, limit: int = 200):
        result = []
        for offset in range(0, min(size, 64 * 1024) - 8, 8):
            value = self.u64(stack_rva + offset)
            name = self.module_of(value)
            if name:
                result.append((offset, value, name))
                if len(result) >= limit:
                    break
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Разбор minidump")
    parser.add_argument("dump", nargs="?", help="файл .dmp")
    parser.add_argument("--list", action="store_true", help="показать свежие дампы")
    parser.add_argument("--top", type=int, default=25, help="сколько свежих кадров показать")
    args = parser.parse_args()

    if args.list or not args.dump:
        if not CRASH_DIR.is_dir():
            print("нет каталога %s" % CRASH_DIR)
            return 0
        for item in sorted(CRASH_DIR.glob("*.dmp"), key=lambda p: p.stat().st_mtime, reverse=True)[:10]:
            print("  %.1f МБ  %s  %s" % (item.stat().st_size / 1048576,
                                         item.stat().st_mtime, item.name))
        return 0

    dump = Dump(Path(args.dump))
    exc = dump.exception()
    print("файл            : %s (%.1f МБ)" % (dump.path, len(dump.data) / 1048576))
    print("модулей в дампе : %d, потоков: %d" % (len(dump.modules), dump.thread_count()))
    print("код исключения  : 0x%08X" % exc["code"])
    print("адрес           : 0x%016X -> %s" % (exc["address"], dump.module_of(exc["address"]) or "вне модулей"))

    stack = dump.stack_of(exc["thread_id"])
    if not stack:
        print("стек упавшего потока не найден")
        return 1
    start, size, stack_rva = stack
    rsp = dump.u64(exc["context_rva"] + 0x98)
    rip = dump.u64(exc["context_rva"] + 0xF8)
    print("упавший поток   : %d, RSP=0x%X RIP=0x%X -> %s"
          % (exc["thread_id"], rsp, rip, dump.module_of(rip) or "вне модулей"))

    frames = dump.frames(start, size, stack_rva)
    counter = collections.Counter(name.split("+")[0] for _, _, name in frames)
    # Только ASCII: консоль Windows может быть в cp1251 и упасть на «×».
    print("\nмодули в стеке  : %s" % ", ".join("%s x%d" % (n, c) for n, c in counter.most_common(10)))
    print("\nсвежие кадры (ближе к месту падения):")
    for offset, _value, name in frames[: args.top]:
        mark = "  <-- интересный" if INTERESTING.search(name) else ""
        print("  +0x%05x  %s%s" % (offset, name, mark))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
