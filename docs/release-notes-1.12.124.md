## Kara 1.12.124 — the Avatar tab, a softer rim light and natural hair

A voice assistant for Windows: local speech recognition (Whisper), a local F5-TTS voice
clone, memory, Word/Excel/browser tools and a desktop avatar.

### What's new

- **Settings → «Аватар» (Avatar) tab.** The avatar's appearance can now be changed from
  the settings window: **brightness** (25–120%), **paleness** (0–100%), **avatar size /
  window scale** (80–150% of 600×900) and the **android skin style**. The window applies
  every change live — no restart. The values live in `settings.json`
  (`avatar_brightness`, `avatar_pale`, `avatar_scale`, `avatar_android`) and the window
  also keeps a copy in its own `user://settings.cfg`.
- **Hotkeys now behave consistently.** `-`/`=` (paleness), `[`/`]` (brightness) and `G`
  (android style) were never broken — but they only reached the avatar window while that
  window had keyboard focus. The chat window is a separate Godot window and only handled
  Esc/Ctrl shortcuts, and the text field swallowed the letters. Now the same handler runs
  from the chat window too (when the input field is not focused), and any hotkey change is
  reported to the core (`avatar_view` → `note_avatar_view`) so the settings file and the
  new tab never drift apart. The settings file also had `light_scale` stuck at its 0.25
  minimum, so the avatar was at its darkest; the default 0.49 is restored.
- **Rim light (“a lamp behind her”).** Two things made the silhouette glow blue and
  artificial: a constant cold fresnel emission in the skin shader
  (`pale_color * fres * 0.6`) on top of a cold blue back light `(0.75, 0.85, 1.0)`. Now:
  - the shader's own rim is warm and subtle (colour `(1.0, 0.93, 0.85)`, strength
    0.12 skin / 0.10 hair) — it imitates subsurface scattering instead of glowing;
  - the back light is warm-white `(1, 0.96, 0.9)`, energy 0.34 instead of 0.9, and moved
    45° from “directly behind” to behind-side (`rotation.y = 2.45`), so it models the
    cheek and hair instead of drawing a halo;
  - **AgX tone mapping** replaces Linear (`tonemap_mode = 4`), giving softer highlights.
- **White highlights in the hair.** Hair and eyelashes have no normal/specular maps of
  their own, and the shader was given the plain **white** texture as a normal map — `(1,1,1)`
  is not a neutral normal (`(0.5,0.5,1)` is), so the card normals were tilted and flashed
  white under the back light. Added neutral-normal and black-specular fallbacks, and made
  the hair shader matte (`ROUGHNESS 0.58–0.9`, `SPECULAR 0.25` instead of 0.42).
- **Texture pipeline:** normal and specular maps are now sampled as linear data (removed
  the wrong `source_color` hint); albedo, normal and specular textures get mipmaps
  (`_mipmapped`) — the TGA import has none, which made skin and hair shimmer at 2× render
  scale.
- **From 1.12.123: silence no longer hangs.** If speech recognition returns an empty
  result (VAD found no speech — e.g. the microphone was muted in Windows, the live case of
  18.12.2026), the voice turn now logs `Речь не распознана…` and says «Не расслышала —
  повтори, пожалуйста.» instead of ending silently while the window blinks.
- **Tests:** 3943 passed (skipped 12), including `tests/test_avatar_settings.py`
  (avatar config limits, `avatar_view` handling, settings round-trip, UI tab, and render
  contracts for the rim light, hair material, mipmaps and linear normal/spec).

### Installation

1. Download `KaraSetup-1.12.124.exe`.
2. Run it: it installs to `%LOCALAPPDATA%\Programs\Kara`, no administrator rights needed.
3. On first launch, enter your **ZvenoAI API key** (get one at https://zveno.ai) — model
   answers go through this gateway; the key is entered once and stored encrypted.
4. **Local voice** (optional, ~10 GB): tick "Install local voice" in the setup wizard.

### Checksums

- `KaraSetup-1.12.124.exe` — SHA256 `6D4FF4D620DE612962470A70AAA1D2E36DD76CAA0FC5E38BC9F3B761ED6D2AAA`
