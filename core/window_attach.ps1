# Привязка к УЖЕ ЗАПУЩЕННОМУ Office: GetActiveObject, а если он не отдаёт
# приложение — через ОКНО этого приложения.
#
# Почему так: Excel, открытый из проводника, НЕ регистрируется в таблице
# запущенных объектов, и GetActiveObject падает с MK_E_UNAVAILABLE (0x800401E3).
# Проверено замером 04.12.2026: и на Windows PowerShell 5.1, и на седьмой версии
# одинаково. Привязка через окно (oleacc + OBJID_NATIVEOM) при этом работает.
#
# Файл держим отдельно от Python-строки: так его можно проверить разбором
# PowerShell и держать в UTF-8 с BOM (иначе 5.1 читает cp1251 и кириллица
# ломает строки — живой случай 04.12.2026).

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
}
"@

function Get-KaraAppByWindow([string]$process) {
  if (-not ('KaraOle' -as [type])) {
    # Ошибку НЕ глотаем: молчаливый возврат $null стоил мне получаса отладки
    # (живой случай 04.12.2026). Если тип не собрался — пусть это будет видно.
    try {
      Add-Type -TypeDefinition $KaraOleCode -ErrorAction Stop
    } catch {
      Write-Output ('FAIL|C# не собрался: ' + $_.Exception.Message)
      return $null
    }
  }
  if (-not ('KaraOle' -as [type])) {
    Write-Output 'FAIL|тип KaraOle недоступен'
    return $null
  }
  $iid = [Guid]'00020400-0000-0000-C000-000000000046'
  # OBJID_NATIVEOM = 0xFFFFFFF0. В PowerShell это ОТРИЦАТЕЛЬНОЕ число, поэтому
  # передаём беззнаковое: иначе «Cannot convert value -16 to type UInt32».
  $nativeom = [uint32]4294967280
  foreach ($p in (Get-Process -Name $process -ErrorAction SilentlyContinue)) {
    $main = $p.MainWindowHandle
    if (-not $main -or $main -eq 0) { continue }
    foreach ($target in @($main)) {
      $obj = $null
      $guid = $iid
      $hr = 1
      try { $hr = [KaraOle]::AccessibleObjectFromWindow($target, $nativeom, [ref]$guid, [ref]$obj) } catch { continue }
      if ($hr -ne 0 -or $null -eq $obj) { continue }
      $app = $null
      try { $app = $obj.Application } catch { }
      if (-not $app) { try { if ($obj.Workbooks) { $app = $obj } } catch { } }
      if (-not $app) { try { if ($obj.Documents) { $app = $obj } } catch { } }
      if ($app) { return $app }
    }
  }
  return $null
}

function Get-KaraApp([string]$id) {
  $m = ''
  try { return [Runtime.InteropServices.Marshal]::GetActiveObject($id) }
  catch { $m = $_.Exception.Message }
  $proc = ''
  if ($id -eq 'Excel.Application') { $proc = 'EXCEL' }
  elseif ($id -eq 'Word.Application') { $proc = 'WINWORD' }
  if ($proc) {
    $app = Get-KaraAppByWindow $proc
    if ($app) { return $app }
  }
  if ($env:KARA_LIVE_ALLOW_CREATE -eq '1') { return (New-Object -ComObject $id) }
  throw ('Приложение запущено, но не отдаёт себя: ' + $m + '. Разверни окно приложения и повтори.')
}