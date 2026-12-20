## Kara 1.12.130 — the chat window: new fonts, a thinking timer, and a size it remembers

> **⚠ Для работы нужен ключ ZvenoAI API — без него ассистент не заговорит.**
> Получить ключ: https://zveno.ai
>
> **⚠ A ZvenoAI API key is required — without it the assistant will not speak.**
> Get a key at https://zveno.ai.

A voice assistant for Windows: local speech recognition (Whisper), a local F5-TTS voice
clone, memory, Word/Excel/browser tools and a desktop avatar.

### What's new

- **A redesigned chat window:**
  - **New fonts (OFL):** Manrope for message text and controls, Unbounded for the names
    «Ты:» / «Кара:», headings and buttons. Text size is still adjustable (A− / A+,
    11–20 pt, default 15).
  - **“Кара думает… N с”** — a status line with a pulsing dot and a timer appears under
    the log while an answer is on its way, then hides when the answer arrives.
  - **Accent buttons:** «Отправить», «Очистить» and «Добавить файл» now share one accent
    style (theme accent fill, white label, rounded corners; hover / pressed / disabled
    states). The input field got a thin border.
  - **The window remembers its size.** Drag the chat window to the size you like — it is
    saved (`view/chat_size` in `settings.cfg`) and the window opens at exactly that size
    next time. It is still fitted into the screen if it would not fit.
  - **No underlay plates:** a first attempt at message “bubbles” looked like random
    rectangles behind the text, so the underlays were removed — the text sits directly on
    the panel again, like before.
- **Tests:** 3982 passed (skipped 12); new `tests/test_chat_style.py` (11 checks: fonts,
  status row, accent buttons, size persistence); Godot headless chat checks
  (theme / font / markup / files) pass.

### Installation

1. Download `KaraSetup-1.12.130.exe`.
2. Run it: it installs to `%LOCALAPPDATA%\Programs\Kara`, no administrator rights needed.
3. On first launch, enter your **ZvenoAI API key** (get one at https://zveno.ai) — model
   answers go through this gateway; the key is entered once and stored encrypted.
4. **Local voice** (optional, ~10 GB): tick "Install local voice" in the setup wizard.

### Checksums

- `KaraSetup-1.12.130.exe` — SHA256 `C6E992B269075F3A41AAC6A3DC5D42C8DAA16D92E9013CC0F98402C6CF8889D7`
