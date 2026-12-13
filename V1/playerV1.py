import threading
import numpy as np
import sounddevice as sd
import soundfile as sf
import customtkinter as ctk
from tkinter import filedialog
from pedalboard import Pedalboard, Gain, PeakFilter, Limiter

BANDS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
BLOCK = 2048


class Player:
    def __init__(self):
        self.preamp = Gain(gain_db=0.0)
        self.filters = [
            PeakFilter(cutoff_frequency_hz=f, gain_db=0.0, q=1.0) for f in BANDS
        ]
        self.limiter = Limiter(threshold_db=-1.0)
        self.board = Pedalboard([self.preamp, *self.filters, self.limiter])
        self.file = None
        self.stream = None
        self.lock = threading.Lock()
        self.paused = False

    def load(self, path):
        self.stop()
        self.file = sf.SoundFile(path)
        self.stream = sd.OutputStream(
            samplerate=self.file.samplerate,
            channels=self.file.channels,
            dtype="float32",
            blocksize=BLOCK,
            callback=self._callback,
            finished_callback=self._finished,
        )
        self.board.reset()

    def _callback(self, outdata, frames, time, status):
        if self.paused:
            outdata[:] = 0
            return
        data = self.file.read(frames, dtype="float32", always_2d=True)
        if len(data) < frames:
            outdata[: len(data)] = self._process(data) if len(data) else 0
            outdata[len(data):] = 0
            raise sd.CallbackStop
        outdata[:] = self._process(data)

    def _process(self, data):
        with self.lock:
            out = self.board(data.T, self.file.samplerate, reset=False)
        return out.T

    def _finished(self):
        pass

    def play(self):
        if self.stream and not self.stream.active:
            self.paused = False
            self.stream.start()
        else:
            self.paused = False

    def pause(self):
        self.paused = True

    def stop(self):
        if self.stream:
            self.stream.stop()
            self.stream.close()
            self.stream = None
        if self.file:
            self.file.close()
            self.file = None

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


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title("FLAC Player + 10-Band EQ")
        self.geometry("820x460")
        self.player = Player()
        self.sliders = []

        top = ctk.CTkFrame(self)
        top.pack(fill="x", padx=12, pady=12)
        ctk.CTkButton(top, text="Browse FLAC", command=self.browse).pack(side="left")
        self.play_btn = ctk.CTkButton(top, text="Play", width=80, command=self.player.play)
        self.play_btn.pack(side="left", padx=8)
        ctk.CTkButton(top, text="Pause", width=80, command=self.player.pause).pack(side="left")
        ctk.CTkButton(top, text="Reset EQ", width=90, command=self.reset).pack(side="left", padx=8)
        self.label = ctk.CTkLabel(top, text="No file loaded")
        self.label.pack(side="left", padx=12)

        eq = ctk.CTkFrame(self)
        eq.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        self.pre_slider = self._make_slider(eq, "Preamp", -12, 12, self.player.set_preamp)
        for i, f in enumerate(BANDS):
            name = f"{f // 1000}k" if f >= 1000 else str(f)
            s = self._make_slider(eq, name, -12, 12, lambda v, i=i: self.player.set_band(i, v))
            self.sliders.append(s)

    def _make_slider(self, parent, name, lo, hi, cb):
        col = ctk.CTkFrame(parent, fg_color="transparent")
        col.pack(side="left", expand=True, fill="y", padx=4, pady=8)
        val = ctk.CTkLabel(col, text="0 dB")
        val.pack()
        s = ctk.CTkSlider(
            col, from_=hi, to=lo, orientation="vertical", height=260,
            command=lambda v: (cb(float(v)), val.configure(text=f"{v:+.1f} dB")),
        )
        s.set(0)
        s.pack(pady=6)
        ctk.CTkLabel(col, text=name).pack()
        s._val_label = val
        return s

    def browse(self):
        path = filedialog.askopenfilename(
            title="Select a FLAC file", filetypes=[("FLAC audio", "*.flac")]
        )
        if not path:
            return
        self.player.load(path)
        self.label.configure(text=path.split("/")[-1])
        self.player.play()

    def reset(self):
        self.player.reset_eq()
        for s in [self.pre_slider, *self.sliders]:
            s.set(0)
            s._val_label.configure(text="0 dB")


if __name__ == "__main__":
    App().mainloop()
