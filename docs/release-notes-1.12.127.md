## Kara 1.12.127 — the voice is back on the GPU, and precision picks itself

> **⚠ Для работы нужен ключ ZvenoAI API — без него ассистент не заговорит.**
> Получить ключ: https://zveno.ai
>
> **⚠ A ZvenoAI API key is required — without it the assistant will not speak.**
> Get a key at https://zveno.ai.

A voice assistant for Windows: local speech recognition (Whisper), a local F5-TTS voice
clone, memory, Word/Excel/browser tools and a desktop avatar.

### What's new

- **After replacing the video card the voice was stuck on the CPU.** The voice service
  picked its device (cuda/cpu) once at start-up. When it started ~80 s after Windows boot,
  while CUDA was not ready yet, `torch.cuda.is_available()` returned False and the service
  stayed on the CPU: 24–44 s per phrase instead of 1.3–1.6 s («голос не поднимается»).
  The service now re-checks CUDA before every model load (F5 and XTTS) and switches to the
  GPU when it is available, and the start-up log line reports the device
  («Служба запущена: …, устройство cuda»). After restarting the service: `/health` →
  `device=cuda`, synthesis 1.3–1.6 s per phrase.
- **Precision mode is now chosen automatically by the GPU** (`precision_policy` /
  `apply_precision` in `voice-local/server.py`):
  - **Ampere and newer** (sm ≥ 8.0: RTX 30/40/50, A-series) → **TF32** for the fp32 parts
    (vocoder, XTTS engine) and the float16 F5 model;
  - **Volta / Turing** (sm 7.x: RTX 20xx, GTX 16xx, V100) → **FP16** (no TF32 in hardware);
  - **Pascal and older** (sm < 7: GTX 10xx …) → **FP32** only (FP16 there is slow and
    spoils the sound);
  - **no CUDA** (AMD / Intel / CPU only) → **CPU**.
  The chosen mode is written to the log (`Точность: tf32 — …`), exposed in `/health`
  (`precision`), and can be forced with `KARA_VOICE_PRECISION=tf32|fp16|fp32|cpu`
  (auto by default).
- **Why not TF32 for the F5 model itself:** f5_tts already loads it in **float16** (337 M
  parameters — tensor cores work: FP16 matmul 21.5 TFLOPS vs 6.7 for fp32 on an RTX 3060).
  TF32 for F5 adds only ~2 % (1.73 → 1.68 s, within noise) while the waveform changes
  (same seed: correlation 0.913) — so the model stays fp16 and TF32 is used for the fp32
  parts only.
- **Tests:** 3971 passed (skipped 12), including 15 tests in `tests/test_voice_cuda.py`
  (CUDA self-heal and the precision policy).

### Installation

1. Download `KaraSetup-1.12.127.exe`.
2. Run it: it installs to `%LOCALAPPDATA%\Programs\Kara`, no administrator rights needed.
3. On first launch, enter your **ZvenoAI API key** (get one at https://zveno.ai) — model
   answers go through this gateway; the key is entered once and stored encrypted.
4. **Local voice** (optional, ~10 GB): tick "Install local voice" in the setup wizard.

### Checksums

- `KaraSetup-1.12.127.exe` — SHA256 `C50533836C55EFFCCD7FB59B4AED46D91F5B43751D2751B595DAD12FB5FBC544`
