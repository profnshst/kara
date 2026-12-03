# -*- coding: utf-8 -*-
"""Живая проверка совместной работы в ОТКРЫТОМ документе Word и Excel.

Что делает: поднимает Word и Excel со временными документами, подключается к ним
новым модулем `core/live_office.py` (тот самый путь, которым будет ходить Кара),
читает состояние, пишет по адресу и проверяет результат. Документы закрываются
БЕЗ сохранения — проверка не оставляет следов.

Запуск: .venv\\Scripts\\python.exe scripts\\check_live_office.py
"""

import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KARA_DATA_DIR", tempfile.mkdtemp(prefix="kara_live_check_"))

from core import live_office as live  # noqa: E402


def ps(script: str, timeout: float = 60.0) -> str:
    """PowerShell для подготовки и уборки стенда."""
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=timeout,
    )
    return (result.stdout or "") + (result.stderr or "")


def check_word(workdir: pathlib.Path) -> bool:
    path = workdir / "kara_live_word.docx"
    print("  Word: поднимаю документ %s" % path.name)
    ps(
        "$ErrorActionPreference='Stop';"
        "$w=New-Object -ComObject Word.Application; $w.Visible=$false;"
        "$d=$w.Documents.Add();"
        "$d.Content.InsertAfter('Первый абзац от владельца.');"
        "$d.SaveAs([ref]'%s',[ref]16);" % str(path).replace("'", "''")
    )
    try:
        state = live.word_info()
        if not state.get("running"):
            print("  ПРОВАЛ: Word запущен, но модуль его не видит")
            return False
        print("    вижу: открыт «%s», страниц %s" % (state.get("active"), state.get("pages") or "?"))
        print("    читаю: %r" % live.read("word")[:60])
        before = live.read("word")
        result = live.write("word", "end", "\nВторой абзац — от Кары.")
        after = live.read("word")
        print("    запись: %s" % result)
        ok = "от Кары" in after and len(after) > len(before)
        print("    в документе появился текст Кары: %s" % ok)
        return ok
    finally:
        ps(
            "$w=[Runtime.InteropServices.Marshal]::GetActiveObject('Word.Application');"
            "foreach ($d in $w.Documents) { $d.Close(0) }; $w.Quit()"
        )
        if path.exists():
            path.unlink()


def check_excel(workdir: pathlib.Path) -> bool:
    path = workdir / "kara_live_excel.xlsx"
    print("  Excel: поднимаю книгу %s" % path.name)
    ps(
        "$ErrorActionPreference='Stop';"
        "$e=New-Object -ComObject Excel.Application; $e.Visible=$false; $e.DisplayAlerts=$false;"
        "$b=$e.Workbooks.Add();"
        "$b.Worksheets.Item(1).Range('A1').Value2='Исходное значение';"
        "$b.SaveAs('%s');" % str(path).replace("'", "''")
    )
    try:
        state = live.excel_info()
        if not state.get("running"):
            print("  ПРОВАЛ: Excel запущен, но модуль его не видит")
            return False
        print("    вижу: книга «%s», лист «%s»" % (state.get("active"), state.get("sheet")))
        print("    читаю A1: %r" % live.read("excel", "A1").strip())
        result = live.write("excel", "B2", "42 от Кары", as_formula=False)
        print("    запись: %s" % result)
        formula = live.write("excel", "C3", "=СУММ(10;32)", as_formula=True)
        print("    формула: %s" % formula)
        read_back = live.read("excel", "B2:C3")
        print("    читаю B2:C3:\n%s" % "".join("      " + line + "\n" for line in read_back.splitlines()))
        return "42 от Кары" in read_back and "42" in read_back
    finally:
        ps(
            "$e=[Runtime.InteropServices.Marshal]::GetActiveObject('Excel.Application');"
            "foreach ($b in $e.Workbooks) { $b.Close($false) }; $e.Quit()"
        )
        if path.exists():
            path.unlink()


def main() -> int:
    # НИКОГДА не запускаем проверку поверх открытых у владельца приложений: она
    # поднимает свой экземпляр и в уборке ЗАКРЫВАЕТ документы — а если Word уже
    # открыт, COM отдаст именно его, и уборка закрыла бы несохранённую работу.
    for app, title in (("word", "Word"), ("excel", "Excel")):
        if live.running(app):
            print("  %s уже запущен у владельца — проверку не запускаю, "
                  "чтобы не закрыть его документы. Закрой %s и повтори." % (title, title))
            return 2
    workdir = pathlib.Path(tempfile.mkdtemp(prefix="kara_live_files_"))
    print("Стенд: %s" % workdir)
    results = {}
    results["word"] = check_word(workdir)
    results["excel"] = check_excel(workdir)
    print()
    for name, ok in results.items():
        print("  %-6s: %s" % (name, "ок" if ok else "ПРОВАЛ"))
    ok = all(results.values())
    print("ИТОГ: %s" % ("совместная работа в открытом документе работает" if ok else "есть проблемы"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
