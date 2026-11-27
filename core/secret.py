"""Хранение API-ключа через Windows DPAPI (CryptProtectData).

Ключ шифруется для текущего пользователя Windows и лежит в
%LOCALAPPDATA%\\Kara\\key.bin. Открытого текста ключа на диске не остаётся.

Защита
------
Шифруем с постоянной энтропией Кары и флагом CRYPTPROTECT_UI_FORBIDDEN: без
энтропии тот же файл расшифровывался бы любым процессом этого пользователя
одним вызовом CryptUnprotectData (и без спроса). Старые файлы (до 1.12.44,
без энтропии) продолжаем читать: load_key_info() сначала пробует новый способ,
затем старый и при успехе сразу перешифровывает файл. Так ключ владельца не
теряется при обновлении.

Состояние ключа
---------------
``load_key_info()`` различает три случая: ключ прочитан, файла нет и файл есть,
но не расшифровался (повреждён или зашифрован другим пользователем).
``load_key()`` оставлен для прежних вызовов: он возвращает пустую строку в обоих
неудачных случаях.

Кэш
---
Успешно расшифрованный ключ держим в памяти, пока файл на диске не изменился:
иначе DPAPI вызывался бы на каждый read_key() (в том числе на каждого субагента).

Порядок поиска ключа (см. apikey.read_key):
    1. DPAPI-файл;
    2. переменная окружения ZVENOAI_API_KEY (в том числе загруженная из .env);
    3. legacy-значение из .env.
"""

import ctypes
import ctypes.wintypes as wt
import os

from . import log, paths

_log = log.get("kara.secret")

KEY_FILE = "key.bin"

#: Постоянная энтропия Кары: файл нельзя расшифровать «просто вызовом»
#: CryptUnprotectData из постороннего приложения, не знающего эту строку.
ENTROPY = b"Kara/DPAPI/key/v1"
#: Не показывать окна ввода пароля DPAPI: расшифровка должна быть тихой.
CRYPTPROTECT_UI_FORBIDDEN = 0x1

#: Состояние ключа: прочитан / файла нет / файл не расшифровался.
STATE_OK = "ok"
STATE_MISSING = "missing"
STATE_BROKEN = "broken"

#: Кэш последнего успешного чтения: ключ и примета файла (путь, mtime, размер).
_CACHE = {"key": None, "stamp": None}


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _make_blob(data: bytes) -> "_Blob":
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))


def available() -> bool:
    return os.name == "nt"


def _crypt(data: bytes, protect: bool, entropy: bytes = ENTROPY) -> bytes:
    """DPAPI: protect=True — зашифровать, False — расшифровать.

    ``entropy=None`` — старый способ (без энтропии), нужен только для чтения
    файлов, созданных до 1.12.44.
    """
    if not available():
        raise OSError("DPAPI доступен только в Windows")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    blob_in = _make_blob(data)
    blob_out = _Blob()
    entropy_blob = _make_blob(entropy) if entropy else None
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

    ok = func(
        ctypes.byref(blob_in),
        None,
        ctypes.byref(entropy_blob) if entropy_blob is not None else None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise OSError("DPAPI: код ошибки %d" % ctypes.get_last_error())
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def key_path():
    return paths.DATA_DIR / KEY_FILE


# --- кэш ------------------------------------------------------------------


def _stamp_of(target) -> tuple:
    """Примета файла: путь, время изменения и размер (или None, если его нет)."""
    try:
        info = target.stat()
    except OSError:
        return None
    return (str(target), info.st_mtime_ns, info.st_size)


def _remember(key: str, target) -> None:
    _CACHE["key"] = key
    _CACHE["stamp"] = _stamp_of(target)


def _forget_cache() -> None:
    _CACHE["key"] = None
    _CACHE["stamp"] = None


# --- запись и чтение ------------------------------------------------------


def store_key(key: str) -> None:
    """Шифрует (с энтропией Кары) и атомарно сохраняет ключ."""
    paths.ensure_dirs()
    target = key_path()
    temp = target.with_name(target.name + ".tmp")
    value = str(key)
    temp.write_bytes(_crypt(value.encode("utf-8"), True, ENTROPY))
    os.replace(temp, target)
    _remember(value, target)


def load_key_info() -> tuple:
    """Возвращает ``(ключ, состояние)``: STATE_OK / STATE_MISSING / STATE_BROKEN.

    Ключ читается с энтропией Кары; если так не вышло — пробуем старый способ
    (файл владельца до 1.12.44) и сразу перешифровываем файл с энтропией.
    """
    target = key_path()
    stamp = _stamp_of(target)
    if stamp is None:
        _forget_cache()
        return "", STATE_MISSING
    if _CACHE["key"] is not None and _CACHE["stamp"] == stamp:
        return _CACHE["key"], STATE_OK
    try:
        raw = target.read_bytes()
    except OSError:
        _forget_cache()
        return "", STATE_MISSING
    if not raw:
        _forget_cache()
        _log.warning("Файл ключа пуст (%s) — ключ нужно ввести заново", KEY_FILE)
        return "", STATE_BROKEN
    try:
        key = _crypt(raw, False, ENTROPY).decode("utf-8", "replace")
    except OSError:
        # Старый файл (до 1.12.44) зашифрован без энтропии — читаем и мигрируем.
        try:
            key = _crypt(raw, False, None).decode("utf-8", "replace")
        except OSError:
            _forget_cache()
            _log.warning(
                "Файл ключа (%s) не расшифровался — ключ нужно ввести заново", KEY_FILE
            )
            return "", STATE_BROKEN
        _log.info("Ключ прочитан старым способом — перешифровываю с энтропией Кары")
        try:
            store_key(key)
        except OSError as exc:
            _forget_cache()
            _log.warning("Перешифровать ключ не удалось (%s)", exc.__class__.__name__)
            return key, STATE_OK
        return key, STATE_OK
    _remember(key, target)
    return key, STATE_OK


def load_key() -> str:
    """Возвращает расшифрованный ключ или пустую строку (прежний контракт)."""
    return load_key_info()[0]


def clear_key() -> None:
    _forget_cache()
    try:
        key_path().unlink()
    except OSError:
        pass
