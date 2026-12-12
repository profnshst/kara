"""Семантический поиск по памяти: индекс векторов поверх memory.md и архива.

Зачем: выборка памяти идёт по СЛОВАМ (с дешёвым стеммингом по началу слова), и
пересказ промахивается — «какие планы на выходные» не находит «в субботу
рыбалка». Локальные эмбеддинги ловят смысл. Слова при этом остаются: для имён,
  дат и чисел точное совпадение незаменимо (живой замер 29.11.2026: на запрос про
  близкого человека семантика промахнулась, а слова попали).

Устройство:

* модель — ONNX-эмбеддинги (по умолчанию rubert-tiny2, русский), считаются на
  CPU; ``onnxruntime`` и ``tokenizers`` уже в поставке, поэтому новая зависимость
  ровно одна — файл модели (качается один раз, как модель распознавания);
* индекс ПРОИЗВОДНЫЙ: идентификаторы и векторы лежат одним ``.npz`` рядом с
  данными Кары. Источник правды не меняется — ``memory.md`` и ``remembrance/``;
  индекс можно удалить в любой момент, он пересоберётся;
* гибрид: словесные попадания идут первыми, семантика добавляется с порогом
  похожести — «уверенно неверных» фактов в промпт не тащим;
* деградация: нет модели, нет сети, битый индекс — работает обычный поиск по
  словам, и это НЕ ошибка, а штатный путь.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time

from . import log, paths

_log = log.get("kara.memory.index")

#: Репозиторий модели на Hugging Face и нужные файлы. Переопределяется
#: переменной окружения — так можно проверить другую модель, не трогая код.
MODEL_REPO = os.environ.get("KARA_EMBED_MODEL", "iki13/rubert-tiny2-onnx")
MODEL_FILES = ("model_optimized.onnx", "tokenizer.json")

#: Порог похожести: ниже него факт в промпт не подмешиваем. Значение подобрано
#: на живой памяти владельца: верные пересказы дают 0.48–0.55, случайные пары —
#: ниже 0.40. Порог нарочно с запасом вверх: лучше пропустить, чем соврать.
MIN_SCORE = 0.45
#: Сколько фактов семантика добавляет к словесной выборке.
TOP_K = 6
#: Сколько знаков факта берём в вектор (длинные режем: смысл в начале).
MAX_CHARS = 300
#: Пауза между неудачными попытками поднять модель (секунды).
RETRY_PAUSE = 300.0
#: Потолок текстов в индексе: защита от лавины, а не рабочий режим.
MAX_ITEMS = 4000

_LOCK = threading.Lock()
_MODEL = {"session": None, "tokenizer": None, "failed_at": 0.0}
_INDEX = {"ids": None, "kinds": None, "vectors": None, "hash": "", "built_at": 0.0}
_BUILDING = {"running": False}


# --- модель ------------------------------------------------------------------


def _model():
    """Загружает модель и токенизатор (лениво, один раз). None — если не вышло."""
    with _LOCK:
        if _MODEL["session"] is not None:
            return _MODEL["session"], _MODEL["tokenizer"]
        if time.monotonic() - _MODEL["failed_at"] < RETRY_PAUSE:
            return None, None
        try:
            import onnxruntime
            from huggingface_hub import hf_hub_download
            from tokenizers import Tokenizer

            files = {}
            for name in MODEL_FILES:
                files[name] = hf_hub_download(MODEL_REPO, name)
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = max(1, min(4, os.cpu_count() or 2))
            session = onnxruntime.InferenceSession(
                files[MODEL_FILES[0]], sess_options=options, providers=["CPUExecutionProvider"]
            )
            tokenizer = Tokenizer.from_file(files[MODEL_FILES[1]])
            _MODEL["session"] = session
            _MODEL["tokenizer"] = tokenizer
            _log.info("Семантический поиск: модель %s загружена", MODEL_REPO)
            return session, tokenizer
        except Exception as e:  # noqa: BLE001 — без модели живём словами
            _MODEL["failed_at"] = time.monotonic()
            _log.warning(
                "Семантический поиск недоступен (%s: %s) — ищу по словам",
                e.__class__.__name__,
                str(e)[:120],
            )
            return None, None


def available() -> bool:
    """Готова ли модель. Не грузит её: только смотрит, что уже поднята."""
    return _MODEL["session"] is not None


def embed(texts) -> list:
    """Векторы текстов (среднее по токенам, нормированные). Пусто — если нельзя."""
    session, tokenizer = _model()
    if session is None or tokenizer is None:
        return []
    import numpy as np

    batch = tokenizer.encode_batch([str(text or "")[:MAX_CHARS] for text in texts])
    ids = np.array([item.ids for item in batch], dtype=np.int64)
    mask = np.array([item.attention_mask for item in batch], dtype=np.int64)
    feeds = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
    names = {item.name for item in session.get_inputs()}
    feeds = {key: value for key, value in feeds.items() if key in names}
    out = session.run(None, feeds)[0]
    weights = mask[..., None].astype("float32")
    vectors = (out * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1e-6, None)
    norms = np.clip(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9, None)
    return list(vectors / norms)


# --- источник текстов ---------------------------------------------------------


def _index_dir():
    return paths.DATA_DIR / "memory-index"


def _index_file():
    return _index_dir() / "index.npz"


def _collect() -> list:
    """Все фрагменты для индекса: [(вид, текст)]. Вид: memory | archive.

    Вид нужен, чтобы в ПРОМПТ попадали только текущие факты: архив — это прошлые
    копии, и «забытый» факт не должен возвращаться сам (архив ищем только когда
    человек прямо просит вспомнить).
    """
    from . import memory as memory_mod

    items = []
    seen = set()
    for fact in memory_mod.facts():
        text = str(fact or "").strip()
        if text and text not in seen:
            seen.add(text)
            items.append(("memory", text))
    try:
        for row in memory_mod._read_archive_index():  # noqa: SLF001 — свой модуль
            try:
                text = (memory_mod.archive_dir() / str(row.get("file") or "")).read_text(
                    encoding="utf-8"
                )
            except OSError:
                continue
            for group in memory_mod._parse_sections(text).values():  # noqa: SLF001
                for fact in group:
                    value = str(fact or "").strip()
                    if value and value not in seen:
                        seen.add(value)
                        items.append(("archive", value))
    except Exception as e:  # noqa: BLE001 — архив не обязателен для индекса
        _log.debug("Архив памяти не прочитан: %s", e.__class__.__name__)
    return items[:MAX_ITEMS]


def _source_hash() -> str:
    """Отпечаток источника: меняется — индекс пересобираем."""
    from . import memory as memory_mod

    digest = hashlib.sha1()
    try:
        digest.update(memory_mod.file_path().read_bytes())
    except OSError:
        return ""
    for row in memory_mod._read_archive_index():  # noqa: SLF001
        digest.update(str(row.get("file") or "").encode("utf-8", "replace"))
        digest.update(str(row.get("date") or "").encode("utf-8", "replace"))
    return digest.hexdigest()


# --- индекс ------------------------------------------------------------------


def _load_index():
    """Читает индекс с диска, если он есть и не устарел."""
    path = _index_file()
    if _INDEX["ids"] is not None and _INDEX["hash"] == _source_hash():
        return _INDEX["ids"], _INDEX["kinds"], _INDEX["vectors"]
    if not path.is_file():
        return None, None, None
    try:
        import numpy as np

        with np.load(path, allow_pickle=False) as data:
            ids = [str(value) for value in data["ids"]]
            kinds = [str(value) for value in data["kinds"]]
            vectors = data["vectors"].astype("float32")
            stamp = str(data["hash"].tolist()) if "hash" in data else ""
    except Exception as e:  # noqa: BLE001 — битый индекс не повод падать
        _log.warning("Индекс памяти не прочитан (%s) — пересоберу", e.__class__.__name__)
        return None, None, None
    if stamp != _source_hash():
        return None, None, None
    _INDEX.update(ids=ids, kinds=kinds, vectors=vectors, hash=stamp, built_at=time.monotonic())
    return ids, kinds, vectors


def _save_index(items, kinds, vectors, stamp: str) -> None:
    import numpy as np

    folder = _index_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = _index_file()
    # Имя временного файла ОБЯЗАНО кончаться на .npz: numpy сам дописывает это
    # расширение, и без него переименование искало бы несуществующий файл.
    temp = path.with_name(path.name + ".tmp.npz")
    np.savez_compressed(
        temp,
        ids=np.array(items, dtype=str),
        kinds=np.array(kinds, dtype=str),
        vectors=np.asarray(vectors, dtype="float32"),
        hash=np.array(stamp),
    )
    os.replace(temp, path)
    _log.info("Индекс памяти собран: %d фрагментов", len(items))


def build(force: bool = False) -> bool:
    """Собирает индекс заново. True — если он есть (собран сейчас или раньше)."""
    stamp = _source_hash()
    if not force:
        ids, _kinds, _vectors = _load_index()
        if ids is not None:
            return True
    items = _collect()
    if not items:
        return False
    kinds = [kind for kind, _text in items]
    texts = [text for _kind, text in items]
    vectors = []
    for start in range(0, len(texts), 16):
        chunk = embed(texts[start : start + 16])
        if not chunk:
            return False
        vectors.extend(chunk)
    try:
        _save_index(texts, kinds, vectors, stamp)
    except Exception as e:  # noqa: BLE001 — индекс не важнее работы памяти
        _log.warning("Индекс памяти не сохранён: %s", e.__class__.__name__)
        return False
    _INDEX.update(ids=texts, kinds=kinds, vectors=vectors, hash=stamp, built_at=time.monotonic())
    return True


def warm(background: bool = True) -> None:
    """Готовит индекс в фоне: в голосовом ходу ждать секунды нельзя."""
    if _BUILDING["running"]:
        return
    ids, _kinds, _vectors = _load_index()
    if ids is not None:
        return

    def worker():
        _BUILDING["running"] = True
        try:
            build()
        finally:
            _BUILDING["running"] = False

    if not background:
        worker()
        return
    threading.Thread(target=worker, name="kara-memory-index", daemon=True).start()


# --- поиск -------------------------------------------------------------------


def search(query: str, limit: int = TOP_K, kind: str = "") -> list:
    """Похожие по СМЫСЛУ фрагменты: [(похожесть, текст)]. Пусто — если нельзя.

    ``kind`` — брать только этот вид («memory» для промпта, «archive» для явного
    «вспомни»); пусто — все.
    """
    text = str(query or "").strip()
    if not text:
        return []
    ids, kinds, vectors = _load_index()
    if ids is None:
        # Индекса нет: готовим в фоне и в этом ходу ищем по словам.
        warm()
        return []
    query_vector = embed([text])
    if not query_vector:
        return []
    import numpy as np

    scores = np.asarray(vectors) @ np.asarray(query_vector[0])
    order = np.argsort(-scores)
    found = []
    for index in order:
        if len(found) >= max(1, int(limit)):
            break
        score = float(scores[index])
        if score < MIN_SCORE:
            break
        if kind and kinds[index] != kind:
            continue
        found.append((score, ids[index]))
    return found


def stats() -> dict:
    """Что с индексом — для журнала и проверок."""
    ids, _kinds, _vectors = _load_index()
    return {
        "model": MODEL_REPO,
        "loaded": available(),
        "items": 0 if ids is None else len(ids),
        "file": str(_index_file()),
    }


def reset() -> None:
    """Сбрасывает кэши (тесты и смена модели)."""
    with _LOCK:
        _MODEL.update(session=None, tokenizer=None, failed_at=0.0)
    _INDEX.update(ids=None, kinds=None, vectors=None, hash="", built_at=0.0)


def _dump_json(data) -> str:  # pragma: no cover — вспомогательное для отладки
    return json.dumps(data, ensure_ascii=False)
