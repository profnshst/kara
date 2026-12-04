# Вопрос: как надёжно привязаться к УЖЕ ЗАПУЩЕННОМУ Excel из дочернего процесса Python?

## Коротко о задаче

Есть приложение «Кара» (Python 3.12, Windows). Ему нужно **писать в тот документ, который
пользователь уже открыл** в Word или Excel — по адресу (ячейка/диапазон, абзац/закладка), не
создавая новых документов и не запуская скрытых экземпляров. Своего COM-доступа в Python нет
(нет `pywin32` и добавлять его не хочется), поэтому COM вызывается через **Windows PowerShell**,
который запускается дочерним процессом.

**Word — работает.** **Excel — не работает**, и я не могу понять причину. Ниже всё, что проверено
замерами, и два скрипта: один привязывается успешно, второй — нет.

## Среда (замерено, не предположения)

* Windows, настольный Excel. PowerShell 5.1 вызывается по абсолютному пути
  `C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe` с `-NoProfile -NonInteractive
  -ExecutionPolicy Bypass -File <файл.ps1>` (файл в UTF-8 **с BOM**, переводы строк CRLF).
  Седьмая версия (`pwsh`) не используется: в ней нет `Marshal.GetActiveObject`.
* Родитель — процесс Python 3.12; переменные окружения (в том числе `SystemRoot`) наследуются.
* Excel открывает книгу пользователь (двойной щелчок в проводнике).

## Факт 1: Excel не отдаётся через таблицу запущенных объектов

```
[Runtime.InteropServices.Marshal]::GetActiveObject('Excel.Application')
  → MethodInvocationException: Operation unavailable
    (Exception from HRESULT: 0x800401E3 (MK_E_UNAVAILABLE))
```

Одинаково на 5.1 и на `pwsh`. При этом Excel запущен и книга в нём открыта. У Word такой проблемы
нет: `GetActiveObject('Word.Application')` возвращает приложение, и запись в открытый документ
работает.

Похоже, это известное поведение Excel: он не регистрируется в ROT, в частности когда включена
настройка «Игнорировать другие приложения, использующие DDE». **Правильно ли это объяснение, и
какие ещё причины дают `MK_E_UNAVAILABLE`?**

## Факт 2: привязка через окно РАБОТАЕТ — в одном скрипте

Скрипт A (сокращённо) привязывается успешно и печатает `>>> OK CHEREZ MAIN, knig: N`:

```powershell
$code = @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public static class KaraOle {
  [DllImport("oleacc.dll")]
  public static extern int AccessibleObjectFromWindow(IntPtr hwnd, uint id, ref Guid iid,
      [MarshalAs(UnmanagedType.IUnknown)] out object obj);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  public static extern IntPtr FindWindowEx(IntPtr parent, IntPtr child, string cls, string title);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  public static extern int GetClassName(IntPtr hwnd, StringBuilder name, int count);
}
"@
Add-Type -TypeDefinition $code
$iid = [Guid]'00020400-0000-0000-C000-000000000046'
$nativeom = [uint32]4294967280      # 0xFFFFFFF0: иначе PowerShell видит -16 и падает
$obj = $null; $g = $iid
$hr = [KaraOle]::AccessibleObjectFromWindow($p.MainWindowHandle, $nativeom, [ref]$g, [ref]$obj)
# $obj.Application.Workbooks.Count — верное число книг
```

## Факт 3: тот же приём в другом скрипте — не находит приложение

Скрипт B (`window_attach.ps1`, тот же `AccessibleObjectFromWindow` на `MainWindowHandle` процесса
`EXCEL`, тот же `[uint32]4294967280`, тот же GUID) возвращает `$null`, и вызывающая сторона получает
тот же `MK_E_UNAVAILABLE`. Ошибок C# нет (`Add-Type` успешен — я специально перестал глушить ошибки),
процесс Excel найден, `MainWindowHandle` ненулевой.

**Главный вопрос: чем может отличаться успешный и неуспешный вызовы, если техника одна и та же?**
Что именно надо смотреть, чтобы это различие поймать (например, в каком сеансе/целостности находится
процесс, требуется ли `CoInitialize`/STA, влияет ли то, что Excel запущен «не в том» сеансе
рабочего стола, или `AccessibleObjectFromWindow` требует, чтобы окно было не минимизировано)?

## Что уже проверено и НЕ помогло (прошу не повторять)

1. `GetActiveObject` из 5.1 по абсолютному пути — `MK_E_UNAVAILABLE` (и из 7 — метода нет).
2. `0xFFFFFFF0` как `[uint32]4294967280` (иначе PowerShell падает на преобразовании в `UInt32`).
3. Файл `.ps1` в UTF-8 **с BOM** и **CRLF**; запуск через `-File`, а не `-Command` (в `-Command`
   здесь-строки с C# разбирались иначе).
4. Поиск дочернего окна листа `EXCEL7` через `FindWindowEx` и попытка `OBJID_NATIVEOM` по нему —
   в одном замере дочернее окно не нашлось вовсе (`child=0`).
5. Отказ от `New-Object -ComObject` как способа «дотянуться»: он создаёт НЕВИДИМЫЙ экземпляр,
   который перехватывает привязку, и открытая книга остаётся нетронутой.
6. Проверка процессов через `tasklist` (без локализованных фильтров `/FI`).

## Что нужно от ответа

1. **Точный минимальный рецепт** привязки к уже запущенному Excel (в том числе открытому из
   проводника) из дочернего процесса Python, когда `GetActiveObject` даёт `MK_E_UNAVAILABLE`:
   какие оконные классы перебирать (`XLMAIN`? `EXCEL7`? вложенность?), на каком окне вызывать
   `AccessibleObjectFromWindow`, нужен ли `OBJID_NATIVEOM` или `OBJID_CLIENT`, требуется ли
   `CoInitializeEx`/STA-поток, и что именно возвращает объект (Application или Window).
2. **Причина расхождения** между скриптами A и B: что диагностировать и как.
3. Если обход через окно — тупик, **какой способ считается правильным** для такой задачи
   (например, `GetObject` по пути файла: `[Microsoft.VisualBasic.Interaction]::GetObject($path, ...)`
   или `IROTView`/`IRunningObjectTable` с перебором, или что-то ещё), при условии, что скрытые
   экземпляры создавать НЕЛЬЗЯ.
4. Как узнать **путь открытого файла**, если привязка к приложению пока не удаётся (например, по
   заголовку окна процесса), чтобы использовать его в `GetObject`.

## Что могу предоставить дополнительно

Замеры на живой машине: список окон Excel с классами, значения `MainWindowHandle`, коды `HRESULT`,
вывод `Add-Type`, а также то, что вернёт любой предложенный диагностический скрипт. Готов прогнать
и прислать результат.
