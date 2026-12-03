"""Свои пулы потоков для долгих операций: модель, распознавание, звук.

Зачем: `run_in_executor(None, …)` берёт ОБЩИЙ пул (по умолчанию
``min(32, CPU+4)`` потоков). Одна зависшая операция вычерпывает его — так уже
было с локальным синтезом (task-124): зависший запрос занимал потоки, и всё
остальное, что ходит через тот же пул, вставало.

Свои пулы разводят тракты:

* **модель** — запрос к LLM и уплотнение памяти (самое долгое ожидание);
* **распознавание** — расшифровка записи;
* **звук** — проигрывание ответа и закрытие потока PortAudio (длинный ответ
  держит поток минуту и больше — раньше он занимал общий пул).

Зависшая модель больше не отбирает потоки у звука, а зависшее проигрывание — у
распознавания. Число потоков маленькое нарочно: очередей тут быть не должно,
каждая операция и так под своим таймаутом.
"""

import threading
from concurrent.futures import ThreadPoolExecutor

LLM_POOL_WORKERS = 4
STT_POOL_WORKERS = 2
AUDIO_POOL_WORKERS = 2

_LOCK = threading.Lock()
_POOLS = {}


def _pool(name: str, workers: int) -> ThreadPoolExecutor:
    """Пул создаётся один раз и живёт до конца работы ядра."""
    with _LOCK:
        pool = _POOLS.get(name)
        if pool is None:
            pool = ThreadPoolExecutor(
                max_workers=workers, thread_name_prefix="kara-%s" % name
            )
            _POOLS[name] = pool
        return pool


def llm_pool() -> ThreadPoolExecutor:
    """Запросы к модели и уплотнение памяти."""
    return _pool("llm", LLM_POOL_WORKERS)


def stt_pool() -> ThreadPoolExecutor:
    """Распознавание речи."""
    return _pool("stt", STT_POOL_WORKERS)


def audio_pool() -> ThreadPoolExecutor:
    """Проигрывание звука и закрытие потока PortAudio."""
    return _pool("audio", AUDIO_POOL_WORKERS)
