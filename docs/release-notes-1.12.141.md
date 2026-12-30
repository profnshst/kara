## Kara 1.12.141 — GigaAM hears and tells who said what, and she clicks buttons herself

> **⚠ Для работы нужен ключ ZvenoAI API — без него ассистент не заговорит.**
> Получить ключ: https://zveno.ai
>
> **⚠ A ZvenoAI API key is required — without it the assistant will not speak.**
> Get a key at https://zveno.ai.

A voice assistant for Windows: local speech recognition (Whisper; optional GigaAM for Russian),
speaker diarization, a local F5-TTS voice clone, memory, Word/Excel/browser/UI tools and a
desktop avatar.

### What's new

- **GigaAM + diarization — «who said what» (1.12.138).** An optional Russian speech-recognition
  and speaker-diarization stack on sherpa-onnx (ONNX runtime, no PyTorch): GigaAM v3 (MIT),
  pyannote segmentation-3.0, CAM++ voice embeddings, Silero VAD. New tool `transcribe_audio`:
  give it a recording (wav/flac/ogg; mp3/m4a if ffmpeg is installed) and get
  `[00:00] Спикер 1: …` lines; `action=install` downloads the models (~200 MB, once; **not
  shipped**), `action=status` shows what is installed. On a CPU 18.5 s of audio was transcribed
  and diarized in ~1.5 s. Without the models everything works as before (Whisper + ECAPA) —
  the tool honestly says «не установлена».
- **Speaker names from the saved voice profiles (1.12.139).** Each diarization cluster is
  matched against the voice profiles via the same VoiceId check as the live dialogue: a
  confident match gives the name (`[00:07] Владимир: …`), unsure gives «Владимир
  (неуверенно)», strangers stay «Спикер N». No profiles / voice id off → anonymous as before.
- **New `stt_engine` setting**: `whisper` (default for everyone) or `gigaam` — Russian speech
  recognition for live voice turns. If `gigaam` is chosen but the models are missing, the core
  logs a warning and falls back to Whisper — other installations are unaffected.
- **Windows UI: button clicks fixed, typing into fields added (1.12.140–1.12.141).** The
  dispatcher used to turn the `name` argument into a file path for every tool —
  `ui_click(name="Проверить")` searched for `…\Documents\Кара\Проверить` and could not find
  the button. Now `name` is a path only for the file tools (read_document, edit_document,
  format_document, excel, office); for `ui_click`/`ui_text`/`ui_scroll` it is the element's
  name again (`find_files` mask and `voice_profile` name stay as typed). New tool **`ui_type`**
  writes text into a field via `ValuePattern.SetValue` (fallback `LegacyIAccessible.SetValue`),
  no mouse or keyboard, and reads the field back to confirm «теперь там „…“». Live exam (a
  WinForms window with an input field, a «Проверить» button and an 80-line list): `ui_tree` →
  `ui_type` → `ui_click` → `ui_text` → `ui_scroll` — done by Kara herself, no Harness; the
  status became «Нажато! Текст: Привет, Кара!» and the list was scrolled to «Строка 80».
- **Longer conversational answers (1.12.133)** — a conversation-detail layer in the prompt
  after the soul block.
- **Snowflake LED badge (1.12.134–1.12.137)** — the avatar's LED indicator can be drawn as
  the owner's snowflake: rays, cat ears and centre disc in the state colour, a white «К» in
  the middle. Off by default for everyone: `avatar_led = "ring"` (the usual ring);
  `"snowflake"` is an individual setting.
- **Tests:** 4050 passed (skipped 12); new `tests/test_gigaam.py` (22),
  `tests/test_uia_name_path.py` (4), `tests/test_uia_type.py` (7).

### Installation

1. Download `KaraSetup-1.12.141.exe`.
2. Run it: it installs to `%LOCALAPPDATA%\Programs\Kara`, no administrator rights needed.
3. On first launch, enter your **ZvenoAI API key** (get one at https://zveno.ai) — model
   answers go through this gateway; the key is entered once and stored encrypted.
4. **Local voice** (optional, ~10 GB): tick "Install local voice" in the setup wizard.
5. **GigaAM models** (optional, ~200 MB): ask Kara «установи GigaAM» (tool `transcribe_audio`,
   action=install) — the models download into `%LOCALAPPDATA%\Kara\gigaam`.

### Checksums

- `KaraSetup-1.12.141.exe` — SHA256 `4A3B7C2FE45B7888F5EDE8FEE9F4712AAEB1A899820038F9A9CC444120ED8A72`