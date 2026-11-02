import sounddevice as sd
import soundfile as sf


def play(path: str, volume: float = 1.0) -> None:
    data, sr = sf.read(path, dtype="float32")
    sd.play(data * float(volume), sr, blocking=True)


def stop() -> None:
    """Немедленно глушит воспроизведение — нужно для barge-in."""
    try:
        sd.stop()
    except Exception:
        pass
