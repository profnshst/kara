## Kara 1.12.122 — the voice no longer drops

A voice assistant for Windows: local speech recognition (Whisper), a local F5-TTS voice
clone, memory, Word/Excel/browser tools and a desktop avatar.

### What's new

- **The voice no longer cuts out or falls back mid-answer.** Two causes were found and
  fixed in the local voice path:
  - **Emoji-only fragments.** Answers often end with a "🌿" or "🙂". The stress engine
    (RUAccent) strips emoji and lone punctuation, so the fragment arrived at the voice
    service as an empty string, the F5 model returned no audio and the request failed
    with HTTP 500 (`len() of unsized object`). The core then fell back to the built-in
    Windows voice for the rest of the answer. Now such fragments are never sent to
    synthesis: the core skips them (including a lone emoji as its own sentence), and the
    service answers with a short 0.12 s pause instead of an error if it still gets one.
  - **Tempo check miscalibrated.** The "fast sample" guard expected 10 characters per
    second while the clone actually speaks 15.4–16.5 characters per second at speed 0.95.
    As a result almost every phrase was judged "too fast" and synthesized a second time,
    doubling synthesis time (a 131-character fragment: 18.35 s of speech and ~25 s of
    synthesis instead of ~12 s) — the stream could not keep up with playback, so the
    voice stalled mid-answer. The calibration is now 15.5 chars/s, the threshold 0.85,
    and the expectation scales with the speed setting.
- **Audit.** The program icon was checked end to end: the icon files, the icon embedded
  in `Kara.exe` and in the setup, the Start-menu shortcut, the tray icon and the "K"
  badge on the avatar's chest (ring and letter follow the state colour, dark outline) —
  all are correct. The likely cause of a wrong-looking icon is launching Kara from the
  developer script (`scripts\start_kara.ps1`), which opens a Godot "Kara (DEBUG)" window
  that shows the Godot icon in the taskbar instead of `Kara.exe`'s icon. Also fixed in
  docs: the 1.12.121 row was missing from STATE.
- **Tests:** 3918 passed (skipped 12), including new tests for emoji handling and the
  tempo calibration.

### Installation

1. Download `KaraSetup-1.12.122.exe`.
2. Run it: it installs to `%LOCALAPPDATA%\Programs\Kara`, no administrator rights needed.
3. On first launch, enter your **ZvenoAI API key** (get one at https://zveno.ai) — model
   answers go through this gateway; the key is entered once and stored encrypted.
4. **Local voice** (optional, ~10 GB): tick "Install local voice" in the setup wizard.
   It downloads torch with CUDA and the public F5-TTS_RUSSIAN model; no separate Python
   is needed.

### Integrity check

SHA256: `D085E854419A48AFE7DC49E44C0FC732FAE0A4F0BA1BD85C56B6857271ABF97E`

### System requirements

- Windows 10/11 x64
- A ZvenoAI API key (https://zveno.ai) for model answers
- For the local voice: an NVIDIA GPU (much faster) and ~15 GB of disk space

### Component licences

- Kara code: see the repository
- F5-TTS_RUSSIAN — CC-BY-NC 4.0; Whisper — MIT; XTTS v2 — CPML (non-commercial)
- "Svetlana" voice — Microsoft (personal use only)

This public build contains no personal data of the author (no voice reference samples,
no personal stress dictionary, no fine-tuned checkpoint): the local voice uses the public
F5 model.
