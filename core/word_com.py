"""Word через COM: настоящие поля, автосодержание, страницы и PDF.

Зачем отдельный процесс
-----------------------
COM-сервер Word умеет зависнуть («Word там виснет стабильно» — так и написано в
core/docs.py, рядом с xlsx_recalc_via_excel), поэтому вся работа идёт в отдельном
процессе PowerShell с жёстким таймаутом, а наружу уходит DocError. pywin32 не
нужен: COM берётся через PowerShell, новых зависимостей нет.

Чужие документы владельца не трогаем
------------------------------------
Word, запущенный через COM, НЕ содержит пути к документу в командной строке
(проверено на этой машине: процесс выглядит как «WINWORD.EXE /Automation
-Embedding»). Значит, убить дерево процессов PowerShell недостаточно: COM-сервер
создаёт Word не как нашего потомка, а сам. Поэтому при аварийном убийстве отбор
такой (см. `_word_pids_to_kill`):

* в командной строке есть путь к НАШЕМУ документу — убиваем;
* есть «/Automation» и процесс появился не раньше нашего запуска — убиваем
  (это наша автоматизация);
* всё остальное, в том числе интерактивный Word с «/n "чужой.docx"», —
  не трогаем никогда.

Открытие всегда без диалогов: Documents.Open(path, ConfirmConversions=$false,
ReadOnly=$false, AddToRecentFiles=$false), Visible=$false, DisplayAlerts=0.
"""

import os
import subprocess
import time
from pathlib import Path

from . import log
from .docs import DocError

try:  # pragma: no cover - на не-Windows модуля нет
    import winreg
except ImportError:  # pragma: no cover
    winreg = None

_log = log.get("kara.word")

#: ProgID, по которым видно установленный Word (старшие версии — на всякий случай).
WORD_PROG_IDS = (
    "Word.Application",
    "Word.Application.16",
    "Word.Application.15",
    "Word.Application.14",
)

#: Таймаут по умолчанию: Word не должен держать ход дольше минуты.
DEFAULT_TIMEOUT = 60.0
#: Допуск при сравнении времени создания процессов (секунды).
START_TOLERANCE = 5.0

#: wdStatisticPages — число страниц.
WD_STATISTIC_PAGES = 2
#: wdExportFormatPDF.
WD_EXPORT_FORMAT_PDF = 17
#: Точки в сантиметре — для полей страницы.
POINTS_PER_CM = 28.3465
#: Ориентация страницы.
ORIENTATIONS = {"portrait": 0, "landscape": 1}


def _short(error) -> str:
    """Короткий текст ошибки: без трейсбеков и лишних переводов строк."""
    text = " ".join(str(error or "").split())
    return text[:300]


def _decode(raw: bytes) -> str:
    """Вывод консоли в OEM-кодировке; битые байты не должны ломать разбор."""
    if not raw:
        return ""
    for codec in ("oem", "cp1251", "utf-8"):
        try:
            return raw.decode(codec)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def _registry_has_word() -> bool:
    """Есть ли ProgID Word в реестре (Word при этом не запускаем)."""
    if winreg is None:
        return False
    for prog_id in WORD_PROG_IDS:
        for view in (0, getattr(winreg, "KEY_WOW64_32KEY", 0)):
            try:
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Classes\%s" % prog_id,
                    0,
                    winreg.KEY_READ | view,
                ):
                    return True
            except OSError:
                continue
    return False


def available() -> bool:
    """Установлен ли Word. Только реестр: COM-объект не создаём и Word не держим."""
    try:
        return bool(_registry_has_word())
    except Exception as e:  # noqa: BLE001 — недоступный реестр не должен ломать ход
        _log.debug("Реестр Word недоступен: %s", e.__class__.__name__)
        return False


def _require_word() -> None:
    if not available():
        raise DocError(
            "Word не установлен — обнови содержание вручную (F9) "
            "или сохрани документ без полей"
        )


def _require_docx(path) -> Path:
    """Документ Word: .docx, файл существует."""
    p = Path(str(path))
    if not p.exists():
        raise DocError("Не нашла документ %s" % p.name)
    if p.suffix.lower() not in (".docx", ".doc"):
        raise DocError("Это не документ Word: нужен .docx")
    return p


def _owner_lock_file(path: Path) -> Path:
    """Служебный файл Word «~$имя.docx» (Word создаёт его, пока документ открыт).

    Word заменяет первые два символа имени на «~$»: «Реферат.docx» →
    «~$ферат.docx». Проверено на открытом у владельца документе.
    """
    return path.with_name("~$" + path.name[2:])


def _word_alive() -> bool:
    """Есть ли сейчас ЖИВОЙ процесс Word (Word при этом не запускаем).

    `_word_pids_fast` отвечает через tasklist за 0,1–0,3 с и на неудаче отдаёт
    [-1] («не знаю, считай что есть») — здесь это то, что нужно: сомнение
    трактуем в пользу «Word жив».
    """
    try:
        return bool(_word_pids_fast())
    except Exception as e:  # noqa: BLE001 — не смогли посмотреть: осторожничаем
        _log.debug("Не смогла проверить процессы Word: %s", e.__class__.__name__)
        return True


def _document_problem(path: Path) -> str:
    """Почему с документом работать нельзя ("" — можно).

    «~$имя.docx» — служебный файл Word, но он остаётся и после аварийного
    убийства Word (`taskkill /F` не даёт Word убрать свой lock, и это делает
    тот же модуль на таймауте) и после падения Word. Поэтому одного наличия
    файла мало: занятым считаем только при ЖИВОМ процессе Word, а устаревший
    lock убираем сами — иначе владелец упирается в «закрой Word», которого
    закрывать нечего, и не находит скрытый «~$»-файл (находка 27.11.2026).
    """
    lock = _owner_lock_file(path)
    try:
        has_lock = lock.exists()
    except OSError:
        has_lock = False
    if has_lock:
        if _word_alive():
            return "Документ «%s» открыт в Word — закрой его и повтори" % path.name
        try:
            lock.unlink()
            _log.info("Убран устаревший файл блокировки Word: %s", lock.name)
        except OSError as e:
            _log.debug("Устаревший lock не убрался (%s): %s", lock.name, e.__class__.__name__)
            return (
                "Документ «%s» заблокирован: Word не запущен, но рядом остался "
                "служебный файл «%s» — удали его и повтори" % (path.name, lock.name)
            )
    try:
        with open(str(path), "r+b"):
            pass
    except PermissionError as e:
        # Windows различает отказ прав (5) и «файл занят» (32): советы разные.
        if getattr(e, "winerror", None) == 32 or "being used" in str(e).lower():
            return "Документ «%s» занят другой программой — закрой его и повтори" % path.name
        return (
            "Документ «%s» защищён от записи: снимите атрибут «только чтение» "
            "(или сохраните копию под другим именем)" % path.name
        )
    except OSError:
        return "Документ «%s» недоступен для записи — проверь права на папку" % path.name
    return ""


def _document_busy(path: Path) -> bool:
    """Занят ли документ (совместимость): см. _document_problem."""
    return bool(_document_problem(path))


def _require_free(path: Path) -> None:
    """Перед запуском Word: документ не должен быть занят, а файл — только для чтения."""
    problem = _document_problem(path)
    if problem:
        raise DocError(problem)


#: Признаки «файл занят» в сообщении COM/Word — отдаём понятный текст.
_BUSY_MARKERS = (
    "being used by another",
    "in use by another",
    "locked for editing",
    "занят другим",
    "используется другим",
    "открыт в другой",
    "0x800a1520",
    "cannot access the file",
)


def _friendly_error(text: str, path=None) -> str:
    """Понятный текст ошибки Word вместо сырого COM-сообщения."""
    low = str(text or "").lower()
    if any(marker in low for marker in _BUSY_MARKERS):
        name = Path(str(path)).name if path else "документ"
        return "Документ «%s» открыт в Word — закрой его и повтори" % name
    return _short(text)


#: Найденный PowerShell запоминаем: поиск стоит запуска процесса (~0,7 с), а
#: зовётся он из каждого перечисления процессов Word — на аварийном пути это
#: складывалось в секунды (замер 19.11.2026: три перечисления ≈ 5,5 с).
_POWERSHELL_CACHED = None


def _powershell_exe():
    """PowerShell для COM: Windows PowerShell есть везде, pwsh — запасной."""
    global _POWERSHELL_CACHED
    if _POWERSHELL_CACHED is not None:
        return _POWERSHELL_CACHED or None
    for candidate in ("powershell.exe", "pwsh.exe"):
        try:
            subprocess.run(
                [candidate, "-NoProfile", "-Command", "exit 0"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
            _POWERSHELL_CACHED = candidate
            return candidate
        except (OSError, subprocess.SubprocessError):
            continue
    # Пустая строка значит «нет» — чтобы не искать заново на каждом вызове.
    _POWERSHELL_CACHED = ""
    return None


# --- отбор процессов Word для аварийного убийства ----------------------------


def _path_in_cmdline(path, cmdline: str) -> bool:
    """Есть ли наш путь в командной строке процесса (регистр и слэши не важны)."""
    needle = str(path or "").strip().strip('"')
    if not needle:
        return False
    needle = needle.replace("/", "\\").lower()
    hay = str(cmdline or "").replace("/", "\\").lower()
    return needle in hay


def _word_pids_to_kill(
    entries, doc_path, started_at, before_pids=None, tolerance: float = START_TOLERANCE
) -> list:
    """Какие WINWORD.EXE можно убивать: только НАШИ.

    `entries` — список словарей {"pid": int, "cmdline": str, "started": float}
    (время создания процесса в секундах, как time.time()). `before_pids` — PID
    процессов Word, которые жили ДО нашего запуска (снимок): их не убиваем
    никогда, даже если они выглядят как автоматизация.

    Правила:

    * путь к нашему документу в командной строке — наш процесс, убиваем;
    * процесс жил до нас — чужой, не трогаем (открытый у владельца документ);
    * «/n …» — интерактивный запуск Word (так открывают документ двойным щелчком
      или из проводника): не трогаем никогда, даже если процесс новый;
    * «/Automation» и процесс появился не раньше нашего запуска (с допуском) —
      наша автоматизация, убиваем;
    * всё прочее (интерактивный Word владельца, «/n "чужой.docx"») — не трогаем.

    Функция чистая: её проверяют тесты без запуска Word.
    """
    before = set()
    for pid in before_pids or []:
        try:
            before.add(int(pid))
        except (TypeError, ValueError):
            continue
    ours = []
    for item in entries or []:
        try:
            pid = int(item.get("pid") or 0)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        cmdline = str(item.get("cmdline") or "")
        if _path_in_cmdline(doc_path, cmdline):
            ours.append(pid)
            continue
        if pid in before:
            continue
        low = cmdline.lower()
        if "/n " in low or low.endswith("/n"):
            continue  # интерактивное окно человека — не наше
        if "/automation" not in low:
            continue
        started = item.get("started")
        if started is None:
            continue
        try:
            fresh = float(started) + float(tolerance) >= float(started_at)
        except (TypeError, ValueError):
            continue
        if fresh:
            ours.append(pid)
    return ours


def _word_pids_fast() -> list:
    """Есть ли вообще запущенный WINWORD — дёшево, через tasklist.

    Нужен как быстрый фильтр перед дорогим CIM-запросом: tasklist отвечает за
    0,1–0,3 с, а CIM — за 1,2–1,6 с, и платить это на КАЖДОМ перечислении
    незачем. Фильтр tasklist не используем намеренно: его имя («IMAGENAME»)
    переводится в русской Windows, а список процессов разбираем сами.
    """
    try:
        done = subprocess.run(
            ["tasklist", "/NH", "/FO", "CSV"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        # Не вышло дёшево — пусть решает дорогой путь: он же и точнее.
        return [-1]
    pids = []
    for line in _decode(done.stdout).splitlines():
        parts = [part.strip().strip('"') for part in line.split('","')]
        if len(parts) >= 2 and parts[0].upper().endswith("WINWORD.EXE"):
            try:
                pids.append(int(parts[1]))
            except ValueError:
                continue
    return pids


#: Кэш перечисления процессов Word. Внутри одной операции оно зовётся трижды,
#: а каждый вызов — tasklist (0,1–0,3 с) плюс CIM (1,2–1,6 с); замер 19.11.2026:
#: три перечисления ≈ 5,5 с чистых потерь. Список процессов за пару секунд не
#: меняется, поэтому держим короткий кэш. Для проверки ПОСЛЕ убийства кэш
#: обходим (`fresh=True`) — там нужна правда, а не память.
WORD_PROCESSES_TTL = 3.0
_WORD_PROCESSES_CACHE = {"at": 0.0, "entries": []}


def _word_processes(fresh: bool = False) -> list:
    """Процессы WINWORD.EXE: короткий кэш вокруг дорогого перечисления."""
    now = time.monotonic()
    if (
        not fresh
        and _WORD_PROCESSES_CACHE["at"]
        and now - _WORD_PROCESSES_CACHE["at"] < WORD_PROCESSES_TTL
    ):
        return list(_WORD_PROCESSES_CACHE["entries"])
    entries = _word_processes_uncached()
    _WORD_PROCESSES_CACHE.update(at=now, entries=entries)
    return list(entries)


def _word_processes_uncached() -> list:
    """Список процессов WINWORD.EXE: pid, командная строка, время создания.

    Читаем через CIM (без pywin32). Ошибки не поднимаем: это аварийный путь.
    Сначала дёшево проверяем, есть ли Word вообще: если нет — сразу пусто, без
    CIM. Именно этот случай самый частый, и он же был самым медленным.
    """
    if not _word_pids_fast():
        return []
    exe = _powershell_exe()
    if exe is None:
        return []
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "Get-CimInstance Win32_Process -Filter \"Name='WINWORD.EXE'\" | "
        "ForEach-Object { $t=$_.CreationDate; "
        "Write-Output ($_.ProcessId.ToString() + '|' + "
        "$(if ($t) { $t.ToUniversalTime().ToString('o') } else { '' }) + '|' + $_.CommandLine) }"
    )
    try:
        done = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    entries = []
    for line in _decode(done.stdout).splitlines():
        parts = line.split("|", 2)
        if len(parts) < 2:
            continue
        pid_text, created = parts[0].strip(), parts[1].strip()
        cmdline = parts[2] if len(parts) > 2 else ""
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        entries.append({"pid": pid, "started": _parse_time(created), "cmdline": cmdline})
    return entries


def _parse_time(value: str):
    """Время создания процесса из ISO-строки CIM — в секунды time.time()."""
    if not value:
        return None
    import datetime

    text = value.strip().replace("Z", "+00:00")
    try:
        moment = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.timestamp()


def _kill_word_tree(process, doc_path, started_at, before_pids=None) -> tuple:
    """Убивает наше дерево процессов и только наши экземпляры Word.

    Возвращает (убитые pid, оставшиеся наши pid). Оставшиеся проверяются после
    убийства: прежде чем сказать пользователю «отменено», убеждаемся, что Word с
    нашим документом действительно не держит файл.
    """
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
    except Exception:  # noqa: BLE001 — не вышло деревом, попробуем точечно
        try:
            process.kill()
        except Exception:  # noqa: BLE001
            pass
    killed = []
    for pid in _word_pids_to_kill(_word_processes(), doc_path, started_at, before_pids):
        try:
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
            killed.append(pid)
        except Exception:  # noqa: BLE001 — чужой процесс не должен ронять нас
            continue
    if killed:
        _log.warning("Аварийно остановлены процессы Word: %s", killed)
        # Список процессов изменился нашими руками — кэш больше не правда.
        _WORD_PROCESSES_CACHE.update(at=0.0, entries=[])
    remaining = _word_pids_to_kill(_word_processes(fresh=True), doc_path, started_at, before_pids)
    return killed, remaining


# --- запуск скрипта Word -----------------------------------------------------


def _run_word(script: str, timeout: float = DEFAULT_TIMEOUT, doc_path=None, env_extra=None) -> str:
    """Выполняет скрипт PowerShell с COM-кодом Word в отдельном процессе.

    Жёсткий таймаут: по истечении убиваем дерево процессов и только НАШИ
    экземпляры Word (`_word_pids_to_kill`), наружу уходит DocError с понятным
    текстом. Возвращает stdout (метки в скриптах латиницей: консоль OEM).
    """
    if timeout <= 0:
        raise DocError("Таймаут должен быть больше нуля")
    exe = _powershell_exe()
    if exe is None:
        raise DocError("PowerShell не найден — работа с Word недоступна")
    env = dict(os.environ)
    env["KARA_WORD_PATH"] = str(doc_path or "")
    for key, value in (env_extra or {}).items():
        env[str(key)] = str(value)
    # Снимок процессов Word ДО запуска: чужие окна владельца (например, открытый
    # «Реферат») не должны попасть под аварийное убийство ни при каких условиях.
    before_pids = [item["pid"] for item in _word_processes()]
    if before_pids:
        _log.info(
            "Word уже запущен (pid: %s) — работаю аккуратно, чужие окна не трогаю",
            before_pids,
        )
    started_at = time.time()
    process = None
    try:
        process = subprocess.Popen(
            [exe, "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        try:
            out, errors = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _killed, remaining = _kill_word_tree(process, doc_path, started_at, before_pids)
            note = ""
            if remaining:
                note = " (процесс Word не удалось остановить: %s)" % remaining
            raise DocError(
                "Word не ответил за %.0f с — действие отменено, файл не изменён%s"
                % (timeout, note)
            ) from None
    except DocError:
        raise
    except OSError as e:
        raise DocError("Не смогла запустить Word: %s" % _short(e)) from e
    if process.returncode != 0:
        raise DocError(
            "Word не справился (код %s): %s"
            % (process.returncode, _friendly_error(_decode(errors), doc_path))
        )
    return _decode(out)


#: Открытие документа без единого диалога и закрытие без сохранения изменений.
_OPEN = (
    "$ErrorActionPreference='Stop';"
    "$path=$env:KARA_WORD_PATH;"
    "$word=New-Object -ComObject Word.Application;"
    "$word.Visible=$false; $word.DisplayAlerts=0; $word.ScreenUpdating=$false;"
    "$doc=$null;"
    "try {"
    "  $doc=$word.Documents.Open($path,$false,$false,$false);"
)
_CLOSE = (
    "} finally {"
    "  if ($doc -ne $null) { try { $doc.Close(0) } catch {} }"
    "  try { $word.Quit() } catch {}"
    "  try { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($word) } catch {}"
    "}"
)


def _stat(out: str, name: str):
    """Число из строки вида «PAGES=7» (метки латиницей — консоль OEM)."""
    prefix = name.upper() + "="
    for line in str(out or "").splitlines():
        line = line.strip()
        if line.upper().startswith(prefix):
            try:
                return int(line[len(prefix):].strip())
            except ValueError:
                return None
    return None


def update_fields(path: str, timeout: float = DEFAULT_TIMEOUT) -> str:
    """Обновляет поля и автосодержание в Word и сохраняет документ.

    Возвращает строку для модели: что сделано (и сколько стало страниц).
    """
    _require_word()
    p = _require_docx(path)
    _require_free(p)
    script = (
        _OPEN
        + "  $doc.Fields.Update();"
        "  foreach ($toc in $doc.TablesOfContents) { $toc.Update() }"
        "  $doc.Repaginate();"
        "  $pages=$doc.ComputeStatistics(%d);" % WD_STATISTIC_PAGES
        + "  $doc.Save();"
        '  Write-Output ("PAGES=" + $pages);'
        + _CLOSE
    )
    out = _run_word(script, timeout=timeout, doc_path=p)
    pages = _stat(out, "PAGES")
    _log.info("Поля и содержание обновлены в %s (страниц: %s)", p.name, pages)
    tail = " (страниц: %d)" % pages if pages else ""
    return "Содержание и поля обновлены в «%s»%s" % (p.name, tail)


def page_count(path: str, timeout: float = DEFAULT_TIMEOUT) -> int:
    """Число страниц документа по данным Word (wdStatisticPages)."""
    _require_word()
    p = _require_docx(path)
    _require_free(p)
    script = (
        _OPEN
        + "  $doc.Repaginate();"
        "  $pages=$doc.ComputeStatistics(%d);" % WD_STATISTIC_PAGES
        + '  Write-Output ("PAGES=" + $pages);'
        + _CLOSE
    )
    out = _run_word(script, timeout=timeout, doc_path=p)
    pages = _stat(out, "PAGES")
    if not pages:
        raise DocError("Word не сообщил число страниц для «%s»" % p.name)
    _log.info("Страниц в %s: %d", p.name, pages)
    return int(pages)


def export_pdf(path: str, dst: str = None, timeout: float = DEFAULT_TIMEOUT) -> str:
    """Сохраняет документ в PDF средствами Word (wdExportFormatPDF)."""
    _require_word()
    p = _require_docx(path)
    _require_free(p)
    target = Path(str(dst)) if dst else p.with_suffix(".pdf")
    script = (
        _OPEN
        + "  $doc.ExportAsFixedFormat($env:KARA_WORD_PDF,%d);" % WD_EXPORT_FORMAT_PDF
        + '  Write-Output "PDF=ok";'
        + _CLOSE
    )
    out = _run_word(script, timeout=timeout, doc_path=p, env_extra={"KARA_WORD_PDF": target})
    if "PDF=OK" not in str(out).upper():
        raise DocError("Word не подтвердил экспорт PDF для «%s»" % p.name)
    if not target.exists():
        raise DocError("Word не создал PDF: %s" % target.name)
    size = target.stat().st_size
    if size <= 0:
        raise DocError("PDF получился пустым: %s" % target.name)
    _log.info("PDF из Word: %s (%d байт)", target, size)
    return "PDF сохранён: %s (%d КБ)" % (target, max(1, size // 1024))


def _font_name(font: str) -> str:
    """Имя шрифта для PowerShell: кавычки внутри не должны ломать скрипт."""
    return str(font).replace("'", "''")


def _positive(value):
    """Число больше нуля — иначе None (значение просто пропускаем)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def apply_format(path: str, spec: dict, timeout: float = DEFAULT_TIMEOUT) -> str:
    """Применяет оформление Word: шрифт, кегль, интервал, поля, ориентация, нумерация.

    `spec` (все ключи необязательны):
    * font — имя шрифта, size — кегль в пунктах;
    * line_spacing — множитель междустрочного интервала (1.5 и т.п.);
    * margins_cm — {"left", "right", "top", "bottom"} в сантиметрах;
    * orientation — "portrait" или "landscape";
    * heading_numbers — True: включить нумерацию заголовков (автосодержание).

    Возвращает строку для модели о том, что применено.
    """
    _require_word()
    p = _require_docx(path)
    _require_free(p)
    spec = spec if isinstance(spec, dict) else {}
    done = []
    body = []
    # Порядок важен: сначала ориентация, потом поля. Word, у которого меняют
    # ориентацию ПОСЛЕ полей, пересчитывает их «по кругу» (проверено: поля
    # left 3 / top 2 см превращались в top 3 / right 2 см).
    orientation = str(spec.get("orientation") or "").strip().lower()
    if orientation in ORIENTATIONS:
        body.append("  $doc.PageSetup.Orientation=%d;" % ORIENTATIONS[orientation])
        done.append("ориентация %s" % ("книжная" if orientation == "portrait" else "альбомная"))
    margins = spec.get("margins_cm") or {}
    if isinstance(margins, dict):
        for key, prop in (
            ("left", "LeftMargin"),
            ("right", "RightMargin"),
            ("top", "TopMargin"),
            ("bottom", "BottomMargin"),
        ):
            value = _positive(margins.get(key))
            if value:
                body.append("  $doc.PageSetup.%s=%s;" % (prop, value * POINTS_PER_CM))
                done.append("поле %s %g см" % (key, value))
    font = str(spec.get("font") or "").strip()
    if font:
        body.append("  $doc.Content.Font.Name='%s';" % _font_name(font))
        done.append("шрифт %s" % font)
    size = _positive(spec.get("size"))
    if size:
        body.append("  $doc.Content.Font.Size=%s;" % size)
        done.append("кегль %g" % size)
    spacing = _positive(spec.get("line_spacing"))
    if spacing:
        # wdLineSpaceMultiple = 5: интервал задаётся в пунктах, 12 пт = одинарный.
        body.append("  $doc.Content.ParagraphFormat.LineSpacingRule=5;")
        body.append("  $doc.Content.ParagraphFormat.LineSpacing=%s;" % (12.0 * spacing))
        done.append("интервал %g" % spacing)
    if spec.get("heading_numbers"):
        body.append("  $doc.Content.ListFormat.ApplyOutlineNumberDefault();")
        done.append("нумерация заголовков")
    if not body:
        raise DocError("Не поняла, что менять в оформлении: пустой набор")
    script = _OPEN + "".join(body) + "  $doc.Save();" + '  Write-Output "FMT=ok";' + _CLOSE
    out = _run_word(script, timeout=timeout, doc_path=p)
    if "FMT=OK" not in str(out).upper():
        raise DocError("Word не подтвердил оформление «%s»" % p.name)
    _log.info("Оформление Word в %s: %s", p.name, ", ".join(done))
    return "Оформила «%s»: %s" % (p.name, ", ".join(done))
