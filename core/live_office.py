# -*- coding: utf-8 -*-
"""Работа в УЖЕ ОТКРЫТОМ документе Word или Excel (через COM).

Зачем: до сих пор Кара правила только ЗАКРЫТЫЕ файлы — открывала документ в своём
невидимом Word и наотрез отказывалась трогать тот, что открыт у владельца
(``core/word_com.py``: «интерактивный Word не трогаем никогда»). Это спасало его
несохранённые правки, но исключало совместную работу. Владелец попросил именно её
(03.12.2026): чтобы Кара видела тот же документ, что открыт у него, и её правки
появлялись у него на глазах.

Как: подключаемся к ЗАПУЩЕННОМУ приложению через Running Object Table
(``Marshal.GetActiveObject``) — это ровно тот экземпляр, в котором работает
владелец. Пишем ПО АДРЕСУ (закладка, абзац, ячейка, диапазон), а не «куда стоит
курсор»: курсор принадлежит владельцу, и драться с его руками нельзя.

Чего НЕ делаем (нарочно):

* НЕ сохраняем документ — это решение владельца. Его Ctrl+Z отменяет правки Кары.
* НЕ перехватываем мышь и клавиатуру: это ломается от смены фокуса и вставляет
  текст не туда.
* НЕ пишем в выделение владельца, если адрес не назван явно.
* НЕ трогаем документ при открытом модальном диалоге — честно говорим «занято».

Вызовы идут через Windows PowerShell (как в ``core/word_com.py``): в комплектном
Python Кары нет pywin32, а PowerShell есть в самой Windows. ``GetActiveObject``
есть в Windows PowerShell; pwsh 7 — запасной. Метки вывода латиницей (консоль
OEM), русский текст передаётся файлом в UTF-8.
"""

import os
import re
import subprocess
import tempfile
import time

from . import log

_log = log.get("kara.live_office")

#: Сколько ждём ответа приложения. Модальный диалог у владельца — самый частый
#: случай «висит»: лучше честно сказать «занято», чем залипнуть вместе с Карой.
DEFAULT_TIMEOUT = 20.0
#: Имена процессов: наличие приложения проверяем БЕЗ COM — это дёшево и безопасно.
PROCESS_NAMES = {"word": "WINWORD.EXE", "excel": "EXCEL.EXE"}
APP_TITLES = {"word": "Word", "excel": "Excel"}
_POWERSHELL_CACHED = None


class LiveError(Exception):
    """Понятная человеку ошибка работы с открытым документом."""


def _powershell_exe():
    """Windows PowerShell 5.1 СНАЧАЛА и по абсолютному пути: там GetActiveObject.

    Живой случай 04.12.2026: у процесса с урезанным окружением (MCP-сервер Кары,
    запущенный движком Harness) имя `powershell.exe` из PATH разрешалось в седьмую
    версию, где `Marshal.GetActiveObject` нет — и офисные операции отказывали с
    «GetActiveObject недоступен в этом PowerShell (pwsh 7)», хотя документ был
    открыт. Поэтому сначала пробуем системный путь, а поиск по PATH — уже потом.
    """
    global _POWERSHELL_CACHED
    if _POWERSHELL_CACHED is not None:
        return _POWERSHELL_CACHED or None
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    system_51 = os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    for candidate in (system_51, "powershell.exe", "pwsh.exe"):
        try:
            subprocess.run(
                [candidate, "-NoProfile", "-Command", "exit 0"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
            )
            _POWERSHELL_CACHED = candidate
            return candidate
        except (OSError, subprocess.SubprocessError):
            continue
    _POWERSHELL_CACHED = ""
    return None


def process_count(key: str) -> int:
    """Сколько процессов приложения запущено. Не смогли посчитать — 1.

    Нужно, чтобы отличить «приложение не открыто» от «остался скрытый экземпляр»:
    во втором случае виноват прежний запуск, и это надо сказать человеку.
    """
    exe = PROCESS_NAMES.get(key) or ""
    if not exe:
        return 1
    try:
        done = subprocess.run(
            [_tasklist_exe(), "/NH", "/FO", "CSV"],
            capture_output=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return 1
    if done.returncode != 0:
        return 1
    text = done.stdout.decode("cp866", "replace")
    return sum(1 for line in text.splitlines() if exe.lower() in line.lower())


def open_documents(key: str = "") -> list:
    """Заголовки открытых окон Office: список (класс, pid, заголовок).

    Самая дешёвая предпроверка: без COM и без C# (совет старшей модели 04.12.2026).
    Заголовок SDI-окна Excel — «ИмяФайла.xlsx - Excel», у Word — «Документ1 - Word».
    Нужна, чтобы отличить «документ не открыт» (нормальный ответ) от «не удалось
    привязаться» (сбой): это разные ветки, и путать их нельзя.
    """
    kind = str(key or "").strip().lower()
    if kind not in ("word", "excel"):
        kind = ""
    script = (
        _GET_APP
        + ("Get-KaraOfficeTitles '%s';" % kind)
    )
    try:
        text = _run(script, timeout=25.0)
    except LiveError:
        return []
    found = []
    for line in str(text or "").splitlines():
        parts = line.strip().split("|")
        if len(parts) >= 4 and parts[0] == "TITLE":
            found.append((parts[1], parts[2], "|".join(parts[3:])))
    return found


def with_app(key: str, action):
    """Выполняет действие с приложением; отказ объясняет ЧЕСТНО.

    Порядок нарочно такой: сначала действие (COM), и лишь при неудаче — проверка
    процессов для объяснения. Проверка процессов оказалась ненадёжной в окружении
    Кары (живой случай 03.12.2026: Word открыт, а она отвечала «процесса нет»), и
    приговор выносить по ней нельзя. Если приложение ответило — вопросов нет; если
    не ответило, показываем ЕГО причину, а «не запущен» говорим только когда это
    подтверждает и проверка процессов.
    """
    global _ALLOW_CREATE
    try:
        _ALLOW_CREATE = False
        return action()
    except LiveError as error:
        if not running(key):
            raise LiveError(
                "%s не запущен (процесса нет: %s) — открой документ и повтори."
                % (title(key), _LAST_CHECK or "проверка не дала ответа")
            ) from error
        # Процесс есть, а подключиться не вышло. СОЗДАВАТЬ экземпляр нельзя:
        # `New-Object -ComObject` даёт НЕВИДИМОЕ приложение, оно перехватывает
        # привязку, и все следующие вызовы видят пустой документ, а открытый
        # остаётся нетронутым. Живой случай 04.12.2026: Harness через MCP писал
        # в скрытый пустой Excel и получал «книга не открыта», хотя книга была
        # открыта у владельца. Поэтому честно говорим причину и подсказываем,
        # что делать, если экземпляров несколько.
        processes = process_count(key)
        hint = ""
        if processes > 1:
            hint += (" Вижу процессов %s: %d — похоже, остался скрытый экземпляр от "
                     "прежнего запуска. Закрой лишние окна %s и повтори."
                     % (title(key), processes, title(key)))
        # Заголовки окон — дешёвая правда: видно, открыт ли документ вообще и какой.
        try:
            titles = [item[2] for item in open_documents(key) if item[2].strip()]
        except Exception:  # noqa: BLE001 — подсказка не важнее самого отказа
            titles = []
        if titles:
            hint += " Открытые окна: %s." % ", ".join(titles[:3])
        else:
            hint += " Окна %s не вижу — похоже, документ не открыт." % title(key)
        raise LiveError(
            "%s запущено, но подключиться не удалось: %s.%s" % (title(key), error, hint)
        ) from error


def app_key(app: str) -> str:
    """«word»/«excel» из того, как назвал приложение человек или модель."""
    value = str(app or "").strip().lower()
    if value in ("word", "ворд", "doc", "docx", "документ"):
        return "word"
    if value in ("excel", "эксель", "xls", "xlsx", "таблица", "книга"):
        return "excel"
    return ""


def title(app: str) -> str:
    return APP_TITLES.get(app_key(app), "приложение")


def _tasklist_exe() -> str:
    """tasklist по АБСОЛЮТНОМУ пути: у приложения свой PATH, и его может не быть."""
    root = os.environ.get("SystemRoot") or "C:\\Windows"
    candidate = os.path.join(root, "System32", "tasklist.exe")
    return candidate if os.path.isfile(candidate) else "tasklist"


def running(app: str) -> bool:
    """Запущено ли приложение. Проверяем по процессу: COM не трогаем зря."""
    name = PROCESS_NAMES.get(app_key(app))
    if not name:
        return False
    global _LAST_CHECK
    try:
        done = subprocess.run(
            [_tasklist_exe(), "/FI", "IMAGENAME eq %s" % name, "/NH"],
            capture_output=True, timeout=DEFAULT_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = done.stdout or b""
        out = raw.decode("cp866", "replace")
    except Exception as e:  # noqa: BLE001 — проверка не важнее ответа
        # Проверка НЕ удалась технически — нельзя утверждать «не запущен»: пусть
        # решает COM, а инструмент скажет настоящую причину. Живой случай
        # 03.12.2026: Кара отвечала «Word не запущен», хотя дело было в другом.
        _LAST_CHECK = "tasklist не ответил: %s" % e.__class__.__name__
        _log.info("%s — пусть решает COM", _LAST_CHECK)
        return True
    rows = [line for line in out.splitlines() if line.strip()]
    _LAST_CHECK = "tasklist: код %s, строк %d" % (done.returncode, len(rows))
    if done.returncode != 0 or not rows:
        # Пустой ответ или ошибка — это НЕ доказательство, что процесса нет.
        _log.info("Проверка процессов сомнительна (%s) — решает COM", _LAST_CHECK)
        return True
    if name.lower() in out.lower():
        return True
    # Ответ осмысленный, но процесса в нём нет. Всё равно не приговор: правду
    # скажет COM, а проверка лишь помогает объяснить отказ.
    _LAST_CHECK += ", %s не найден" % name
    return False


#: Что показала последняя проверка процессов — для честного текста отказа.
_LAST_CHECK = ""



#: Разрешение создавать приложение на время текущей попытки (см. with_app).
_ALLOW_CREATE = False

def _run(script: str, target: str = "", payload: str = "",
         timeout: float = DEFAULT_TIMEOUT) -> str:
    """Выполняет PowerShell с COM-кодом. Русский текст уходит файлом в UTF-8."""
    if timeout <= 0:
        raise LiveError("Таймаут должен быть больше нуля")
    exe = _powershell_exe()
    if exe is None:
        raise LiveError("PowerShell не найден — совместная работа недоступна")
    temp_path = ""
    if payload:
        handle, temp_path = tempfile.mkstemp(prefix="kara_live_", suffix=".txt")
        os.close(handle)
        with open(temp_path, "w", encoding="utf-8") as stream:
            stream.write(payload)
    env = dict(os.environ)
    env["KARA_LIVE_TARGET"] = str(target or "")
    env["KARA_LIVE_TEXT"] = temp_path
    #: Создавать приложение нельзя: иначе «подключение» запускает скрытый
    #: Excel (живой случай 03.12.2026: Excel закрыт, а info отдал running=True
    #: из ниоткуда). Создание разрешаем лишь когда процесс подтверждён.
    env["KARA_LIVE_ALLOW_CREATE"] = "1" if _ALLOW_CREATE else "0"
    #: Скрипт запускаем ФАЙЛОМ (-File), а не текстом через -Command: внутри есть
    #: здесь-строки с C# (привязка через окно), и в -Command PowerShell разбирает
    #: их иначе. Живой случай 04.12.2026: тот же скрипт работал из файла и НЕ
    #: работал из -Command. Файл — в UTF-8 с BOM (5.1 иначе читает cp1251).
    script_handle, script_path = tempfile.mkstemp(prefix="kara_live_", suffix=".ps1")
    os.close(script_handle)
    with open(script_path, "w", encoding="utf-8-sig") as stream:
        stream.write(script)
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", script_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        )
        try:
            out, errors = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise LiveError(
                "Приложение не ответило за %.0f с — похоже, открыт диалог или "
                "идёт выделение мышью. Повтори чуть позже." % timeout
            )
    finally:
        if script_path and os.path.exists(script_path):
            try:
                os.unlink(script_path)
            except OSError:
                pass
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
    text = (out or b"").decode("utf-8", "replace")
    error_text = (errors or b"").decode("utf-8", "replace")
    if process.returncode != 0 and not text.strip():
        _log.info("Открытый документ: ошибка COM, %.1f с", time.monotonic() - started)
        raise LiveError(_friendly(error_text))
    return text


def _friendly(error_text: str) -> str:
    """Ошибку COM — в понятную фразу, без простыни на экран."""
    text = str(error_text or "")
    low = text.lower()
    if "getactiveobject" in low or "0x800401e3" in low:
        return "Похоже, приложение не запущено — открой документ и повтори."
    if "0x800ac472" in low or "busy" in low or "занят" in low:
        return "Приложение занято (открыт диалог или идёт выделение) — повтори чуть позже."
    if "0x800a01a8" in low or "0x800a9c68" in low:
        return "В приложении не открыт документ — сначала открой файл."
    if "0x800a03ec" in low or "0x80020005" in low:
        return "Приложение не приняло такое значение или адрес."
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return "Не получилось: %s" % (first[:200] or "неизвестная ошибка")


def _lines(out: str) -> dict:
    """Разбирает вывод вида «KEY|поле|поле» в словарь по ключам."""
    data: dict = {}
    for line in str(out or "").splitlines():
        if "|" not in line:
            continue
        parts = line.split("|")
        data.setdefault(parts[0].strip(), []).append(parts[1:])
    return data


def _first(data: dict, key: str, index: int = 0) -> str:
    rows = data.get(key) or []
    if not rows or index >= len(rows[0]):
        return ""
    return rows[0][index].strip()


def _read_temp(out: str) -> str:
    path = _first(_lines(out), "TEXTFILE", 0)
    if not path or not os.path.isfile(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8") as stream:
            return stream.read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# --- Word -------------------------------------------------------------------

#: Надёжное получение объекта ЗАПУЩЕННОГО приложения.
#:
#: Почему не просто GetActiveObject: в PowerShell 7 метода
#: [Runtime.InteropServices.Marshal]::GetActiveObject НЕТ ВООБЩЕ (его убрали в
#: .NET Core) — вызов падает с «Marshal не содержит метод GetActiveObject», а мой
#: прежний код любую ошибку выдавал за «приложение не запущено». Живой случай
#: 03.12.2026: Word открыт, а Кара отвечала «Word не запущен».
#:
#: Поэтому: сначала GetActiveObject (Windows PowerShell 5.1), при его отсутствии —
#: New-Object -ComObject. Второй безопасен именно потому, что вызывается ТОЛЬКО
#: когда процесс приложения уже найден: COM отдаст работающий экземпляр, а не
#: создаст новый пустой.
def _read_window_prelude() -> str:
    """Привязка к запущенному Office: файл `window_attach.ps1` рядом с модулем.

    Держим скрипт отдельным файлом, а не строкой в Python: его можно проверить
    разбором PowerShell и он идёт в UTF-8 с BOM (иначе 5.1 читает cp1251, и
    кириллица ломает строки — живой случай 04.12.2026). Если файла нет — работаем
    простым `GetActiveObject`, чтобы модуль не отказал целиком.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "window_attach.ps1")
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            text = handle.read()
    except OSError:
        _log.warning("Файл привязки к Office не найден: %s", path)
        return (
            "function Get-KaraApp([string]$id) {"
            "  try { return [Runtime.InteropServices.Marshal]::GetActiveObject($id) }"
            "  catch { throw ('Приложение запущено, но не отдаёт себя: ' + $_.Exception.Message) }"
            "};"
        )
    return text


_GET_APP = _read_window_prelude()


_WORD_INFO = (
    _GET_APP
    + "$ErrorActionPreference='Stop';"
    "try {$word=Get-KaraApp 'Word.Application'}"
    " catch {'FAIL|' + ($_.Exception.Message -replace \"`r|`n\",' '); exit 0};"
    "foreach ($doc in $word.Documents) {'DOC|' + $doc.Name + '|' + $doc.FullName};"
    "try {$act=$word.ActiveDocument; 'ACTIVE|' + $act.Name + '|' + $act.FullName} catch {};"
    "try {"
    "  $sel=$word.Selection;"
    "  $t=$sel.Text -replace \"`r\",' ' -replace \"`n\",' ';"
    "  'SELECTION|' + $sel.Range.Start + '|' + $sel.Range.End + '|' + $t"
    "} catch {};"
    "try {'PAGES|' + $word.ActiveDocument.ComputeStatistics(2)} catch {};"
)

_WORD_READ = (
    _GET_APP
    + "$ErrorActionPreference='Stop';"
    "$word=Get-KaraApp 'Word.Application';"
    "$doc=$word.ActiveDocument;"
    "if ($env:KARA_LIVE_TARGET -ne '') {"
    "  $p=$doc.Paragraphs.Item([int]$env:KARA_LIVE_TARGET); $t=$p.Range.Text"
    "} else { $t=$doc.Content.Text };"
    "$t=$t -replace \"`r\",\"`n\";"
    "$out=Join-Path $env:TEMP ('kara_doc_' + [Guid]::NewGuid().ToString('N') + '.txt');"
    "[IO.File]::WriteAllText($out,$t,[Text.UTF8Encoding]::new($false));"
    "'TEXTFILE|' + $out;"
)


def _word_write_script(kind: str) -> str:
    if kind == "bookmark":
        place = ("$b=$doc.Bookmarks.Item($env:KARA_LIVE_TARGET); $b.Range.Text=$text;"
                 "'WROTE|bookmark|' + $env:KARA_LIVE_TARGET")
    elif kind == "paragraph":
        place = ("$p=$doc.Paragraphs.Item([int]$env:KARA_LIVE_TARGET); $p.Range.InsertAfter($text);"
                 "'WROTE|paragraph|' + $env:KARA_LIVE_TARGET")
    elif kind == "start":
        place = "$doc.Content.InsertBefore($text); 'WROTE|start|'"
    else:
        place = "$doc.Content.InsertAfter($text); 'WROTE|end|'"
    return (
        _GET_APP
        + "$ErrorActionPreference='Stop';"
        "$text=[IO.File]::ReadAllText($env:KARA_LIVE_TEXT,[Text.Encoding]::UTF8);"
        "$word=Get-KaraApp 'Word.Application';"
        "$doc=$word.ActiveDocument;"
        "$before=$doc.Content.Text.Length;"
        + place + ";"
        "$after=$doc.Content.Text.Length;"
        "'CHARS|' + $before + '|' + $after;"
        "'SAVED|0';"
    )


def word_info() -> dict:
    """Что открыто в Word: документы, активный, выделение владельца."""
    data = _lines(_run(_WORD_INFO))
    failure = _first(data, "FAIL", 0)
    if failure:
        # Настоящую причину показываем, а не прячем за «не запущен»: именно
        # так потерялся случай 03.12.2026 (в PowerShell 7 нет GetActiveObject).
        raise LiveError("Word не отдал документ: %s" % failure)
    documents = [{"name": row[0], "path": row[1] if len(row) > 1 else ""}
                 for row in (data.get("DOC") or []) if row]
    return {
        "running": True,
        "documents": documents,
        "active": _first(data, "ACTIVE", 0),
        "active_path": _first(data, "ACTIVE", 1),
        "selection_text": _first(data, "SELECTION", 2)[:2000],
        "pages": _first(data, "PAGES"),
    }


# --- Excel ------------------------------------------------------------------

_EXCEL_INFO = (
    _GET_APP
    + "$ErrorActionPreference='Stop';"
    "try {$excel=Get-KaraApp 'Excel.Application'}"
    " catch {'FAIL|' + ($_.Exception.Message -replace \"`r|`n\",' '); exit 0};"
    "foreach ($book in $excel.Workbooks) {'BOOK|' + $book.Name + '|' + $book.FullName};"
    "try {$act=$excel.ActiveWorkbook; 'ACTIVE|' + $act.Name + '|' + $act.FullName} catch {};"
    "try {'SHEET|' + $excel.ActiveSheet.Name} catch {};"
    "try {'SELECTION|' + $excel.Selection.Address($false,$false)} catch {};"
)

_EXCEL_READ = (
    _GET_APP
    + "$ErrorActionPreference='Stop';"
    "$excel=Get-KaraApp 'Excel.Application';"
    "$range=$excel.ActiveSheet.Range($env:KARA_LIVE_TARGET);"
    "$text='';"
    # Чтение тоже упирается в «занят» (модальный диалог, режим правки ячейки):
    # повторяем, а потом отпускаем COM-объекты — гигиена для короткого процесса.
    "Invoke-KaraBusy { foreach ($cell in $range.Cells) {"
    "  $text += ($cell.Address($false,$false) + \"`t\" + $cell.Text + \"`n\")"
    "} } | Out-Null;"
    "[void][Runtime.InteropServices.Marshal]::ReleaseComObject($range);"
    "$out=Join-Path $env:TEMP ('kara_cell_' + [Guid]::NewGuid().ToString('N') + '.txt');"
    "[IO.File]::WriteAllText($out,$text,[Text.UTF8Encoding]::new($false));"
    "'TEXTFILE|' + $out;"
)


def _excel_write_script(as_formula: bool) -> str:
    if not as_formula:
        return (
            _GET_APP
            + "$ErrorActionPreference='Stop';"
            "$text=[IO.File]::ReadAllText($env:KARA_LIVE_TEXT,[Text.Encoding]::UTF8);"
            "$excel=Get-KaraApp 'Excel.Application';"
            "$range=$excel.ActiveSheet.Range($env:KARA_LIVE_TARGET);"
            # Excel «занят», когда владелец стоит в ячейке в режиме правки или
            # открыт диалог: COM отвечает 0x80010001/0x8001010A. Повторяем.
            "Invoke-KaraBusy { $range.Value2=$text } | Out-Null;"
            "try {'WROTE|' + $env:KARA_LIVE_TARGET + '|' + $range.Text}"
            " catch {'WROTE|' + $env:KARA_LIVE_TARGET + '|'};"
            "[void][Runtime.InteropServices.Marshal]::ReleaseComObject($range);"
            "'SAVED|0';"
        )
    # Формула: сначала пробуем как есть (английский синтаксис, .Formula), и только
    # если Excel не принял — как локальную (.FormulaLocal). В русском Excel
    # формулы пишут именами вида «=СУММ(A1:A3)» и разделителем «;», а .Formula
    # ждёт «=SUM(A1:A3)» с запятой: без отката владелец получал бы отказ на
    # совершенно правильной записи (живая проверка 03.12.2026).
    return (
        #: Определение Get-KaraApp обязательно и здесь: без него скрипт падает с
        #: «Имя "Get-KaraApp" не опознано как имя командлета» (нашёл 04.12.2026 —
        #: та же ошибка, что была в других четырёх скриптах).
        _GET_APP
        + "$ErrorActionPreference='Stop';"
        "$text=[IO.File]::ReadAllText($env:KARA_LIVE_TEXT,[Text.Encoding]::UTF8);"
        "$excel=Get-KaraApp 'Excel.Application';"
        "$range=$excel.ActiveSheet.Range($env:KARA_LIVE_TARGET);"
        "$mode='formula';"
        "try { $range.Formula=$text } catch {"
        "  $range.FormulaLocal=$text; $mode='formula-local'"
        "};"
        "try {'WROTE|' + $env:KARA_LIVE_TARGET + '|' + $range.Text + '|' + $mode}"
        " catch {'WROTE|' + $env:KARA_LIVE_TARGET + '||' + $mode};"
        "'SAVED|0';"
    )


def excel_info() -> dict:
    """Что открыто в Excel: книги, активная, лист и выделение владельца."""
    data = _lines(_run(_EXCEL_INFO))
    failure = _first(data, "FAIL", 0)
    if failure:
        # Настоящую причину показываем, а не прячем за «не запущен»: именно
        # так потерялся случай 03.12.2026 (в PowerShell 7 нет GetActiveObject).
        raise LiveError("Excel не отдал документ: %s" % failure)
    books = [{"name": row[0], "path": row[1] if len(row) > 1 else ""}
             for row in (data.get("BOOK") or []) if row]
    return {
        "running": True,
        "books": books,
        "active": _first(data, "ACTIVE", 0),
        "active_path": _first(data, "ACTIVE", 1),
        "sheet": _first(data, "SHEET"),
        "selection": _first(data, "SELECTION"),
    }


# --- Общие действия ----------------------------------------------------------

def info(app: str) -> dict:
    """Состояние открытого приложения: что открыто и что выделено."""
    key = app_key(app)
    if not key:
        raise LiveError("Назови приложение: word или excel.")
    return with_app(key, lambda: word_info() if key == "word" else excel_info())


def describe(app: str) -> str:
    """Короткая сводка для человека: что открыто и что выделено."""
    key = app_key(app)
    if not key:
        raise LiveError("Назови приложение: word или excel.")
    try:
        state = info(key)
    except LiveError as error:
        return str(error)
    if not state.get("running"):
        return "%s не запущен." % title(key)
    if key == "word":
        docs = state.get("documents") or []
        if not docs:
            return "Word запущен, но документ не открыт."
        line = "Word: открыт «%s»" % (state.get("active") or docs[0]["name"])
        if len(docs) > 1:
            line += " (документов: %d)" % len(docs)
        if state.get("pages"):
            line += ", страниц: %s" % state["pages"]
        selection = str(state.get("selection_text") or "").strip()
        if selection:
            line += ". Выделено: «%s»" % selection[:300]
        return line + "."
    books = state.get("books") or []
    if not books:
        return "Excel запущен, но книга не открыта."
    line = "Excel: открыта «%s», лист «%s»" % (
        state.get("active") or books[0]["name"], state.get("sheet") or "?")
    if state.get("selection"):
        line += ", выделено: %s" % state["selection"]
    return line + "."


def read(app: str, target: str = "") -> str:
    """Читает открытый документ (или названный абзац/диапазон)."""
    key = app_key(app)
    if not key:
        raise LiveError("Назови приложение: word или excel.")
    if key == "word":
        address = str(target or "").strip()
        if address and not address.isdigit():
            raise LiveError("Для Word назови номер абзаца (например 3) — или ничего, чтобы прочитать всё.")
        return with_app(key, lambda: _read_temp(_run(_WORD_READ, target=address)))
    address = str(target or "").strip()
    if not address:
        raise LiveError("Для Excel назови диапазон, например B2 или A1:C10.")
    if not valid_range(address):
        raise LiveError("Адрес «%s» не похож на ячейку или диапазон (пример: B2, A1:C3)." % address)
    return with_app(key, lambda: _read_temp(_run(_EXCEL_READ, target=address)))


_WORD_TITLES = {
    "end": "в конец открытого документа Word",
    "start": "в начало открытого документа Word",
    "paragraph": "в абзац №%s открытого документа Word",
    "bookmark": "в закладку «%s» открытого документа Word",
}


def word_target(target: str) -> tuple:
    """Куда писать в Word: (вид адреса, адрес). Без адреса — в конец документа."""
    value = str(target or "").strip()
    if not value:
        return "end", ""
    low = value.lower()
    if low in ("end", "конец", "в конец"):
        return "end", ""
    if low in ("start", "начало", "в начало"):
        return "start", ""
    if low.isdigit():
        return "paragraph", low
    if low.startswith("абзац"):
        number = "".join(ch for ch in value if ch.isdigit())
        if number:
            return "paragraph", number
    return "bookmark", value


def summary(app: str, target: str = "") -> str:
    """Что именно изменится — текст для вопроса о разрешении."""
    key = app_key(app)
    if key == "excel":
        return "Записать в ячейку %s открытой книги Excel" % (str(target or "").upper() or "?")
    kind, address = word_target(target)
    where = _WORD_TITLES.get(kind, "в открытый документ Word")
    if "%s" in where:
        where = where % address
    return "Вставить текст %s" % where


_RANGE_RE = re.compile(r"^\$?[A-Za-z]{1,3}\$?\d{1,7}(:\$?[A-Za-z]{1,3}\$?\d{1,7})?$")


def valid_range(value: str) -> bool:
    """Похож ли адрес на ячейку или диапазон Excel (B2, A1:C3, $A$1)."""
    return bool(_RANGE_RE.match(str(value or "").strip()))


def write(app: str, target: str, text: str, as_formula: bool = False) -> dict:
    """Пишет в ОТКРЫТЫЙ документ по адресу. НЕ сохраняет: решает владелец.

    Word: target — «end», «start», номер абзаца или имя закладки.
    Excel: target — адрес ячейки или диапазона (B2, A1:C3).
    """
    key = app_key(app)
    if not key:
        raise LiveError("Назови приложение: word или excel.")
    body = str(text or "")
    if not body.strip():
        raise LiveError("Пустой текст — писать нечего.")
    if key == "word":
        kind, address = word_target(target)

        def do_write():
            return _run(_word_write_script(kind), target=address, payload=body)

        out = with_app(key, do_write)
        data = _lines(out)
        before, after = _first(data, "CHARS", 0), _first(data, "CHARS", 1)
        added = max(0, _int(after) - _int(before))
        return {
            "app": "word", "target": address or kind, "target_kind": kind,
            "added_chars": added, "saved": False,
        }
    address = str(target or "").strip()
    if not address:
        raise LiveError("Для Excel назови адрес: например B2 или A1:C3.")
    if not valid_range(address):
        raise LiveError("Адрес «%s» не похож на ячейку или диапазон (пример: B2, A1:C3)." % address)
    out = with_app(
        key, lambda: _run(_excel_write_script(as_formula), target=address, payload=body)
    )
    rows = _lines(out).get("WROTE") or []
    shown = rows[0][1].strip() if rows and len(rows[0]) > 1 else ""
    mode = rows[0][2].strip() if rows and len(rows[0]) > 2 else ""
    return {
        "app": "excel", "target": address.upper(),
        "target_kind": mode or ("value" if not as_formula else "formula"),
        "shown": shown, "saved": False,
    }


def _int(value: str) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0
