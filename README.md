<img width="1280" height="520" alt="eq_player_banner_final" src="https://github.com/user-attachments/assets/0d7a20ba-e115-4c66-a9ba-7edc85ef2cf0" />


# 🎧 EQ Player — Desktop FLAC & Lossless Audio Player with 31-Band Studio EQ

A fast, lightweight **Windows desktop music player and real-time audio equalizer** built in Python for lossless **FLAC, WAV, OGG, MP3, M4A, and AAC** playback. Designed as a clean **Poweramp-inspired desktop alternative** featuring a switchable 10/31-band studio EQ, built-in presets, synced `.lrc` lyrics, ambient cover glow, and live output device switching.

> 🚀 **Tag along & stay tuned!** We're releasing builds milestone by milestone from the early foundation upward—**star** or **watch** this repo to follow along, because some seriously exciting upgrades and features are already built and rolling out soon!

---

## 🎯 Project Goal

The goal of **EQ Player** is to bring a responsive, dedicated **Poweramp-inspired desktop music & equalizer experience** to Windows—focused on clean lossless audio playback and real-time DSP sound shaping without heavy bloat.

This is an independent, **solo-created open-source project** built end-to-end by one creator ([@Pokemonarmy360](https://github.com/Pokemonarmy360)).

---

## ✨ Key Features (v3)

- **🎵 Multi-Format & M4A/AAC Playback:** Plays **FLAC, MP3, WAV, OGG, M4A, and AAC** files in 32-bit float (`soundfile` + `miniaudio` fallback + `sounddevice`, 4096-frame block buffering).
- **🎛️ Switchable 10-Band & 31-Band Studio Equalizer:** Toggle seamlessly between **10-band Normal (`Q = 1.4`)** and **31-band Studio (`20 Hz – 20 kHz`, `Q = 4.3`)** with click-to-type exact dB input.
- **💾 Presets & Persistent Settings:** Built-in **Bass boost**, **Treble boost**, and **Vocal** presets, custom **Save / Delete** presets, and auto-saved settings (`%APPDATA%\EQPlayer\settings.json`).
- **🎤 Synced Timed Lyrics Panel:** Reads `.lrc` sidecar files or embedded lyrics tags (`USLT` / `syncedlyrics` / `©lyr`) with a collapsible 3-line synced viewer (`♫`).
- **🎨 Ambient Cover Glow & Blurred Backdrop:** Extracts dominant album colors for a soft radial glow behind the cover and a darkened blurred window background.
- **⏱️ Scrubbable Seek Bar & Clickable Queue:** Jump anywhere in a track with live timecodes, click any track in the scrollable queue, and switch **Output Devices** live without losing playback position.

---

## 📁 Repository Structure

- [`V1/playerV1.py`](V1/playerV1.py) — Base 10-band FLAC player (`v1`)
- [`V2/playerV2.py`](V2/playerV2.py) — 20-band multi-format player with queue, artwork & device selector (`v2`)
- [`V3/playerV3.py`](V3/playerV3.py) — 10/31-band studio EQ, presets, M4A/AAC, seek bar, synced lyrics & ambient glow (`v3`)

---

## 📦 Versions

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

- <img width="2560" height="1392" alt="Screenshot 2026-12-15 195759" src="https://github.com/user-attachments/assets/198ed51c-12dd-469b-b89b-6eecd5bf6dbd" />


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
