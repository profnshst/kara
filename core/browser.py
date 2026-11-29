"""Управление Microsoft Edge через CDP (Chrome DevTools Protocol).

Зачем: владелец хочет, чтобы Кара открывала страницы в ЕГО Edge — с его
логинами и cookies, в видимом окне, — умела читать текст, нажимать кнопки,
заполнять формы и печатать HTML в PDF.

Только stdlib и уже имеющийся `websockets` (синхронный API
`websockets.sync.client`): ни Node, ни Playwright, ни MCP не используются.

ПОЧЕМУ СИНХРОННО
Инструменты модели вызываются из рабочего потока; асинхронный мост здесь
только мешал бы. Все обращения к CDP — синхронные, с таймаутами: ни один вызов
не может висеть бесконечно (по умолчанию 20 с, `BrowserError` по истечении).

БЕЗОПАСНОСТЬ (работаем в реальном профиле пользователя)
* содержимое страниц, cookies и введённый текст в лог НЕ попадают (только
  длины через `log.content`);
* в публичном API нет «выполнить произвольный JS»: `Runtime.evaluate`
  вызывается только с внутренними константными выражениями;
* навигация ограничена схемами http/https: `file://`, `javascript:`, `data:`
  и прочие отклоняются с `BrowserError`;
* чужие окна Edge не трогаются: закрываем только созданные нами вкладки
  (или экземпляр, который запустили сами).

ТИПОВОЙ СЦЕНАРИЙ
::

    browser = Browser(profile="Default", visible=True)
    browser.start()                       # при работающем Edge — только подключение
    browser.open("https://example.com")   # наша вкладка в Edge пользователя
    text = browser.text()[:200]           # текст страницы — не в лог, а в ответ
    browser.click("button#send")
    browser.type_text("input[name=q]", "погода", submit=True)
    pdf = browser.print_to_pdf("<h1>Отчёт</h1>", r"C:\\Temp\\report.pdf")
    browser.close()

`start(restart=False)` никогда не закрывает работающий Edge: если он уже
запущен и CDP-порт недоступен, поднимается `BrowserError` с объяснением.
`restart=True` закрывает работающий Edge и запускает свой — согласие у
пользователя спрашивает ВЫЗЫВАЮЩИЙ, модуль лишь выполняет.

ДВА БЕЗОПАСНЫХ ИСКЛЮЧЕНИЯ для «Edge уже запущен» (профиль пользователя при этом
не трогается, потому что у нашего экземпляра ДРУГОЙ каталог профиля):
* `visible=False` (headless, служебная печать PDF) — поднимается отдельный
  служебный экземпляр на изолированном профиле (см. `headless_data_dir`): иначе
  генерация PDF ломалась бы всегда, когда у владельца открыт Edge;
* каталог профиля задан явно через `KARA_EDGE_USER_DATA_DIR` — это заведомо
  отдельный профиль, соседство с Edge пользователя безопасно.

Переменные окружения (для отладки и тестов, не часть публичного API):
``KARA_EDGE_PATH`` — прямой путь к msedge.exe;
``KARA_EDGE_USER_DATA_DIR`` — каталог профиля вместо
``%LOCALAPPDATA%\\Microsoft\\Edge\\User Data``;
``KARA_EDGE_HEADLESS_DIR`` — каталог служебного headless-профиля.
"""

import base64
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from . import log

try:  # CDP-клиент; на не-Windows модуль всё равно обязан импортироваться.
    from websockets.sync.client import connect as _ws_connect
except Exception:  # pragma: no cover - зависит от сборки
    _ws_connect = None

_log = log.get("kara.browser")

DEFAULT_TIMEOUT = 20.0
MAX_HTML_CHARS = 200_000
PORT_WAIT_STEP = 0.15
ACTIVE_PORT_FILE = "DevToolsActivePort"
#: Своя метка с портом НАШЕГО окна Edge. Edge пишет DevToolsActivePort только
#: когда порт выбирает сам; при явном `--remote-debugging-port` файла нет. Из-за
#: этого после перезапуска (или обновления) Кары о порте знал только живой
#: процесс: новое окно Edge получало команду, передавало её старому и выходило с
#: кодом 0, а браузер «не открывался» до закрытия окна руками (находка 29.11.2026).
EDGE_PORT_FILE = "kara-edge-port"
EDGE_EXE = "msedge.exe"
#: Процессы, которые НЕ Edge, хотя имя начинается с «msedge». WebView2 живёт на
#: машине постоянно (виджеты Windows, Teams, Office) и к Edge отношения не имеет;
#: из-за него edge_running() всегда отвечал «Edge запущен», Кара отказывалась
#: работать и не могла закрыть «запущенный» Edge — живая проверка 04.11.2026.
EDGE_NOT_EDGE = ("msedgewebview2", "msedge_proxy", "msedgeupdate", "microsoftedgeupdate", "identity_helper")
ALLOWED_SCHEMES = ("http", "https")

#: Поисковик по умолчанию для action=search без адреса.
#: Живая жалоба владельца 22.11.2026: своё окно Edge поднимается с пустой
#: вкладкой (about:blank), модель зовёт поиск без url — искать поле негде,
#: человек видит пустое окно. Открываем сразу ВЫДАЧУ Яндекса: она и так
#: поисковик по умолчанию, и не зависит от разметки стартовой страницы
#: (на стартовой поле то есть, то нет — проверено на живом Edge 22.11.2026).
DEFAULT_SEARCH_URL = "https://yandex.ru/search/?text=%s"


def _blank_page(url: str) -> bool:
    """Пустая вкладка: about:blank, стартовая страница Edge или адреса нет."""
    text = str(url or "").strip().lower()
    return not text or text.startswith("about:") or text.startswith("edge:")


def _search_url(query: str) -> str:
    """Адрес выдачи поисковика по умолчанию для запроса."""
    return DEFAULT_SEARCH_URL % urllib.parse.quote_plus(str(query or ""))


#: Признаки проверки «не робот»: Яндекс показывает её вместо выдачи, когда
#: видит автоматизированный браузер (живая проверка 22.11.2026: свежий
#: изолированный профиль Кары получил капчу на первом же запросе).
_CAPTCHA_MARKERS = ("showcaptcha", "checkcaptcha", "не робот", "not a robot")


def _captcha_page(info: dict) -> bool:
    """Вместо выдачи открылась проверка «не робот»."""
    text = " ".join(str(info.get(key) or "") for key in ("url", "title")).lower()
    return any(marker in text for marker in _CAPTCHA_MARKERS)


def _search_start_page(url: str) -> bool:
    """Стартовая страница поисковика: поля поиска на ней не найти.

    Живая проверка 22.11.2026: на ya.ru поле поиска не нашлось ни по одному
    селектору (подсказки живут в отдельном фрейме). Такую страницу не ищем —
    сразу открываем выдачу.
    """
    text = str(url or "").strip().lower()
    if not text:
        return False
    try:
        host = urllib.parse.urlsplit(text).netloc.lower()
    except ValueError:
        return False
    if not (host.endswith("yandex.ru") or host.endswith("ya.ru")):
        return False
    return "/search" not in text


# --- сколько текста страницы уходит модели --------------------------------
# Владелец 07.11.2026: «Кара вываливает полотно страницы». Полотно не должно
# ДОХОДИТЬ до модели, поэтому лимит стоит здесь — на источнике ответа
# инструмента, а не в озвучке и не в промпте.
#
#: Рабочий потолок: больше этого в ответ инструмента не попадёт никогда.
MAX_TOOL_TEXT_CHARS = 2000
#: Абсолютный потолок: даже если кто-то поднимет рабочий лимит, выше него не
#: отдаём (страховка от случайной правки константы).
MAX_TOOL_TEXT_CHARS_HARD = 4000
#: Выжимка для action=text: заголовок + первый осмысленный блок.
DIGEST_TEXT_CHARS = 1200
# --- сколько данных из списка уходит модели (action=list) -------------------
# Список — это ДАННЫЕ, а не выжимка: 2000 знаков для него мало (50 позиций по
# «название + цена» — около 7 КБ). Потолок свой, и он честный: лишние позиции
# отбрасываются, а в ответе остаётся truncated=true, а не обрезанный JSON.
#: Сколько символов JSON со списком отдаём максимум.
LIST_MAX_CHARS = 8000
#: Сколько позиций берём по умолчанию и максимум.
LIST_DEFAULT_ITEMS = 30
LIST_MAX_ITEMS = 200
# --- ожидание (action=wait) -------------------------------------------------
#: Сколько ждём по умолчанию и максимум; шаг опроса.
WAIT_DEFAULT_TIMEOUT = 10.0
WAIT_MAX_TIMEOUT = 30.0
WAIT_POLL_STEP = 0.25
# --- проверка результата действия -------------------------------------------
#: Поручение владельца 25.11.2026: после действия Кара должна проверить, что оно
#: сработало, а не отчитаться «нажала» без проверки. Клик, ввод и отправка
#: сравнивают состояние страницы до и после; если ничего не изменилось, об этом
#: честно сообщается, а не выдаётся успех.
VERIFY_TIMEOUT = 1.0
VERIFY_POLL_STEP = 0.1
# --- перехват ответов сервера (action=json) ---------------------------------
# Зачем: там, где список рисует скрипт (бесконечная прокрутка, подгрузка при
# скролле), в DOM позиций НЕТ вовсе — взять их можно только из ответа сервера.
#: Сколько JSON-ответов держим в памяти (тела читаются по требованию).
NETWORK_KEEP = 40
#: Потолок ответа с перехваченным JSON.
JSON_MAX_CHARS = 8000
#: Сколько ждём появления JSON-ответа; максимум и шаг прослушивания.
JSON_WAIT = 8.0
JSON_WAIT_MAX = 30.0
JSON_DRAIN_STEP = 0.5
#: Сколько ответов отдаём за один вызов.
JSON_MAX_ITEMS = 3
#: Счётчики и трекеры: их JSON — не данные страницы, а служебная аналитика.
#: Живая проверка 17.11.2026: первым в ответ попадал «mc.yandex.ru/watch», и
#: модель получала настройки вебвизора вместо товаров аптеки.
TRACKER_HOSTS = (
    "mc.yandex.ru",
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "facebook.net",
    "facebook.com/tr",
    "sentry.io",
    "hotjar.com",
    "top-fwz1.mail.ru",
    "criteo.",
    "adservice.",
    "vk.com/rtrg",
)
#: Сколько ссылок оставляем в тексте (больше — мусор и дубли).
MAX_LINKS = 10
#: Ссылка длиннее этого — почти наверняка трескер, выкидываем.
MAX_LINK_CHARS = 300
#: Строка-заголовок страницы не длиннее этого.
MAX_TITLE_LINE = 160

#: Честная пометка об обрезке — её видит и модель, и пользователь в окне.
TRUNCATION_NOTE = "… (текст страницы обрезан — показаны первые %d символов)"
#: Пометка, когда выжимку не удалось распознать.
NO_BLOCK_NOTE = "(не удалось распознать блок — показан заголовок и первый абзац)"
#: То же, когда кроме заголовка показывать нечего.
NO_BLOCK_NOTE_SHORT = "(не удалось распознать блок на странице)"

# Внутренние константные выражения. Публичного «выполни JS» в модуле нет.
_JS_TEXT = "(document.body && document.body.innerText) || ''"
_JS_HTML = "(document.documentElement && document.documentElement.outerHTML) || ''"
_JS_READY = "document.readyState"
_JS_TITLE = "document.title"
_JS_LOCATION = "location.href"

#: Состояние страницы для проверки, что действие сработало: адрес, заголовок и
#: начало видимого текста. Одна поездка в браузер — дешевле, чем три отдельных.
_JS_PAGE_STATE = (
    "(() => JSON.stringify({"
    "u: location.href,"
    "t: document.title,"
    "x: ((document.body && document.body.innerText) || '').slice(0, 200)"
    "}))()"
)
#: Значение поля ввода по селектору: по нему видно, что ввод действительно прошёл.
#: Селектор подставляется ЧЕРЕЗ json.dumps (корректный строковый литерал JS),
#: поэтому кавычки в селекторе не ломают выражение.
_JS_FIELD_VALUE = (
    "(() => {"
    " const el = document.querySelector(__SELECTOR__);"
    " if (!el) { return 'null'; }"
    " const v = el.value !== undefined ? el.value : (el.innerText || '');"
    " return JSON.stringify(String(v));"
    "})()"
)
#: Поиск элемента по ТЕКСТУ для клика: возвращает точку в координатах страницы.
#: Текст подставляется через json.dumps — кавычки в подписи кнопки безопасны.
_JS_CLICK_TEXT = (
    "(function(){var want=__TEXT__.toLowerCase();"
    "var nodes=[].slice.call(document.querySelectorAll("
    "'a,button,[role=button],input[type=submit],summary'));"
    "for(var i=0;i<nodes.length;i++){var el=nodes[i];"
    "var t=((el.innerText||el.value||'')+'').trim().toLowerCase();"
    "if(t.indexOf(want)<0)continue;el.scrollIntoView({block:'center'});"
    "var r=el.getBoundingClientRect();"
    "if(r.width<2||r.height<2)continue;"
    "return JSON.stringify({x:Math.round(r.left+r.width/2),"
    "y:Math.round(r.top+r.height/2),t:t.slice(0,60)});}"
    "return '';})()"
)

#: Список со страницы как данные. Селектор и лимит подставляются ЧЕРЕЗ
#: json.dumps (это корректный строковый литерал JS) — модель не может «вылезти»
#: из строки и выполнить свой код, даже если пришлёт кавычки и скобки.
#: Если селектор не задан или не сработал — ищем повторяющиеся блоки сами:
#: у одного родителя должно быть 3+ детей с одинаковой подписью (тег+класс) и
#: осмысленным текстом; из кандидатов берём лучший по «много и содержательно».
_JS_LIST = """(() => {
  const SEL = __SELECTOR__;
  const LIMIT = __LIMIT__;
  const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
  const visible = (el) => { try { return el.getClientRects().length > 0; } catch (e) { return false; } };
  const priceOf = (raw) => {
    // Цену ищем в СЫРОМ тексте: в карточке она лежит с переносами строк —
    // старая цена, новая цена и один знак рубля на двоих. Пробел внутри числа
    // допускаем ТОЛЬКО как разделитель тысяч (ровно три цифры), иначе две цены
    // склеивались в одну несуществующую (apteka.ru, 17.11.2026).
    const m = String(raw || '').match(
      /(\\d{1,3}(?:[ \\u00a0]\\d{3})*|\\d+)(?:[.,]\\d{1,2})?\\s*(?:₽|руб\\.?|р\\.|rub)/i
    );
    return m ? clean(m[1]) : '';
  };
  const sigOf = (el) => el.tagName + '|' + (typeof el.className === 'string' ? el.className : '');
  const pack = (nodes) => Array.from(nodes).slice(0, LIMIT).map((el) => {
    const raw = el.innerText || el.textContent || '';
    const t = clean(raw);
    const a = el.querySelector('a[href]');
    // Название — из ссылки товара, если она содержательна: в карточке кроме
    // названия лежат рейтинг, отзывы и цена, и они попадали в имя позиции.
    const linked = a ? clean(a.innerText || a.textContent) : '';
    const name = (linked.length >= 10 ? linked : t).slice(0, 120);
    return { name: name, price: priceOf(raw), href: a ? a.href : '' };
  });
  let nodes = [];
  let used = '';
  if (SEL) {
    try { nodes = document.querySelectorAll(SEL); used = SEL; } catch (e) { nodes = []; used = ''; }
  }
  if (!nodes.length) {
    let best = null;
    // Подвал, меню и шапка — это тоже «повторяющиеся блоки», и на главной
    // странице аптеки они выигрывали у карточек товара (живая проверка
    // 17.11.2026: вместо цен приехали «О сервисе», «Акции», «Политика»).
    // Поэтому навигационную обвязку не рассматриваем вовсе.
    const CHROME = 'nav,footer,header,aside';
    const inChrome = (el) => { try { return !!el.closest(CHROME); } catch (e) { return false; } };
    const parents = Array.from(document.querySelectorAll('div,ul,ol,section,main,article')).slice(0, 4000);
    for (const parent of parents) {
      if (inChrome(parent)) continue;
      const kids = Array.from(parent.children).filter(visible);
      if (kids.length < 3) continue;
      const counts = new Map();
      for (const k of kids) { const s = sigOf(k); counts.set(s, (counts.get(s) || 0) + 1); }
      let top = 0, key = '';
      for (const pair of counts) { if (pair[1] > top) { top = pair[1]; key = pair[0]; } }
      if (top < 3) continue;
      const sample = kids.filter((k) => sigOf(k) === key).slice(0, top);
      const avg = sample.reduce((acc, k) => acc + clean(k.innerText).length, 0) / sample.length;
      if (avg < 12) continue;
      const priced = sample.filter((k) => priceOf(k.innerText || k.textContent)).length;
      const linked = sample.filter((k) => k.querySelector('a[href]')).length;
      const numeric = sample.filter((k) => /\\d/.test(clean(k.innerText))).length;
      const score = top * Math.min(avg, 200) / 100 + priced * 3 + linked * 0.5 + numeric * 0.5;
      if (!best || score > best.score) { best = { parent: parent, key: key, score: score }; }
    }
    if (best) {
      nodes = Array.from(best.parent.children).filter((k) => sigOf(k) === best.key);
      used = 'auto';
    }
  }
  const items = pack(nodes);
  return JSON.stringify({ total: nodes.length, shown: items.length,
                          truncated: nodes.length > items.length, selector: used, items: items });
})()"""

#: Ожидание: элемент по селектору, текст на странице, полная загрузка.
_JS_WAIT_SELECTOR = (
    "(() => { try { return document.querySelector(__SELECTOR__) ? '1' : ''; }"
    " catch (e) { return ''; } })()"
)
_JS_WAIT_TEXT = (
    "(() => { const body = (document.body && document.body.innerText) || '';"
    " return body.indexOf(__TEXT__) >= 0 ? '1' : ''; })()"
)


class BrowserError(RuntimeError):
    """Понятная ошибка работы с Edge/CDP."""


class BrowserGone(BrowserError):
    """Соединение с CDP порвано: сессию надо поднимать заново.

    Отдельный класс нужен вызывающему (core/main.py), чтобы отличить «связь
    умерла» от «CDP ответил отказом»: в первом случае помогает переподключение
    и повтор операции, во втором — нет. Живая жалоба владельца 16.11.2026:
    «no close frame received or sent» повторялось 15 раз, потому что мёртвая
    сессия отдавалась из кеша и все ошибки выглядели одинаково.
    """


#: Признаки порванного соединения. websockets описывает обрыв по-разному в
#: зависимости от версии и причины: «no close frame received or sent»,
#: «keepalive ping timeout», ConnectionClosed (в имени класса), код 1011.
DEAD_CONNECTION_MARKERS = (
    "no close frame",
    "keepalive ping timeout",
    "connectionclosed",
    "connection closed",
    "connection is closed",
    "socket is already closed",
    "1011",
    "соединение закрыто",
    "соединение оборвано",
)


def _dead_text(error) -> bool:
    """Похоже ли исключение на порванное соединение (имя класса + текст)."""
    text = ("%s %s" % (type(error).__name__, error)).lower()
    return any(marker in text for marker in DEAD_CONNECTION_MARKERS)


def _ws_closed(websocket) -> bool:
    """Закрыт ли WebSocket. Работает и с настоящим, и с двойником в тестах."""
    if websocket is None:
        return True
    state = getattr(websocket, "state", None)
    if state is not None:
        name = getattr(state, "name", None) or str(state)
        if str(name).upper() != "OPEN":
            return True
    if getattr(websocket, "close_code", None) is not None:
        return True
    if getattr(websocket, "closed", False):
        return True
    return False


# ---------------------------------------------------------------------------
# Поиск и состояние Edge
# ---------------------------------------------------------------------------


def _edge_candidates() -> list:
    """Возможные пути к msedge.exe (KARA_EDGE_PATH переопределяет поиск)."""
    override = (os.environ.get("KARA_EDGE_PATH") or "").strip()
    if override:
        return [override]
    paths = []
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = (os.environ.get(variable) or "").strip()
        if base:
            paths.append(
                os.path.join(base, "Microsoft", "Edge", "Application", EDGE_EXE)
            )
    return paths


def edge_path() -> str:
    """Путь к msedge.exe или None, если Edge не найден. Не бросает исключений."""
    for candidate in _edge_candidates():
        try:
            if os.path.isfile(candidate):
                return candidate
        except OSError:
            continue
    return None


def _process_names() -> set:
    """Имена процессов в нижнем регистре. Пустое множество, если не узнать."""
    if sys.platform != "win32":
        return set()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p

    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_uint32),
            ("cntUsage", ctypes.c_uint32),
            ("th32ProcessID", ctypes.c_uint32),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", ctypes.c_uint32),
            ("cntThreads", ctypes.c_uint32),
            ("th32ParentProcessID", ctypes.c_uint32),
            ("pcPriClassBase", ctypes.c_int32),
            ("dwFlags", ctypes.c_uint32),
            ("szExeFile", ctypes.c_char * 260),
        ]

    names = set()
    snapshot = None
    try:
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # SNAPPROCESS
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return set()
        entry = PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
        ok = kernel32.Process32First(snapshot, ctypes.byref(entry))
        while ok:
            names.add(entry.szExeFile.decode("mbcs", "ignore").lower())
            ok = kernel32.Process32Next(snapshot, ctypes.byref(entry))
    except Exception as e:  # скан процессов не должен ронять модуль
        _log.debug("Не удалось перечислить процессы: %s", e)
        return set()
    finally:
        if snapshot:
            try:
                kernel32.CloseHandle(ctypes.c_void_p(snapshot))
            except Exception:
                pass
    return names


#: Сколько раз пытаться запустить Edge: профиль после закрытия бывает «занят».
LAUNCH_ATTEMPTS = 3
LAUNCH_RETRY_PAUSE = 6.0


def _cmdline(args: list) -> str:
    """Командная строка для Edge: кавычки только вокруг пути к msedge.exe.

    Chromium разбирает строку сам и НЕ снимает кавычки со значения ключа:
    `--user-data-dir="C:\\...\\User Data"` он понимает как путь с кавычками внутри,
    откатывается на профиль по умолчанию — а на профиле по умолчанию отладочный
    порт (CDP) выключен. Проверено на живом Edge 156: со списком аргументов порт не
    открывался ни разу, с такой строкой — открывается за секунды.
    """
    if not args:
        return ""
    return '"%s" %s' % (args[0], " ".join(str(a) for a in args[1:]))


def _kill_own_tree(process) -> str:
    """Гасит НАШ Edge вместе с его дочерними процессами. Чужие окна не трогает.

    Раньше здесь стоял `taskkill /IM msedge.exe /T /F` — он закрывал ВСЕ окна Edge
    владельца, включая вкладки и несохранённые формы (подтверждённый дефект
    аудита 19.11.2026). Поэтому имя образа не используется вовсе: убиваем только
    тот процесс, который запустили сами, — по pid, вместе с его деревом
    (`/T` отбирает процессы по родству, а не по имени).

    Нет своего процесса (не запускали, уже вышел, не смогли опознать) — не гасим
    ничего и говорим об этом словами: пусть лучше не откроется порт, чем закроются
    окна человека.

    Возвращает короткую заметку для журнала.
    """
    if process is None:
        return "нашего Edge нет — чужие окна не трогаю"
    try:
        alive = process.poll() is None
    except Exception:  # noqa: BLE001 — чужой объект вместо Popen
        alive = False
    if not alive:
        return "наш Edge уже завершился — уборка не нужна"
    # Опознать процесс не удалось (нет pid) — не гасим НИЧЕГО: лучше не открыть
    # порт, чем закрыть окна человека.
    pid = getattr(process, "pid", None)
    if not isinstance(pid, int) or pid <= 0:
        _log.warning("Не удалось опознать наш процесс Edge — уборку пропускаю")
        return "не смогла опознать наш процесс — чужие окна не трогаю"
    if sys.platform != "win32":
        try:
            process.kill()
            return "наш Edge погашен"
        except Exception:  # noqa: BLE001
            return "наш Edge погасить не удалось"
    try:
        done = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        if done.returncode == 0:
            return "наше дерево Edge погашено (pid %d)" % pid
        _log.warning("taskkill не справился с нашим Edge (pid %d) — убиваю процесс", pid)
    except (OSError, subprocess.SubprocessError) as e:
        _log.warning("Уборка нашего Edge не удалась: %s", e.__class__.__name__)
    try:
        process.kill()
        return "наш Edge погашен точечно (pid %d)" % pid
    except Exception:  # noqa: BLE001 — чужой процесс не должен ронять нас
        return "наш Edge погасить не удалось"


def _wait_profile_free(seconds: float) -> None:
    """Ждёт, пока Edge перестанет держать профиль (или выйдет время)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and edge_running():
        time.sleep(0.5)


def edge_running() -> bool:
    """Запущен ли уже САМ Edge (любой экземпляр пользователя).

    WebView2 и служебные процессы Edge за Edge не считаем: msedgewebview2.exe
    висит на машине постоянно, и раньше из-за него Кара решала, что Edge запущен,
    хотя все окна были закрыты (живая проверка 04.11.2026).
    """
    try:
        names = _process_names()
    except Exception:
        return False
    for name in names:
        low = name.lower()
        if low.endswith(".exe"):
            low = low[:-4]
        if low in EDGE_NOT_EDGE or "webview" in low:
            continue
        if low == "msedge" or low.startswith("msedge"):
            return True
    return False


def user_data_dir() -> str:
    """Каталог профилей Edge: KARA_EDGE_USER_DATA_DIR или %LOCALAPPDATA%."""
    override = (os.environ.get("KARA_EDGE_USER_DATA_DIR") or "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    base = (
        (os.environ.get("LOCALAPPDATA") or "").strip()
        or (os.environ.get("APPDATA") or "").strip()
        or os.path.expanduser("~")
    )
    return os.path.join(base, "Microsoft", "Edge", "User Data")


def headless_data_dir() -> str:
    """Отдельный профиль для служебных headless-экземпляров (печать PDF).

    Он не пересекается с профилем владельца, поэтому headless-экземпляр можно
    поднимать, даже когда Edge пользователя уже запущен.
    """
    override = (os.environ.get("KARA_EDGE_HEADLESS_DIR") or "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    from . import paths

    return str(paths.DATA_DIR / "edge-headless")


def _launch_args(path: str, port: int, data_dir: str, profile: str, visible: bool) -> list:
    """Командная строка запуска Edge. Видимость — единственное отличие.

    Раньше здесь стоял `--remote-allow-origins=*`. Он снимает защиту Edge от
    WebSocket-подключений к DevTools с ЛЮБЫМ заголовком Origin — то есть любая
    открытая в этом же браузере страница (или локальный процесс, знающий порт)
    могла подключиться к CDP и действовать в профиле владельца с его входами.
    Флаг был не нужен: наш клиент (websockets, core/browser.py:1900) Origin не
    отправляет вовсе, а Edge отбивает только запросы С Origin. Проверено живьём
    27.11.2026: headless Edge с временным профилем, запуск без флага — рукопожатие
    CDP проходит, страница открывается и читается.

    Профиль Кары (`edge-profile`) при этом НЕ пересоздаётся: входы владельца в нём
    сохраняются между запусками.
    """
    args = [
        path,
        "--remote-debugging-port=%d" % int(port),
        "--user-data-dir=%s" % data_dir,
        "--profile-directory=%s" % (profile or "Default"),
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if not visible:
        args.append("--headless=new")
    return args


def _free_port() -> int:
    """Свободный локальный порт для CDP."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _read_active_port(folder: str):
    """Порт из DevToolsActivePort — файла, который Chrome/Edge пишет сам."""
    try:
        with open(
            os.path.join(folder, ACTIVE_PORT_FILE), "r", encoding="utf-8", errors="replace"
        ) as handle:
            first = handle.readline().strip()
        return int(first) if first else None
    except (OSError, ValueError):
        return None


def _write_port_marker(folder: str, port: int, target_id: str = None) -> bool:
    """Запоминает порт (и вкладку) нашего окна Edge рядом с профилем.

    Формат — две строки: порт и идентификатор вкладки, которой Кара пользовалась.
    Вкладка нужна, чтобы после перезапуска вернуться ИМЕННО в неё, а не открыть
    случайную из десятка (см. _remember_target). ``target_id=None`` — сохранить
    уже записанную вкладку.
    """
    if not folder:
        return False
    if target_id is None:
        target_id = _read_marker_target(folder) or ""
    try:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, EDGE_PORT_FILE), "w", encoding="utf-8") as handle:
            handle.write("%d\n%s\n" % (int(port), str(target_id)))
    except OSError as e:  # noqa: BLE001 — метка не важнее работы
        _log.debug("Метку порта Edge записать не удалось: %s", e.__class__.__name__)
        return False
    return True


def _read_port_marker(folder: str):
    """Порт из нашей метки; None — если метки нет или она испорчена."""
    if not folder:
        return None
    try:
        with open(
            os.path.join(folder, EDGE_PORT_FILE), "r", encoding="utf-8", errors="replace"
        ) as handle:
            first = handle.readline().strip()
        return int(first) if first else None
    except (OSError, ValueError):
        return None


def _read_marker_target(folder: str) -> str:
    """Идентификатор вкладки из метки: куда Кара вернётся после перезапуска."""
    if not folder:
        return ""
    try:
        with open(
            os.path.join(folder, EDGE_PORT_FILE), "r", encoding="utf-8", errors="replace"
        ) as handle:
            handle.readline()
            return handle.readline().strip()
    except OSError:
        return ""


def _drop_port_marker(folder: str) -> None:
    """Убирает метку: наше окно закрыто, порт больше не наш."""
    if not folder:
        return
    try:
        os.remove(os.path.join(folder, EDGE_PORT_FILE))
    except OSError:
        pass


def _parse_edge_ports(lines, data_dir: str) -> list:
    """Порты Edge из командных строк процессов — только с НАШИМ каталогом профиля.

    Отдельная чистая функция (без опроса Windows), чтобы её можно было проверить
    тестом: строки приходят как есть, включая кавычки и разный регистр.
    """
    needle = os.path.normcase(os.path.abspath(data_dir)).replace("/", "\\")
    ports: list = []
    for line in lines:
        low = os.path.normcase(str(line)).replace("/", "\\")
        if needle not in low:
            continue
        match = re.search(r"--remote-debugging-port=(\d+)", low)
        if not match:
            continue
        port = int(match.group(1))
        if port not in ports:
            ports.append(port)
    return ports


def _ports_from_running_edge(data_dir: str) -> list:
    """Спрашивает у Windows, с каким портом запущено НАШЕ окно Edge.

    Дороже чтения файлов (запуск PowerShell), поэтому зовётся только когда
    дешёвые источники не помогли: окно живо, а порт неизвестен — например, его
    запустила ПРЕДЫДУЩАЯ версия Кары, которая метку ещё не писала.
    """
    if os.name != "nt" or not data_dir:
        return []
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='%s'\" | "
        "Where-Object { $_.CommandLine } | ForEach-Object { $_.CommandLine }" % EDGE_EXE
    )
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as e:  # noqa: BLE001
        _log.debug("Опрос процессов Edge не удался: %s", e.__class__.__name__)
        return []
    # getattr — на случай подменённого subprocess в тестах и старых сборок:
    # отсутствие вывода не должно ронять старт браузера.
    ports = _parse_edge_ports(str(getattr(done, "stdout", "") or "").splitlines(), data_dir)
    if ports:
        _log.info("Порт живого окна Edge найден по процессу: %d", ports[0])
    return ports


def _short(error) -> str:
    """Короткое описание исключения без простыней трейсбека."""
    text = " ".join(str(error).split())
    return text[:200] if text else error.__class__.__name__


def _validate_url(url: str) -> str:
    """Пропускает только http/https с именем сайта, остальное — BrowserError."""
    text = (url or "").strip()
    if not text:
        raise BrowserError("Пустой адрес")
    parts = urllib.parse.urlsplit(text)
    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise BrowserError(
            "Адрес отклонён: разрешены только http и https (получено «%s»)"
            % (scheme or "без схемы")
        )
    if not parts.netloc:
        raise BrowserError("Адрес отклонён: не указан сайт")
    return text


def _quad_center(quads):
    """Центр первого видимого прямоугольника из DOM.getContentQuads."""
    for quad in quads or ():
        if not quad or len(quad) < 8:
            continue
        xs = [float(quad[i]) for i in range(0, 8, 2)]
        ys = [float(quad[i]) for i in range(1, 8, 2)]
        center_x = (min(xs) + max(xs)) / 2.0
        center_y = (min(ys) + max(ys)) / 2.0
        if center_x < 0 or center_y < 0:
            continue
        return center_x, center_y
    return None


# ---------------------------------------------------------------------------
# Текст страницы -> ответ инструмента
# ---------------------------------------------------------------------------
#
# Ответ инструмента browser уходит прямо в модель, а модель — в голос. Поэтому
# источник (innerText) превращается в короткий человеческий блок: чистка мусора,
# выжимка «заголовок + главный блок» и жёсткий лимит с честной пометкой об
# обрезке. Всё ниже — чистые функции, их можно проверять без Edge.

#: Служебные атрибуты разметки и артефакты снимков доступности.
_MARKUP_RE = re.compile(
    r"(?<![\w-])(?:\[ref=[^\]]*\]|ref=[^\s\]]+"
    r"|(?:class|id|data-[\w-]+|aria-[\w-]+)="
    r"(?:\"[^\"]{0,200}\"|'[^']{0,200}'|[^\s\"'<>]+))"
)
#: Продолжение cookie-баннера без слова «cookie»: «продолжая пользоваться
#: сайтом, вы соглашаетесь с политикой…».
_CONSENT_RE = re.compile(
    r"(?i)(продолжая пользоваться|соглашаетесь с политикой|соглашаясь с политикой|"
    r"принимая условия|by continuing to use|you agree to our)"
)
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9]*(?:\s[^<>]{0,200})?/?>")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES_RE = re.compile(r"[ \t\u00a0]+")
_URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]]+")
_FOOTER_RE = re.compile(
    r"(?i)(©|copyright|все права защищены|all rights reserved|"
    r"политика конфиденциальности|пользовательское соглашение|оферта)"
)
_COOKIE_WORDS = ("cookie", "куки", "cookies")
_COOKIE_ACTIONS = (
    "принять", "принима", "соглас", "использ", "accept", "разреш", "настро",
    "политик", "подтверд", "закрыть",
)
_NAV_WORDS = (
    "войти", "вход", "регистрац", "корзина", "каталог", "главная", "профиль",
    "избранное", "сравнени", "поиск", "меню", "наверх", "личный кабинет",
    "подписаться", "соцсет", "версия для", "мобильная версия", "все категории",
    "категории", "фильтр", "сортировк", "показать ещё", "показать еще",
    "перейти к содержимому", "перейти к основному", "skip to content",
)
_CONTENT_WORDS = (
    "заказ", "статус", "готов", "выдач", "получ", "доставк", "сумм", "итого",
    "к оплате", "товар", "артикул", "адрес", "трек", "номер", "дата", "оплат",
    "скидк", "остат", "наличи", "цен", "руб", "₽", "track", "order", "status",
    "total", "price", "amount", "delivery", "cart", "quantity", "qty",
)
#: Параметры ссылок, которые ничего не значат для человека (трекеры).
_TRACKING_PARAMS = (
    "utm_", "yclid", "gclid", "fbclid", "_openstat", "mc_cid", "mc_eid",
    "spm", "scm", "ref", "source", "from", "wm_", "pad", "partner",
)


def tool_text_limit(max_chars=None) -> int:
    """Сколько символов страницы разрешено отдать в ответ инструмента.

    Потолок жёсткий: MAX_TOOL_TEXT_CHARS (рабочий) и MAX_TOOL_TEXT_CHARS_HARD
    (абсолютный, страховка от случайной правки). max_chars <= 0 или мусор —
    значит «как по умолчанию».
    """
    hard = max(1, int(MAX_TOOL_TEXT_CHARS_HARD))
    running = min(max(1, int(MAX_TOOL_TEXT_CHARS)), hard)
    if max_chars is None:
        return running
    try:
        wanted = int(max_chars)
    except (TypeError, ValueError):
        return running
    if wanted <= 0:
        return running
    return min(wanted, running)


def _json_score(value, depth: int = 0) -> int:
    """Насколько ответ похож на СПИСОК данных, а не на служебный JSON.

    Лучший признак данных — массив объектов (товары, позиции, результаты
    поиска). Глубину и ширину обхода ограничиваем: JSON на живых сайтах бывает
    огромным, а нам нужен только признак «здесь список».
    """
    if depth > 5:
        return 0
    best = 0
    if isinstance(value, list):
        objects = [item for item in value[:50] if isinstance(item, dict)]
        if len(objects) >= 2:
            best = 10 + min(len(objects), 50)
        for item in value[:3]:
            best = max(best, _json_score(item, depth + 1))
    elif isinstance(value, dict):
        for key, item in list(value.items())[:30]:
            if not isinstance(item, (list, dict)):
                continue
            sub = _json_score(item, depth + 1)
            name = str(key).lower()
            if any(
                word in name
                for word in ("item", "product", "result", "data", "list", "offer", "row", "good", "товар")
            ):
                sub += 3
            best = max(best, sub)
    return best


def _shrink_json(value, depth: int = 0) -> bool:
    """Уменьшает JSON, урезая длинные массивы и длинные строки. True — урезано.

    Так большой ответ остаётся данными: видно и общее число позиций, и первые из
    них, — вместо обрубка строки, из которого ничего не достать. Длинные строки
    (описания, адреса картинок) режутся: именно они раздувают карточку товара,
    а имя и цена остаются на месте.
    """
    if depth > 6:
        return False
    if isinstance(value, list):
        if len(value) > 1:
            del value[len(value) // 2 :]
            return True
        return bool(value) and _shrink_json(value[0], depth + 1)
    if not isinstance(value, dict):
        return False
    # 1) Самый длинный список — режем пополам.
    heaviest = None
    size = 0
    for key, item in value.items():
        if isinstance(item, list) and len(item) > size:
            heaviest, size = key, len(item)
    if heaviest is not None and size > 1:
        value[heaviest] = value[heaviest][: max(1, size // 2)]
        return True
    # 2) Длинные строки на этом уровне — обрезаем все разом.
    trimmed = False
    for key, item in list(value.items()):
        if isinstance(item, str) and len(item) > 300:
            value[key] = item[:300]
            trimmed = True
    if trimmed:
        return True
    # 3) Иначе углубляемся.
    for item in value.values():
        if isinstance(item, (dict, list)) and _shrink_json(item, depth + 1):
            return True
    return False


def cut_with_note(text: str, limit: int) -> str:
    """Обрезает текст и честно помечает это (пометка входит в лимит)."""
    text = str(text or "")
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = MAX_TOOL_TEXT_CHARS
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    probe = TRUNCATION_NOTE % limit
    if limit <= len(probe) + 1:
        # Лимит крошечный (тесты/отладка): помечать некуда, просто режем.
        return text[:limit]
    shown = max(0, limit - len(probe))
    note = TRUNCATION_NOTE % shown
    shown = max(0, limit - len(note))
    note = TRUNCATION_NOTE % shown
    return text[:shown] + note


def looks_like_nav(line: str) -> bool:
    """Строка похожа на пункт меню/навигации, а не на содержание."""
    line = line or ""
    if len(line) > 60:
        return False
    low = line.lower()
    return any(word in low for word in _NAV_WORDS)


def looks_like_content(line: str) -> bool:
    """Строка похожа на содержательный блок (заказ, статус, абзац)."""
    line = line or ""
    if len(line) < 20:
        return False
    low = line.lower()
    if any(word in low for word in _CONTENT_WORDS):
        return True
    return len(low.split()) >= 8


def _is_tracking_param(name: str) -> bool:
    low = (name or "").strip().lower()
    return any(low.startswith(prefix) for prefix in _TRACKING_PARAMS)


def clean_link(url: str) -> str:
    """Ссылка без трекеров и без мусора; '' — если это не ссылка или она огромна."""
    url = (url or "").strip()
    if not url or len(url) > MAX_LINK_CHARS:
        return ""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme not in ALLOWED_SCHEMES or not parts.netloc:
        return ""
    try:
        query = urllib.parse.parse_qsl(parts.query, keep_blank_values=False)
    except ValueError:
        query = []
    kept = [(key, value) for key, value in query if not _is_tracking_param(key)]
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(kept), "")
    )


def _link_key(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return "%s%s?%s" % (parts.netloc.lower(), parts.path, parts.query)


def _noise_reason(line: str) -> str:
    """'' — строка полезная; иначе короткая причина, почему это мусор."""
    if not line:
        return "empty"
    if _FOOTER_RE.search(line):
        return "footer"
    low = line.lower()
    if any(word in low for word in _COOKIE_WORDS) and any(
        word in low for word in _COOKIE_ACTIONS
    ):
        return "cookie"
    if _CONSENT_RE.search(line):
        return "consent"
    if low.startswith(("skip to content", "перейти к содержимому", "перейти к основному")):
        return "skip"
    if len(line) == 1 and not line.isalnum():
        return "symbol"
    return ""


def _process_line_links(line: str, state: dict) -> str:
    """Нормализует ссылки в строке: без трекеров, без дублей, не больше MAX_LINKS."""

    def replace(match):
        url = clean_link(match.group(0).rstrip(".,;:!?»…"))
        if not url:
            return ""
        key = _link_key(url)
        if key in state["seen"]:
            return ""
        if len(state["seen"]) >= MAX_LINKS:
            state["excess"] += 1
            return ""
        state["seen"][key] = url
        return url

    return _URL_RE.sub(replace, line)


def clean_page_text(raw: str) -> str:
    """Текст страницы без мусора: разметка, баннеры, подвал, меню, дубли, ссылки."""
    text = _CONTROL_RE.sub("", str(raw or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = text.replace("\u00a0", " ")
    text = _HTML_TAG_RE.sub(" ", text)
    text = _MARKUP_RE.sub(" ", text)
    state = {"seen": {}, "excess": 0}
    kept = []
    seen = set()
    for raw_line in text.split("\n"):
        line = _SPACES_RE.sub(" ", raw_line).strip()
        if _noise_reason(line):
            continue
        line = _SPACES_RE.sub(" ", _process_line_links(line, state)).strip()
        if not line:
            continue
        key = line.lower()
        if kept and key == kept[-1].lower():
            continue  # подряд идущий дубль
        if key in seen and len(line) <= 60 and not any(ch.isdigit() for ch in line):
            continue  # повтор короткой строки без цифр — это меню/шапка
        kept.append(line)
        seen.add(key)
    if state["excess"]:
        kept.append("… (ссылок не показано: %d)" % state["excess"])
    return "\n".join(kept)


def _pick_content_lines(lines: list, budget: int) -> list:
    """Первый осмысленный блок: пропускаем меню, начинаем с содержательной строки.

    Блок заканчивается на первой строке-предложении (точка/!/?): у статьи это
    первый абзац, а у страницы заказа строки-«поле: значение» без точек идут
    подряд, пока хватает бюджета.
    """
    if budget <= 0:
        return []
    picked = []
    started = False
    used = 0
    for line in lines:
        if looks_like_nav(line):
            continue
        if not started:
            if not looks_like_content(line):
                continue
            started = True
        picked.append(line)
        used += len(line) + 1
        if used >= budget:
            break
        if len(picked) >= 1 and line.endswith((".", "!", "?")):
            break  # закончился абзац — блок собран
    return picked


def _pick_title(lines: list, window: int = 6):
    """Заголовок страницы: первая «заголовочная» строка из первых window строк.

    innerText часто начинается с меню («Главная», «Новости»), поэтому просто
    «первая строка» — плохой заголовок. Берём первую строку, которая похожа на
    заголовок (длинная или с двоеточием/тире), а если такой нет — первую не
    меню-строку. Возвращает (title, строки после него).
    """
    candidates = []
    for index, line in enumerate(lines):
        if looks_like_nav(line):
            continue
        candidates.append((index, line))
        if len(candidates) >= window:
            break
    if not candidates:
        return "", list(lines)
    chosen_index, chosen = candidates[0]
    for index, line in candidates:
        if len(line) > MAX_TITLE_LINE:
            continue
        if len(line) >= 20 or (any(sep in line for sep in (":", "—", " – ")) and len(line) >= 8):
            chosen_index, chosen = index, line
            break
    return chosen, list(lines[chosen_index + 1:])


def digest_page_text(raw: str, max_chars: int = DIGEST_TEXT_CHARS) -> str:
    """Выжимка страницы: заголовок + первый осмысленный блок (не полотно).

    Порядок: заголовок (h1/h2 обычно дают его в innerText), затем первый блок с
    содержанием (заказ, статус, корзина, абзац статьи). Если блок не распознан —
    заголовок, первый абзац и честная пометка.
    """
    limit = tool_text_limit(max_chars)
    cleaned = clean_page_text(raw)
    if not cleaned:
        return ""
    title, rest = _pick_title(cleaned.split("\n"))
    title_len = len(title) + 2 if title else 0
    body = _pick_content_lines(rest, max(0, limit - title_len))
    if body:
        parts = ([title] if title else []) + ["\n".join(body)]
        return cut_with_note("\n\n".join(parts), limit)
    first = ""
    for line in rest:
        if not looks_like_nav(line):
            first = line
            break
    parts = [part for part in (title, first) if part]
    if not parts:
        # Текст на странице есть, но только меню/шапка: честно говорим, что
        # содержательного блока не нашли (пустая строка уехала бы в «нет текста»).
        return NO_BLOCK_NOTE_SHORT
    if not rest:
        # Страница из одной строки (или заголовок и всё) — отдаём как есть.
        return cut_with_note("\n\n".join(parts), limit)
    note = NO_BLOCK_NOTE if first else NO_BLOCK_NOTE_SHORT
    return cut_with_note("\n\n".join(parts) + "\n\n" + note, limit)


# ---------------------------------------------------------------------------
# Браузер
# ---------------------------------------------------------------------------


class Browser:
    """Синхронная обёртка над Edge по CDP. Один экземпляр — одна наша вкладка."""

    def __init__(self, profile: str = "Default", port: int = 0, visible: bool = True, timeout: float = 20.0):
        self.profile = profile or "Default"
        self.port = int(port or 0)
        self.visible = bool(visible)
        self.timeout = float(timeout)
        self._proc = None
        self._ws = None
        self._next_id = 0
        self._session_id = None
        self._target_id = None
        self._owned = set()
        self._enabled = set()
        self._started_by_us = False
        self._data_dir = None
        #: Вкладка, уже записанная в метку порта (чтобы не писать файл зря).
        self._marker_target = ""
        #: Перехваченные JSON-ответы сервера (метаданные; тела — по требованию).
        self._net_seen = []
        #: Ответы, которые сервер уже дослал целиком (тело точно есть).
        self._net_done = set()

    # --- доступность -------------------------------------------------------

    @staticmethod
    def available() -> bool:
        """Edge найден и CDP-клиент на месте.

        Реальный канал поднимается в start(); здесь проверяется только то, что
        запуск вообще возможен.
        """
        return edge_path() is not None and _ws_connect is not None

    # --- запуск и остановка ------------------------------------------------

    def start(self, restart: bool = False) -> None:
        """Подключается к Edge или запускает свой экземпляр.

        Если Edge уже запущен:
        * ``restart=False`` — ничего не ломаем, пытаемся подключиться к его
          CDP-порту (порт из аргумента, либо DevToolsActivePort профиля). Если
          порта нет: для headless или при явно заданном своём каталоге профиля
          поднимаем ОТДЕЛЬНЫЙ экземпляр (он не мешает Edge пользователя), иначе
          поднимаем ``BrowserError`` с объяснением;
        * ``restart=True`` — закрываем работающий Edge и запускаем свой
          (согласие пользователя спрашивает вызывающий).

        Повторный вызов на работающем экземпляре ничего не делает. Но если
        сохранённый канал УЖЕ закрыт (Edge закрыли, вкладку закрыли, Edge
        перезапустился, сон/пробуждение) — сессия поднимается заново, а не
        отдаётся мёртвой: именно из-за этого Кара «не могла открыть браузер»
        до перезапуска приложения (16.11.2026).
        """
        if self._ws is not None:
            if not _ws_closed(self._ws):
                return
            _log.info("Сохранённый CDP-канал закрыт — поднимаю сессию заново")
            self._reset()
        path = edge_path()
        if not path:
            raise BrowserError("Microsoft Edge не найден (msedge.exe)")
        if _ws_connect is None:
            raise BrowserError("Нет модуля websockets — CDP недоступен")

        running = edge_running()
        if running and not restart:
            if self._attach_running():
                return
            if self._can_launch_beside():
                data_dir = user_data_dir() if self._explicit_user_dir() else headless_data_dir()
                _log.info(
                    "Edge уже запущен: поднимаю отдельный экземпляр "
                    "(изолированный профиль, headless=%s)",
                    not self.visible,
                )
                self._launch(path, data_dir)
                self._connect()
                return
            raise BrowserError(
                "Edge уже запущен, но его CDP-порт недоступен. "
                "Чтобы Кара управляла Edge с вашим профилем, нужен перезапуск "
                "Edge (restart=True) — это закрывает текущие окна. "
                "Если открыто ОКНО КАРЫ (её собственный Edge), закрой его: "
                "после этого Кара поднимет своё окно заново."
            )
        if running and restart:
            _log.warning("Закрываю работающий Edge по restart=True")
            self._close_running_edge()
        self._launch(path)
        self._connect()

    def _explicit_user_dir(self) -> bool:
        return bool((os.environ.get("KARA_EDGE_USER_DATA_DIR") or "").strip())

    def _can_launch_beside(self) -> bool:
        """Можно ли поднять свой Edge рядом с работающим, не тронув чужой.

        Только если у нас гарантированно ДРУГОЙ каталог профиля: явно заданный
        (KARA_EDGE_USER_DATA_DIR) или служебный headless-профиль.
        """
        return self._explicit_user_dir() or not self.visible

    def close(self) -> None:
        """Закрывает нашу вкладку или наш экземпляр Edge. Чужое не трогает."""
        websocket = self._ws
        if websocket is None:
            self._terminate()
            self._reset()
            return
        try:
            if self._started_by_us:
                try:
                    self._call("Browser.close", timeout=min(self.timeout, 5.0))
                except BrowserError:
                    pass
                self._wait_process_exit()
                # Своё окно закрыто — метка порта больше не наша. Если окно чужое
                # (мы лишь закрыли свои вкладки), метку не трогаем: оно живо.
                _drop_port_marker(self._data_dir or user_data_dir())
            else:
                for target_id in list(self._owned):
                    try:
                        self._call("Target.closeTarget", {"targetId": target_id})
                    except BrowserError:
                        pass
        finally:
            try:
                websocket.close()
            except Exception:
                pass
            self._terminate()
            self._reset()

    # --- страницы ----------------------------------------------------------

    def open(self, url: str) -> dict:
        """Открывает адрес в нашей вкладке (создаёт её при первом вызове).

        Возвращает настоящий адрес и заголовок ПОСЛЕ перехода (а не тот, что
        просили): так видно, что страница действительно открылась. ``blank``
        говорит, осталась ли вкладка пустой — это признак неудачной загрузки.
        """
        target = _validate_url(url)
        session = self._ensure_session()
        _log.debug("Открываю адрес (%s)", log.content(target))
        self._call("Page.navigate", {"url": target}, session_id=session)
        self._wait_ready(session)
        try:
            current = self._eval_string(_JS_LOCATION, session)
            title = self._eval_string(_JS_TITLE, session)
        except BrowserError:
            current, title = target, ""
        return {
            "url": current or target,
            "title": title,
            "blank": _blank_page(current or target),
        }

    def text(self, max_chars: int = 9000) -> str:
        """Текст страницы для ответа инструмента — выжимка, а не полотно.

        Возвращает заголовок и первый осмысленный блок (заказ, статус, корзина,
        абзац статьи). Меню, cookie-баннеры, подвал, артефакты разметки и дубли
        вычищаются, ссылки нормализуются и ограничиваются.

        Потолки жёсткие: DIGEST_TEXT_CHARS (1200) для выжимки и
        MAX_TOOL_TEXT_CHARS (2000) вообще для текста. Даже если вызывающий
        попросит 9000 (main.py: BROWSER_TEXT_CHARS), в модель больше не уедет,
        а остаток честно помечается.
        """
        raw = self._eval_string(_JS_TEXT, self._ensure_session())
        limit = min(tool_text_limit(max_chars), DIGEST_TEXT_CHARS)
        return digest_page_text(raw, limit)

    def page_text(self, max_chars: int = 0) -> str:
        """Полный видимый текст вкладки — для отладки, не для модели.

        В ответ инструмента не идёт; всё равно ограничен жёстким потолком,
        чтобы случайный вызов не вытащил в память мегабайты.
        """
        value = self._eval_string(_JS_TEXT, self._ensure_session())
        limit = tool_text_limit(max_chars) if max_chars else MAX_TOOL_TEXT_CHARS
        return cut_with_note(value, limit)

    def html(self) -> str:
        """DOM нашей вкладки (outerHTML), не длиннее 200 КБ."""
        value = self._eval_string(_JS_HTML, self._ensure_session())
        return value[:MAX_HTML_CHARS]

    def list_items(self, selector: str = "", limit: int = LIST_DEFAULT_ITEMS) -> str:
        """Список со страницы как ДАННЫЕ: JSON с позициями, без прокрутки.

        Зачем: владелец 17.11.2026 — «тогда список я буду получать данными, а не
        обрывками с экрана». Выжимка (action=text) для списка не годится: она
        режет страницу до заголовка и первого блока.

        Селектор не обязателен: если модель его не знает (обычный случай —
        живой сайт), повторяющиеся блоки ищутся сами. Каждая позиция отдаётся
        как {name, price, href}; цена вытаскивается регуляркой по ₽/руб.

        Потолки честные: позиций не больше LIST_MAX_ITEMS, JSON не длиннее
        LIST_MAX_CHARS. Лишние позиции ОТБРАСЫВАЮТСЯ (а не режется JSON), и в
        ответе остаётся truncated=true — иначе модель получила бы обломок,
        который нельзя разобрать.
        """
        session = self._ensure_session()
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = LIST_DEFAULT_ITEMS
        if count <= 0:
            # Ноль и минус — «как по умолчанию», а не «одна позиция»: иначе
            # Кара молча получала бы огрызок списка.
            count = LIST_DEFAULT_ITEMS
        count = max(1, min(count, LIST_MAX_ITEMS))
        expression = _JS_LIST.replace(
            "__SELECTOR__", json.dumps(str(selector or "").strip())
        ).replace("__LIMIT__", str(count))
        raw = self._eval_string(expression, session)
        try:
            data = json.loads(raw or "{}")
        except ValueError:
            return "Список не разобрался: страница вернула не данные."
        if not isinstance(data, dict):
            return "Список не разобрался: страница вернула не данные."
        items = data.get("items")
        if not isinstance(items, list):
            items = []
        if not items:
            return (
                "Список не распознала: на странице нет повторяющихся блоков. "
                "Попробуй action=text или дай селектор позиции."
            )
        # Ужимаем по потолку символов, помечая неполноту (JSON остаётся целым).
        while items and len(json.dumps(data, ensure_ascii=False)) > LIST_MAX_CHARS:
            items.pop()
            data["truncated"] = True
        data["items"] = items
        data["shown"] = len(items)
        return json.dumps(data, ensure_ascii=False)

    def wait_for(
        self, selector: str = "", text: str = "", timeout: float = WAIT_DEFAULT_TIMEOUT
    ) -> dict:
        """Ждёт появления элемента, текста или полной загрузки страницы.

        Нужно перед чтением списка: сразу после перехода страница ещё пустая, и
        Кара честно отвечала «ничего нет» вместо того, чтобы подождать. Ждём
        опросом (шаг WAIT_POLL_STEP) — без событий CDP, которые текущий клиент
        всё равно выбрасывает.
        """
        session = self._ensure_session()
        try:
            limit = float(timeout)
        except (TypeError, ValueError):
            limit = WAIT_DEFAULT_TIMEOUT
        limit = max(1.0, min(limit, WAIT_MAX_TIMEOUT))
        selector = str(selector or "").strip()
        text = str(text or "").strip()
        deadline = time.monotonic() + limit
        while True:
            if selector:
                found = bool(
                    self._eval_string(
                        _JS_WAIT_SELECTOR.replace("__SELECTOR__", json.dumps(selector)),
                        session,
                    )
                )
                what = "элемент «%s»" % selector
            elif text:
                found = bool(
                    self._eval_string(
                        _JS_WAIT_TEXT.replace("__TEXT__", json.dumps(text)), session
                    )
                )
                what = "текст «%s»" % text
            else:
                found = self._eval_string(_JS_READY, session).strip() == "complete"
                what = "полная загрузка страницы"
            if found:
                return {"ok": True, "reason": what}
            if time.monotonic() >= deadline:
                return {"ok": False, "reason": what}
            time.sleep(WAIT_POLL_STEP)

    #: Частые селекторы поля поиска: модель не обязана знать разметку сайта.
    SEARCH_SELECTORS = (
        "input#text",
        "textarea#text",
        'input[name="text"]',
        'textarea[name="text"]',
        'input[type="search"]',
        'input[name="q"]',
        'input[name="query"]',
        'input[type="text"]',
    )

    def search(self, query: str, submit: bool = True, url: str = "") -> dict:
        """Находит поле поиска на странице и печатает в него запрос.

        Живая проверка 04.11.2026: Кара не угадала селектор поисковой строки
        Яндекса и сказала «поля не нашла». Пусть селекторы знает инструмент:
        пробуем типовые и честно сообщаем, если ни одного нет.

        Если передан url, сначала открываем его: «поищи в Яндексе» без открытой
        страницы Яндекса иначе ищет поле на чужой странице (так и вышло в живом
        прогоне, когда Кара сказала «не нашла поле поиска на странице»).

        Если url не передан, а вкладка пустая (about:blank — так поднимается
        своё окно Edge), сразу открываем ВЫДАЧУ поисковика по умолчанию: искать
        поле на пустой странице негде, а человек видит пустое окно (жалоба
        22.11.2026). Открывать стартовую страницу и искать на ней поле нельзя:
        на живом Edge 22.11.2026 поле поиска на стартовой Яндекса не нашлось —
        подсказки лежат в отдельном фрейме, и поиск снова уходил в никуда.
        """
        if url:
            try:
                self.open(url)
            except BrowserError as e:
                return {"ok": False, "reason": "не удалось открыть %s: %s" % (url, _short(e))}
        session = self._ensure_session()
        before = self._eval_string(_JS_LOCATION, session)
        if not url and _blank_page(before):
            return self._open_search_results(query)
        tried = []
        for selector in self.SEARCH_SELECTORS:
            try:
                if self._find_node(selector, session) is None:
                    continue
            except BrowserError:
                continue
            tried.append(selector)
            # Проверку ввода здесь НЕ дублируем: у поиска своя, более строгая
            # проверка (_page_changed + кнопка «Найти»), а лишнее ожидание
            # только удлинило бы ход.
            result = self.type_text(selector, query, submit=submit, verify=False)
            if not result.get("ok"):
                continue
            if not submit:
                result["reason"] = "запрос «%s» введён (%s)" % (query, selector)
                return result
            # Проверяем, что поиск ДЕЙСТВИТЕЛЬНО ушёл: живой прогон 04.11.2026
            # показал, что после ввода страница остаётся на месте (Кара: «вижу
            # главную Яндекса, а не выдачу»).
            if self._page_changed(session, before):
                return {
                    "ok": True,
                    "reason": "запрос «%s» отправлен (%s), страница: %s"
                    % (query, selector, self._page_url(session)),
                }
            # Кнопка «Найти» рядом: жмём её и снова проверяем.
            for label in ("Найти", "Искать", "Search", "Поиск"):
                try:
                    pressed = self.click_text(label, verify=False)
                except BrowserError:
                    continue
                if pressed.get("ok") and self._page_changed(session, before):
                    return {
                        "ok": True,
                        "reason": "запрос «%s» отправлен кнопкой «%s» (%s)"
                        % (query, label, selector),
                    }
        if tried:
            return {
                "ok": False,
                "reason": "запрос введён (%s), но страница не сменилась — поиск не ушёл"
                % ", ".join(tried),
            }
        page = self._page_url(session)
        if _search_start_page(page):
            # Стартовая Яндекса: поля поиска на ней нет (живая проверка 22.11.2026).
            # Не сдаёмся — открываем сразу выдачу.
            return self._open_search_results(query)
        return {
            "ok": False,
            "reason": "не нашла поле поиска на странице «%s» (%s) — открой нужный сайт"
            % (self._page_hint(session), page),
        }

    def _open_search_results(self, query: str) -> dict:
        """Открывает ВЫДАЧУ поисковика по умолчанию и возвращает ответ инструмента.

        Стартовую страницу не открываем: поле поиска на ней не находится
        (подсказки живут в отдельном фрейме). Сразу выдаёшь результат — человек
        видит ответ, а не пустое окно.
        """
        target = _search_url(query)
        _log.debug("Открываю выдачу поисковика: %s", target)
        try:
            info = self.open(target)
        except BrowserError as e:
            return {
                "ok": False,
                "reason": "не удалось открыть поисковик %s: %s"
                % (DEFAULT_SEARCH_URL % "…", _short(e)),
            }
        if _captcha_page(info):
            # Окно больше не пустое — виден запрос Яндекса, — но выдачи нет.
            # Честно говорим модели: путь через браузер здесь не работает,
            # данные надо брать инструментом web_search (API поиска).
            return {
                "ok": False,
                "reason": "Яндекс вместо выдачи показал проверку «не робот» — "
                "для поиска используй web_search, а не браузер",
            }
        return {
            "ok": True,
            "reason": "запрос «%s» открыт в Яндексе: %s" % (query, info.get("url") or target),
        }

    def _page_changed(self, session: str, before: str) -> bool:
        """Сменилась ли страница после отправки (ждём до ~6 с)."""
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            now = self._eval_string(_JS_LOCATION, session)
            if now and now != before:
                return True
        return False

    # --- проверка результата действия ---------------------------------------

    def _page_state(self, session_id: str):
        """Отпечаток НАШЕЙ страницы: адрес, заголовок, начало текста.

        ``None`` — прочитать не удалось. Тогда проверка честно говорит «не
        знаю», а не выдумывает «сработало».

        Список вкладок браузера в отпечаток НЕ входит: живая проверка 25.11.2026
        на 1.12.41 показала, что он шумит сам по себе — Edge открывает свои
        служебные страницы (`edge://sync-confirmation-dialog`, промо-редиректы
        `go.microsoft.com`) через секунду после запуска, и «ничего не делающий»
        клик выглядел как успех.
        """
        try:
            raw = self._eval_string(_JS_PAGE_STATE, session_id)
            data = json.loads(raw)
        except (BrowserError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        return (data.get("u"), data.get("t"), data.get("x"))

    def _wait_change(self, session_id: str, before):
        """Ждёт отклика. True — изменилось, False — нет, None — сравнивать не с чем."""
        if before is None:
            return None
        deadline = time.monotonic() + VERIFY_TIMEOUT
        while True:
            time.sleep(VERIFY_POLL_STEP)
            now = self._page_state(session_id)
            if now is not None and now != before:
                return True
            if time.monotonic() >= deadline:
                return False

    def _field_value(self, selector: str, session_id: str):
        """Значение поля ввода или None, если прочитать не удалось."""
        expression = _JS_FIELD_VALUE.replace(
            "__SELECTOR__", json.dumps(str(selector or ""), ensure_ascii=False)
        )
        try:
            raw = self._eval_string(expression, session_id)
            value = json.loads(raw)
        except (BrowserError, ValueError):
            return None
        if value is None:
            return None
        return str(value)

    def _wait_field_change(self, selector: str, session_id: str, before):
        """Ждёт, пока значение поля изменится. True/False/None."""
        if before is None:
            return None
        deadline = time.monotonic() + VERIFY_TIMEOUT
        while True:
            time.sleep(VERIFY_POLL_STEP)
            now = self._field_value(selector, session_id)
            if now is not None and now != before:
                return True
            if time.monotonic() >= deadline:
                return False

    def _page_hint(self, session: str) -> str:
        """Заголовок страницы для понятных сообщений об ошибке."""
        try:
            return self._eval_string(_JS_TITLE, session).strip()[:60] or "без заголовка"
        except BrowserError:
            return "без заголовка"

    def _page_url(self, session: str) -> str:
        """Адрес страницы для понятных сообщений об ошибке."""
        try:
            return self._eval_string(_JS_LOCATION, session).strip()[:80] or "адрес неизвестен"
        except BrowserError:
            return "адрес неизвестен"

    def click_text(self, text: str, verify: bool = True) -> dict:
        """Нажимает ссылку или кнопку по её ТЕКСТУ (CSS-селектор не нужен).

        Нужно для живых сайтов: модель не знает разметку, но видит слово «Заказы».
        Ищем видимый элемент с таким текстом и жмём по его центру настоящим
        событием мыши (не el.click(): часть сайтов слушает только реальные клики).

        С 1.12.41 проверяет результат: сравнивает состояние страницы до и после
        и возвращает ``changed`` (True/False/None). False значит «нажали, но
        ничего не изменилось» — об этом честно сообщается, а не выдаётся успех.
        Ссылка с target=_blank открывает ДРУГУЮ вкладку: наша страница при этом
        не меняется, поэтому такой клик выглядит как «не изменилась» — так и
        говорим, а посмотреть новую вкладку можно действием tabs или look_screen.
        """
        session = self._ensure_session()
        before = self._page_state(session) if verify else None
        literal = json.dumps(text, ensure_ascii=False)
        expression = _JS_CLICK_TEXT.replace("__TEXT__", literal)
        raw = self._eval_string(expression, session)
        if not raw:
            return {"ok": False, "reason": "не нашла на странице «%s»" % text, "changed": None}
        try:
            point = json.loads(raw)
        except ValueError:
            return {"ok": False, "reason": "не поняла, куда нажимать", "changed": None}
        self._dispatch_click(int(point.get("x", 0)), int(point.get("y", 0)), session)
        changed = self._wait_change(session, before) if verify else None
        return {
            "ok": True,
            "reason": "нажала «%s»" % (point.get("t") or text),
            "changed": changed,
            "where": "страница",
        }

    def click(self, selector: str, verify: bool = True) -> dict:
        """Клик по CSS-селектору через DOM + Input.dispatchMouseEvent.

        С 1.12.41 проверяет результат: состояние НАШЕЙ страницы до и после.
        """
        try:
            session = self._ensure_session()
            before = self._page_state(session) if verify else None
            node = self._find_node(selector, session)
            if node is None:
                return {"ok": False, "reason": "Селектор не найден: %s" % selector, "changed": None}
            self._scroll_into_view(node, session)
            point = _quad_center(self._content_quads(node, session))
            if point is None:
                return {"ok": False, "reason": "Элемент не виден: %s" % selector, "changed": None}
            self._dispatch_click(point[0], point[1], session)
            changed = self._wait_change(session, before) if verify else None
            return {
                "ok": True,
                "reason": "Клик выполнен",
                "changed": changed,
                "where": "страница",
            }
        except BrowserError as e:
            _log.debug("Клик не удался (%s): %s", log.content(selector), _short(e))
            return {"ok": False, "reason": str(e), "changed": None}

    def type_text(
        self, selector: str, text: str, submit: bool = False, verify: bool = True
    ) -> dict:
        """Вводит текст в поле (Input.insertText), при submit — Enter.

        Сам текст нигде не логируется: в нём может быть пароль.
        С 1.12.41 проверяет результат: без submit — изменилось ли значение поля,
        с submit — изменилась ли страница.
        """
        try:
            session = self._ensure_session()
            # Без submit проверяем значение поля, с submit — страницу: снимаем
            # только тот отпечаток, который потом сравним.
            field_before = (
                self._field_value(selector, session) if verify and not submit else None
            )
            page_before = self._page_state(session) if verify and submit else None
            node = self._find_node(selector, session)
            if node is None:
                return {"ok": False, "reason": "Селектор не найден: %s" % selector, "changed": None}
            self._scroll_into_view(node, session)
            if not self._focus(node, session):
                point = _quad_center(self._content_quads(node, session))
                if point is None:
                    return {"ok": False, "reason": "Поле не видно: %s" % selector, "changed": None}
                self._dispatch_click(point[0], point[1], session)
                if not self._focus(node, session):
                    return {
                        "ok": False,
                        "reason": "Поле не принимает фокус: %s" % selector,
                        "changed": None,
                    }
            self._call("Input.insertText", {"text": text}, session_id=session)
            if submit:
                for event_type in ("keyDown", "keyUp"):
                    self._call(
                        "Input.dispatchKeyEvent",
                        {
                            "type": event_type,
                            "key": "Enter",
                            "code": "Enter",
                            "windowsVirtualKeyCode": 13,
                            "nativeVirtualKeyCode": 13,
                        },
                        session_id=session,
                    )
                changed = self._wait_change(session, page_before) if verify else None
                where = "страница"
            else:
                changed = (
                    self._wait_field_change(selector, session, field_before) if verify else None
                )
                where = "поле"
            return {
                "ok": True,
                "reason": "Текст введён и отправлен" if submit else "Текст введён",
                "changed": changed,
                "where": where,
            }
        except BrowserError as e:
            _log.debug("Ввод не удался (%s): %s", log.content(selector), _short(e))
            return {"ok": False, "reason": str(e), "changed": None}

    def screenshot(self) -> bytes:
        """PNG нашей вкладки (для зрения Кары)."""
        session = self._ensure_session()
        result = self._call(
            "Page.captureScreenshot",
            {"format": "png", "captureBeyondViewport": False},
            session_id=session,
        )
        data = result.get("data") or ""
        if not data:
            raise BrowserError("CDP вернул пустой скриншот")
        try:
            return base64.b64decode(data)
        except ValueError as e:
            raise BrowserError("CDP вернул некорректный PNG: %s" % _short(e))

    def print_to_pdf(self, html: str, path: str) -> str:
        """Печатает HTML в PDF через Page.printToPDF. Возвращает путь.

        Печать идёт в отдельной временной вкладке, поэтому текущая страница не
        подменяется; вкладка закрывается сразу после печати.
        """
        document = html if isinstance(html, str) else str(html)
        target_path = os.path.abspath(str(path))
        target_id, session = self._new_page()
        try:
            tree = self._call("Page.getFrameTree", session_id=session)
            frame_id = ((tree.get("frameTree") or {}).get("frame") or {}).get("id")
            if not frame_id:
                raise BrowserError("CDP не сообщил frameId для печати")
            self._call(
                "Page.setDocumentContent",
                {"frameId": frame_id, "html": document},
                session_id=session,
            )
            self._wait_ready(session, timeout=min(self.timeout, 5.0))
            result = self._call(
                "Page.printToPDF",
                {
                    "printBackground": True,
                    "preferCSSPageSize": False,
                    "transferMode": "ReturnAsBase64",
                },
                session_id=session,
            )
            data = result.get("data") or ""
            if not data:
                raise BrowserError("CDP вернул пустой PDF")
            try:
                payload = base64.b64decode(data)
            except ValueError as e:
                raise BrowserError("CDP вернул некорректный PDF: %s" % _short(e))
            folder = os.path.dirname(target_path)
            try:
                if folder and not os.path.isdir(folder):
                    os.makedirs(folder, exist_ok=True)
                with open(target_path, "wb") as handle:
                    handle.write(payload)
            except OSError as e:
                raise BrowserError("Не удалось записать PDF: %s" % _short(e))
            _log.info("PDF напечатан: %d КБ", len(payload) // 1024)
            return target_path
        finally:
            self._close_target(target_id)

    def tabs(self) -> list:
        """Вкладки браузера: [{"id", "title", "url"}]."""
        return [
            {
                "id": page.get("targetId"),
                "title": page.get("title") or "",
                "url": page.get("url") or "",
            }
            for page in self._pages()
        ]

    # --- запуск Edge -------------------------------------------------------

    def _profile_dir(self) -> str:
        return os.path.join(user_data_dir(), self.profile)

    def _candidate_ports(self) -> list:
        ports = []
        if self.port:
            ports.append(self.port)
        for folder in (user_data_dir(), self._profile_dir()):
            port = _read_active_port(folder)
            if port and port not in ports:
                ports.append(port)
        # Своя метка: при явном порте Edge файла DevToolsActivePort не пишет,
        # поэтому после перезапуска Кары только она и помнит, где слушает окно.
        for folder in (self._data_dir, user_data_dir()):
            port = _read_port_marker(folder)
            if port and port not in ports:
                ports.append(port)
        return ports

    def _http_json(self, path: str, timeout: float = None):
        """GET по HTTP-эндпоинту CDP (/json/...). None, если недоступно."""
        if not self.port:
            return None
        url = "http://127.0.0.1:%d%s" % (self.port, path)
        limit = self.timeout if timeout is None else timeout
        try:
            with urllib.request.urlopen(url, timeout=limit) as response:
                return json.loads(response.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def _probe(self, port: int) -> bool:
        previous = self.port
        self.port = int(port)
        try:
            info = self._http_json("/json/version", timeout=min(self.timeout, 3.0))
        except Exception:
            info = None
        if not info or not info.get("webSocketDebuggerUrl"):
            self.port = previous
            return False
        return True

    def _attach_running(self) -> bool:
        """Пробует подключиться к уже запущенному Edge, ничего не ломая.

        Сначала дешёвые источники (свой порт, DevToolsActivePort, наша метка), и
        только если они не помогли — опрос процессов Windows. Так первый же
        заход после обновления подхватывает окно, которое подняла ПРЕДЫДУЩАЯ
        версия Кары: она метку ещё не писала, и без опроса порт неизвестен.
        """
        for port in self._candidate_ports():
            if self._probe(port):
                self._adopt(port)
                return True
        for port in _ports_from_running_edge(self._data_dir or user_data_dir()):
            if self._probe(port):
                self._adopt(port)
                return True
        return False

    def _adopt(self, port: int) -> None:
        """Подключается к найденному окну и запоминает порт для следующего раза."""
        self.port = int(port)
        _log.info("Подключаюсь к уже запущенному Edge (порт %d)", self.port)
        self._connect()
        self._started_by_us = False
        # Своё окно: вкладки в нём наши, поэтому после перезапуска Кары логично
        # вернуться на открытую страницу, а не начинать с пустой.
        if self._explicit_user_dir():
            self._adopt_current_page()
        _write_port_marker(self._data_dir or user_data_dir(), self.port)

    def _adopt_current_page(self) -> bool:
        """Возвращается во вкладку, которой Кара пользовалась до перезапуска.

        Именно СВОЮ вкладку (её идентификатор лежит в метке), а не первую
        попавшуюся: в окне Кары их может быть много, и «какая-нибудь» означала бы
        чтение не той страницы. Чужой браузер (владельца) не трогаем вовсе.
        """
        saved = _read_marker_target(self._data_dir or user_data_dir())
        if not saved:
            return False
        try:
            alive = {str(page.get("targetId") or "") for page in self._pages()}
        except BrowserError as e:
            _log.debug("Список вкладок не получен: %s", e.__class__.__name__)
            return False
        if saved not in alive:
            return False
        self._target_id = saved
        self._owned.add(saved)
        self._marker_target = saved
        _log.info("Вернулась во вкладку своего окна Edge")
        return True

    def _launch(self, path: str, data_dir: str = None) -> None:
        if not self.port:
            self.port = _free_port()
        data_dir = data_dir or user_data_dir()
        self._data_dir = data_dir
        try:
            os.makedirs(data_dir, exist_ok=True)
        except OSError as e:
            raise BrowserError("Не удалось создать каталог профиля Edge: %s" % _short(e))
        args = _launch_args(path, self.port, data_dir, self.profile, self.visible)
        _log.info(
            "Запускаю Edge: порт %d, профиль %s, видимое окно %s",
            self.port,
            self.profile,
            self.visible,
        )
        last = None
        for attempt in range(1, LAUNCH_ATTEMPTS + 1):
            try:
                self._proc = subprocess.Popen(
                    _cmdline(args),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
            except OSError as e:
                raise BrowserError("Не удалось запустить Edge: %s" % _short(e))
            if self._wait_port():
                self._started_by_us = True
                # Метка для следующего запуска Кары: окно переживёт её смерть, и
                # порт нужно будет найти без опроса процессов.
                _write_port_marker(data_dir, self.port)
                return
            last = "Edge не открыл CDP-порт %d за %.0f с" % (self.port, self.timeout)
            _log.warning("Попытка %d/%d: %s", attempt, LAUNCH_ATTEMPTS, last)
            # Гасим СВОЁ дерево, пока родитель ещё жив: после его смерти дочерние
            # процессы остаются и держат профиль, а по имени образа убивать нельзя —
            # это закрыло бы окна владельца (дефект из аудита 19.11.2026).
            note = _kill_own_tree(self._proc)
            _log.info("Уборка перед повтором: %s", note)
            self._terminate()
            if attempt < LAUNCH_ATTEMPTS:
                # Профиль мог остаться «занятым» после закрытия Edge: тогда новый
                # запуск с тем же --user-data-dir не открывает отладочный порт.
                _wait_profile_free(LAUNCH_RETRY_PAUSE)
                self.port = _free_port()
                args = _launch_args(path, self.port, data_dir, self.profile, self.visible)
                _log.info("Повторный запуск Edge: порт %d", self.port)
        raise BrowserError(last)

    def _wait_port(self) -> bool:
        """Ждёт готовности CDP опросом /json/version (без фиксированных пауз)."""
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                _log.warning("Edge завершился при запуске (код %s)", self._proc.returncode)
                return False
            if self._http_json("/json/version", timeout=min(self.timeout, 2.0)):
                return True
            time.sleep(PORT_WAIT_STEP)
        return False

    def _connect(self) -> None:
        info = self._http_json("/json/version", timeout=min(self.timeout, 3.0)) or {}
        url = info.get("webSocketDebuggerUrl")
        if not url:
            raise BrowserError("CDP не сообщил webSocketDebuggerUrl")
        try:
            self._ws = self._open_ws(url)
        except Exception as e:
            raise BrowserError("Не удалось подключиться к CDP Edge: %s" % _short(e))
        _log.info("CDP-канал открыт: %s", url.split("/devtools/")[0] + "/devtools/…")

    def _open_ws(self, url: str):
        """Открывает WebSocket к CDP.

        `legacy=True` — соединение живёт весь срок работы Browser и закрывается
        в close(); контекстный менеджер websockets здесь не подходит и без этого
        флага библиотека ругается DeprecationWarning.
        `max_size=None` — скриншоты и DOM заметно больше мегабайта,
        `proxy=None` — локальный порт обслуживается напрямую, без системных прокси.
        `ping_interval=None` — ВАЖНО: websockets по умолчанию шлёт keepalive-пинги,
        а CDP на них не отвечает, и соединение умирает с «keepalive ping timeout,
        no close frame received» (живая проверка 04.11.2026: Кара поднимала Edge,
        думала над ответом дольше 20 с — и связь рвалась до первой команды). Живучесть
        канала проверяем сами: следующая команда просто упадёт с понятной ошибкой.
        """
        options = dict(
            open_timeout=self.timeout,
            close_timeout=2.0,
            max_size=None,
            proxy=None,
            ping_interval=None,
        )
        try:
            return _ws_connect(url, legacy=True, **options)
        except TypeError:  # старые websockets без параметра legacy
            return _ws_connect(url, **options)

    def _close_running_edge(self) -> None:
        """Закрывает работающий Edge (вызывается только при restart=True).

        Edge умеет жить в фоне («Ускоренный запуск»): одного taskkill мало —
        процессы возвращаются. Поэтому гасим ДЕРЕВО процессов, ждём и при
        необходимости повторяем жёстко; если Edge всё равно жив, говорим
        пользователю, что делать, вместо непонятного отказа.
        """
        if sys.platform != "win32":
            raise BrowserError("Закрыть Edge можно только на Windows")

        def kill(force: bool) -> None:
            args = ["taskkill", "/IM", EDGE_EXE, "/T"]
            if force:
                args.append("/F")
            try:
                subprocess.run(
                    args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=min(self.timeout, 15.0),
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as e:
                raise BrowserError("Не удалось закрыть Edge: %s" % _short(e))

        kill(force=False)
        for attempt in range(3):
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and edge_running():
                time.sleep(PORT_WAIT_STEP)
            if not edge_running():
                return
            _log.info("Edge ещё жив — жёсткое закрытие (попытка %d)", attempt + 1)
            kill(force=True)
        if edge_running():
            raise BrowserError(
                "Edge не закрывается: похоже, включён «Ускоренный запуск» (Startup boost). "
                "Закройте Edge вручную (⋮ → Закрыть Microsoft Edge) и повторите."
            )

    def _terminate(self) -> None:
        """Гасит только наш процесс Edge (если мы его запускали)."""
        process = self._proc
        self._proc = None
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=3.0)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass

    def _wait_process_exit(self, timeout: float = 5.0) -> None:
        process = self._proc
        if process is None:
            return
        try:
            process.wait(timeout=timeout)
        except Exception:
            pass

    # --- CDP ----------------------------------------------------------------

    #: Сколько ждём ответ на проверку живости: это проба, а не команда.
    ALIVE_TIMEOUT = 1.5

    def alive(self, timeout: float = None, probe: bool = True) -> bool:
        """Живо ли соединение с CDP (дешёвая проверка перед использованием кеша).

        Закрытый сокет виден сразу. Иначе — короткий ``Target.getTargets``:
        ошибка уровня протокола (CDP ответил отказом) значит, что связь ЕСТЬ;
        разрыв и таймаут — что её нет. После разрыва сессия помечается мёртвой.
        """
        if _ws_closed(self._ws):
            # Закрытый сокет — уже не сессия: убираем, чтобы её не переиспользовали.
            self._mark_gone()
            return False
        if not probe:
            return True
        try:
            limit = min(self.timeout, self.ALIVE_TIMEOUT if timeout is None else float(timeout))
        except (TypeError, ValueError):
            limit = self.ALIVE_TIMEOUT
        try:
            self._call("Target.getTargets", timeout=limit)
            return True
        except BrowserGone:
            _log.info("Проверка живости CDP: соединение порвано")
            self._mark_gone()
            return False
        except BrowserError:
            # Ответил ошибкой — значит, канал живой: переподключаться незачем.
            return True

    def _mark_gone(self) -> None:
        """Помечает сессию мёртвой: остатки не должны переиспользоваться."""
        self._ws = None
        self._session_id = None
        self._target_id = None
        self._enabled.clear()

    def _call(self, method: str, params: dict = None, session_id: str = None, timeout: float = None) -> dict:
        """Одна CDP-команда с таймаутом; события по пути игнорируются.

        Разрыв связи поднимается как ``BrowserGone`` (отдельно от ошибок
        протокола): вызывающий по нему решает, переподключаться ли.
        """
        websocket = self._ws
        if websocket is None:
            raise BrowserGone("CDP: соединение с Edge не открыто — нужен start()")
        limit = self.timeout if timeout is None else timeout
        self._next_id += 1
        message_id = self._next_id
        payload = {"id": message_id, "method": method, "params": params or {}}
        if session_id:
            payload["sessionId"] = session_id
        try:
            websocket.send(json.dumps(payload))
        except Exception as e:
            self._mark_gone()
            text = "CDP: не удалось отправить %s: %s" % (method, _short(e))
            if _dead_text(e) or _ws_closed(websocket):
                raise BrowserGone(text) from e
            raise BrowserError(text) from e
        deadline = time.monotonic() + limit
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # Молчание дольше таймаута — сессию доверять нельзя: пусть
                # вызывающий переподключится и повторит операцию один раз.
                self._mark_gone()
                raise BrowserGone("CDP не ответил на %s за %.1f с" % (method, limit))
            try:
                raw = websocket.recv(timeout=remaining)
            except TimeoutError:
                self._mark_gone()
                raise BrowserGone("CDP не ответил на %s за %.1f с" % (method, limit)) from None
            except Exception as e:
                self._mark_gone()
                text = "CDP: соединение оборвано на %s: %s" % (method, _short(e))
                if _dead_text(e) or _ws_closed(websocket):
                    raise BrowserGone(text) from e
                raise BrowserError(text) from e
            if raw is None:
                self._mark_gone()
                raise BrowserGone("CDP: соединение закрыто на %s" % method)
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if data.get("id") != message_id:
                # Событие (или ответ на чужую команду). События сети копим: без
                # них нечем ловить JSON из ответов сервера, а текущий клиент
                # раньше просто выбрасывал всё, что не ответ на его запрос.
                if data.get("method"):
                    self._note_event(data)
                continue
            error = data.get("error")
            if error:
                message = error.get("message") if isinstance(error, dict) else str(error)
                raise BrowserError("%s: %s" % (method, message))
            return data.get("result") or {}

    def _eval_string(self, expression: str, session_id: str) -> str:
        """Внутреннее вычисление константного выражения со строковым ответом."""
        result = self._call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": False},
            session_id=session_id,
        )
        if result.get("exceptionDetails"):
            return ""
        value = (result.get("result") or {}).get("value")
        if value is None:
            return ""
        return value if isinstance(value, str) else str(value)

    def _wait_ready(self, session_id: str, timeout: float = None) -> bool:
        """Ждёт document.readyState == complete. Не бросает: страница может тормозить."""
        limit = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            try:
                ready = self._eval_string(_JS_READY, session_id)
            except BrowserError:
                return False
            if ready == "complete":
                return True
            time.sleep(PORT_WAIT_STEP)
        return False

    # --- вкладки -----------------------------------------------------------

    def _pages(self) -> list:
        result = self._call("Target.getTargets")
        return [t for t in result.get("targetInfos", []) if t.get("type") == "page"]

    def _create_page(self) -> str:
        result = self._call("Target.createTarget", {"url": "about:blank"})
        target_id = result.get("targetId")
        if not target_id:
            raise BrowserError("CDP не создал вкладку")
        self._owned.add(target_id)
        return target_id

    def _attach(self, target_id: str) -> str:
        if self._target_id == target_id and self._session_id:
            return self._session_id
        result = self._call(
            "Target.attachToTarget", {"targetId": target_id, "flatten": True}
        )
        session_id = result.get("sessionId")
        if not session_id:
            raise BrowserError("CDP не подключился к вкладке")
        self._target_id = target_id
        self._session_id = session_id
        self._enable(session_id)
        return session_id

    def _new_page(self):
        """Отдельная вкладка (для печати PDF): (targetId, sessionId)."""
        target_id = self._create_page()
        try:
            session_id = self._attach(target_id)
        except BrowserError:
            self._close_target(target_id)
            raise
        return target_id, session_id

    def _close_target(self, target_id: str) -> None:
        if not target_id:
            return
        self._owned.discard(target_id)
        if target_id == self._target_id:
            self._target_id = None
            self._session_id = None
        try:
            self._call("Target.closeTarget", {"targetId": target_id}, timeout=min(self.timeout, 5.0))
        except BrowserError:
            pass

    def _ensure_session(self) -> str:
        """Наша вкладка: существующая или новая. Возвращает sessionId."""
        if self._ws is None:
            raise BrowserGone("CDP: соединение с Edge не открыто — нужен start()")
        alive = {page.get("targetId") for page in self._pages()}
        target_id = self._target_id if self._target_id in alive else None
        if target_id is None:
            for candidate in sorted(self._owned):
                if candidate in alive:
                    target_id = candidate
                    break
        if target_id is None:
            self._owned.discard(self._target_id)
            target_id = self._create_page()
        self._remember_target(target_id)
        return self._attach(target_id)

    def _remember_target(self, target_id: str) -> None:
        """Запоминает вкладку, которой пользуемся: после перезапуска Кары вернёмся в неё.

        Без этого пришлось бы брать «какую-нибудь» открытую вкладку — а в окне
        Кары их может быть много, и она прочитала бы не ту страницу (проверено
        живьём 29.11.2026: подхватилась старая выдача поиска).
        """
        if not target_id or target_id == self._marker_target:
            return
        folder = self._data_dir or user_data_dir()
        if not self.port or not folder:
            return
        if _write_port_marker(folder, self.port, target_id):
            self._marker_target = target_id

    def _enable(self, session_id: str) -> None:
        if session_id in self._enabled:
            return
        for method in ("Page.enable", "DOM.enable"):
            self._call(method, session_id=session_id)
        # Сеть включаем сразу, при входе во вкладку: иначе запросы страницы
        # (XHR/fetch с данными) пройдут ДО того, как Кара попросит JSON, и
        # ловить будет нечего. Отказ сети не должен ломать остальное.
        try:
            self._call(
                "Network.enable",
                {"maxTotalBufferSize": 20_000_000},
                session_id=session_id,
            )
        except BrowserError as e:
            _log.debug("Перехват сети не включился: %s", e.__class__.__name__)
        self._enabled.add(session_id)

    # --- перехват ответов сервера -------------------------------------------

    def _note_event(self, event: dict) -> None:
        """Копит сведения о JSON-ответах сервера (тела читаются по требованию).

        В буфер идут только метаданные: сам JSON может содержать личные данные
        со страницы, поэтому он не логируется и читается лишь тогда, когда Кара
        действительно попросила данные.
        """
        method = event.get("method")
        params = event.get("params") or {}
        if method == "Network.loadingFinished":
            request_id = params.get("requestId")
            if request_id:
                self._net_done.add(request_id)
            return
        if method != "Network.responseReceived":
            return
        response = params.get("response") or {}
        if "json" not in str(response.get("mimeType") or "").lower():
            return
        request_id = params.get("requestId")
        if not request_id:
            return
        self._net_seen.append(
            {
                "id": request_id,
                "url": str(response.get("url") or ""),
                "status": response.get("status"),
            }
        )
        if len(self._net_seen) > NETWORK_KEEP:
            del self._net_seen[:-NETWORK_KEEP]
            self._net_done &= {entry["id"] for entry in self._net_seen}

    def _drain(self, seconds: float) -> None:
        """Слушает события CDP заданное время (для перехвата сети).

        Отдельный путь от `_call`: тому нужен ответ на конкретную команду, а
        здесь мы ждём именно СОБЫТИЯ. Разрыв связи не поднимается исключением —
        вызывающий сам решит, что делать.
        """
        websocket = self._ws
        if websocket is None or seconds <= 0:
            return
        deadline = time.monotonic() + seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            try:
                raw = websocket.recv(timeout=remaining)
            except TimeoutError:
                return
            except Exception as e:  # noqa: BLE001 — обрыв: перехват не важнее работы
                if _dead_text(e) or _ws_closed(websocket):
                    self._mark_gone()
                return
            if raw is None:
                self._mark_gone()
                return
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if data.get("method"):
                self._note_event(data)

    def capture_json(
        self, pattern: str = "", timeout: float = JSON_WAIT, limit: int = JSON_MAX_ITEMS
    ) -> str:
        """Данные ПРЯМО ИЗ ОТВЕТА СЕРВЕРА (XHR/fetch), а не соскобленные с экрана.

        Просьба владельца 17.11.2026: «перехват сети — брать данные прямо из
        ответа сервера». Это единственный путь там, где список рисует скрипт: в
        DOM позиций нет, и никакая прокрутка их не даст.

        Сеть уже включена при входе во вкладку (`_enable`), поэтому запросы,
        сделанные при загрузке страницы, лежат в буфере. Если подходящего ответа
        нет — ждём до `timeout` секунд: страница может догружать данные.
        `pattern` — подстрока адреса, чтобы не тащить всё подряд.
        """
        session = self._ensure_session()
        try:
            wait = float(timeout)
        except (TypeError, ValueError):
            wait = JSON_WAIT
        if wait <= 0:
            wait = JSON_WAIT
        wait = min(wait, JSON_WAIT_MAX)
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = JSON_MAX_ITEMS
        if count <= 0:
            count = JSON_MAX_ITEMS
        count = min(count, JSON_MAX_ITEMS)
        needle = str(pattern or "").strip().lower()

        deadline = time.monotonic() + wait
        while True:
            found = [
                entry
                for entry in self._net_seen
                if self._interesting(entry, needle)
            ]
            if found:
                # Готовые ответы (сервер дослал тело) пробуем первыми. Читаем
                # с запасом: полезный ответ может лежать в буфере четвёртым, а
                # отбор «похоже на список» делается уже по телам.
                found.sort(key=lambda entry: entry["id"] not in self._net_done)
                answer = self._read_json(found[: max(count, 6)], session, count)
                if answer:
                    return answer
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if getattr(self, "_ws", None) is None:
                # Сокета нет (подставной браузер в проверках) — событий не будет,
                # ждать бессмысленно и вредно: это холостой цикл.
                break
            self._drain(min(JSON_DRAIN_STEP, remaining))
        if needle:
            return (
                "JSON по образцу «%s» не поймала: страница таких запросов не делала."
                % pattern
            )
        return (
            "JSON-ответов не поймала: страница брала данные не запросом "
            "(или всё уже было загружено до нас)."
        )

    @staticmethod
    def _interesting(entry: dict, needle: str) -> bool:
        """Стоит ли вообще смотреть этот ответ.

        С образцом — только совпадения по адресу (что попросили, то и даём).
        Без образца — выбрасываем счётчики и трекеры: их JSON это не данные
        страницы (живая проверка 17.11.2026: первым приезжал вебвизор
        «mc.yandex.ru/watch» вместо товаров аптеки).
        """
        url = entry["url"].lower()
        if needle:
            return needle in url
        return not any(host in url for host in TRACKER_HOSTS)

    def _read_json(self, entries: list, session: str, keep: int = JSON_MAX_ITEMS) -> str:
        """Читает тела перехваченных ответов и собирает компактный ответ."""
        captured = []
        for entry in entries:
            try:
                body = self._call(
                    "Network.getResponseBody",
                    {"requestId": entry["id"]},
                    session_id=session,
                )
            except BrowserError as e:
                # Тело живёт недолго: после перехода его уже нет.
                _log.debug("Тело ответа не прочиталось: %s", e.__class__.__name__)
                continue
            text = body.get("body") or ""
            if body.get("base64Encoded"):
                try:
                    text = base64.b64decode(text).decode("utf-8", "replace")
                except Exception:  # noqa: BLE001 — битое тело не должно ронять ход
                    continue
            if not text.strip():
                continue
            item = {
                "url": entry["url"],
                "status": entry["status"],
                "bytes": len(text.encode("utf-8")),
            }
            try:
                item["json"] = json.loads(text)
            except ValueError:
                # Не JSON, хотя сервер так его назвал: отдаём как есть, но мало.
                item["json"] = text[: JSON_MAX_CHARS // 2]
                item["raw"] = True
            item["_score"] = _json_score(item["json"])
            item["_ready"] = entry["id"] in self._net_done
            captured.append(item)
        if not captured:
            return ""
        # Вперёд — то, что похоже на СПИСОК данных; при равенстве — уже догруженное.
        captured.sort(key=lambda item: (item["_score"], item["_ready"]), reverse=True)
        for item in captured:
            item.pop("_score", None)
            item.pop("_ready", None)
        if keep > 0:
            del captured[max(1, int(keep)) :]
        answer = json.dumps({"captured": captured}, ensure_ascii=False)
        # Потолок: сначала убираем лишние ответы, потом ужимаем единственный.
        while len(answer) > JSON_MAX_CHARS and len(captured) > 1:
            captured.pop()
            answer = json.dumps({"captured": captured}, ensure_ascii=False)
        if len(answer) > JSON_MAX_CHARS:
            # Сначала ужимаем САМУ структуру: длинные массивы урезаются, и ответ
            # остаётся данными (общее число видно, первые позиции на месте).
            guard = 0
            while (
                len(answer) > JSON_MAX_CHARS
                and guard < 200
                and isinstance(captured[0].get("json"), (dict, list))
                and _shrink_json(captured[0]["json"])
            ):
                captured[0]["truncated"] = True
                answer = json.dumps({"captured": captured}, ensure_ascii=False)
                guard += 1
        if len(answer) > JSON_MAX_CHARS:
            # Остался, например, один огромный текст — режем его честно.
            raw = json.dumps(captured[0]["json"], ensure_ascii=False)
            room = max(200, JSON_MAX_CHARS // 2)
            while len(answer) > JSON_MAX_CHARS and room > 200:
                room //= 2
                captured[0]["json"] = raw[:room]
                captured[0]["truncated"] = True
                answer = json.dumps({"captured": captured}, ensure_ascii=False)
        return answer

    # --- DOM и ввод ---------------------------------------------------------

    def _find_node(self, selector: str, session_id: str):
        text = (selector or "").strip()
        if not text:
            return None
        document = self._call("DOM.getDocument", {"depth": 0}, session_id=session_id)
        root = (document.get("root") or {}).get("nodeId")
        if not root:
            return None
        found = self._call(
            "DOM.querySelector", {"nodeId": root, "selector": text}, session_id=session_id
        )
        node_id = found.get("nodeId") or 0
        return node_id or None

    def _scroll_into_view(self, node_id: int, session_id: str) -> None:
        try:
            self._call(
                "DOM.scrollIntoViewIfNeeded", {"nodeId": node_id}, session_id=session_id
            )
        except BrowserError:
            pass

    def _content_quads(self, node_id: int, session_id: str) -> list:
        try:
            result = self._call(
                "DOM.getContentQuads", {"nodeId": node_id}, session_id=session_id
            )
            return list(result.get("quads") or [])
        except BrowserError:
            model = self._call("DOM.getBoxModel", {"nodeId": node_id}, session_id=session_id)
            content = (model.get("model") or {}).get("content") or []
            return [content] if len(content) >= 8 else []

    def _dispatch_click(self, x: float, y: float, session_id: str) -> None:
        for event_type, extra in (
            ("mouseMoved", {}),
            ("mousePressed", {"button": "left", "clickCount": 1}),
            ("mouseReleased", {"button": "left", "clickCount": 1}),
        ):
            params = {"type": event_type, "x": x, "y": y}
            params.update(extra)
            self._call("Input.dispatchMouseEvent", params, session_id=session_id)

    def _focus(self, node_id: int, session_id: str) -> bool:
        try:
            self._call("DOM.focus", {"nodeId": node_id}, session_id=session_id)
            return True
        except BrowserError:
            return False

    # --- служебное ----------------------------------------------------------

    def _reset(self) -> None:
        self._ws = None
        self._session_id = None
        self._target_id = None
        self._owned.clear()
        self._enabled.clear()
        self._net_seen.clear()
        self._net_done.clear()
        self._started_by_us = False
        self._proc = None
        self._data_dir = None
        self._marker_target = ""
