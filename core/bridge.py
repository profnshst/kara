"""Мост между ядром и окном Godot (WebSocket).

Токен доступа создаётся при старте ядра: из переменной окружения
KARA_BRIDGE_TOKEN, иначе случайный (secrets.token_urlsafe(32)). Токен
записывается в %LOCALAPPDATA%\\Kara\\bridge.token без перевода строки — этот
файл читает Godot, если запущен отдельным процессом.

Клиент обязан передать токен в заголовке X-Kara-Token. Подключения с
заголовком Origin (то есть из браузера) отклоняются: окно Godot его не шлёт,
а посторонняя страница — шлёт.
"""

import asyncio
import contextvars
import hmac
import json
import os
import secrets
import time

import websockets
from websockets.exceptions import ConnectionClosed

from . import log, paths, speech

_log = log.get("kara.bridge")


def _clean_outgoing(payload: dict) -> dict:
    """Не выпускает клиентам служебную разметку вызова инструмента.

    Мост — последний рубеж: через него уходит всё, поэтому проверяем и здесь.
    Своего шаблона разметки у моста НЕТ: правило одно на проект и живёт в
    core/speech.py. Копии разъезжались буквально: прежний местный шаблон требовал
    границы слова после «invoke» и форму «<invoke_name="read_file">» не ловил —
    именно так разметка и доехала до окна и до синтеза (жалоба владельца
    07.11.2026). Теперь обнаружение общее, поэтому такая форма ловится и тут.

    Ответ целиком заменяем короткой фразой, а не отдаём остатки вырезанной
    разметки: человеческий текст в ответе сохраняет основной путь (main.py),
    а здесь важнее гарантия, что мусор не уйдёт клиенту ни при каком пути.
    """
    if not isinstance(payload, dict) or payload.get("type") != "chat_assistant":
        return payload
    text = payload.get("text")
    if isinstance(text, str) and speech.has_tool_markup(text):
        _log.warning("Убрал разметку вызова инструмента из ответа клиенту")
        cleaned = dict(payload)
        cleaned["text"] = "Готово."
        return cleaned
    return payload

TOKEN_FILE = "bridge.token"
TOKEN_ENV = "KARA_BRIDGE_TOKEN"
TOKEN_HEADER = "X-Kara-Token"

#: Заголовок, которым скрипт (Code Mode) представляется мосту. Окно его не шлёт,
#: поэтому роль клиента видна уже на подключении, до первого сообщения.
ROLE_HEADER = "X-Kara-Role"
ROLE_SCRIPT = "script"

#: Сколько вызовов инструментов разрешено одному скриптовому соединению. Бюджет
#: ОТДЕЛЬНЫЙ от диалога: сценарий не должен съедать шаги разговора (иначе одна
#: пакетная задача упрётся в потолок хода и обычная работа встанет).
TOOL_CALLS_PER_CONNECTION = 40


def _drop_client(clients, client, error) -> None:
    """Убирает мёртвого клиента из набора и говорит об этом в журнале.

    Раньше ошибки отправки пропадали молча (аудит 27.11.2026): окно могло не
    получить ответ или состояние, а в журнале не было ни строчки. Содержимое
    сообщения в лог не пишем — только имя клиента и класс ошибки.
    """
    endpoint = getattr(client, "remote_address", None) or client.__class__.__name__
    try:
        clients.discard(client)
    except Exception:  # noqa: BLE001 — уборка не важнее работы
        pass
    _log.warning(
        "Клиент моста отключён после ошибки отправки (%s): %s",
        endpoint,
        error.__class__.__name__,
    )


def _role_of(headers) -> str:
    """Роль клиента из заголовка: ``script`` для сценариев, иначе окно."""
    if headers is None:
        return ""
    try:
        return str(headers.get(ROLE_HEADER) or "").strip().lower()
    except Exception:  # noqa: BLE001 — заголовков нет: считаем окном
        return ""


def load_token() -> str:
    """Токен моста: из окружения, иначе новый случайный."""
    env = os.environ.get(TOKEN_ENV, "").strip()
    return env or secrets.token_urlsafe(32)


def save_token(token: str) -> None:
    """Пишет токен в файл данных, чтобы его прочитал отдельный Godot."""
    target = paths.resolve(TOKEN_FILE)
    temp = target.with_name(target.name + ".tmp")
    try:
        temp.write_text(token, encoding="utf-8")
        os.replace(temp, target)
        _log.debug("Токен моста записан: %s", target)
    except OSError as e:
        _log.warning("Не смогла записать токен моста: %s", e)


class Bridge:
    def __init__(self, host: str, port: int):
        self._host = host
        self._port = port
        self._clients: set = set()
        # reply() должен отвечать автору текущего сообщения. Обычная
        # переменная здесь не годится: два окна, приславшие сообщение
        # одновременно, перетирали бы её, и ответ уходил не тому (или терялся).
        # ContextVar изолирован по задаче обработчика соединения.
        self._reply_to = contextvars.ContextVar("kara_bridge_reply_to", default=None)
        self._token = load_token()
        save_token(self._token)
        self.on_message = None
        #: Скриптовые клиенты (Code Mode): они НЕ окна, поэтому живут отдельно.
        #: Иначе has_clients() врал бы, что окно подключено, и подтверждения
        #: уходили бы «в пустоту», а рассылка окна шла бы в скрипт.
        self._tool_clients: set = set()
        #: Сколько вызовов сделал каждый скриптовый клиент (id(ws) → счётчик).
        self._tool_calls: dict = {}
        #: Обработчик вызова инструмента из скрипта: async (name, args) -> (ok, text).
        self.on_tool_call = None

    @property
    def token(self) -> str:
        """Токен доступа: его читает инструмент run_script для дочернего процесса."""
        return self._token

    @property
    def _current(self):
        """Клиент, чьё сообщение обрабатывается прямо сейчас (или None)."""
        return self._reply_to.get()

    @_current.setter
    def _current(self, client):
        self._reply_to.set(client)

    async def start(self) -> None:
        async with websockets.serve(self._handler, self._host, self._port):
            await asyncio.Future()

    async def wait_client(self, timeout: float = 45.0) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if self._clients:
                return True
            await asyncio.sleep(0.5)
        return False

    def has_clients(self) -> bool:
        """Есть ли сейчас подключённое окно.

        Нужно там, где ядро обязано спросить пользователя (подтверждение записи
        файла): без окна спрашивать некого, и ждать таймаут бессмысленно.
        """
        return bool(self._clients)

    def _authorized(self, headers) -> bool:
        """Пускать только клиента с нашим токеном и без заголовка Origin."""
        if headers is None:
            return False
        try:
            if headers.get("Origin"):
                return False
            supplied = headers.get(TOKEN_HEADER) or ""
        except Exception:
            return False
        if not supplied:
            return False
        try:
            return hmac.compare_digest(
                supplied.encode("utf-8"), self._token.encode("utf-8")
            )
        except Exception:
            return False

    @staticmethod
    def _headers_of(ws):
        """Заголовки запроса (websockets 17). Нет атрибута — считаем, что нет."""
        try:
            return ws.request.headers
        except Exception:
            return None

    async def _handler(self, ws) -> None:
        headers = self._headers_of(ws)
        if not self._authorized(headers):
            _log.info("Клиент моста отклонён: нет верного токена доступа")
            try:
                await ws.close(1008, "нет доступа")
            except Exception:
                pass
            return
        role = _role_of(headers)
        if role == ROLE_SCRIPT:
            self._tool_clients.add(ws)
            _log.debug("Скриптовый клиент моста подключён")
        else:
            self._clients.add(ws)
        try:
            async for raw in ws:
                try:
                    payload = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(payload, dict):
                    continue
                if payload.get("type") == "ping":
                    # Служебный heartbeat окна: отвечаем сразу, минуя on_message,
                    # иначе в простое Godot рвёт и пересоздаёт соединение.
                    await self.send_to(ws, {"type": "pong", "ts": time.time()})
                    continue
                if payload.get("type") == "tool_call":
                    # Вызов инструмента из скрипта (Code Mode): отвечаем только
                    # этому клиенту, окно не трогаем.
                    await self._handle_tool_call(ws, payload)
                    continue
                if self.on_message is None:
                    # Обработчик ещё не назначен: сообщение не теряем «с
                    # ошибкой» — соединение живёт, в лог уходит только след.
                    _log.debug("Сообщение окна пропущено: обработчик не назначен")
                    continue
                self._current = ws
                try:
                    await self.on_message(payload)
                except Exception as e:
                    _log.warning("Ошибка сообщения от окна: %s", e)
                finally:
                    self._current = None
        except ConnectionClosed:
            # Обычный обрыв Godot — не ошибка, трейсбек в лог не нужен.
            _log.debug("Клиент моста отключился")
        finally:
            self._forget_client(ws)
            if self._current is ws:
                self._current = None

    async def _handle_tool_call(self, ws, payload: dict) -> None:
        """Вызов инструмента из скрипта: спрашиваем ядро и отвечаем этому клиенту.

        Скрипт живёт отдельным процессом, поэтому не может звать диспетчер
        напрямую. Мост — единственный путь: значит, права, подтверждения и
        лимиты остаются в ядре, а не «расширяются» сценарию.
        """
        request_id = str(payload.get("id") or "")
        name = str(payload.get("name") or "")
        args = payload.get("args")
        if not isinstance(args, dict):
            args = {}
        key = id(ws)
        count = self._tool_calls.get(key, 0) + 1
        self._tool_calls[key] = count
        if count > TOOL_CALLS_PER_CONNECTION:
            await self.send_to(
                ws,
                {
                    "type": "tool_result",
                    "id": request_id,
                    "ok": False,
                    "text": "Сценарий сделал больше %d вызовов — это потолок. "
                    "Сократи сценарий или разбей на части." % TOOL_CALLS_PER_CONNECTION,
                },
            )
            return
        handler = self.on_tool_call
        if handler is None:
            await self.send_to(
                ws,
                {
                    "type": "tool_result",
                    "id": request_id,
                    "ok": False,
                    "text": "Вызов инструментов из сценария сейчас недоступен.",
                },
            )
            return
        try:
            ok, text = await handler(name, args)
        except Exception as e:  # noqa: BLE001 — скрипту нужен текст, а не трейсбек
            _log.warning("Вызов инструмента из сценария упал: %s", e.__class__.__name__)
            ok, text = False, "Вызов инструмента не сработал: %s." % e.__class__.__name__
        await self.send_to(
            ws,
            {"type": "tool_result", "id": request_id, "ok": bool(ok), "text": str(text or "")},
        )

    def _forget_client(self, ws) -> None:
        """Убирает клиента из всех наборов: окно и скрипт живут в разных."""
        self._clients.discard(ws)
        self._tool_clients.discard(ws)
        self._tool_calls.pop(id(ws), None)

    async def send_to(self, client, payload: dict) -> None:
        """Отправляет сообщение только одному клиенту.

        Молча терять ошибку нельзя (аудит 27.11.2026): окно могло не получить
        ответ, а в журнале об этом ни строчки. Пишем и убираем мёртвого клиента.
        """
        if client is None:
            return
        payload = _clean_outgoing(payload)
        try:
            await client.send(json.dumps(payload, ensure_ascii=False))
        except Exception as e:  # noqa: BLE001 — мёртвый клиент не важнее работы
            _drop_client(self._clients, client, e)
            self._forget_client(client)

    async def reply(self, payload: dict) -> None:
        """Ответ клиенту, чьё сообщение обрабатывается прямо сейчас."""
        await self.send_to(self._current, payload)

    async def send_except_current(self, payload: dict) -> None:
        """Всем клиентам, кроме того, чьё сообщение сейчас обрабатывается.

        Нужно, чтобы показать в окне сообщение, отправленное другим клиентом
        (например, агентом): инициатор уже нарисовал строку у себя, дублировать
        её не надо.
        """
        if not self._clients:
            return
        skip = self._current
        payload = _clean_outgoing(payload)
        data = json.dumps(payload, ensure_ascii=False)
        clients = [c for c in list(self._clients) if c is not skip]
        results = await asyncio.gather(
            *(c.send(data) for c in clients), return_exceptions=True
        )
        self._note_failures(clients, results)

    async def send(self, payload: dict) -> None:
        if not self._clients:
            return
        data = json.dumps(_clean_outgoing(payload), ensure_ascii=False)
        clients = list(self._clients)
        results = await asyncio.gather(
            *(c.send(data) for c in clients), return_exceptions=True
        )
        self._note_failures(clients, results)

    def _note_failures(self, clients, results) -> None:
        """Разбирает итоги рассылки: мёртвых клиентов убираем, о беде пишем.

        ``CancelledError`` не считаем виной клиента: это отменили саму рассылку.
        """
        for client, result in zip(clients, results):
            if isinstance(result, BaseException) and not isinstance(
                result, asyncio.CancelledError
            ):
                _drop_client(self._clients, client, result)
