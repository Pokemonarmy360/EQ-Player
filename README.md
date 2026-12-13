# EQ Player

A clean, lightweight desktop **FLAC audio player** with a real-time **10-band equalizer**, preamp, and output limiter.

---

## Project Goal

The goal of **EQ Player** is to bring a responsive, dedicated **Poweramp-inspired desktop music & equalizer experience** to Windows—focused on clean lossless `.flac` playback and real-time audio shaping without heavy bloat.

This is an independent, **solo-created project** built end-to-end by one creator ([@Pokemonarmy360](https://github.com/Pokemonarmy360)).

---

## Current Features (v1)

- **Lossless FLAC Playback:** Reads and streams `.flac` files in 32-bit float (`soundfile` + `sounddevice`) using a 2048-frame block callback.
- **Real-Time 10-Band Equalizer:** Powered by `pedalboard` (`PeakFilter`, `Q = 1.0`) across `31 Hz`, `62 Hz`, `125 Hz`, `250 Hz`, `500 Hz`, `1 kHz`, `2 kHz`, `4 kHz`, `8 kHz`, and `16 kHz` (`-12 dB` to `+12 dB`).
- **Preamp & Built-In Limiter:** Adjustable `-12 dB` to `+12 dB` preamp gain plus a `-1.0 dB` threshold output limiter (`Limiter`) to guard against clipping.
- **Dark-Mode Desktop UI:** Built with `customtkinter` (`Browse FLAC`, `Play`, `Pause`, `Reset EQ`, live dB labels, and current filename display).

---

## Getting Started (v1)

### 1. Install Dependencies
```bash
pip install numpy sounddevice soundfile customtkinter pedalboard
```

### 2. Run the App
```bash
python playerV1.py
```

---

## Versions

### **v1 (`playerV1.py`) — Base Release**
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
