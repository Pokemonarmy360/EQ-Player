import io
import os
import random
import threading
import sounddevice as sd
import soundfile as sf
import customtkinter as ctk
from tkinter import filedialog
from PIL import Image
from mutagen import File as MutagenFile
from pedalboard import Pedalboard, Gain, PeakFilter

# 20 bands, two per octave on a log scale
BANDS = [31, 44, 62, 88, 125, 177, 250, 354, 500, 707,
         1000, 1414, 2000, 2828, 4000, 5657, 8000, 11314, 16000, 19000]
Q = 2.0
BLOCK = 4096          # bigger block = lighter on old CPUs
ACCENT = "#1DB9C3"
EXTS = (".flac", ".mp3", ".wav", ".ogg")


def read_tags(path):
    title, artist, album, art = os.path.basename(path), "", "", None
    try:
        m = MutagenFile(path)
        if m is not None:
            tags = m.tags or {}
            def first(*keys):
                for k in keys:
                    if k in tags:
                        v = tags[k]
                        return str(v[0] if isinstance(v, list) else v)
                return ""
            title = first("title", "TIT2") or title
            artist = first("artist", "TPE1")
            album = first("album", "TALB")
            if hasattr(m, "pictures") and m.pictures:
                art = m.pictures[0].data
            else:
                for k in tags.keys():
                    if str(k).startswith("APIC"):
                        art = tags[k].data
                        break
    except Exception:
        pass
    return title, artist, album, art


class Player:
    def __init__(self, on_end):
        self.preamp = Gain(gain_db=0.0)
        self.filters = [PeakFilter(cutoff_frequency_hz=f, gain_db=0.0, q=Q) for f in BANDS]
        self.board = Pedalboard([self.preamp, *self.filters])
        self.file = None
        self.stream = None
        self.device = None
        self.lock = threading.Lock()
        self.paused = False
        self.on_end = on_end   # called when a track finishes by itself

    def load(self, path):
        self.stop()
        self.file = sf.SoundFile(path)
        self.stream = sd.OutputStream(
            samplerate=self.file.samplerate, channels=self.file.channels,
            dtype="float32", blocksize=BLOCK, device=self.device,
            callback=self._callback, finished_callback=self._finished,
        )
        self.board.reset()

    def _callback(self, outdata, frames, time, status):
        if self.paused:
            outdata[:] = 0
            return
        data = self.file.read(frames, dtype="float32", always_2d=True)
        n = len(data)
        if n < frames:
            outdata[:n] = self._process(data) if n else 0
            outdata[n:] = 0
            self.ended = True
            raise sd.CallbackStop
        outdata[:] = self._process(data)

    def _finished(self):
        if getattr(self, "ended", False):
            self.ended = False
            self.on_end()

    def _process(self, data):
        with self.lock:
            out = self.board(data.T, self.file.samplerate, reset=False)
        return out.T

    def play(self):
        self.paused = False
        if self.stream and not self.stream.active:
            self.stream.start()

    def pause(self):
        self.paused = True

    def stop(self):
        self.ended = False
        if self.stream:
            self.stream.stop(); self.stream.close(); self.stream = None
        if self.file:
            self.file.close(); self.file = None

    def set_band(self, i, db):
        with self.lock:
            self.filters[i].gain_db = db

    def set_preamp(self, db):
        with self.lock:
            self.preamp.gain_db = db

    def reset_eq(self):
        with self.lock:
            for f in self.filters:
                f.gain_db = 0.0
            self.preamp.gain_db = 0.0


def output_devices():
    out = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_output_channels"] > 0:
            api = sd.query_hostapis(d["hostapi"])["name"]
            out.append((i, f"{d['name']}  [{api}]"))
    return out


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title("EQ Player v2")
        self.geometry("1100x660")
        self.configure(fg_color="#0e0f11")
        self.player = Player(on_end=lambda: self.after(0, self.next_track))
        self.sliders = []
        self.devices = output_devices()
        self.queue = []      # list of file paths, alphabetical
        self.order = []      # play order (indexes into queue)
        self.pos = -1        # position inside self.order

        # ---- now playing ----
        head = ctk.CTkFrame(self, fg_color="#16181b", corner_radius=14)
        head.pack(fill="x", padx=14, pady=(14, 8))
        self.art = ctk.CTkLabel(head, text="", width=140, height=140, fg_color="#22252a", corner_radius=10)
        self.art.pack(side="left", padx=12, pady=12)
        info = ctk.CTkFrame(head, fg_color="transparent")
        info.pack(side="left", fill="both", expand=True)
        self.title_lbl = ctk.CTkLabel(info, text="No track loaded", font=("Segoe UI", 24, "bold"), anchor="w")
        self.title_lbl.pack(fill="x", pady=(14, 0))
        self.artist_lbl = ctk.CTkLabel(info, text="Add songs or open a folder", font=("Segoe UI", 14), text_color="#9aa0a6", anchor="w")
        self.artist_lbl.pack(fill="x")
        self.album_lbl = ctk.CTkLabel(info, text="", font=("Segoe UI", 13), text_color=ACCENT, anchor="w")
        self.album_lbl.pack(fill="x")

        row1 = ctk.CTkFrame(info, fg_color="transparent")
        row1.pack(fill="x", pady=(8, 2))
        ctk.CTkButton(row1, text="Add Songs", width=100, fg_color=ACCENT, text_color="black", command=self.add_songs).pack(side="left")
        ctk.CTkButton(row1, text="Open Folder", width=100, fg_color=ACCENT, text_color="black", command=self.open_folder).pack(side="left", padx=6)
        ctk.CTkButton(row1, text="Clear", width=60, fg_color="#2a2d33", command=self.clear).pack(side="left")
        self.shuf = ctk.CTkSwitch(row1, text="Shuffle", progress_color=ACCENT, command=self.rebuild_order)
        self.shuf.pack(side="left", padx=16)

        row2 = ctk.CTkFrame(info, fg_color="transparent")
        row2.pack(fill="x", pady=2)
        ctk.CTkButton(row2, text="Prev", width=60, fg_color="#2a2d33", command=self.prev_track).pack(side="left")
        ctk.CTkButton(row2, text="Play", width=70, fg_color="#2a2d33", command=self.player.play).pack(side="left", padx=6)
        ctk.CTkButton(row2, text="Pause", width=70, fg_color="#2a2d33", command=self.player.pause).pack(side="left")
        ctk.CTkButton(row2, text="Next", width=60, fg_color="#2a2d33", command=self.next_track).pack(side="left", padx=6)
        ctk.CTkButton(row2, text="Reset EQ", width=90, fg_color="#2a2d33", command=self.reset).pack(side="left", padx=6)

        # ---- playlist + device ----
        mid = ctk.CTkFrame(self, fg_color="transparent")
        mid.pack(fill="x", padx=14)
        self.playlist = ctk.CTkTextbox(mid, height=90, fg_color="#16181b", state="disabled")
        self.playlist.pack(side="left", fill="x", expand=True)
        side = ctk.CTkFrame(mid, fg_color="transparent")
        side.pack(side="left", padx=10)
        ctk.CTkLabel(side, text="Output device", text_color="#9aa0a6").pack(anchor="w")
        self.dev_menu = ctk.CTkOptionMenu(
            side, values=["System default"] + [n for _, n in self.devices],
            width=380, fg_color="#22252a", button_color=ACCENT, command=self.pick_device)
        self.dev_menu.pack()

        # ---- equalizer ----
        eq = ctk.CTkFrame(self, fg_color="#16181b", corner_radius=14)
        eq.pack(fill="both", expand=True, padx=14, pady=10)
        self.pre = self._slider(eq, "Pre", self.player.set_preamp)
        for i, f in enumerate(BANDS):
            name = f"{f / 1000:g}k" if f >= 1000 else str(f)
            self.sliders.append(self._slider(eq, name, lambda v, i=i: self.player.set_band(i, v)))

    def _slider(self, parent, name, cb):
        col = ctk.CTkFrame(parent, fg_color="transparent")
        col.pack(side="left", expand=True, fill="y", padx=1, pady=8)
        val = ctk.CTkLabel(col, text="0", font=("Segoe UI", 10), text_color="#9aa0a6")
        val.pack()
        s = ctk.CTkSlider(col, from_=-12, to=12, orientation="vertical", height=260, width=16,
                          progress_color=ACCENT, button_color=ACCENT,
                          command=lambda v: (cb(float(v)), val.configure(text=f"{v:+.0f}")))
        s.set(0)
        s.pack(pady=6)
        ctk.CTkLabel(col, text=name, font=("Segoe UI", 10)).pack()
        s._val = val
        return s

    # ---------- queue handling ----------
    def add_songs(self):
        paths = filedialog.askopenfilenames(
            title="Select songs (Ctrl or Shift for many)",
            filetypes=[("Audio", "*.flac *.mp3 *.wav *.ogg"), ("All files", "*.*")])
        if paths:
            self.set_queue(list(paths))

    def open_folder(self):
        folder = filedialog.askdirectory(title="Select a music folder")
        if not folder:
            return
        found = []
        for root, _, files in os.walk(folder):
            for f in files:
                if f.lower().endswith(EXTS):
                    found.append(os.path.join(root, f))
        if found:
            self.set_queue(found)

    def set_queue(self, paths):
        # default order: alphabetical by file name
        self.queue = sorted(paths, key=lambda p: os.path.basename(p).lower())
        self.rebuild_order()
        self.pos = -1
        self.next_track()

    def rebuild_order(self):
        self.order = list(range(len(self.queue)))
        if self.shuf.get():
            random.shuffle(self.order)
        # keep the current song first if one is playing
        self.pos = -1 if not self.queue else self.pos
        self.show_playlist()

    def show_playlist(self):
        self.playlist.configure(state="normal")
        self.playlist.delete("1.0", "end")
        for n, idx in enumerate(self.order):
            mark = ">> " if n == self.pos else "     "
            self.playlist.insert("end", f"{mark}{os.path.basename(self.queue[idx])}\n")
        self.playlist.configure(state="disabled")

    def clear(self):
        self.player.stop()
        self.queue, self.order, self.pos = [], [], -1
        self.show_playlist()
        self.title_lbl.configure(text="No track loaded")

    def next_track(self):
        if not self.order:
            return
        self.pos = (self.pos + 1) % len(self.order)
        self.play_current()

    def prev_track(self):
        if not self.order:
            return
        self.pos = (self.pos - 1) % len(self.order)
        self.play_current()

    def play_current(self):
        path = self.queue[self.order[self.pos]]
        self.player.load(path)
        title, artist, album, art = read_tags(path)
        self.title_lbl.configure(text=title)
        self.artist_lbl.configure(text=artist or "Unknown artist")
        self.album_lbl.configure(text=album)
        if art:
            img = Image.open(io.BytesIO(art)).convert("RGB")
            self._img = ctk.CTkImage(light_image=img, dark_image=img, size=(140, 140))
            self.art.configure(image=self._img, text="")
        else:
            self.art.configure(image=None, text="No art")
        self.show_playlist()
        self.player.play()

    def pick_device(self, choice):
        self.player.device = None
        for i, n in self.devices:
            if n == choice:
                self.player.device = i
        # takes effect from the next track

    def reset(self):
        self.player.reset_eq()
        for s in [self.pre, *self.sliders]:
            s.set(0)
            s._val.configure(text="0")


if __name__ == "__main__":
    App().mainloop()
