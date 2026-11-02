"""Хранение API-ключа через Windows DPAPI (CryptProtectData).

Ключ шифруется для текущего пользователя Windows и лежит в
%LOCALAPPDATA%\\Kara\\key.bin. Открытого текста ключа на диске не остаётся.

Порядок поиска ключа (см. apikey.read_key):
    1. DPAPI-файл;
    2. переменная окружения ZVENOAI_API_KEY (в том числе загруженная из .env);
    3. legacy-значение из .env.
"""

import ctypes
import ctypes.wintypes as wt
import os

from . import paths

KEY_FILE = "key.bin"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _make_blob(data: bytes) -> "_Blob":
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))


def available() -> bool:
    return os.name == "nt"


def _crypt(data: bytes, protect: bool) -> bytes:
    if not available():
        raise OSError("DPAPI доступен только в Windows")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    blob_in = _make_blob(data)
    blob_out = _Blob()
    proto = [
        ctypes.POINTER(_Blob),          # pDataIn
        wt.LPCWSTR,                      # szDataDescr / ppszDataDescr
        ctypes.POINTER(_Blob),           # pOptionalEntropy
        ctypes.c_void_p,                 # pvReserved
        ctypes.c_void_p,                 # pPromptStruct
        wt.DWORD,                        # dwFlags
        ctypes.POINTER(_Blob),           # pDataOut
    ]
    func = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    func.argtypes = proto
    func.restype = wt.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    ok = func(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI: код ошибки %d" % ctypes.get_last_error())
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def key_path():
    return paths.DATA_DIR / KEY_FILE


def store_key(key: str) -> None:
    """Шифрует и атомарно сохраняет ключ."""
    paths.ensure_dirs()
    target = key_path()
    temp = target.with_name(target.name + ".tmp")
    temp.write_bytes(_crypt(key.encode("utf-8"), True))
    os.replace(temp, target)


def load_key() -> str:
    """Возвращает расшифрованный ключ или пустую строку."""
    try:
        raw = key_path().read_bytes()
    except OSError:
        return ""
    try:
        return _crypt(raw, False).decode("utf-8", "replace")
    except OSError:
        return ""


def clear_key() -> None:
    try:
        key_path().unlink()
    except OSError:
        pass
