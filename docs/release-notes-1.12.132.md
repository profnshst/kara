## Kara 1.12.132 — she picks the right tool, keeps her Harness promise, and Harness can click

> **⚠ Для работы нужен ключ ZvenoAI API — без него ассистент не заговорит.**
> Получить ключ: https://zveno.ai
>
> **⚠ A ZvenoAI API key is required — without it the assistant will not speak.**
> Get a key at https://zveno.ai.

A voice assistant for Windows: local speech recognition (Whisper), a local F5-TTS voice
clone, memory, Word/Excel/browser tools and a desktop avatar.

### What's new

- **A tool-choice table in Kara's instructions.** She has many overlapping tools (read a
  page: browser / ui_text / look_screen; click: ui_click / cursor), and she used to grab the
  first one she remembered. The system prompt now has a table «задача → инструмент»:
  - read a page in a regular browser → `ui_text`;
  - click an element by its known name → `ui_click`;
  - a self-drawn browser / unfamiliar screen → `look_screen`, then `cursor`;
  - read text in an open document → `live_document` / `read_document`;
  - a complex multi-step job → `harness_task`, not ten calls of her own.
  Plus: do not grab the first tool that comes to mind; if a tool from the table did not
  work, move to its neighbour (ui_text → look_screen) instead of hammering it again; if a
  job turns out to be multi-step, hand it to `harness_task`.
- **«Отдам Харнессу» now requires an actual `harness_task` call in the same answer.**
  The core catches the promise: if Kara writes that she will give a task to Harness but
  never calls the tool during that turn, she is asked once to really call it (or drop the
  promise); if she insists, the promise sentences are stripped from the reply. A
  background `harness_task` (via `background_task`) counts as a call. No more «promised and
  forgot» — a promise without a call no longer reaches the user.
- **Harness limits ×3** (owner's request): default run timeout 900 → 2700 s, max
  3600 → 10800 s, report cap 8000 → 24000 chars; dispatcher/limits: per-call 3600 → 10800,
  turn 600 → 1800, session 3600 → 10800; model wait 600 → 1800, turn cap 300 → 900; background
  task 600 → 1800 s, result 4000 → 12000 chars.
- **Computer Use for Harness (cua).** DeepSeek-V4.1-Flash-1214 is trained for computer use;
  Harness now gets it as an MCP server `dsh_cua` (`dsh --profile cua-mcp` from the DeepSeek
  Harness app 0.3+; tools `cua_get_api_reference`, `cua_run_code`, `cua_reset`). Kara can
  hand Harness «do it in the window» jobs — it looks at the screen and clicks by itself.
  Live check: a read-only task ran in 82 s / 4 steps and correctly named the open windows
  and the active one.
  Note: the hidden headless Harness runs with `DSH_CUA_CONSENT=allow` (auto-approval of app
  access — there is nobody to press «Allow» in a hidden run).
- **Tests:** 4003 passed (skipped 12); new `tests/test_tool_choice.py` (21 checks: the table,
  promise regex, the `ask` loop with a fake model, limits ×3, cua patch).

### Installation

1. Download `KaraSetup-1.12.132.exe`.
2. Run it: it installs to `%LOCALAPPDATA%\\Programs\\Kara`, no administrator rights needed.
3. On first launch, enter your **ZvenoAI API key** (get one at https://zveno.ai) — model
   answers go through this gateway; the key is entered once and stored encrypted.
4. **Local voice** (optional, ~10 GB): tick "Install local voice" in the setup wizard.

### Checksums

- `KaraSetup-1.12.132.exe` — SHA256 `773295B3B99B630260D180F683A10DB7AE162FC9A1D4C3BDA5751EA57EA0E5BD`
