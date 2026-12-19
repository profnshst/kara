# Kara — a voice assistant for Windows

**What it is:** an android avatar on your desktop that listens to your voice and answers aloud, looks at your screen, searches the web, reads files, links and the clipboard, sets reminders and holds a text conversation (Russian and English). **What you need:** Windows 10/11 and a **ZvenoAI API key** — get one at https://zveno.ai; **without the key she will not speak**. **Install:** ~300 MB (~1.5 GB with the local voice clone), a few minutes.

The project consists of two parts linked by a local WebSocket bridge (`127.0.0.1:9876`):

* **`preview/`** — the Godot 4.7 window: borderless, transparent, always on top.
  A 3D model, lip-sync driven by synthesis timecodes, cursor tracking, an LED state
  indicator and a chat window.
* **`core/`** — the Python 3.12 core: speech recognition (faster-whisper), speech
  synthesis (edge-tts / local F5-TTS voice clone / built-in Windows voice), calls to the
  model through an OpenAI-compatible API, screenshots and clipboard, tray icon, global
  hotkeys, Word/Excel tools and a Harness option for multi-step tasks.

> Русская версия README: [README.ru.md](README.ru.md)

## Requirements

* Windows 10/11, Python 3.12
* To build the window: Godot 4.7 with export templates
* To build the installer: Inno Setup 6

## System requirements (for an installed Kara)

Everything needed ships inside the installer: you do not install a separate Python, Node,
Office or a browser.

| Item | Minimum | Recommended |
|---|---|---|
| OS | Windows 10 (1809+) or Windows 11, **64-bit only** | Windows 11 x64 |
| CPU | x64, 2 cores; speech recognition needs **AVX** (Intel 2011+, AMD 2015+) | 4+ cores, AVX2 |
| RAM | 4 GB | 8 GB or more |
| Disk | ~2.6 GB installed + ~1.1 GB the installer + ~0.6 GB for the speech model | + space for documents |
| Network | **required** | — |
| Video | any driver with OpenGL 3.3 | NVIDIA with CUDA (faster recognition) |
| Rights | a regular user, no administrator needed | — |

The details, so there are no surprises:

* **The network is always needed.** Understanding and answers go through ZvenoAI,
  speech synthesis through the Microsoft cloud (edge-tts), search through the internet.
  On the **first voice request** the speech recognition model is downloaded (~0.5 GB, into
  `%USERPROFILE%\.cache\huggingface`); without internet voice input will not come up, text
  and documents keep working (except calls to the model, of course).
* **Speech recognition** uses ctranslate2: it picks instructions itself (SSE4/AVX/AVX2/AVX512),
  so on an old CPU without AVX voice may not work — the rest of the features do.
* **Browser.** The “browser” tool and PDF printing need Microsoft Edge — it ships with both
  Windows 10 and Windows 11. If Edge is removed, Kara honestly says this feature is
  unavailable.
* **Office is not required.** Word and PDF documents are created without it. An installed
  Excel is needed only for advanced formula recalculation (an option).
* **Microphone and speakers** are only for voice. Text chat, documents, files and the
  browser work without them.
* **First launch.** The installer is not signed, so SmartScreen may say “Unknown publisher”:
  “More info” → “Run anyway”. Then Kara asks for a ZvenoAI key — it is entered once and
  stored encrypted (DPAPI).
* **User data** lives in `%LOCALAPPDATA%\Kara`: settings, history, long-term memory
  (`memory.md`), logs. On another computer they start clean: empty memory, default
  settings; Kara's prompt is in the code and the name “Kara” is recognized thanks to
  hotwords in the code.
* **Multiple monitors and DPI scaling** are supported; the avatar window is always on top.

## Installing for development

```powershell
cd <project folder>
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The API key is set once — via the “API key…” tray menu (or the setup wizard). The key is
**never stored in plain text**: it is encrypted with Windows tools (DPAPI) and lives in
`%LOCALAPPDATA%\Kara\key.bin`. The `ZVENOAI_API_KEY` environment variable is supported as
a fallback.

Kara works with the **ZvenoAI** gateway (`https://api.zveno.ai/v1`) — that is the default
and you do not need to change it in the window. Technically any OpenAI-compatible gateway
will do: the address is overridden by `ZVENOAI_BASE_URL` in `.env`, though the interface
has no support for other gateways — it is designed for ZvenoAI.

## Running

```powershell
pwsh -File scripts\start_kara.ps1     # start the core and the window
pwsh -File scripts\stop_kara.ps1      # stop
```

The core alone (no window, no global hotkeys):

```powershell
.\.venv\Scripts\python.exe -m core.main --console
```

## Controls

| Key | Action |
|---|---|
| `F9` (hold) | talk to Kara |
| mouse button 4 or 5 | the same (enable in “Settings…”, off by default) |
| `F10` | screenshot — attached to your next question |
| `F8` | explain what is in the clipboard |
| `C` | chat window (when Kara's window is active; globally — from the tray) |
| `Ctrl+Alt+K` | show or hide the avatar |
| `Ctrl+Alt` + drag / wheel | move / scale |
| `Esc` | exit (with confirmation) |

Hotkeys, the mouse push-to-talk button and volume are changed in the “Settings…” tray menu.
The language (Russian / English) is chosen there too; it also determines the reply
language, recognition language and voice.

Kara opens the chat window by herself when she wants to show something: links (clickable),
lists, code or long text. Addresses are not read aloud — they go into the window while a
short phrase is spoken. Links that were not in the conversation are marked as unverified:
Kara does not show invented addresses.

## Where the data lives

Everything mutable is kept outside the project tree in `%LOCALAPPDATA%\Kara`:

| File | What it is |
|---|---|
| `key.bin` | API key encrypted with DPAPI |
| `settings.json` | hotkeys, volume, model, language and other options |
| `history.json` | conversation history (up to 400 messages, cleared from the tray) |
| `logs\core.log` | rotating log (answer content is not written to the log) |
| `temp\` | temporary synthesis and recording files, cleaned automatically |

The directory can be overridden with the `KARA_DATA_DIR` environment variable.

## Updates

Kara checks GitHub releases for a newer version (30 seconds after start, then every 6 hours),
downloads the installer, verifies its SHA256 against the release description and installs it
silently, then restarts herself. The checkbox “Update automatically from GitHub” is in
Settings, on by default (`auto_update`).

## Building the installer

```powershell
pwsh -File build.ps1                      # stage + Godot export + Inno Setup
pwsh -File build.ps1 -SkipInstaller       # stage only
pwsh -File build.ps1 -RefreshPython       # also refresh dependencies in the bundled Python
pwsh -File build.ps1 -PublicRelease       # public build: no personal voice data
```

The result is `dist\KaraSetup-<version>.exe` and a checksum file. The version comes from
the `VERSION` file (a single source for the core, the window and the installer).
The installer offers a choice of language (Russian / English) and writes the chosen one
to `.env` as `KARA_LANGUAGE`; it can be changed later in Kara's settings.

`scripts\verify_stage.ps1` compares the stage with the sources by hashes and fails if the
build is behind the code — that is why an old version without chat and link reading used to
end up in the installer.

## Security

* the API key is never written to a plain file and is never passed as a command-line argument;
* the bridge accepts only a client with a one-time token (`KARA_BRIDGE_TOKEN`, otherwise
  `%LOCALAPPDATA%\Kara\bridge.token`) and rejects connections with an `Origin` header, i.e.
  from a browser;
* files that look like secrets (`.env`, `*.pem`, `id_rsa*`, `*token*`) are never read or sent
  to the model;
* contents of answers, the clipboard and the screen are not written to logs.

## Licences

The model `assets/models/candidates/rocketbox/Female_Adult_01_facial.fbx` is RocketBox, MIT.
The `addons/godot_mcp` plugin is third-party (see `addons/godot_mcp/LICENSE`).
The F5-TTS_RUSSIAN voice model is CC-BY-NC 4.0; Whisper is MIT; XTTS v2 is CPML
(non-commercial); the “Svetlana” voice is Microsoft (personal use only).

The public release does **not** include the owner's personal voice data (voice references,
personal stress dictionary, fine-tuned checkpoint): the local voice uses the public F5 model
downloaded by the component installer.

## History and handover

What changed and when (review fixes, found defects, decisions, known limitations and
pitfalls) is in [HANDOFF.md](HANDOFF.md) (in Russian). The working rules for the agent are
in [AGENTS.md](AGENTS.md).
