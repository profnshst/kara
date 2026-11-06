"""Экспорт модели распознавания говорящего (SpeechBrain ECAPA) в ONNX.

Зачем этот скрипт
-----------------
Владелец выбрал SpeechBrain (spkrec-ecapa-voxceleb) как основной движок: он
точнее на коротких фразах. Но SpeechBrain тянет PyTorch, а это сотни мегабайт в
установке — тащить такое в поставку нельзя (владелец отдельно просил учесть вес).

Решение: модель экспортируется в ONNX **один раз на машине сборки**, причём
вместе с извлечением признаков, поэтому на вход графа идёт СЫРОЙ звук
(16 кГц, mono, float32), а на выходе — эмбеддинг говорящего. В поставку
попадают только `voice/ecapa.onnx` и `onnxruntime` (~14 МБ), без torch.

Запуск (окружение сборки, не поставка)::

    F:\\Кара\\.build-voice\\Scripts\\python.exe scripts\\export_voice_model.py

Скрипт печатает путь к модели, её размер и SHA256, а также косинусное совпадение
torch- и onnx-эмбеддингов (паритет должен быть > 0,999 — иначе экспорт кривой).
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

# torch.onnx.export печатает в stdout служебные строки с эмодзи, а консоль русской
# Windows работает в cp1251 и падает с UnicodeEncodeError прямо посреди экспорта
# (проверено: экспорт срывался на «✅»). Поэтому переводим свои потоки в UTF-8,
# не полагаясь на кодировку вызывающей стороны.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — старый Python или подменённый поток
        pass

SAMPLE_RATE = 16000
MODEL_ID = "speechbrain/spkrec-ecapa-voxceleb"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = PROJECT_ROOT / "voice" / "ecapa.onnx"
#: Окно входа модели, секунды. Вход у графа ФИКСИРОВАННЫЙ: динамическая длина
#: здесь не выводится — STFT внутри Fbank делает reshape по форме тензора, и при
#: трассировке с dynamic_axes форма «залипает» на длине демо-сигнала (проверено:
#: экспорт падал на Reshape в speechbrain.processing.features.STFT). Поэтому
#: модель принимает ровно WINDOW_SECONDS секунд, а движок нарезает звук окнами.
DEFAULT_WINDOW_SECONDS = 5.0


class ExportWrapper:
    """Обёртка SpeechBrain: waveform -> fbank -> нормализация -> эмбеддинг.

    PyTorch-модуль создаётся лениво (нужен torch), поэтому класс собирается
    фабрикой `build_wrapper`, а не наследованием на уровне модуля: скрипт должен
    запускаться и падать с понятным текстом, если torch не установлен.
    """


def build_wrapper(torch, classifier):
    """Собирает nn.Module, повторяющий путь encode_batch из SpeechBrain."""

    class Wrapper(torch.nn.Module):
        def __init__(self, clf):
            super().__init__()
            mods = clf.mods
            self.compute_features = mods.compute_features
            self.mean_var_norm = mods.mean_var_norm
            self.embedding_model = mods.embedding_model

        def forward(self, wav):  # wav: [batch, samples] float32, 16 кГц
            # Длины передаём обязательно и ровно так же, как это делает сам
            # SpeechBrain в encode_batch: без них ECAPA уходит в ветку с 4D-входом
            # и reflect-паддингом, который torch 2.15 для 4D запрещает
            # («Padding size 2 is not supported for 4D input tensor»).
            lengths = torch.ones(wav.shape[0], device=wav.device)
            feats = self.compute_features(wav)
            feats = self.mean_var_norm(feats, lengths)
            emb = self.embedding_model(feats, lengths)
            return emb.reshape(wav.shape[0], -1)

    return Wrapper(classifier)


class pad_fix:
    """Обходит запрет torch на reflect-паддинг для 4D-тензоров.

    ECAPA-TDNN работает с 4D-входом [B, 1, F, T] и дополняет последнюю ось парой
    значений ``(p, p)`` в режиме ``reflect``. Torch 2.15 такие пары для 4D больше
    не принимает («Padding size 2 is not supported for 4D input tensor»), из-за
    чего экспорт падал внутри модели — хотя в eager-режиме она считалась верно.
    Для последней оси пара ``(p, p)`` эквивалентна четвёрке ``(0, 0, p, p)``,
    поэтому на время экспорта пара просто разворачивается. После выхода из блока
    оригинальная функция возвращается на место.
    """

    def __enter__(self):
        import torch.nn.functional as functional

        self._original = functional.pad

        def pad(input, pad, *args, **kwargs):  # noqa: A002 — имя как в torch
            if input.dim() == 4 and isinstance(pad, (tuple, list)) and len(pad) == 2:
                pad = (0, 0, int(pad[0]), int(pad[1]))
            return self._original(input, pad, *args, **kwargs)

        functional.pad = pad
        return self

    def __exit__(self, *exc_info):
        import torch.nn.functional as functional

        functional.pad = self._original
        return False


def load_classifier():
    """Загружает предобученную модель SpeechBrain (нужна сеть и torch)."""
    try:
        from speechbrain.inference.speaker import EncoderClassifier
    except ImportError:  # старые версии speechbrain
        from speechbrain.pretrained import EncoderClassifier  # type: ignore
    return EncoderClassifier.from_hparams(source=MODEL_ID, run_opts={"device": "cpu"})


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def probe_wave(torch, seconds: float):
    """Детерминированный сигнал для проверки паритета (без случайности в тесте).

    Форма строго [1, отсчёты]: модель ждёт (batch, samples). Лишняя ось сделала бы
    тензор трёхмерным, ECAPA ушла бы в 4D-ветку и упала на reflect-паддинге —
    именно так и случилось при отладке.
    """
    count = int(SAMPLE_RATE * seconds)
    generator = torch.Generator().manual_seed(20261106)
    base = torch.rand(1, count, generator=generator) * 0.2 - 0.1
    t = torch.arange(count, dtype=torch.float32) / SAMPLE_RATE
    tone = 0.3 * torch.sin(2 * 3.14159265 * 180.0 * t) * torch.exp(-t)
    return base + tone


def inline_external_data(path: Path) -> int:
    """Собирает модель в ОДИН файл: иначе рядом остаётся .data с весами.

    dynamo-экспортёр выносит веса крупной модели во внешний файл. В поставку
    должен уйти один самодостаточный .onnx: рядом с ним движок не обязан
    разбираться в ссылках на данные.
    """
    try:
        import onnx
    except ImportError:
        return path.stat().st_size
    model = onnx.load(str(path))  # читает и внешний .data
    onnx.save_model(model, str(path), save_as_external_data=False)
    sidecar = path.with_suffix(path.suffix + ".data")
    if sidecar.exists():
        sidecar.unlink()
    return path.stat().st_size


def torch_reference(torch, wrapper, seconds: float):
    """Считает эталонный эмбеддинг ДО экспорта: после dynamo модуль трогать нельзя."""
    with torch.no_grad():
        return probe_wave(torch, seconds), wrapper(probe_wave(torch, seconds)).cpu().numpy().reshape(-1)


def parity(onnx_path: Path, torch, wrapper, seconds: float) -> float:
    """Косинусное совпадение torch-эталона и ONNX на том же сигнале."""
    import numpy
    import onnxruntime

    wav, reference = torch_reference(torch, wrapper, seconds)
    session = onnxruntime.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    got = session.run(None, {"wav": wav.numpy()})[0].reshape(-1)
    cosine = float(
        numpy.dot(reference, got)
        / (numpy.linalg.norm(reference) * numpy.linalg.norm(got) + 1e-12)
    )
    print("  паритет %.1f с: косинус %.6f" % (seconds, cosine))
    return cosine


def describe_graph(path: Path) -> None:
    """Показывает, что веса действительно попали в файл (иначе модель бесполезна)."""
    try:
        import onnx
    except ImportError:
        return
    model = onnx.load(str(path), load_external_data=False)
    initializers = len(model.graph.initializer)
    total = 0
    for item in model.graph.initializer:
        size = 1
        for dim in item.dims:
            size *= int(dim)
        total += size
    print("Операторов в графе: %d, инициализаторов: %d, чисел в весах: %s"
          % (len(model.graph.node), initializers, format(total, ",")))


def write_sidecars(out: Path, digest: str, size: int, window: float) -> None:
    """Рядом с моделью: .sha256 (для проверки при загрузке) и манифест."""
    import json

    (out.with_suffix(out.suffix + ".sha256")).write_text(digest + "\n", encoding="ascii")
    manifest = {
        "file": out.name,
        "sha256": digest,
        "size": size,
        "window_seconds": window,
        "sample_rate": SAMPLE_RATE,
        "source": MODEL_ID,
        "url": "",
        "note": (
            "Модель собрана скриптом scripts/export_voice_model.py (SpeechBrain ECAPA → ONNX). "
            "Файл в git не хранится; url можно заполнить, если модель выложена наружу."
        ),
    }
    (out.parent / "model.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("Рядом записаны: %s.sha256 и model.json" % out.name)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Экспорт ECAPA (SpeechBrain) в ONNX")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="куда положить .onnx")
    parser.add_argument(
        "--opset",
        type=int,
        default=18,
        help="версия opset ONNX (dynamo-экспортёр выдаёт операторы новее 17)",
    )
    parser.add_argument("--skip-parity", action="store_true", help="не проверять совпадение")
    parser.add_argument(
        "--seconds",
        type=float,
        default=DEFAULT_WINDOW_SECONDS,
        help="окно входа модели в секундах (по умолчанию %.1f)" % DEFAULT_WINDOW_SECONDS,
    )
    parser.add_argument(
        "--legacy",
        action="store_true",
        help="старый TorchScript-экспортёр (на этой связке версий падает на STFT)",
    )
    args = parser.parse_args(argv)

    try:
        import torch
    except ImportError:
        print("Нет torch: запустите скрипт окружением сборки (.build-voice).", file=sys.stderr)
        return 2

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    print("Загружаю %s …" % MODEL_ID)
    classifier = load_classifier()
    wrapper = build_wrapper(torch, classifier)
    wrapper.eval()

    dummy = torch.zeros(1, int(SAMPLE_RATE * args.seconds), dtype=torch.float32)
    exporter = "torchscript" if args.legacy else "dynamo + обход reflect-паддинга"
    print("Экспортирую в ONNX (opset %d, окно %.1f с, %s) …" % (args.opset, args.seconds, exporter))
    # Эталон считаем ДО экспорта: после dynamo-трассировки модуль лучше не трогать.
    reference = torch_reference(torch, wrapper, args.seconds)[1]
    # Вход фиксированного размера: движок режет звук окнами сам, а статичная форма
    # делает граф предсказуемым (у STFT внутри Fbank reshape не выводится при
    # динамической оси — экспорт падал на Reshape).
    with torch.no_grad(), pad_fix():
        torch.onnx.export(
            wrapper,
            (dummy,),
            str(out),
            input_names=["wav"],
            output_names=["embedding"],
            opset_version=args.opset,
            do_constant_folding=True,
            dynamo=not args.legacy,
        )
    # Проверяем, что веса действительно в файле: «пустой» граф на пару мегабайт
    # выглядит как успешный экспорт, но эмбеддинги считает мусорные.
    size = inline_external_data(out)
    describe_graph(out)

    digest = sha256(out)
    print("Готово: %s" % out)
    print("Размер: %.1f МБ" % (size / 1048576))
    print("SHA256: %s" % digest)
    print("Окно входа: %.1f с (%d отсчётов)" % (args.seconds, int(SAMPLE_RATE * args.seconds)))
    write_sidecars(out, digest, size, args.seconds)

    if not args.skip_parity:
        worst = parity(out, torch, wrapper, args.seconds)
        print("Паритет torch и ONNX: %.6f" % worst)
        if worst < 0.999:
            print("ПАРИТЕТ НИЖЕ 0,999 — экспорт нельзя использовать.", file=sys.stderr)
            return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
