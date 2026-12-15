import io
import os
import re
import json
import random
import threading
import numpy as np
import sounddevice as sd
import soundfile as sf
import customtkinter as ctk
from tkinter import filedialog, simpledialog
from PIL import Image, ImageFilter, ImageEnhance
from mutagen import File as MutagenFile
from pedalboard import Pedalboard, Gain, PeakFilter

try:
    import miniaudio          # used for M4A / AAC decoding
except Exception:
    miniaudio = None

APP = "EQPlayer"
ACCENT = "#1DB9C3"
BLOCK = 4096              # larger block = lighter on old CPUs
EXTS = (".flac", ".mp3", ".wav", ".ogg", ".m4a", ".aac")
Q_NORMAL, Q_ADV = 1.4, 4.3

# Normal = 10 bands, Advanced = standard 31-band studio layout
BANDS_NORMAL = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
BANDS_ADV = [20, 25, 31, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500,
             630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300,
             8000, 10000, 12500, 16000, 20000]


# ---------------------------------------------------------------- settings
def data_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    p = os.path.join(base, APP)
    os.makedirs(p, exist_ok=True)
    return p

SETTINGS_FILE = os.path.join(data_dir(), "settings.json")

DEFAULT_PRESETS = {
    "Bass boost":   {"pre": -2.0, "n": [4, 3.5, 2.5, 1, 0, 0, 0, 0, 0, 0]},
    "Treble boost": {"pre": -2.0, "n": [0, 0, 0, 0, 0, 0.5, 1.5, 3, 3.5, 3.5]},
    "Vocal":        {"pre": -1.0, "n": [-2, -1.5, -0.5, 0.5, 2, 3, 3, 1.5, 0, -1]},
}

def load_settings():
    base = {"mode": "normal", "pre": 0.0, "normal": [0.0] * 10, "adv": [0.0] * 31,
            "presets": {}, "device": "System default", "folder": "", "shuffle": False}
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            base.update(json.load(f))
    except Exception:
        pass
    return base

def save_settings(s):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
    except Exception:
        pass


# -------------------------------------------------------------- tags/lyrics
LRC = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")

def parse_lrc(text):
    """Return a sorted list of (seconds, line) from LRC-style text, or []."""
    out = []
    for raw in text.splitlines():
        stamps = LRC.findall(raw)
        line = LRC.sub("", raw).strip()
        for m, s in stamps:
            out.append((int(m) * 60 + float(s), line))
    out.sort(key=lambda x: x[0])
    return out

def read_tags(path):
    title, artist, album, art, lyrics = os.path.basename(path), "", "", None, ""
    try:
        m = MutagenFile(path)
        if m is not None:
            tags = m.tags or {}
            def first(*keys):
                for k in keys:
                    for tk in tags.keys():
                        if str(tk).upper().startswith(k.upper()):
                            v = tags[tk]
                            if isinstance(v, list):
                                v = v[0] if v else ""
                            if hasattr(v, "text"):
                                v = v.text[0] if v.text else ""
                            return str(v)
                return ""
            title = first("title", "TIT2", "\xa9nam") or title
            artist = first("artist", "TPE1", "\xa9ART")
            album = first("album", "TALB", "\xa9alb")
            lyrics = first("syncedlyrics", "lyrics", "unsyncedlyrics", "USLT", "\xa9lyr")
            if hasattr(m, "pictures") and m.pictures:
                art = m.pictures[0].data
            else:
                for k in tags.keys():
                    if str(k).startswith("APIC"):
                        art = tags[k].data
                        break
                if art is None and "covr" in tags:
                    art = bytes(tags["covr"][0])
    except Exception:
        pass
    # a .lrc file next to the song wins over the tag
    lrc_path = os.path.splitext(path)[0] + ".lrc"
    if os.path.exists(lrc_path):
        try:
            with open(lrc_path, "r", encoding="utf-8", errors="ignore") as f:
                lyrics = f.read()
        except Exception:
            pass
    return title, artist, album, art, parse_lrc(lyrics)


# ------------------------------------------------------------------ player
class Source:
    """Reads float32 audio blocks from any supported file."""
    def __init__(self, path):
        self.path = path
        self.sf = None
        self.data = None
        self.pos = 0
        try:
            self.sf = sf.SoundFile(path)
            self.rate, self.channels = self.sf.samplerate, self.sf.channels
            self.frames = self.sf.frames
        except Exception:
            if miniaudio is None:
                raise
            d = miniaudio.decode_file(path, output_format=miniaudio.SampleFormat.FLOAT32)
            self.data = np.array(d.samples, dtype="float32").reshape(-1, d.nchannels)
            self.rate, self.channels = d.sample_rate, d.nchannels
            self.frames = len(self.data)

    def read(self, n):
        if self.sf is not None:
            return self.sf.read(n, dtype="float32", always_2d=True)
        chunk = self.data[self.pos:self.pos + n]
        self.pos += len(chunk)
        return chunk

    def tell(self):
        return self.sf.tell() if self.sf is not None else self.pos

    def seek(self, frame):
        frame = max(0, min(int(frame), self.frames - 1))
        if self.sf is not None:
            self.sf.seek(frame)
        else:
            self.pos = frame

    def close(self):
        if self.sf is not None:
            self.sf.close()


class Player:
    def __init__(self, on_end):
        self.preamp = Gain(gain_db=0.0)
        self.filters = []
        self.board = Pedalboard([self.preamp])
        self.src = None
        self.stream = None
        self.device = None
        self.lock = threading.Lock()
        self.paused = True
        self.ended = False
        self.on_end = on_end
        self.set_bands(BANDS_NORMAL, Q_NORMAL, [0.0] * 10)

    def set_bands(self, freqs, q, gains):
        with self.lock:
            self.filters = [PeakFilter(cutoff_frequency_hz=f, gain_db=g, q=q)
                            for f, g in zip(freqs, gains)]
            self.board = Pedalboard([self.preamp, *self.filters])

    def load(self, path):
        self.stop()
        self.src = Source(path)
        self.open_stream()

    def open_stream(self):
        if self.stream:
            self.stream.stop(); self.stream.close()
        self.stream = sd.OutputStream(
            samplerate=self.src.rate, channels=self.src.channels, dtype="float32",
            blocksize=BLOCK, device=self.device,
            callback=self._callback, finished_callback=self._finished)
        self.board.reset()

    def switch_device(self, device):
        """Change output device instantly, keeping the song position."""
        self.device = device
        if self.src is None:
            return
        was_paused = self.paused
        self.paused = True
        self.open_stream()
        self.paused = was_paused
        self.stream.start()

    def _callback(self, outdata, frames, time, status):
        if self.paused or self.src is None:
            outdata[:] = 0
            return
        data = self.src.read(frames)
        n = len(data)
        if n < frames:
            outdata[:n] = self._process(data) if n else 0
            outdata[n:] = 0
            self.ended = True
            raise sd.CallbackStop
        outdata[:] = self._process(data)

    def _finished(self):
        if self.ended:
            self.ended = False
            self.on_end()

    def _process(self, data):
        with self.lock:
            out = self.board(data.T, self.src.rate, reset=False)
        return out.T

    def play(self):
        self.paused = False
        if self.stream and not self.stream.active:
            self.stream.start()

    def pause(self):
        self.paused = True

    def is_playing(self):
        return self.src is not None and not self.paused

    def position(self):
        return self.src.tell() / self.src.rate if self.src else 0.0

    def duration(self):
        return self.src.frames / self.src.rate if self.src else 0.0

    def seek(self, seconds):
        if self.src:
            self.src.seek(seconds * self.src.rate)
            self.board.reset()

    def stop(self):
        self.ended = False
        if self.stream:
            self.stream.stop(); self.stream.close(); self.stream = None
        if self.src:
            self.src.close(); self.src = None

    def set_band(self, i, db):
        with self.lock:
            if i < len(self.filters):
                self.filters[i].gain_db = db

    def set_preamp(self, db):
        with self.lock:
            self.preamp.gain_db = db

# ---------------------------------------------------------------- helpers
def fmt(t):
    t = int(max(0, t))
    return f"{t // 60}:{t % 60:02d}"

def output_devices():
    out = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_output_channels"] > 0:
            api = sd.query_hostapis(d["hostapi"])["name"]
            out.append((i, f"{d['name']}  [{api}]"))
    return out

def dominant_color(img):
    small = img.copy().resize((24, 24))
    px = np.array(small).reshape(-1, 3).astype(float)
    # ignore near-black and near-white pixels so the glow has some colour
    keep = px[(px.sum(axis=1) > 120) & (px.sum(axis=1) < 690)]
    c = keep.mean(axis=0) if len(keep) else px.mean(axis=0)
    return tuple(int(v) for v in c)


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title("EQ Player")
        self.geometry("1180x860")
        self.minsize(1000, 760)
        self.configure(fg_color="#0e0f11")

        self.cfg = load_settings()
        self.player = Player(on_end=lambda: self.after(0, self.next_track))
        self.devices = output_devices()
        self.queue, self.order, self.pos = [], [], -1
        self.lyrics, self.lyric_idx = [], -1
        self.show_lyrics = False
        self.seeking = False
        self.sliders, self.labels = [], []
        self._bg_img = None
        self._art_img = None

        # background label holds the blurred album art
        self.bg = ctk.CTkLabel(self, text="")
        self.bg.place(x=0, y=0, relwidth=1, relheight=1)

        self.build_top()
        self.build_list_and_device()
        self.build_eq()

        self.apply_mode(self.cfg["mode"], first=True)
        self.restore_device()
        if self.cfg.get("folder") and os.path.isdir(self.cfg["folder"]):
            self.load_folder(self.cfg["folder"], autoplay=False)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.tick()

    # -------------------------------------------------------------- layout
    def build_top(self):
        self.top = ctk.CTkFrame(self, fg_color="transparent")
        self.top.pack(fill="x", padx=14, pady=(14, 4))
        self.top.grid_columnconfigure(0, weight=1)
        self.top.grid_columnconfigure(1, weight=1)

        self.left = ctk.CTkFrame(self.top, fg_color="transparent")
        self.left.grid(row=0, column=0, columnspan=2, sticky="n")

        self.art = ctk.CTkLabel(self.left, text="", width=260, height=260)
        self.art.pack(pady=(6, 8))
        self.title_lbl = ctk.CTkLabel(self.left, text="No track loaded", font=("Segoe UI", 24, "bold"))
        self.title_lbl.pack()
        self.artist_lbl = ctk.CTkLabel(self.left, text="Open a folder or add songs", font=("Segoe UI", 14), text_color="#b8bdc4")
        self.artist_lbl.pack()
        self.album_lbl = ctk.CTkLabel(self.left, text="", font=("Segoe UI", 13), text_color=ACCENT)
        self.album_lbl.pack()

        ctl = ctk.CTkFrame(self.left, fg_color="transparent")
        ctl.pack(pady=8)
        ctk.CTkButton(ctl, text="|<", width=54, height=44, fg_color="#23262b", command=self.prev_track).pack(side="left", padx=8)
        self.play_btn = ctk.CTkButton(ctl, text="Play", width=90, height=52, fg_color=ACCENT, text_color="black", font=("Segoe UI", 15, "bold"), command=self.toggle_play)
        self.play_btn.pack(side="left", padx=8)
        ctk.CTkButton(ctl, text=">|", width=54, height=44, fg_color="#23262b", command=self.next_track).pack(side="left", padx=8)

        seek = ctk.CTkFrame(self.left, fg_color="transparent")
        seek.pack(pady=2)
        self.t_now = ctk.CTkLabel(seek, text="0:00", width=44)
        self.t_now.pack(side="left")
        self.seek_bar = ctk.CTkSlider(seek, from_=0, to=1, width=420, progress_color=ACCENT, button_color=ACCENT, command=self.on_seek_drag)
        self.seek_bar.set(0)
        self.seek_bar.pack(side="left", padx=6)
        self.seek_bar.bind("<ButtonRelease-1>", self.on_seek_release)
        self.t_total = ctk.CTkLabel(seek, text="0:00", width=44)
        self.t_total.pack(side="left")

        # lyrics panel, hidden until the lyrics button is pressed
        self.lyr_panel = ctk.CTkFrame(self.top, fg_color="#101216", corner_radius=14)
        self.lyr_prev = ctk.CTkLabel(self.lyr_panel, text="", font=("Segoe UI", 15), text_color="#7b818a", wraplength=420)
        self.lyr_cur = ctk.CTkLabel(self.lyr_panel, text="", font=("Segoe UI", 26, "bold"), wraplength=420)
        self.lyr_next = ctk.CTkLabel(self.lyr_panel, text="", font=("Segoe UI", 15), text_color="#7b818a", wraplength=420)
        self.lyr_prev.pack(pady=(40, 12)); self.lyr_cur.pack(pady=12); self.lyr_next.pack(pady=12)

        # lyrics button, only visible when the song has timed lyrics
        self.lyr_btn = ctk.CTkButton(self.top, text="♫", width=40, height=40, fg_color="#23262b", command=self.toggle_lyrics)

    def build_list_and_device(self):
        mid = ctk.CTkFrame(self, fg_color="transparent")
        mid.pack(fill="x", padx=14, pady=4)
        mid.grid_columnconfigure(0, weight=1)

        # clickable, scrollable song list
        self.list_frame = ctk.CTkScrollableFrame(mid, height=130, fg_color="#14161a")
        self.list_frame.grid(row=0, column=0, sticky="ew")
        self.rows = []

        side = ctk.CTkFrame(mid, fg_color="transparent")
        side.grid(row=0, column=1, padx=(10, 0), sticky="n")
        b = ctk.CTkFrame(side, fg_color="transparent")
        b.pack(anchor="w")
        ctk.CTkButton(b, text="Add Songs", width=90, fg_color=ACCENT, text_color="black", command=self.add_songs).pack(side="left")
        ctk.CTkButton(b, text="Open Folder", width=100, fg_color=ACCENT, text_color="black", command=self.open_folder).pack(side="left", padx=6)
        ctk.CTkButton(b, text="Clear", width=60, fg_color="#2a2d33", command=self.clear).pack(side="left")
        self.shuf = ctk.CTkSwitch(side, text="Shuffle", progress_color=ACCENT, command=self.on_shuffle)
        if self.cfg.get("shuffle"):
            self.shuf.select()
        self.shuf.pack(anchor="w", pady=6)
        ctk.CTkLabel(side, text="Output device", text_color="#9aa0a6").pack(anchor="w")
        self.dev_menu = ctk.CTkOptionMenu(side, values=["System default"] + [n for _, n in self.devices],
                                          width=360, fg_color="#22252a", button_color=ACCENT, command=self.pick_device)
        self.dev_menu.pack(anchor="w")

    def build_eq(self):
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(6, 0))
        self.mode_sw = ctk.CTkSwitch(bar, text="Advanced EQ (31 bands)", progress_color=ACCENT, command=self.on_mode_switch)
        self.mode_sw.pack(side="left")
        ctk.CTkButton(bar, text="Reset", width=70, fg_color="#2a2d33", command=self.reset_eq).pack(side="right")
        ctk.CTkButton(bar, text="Delete", width=70, fg_color="#2a2d33", command=self.delete_preset).pack(side="right", padx=6)
        ctk.CTkButton(bar, text="Save as new preset", width=140, fg_color=ACCENT, text_color="black", command=self.save_preset).pack(side="right")
        self.preset_menu = ctk.CTkOptionMenu(bar, values=["Presets"], width=170, fg_color="#22252a", button_color=ACCENT, command=self.load_preset)
        self.preset_menu.pack(side="right", padx=8)

        self.eq = ctk.CTkFrame(self, fg_color="#14161a", corner_radius=14)
        self.eq.pack(fill="both", expand=True, padx=14, pady=8)
        self.refresh_preset_menu()

    # ---------------------------------------------------------- EQ sliders
    def make_slider(self, name, cb, value):
        col = ctk.CTkFrame(self.eq, fg_color="transparent")
        col.pack(side="left", expand=True, fill="y", padx=1, pady=8)

        lbl = ctk.CTkButton(col, text=f"{value:+.1f}", width=44, height=20, fg_color="transparent",
                            hover_color="#23262b", font=("Segoe UI", 10), text_color="#b8bdc4")
        lbl.pack()
        s = ctk.CTkSlider(col, from_=-12, to=12, number_of_steps=240, orientation="vertical",
                          height=240, width=16, progress_color=ACCENT, button_color=ACCENT)
        s.set(value)

        def changed(v):
            v = round(float(v), 1)
            lbl.configure(text=f"{v:+.1f}")
            cb(v)

        def typed():
            raw = simpledialog.askstring("Set value", f"{name}: gain in dB (-12 to 12)", parent=self)
            if raw is None:
                return
            try:
                v = max(-12.0, min(12.0, round(float(raw.replace(",", ".")), 1)))
            except ValueError:
                return
            s.set(v)
            changed(v)

        s.configure(command=changed)
        lbl.configure(command=typed)
        s.pack(pady=4)
        ctk.CTkLabel(col, text=name, font=("Segoe UI", 9)).pack()
        return s, lbl, changed

    def rebuild_sliders(self):
        for w in self.eq.winfo_children():
            w.destroy()
        self.sliders, self.labels, self.setters = [], [], []
        adv = self.cfg["mode"] == "adv"
        freqs = BANDS_ADV if adv else BANDS_NORMAL
        gains = self.cfg["adv"] if adv else self.cfg["normal"]

        s, l, ch = self.make_slider("Pre", self.on_pre, self.cfg["pre"])
        self.pre_s, self.pre_l, self.pre_set = s, l, ch
        for i, f in enumerate(freqs):
            name = f"{f / 1000:g}k" if f >= 1000 else str(f)
            s, l, ch = self.make_slider(name, lambda v, i=i: self.on_band(i, v), gains[i])
            self.sliders.append(s); self.labels.append(l); self.setters.append(ch)

    def apply_mode(self, mode, first=False):
        self.cfg["mode"] = mode
        adv = mode == "adv"
        if adv:
            self.mode_sw.select()
        else:
            self.mode_sw.deselect()
        freqs = BANDS_ADV if adv else BANDS_NORMAL
        gains = self.cfg["adv"] if adv else self.cfg["normal"]
        self.player.set_bands(freqs, Q_ADV if adv else Q_NORMAL, gains)
        self.player.set_preamp(self.cfg["pre"])
        self.rebuild_sliders()

    def on_mode_switch(self):
        self.apply_mode("adv" if self.mode_sw.get() else "normal")
        save_settings(self.cfg)

    def on_pre(self, v):
        self.cfg["pre"] = v
        self.player.set_preamp(v)
        save_settings(self.cfg)

    def on_band(self, i, v):
        key = "adv" if self.cfg["mode"] == "adv" else "normal"
        self.cfg[key][i] = v
        self.player.set_band(i, v)
        save_settings(self.cfg)

    def reset_eq(self):
        self.cfg["pre"] = 0.0
        self.cfg["normal"] = [0.0] * 10
        self.cfg["adv"] = [0.0] * 31
        self.apply_mode(self.cfg["mode"])
        save_settings(self.cfg)

    # ------------------------------------------------------------ presets
    def all_presets(self):
        p = dict(DEFAULT_PRESETS)
        p.update(self.cfg.get("presets", {}))
        return p

    def refresh_preset_menu(self):
        names = list(self.all_presets().keys())
        self.preset_menu.configure(values=names or ["Presets"])
        self.preset_menu.set("Presets")

    def save_preset(self):
        name = simpledialog.askstring("New preset", "Preset name:", parent=self)
        if not name:
            return
        adv = self.cfg["mode"] == "adv"
        self.cfg.setdefault("presets", {})[name] = {
            "pre": self.cfg["pre"],
            "adv" if adv else "n": list(self.cfg["adv"] if adv else self.cfg["normal"]),
        }
        save_settings(self.cfg)
        self.refresh_preset_menu()
        self.preset_menu.set(name)

    def load_preset(self, name):
        p = self.all_presets().get(name)
        if not p:
            return
        self.cfg["pre"] = p.get("pre", 0.0)
        if "n" in p:
            self.cfg["normal"] = list(p["n"])
            self.apply_mode("normal")
            self.mode_sw.deselect()
        elif "adv" in p:
            self.cfg["adv"] = list(p["adv"])
            self.apply_mode("adv")
            self.mode_sw.select()
        save_settings(self.cfg)

    def delete_preset(self):
        name = self.preset_menu.get()
        if name in self.cfg.get("presets", {}):
            del self.cfg["presets"][name]
            save_settings(self.cfg)
            self.refresh_preset_menu()

    # ---------------------------------------------------------- song list
    def add_songs(self):
        paths = filedialog.askopenfilenames(
            title="Select songs (Ctrl or Shift for many)",
            filetypes=[("Audio", "*.flac *.mp3 *.wav *.ogg *.m4a *.aac"), ("All files", "*.*")])
        if paths:
            self.set_queue(list(paths))

    def open_folder(self):
        folder = filedialog.askdirectory(title="Select a music folder")
        if folder:
            self.cfg["folder"] = folder
            save_settings(self.cfg)
            self.load_folder(folder, autoplay=True)

    def load_folder(self, folder, autoplay=True):
        found = []
        for root, _, files in os.walk(folder):
            for f in files:
                if f.lower().endswith(EXTS):
                    found.append(os.path.join(root, f))
        if found:
            self.set_queue(found, autoplay=autoplay)

    def set_queue(self, paths, autoplay=True):
        self.queue = sorted(paths, key=lambda p: os.path.basename(p).lower())
        self.pos = -1
        self.rebuild_order()
        self.draw_list()
        if autoplay:
            self.next_track()

    def rebuild_order(self):
        cur = self.order[self.pos] if 0 <= self.pos < len(self.order) else None
        self.order = list(range(len(self.queue)))
        if self.shuf.get():
            random.shuffle(self.order)
        if cur is not None and cur in self.order:
            self.order.remove(cur)
            self.order.insert(0, cur)
            self.pos = 0
        else:
            self.pos = -1

    def on_shuffle(self):
        self.cfg["shuffle"] = bool(self.shuf.get())
        save_settings(self.cfg)
        self.rebuild_order()
        self.highlight()

    def draw_list(self):
        for w in self.list_frame.winfo_children():
            w.destroy()
        self.rows = []
        for idx, path in enumerate(self.queue):
            b = ctk.CTkButton(self.list_frame, text=os.path.basename(path), anchor="w", height=26,
                              fg_color="transparent", hover_color="#23262b", text_color="#d4d8de",
                              command=lambda i=idx: self.play_index(i))
            b.pack(fill="x")
            self.rows.append(b)
        self.highlight()

    def highlight(self):
        cur = self.order[self.pos] if 0 <= self.pos < len(self.order) else -1
        for i, b in enumerate(self.rows):
            b.configure(fg_color="#1b3a3d" if i == cur else "transparent",
                        text_color=ACCENT if i == cur else "#d4d8de")

    def clear(self):
        self.player.stop()
        self.queue, self.order, self.pos = [], [], -1
        self.draw_list()
        self.title_lbl.configure(text="No track loaded")
        self.play_btn.configure(text="Play")

    # ----------------------------------------------------------- playback
    def play_index(self, idx):
        if idx in self.order:
            self.pos = self.order.index(idx)
            self.play_current()

    def next_track(self):
        if self.order:
            self.pos = (self.pos + 1) % len(self.order)
            self.play_current()

    def prev_track(self):
        if self.order:
            self.pos = (self.pos - 1) % len(self.order)
            self.play_current()

    def toggle_play(self):
        if self.player.src is None:
            if self.order:
                self.pos = max(self.pos, 0)
                self.play_current()
            return
        if self.player.is_playing():
            self.player.pause()
        else:
            self.player.play()
        self.play_btn.configure(text="Pause" if self.player.is_playing() else "Play")

    def play_current(self):
        path = self.queue[self.order[self.pos]]
        try:
            self.player.load(path)
        except Exception as e:
            self.title_lbl.configure(text="Cannot play this file")
            self.artist_lbl.configure(text=str(e)[:80])
            return
        title, artist, album, art, lyrics = read_tags(path)
        self.title_lbl.configure(text=title[:40])
        self.artist_lbl.configure(text=artist or "Unknown artist")
        self.album_lbl.configure(text=album)
        self.set_art(art)
        self.lyrics, self.lyric_idx = lyrics, -1
        if lyrics:
            self.lyr_btn.place(relx=1.0, x=-6, y=6, anchor="ne")
        else:
            self.lyr_btn.place_forget()
            if self.show_lyrics:
                self.toggle_lyrics()
        self.highlight()
        self.player.play()
        self.play_btn.configure(text="Pause")
        self.t_total.configure(text=fmt(self.player.duration()))

    def pick_device(self, choice):
        dev = None
        for i, n in self.devices:
            if n == choice:
                dev = i
        self.cfg["device"] = choice
        save_settings(self.cfg)
        try:
            self.player.switch_device(dev)
        except Exception:
            self.player.device = dev

    def restore_device(self):
        name = self.cfg.get("device", "System default")
        names = ["System default"] + [n for _, n in self.devices]
        if name in names:
            self.dev_menu.set(name)
            for i, n in self.devices:
                if n == name:
                    self.player.device = i

    # ------------------------------------------------- art, glow, background
    def set_art(self, art):
        if not art:
            self.art.configure(image=None, text="No art")
            self.bg.configure(image=None)
            return
        img = Image.open(io.BytesIO(art)).convert("RGB")
        r, g, b = dominant_color(img)

        # glow: a soft coloured square behind the cover, built once per track
        size, pad = 260, 50
        glow = Image.new("RGB", (size + pad * 2, size + pad * 2), (14, 15, 17))
        glow.paste(Image.new("RGB", (size, size), (r, g, b)), (pad, pad))
        glow = glow.filter(ImageFilter.GaussianBlur(34))
        glow.paste(img.resize((size, size)), (pad, pad))
        self._art_img = ctk.CTkImage(light_image=glow, dark_image=glow, size=(size + pad * 2, size + pad * 2))
        self.art.configure(image=self._art_img, text="", width=size + pad * 2, height=size + pad * 2)

        # background: small image, blurred, darkened, stretched to the window
        bgi = img.resize((160, 160)).filter(ImageFilter.GaussianBlur(14))
        bgi = ImageEnhance.Brightness(bgi).enhance(0.28)
        w, h = max(self.winfo_width(), 1180), max(self.winfo_height(), 860)
        bgi = bgi.resize((w, h))
        self._bg_img = ctk.CTkImage(light_image=bgi, dark_image=bgi, size=(w, h))
        self.bg.configure(image=self._bg_img)

    # ------------------------------------------------------------- lyrics
    def toggle_lyrics(self):
        self.show_lyrics = not self.show_lyrics
        if self.show_lyrics and self.lyrics:
            self.left.grid_configure(column=0, columnspan=1)
            self.lyr_panel.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        else:
            self.show_lyrics = False
            self.lyr_panel.grid_forget()
            self.left.grid_configure(column=0, columnspan=2)

    def update_lyrics(self, t):
        if not self.lyrics or not self.show_lyrics:
            return
        idx = -1
        for i, (ts, _) in enumerate(self.lyrics):
            if ts <= t:
                idx = i
            else:
                break
        if idx != self.lyric_idx:
            self.lyric_idx = idx
            get = lambda k: self.lyrics[k][1] if 0 <= k < len(self.lyrics) else ""
            self.lyr_prev.configure(text=get(idx - 1))
            self.lyr_cur.configure(text=get(idx), text_color=ACCENT)
            self.lyr_next.configure(text=get(idx + 1))

    # ----------------------------------------------------------- seek bar
    def on_seek_drag(self, v):
        self.seeking = True
        self.t_now.configure(text=fmt(float(v) * self.player.duration()))

    def on_seek_release(self, _e):
        if self.player.src:
            self.player.seek(self.seek_bar.get() * self.player.duration())
        self.seeking = False

    def tick(self):
        if self.player.src and not self.seeking:
            d = self.player.duration() or 1
            p = self.player.position()
            self.seek_bar.set(min(1, p / d))
            self.t_now.configure(text=fmt(p))
            self.update_lyrics(p)
        self.after(250, self.tick)   # 4 updates a second keeps CPU use tiny

    def on_close(self):
        save_settings(self.cfg)
        self.player.stop()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
