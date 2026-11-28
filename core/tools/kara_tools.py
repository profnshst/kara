"""Клиент моста Кары для скриптов — «Code Mode» по-нашему.

Зачем: модель пишет ОДИН сценарий, внутри которого есть циклы, условия и
фильтрация, а в диалог возвращается только итог. Промежуточные данные не
гоняются туда-сюда, шагов «модель → инструмент → модель» становится меньше.

Как это устроено: скрипт запускается отдельным процессом (инструмент
``run_script``), подключается к мосту Кары и зовёт инструменты так же, как это
делала бы сама Кара::

    import kara_tools

    for row in kara_tools.call("browser", action="list", tab=0):
        ...

Права НЕ расширяются: вызовы приходят в ядро, проходят через тот же диспетчер и
те же ограничения, что и обычные вызовы инструментов. Разрешённые инструменты и
действия задаёт ядро (``Kara.SCRIPT_TOOL_ACTIONS``), а не этот модуль — клиент
лишь передаёт запрос.

Модуль нарочно без зависимостей от ``core``: он копируется рядом со скриптом и
должен работать в чистом процессе.
"""

from __future__ import annotations

import json
import os
import uuid

#: Заголовок, которым скрипт представляется мосту (окно этот заголовок не шлёт).
ROLE_HEADER = "X-Kara-Role"
ROLE_SCRIPT = "script"

#: Заголовок с токеном доступа — тот же, что у окна.
TOKEN_HEADER = "X-Kara-Token"


class KaraToolsError(RuntimeError):
    """Вызов инструмента не удался или мост недоступен."""


def _endpoint() -> tuple:
    """Адрес моста и токен: из окружения, которое ставит инструмент run_script."""
    try:
        port = int(os.environ.get("KARA_BRIDGE_PORT") or 9876)
    except (TypeError, ValueError):
        port = 9876
    token = str(os.environ.get("KARA_BRIDGE_TOKEN") or "")
    return port, token


class Client:
    """Одно соединение с мостом: ``call()`` синхронный, как обычная функция."""

    def __init__(self, port: int = 0, token: str = "", timeout: float = 60.0):
        env_port, env_token = _endpoint()
        self.port = int(port or env_port)
        self.token = str(token or env_token)
        self.timeout = float(timeout)
        self._ws = None
        self._calls = 0

    # --- соединение ---------------------------------------------------------

    def connect(self) -> "Client":
        if self._ws is not None:
            return self
        if not self.token:
            raise KaraToolsError(
                "Нет токена моста: скрипт должен запускаться инструментом run_script."
            )
        try:
            from websockets.sync.client import connect as ws_connect
        except Exception as e:  # noqa: BLE001 — понятный текст вместо трейсбека
            raise KaraToolsError("Библиотека websockets недоступна: %s" % e) from e
        uri = "ws://127.0.0.1:%d" % self.port
        try:
            # legacy=True: соединение живёт ДОЛЬШЕ одного вызова — сценарий зовёт
            # инструменты в цикле, поэтому блок `with` нам не подходит. В
            # websockets 17 это штатный способ держать соединение открытым, не
            # получая предупреждения об устаревшем обращении.
            self._ws = ws_connect(
                uri,
                additional_headers={TOKEN_HEADER: self.token, ROLE_HEADER: ROLE_SCRIPT},
                open_timeout=min(10.0, self.timeout),
                # Мост локальный: системный прокси тут только мешает.
                proxy=None,
                legacy=True,
            )
        except Exception as e:  # noqa: BLE001
            raise KaraToolsError(
                "Не удалось подключиться к мосту Кары (%s): она запущена?" % uri
            ) from e
        return self

    def close(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001 — закрытие не важнее работы
                pass

    def __enter__(self) -> "Client":
        return self.connect()

    def __exit__(self, *exc) -> None:
        self.close()

    # --- вызов инструмента --------------------------------------------------

    def call(self, name: str, args: dict = None, **kwargs) -> str:
        """Вызывает инструмент Кары и возвращает его текст.

        ``args`` — словарь аргументов, ``kwargs`` — сокращение для плоских
        аргументов: ``call("browser", action="list")``. Если инструмент вернул
        ошибку, поднимается ``KaraToolsError`` — так скрипт может её поймать и
        решить, продолжать ли.
        """
        payload = dict(args or {})
        payload.update(kwargs)
        self.connect()
        request_id = uuid.uuid4().hex[:12]
        message = {
            "type": "tool_call",
            "id": request_id,
            "name": str(name),
            "args": payload,
        }
        try:
            self._ws.send(json.dumps(message, ensure_ascii=False))
        except Exception as e:  # noqa: BLE001
            raise KaraToolsError("Не удалось отправить вызов «%s»: %s" % (name, e)) from e
        deadline = self.timeout
        while True:
            try:
                raw = self._ws.recv(timeout=deadline)
            except Exception as e:  # noqa: BLE001 — таймаут и обрыв одинаково
                raise KaraToolsError(
                    "Мост не ответил на «%s» за %.0f с." % (name, self.timeout)
                ) from e
            try:
                answer = json.loads(raw)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(answer, dict):
                continue
            kind = answer.get("type")
            if kind == "tool_result" and str(answer.get("id") or "") == request_id:
                text = str(answer.get("text") or "")
                if answer.get("ok") is False:
                    raise KaraToolsError(text or "Инструмент отказал.")
                return text
            # pong и прочие служебные сообщения не наш ответ — просто ждём дальше.
            deadline = max(1.0, deadline - 1.0)

    def tools(self) -> dict:
        """Что сценарию разрешено: {"инструмент": [действия]} — спрашиваем у ядра."""
        raw = self.call("_list_tools")
        try:
            answer = json.loads(raw)
        except Exception:  # noqa: BLE001 — мусор вместо JSON не должен ронять сценарий
            return {}
        return answer if isinstance(answer, dict) else {}


_CLIENT = None


def call(name: str, args: dict = None, **kwargs) -> str:
    """Вызов инструмента через общее соединение (создаётся при первом вызове)."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = Client()
    return _CLIENT.call(name, args, **kwargs)


def tools() -> dict:
    """Что сценарию разрешено: {"инструмент": [действия]} (спрашивает ядро).

    Полезно в начале сценария: не угадывать имена действий, а взять их у ядра.
    """
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = Client()
    return _CLIENT.tools()


def close() -> None:
    """Закрывает общее соединение (необязательно: процесс и так завершится)."""
    global _CLIENT
    if _CLIENT is not None:
        _CLIENT.close()
        _CLIENT = None
