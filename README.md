# EQ Player

A clean, lightweight desktop **audio player** with a real-time **20-band log-scale equalizer**, album art & metadata display, playlist queue, shuffle, and output device selection.

---

## Project Goal

The goal of **EQ Player** is to bring a responsive, dedicated **Poweramp-inspired desktop music & equalizer experience** to Windows—focused on clean lossless & multi-format playback and real-time audio shaping without heavy bloat.

This is an independent, **solo-created project** built end-to-end by one creator ([@Pokemonarmy360](https://github.com/Pokemonarmy360)).

---

## Repository Structure

- [`V1/playerV1.py`](V1/playerV1.py) — Base 10-band FLAC player release (`v1`)
- [`V2/playerV2.py`](V2/playerV2.py) — 20-band multi-format player with queue, artwork & device selector (`v2`)

---

## Current Features (v2)

- **Multi-Format Playback:** Plays `.flac`, `.mp3`, `.wav`, and `.ogg` files in 32-bit float (`soundfile` + `sounddevice`, 4096-frame block size).
- **Real-Time 20-Band Log-Scale Equalizer:** Two bands per octave across `31 Hz` – `19 kHz` (`Q = 2.0`, `±12 dB`) plus `Preamp` (`±12 dB`) powered by `pedalboard`.
- **Metadata & Album Artwork:** Reads track Title, Artist, Album, and embedded cover art via `mutagen` and `Pillow` (`140×140` display).
- **Queue, Folder Scanning & Controls:** `Add Songs` (multi-select), `Open Folder` (recursive alphabetical scan), `Clear`, `Prev` / `Next`, live queue view, `Shuffle` switch, and automatic track advance.
- **Output Device Picker:** Select `System default` or any system audio output device & host API.
- **Modern Dark UI:** Redesigned `1100×660` dark theme (`#0e0f11` / `#16181b`) with teal (`#1DB9C3`) accents.

---

## Getting Started (v2)

### 1. Install Dependencies
```bash
pip install numpy sounddevice soundfile customtkinter pillow mutagen pedalboard
```

### 2. Run the App
```bash
python V2/playerV2.py
```

---

## Versions

### **v2 (`V2/playerV2.py`) — Multi-Format, 20-Band EQ & Queue Update**
**New Features Added:**
- Expanded the equalizer from 10 bands (`Q = 1.0`) to **20 log-scale bands** (`31 Hz` – `19 kHz`, `Q = 2.0`) plus Preamp.
- Added support for **`.mp3`, `.wav`, and `.ogg`** files alongside `.flac`.
- Added **`mutagen` + `Pillow`** tag reading (Title, Artist, Album) and `140×140` embedded album art display.
- Added multi-file queue (`Add Songs`), recursive folder loading (`Open Folder`), `Clear`, `Prev` / `Next` controls, live playlist textbox, and `Shuffle` mode.
- Added an **Output Device** selector listing all available audio endpoints and host APIs.
- Redesigned UI (`1100×660`) with dark card layout and `#1DB9C3` accent styling.

**Bug Fixes & Optimizations:**
- Fixed track-end auto-advance by safely dispatching `finished_callback` (`on_end`) back to the GUI main loop via `self.after(0, self.next_track)`.
- Increased audio callback `BLOCK` size from `2048` to `4096` to reduce CPU load on older processors.
- Fixed vertical EQ slider direction (`from_=-12, to=12`) and compact dB readout formatting.

---

### **v1 (`V1/playerV1.py`) — Base Release**
- Initial standalone release (`FLAC Player + 10-Band EQ`).
- Added `.flac` file loading and real-time audio output streaming (`soundfile` + `sounddevice`).
- Added 10-band peak equalizer (`31 Hz` – `16 kHz`), preamp gain control, and `-1.0 dB` limiter (`pedalboard`).
- Built dark-mode desktop interface with `Browse FLAC`, `Play`, `Pause`, and `Reset EQ` controls (`customtkinter`).

---

## Creator & Tools

- **Solo Creator:** [@Pokemonarmy360](https://github.com/Pokemonarmy360) — Concept, design, testing, and development.
- **AI Tools Used:**
  - **Google Antigravity** ([Google on GitHub](https://github.com/google)) — Main Coding Agent
  - **Anthropic Claude Code** ([Claude Code on GitHub](https://github.com/anthropics/claude-code)) — Project Management & Organization *(Free tier)*
  - **Google Gemini** ([Google Gemini on GitHub](https://github.com/google-gemini)) — Creative AI

---

## Support / Contact

Want to help out, test builds, share feedback, or support this project?
Feel free to reach out directly via GitHub: **[@Pokemonarmy360](https://github.com/Pokemonarmy360)**
