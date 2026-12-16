## Kara 1.12.117 — bilingual, verified actions, steadier context

A voice assistant for Windows: local speech recognition (Whisper), a local F5-TTS voice
clone, memory, Word/Excel/browser tools and a desktop avatar.

### What's new

- **Bilingual — Russian and English.** Pick the language in Settings ("Язык / Language")
  or when installing. The choice drives the reply language, speech recognition language and
  the voice: English mode uses an English cloud voice (en-US-AriaNeural) and selects an
  English built-in Windows voice if installed, while the Russian F5-TTS clone stays off.
  Kara follows the language you write in (English by default when English is selected).
- **"Ready" only after a real check.** After any action that changes a file or the screen
  (Word creation/editing, spreadsheet writes, browser clicks, cursor actions) Kara first
  verifies the result: re-reads the file or takes a fresh `look_screen` snapshot. Only then
  does she say "done". If the check fails or nothing is visible, she honestly says it was
  not done and what she sees. This is both a rule in the prompt and a core-level nudge:
  if the model tries to answer without verifying, the turn is extended once and asked to
  check.
- **Raw markup is no longer read aloud.** The markup filter now catches arbitrary
  XML-like tool markup (`<browser>`, `<action>`, garbled tags) in addition to the known
  `tool_calls`/`invoke` forms. Legitimate answers about HTML/XML are not affected.
- **Steadier conversation context.** History limits raised for the 1M-token model:
  up to 400 messages on disk and 160,000 characters in the request (was 160 / 40,000).
  A prompt rule now tells Kara to rely on the whole conversation, not to ask again what
  was already said, and to map misheard words to the topic (e.g. "godod" → Godot).
  The tool-loop limit went from 2 to 8 turns, which multi-step tasks and result checking
  needed.
- **Bilingual installer.** The setup wizard now offers Russian / English and writes the
  chosen language to `.env` as `KARA_LANGUAGE`; it can be changed later in Kara's settings.
- **Docs in English on GitHub.** README.md is now in English; the Russian version is
  README.ru.md.

### Installation

1. Download `KaraSetup-1.12.117.exe`.
2. Run it: it installs to `%LOCALAPPDATA%\Programs\Kara`, no administrator rights needed.
3. On first launch, enter your **ZvenoAI API key** (get one at https://zveno.ai) — model
   answers go through this gateway; the key is entered once and stored encrypted.
4. **Local voice** (optional, ~10 GB): tick "Install local voice" in the setup wizard.
   It downloads torch with CUDA and the public F5-TTS_RUSSIAN model; no separate Python
   is needed.

### Integrity check

SHA256: `A97AF9FE984574EE78E0D04BA0E1EC109A8A41C65D003D67E75BE2996FFB2D66`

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
