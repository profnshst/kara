"""Приёмка распознавания говорящего на живых данных + калибровка порога.

Инструмент отвечает цифрами на критерии владельца: свои фразы узнаются не реже
9 из 10, ложное «свой» на чужом голосе (телевизор) — не чаще 1 из 20, добавка к
задержке меньше секунды. Ничего не пишет в каталог данных владельца (профили
регистрации живут во временном каталоге), не требует прав администратора и не
обращается к сети.

Запуск:
    python scripts/voice_acceptance.py --own <каталог> --other <каталог> [--sweep]
                                       [--model <файл.onnx>] [--json <файл>]
                                       [--low 0.45] [--high 0.60] [--probe]
                                       [--disabled]

Каталоги — wav-файлы (16 кГц mono; другие частоты приводятся модулем).
Из ``--own`` первые три файла идут на регистрацию профиля, остальные — на
проверку; если файлов не больше трёх, проверка идёт по тем же записям, и об
этом честно пишется в отчёте (слабое место замера). Файлы из ``--other`` идут
только на проверку ложных срабатываний.

Коды возврата: 0 — замер сделан, 2 — неверные аргументы, 3 — нечем проверять
(нет модели/движка или модуль выключен).
"""

from __future__ import annotations

import argparse
import datetime
import json
import shutil
import sys
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import voice_id  # noqa: E402
from core import voice_engine_onnx  # noqa: E402

SAMPLE_RATE = 16000
MIN_SECONDS = 1.0
ENROLL_COUNT = 3
SWEEP_START = 0.45
SWEEP_STOP = 0.90
SWEEP_STEP = 0.05
LATENCY_LIMIT_MS = 1000.0

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_READY = 3


# --- чтение звука ---------------------------------------------------------


def read_wav(path) -> tuple:
    """(mono float32, частота). ValueError с понятным текстом, если не выйдет."""
    target = Path(path)
    try:
        with wave.open(str(target), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            frames = handle.getnframes()
            raw = handle.readframes(frames)
            compression = handle.getcomptype()
    except wave.Error as exc:
        raise ValueError("не wav или испорчен: %s" % exc) from exc
    except OSError as exc:
        raise ValueError("файл не читается: %s" % exc.__class__.__name__) from exc
    if str(compression).upper() not in ("NONE", ""):
        raise ValueError("сжатый wav (%s) не поддерживаю" % compression)
    if rate <= 0:
        raise ValueError("непонятная частота в файле")
    if channels <= 0:
        raise ValueError("в файле не указано число каналов")
    if width not in (1, 2, 3, 4):
        raise ValueError("непонятная разрядность (%d байт)" % width)
    if not raw:
        raise ValueError("в файле нет звука")
    if width == 1:
        data = (numpy.frombuffer(raw, dtype=numpy.uint8).astype("float32") - 128.0) / 128.0
    elif width == 2:
        data = numpy.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0
    elif width == 3:
        packed = numpy.frombuffer(raw, dtype=numpy.uint8).reshape(-1, 3).astype("int32")
        values = packed[:, 0] | (packed[:, 1] << 8) | (packed[:, 2] << 16)
        values = numpy.where(values >= (1 << 23), values - (1 << 24), values)
        data = values.astype("float32") / float(1 << 23)
    else:
        data = numpy.frombuffer(raw, dtype="<i4").astype("float32") / float(1 << 31)
    if channels > 1:
        usable = (data.size // channels) * channels
        data = data[:usable].reshape(-1, channels).mean(axis=1)
    return numpy.ascontiguousarray(data.reshape(-1), dtype="float32"), int(rate)


@dataclass
class Sample:
    """Одна запись: путь, имя, звук и причина, если запись не годится."""

    path: Path
    name: str
    samples: object = None
    rate: int = SAMPLE_RATE
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.samples is not None and not self.note

    @property
    def seconds(self) -> float:
        return 0.0 if self.samples is None else float(self.samples.size) / SAMPLE_RATE


def load_samples(folder, *, min_seconds: float = MIN_SECONDS) -> list:
    """Все wav из каталога. Никогда не бросает: проблемы уходят в note."""
    base = Path(folder)
    if not base.is_dir():
        return [Sample(path=base, name=base.name, note="каталога нет: %s" % base)]
    files = sorted(p for p in base.rglob("*") if p.is_file())
    if not files:
        return [Sample(path=base, name=base.name, note="в каталоге нет файлов")]
    out = []
    for path in files:
        if path.suffix.lower() != ".wav":
            out.append(Sample(path, path.name, note="не wav (пропускаю)"))
            continue
        try:
            data, rate = read_wav(path)
        except ValueError as exc:
            out.append(Sample(path, path.name, note=str(exc)))
            continue
        sample = Sample(path, path.name, data, rate)
        if sample.seconds < min_seconds:
            sample.note = "короче %.1f с (%.2f с)" % (min_seconds, sample.seconds)
        out.append(sample)
    return out


def usable(samples) -> list:
    return [item for item in samples if item.ok]


def split_own(samples, count: int = ENROLL_COUNT) -> tuple:
    """(регистрация, проверка, weak). weak=True, если проверка идёт по тем же записям."""
    items = usable(samples)
    enroll = items[:count]
    rest = items[count:]
    if rest:
        return enroll, rest, False
    return enroll, items, True


# --- метрики --------------------------------------------------------------


def verdict_for(score, low: float, high: float) -> str:
    """Решение модуля: ≥ high — свой, ≤ low — чужой, между — неуверенно."""
    if score is None:
        return voice_id.VERDICT_NONE
    if score >= high:
        return voice_id.VERDICT_OWNER
    if score <= low:
        return voice_id.VERDICT_OTHER
    return voice_id.VERDICT_UNSURE


def _rate(part: int, total: int) -> float:
    return 0.0 if not total else 100.0 * part / total


def metrics_at(own_scores, other_scores, low: float, high: float) -> dict:
    """Метрики при заданных границах. Неуверенные считаются отдельно."""
    own_hit = own_miss = own_unsure = own_none = 0
    for score in own_scores:
        verdict = verdict_for(score, low, high)
        if verdict == voice_id.VERDICT_OWNER:
            own_hit += 1
        elif verdict == voice_id.VERDICT_OTHER:
            own_miss += 1
        elif verdict == voice_id.VERDICT_UNSURE:
            own_unsure += 1
        else:
            own_none += 1
    other_false = other_unsure = other_none = 0
    for score in other_scores:
        verdict = verdict_for(score, low, high)
        if verdict == voice_id.VERDICT_OWNER:
            other_false += 1
        elif verdict == voice_id.VERDICT_UNSURE:
            other_unsure += 1
        elif verdict == voice_id.VERDICT_NONE:
            other_none += 1
    own_total = len(own_scores)
    other_total = len(other_scores)
    return {
        "low": round(float(low), 3),
        "high": round(float(high), 3),
        "own_total": own_total,
        "own_hit": own_hit,
        "own_miss": own_miss,
        "own_unsure": own_unsure,
        "own_none": own_none,
        "own_rate": round(_rate(own_hit, own_total), 1),
        "own_unsure_rate": round(_rate(own_unsure, own_total), 1),
        "other_total": other_total,
        "other_false": other_false,
        "other_unsure": other_unsure,
        "other_none": other_none,
        "false_rate": round(_rate(other_false, other_total), 1),
        "own_ok": own_total > 0 and _rate(own_hit, own_total) >= 90.0,
        "false_ok": other_total > 0 and _rate(other_false, other_total) <= 5.0,
    }


def sweep_thresholds(own_scores, other_scores, start: float = SWEEP_START,
                     stop: float = SWEEP_STOP, step: float = SWEEP_STEP) -> list:
    """Перебор единой границы: score ≥ порога — «свой».

    Единая граница, а не пара: так видно, где именно достигаются критерии 90%
    и 5%. Неуверенной зоны в переборе нет — это свойство пары границ.
    """
    rows = []
    value = round(start, 4)
    while value <= stop + 1e-9:
        threshold = round(value, 4)
        own_hit = sum(1 for score in own_scores if score is not None and score >= threshold)
        false = sum(1 for score in other_scores if score is not None and score >= threshold)
        rows.append({
            "threshold": threshold,
            "own_hit": own_hit,
            "own_total": len(own_scores),
            "own_rate": round(_rate(own_hit, len(own_scores)), 1),
            "other_false": false,
            "other_total": len(other_scores),
            "false_rate": round(_rate(false, len(other_scores)), 1),
            "own_ok": len(own_scores) > 0 and _rate(own_hit, len(own_scores)) >= 90.0,
            "false_ok": len(other_scores) > 0 and _rate(false, len(other_scores)) <= 5.0,
        })
        value += step
    return rows


def sweep_window(rows) -> dict:
    """Где одновременно выполняются оба критерия (окно допустимых границ)."""
    good = [row for row in rows if row["own_ok"] and row["false_ok"]]
    if not good:
        return {"first_ok": None, "last_ok": None}
    return {
        "first_ok": min(row["threshold"] for row in good),
        "last_ok": max(row["threshold"] for row in good),
    }


def propose_pair(own_scores, other_scores, *, floor: float = 0.45,
                 ceiling: float = 0.75, margin: float = 0.10) -> dict:
    """Пара порогов из распределений: low выше чужого, high ниже своего.

    ``low`` — «точно чужой»: максимальный чужой балл плюс запас. ``high`` —
    «точно свой»: минимальный свой балл минус запас. Если данных мало, значения
    остаются в разумных рамках (не ниже 0.45 и не выше 0.75).
    """
    own_known = [float(s) for s in own_scores if s is not None]
    other_known = [float(s) for s in other_scores if s is not None]
    low = floor
    high = ceiling
    notes = []
    if other_known:
        low = max(floor, min(0.60, max(other_known) + margin))
    else:
        notes.append("нет чужих записей — нижняя граница взята по умолчанию")
    if own_known:
        high = min(ceiling, max(low + 0.05, min(own_known) - margin))
    else:
        notes.append("нет своих записей — верхняя граница взята по умолчанию")
    if high <= low:
        high = min(0.90, low + 0.05)
        notes.append("свой и чужой перепутаны — границы разведены минимально")
    return {
        "low": round(low, 2),
        "high": round(high, 2),
        "own_min": round(min(own_known), 3) if own_known else None,
        "other_max": round(max(other_known), 3) if other_known else None,
        "notes": notes,
    }


def format_table(rows) -> str:
    """Таблица «порог | свои | ложные | неуверенно | задержка»."""
    head = ("порог", "свои узнаны", "ложные «свой»", "неуверенно", "задержка мс ср/макс")
    lines = ["%-7s %-14s %-16s %-12s %s" % head,
             "-" * 74]
    for row in rows:
        lines.append("%-7.2f %-14s %-16s %-12s %s" % (
            row["threshold"],
            "%d/%d (%.0f%%)" % (row["own_hit"], row["own_total"], row["own_rate"]),
            "%d/%d (%.0f%%)" % (row["other_false"], row["other_total"], row["false_rate"]),
            "%d" % row.get("own_unsure", 0),
            row.get("latency", "—"),
        ))
    return "\n".join(lines)


def format_metrics(metrics: dict, latency: dict) -> str:
    """Строка основной таблицы для выбранных границ."""
    row = {
        "threshold": metrics["high"],
        "own_hit": metrics["own_hit"],
        "own_total": metrics["own_total"],
        "own_rate": metrics["own_rate"],
        "own_unsure": metrics["own_unsure"],
        "other_false": metrics["other_false"],
        "other_total": metrics["other_total"],
        "false_rate": metrics["false_rate"],
        "latency": "%.0f/%.0f" % (latency.get("mean_ms", 0.0), latency.get("max_ms", 0.0)),
    }
    return format_table([row])


# --- замер ----------------------------------------------------------------


def model_info(model_path) -> dict:
    """Что за модель: путь, размер, sha256 из манифеста/сайдкара."""
    info = {"path": None, "size": None, "sha256": None, "window_seconds": None,
            "source": None}
    try:
        path = Path(model_path) if model_path else voice_engine_onnx.find_model()
    except Exception:  # noqa: BLE001
        path = None
    if not path:
        return info
    info["path"] = str(path)
    try:
        info["size"] = path.stat().st_size
    except OSError:
        return info
    manifest = path.with_name("model.json")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        info["sha256"] = data.get("sha256")
        info["window_seconds"] = data.get("window_seconds")
        info["source"] = data.get("source")
    except (OSError, ValueError):
        pass
    if not info["sha256"]:
        sidecar = path.with_suffix(path.suffix + ".sha256")
        try:
            info["sha256"] = sidecar.read_text(encoding="utf-8").strip().split()[0]
        except (OSError, IndexError):
            pass
    if info["window_seconds"] is None:
        try:
            info["window_seconds"] = voice_engine_onnx.window_seconds(path)
        except Exception:  # noqa: BLE001
            pass
    return info


def _make_device(model_path, enabled: bool, data_dir):
    """VoiceId с моделью и ВРЕМЕННЫМ каталогом профилей (данные владельца не трогаем)."""
    if not enabled:
        return voice_id.VoiceId(engine=voice_id.ENGINE_ONNX, data_dir=data_dir, enabled=False)
    engine = voice_engine_onnx.OnnxEngine(model_path) if model_path else None
    return voice_id.VoiceId(
        engine=engine if engine is not None else voice_id.ENGINE_ONNX,
        data_dir=data_dir,
        enabled=True,
    )


def run_acceptance(*, own_dir, other_dir, model_path=None, enroll_count: int = ENROLL_COUNT,
                   low: float = None, high: float = None, enabled: bool = True,
                   sweep: bool = False, probe: bool = False, engine=None) -> dict:
    """Полный замер. Возвращает отчёт (dict) с метриками, свипом и оговорками.

    ``engine`` — готовый объект-движок (тесты): тогда модель не ищется на диске.
    """
    own = load_samples(own_dir)
    other = load_samples(other_dir)
    own_use = usable(own)
    other_use = usable(other)
    warn = []
    non_wav = 0
    for item in own + other:
        if item.ok:
            continue
        if item.note == "не wav (пропускаю)":
            non_wav += 1
            continue
        warn.append({"file": item.name, "note": item.note})
    if non_wav:
        warn.append({"file": "—", "note": "%d файлов не wav — пропущены (читаю только wav)"
                                     % non_wav})
    if not own_use:
        return {"ok": False, "reason": "нечем проверять: нет пригодных своих записей",
                "warnings": warn}
    if not other_use:
        return {"ok": False, "reason": "нечем проверять: нет пригодных чужих записей",
                "warnings": warn}

    enroll, verify, weak = split_own(own_use, enroll_count)
    work = Path(tempfile.mkdtemp(prefix="kara_voice_accept_"))
    try:
        if engine is not None:
            device = voice_id.VoiceId(engine=engine, data_dir=work, enabled=enabled)
        else:
            device = _make_device(model_path, enabled, work)
        thresholds = (low, high) if low is not None and high is not None else device.thresholds()
        if low is not None or high is not None:
            device.set_thresholds(thresholds[0], thresholds[1])
        if not device.ready:
            return {"ok": False, "reason": "нечем проверять: %s" % device.reason,
                    "warnings": warn, "model": model_info(model_path)}
        device.enroll("Приёмка", [(item.samples, item.rate) for item in enroll])
        own_scores, own_times = _score_all(device, verify)
        other_scores, other_times = _score_all(device, other_use)
        latency_all = latency_stats(own_times + other_times)
        metrics = metrics_at(own_scores, other_scores, *thresholds)
        rows = sweep_thresholds(own_scores, other_scores)
        window = sweep_window(rows)
        report = {
            "ok": True,
            "created": datetime.datetime.now().astimezone().replace(microsecond=0).isoformat(),
            "model": model_info(model_path),
            "samples": {
                "own_dir": str(own_dir),
                "other_dir": str(other_dir),
                "own_usable": len(own_use),
                "own_enrolled": len(enroll),
                "own_verified": len(verify),
                "own_files": [item.name for item in own_use],
                "other_usable": len(other_use),
                "verify_overlaps_enroll": bool(weak),
            },
            "thresholds": {"low": round(float(thresholds[0]), 3),
                           "high": round(float(thresholds[1]), 3)},
            "metrics": metrics,
            "own_scores": [None if s is None else round(float(s), 4) for s in own_scores],
            "other_scores": [None if s is None else round(float(s), 4) for s in other_scores],
            "latency": latency_all,
            "sweep": rows if sweep else [],
            "sweep_window": window if sweep else {},
            "proposed": propose_pair(own_scores, other_scores),
            "notes": [],
            "warnings": warn,
        }
        if weak:
            report["notes"].append(
                "проверка идёт по тем же записям, что и регистрация (%d шт): "
                "метрика «свои узнаны» завышена, это слабое место замера"
                % len(verify)
            )
        if probe:
            report["probes"] = run_probes(device, own_use, other_use, thresholds)
        return report
    except voice_id.VoiceIdError as exc:
        return {"ok": False, "reason": "нечем проверять: %s" % exc, "warnings": warn}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _score_all(device, samples) -> tuple:
    """Баллы и времена по каждой записи. Ошибка модуля -> score None."""
    scores = []
    times = []
    for item in samples:
        started = time.perf_counter()
        match = device.identify(item.samples, item.rate)
        times.append((time.perf_counter() - started) * 1000.0)
        scores.append(None if match.verdict == voice_id.VERDICT_NONE else float(match.score))
    return scores, times


def latency_stats(times) -> dict:
    """Среднее и максимум по временам вызовов (мс)."""
    if not times:
        return {"mean_ms": 0.0, "max_ms": 0.0, "limit_ms": LATENCY_LIMIT_MS, "ok": True}
    mean = sum(times) / len(times)
    top = max(times)
    return {"mean_ms": round(mean, 1), "max_ms": round(top, 1),
            "limit_ms": LATENCY_LIMIT_MS, "ok": top < LATENCY_LIMIT_MS}


# --- адверсариальные пробы ------------------------------------------------


def add_noise(data, snr_db: float = 20.0, seed: int = 7):
    """Белый шум заданного отношения сигнал/шум."""
    rng = numpy.random.default_rng(seed)
    power = float(numpy.mean(data ** 2)) or 1e-9
    noise_power = power / (10.0 ** (snr_db / 10.0))
    noise = rng.normal(0.0, float(numpy.sqrt(noise_power)), data.size).astype("float32")
    return (data + noise).astype("float32")


def low_pass(data, window: int = 64):
    """«Простуда»: простой низкочастотный срез (скользящее среднее) + затухание."""
    kernel = numpy.ones(window, dtype="float32") / float(window)
    return (numpy.convolve(data, kernel, mode="same") * 0.8).astype("float32")


def quiet(data, drop_db: float = 12.0):
    """Тише на drop_db и с шумом комнаты."""
    return add_noise((data * (10.0 ** (-drop_db / 20.0))).astype("float32"), snr_db=12.0)


def run_probes(device, own_use, other_use, thresholds) -> dict:
    """Пробы: «телевизор», тихо, «простуда», короткая и обрезанная фраза."""
    low, high = thresholds
    out = {}

    def verdicts(samples, transform=None):
        results = []
        for item in samples:
            data = item.samples if transform is None else transform(item.samples)
            match = device.identify(data, item.rate)
            results.append(match.verdict)
        owner = sum(1 for v in results if v == voice_id.VERDICT_OWNER)
        unsure = sum(1 for v in results if v == voice_id.VERDICT_UNSURE)
        none = sum(1 for v in results if v == voice_id.VERDICT_NONE)
        return {"total": len(results), "owner": owner, "unsure": unsure, "none": none}

    out["tv_noise"] = verdicts(other_use, add_noise)
    out["quiet_own"] = verdicts(own_use, quiet)
    out["cold_own"] = verdicts(own_use, low_pass)
    short = []
    for item in own_use:
        cut = int(0.6 * item.rate)
        match = device.identify(item.samples[:cut], item.rate)
        short.append(match.verdict)
    out["short_own"] = {"total": len(short),
                        "owner": sum(1 for v in short if v == voice_id.VERDICT_OWNER),
                        "unsure": sum(1 for v in short if v == voice_id.VERDICT_UNSURE),
                        "none": sum(1 for v in short if v == voice_id.VERDICT_NONE)}
    clipped = []
    for item in own_use:
        cut = int(0.35 * item.rate)
        match = device.identify(item.samples[cut:], item.rate)
        clipped.append(match.verdict)
    out["clipped_start_own"] = {"total": len(clipped),
                                "owner": sum(1 for v in clipped if v == voice_id.VERDICT_OWNER),
                                "unsure": sum(1 for v in clipped if v == voice_id.VERDICT_UNSURE),
                                "none": sum(1 for v in clipped if v == voice_id.VERDICT_NONE)}
    out["thresholds"] = {"low": round(float(low), 3), "high": round(float(high), 3)}
    return out


# --- командная строка -----------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Приёмка распознавания говорящего: метрики, задержка, свип порога."
    )
    parser.add_argument("--own", required=True, help="каталог записей своего голоса (wav)")
    parser.add_argument("--other", required=True, help="каталог записей чужого голоса (wav)")
    parser.add_argument("--model", default=None, help="путь к ecapa.onnx (иначе авто)")
    parser.add_argument("--sweep", action="store_true", help="перебор порогов 0.45..0.90")
    parser.add_argument("--json", default=None, help="куда записать JSON-отчёт")
    parser.add_argument("--low", type=float, default=None, help="нижняя граница («чужой»)")
    parser.add_argument("--high", type=float, default=None, help="верхняя граница («свой»)")
    parser.add_argument("--probe", action="store_true",
                        help="адверсариальные пробы: телевизор, тихо, простуда, обрезка")
    parser.add_argument("--disabled", action="store_true",
                        help="эмуляция выключенного модуля (ветка «нечем проверять»)")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.low is not None and args.high is not None and not (args.low < args.high):
        print("Неверные пороги: нижний должен быть меньше верхнего.")
        return EXIT_USAGE
    report = run_acceptance(
        own_dir=args.own,
        other_dir=args.other,
        model_path=args.model,
        low=args.low,
        high=args.high,
        enabled=not args.disabled,
        sweep=args.sweep,
        probe=args.probe,
    )
    if not report.get("ok"):
        print(report.get("reason") or "нечем проверять")
        for item in report.get("warnings", []):
            print("  пропущено: %s — %s" % (item["file"], item["note"]))
        return EXIT_NOT_READY
    print("Своих записей: %d (регистрация %d, проверка %d%s)"
          % (report["samples"]["own_usable"], report["samples"]["own_enrolled"],
             report["samples"]["own_verified"],
             ", проверка по записям регистрации" if report["samples"]["verify_overlaps_enroll"] else ""))
    print("Чужих записей: %d" % report["samples"]["other_usable"])
    model = report["model"]
    print("Модель: %s (%.1f МБ, окно %.1f с)"
          % (Path(model["path"]).name if model.get("path") else "не найдена",
             (model.get("size") or 0) / 1024 / 1024, model.get("window_seconds") or 0))
    print()
    print("Свои баллы: %s" % ", ".join("%.2f" % s for s in report["own_scores"] if s is not None))
    print("Чужие баллы: %s" % ", ".join("%.2f" % s for s in report["other_scores"] if s is not None))
    print()
    print(format_metrics(report["metrics"], report["latency"]))
    print()
    print("Критерии: свои ≥90%%: %s | ложные ≤5%%: %s | задержка <1000 мс: %s"
          % ("да" if report["metrics"]["own_ok"] else "НЕТ",
             "да" if report["metrics"]["false_ok"] else "НЕТ",
             "да" if report["latency"]["ok"] else "НЕТ"))
    if report["sweep"]:
        print()
        print("Перебор единой границы (score ≥ порога = «свой»):")
        print(format_table(report["sweep"]))
        window = report["sweep_window"]
        if window.get("first_ok") is not None:
            print("Критерии 90%%/5%% выполняются при пороге %.2f–%.2f"
                  % (window["first_ok"], window["last_ok"]))
        else:
            print("Критерии 90%/5% не выполняются ни при одном пороге из диапазона")
    proposed = report["proposed"]
    print()
    print("Предложение порогов: low=%.2f, high=%.2f (свой минимум %s, чужой максимум %s)"
          % (proposed["low"], proposed["high"], proposed["own_min"], proposed["other_max"]))
    for note in report["notes"]:
        print("Оговорка: %s" % note)
    for item in report["warnings"]:
        print("Пропущено: %s — %s" % (item["file"], item["note"]))
    if report.get("probes"):
        print()
        print("Пробы: %s" % json.dumps(report["probes"], ensure_ascii=False))
    if args.json:
        target = Path(args.json)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("JSON: %s" % target)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
