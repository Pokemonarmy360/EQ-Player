<img width="1280" height="520" alt="eq_player_banner_final" src="https://github.com/user-attachments/assets/0d7a20ba-e115-4c66-a9ba-7edc85ef2cf0" />


# 🎧 EQ Player — Windows Lossless Audio Player & 31-Band Studio Equalizer

A modern, high-resolution **Windows desktop music player and real-time audio equalizer** built with **PySide6 (Qt6)** and a dedicated 32-bit float DSP engine (`audio_engine.py`) for **FLAC, WAV, OGG, Opus, MP3, M4A, AAC, and MP4** playback. Designed as a sleek, liquid-glass **Poweramp-inspired desktop alternative** featuring **WASAPI Exclusive** output, `soxr` HQ streaming resampling, gapless transitions, AutoEQ import, ReplayGain, interactive synced lyrics, and a 48-band pitch-black music visualizer.

> ⚡ **Don't want to mess with Python or `.py` files?**
> Skip all setup and head straight to the **[Releases (V4.6.1)](https://github.com/Pokemonarmy360/EQ-Player/releases/tag/V4.6.1)** page to download the standalone **`EQ Player.exe`** — ready to use right out of the box!

> 🚀 **Tag along & stay tuned!** We're releasing builds milestone by milestone from the early foundation upward—**star** or **watch** this repo to follow along, because even bigger upgrades are already in the works!

---

## 🎯 Project Goal

The goal of **EQ Player** is to bring a responsive, dedicated **Poweramp-inspired desktop music & equalizer experience** to Windows—focused on clean lossless audio playback, DAC/IEM-friendly DSP shaping, and modern visual polish without heavy bloat.

This is an independent, **solo-created open-source project** built end-to-end by one creator ([@Pokemonarmy360](https://github.com/Pokemonarmy360)).

---

## ✨ Key Features (v4.6.1)

- **🪟 Liquid-Glass PySide6 UI & Full-Screen Mode (`F11`):** Rebuilt from the ground up in Qt6 (`GlassPanel`, custom `GlassToggleSwitch` pills, `RotaryDial` knobs, smooth `CoverGlow` radial ambient crossfades, **borderless `<kbd>F11</kbd>` full-screen**, and cascading `Esc` / click-outside drawer dismissal).
- **🔊 Dedicated Audio Engine & WASAPI Exclusive (`audio_engine.py`):** Thread-safe 32-bit float processing with **WASAPI Exclusive** support (automatic WASAPI Shared fallback), **`soxr` HQ streaming resampling**, continuous FIFO output buffering, **gapless track transitions**, and a live **Signal Path Pill** (`amber` / `teal`).
- **🎛️ Swipeable 10/31-Band Studio EQ + Tone, Tempo & Safety FX:**
  - **Page 1 (Equalizer):** Toggle seamlessly between **10-band Normal** and **31-band Pro (`20 Hz – 20 kHz`)** with **13 built-in presets**, smooth curve carryover across band modes, inline numeric dB editing, and one-click **AutoEQ (`GraphicEQ:` `.txt`)** import.
  - **Page 2 (`Tone, Tempo & Limiter`):** `Bass` & `Treble` shelf filters, `Stereo Expand`, `Balance`, WSOLA `Tempo` (`0.5x – 2.0x`), and an **IEM Safe Hard Limiter** (`-18.0` to `-0.1 dB`).
- **🎧 ReplayGain & Reactive Visualizer:** `ReplayGain` (`Off` / `Track` / `Album`) with peak protection across FLAC/OGG/MP3/MP4, plus an optional pitch-black **48-band FFT spectrum visualizer** with waveform curve & peak caps.
- **🎤 Wrapped Synced Lyrics (`LyricsBlossomCard`):** Reads `.lrc` sidecar files and embedded lyrics with multi-line wrapping (zero top/bottom clipping), progressive word highlight, blurred inactive lines, and **click-to-seek** timestamps.
- **⌨️ Queue Search, Global Media Keys & Session Restore:** Expanded format support (`.flac`, `.mp3`, `.wav`, `.ogg`, `.m4a`, `.aac`, `.mp4`, `.opus`), `Ctrl+F` instant queue filter, infinite Shuffle wrap-around + 3-state Loop (including Folder Loop), perceptual master volume (`VolumePill`), global Windows media keys (`Play/Pause`, `Next`, `Prev`, `Stop`), and persistent debounced window/playback session restore.

---

## 📁 Repository Structure

- [`V1/playerV1.py`](V1/playerV1.py) — Base 10-band FLAC player (`v1`)
- [`V2/playerV2.py`](V2/playerV2.py) — 20-band multi-format player with queue, artwork & device selector (`v2`)
- [`V3/playerV3.py`](V3/playerV3.py) — 10/31-band studio EQ, presets, M4A/AAC, seek bar, synced lyrics & ambient glow (`v3`)

<details>
<summary><b>📦 <code>V4.6.1/</code></b> — PySide6 liquid-glass rewrite, modular audio engine, WASAPI Exclusive, AutoEQ, ReplayGain &amp; visualizer (<code>v4.6.1</code>)</summary>

<br />

| File | Description |
| :--- | :--- |
| [`V4.6.1/playerV4.6.1.py`](V4.6.1/playerV4.6.1.py) | Full PySide6 liquid-glass UI, AutoEQ import, ReplayGain, visualizer, synced lyrics, media keys &amp; session restore |
| [`V4.6.1/audio_engine.py`](V4.6.1/audio_engine.py) | Modular 32-bit float audio engine, WASAPI Exclusive, `soxr` HQ resampler, DSP FX &amp; gapless transition module |
| [`V4.6.1/version_info.txt`](V4.6.1/version_info.txt) | Windows executable metadata for PyInstaller `.exe` builds |

</details>

---

## 📦 Versions

### **v4.6.1 (`V4.6.1/`) — PySide6 Liquid-Glass Rewrite, Dedicated Audio Engine, WASAPI Exclusive, AutoEQ & Visualizer**

> 📝 **Note on Missing Intermediate Versions (`v4.0` – `v4.6.0`):**
> *Sorry for the big jump from `v3` straight to `v4.6.1`!* During the transition from `customtkinter` to `PySide6`, development moved super fast with heavy back-to-back local rewrites and bug-hunting sessions—unfortunately, those intermediate `v4.x` builds were overwritten locally before getting backed up cleanly. Rather than faking partial snapshots, **`v4.6.1`** picks up cleanly where everything stabilized!

#### ✨ New Features Added
- **Complete PySide6 (Qt6) Liquid-Glass UI Rewrite:** Replaced `customtkinter` with translucent `GlassPanel` overlays, animated `GlassToggleSwitch` pills (`Normal` / `Pro` and toggles), `RotaryDial` knobs with inline value controls, `CoverGlow` radial ambient color crossfading, borderless full-screen (`F11`), and cascading `Esc` + click-outside drawer dismissal.
- **Modular 32-Bit Float Audio Engine (`V4.6.1/audio_engine.py`):** Separated DSP and streaming playback from the GUI with dedicated thread locks (`board_lock`, `src_lock`, `vis_lock`), **WASAPI Exclusive** mode (`sd.WasapiSettings(exclusive=True)`) with automatic WASAPI Shared fallback, **`soxr` HQ streaming resampling**, continuous FIFO output buffering, **gapless playback** (background next-track pre-decoding + rate-matched swap), and a live amber/teal **Signal Path Pill**.
- **Swipeable Page 2 — `Tone, Tempo & Limiter`:** Added dedicated controls for `Bass` (`LowShelfFilter`), `Treble` (`HighShelfFilter`), `Stereo Expand`, `Balance`, WSOLA `Tempo` (`0.5x – 2.0x`), and an adjustable **IEM Safe Hard Limiter** ceiling (`-18.0` to `-0.1 dB`).
- **One-Click AutoEQ Import & 13 Built-In Presets:** Added `DEFAULT_PRESETS` (13 curated curves with `resample_eq` carryover across 10/31-band modes) plus **Import AutoEQ** parsing Equalizer APO `GraphicEQ:` `.txt` profiles into 31 log bands with automatic anti-clipping preamp and inline preset saving.
- **ReplayGain & Pitch-Black Music Visualizer:** Added **ReplayGain** (`Off`, `Track`, `Album`) with peak capping across FLAC/OGG/MP3/MP4, plus an optional reactive **48-band FFT spectrum analyzer** with waveform curve and falling peak caps in Settings.
- **Upgraded Lyrics Card, Media Keys & Quality-of-Life Features:** Added **`.mp4` & `.opus`** playback alongside `.flac`, `.mp3`, `.wav`, `.ogg`, `.m4a`, `.aac`; wrapped multi-line **`LyricsBlossomCard`** with progressive word highlight, blurred inactive lines, and **click-to-seek**; **`Ctrl+F`** instant queue search + track counter; perceptual master volume + fading `VolumePill`; global Windows media keys (`WM_HOTKEY` Play/Pause, Next, Prev, Stop); persistent debounced session restore (last song, position, window geometry); and native Windows taskbar/titlebar icon (`WM_SETICON` & `AppUserModelID`).

#### 🛠️ Bug Fixes & Optimizations
- **Cross-Mode Preset Continuity:** Fixed preset switching so EQ curves interpolate cleanly via `resample_eq` when toggling between **10-band Normal** and **31-band Pro** modes.
- **Zero-Clipping Lyrics Layout:** Replaced fixed-line lyrics truncation with `QTextLayout`-based line wrapping inside `LyricsBlossomCard` so long verses never clip vertically.
- **Smooth Shuffle & Folder Loop Icons:** Fixed Shuffle wrap-around so reaching the end of a queue auto-reshuffles cleanly (avoiding repeating the track that just finished) and added a distinct folder+arrows icon for **Folder Loop**.
- **Callback Stability & No Early Track Cutoffs:** Decoupled real-time audio rendering behind the FIFO buffer and GUI-polled end-of-stream handling to eliminate callback blocking and premature track cutoffs.

#### 🗑️ Removed / Replaced
- **Removed CustomTkinter & Tkinter UI (`v3`):** Fully retired `customtkinter` / `tkinter` widgets in favor of **PySide6 (Qt6)**.
- **Removed Blocking Pop-Up Dialogs (`v3`):** Replaced pop-up input dialogs (`tkinter.simpledialog`) for EQ dB entry and preset naming with smooth in-place `InlineLineEdit` editors.
- **Removed Single-File Script Layout (`v1 – v3`):** Split playback and DSP out of the main GUI script into [`V4.6.1/audio_engine.py`](V4.6.1/audio_engine.py) alongside [`V4.6.1/playerV4.6.1.py`](V4.6.1/playerV4.6.1.py).

#### 📸 Screenshots
> [!TIP]
> Press <kbd>F11</kbd> anytime for **Borderless Full-Screen Mode** — looks especially clean in default **Now Playing** and **Pro EQ + Lyrics** views! *(Click any thumbnail below to open it full-size.)*

<p align="center">
  <img width="32%" alt="Now Playing — Liquid-Glass Player" src="https://github.com/user-attachments/assets/47c5646d-d374-43ec-b36c-550e3755cb5b" />
  <img width="32%" alt="Pro EQ + Synced Lyrics Split View" src="https://github.com/user-attachments/assets/711b6946-c28a-40af-a0e0-215d5a1e483a" />
  <img width="32%" alt="31-Band Studio Equalizer & AutoEQ" src="https://github.com/user-attachments/assets/c6c3b01e-baee-438d-928d-a22aa7c0e153" />
  <br />
  <img width="32%" alt="Library Queue & Ctrl+F Search" src="https://github.com/user-attachments/assets/8be9a86b-3bbc-4f97-96bf-e2c3ceac86b8" />
  <img width="32%" alt="Wrapped Synced Lyrics Card" src="https://github.com/user-attachments/assets/0100f58f-0e21-4bc3-a7d9-dbce72d665a5" />
  <img width="32%" alt="Settings — WASAPI Exclusive, Visualizer & ReplayGain" src="https://github.com/user-attachments/assets/4a80cb0d-5765-408b-a2e1-b26bc45acc9c" />
</p>
<p align="center">
  <sub><b>Top:</b> Now Playing &nbsp;·&nbsp; Pro EQ + Lyrics &nbsp;·&nbsp; 31-Band Studio EQ &nbsp;|&nbsp; <b>Bottom:</b> Queue & Search &nbsp;·&nbsp; Synced Lyrics &nbsp;·&nbsp; Settings</sub>
</p>

#### How to Install / Run v4.6.1
- **Option 1 — Easy Windows `.exe` (Recommended for most users):**
  Download the ready-to-run **`EQ Player.exe`** directly from **[GitHub Releases (`V4.6.1`)](https://github.com/Pokemonarmy360/EQ-Player/releases/tag/V4.6.1)** — no Python installation needed!
- **Option 2 — Run from Python Source:**
  *(Make sure `playerV4.6.1.py`, `audio_engine.py`, and your `icon.ico` are in the same folder.)*
```bash
pip install PySide6 pedalboard sounddevice soundfile numpy mutagen pillow miniaudio soxr
python V4.6.1/playerV4.6.1.py
```

---

### **v3 (`V3/playerV3.py`) — Studio 31-Band EQ, Synced Lyrics, Presets & Ambient UI**

#### ✨ New Features Added
- Added **Dual-Mode Equalizer**: switch between **10-band Normal (`Q = 1.4`)** and **31-band Studio Advanced (`20 Hz – 20 kHz`, `Q = 4.3`)**, plus click-to-type exact dB values on any slider.
- Added **EQ Presets**: built-in `Bass boost`, `Treble boost`, and `Vocal` curves plus **Save as new preset** and **Delete**.
- Added **M4A & AAC playback** via `miniaudio` fallback decoder (`Source` class) alongside `.flac`, `.mp3`, `.wav`, and `.ogg`.
- Added an interactive **Seek Bar** (`on_seek_drag` / `on_seek_release`) with live `0:00` current & total duration labels.
- Added a collapsible **Synced Timed Lyrics Panel** (`♫` button) supporting `.lrc` sidecar files and embedded `USLT` / `syncedlyrics` / `©lyr` tags.
- Added **Ambient Cover Glow & Blurred Album Backdrop** (`Pillow` + `numpy` `dominant_color`).
- Added **Live Output Device Switching** (`switch_device`) keeping your exact song position, plus persistent `settings.json` saving EQ, mode, presets, folder, shuffle, and device.

#### 🛠️ Bug Fixes & Optimizations
- Fixed **Shuffle** rebuild (`rebuild_order`) so toggling shuffle mid-playback keeps the active song at index `0` instead of resetting the queue.
- Added graceful error handling in `play_current()` so corrupted or unsupported files show an inline message instead of crashing.
- Optimized progress/lyrics UI tick to `250 ms` (4 Hz) for minimal CPU usage.

#### 🗑️ Removed / Replaced
- **Removed 20-Band Fixed EQ (`v2`):** Replaced V2's fixed 20-band layout (`Q = 2.0`) with the switchable **10-Band Normal / 31-Band Studio** EQ.
- **Removed Separate `Play` & `Pause` Buttons (`v1` & `v2`):** Merged into a unified **`Play` / `Pause`** toggle button (`toggle_play`).
- **Removed Read-Only Queue Textbox (`v2`):** Replaced V2's non-clickable `CTkTextbox` playlist with an interactive clickable track list (`CTkScrollableFrame`).

#### 📸 Screenshots
<img width="2560" height="1392" alt="Screenshot 2026-12-15 195759" src="https://github.com/user-attachments/assets/198ed51c-12dd-469b-b89b-6eecd5bf6dbd" />


#### How to Install v3
```bash
pip install numpy sounddevice soundfile customtkinter pillow mutagen pedalboard miniaudio
python V3/playerV3.py
```

---

### **v2 (`V2/playerV2.py`) — Multi-Format, 20-Band EQ & Queue Update**
**New Features Added:**
- Expanded the equalizer from 10 bands (`Q = 1.0`) to **20 log-scale bands** (`31 Hz` – `19 kHz`, `Q = 2.0`) plus Preamp.
- Added support for **`.mp3`, `.wav`, and `.ogg`** files alongside `.flac`.
- Added **`mutagen` + `Pillow`** tag reading (Title, Artist, Album) and `140×140` embedded album art display.
- Added multi-file queue (`Add Songs`), recursive folder loading (`Open Folder`), `Clear`, `Prev` / `Next` controls, live playlist view, and `Shuffle` mode.
- Added an **Output Device** selector listing all available audio endpoints and host APIs.
- Redesigned UI (`1100×660`) with dark card layout and `#1DB9C3` accent styling.

**Bug Fixes & Optimizations:**
- Fixed track-end auto-advance by safely dispatching `finished_callback` (`on_end`) back to the GUI main loop via `self.after(0, self.next_track)`.
- Increased audio callback `BLOCK` size from `2048` to `4096` frames to reduce CPU load on older processors.
- Fixed vertical EQ slider direction (`from_=-12, to=12`) and compact dB readout formatting.

#### How to Install v2
```bash
pip install sounddevice soundfile customtkinter pillow mutagen pedalboard
python V2/playerV2.py
```

---

### **v1 (`V1/playerV1.py`) — Base Release**
- Initial standalone release (`FLAC Player + 10-Band EQ`).
- Added `.flac` file loading and real-time audio output streaming (`soundfile` + `sounddevice`).
- Added 10-band peak equalizer (`31 Hz` – `16 kHz`), preamp gain control, and `-1.0 dB` limiter (`pedalboard`).
- Built dark-mode desktop interface with `Browse FLAC`, `Play`, `Pause`, and `Reset EQ` controls (`customtkinter`).

#### How to Install v1
```bash
pip install numpy sounddevice soundfile customtkinter pedalboard
python V1/playerV1.py
```

---

## 👨‍💻 Creator & Tools

- **Solo Creator:** [@Pokemonarmy360](https://github.com/Pokemonarmy360) — Concept, design, testing, and development.
- **AI Tools Used:**
  - **Google Antigravity** ([Google on GitHub](https://github.com/google)) — Main Coding Agent
  - **Anthropic Claude Code** ([Claude Code on GitHub](https://github.com/anthropics/claude-code)) — Project Management & Organization *(Free tier)*
  - **Google Gemini** ([Google Gemini on GitHub](https://github.com/google-gemini)) — Creative AI

---

## 💖 Support / Contact

Want to help out, test builds, share feedback, or support this project? Connect directly:

[![GitHub](https://img.shields.io/badge/GitHub-Pokemonarmy360-181717?style=for-the-badge&logo=github)](https://github.com/Pokemonarmy360)
[![Instagram](https://img.shields.io/badge/Instagram-Pokemonarmy360-E4405F?style=for-the-badge&logo=instagram&logoColor=white)](https://www.instagram.com/pokemonarmy360/)
[![Discord](https://img.shields.io/badge/Discord-Pokemonarmy360%20Server-5865F2?style=for-the-badge&logo=discord&logoColor=white)](https://discord.gg/gxNmbHDCXB)

- 🐙 **GitHub:** [@Pokemonarmy360](https://github.com/Pokemonarmy360)
- 📸 **Instagram:** [Pokemonarmy360](https://www.instagram.com/pokemonarmy360/)
- 💬 **Discord Server:** [Pokemonarmy360](https://discord.gg/gxNmbHDCXB)
