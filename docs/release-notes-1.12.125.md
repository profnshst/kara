## Kara 1.12.125 — a bigger avatar, a white badge and catchlights

> **⚠ Для работы нужен ключ ZvenoAI API — без него ассистент не заговорит.**
> Получить ключ: https://zveno.ai
>
> **⚠ A ZvenoAI API key is required — without it the assistant will not speak.**
> Get a key at https://zveno.ai.

A voice assistant for Windows: local speech recognition (Whisper), a local F5-TTS voice
clone, memory, Word/Excel/browser tools and a desktop avatar.

### What's new

- **Avatar size up to 250%.** The «Аватар» tab's «Размер аватара» (avatar size) slider now
  goes from 80% to 250% of the 600×900 window (previously up to 150%). When the window is
  taller than the screen it is aligned to the top of the screen — the face stays in frame —
  and centred horizontally, both when changing the size live and when restoring the saved
  position at start-up.
- **White badge inside the ring.** The badge on the chest now has a white disc inside the
  ring (as requested: «внутри круга розовую рубашку закрасить белым цветом»), with the
  letter «К» on top; the ring and the letter still follow the state colour. Also fixed a
  visibility bug: in `_attach_led` the ring was shown only when the android skin style was
  on, so with the style off the badge disappeared until the first `settings` message (and
  never appeared in the dev preview without a bridge). The ring is now visible in both
  skin styles, as intended since 1.12.121. The torus is smoother (64 ring segments).
- **Catchlights in the eyes.** Two small, soft billboard highlights at the `LEye`/`REye`
  bones (upper-left, like the key-light reflection). They follow the eye bone origin (not
  its rotation), and fade out while blinking and while the window fades. The first version
  was too bright with a hard edge; the final one is a soft halo.
- **Procedural skin pores — tried and removed.** A two-octave value-noise micro-relief
  (normal tilt, ±2% tone, ±0.05 roughness) was added to the skin shader and softened
  twice. After looking at the rendered frames the owner said it looked unnatural and
  asked to remove it. The shader is back to the 1.12.124 state (only the model's
  normal/specular maps, no procedural noise); a test guards against the noise returning.
- **Tests:** 3956 passed (skipped 12), including new checks for the 250% scale and
  top-alignment, the white badge disc, badge visibility in both styles, the catchlight
  ordering, and the absence of procedural pores.

### Installation

1. Download `KaraSetup-1.12.125.exe`.
2. Run it: it installs to `%LOCALAPPDATA%\Programs\Kara`, no administrator rights needed.
3. On first launch, enter your **ZvenoAI API key** (get one at https://zveno.ai) — model
   answers go through this gateway; the key is entered once and stored encrypted.
4. **Local voice** (optional, ~10 GB): tick "Install local voice" in the setup wizard.

### Checksums

- `KaraSetup-1.12.125.exe` — SHA256 `BCAB0E55FE77249B35637188ADD5D21A051826344E7D19FB7E613D86B9E96C26`
