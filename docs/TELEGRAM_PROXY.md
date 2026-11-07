# Telegram Desktop и прокси: диагностика за 5 минут

Повторяемый метод для случая «чаты не грузятся». Только чтение: ни одна из
команд ниже ничего не меняет, не перезапускает и не требует администратора.
Диагностика — на машине владельца Windows.

## 0. Что считаем симптомом

* Окно Telegram висит на «Connecting…» / «Обновление…», список чатов пустой.
* В `%APPDATA%\Telegram Desktop\log.txt` появляются строки `Config Error:
  Failed to parse dns response JSON…` / `Could not find Answer in dns response
  JSON.` (это признак, что Telegram ушёл в резервный путь получения конфига, а
  не причина сбоя).
* Медиа/стикеры/аватары не грузятся, а текст иногда ходит — тогда виноват не
  основной путь, а CDN-диапазоны или сам прокси-провайдер.

## 1. Собрать факты (копировать блоком)

```powershell
# 1.1 Telegram: версия, путь, соединения (что и куда он держит)
$tg = Get-Process Telegram -ErrorAction SilentlyContinue
$tg | ForEach-Object { "$($_.Id) $($_.Path)" }
(Get-Item "$env:APPDATA\Telegram Desktop\Telegram.exe").VersionInfo.FileVersion
Get-NetTCPConnection -OwningProcess $tg.Id |
  Sort-Object State | Format-Table State,LocalAddress,LocalPort,RemoteAddress,RemotePort

# 1.2 Лог: только классы ошибок, без личного
Select-String -Path "$env:APPDATA\Telegram Desktop\log.txt" -Pattern 'Config Error|proxy|Connection|timeout|failed' |
  ForEach-Object { $_.Line }

# 1.3 Системный прокси и переменные окружения
Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' |
  Select-Object ProxyEnable,ProxyServer,AutoConfigURL
netsh winhttp show proxy
Get-ChildItem env: | Where-Object Name -match 'proxy' | Format-Table Name,Value

# 1.4 Локальные прокси-порты (1080/1081/7890/7891/8080/9050/9150 и прочие)
Get-NetTCPConnection -State Listen |
  Where-Object LocalPort -in 1080,1081,7890,7891,8080,9050,9150,8888,10808,20171 |
  ForEach-Object { "$($_.LocalAddress):$($_.LocalPort) pid=$($_.OwningProcess)" }

# 1.5 VPN/прокси-процессы и туннель
Get-Process | Where-Object ProcessName -match 'vpn|wireguard|openvpn|outline|clash|v2ray|xray|sing-box|nekobox|shadowsocks|tun2socks|amnezia|windscribe|proton|nord|adguard|tor|psiphon|goodbyedpi|zapret|hiddify|warp' |
  ForEach-Object { "$($_.ProcessName) $($_.Path)" }
Get-NetAdapter -IncludeHidden | Where-Object Status -eq 'Up' | Format-Table Name,InterfaceDescription
Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Format-Table InterfaceAlias,NextHop,RouteMetric
Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object ServerAddresses

# 1.6 DNS: правильные ли адреса (сравнить с ответом 8.8.8.8)
Resolve-DnsName core.telegram.org,api.telegram.org -Type A | Format-Table Name,IPAddress
Resolve-DnsName core.telegram.org -Type A -Server 8.8.8.8 | Format-Table Name,IPAddress
Get-Content "$env:SystemRoot\System32\drivers\etc\hosts" |
  Where-Object { $_ -match 'telegram|stel' -and $_ -notmatch '^\s*#' }
```

## 2. Матрица «что проверить → что это значит»

| Проверка | Результат | Диагноз | Что делать |
|---|---|---|---|
| TCP-connect к контрольным адресам (1.1.1.1:443, 8.8.8.8:443, ya.ru:443) | все OK | интернет и маршрут живы | переходить к 2.1–2.4 |
| то же | не открывается ничего | сеть/маршрут/VPN сломан | сначала вернуть интернет: переподключить сеть/VPN, проверить шлюз и DNS |
| TCP к выбранному прокси (host:port) | timeout/refused | **мёртвый прокси** | сменить прокси/сервер/порт в UI Telegram или включить рабочий VPN |
| TCP открыт, но SOCKS5/HTTP-приветствие не отвечает, TLS рвётся | TCP есть, данных нет | **прокси-эндпоинт нерабочий или его режет DPI** | сменить транспорт и порт (SOCKS5 ↔ MTProto, 443), сменить сервер; не перелогиниваться |
| Имя не разрешается или резолвится в `0.0.0.0`/`127.0.0.1`/чужой адрес | подмена DNS | **DNS-фильтр VPN/роутера/провайдера** | сменить DNS (системный и внутри VPN), проверить `hosts`; сравнить с ответом `8.8.8.8` |
| Часть адресов Telegram отвечает, часть нет | фильтр по конкретным IP | **режут конкретные DC** | переключить прокси/тип, попробовать другую сеть (мобильный интернет как эталон) |
| Все адреса Telegram в SYN-timeout, DNS верный, фаервол чист | блокировка диапазона | **блокировка на пути (провайдер/DPI/роутер)** | без рабочего прокси/VPN не лечится; менять только средство обхода |
| Прокси и DC доступны, но окно висит на «Connecting…» | сеть в порядке | **залипшая сессия** | перезапустить Telegram → «Проверить соединение» → переключить прокси туда-обратно; перелогин — последним шагом |
| Через тот же прокси браузер открывает сайты, а Telegram нет | прокси живой | проблема не в прокси | смотреть логи Telegram и тип прокси (SOCKS5/MTProto), проверить, что прокси не блокирует 443 к DC |
| Текст ходит, медиа нет | основной путь жив | CDN/медиа-диапазоны или перегрузка | подождать, сменить прокси; не перелогиниваться |

### 2.1 Мёртвый прокси

Признаки: `Test-NetConnection host -Port port` → `TcpTestSucceeded: False`,
либо TCP открыт, но приветствие протокола не приходит (SOCKS5 отвечает
`05 00` за миллисекунды, HTTP-прокси — строкой `HTTP/1.1 200 Connection
established`). Действие: сменить прокси в UI. Проверять прокси **вне Telegram**
(тем же браузером/утилитой) — так видно, прокси мёртв или его режет сеть.

### 2.2 Блокировка DPI

Признаки: TCP-connect проходит (или проходит и сразу рвётся), TLS-рукопожатие не
завершается, сервер сбрасывает соединение после ClientHello; в
`Get-NetTCPConnection` видны короткие жизни `SynSent`/`FinWait1` к одному и тому
же адресу. Это не «мёртвый прокси» (порт отвечает) и не DNS. Действие: сменить
транспорт/порт (MTProto-прокси на 443), включить рабочий VPN; перезапуск
Telegram ничего не изменит.

### 2.3 Свой DNS-фильтр VPN

Признаки: `Resolve-DnsName <имя>` даёт не тот адрес, что `-Server 8.8.8.8`,
или отдаёт `0.0.0.0`/`127.0.0.1`; в `hosts` есть записи; DNS-сервер в
`Get-DnsClientServerAddress` принадлежит VPN/фильтру (например, AdGuard).
Действие: переключить DNS на 8.8.8.8/1.1.1.1 (системно и внутри VPN),
отключить фильтр DNS у VPN; если адреса Telegram резолвятся верно — причина не в
DNS.

### 2.4 Не пускают конкретные DC

Признаки: часть адресов из диапазонов Telegram (149.154.160.0/20, 91.108.4.0/22,
91.108.56.0/22, 95.161.76.0/22, 185.76.151.0/24) отвечает, часть — нет.
Действие: сменить прокси/локацию, попробовать другую сеть; перелогин и
переустановка не помогают.

### 2.5 Залипшая/битая сессия

Признаки: сеть заведомо рабочая (прокси открывается, DC отвечают), но Telegram
не подключается; помогает перезапуск. Действие: закрыть Telegram (из трея,
не убивать процесс), запустить, посмотреть лог; в UI переключить прокси
выключить→включить; «Проверить соединение». Перелогин — крайняя мера (нужен
код из SMS и есть риск потерять локальные данные).

## 3. Где Telegram хранит настройки прокси

* Каталог данных: `%APPDATA%\Telegram Desktop\tdata`.
* Прокси и «тип соединения» лежат в `tdata\settingss` — бинарный файл
  зашифрованного хранилища (сигнатура `TDF$`), рядом ключ `key_datas`.
  Открытым текстом их **нет**: JSON в `tdata` — только `shortcuts-*.json`,
  они к сети отношения не имеют.
* **Править `tdata` снаружи нельзя**: без ключа файл не читается, а ручная
  правка ломает хранилище и может стоить локальной сессии. Настройки прокси
  меняются только в UI: *Settings → Advanced → Connection type*.
* Резервная копия `tdata` перед экспериментами — только при закрытом Telegram,
  копированием каталога целиком.

## 4. Что смотреть в `log.txt`

* `Launched version` — версия сборки; `debug mode: [FALSE]` — подробностей
  соединений в логе не будет (детальный лог включается отдельным запуском с
  `-debug`, это уже изменение режима — только с согласия владельца).
* `Config Error: Could not find Answer in dns response JSON.` — резервный
  DoH-путь не нашёл A-запись у служебного имени (например, у `apv3.stel.com`
  есть только TXT) — сам по себе это не причина сбоя.
* `Config Error: Failed to parse dns response JSON…` — ответ DoH-конфига не
  разобрался; проверять вместе с 2.3 (кто отвечает на DNS) и 2.2.
* Строк `proxy` в обычном режиме нет — наличие прокси проверяется по
  соединениям (`Get-NetTCPConnection`) и по UI.

## 5. Порядок действий при следующем сбое (коротко)

1. `Get-NetTCPConnection -OwningProcess (Get-Process Telegram).Id` — куда идут
   соединения: напрямую к `149.154.x`/`91.108.x` или к одному адресу прокси.
2. Проверить контрольные адреса и адреса Telegram (блок из 1.6 и TCP-connect) —
   получить матрицу «интернет жив? Telegram доступен? прокси жив?».
3. DNS: система против `8.8.8.8`, `hosts`.
4. По матрице из раздела 2 выбрать строку и выполнить её действие.
5. Записать в отчёт: адреса, порты, состояния (`SynSent`/`Established`/
   `FinWait1`), классы ошибок и время — по ним в следующий раз видно динамику.

## 6. Чего не делать

* Не править и не удалять файлы в `tdata` — потеря сессии и локальных данных.
* Не перелогиниваться, пока не доказано, что сеть работает (2.5).
* Не перезапускать VPN/прокси «наугад» до сбора фактов: после перезапуска
  симптомы исчезают, и причина остаётся неизвестной.
* Не менять прокси на непроверенный «бесплатный»: трафик Telegram пойдёт через
  третью сторону.
