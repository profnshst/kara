import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import ZVENOAI_API_KEY, ZVENOAI_MODEL
from core.llm import Llm

if __name__ == "__main__":
    assert ZVENOAI_API_KEY, "ZVENOAI_API_KEY пуст — впишите ключ в .env"
    print("Модель:", ZVENOAI_MODEL)
    llm = Llm()
    t0 = time.time()
    a1 = llm.ask("Привет! Меня зовут Артём, ты мой голосовой ассистент Кара. Ответь одной короткой фразой.")
    t1 = time.time() - t0
    print("Ответ 1 (%.1f сек):" % t1, a1)
    t0 = time.time()
    a2 = llm.ask("Как меня зовут? Ответь одной фразой.")
    t2 = time.time() - t0
    print("Ответ 2 (%.1f сек):" % t2, a2)
    ok = "артём" in a2.lower()
    print("ИТОГ:", "OK — память диалога работает" if ok else "ПРОВЕРЬ: имя не удержано")
