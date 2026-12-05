# Привязка к УЖЕ ЗАПУЩЕННОМУ Office. Канонический путь для Excel: перебор
# верхнеуровневых окон класса XLMAIN, затем дочернее EXCEL7, затем
# AccessibleObjectFromWindow с OBJID_NATIVEOM (рецепт Microsoft KB 316125).
#
# Почему НЕ через таблицу запущенных объектов (ROT): Word регистрирует
# Word.Application сразу и держит, поэтому GetActiveObject для него работает.
# Excel регистрирует Excel.Application ЛЕНИВО — фактически после активации окна,
# а в SDI (Excel 2013+) регистрация ещё капризнее. Отсюда MK_E_UNAVAILABLE.
#
# ВАЖНО при отладке: AccessibleObjectFromWindow НЕ возвращает MK_E_UNAVAILABLE —
# этот код приходит только от ROT-поиска (GetActiveObject/GetObject/BindToMoniker).
# Поэтому, если наверх уходит MK_E_UNAVAILABLE, значит оконный вызов не сработал, а
# его собственный код возврата надо печатать: hr по каждому окну.
#
# Файл держим отдельно от Python-строки: проверяется разбором PowerShell и хранится
# в UTF-8 с BOM и CRLF (5.1 иначе читает cp1251, и кириллица ломает строки).

$ErrorActionPreference = 'Continue'
$KaraOleCode = @"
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
  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  public static extern int GetWindowText(IntPtr hwnd, StringBuilder name, int count);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  public static extern uint GetWindowThreadProcessId(IntPtr hwnd, ref uint processId);
  [DllImport("user32.dll")]
  public static extern bool IsHungAppWindow(IntPtr hwnd);
}
"@

function Get-KaraOleReady {
  if (-not ('KaraOle' -as [type])) {
    try { Add-Type -TypeDefinition $KaraOleCode -ErrorAction Stop } catch { return $false }
  }
  return [bool]('KaraOle' -as [type])
}

# Возвращает хэш: App (приложение или окно), Class (XLMAIN/EXCEL7), Hr, Pid, Title.
function Get-KaraExcelByWindow {
  if (-not (Get-KaraOleReady)) { return $null }
  $iid = [Guid]'00020400-0000-0000-C000-000000000046'
  # OBJID_NATIVEOM = 0xFFFFFFF0. В PowerShell это ОТРИЦАТЕЛЬНОЕ число, поэтому
  # передаём беззнаковое: иначе «Cannot convert value -16 to type UInt32».
  $nativeom = [uint32]4294967280
  $prev = [IntPtr]::Zero
  while ($true) {
    # Перебор по КЛАССУ, а не по процессам: в SDI на каждую книгу свой XLMAIN,
    # и «процесс» может оказаться скрытым остатком без документного окна.
    $main = [KaraOle]::FindWindowEx([IntPtr]::Zero, $prev, 'XLMAIN', $null)
    if ($main -eq [IntPtr]::Zero) { return $null }
    $prev = $main
    $child = [KaraOle]::FindWindowEx($main, [IntPtr]::Zero, 'EXCEL7', $null)
    foreach ($pair in @(
        @{ H = $child; C = 'EXCEL7' },
        @{ H = $main; C = 'XLMAIN' })) {
      $hwnd = $pair.H
      if ($hwnd -eq [IntPtr]::Zero) { continue }
      if ([KaraOle]::IsHungAppWindow($hwnd)) { continue }
      $obj = $null
      $guid = $iid
      # ref Guid и out object с MarshalAs(IUnknown) — как в каноне: голый object
      # маршалит нулевой указатель и всегда даёт null.
      $hr = 1
      try { $hr = [KaraOle]::AccessibleObjectFromWindow($hwnd, $nativeom, [ref]$guid, [ref]$obj) } catch { continue }
      if ($hr -ne 0 -or $null -eq $obj) { continue }
      $app = $null
      # На EXCEL7 приходит Excel.Window -> .Application; на XLMAIN обычно сразу
      # Application (Application.Application — сам себя). Workbooks есть только
      # у Application — так их и различаем.
      try { $app = $obj.Application } catch { }
      if ($null -eq $app) { continue }
      # Книг может быть и НОЛЬ: привязываемся к приложению, а выбор книги и
      # проверку «та ли это книга» делает вызывающая сторона. Требовать книгу
      # здесь нельзя: Excel с закрытой книгой — обычное состояние, а требование
      # превращало это в «приложение не отдаёт себя» (живой случай 04.12.2026).
      $books = 0
      try { $books = [int]$app.Workbooks.Count } catch { }
      $procId = [uint32]0
      [void][KaraOle]::GetWindowThreadProcessId($main, [ref]$procId)
      $title = New-Object Text.StringBuilder 512
      [void][KaraOle]::GetWindowText($main, $title, 512)
      return @{ App = $app; Class = $pair.C; Hr = $hr; Pid = $procId; Title = $title.ToString() }
    }
  }
  return $null
}

function Get-KaraWordByWindow {
  if (-not (Get-KaraOleReady)) { return $null }
  $iid = [Guid]'00020400-0000-0000-C000-000000000046'
  $nativeom = [uint32]4294967280
  $prev = [IntPtr]::Zero
  while ($true) {
    $main = [KaraOle]::FindWindowEx([IntPtr]::Zero, $prev, 'OpusApp', $null)
    if ($main -eq [IntPtr]::Zero) { return $null }
    $prev = $main
    $child = [KaraOle]::FindWindowEx($main, [IntPtr]::Zero, '_WwG', $null)
    foreach ($hwnd in @($child, $main)) {
      if ($hwnd -eq [IntPtr]::Zero) { continue }
      $obj = $null
      $guid = $iid
      try { $hr = [KaraOle]::AccessibleObjectFromWindow($hwnd, $nativeom, [ref]$guid, [ref]$obj) } catch { continue }
      if ($hr -ne 0 -or $null -eq $obj) { continue }
      $app = $null
      try { $app = $obj.Application } catch { }
      if ($null -eq $app) { continue }
      try { if ([int]$app.Documents.Count -lt 1) { continue } } catch { }
      return $app
    }
  }
  return $null
}


# Excel «занят», когда владелец стоит в ячейке в режиме правки или открыт модальный
# диалог: COM отвечает RPC_E_CALL_REJECTED (0x80010001) или RPC_E_RETRYLATER
# (0x8001010A). Без повтора Кара «не смогла» бы на ровном месте (совет старшей модели).
function Invoke-KaraBusy([scriptblock]$block) {
  for ($i = 0; $i -lt 12; $i++) {
    try { return (& $block) }
    catch {
      $hr = $_.Exception.HResult -band 0xFFFFFFFF
      if ($hr -eq 0x80010001 -or $hr -eq 0x8001010A) { Start-Sleep -Milliseconds 250; continue }
      throw
    }
  }
  throw 'Excel занят: не дождался освобождения. Выйди из режима правки ячейки и повтори.'
}

# Заголовки открытых окон Office — самая дешёвая предпроверка, без COM и без C#.
# Заголовок SDI-окна Excel: «ИмяФайла.xlsx - Excel», у Word — «Документ1 - Word».
# По нему видно, ОТКРЫТ ли документ, ДО попытки привязки: тогда «файл не открыт» —
# нормальный ответ, а не сбой (совет старшей модели 04.12.2026).
function Get-KaraOfficeTitles([string]$kind) {
  if (-not (Get-KaraOleReady)) { return }
  $classes = @()
  if ($kind -eq 'excel') { $classes = @('XLMAIN') }
  elseif ($kind -eq 'word') { $classes = @('OpusApp') }
  else { $classes = @('XLMAIN', 'OpusApp') }
  foreach ($cls in $classes) {
    $prev = [IntPtr]::Zero
    while ($true) {
      $hwnd = [KaraOle]::FindWindowEx([IntPtr]::Zero, $prev, $cls, $null)
      if ($hwnd.ToInt64() -eq 0) { break }
      $prev = $hwnd
      $text = New-Object Text.StringBuilder 512
      [void][KaraOle]::GetWindowText($hwnd, $text, 512)
      $procId = [uint32]0
      [void][KaraOle]::GetWindowThreadProcessId($hwnd, [ref]$procId)
      'TITLE|' + $cls + '|' + $procId + '|' + $text.ToString()
    }
  }
}
function Get-KaraApp([string]$id) {
  # Порядок: сначала ОКНО (канон для Excel и надёжно для Word), затем ROT.
  $found = $null
  if ($id -eq 'Excel.Application') { $found = Get-KaraExcelByWindow }
  elseif ($id -eq 'Word.Application') { $found = Get-KaraWordByWindow }
  if ($found) {
    if ($found -is [hashtable]) { return $found.App }
    return $found
  }
  try { return [Runtime.InteropServices.Marshal]::GetActiveObject($id) } catch { $rot = $_.Exception.Message }
  if ($env:KARA_LIVE_ALLOW_CREATE -eq '1') { return (New-Object -ComObject $id) }
  throw ('Приложение запущено, но не отдаёт себя. Оконная привязка не нашла окно с документом, ' +
         'а поиск в таблице объектов ответил: ' + $rot + '. Проверь: не в защищённом ли просмотре ' +
         'файл и не остался ли скрытый экземпляр (Get-Process EXCEL).')
}