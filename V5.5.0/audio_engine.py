import difflib
import gc
import os
import queue
import re
import threading
import time
from collections import deque

import numpy as np
import sounddevice as sd
import soundfile as sf
from pedalboard import Gain, HighShelfFilter, Limiter, LowShelfFilter, PeakFilter, Pedalboard

from diagnostics import get_logger, sanitize_text
from dvc_win import EndpointVolumeController

try:
    import miniaudio  # M4A / AAC / MP4 decoding (must import before PySide6)
except Exception:
    miniaudio = None

try:
    import soxr       # High-quality streaming resampler (must import before PySide6)
except Exception:
    soxr = None

HAS_SOXR = soxr is not None

PROBE_RATES = (44100, 48000, 88200, 96000, 176400, 192000, 384000)
DTYPE_LADDER = ("float32", "int32", "int16")
USB_DTYPE_LADDER = ("int32", "int16", "float32")
USB_BLOCKSIZE_LADDER = (0, 1024, 2048, 512)
PREBUF_DEFAULT_MS = 250
PREBUF_MIN_MS = 150
PREBUF_MAX_MS = 500
SYSEQ_TARGET_MS = 30  # Rock-solid crackle-free target (~30 ms) for System-Wide EQ Mode
CROSSFADE_MS = 200.0
CHUNK_SEC = 0.012  # ~12 ms DSP/output chunks
VOL_RANGE_DB = 54.0  # Smooth 54 dB logarithmic taper for software volume


def vol_pct_to_gain(pct):
    """Map 0..100% slider to smooth logarithmic dB gain (bypassed cleanly at 100%)."""
    p = max(0.0, min(100.0, float(pct)))
    if p <= 0.001:
        return 0.0
    if p >= 99.999:
        return 1.0
    db = ((p / 100.0) - 1.0) * VOL_RANGE_DB
    return float(10.0 ** (db / 20.0))


def is_usb_dac_name(name):
    s = str(name or "").lower()
    return any(k in s for k in ("usb", "dac", "spark", "cx31993", "sgm8262", "cs43131", "fiio", "moondrop", "khadas", "topping", "hidizs", "dongle"))


def detect_vb_cable():
    """Detect VB-Cable virtual input/output devices without touching physical mics."""
    res = {"installed": False, "capture_idx": None, "capture_name": "", "capture_rate": 48000, "render_idx": None, "render_name": ""}
    try:
        devs = sd.query_devices()
        apis = sd.query_hostapis()
    except Exception:
        return res
    cap_candidates = []
    ren_candidates = []
    for i, d in enumerate(devs):
        nm = str(d.get("name", ""))
        low = nm.lower()
        api_idx = int(d.get("hostapi", 0))
        api_name = apis[api_idx].get("name", "") if 0 <= api_idx < len(apis) else ""
        is_w = "WASAPI" in api_name.upper()
        if "cable output" in low and int(d.get("max_input_channels", 0)) > 0:
            cap_candidates.append((0 if is_w else 1, i, nm, int(round(d.get("default_samplerate", 48000) or 48000))))
        if "cable input" in low and int(d.get("max_output_channels", 0)) > 0:
            ren_candidates.append((0 if is_w else 1, i, nm))
    if cap_candidates:
        cap_candidates.sort(key=lambda x: x[0])
        _, res["capture_idx"], res["capture_name"], res["capture_rate"] = cap_candidates[0]
    if ren_candidates:
        ren_candidates.sort(key=lambda x: x[0])
        _, res["render_idx"], res["render_name"] = ren_candidates[0]
    res["installed"] = (res["capture_idx"] is not None and res["render_idx"] is not None)
    return res

_BIT_RE = re.compile(r"(?<!\d)(8|16|24|32|64)(?!\d)")
_USB_PORT_PREFIX_RE = re.compile(r"(?:(?<=^)|(?<=\())\s*\d+-\s*")
_API_SUFFIX_RE = re.compile(r"\s+\[(?:Windows WASAPI|WASAPI|MME|Windows DirectSound|DirectSound|Windows WDM-KS|WDM-KS)[^\]]*\]$", re.IGNORECASE)


def normalize_device_name(name):
    """Normalize a device name by stripping host API suffix and USB port prefixes like '2- '."""
    if not name:
        return ""
    s = _API_SUFFIX_RE.sub("", str(name).strip())
    s = _USB_PORT_PREFIX_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def output_devices_info():
    """Return enumerated output devices, preferring Windows WASAPI endpoints first."""
    wasapi = []
    legacy = []
    try:
        devs = sd.query_devices()
        apis = sd.query_hostapis()
    except Exception:
        return []
    for i, d in enumerate(devs):
        if int(d.get("max_output_channels", 0)) <= 0:
            continue
        api_idx = int(d.get("hostapi", 0))
        api_name = apis[api_idx].get("name", "") if 0 <= api_idx < len(apis) else ""
        is_wasapi = "WASAPI" in api_name.upper()
        raw_name = str(d.get("name", f"Device {i}")).strip()
        short_api = "WASAPI" if is_wasapi else f"{api_name} \u2014 Legacy"
        entry = {
            "index": int(i),
            "name": raw_name,
            "norm_name": normalize_device_name(raw_name),
            "api": api_name,
            "is_wasapi": is_wasapi,
            "label": f"{raw_name}  [{short_api}]",
            "max_output_channels": int(d.get("max_output_channels", 2)),
            "default_samplerate": float(d.get("default_samplerate", 48000.0)),
            "default_high_output_latency": float(d.get("default_high_output_latency", 0.05) or 0.05),
        }
        if is_wasapi:
            wasapi.append(entry)
        else:
            legacy.append(entry)
    return wasapi + legacy


def output_devices():
    """Return list of (device_index, label) preferring WASAPI endpoints."""
    return [(d["index"], d["label"]) for d in output_devices_info()]


def is_wasapi_device(device_idx):
    if device_idx is None:
        return False
    try:
        info = sd.query_devices(int(device_idx))
        api = sd.query_hostapis(int(info["hostapi"]))["name"]
        return "WASAPI" in api.upper()
    except Exception:
        return False


def has_wasapi_support():
    return any(d["is_wasapi"] for d in output_devices_info())


def device_host_api(device_idx=None):
    try:
        idx = sd.default.device[1] if device_idx is None else device_idx
        if idx is None or int(idx) < 0:
            return ""
        info = sd.query_devices(int(idx))
        return sd.query_hostapis(int(info["hostapi"]))["name"]
    except Exception:
        return ""


def resolve_saved_device(saved_label, devices_info=None):
    """Match a saved device label with USB-port-prefix normalization and fuzzy fallback."""
    if devices_info is None:
        devices_info = output_devices_info()
    if not saved_label or saved_label == "System default":
        return None, "System default", False

    # 1. Exact label match
    for d in devices_info:
        if d["label"] == saved_label:
            return d["index"], d["label"], d["is_wasapi"]

    want_wasapi = "WASAPI" in saved_label.upper()
    norm_target = normalize_device_name(saved_label)
    if not norm_target:
        return None, "System default", False

    # 2. Exact normalized name match (ignoring '2- ' USB port prefix)
    candidates = [d for d in devices_info if d["norm_name"] == norm_target]
    if candidates:
        candidates.sort(key=lambda d: (not d["is_wasapi"] if want_wasapi else d["is_wasapi"]))
        best = candidates[0]
        return best["index"], best["label"], best["is_wasapi"]

    # 3. Fuzzy normalized match
    best_d = None
    best_score = 0.0
    for d in devices_info:
        score = difflib.SequenceMatcher(None, norm_target, d["norm_name"]).ratio()
        if d["is_wasapi"]:
            score += 0.06 if want_wasapi else 0.01
        if score > best_score:
            best_score = score
            best_d = d
    if best_d is not None and best_score >= 0.72:
        return best_d["index"], best_d["label"], best_d["is_wasapi"]

    return None, "System default", False


def _classify_portaudio_error(err):
    msg = sanitize_text(str(err))
    low = msg.lower()
    if any(k in low for k in ("device unavailable", "unplugged", "no such device", "invalid device", "-9996", "-9985")):
        return f"Device unavailable or busy ({msg})"
    if any(k in low for k in ("in use", "busy", "sharing violation", "already", "access denied")):
        return f"Device busy in another app ({msg})"
    if any(k in low for k in ("exclusive", "permission", "denied", "-9984")):
        return f"Exclusive mode disabled or denied in Windows ({msg})"
    if any(k in low for k in ("sample rate", "format", "channels", "-9997", "-9998", "-9994")):
        return f"Unsupported format/sample rate ({msg})"
    return f"PortAudio error ({msg})"


def select_target_rate(src_rate, supported_rates, default_rate, mode="follow", fixed_rate=96000):
    """Choose the best output rate under Follow Track Rate or Fixed Output Rate policy."""
    src_r = int(src_rate or 48000)
    def_r = int(round(default_rate or 48000))
    avail = sorted({int(r) for r in (supported_rates or ()) if int(r) > 0})

    if mode == "fixed":
        target = int(fixed_rate or 96000)
        if not avail or target in avail:
            return target
        return min(avail, key=lambda r: (abs(r - target), r != 96000, r))

    # Follow Track Rate
    if not avail:
        return src_r
    if src_r in avail:
        return src_r

    # Clock-family matching: 44.1k family -> 88.2k / 176.4k / 44.1k; 48k family -> 96k / 192k / 48k / 384k
    if src_r % 44100 == 0 or src_r in (11025, 22050, 44100, 88200, 176400, 352800):
        fam = [r for r in avail if r in (44100, 88200, 176400)]
        if fam:
            up = [r for r in fam if r >= src_r]
            return min(up) if up else max(fam)
    elif src_r % 8000 == 0 or src_r in (16000, 24000, 32000, 48000, 96000, 192000, 384000):
        fam = [r for r in avail if r in (48000, 96000, 192000, 384000)]
        if fam:
            up = [r for r in fam if r >= src_r and r != 384000]
            if up:
                return min(up)
            if 384000 in fam and src_r >= 192000:
                return 384000
            non_384 = [r for r in fam if r != 384000]
            return max(non_384) if non_384 else fam[0]

    # Nearest supported rate fallback
    return min(avail, key=lambda r: (abs(r - src_r), abs(r - def_r)))


class Source:
    def __init__(self, path):
        self.path = path
        self.sf = None
        self.data = None
        self.pos = 0
        self.ext = os.path.splitext(path)[1].lstrip(".").upper() or "AUDIO"
        self.subtype = ""
        try:
            self.sf = sf.SoundFile(path)
            self.rate = int(self.sf.samplerate)
            self.channels = int(self.sf.channels)
            self.frames = int(self.sf.frames)
            self.subtype = self.sf.subtype or ""
        except Exception:
            if miniaudio is None:
                raise
            d = miniaudio.decode_file(path, output_format=miniaudio.SampleFormat.FLOAT32)
            self.data = np.array(d.samples, dtype="float32").reshape(-1, d.nchannels)
            self.rate = int(d.sample_rate)
            self.channels = int(d.nchannels)
            self.frames = len(self.data)
            self.subtype = "FLOAT"

    def bit_depth(self, tag_bits=None):
        if isinstance(tag_bits, int) and tag_bits > 0:
            return f"{tag_bits}-bit"
        m = _BIT_RE.search(self.subtype.upper())
        if m:
            return f"{m.group(1)}-bit"
        return None

    def kbps(self, tag_bitrate=None):
        if isinstance(tag_bitrate, (int, float)) and tag_bitrate > 0:
            return int(round(tag_bitrate / 1000.0))
        dur = self.frames / self.rate if self.rate else 0.0
        if dur > 0 and os.path.exists(self.path):
            try:
                return max(1, int(round(os.path.getsize(self.path) * 8.0 / dur / 1000.0)))
            except Exception:
                pass
        return None

    def format_spec(self, tag_bits=None, tag_bitrate=None):
        parts = [self.ext]
        bd = self.bit_depth(tag_bits)
        if bd:
            parts.append(bd)
        parts.append(f"{self.rate / 1000:g} kHz")
        br = self.kbps(tag_bitrate)
        if br:
            parts.append(f"{br} kbps")
        return " \u00b7 ".join(parts)

    def read(self, n):
        if self.sf is not None:
            data = self.sf.read(n, dtype="float32", always_2d=True)
            self.pos += len(data)
            return data
        chunk = self.data[self.pos:self.pos + n]
        self.pos += len(chunk)
        return chunk

    def tell(self):
        return self.pos

    def seek(self, frame):
        if self.frames <= 0:
            self.pos = 0
            return
        frame = max(0, min(int(frame), self.frames - 1))
        if self.sf is not None:
            self.sf.seek(frame)
        self.pos = frame

    def close(self):
        if self.sf is not None:
            try:
                self.sf.close()
            except Exception:
                pass
            self.sf = None
        self.data = None


class TempoProcessor:
    """Lightweight pitch-preserving WSOLA time-stretcher."""
    WIN = 2048
    HOP = 1024
    SEARCH = 256

    def __init__(self):
        n = np.arange(self.WIN, dtype=np.float32)
        self.hann = (0.5 * (1.0 - np.cos(2.0 * np.pi * n / self.WIN))).astype(np.float32)[:, None]
        self.tempo = 1.0
        self.reset()

    def reset(self):
        self.in_buf = None
        self.out_buf = None
        self.ola = None
        self.raw_ref = None
        self.cursor = self.SEARCH

    def set_tempo(self, tempo):
        self.tempo = max(0.5, min(2.0, float(tempo)))

    def process(self, read_fn, frames, channels):
        if abs(self.tempo - 1.0) < 0.01:
            chunk = read_fn(frames)
            return chunk, len(chunk) < frames

        if self.in_buf is None or (self.ola is not None and self.ola.shape[1] != channels):
            self.in_buf = np.zeros((0, channels), dtype=np.float32)
            self.out_buf = np.zeros((0, channels), dtype=np.float32)
            self.ola = np.zeros((self.HOP, channels), dtype=np.float32)
            self.raw_ref = np.zeros((self.HOP,), dtype=np.float32)
            self.cursor = self.SEARCH

        hop_in = max(64, int(round(self.HOP * self.tempo)))
        eof = False

        while len(self.out_buf) < frames:
            need_in = self.cursor + self.WIN + self.SEARCH + hop_in - len(self.in_buf)
            if need_in > 0 and not eof:
                chunk = read_fn(max(need_in, self.WIN))
                if len(chunk) > 0:
                    self.in_buf = np.vstack((self.in_buf, chunk))
                if len(chunk) < max(need_in, self.WIN):
                    eof = True

            if len(self.in_buf) < self.cursor + self.WIN + self.SEARCH:
                rem = self.in_buf[max(0, self.cursor - self.SEARCH):]
                if len(rem) > 0:
                    self.out_buf = np.vstack((self.out_buf, rem))
                    self.in_buf = np.zeros((0, channels), dtype=np.float32)
                break

            base = max(0, self.cursor - self.SEARCH // 2)
            end_cand = base + self.SEARCH + self.HOP
            cand = self.in_buf[base:end_cand, 0]
            if len(cand) >= self.HOP:
                corr = np.correlate(cand, self.raw_ref, mode="valid")
                best = base + int(np.argmax(corr))
            else:
                best = self.cursor

            fr = self.in_buf[best:best + self.WIN] * self.hann
            block = self.ola + fr[:self.HOP]
            self.out_buf = np.vstack((self.out_buf, block))
            self.ola = fr[self.HOP:]
            self.raw_ref = self.in_buf[best + self.HOP:best + self.WIN, 0].copy()

            self.cursor += hop_in
            drop = max(0, self.cursor - self.SEARCH)
            if drop > 0:
                self.in_buf = self.in_buf[drop:]
                self.cursor -= drop

        take = min(frames, len(self.out_buf))
        out = self.out_buf[:take]
        self.out_buf = self.out_buf[take:]
        return out, eof and len(self.out_buf) == 0


class Player:
    """Lock-free callback audio engine driven by a dedicated producer + SPSC ring buffer."""
    VIS_N = 1024

    def __init__(self, initial_bands, initial_q):
        self._log = get_logger()
        self._rng = np.random.default_rng()

        # Shared DSP parameters (protected briefly via param_lock ONLY for scalar/filter swaps)
        self.param_lock = threading.Lock()
        self._band_freqs = list(initial_bands)
        self._band_q = float(initial_q)
        self._band_gains = [0.0] * len(initial_bands)
        self.rg_db_applied = None
        self._preamp_db = 0.0
        self._bass_db = 0.0
        self._treble_db = 0.0
        self._lim_on = True
        self._lim_db = -0.3
        self.limiter_ceil = float(10.0 ** (-0.3 / 20.0))
        self._auto_preamp = True
        self._auto_preamp_db = 0.0
        self._warmth_pct = 0.0
        self._warmth_body_db = 0.0
        self._warmth_edge_db = 0.0
        self._eq_bypass = False
        self.stereo_width = 1.0
        self.balance = 0.0
        self._tempo_target = 1.0
        self.volume_pct = 100
        self._is_muted = False
        self._vol_target = 1.0
        self._vol_cur = 1.0
        self._dvc_enabled = True
        self._dvc = EndpointVolumeController()
        self._dvc_active = False
        self._dvc_bound_name = ""
        self._dvc_failed_excl = False
        self._dsp_dirty = True
        self._gc_paused = False
        self._dsp_last_ms = 0.0
        self._dsp_peak_ms = 0.0
        self._dsp_budget_ms = round(CHUNK_SEC * 1000.0, 2)
        self._writer_thread = None
        self._writer_gen = 0
        self._stream_blocking = False
        self._dither_err = None
        self._stereo_cur = 1.0
        self._balance_cur = 0.0
        self._warmth_cur = 0.0
        self._xfade_buf = None
        self._xfade_rem = 0
        self._xfade_total = 0
        self.stream_blocksize = 0
        self._low_snr_tip = ""
        self._sys_eq_active = False
        self._sys_in_stream = None
        self._sys_in_rate = 48000
        self._sys_ring_cap = 48000
        self._sys_ring = np.zeros((self._sys_ring_cap, 2), dtype=np.float32)
        self._sys_read_idx = 0
        self._sys_write_idx = 0
        self._sys_in_resampler = None
        self._sys_capture_name = ""
        self._sys_win_vol = EndpointVolumeController()
        self._sys_win_last_vol = None
        self._sys_win_last_mute = None
        self._sys_win_poll_ts = 0.0

        # Pedalboard filters owned ONLY by producer thread once initialized
        self._pb_rate = 0
        self.rg_gain = Gain(gain_db=0.0)
        self.preamp = Gain(gain_db=0.0)
        self.warmth_body = LowShelfFilter(cutoff_frequency_hz=175.0, gain_db=0.0, q=0.707)
        self.warmth_edge = HighShelfFilter(cutoff_frequency_hz=7800.0, gain_db=0.0, q=0.707)
        self.bass_shelf = LowShelfFilter(cutoff_frequency_hz=90.0, gain_db=0.0, q=0.707)
        self.treble_shelf = HighShelfFilter(cutoff_frequency_hz=8000.0, gain_db=0.0, q=0.707)
        self.limiter = Limiter(threshold_db=-0.3, release_ms=55.0)
        self.filters = []
        self.eq_board = Pedalboard([self.rg_gain, self.preamp, self.warmth_body, self.warmth_edge])
        self.lim_board = Pedalboard([self.limiter])
        self.tempo_proc = TempoProcessor()

        # Audio stream & device settings
        self.src = None
        self._src_meta_lock = threading.Lock()
        self._src_path = ""
        self._src_rate = 48000
        self._src_channels = 2
        self._src_frames = 0
        self._src_ext = "AUDIO"
        self._src_subtype = ""
        self._src_dur = 0.0

        self._next_candidate = None  # (path, rg_mode_or_db) or opened Source staged by predecode
        self._next_src = None
        self._next_rg_db = None

        self.stream = None
        self.device = None          # Selected device index or None ("System default")
        self.device_label = "System default"
        self.active_device_idx = None
        self.opened_device_label = "System default"
        self.wasapi_exclusive = False
        self.sample_rate_mode = "follow"   # "follow" or "fixed"
        self.fixed_rate = 96000

        self.stream_exclusive = False
        self.exclusive_fallback = False
        self.fallback_reason = ""
        self.last_error = ""
        self.stream_api = ""
        self.stream_dtype = "float32"
        self.out_rate = 48000
        self.out_channels = 2
        self._stream_latency = 0.02
        self.resampler = None
        self._resampler_kind = "none"
        self._resampler_in_rate = 0
        self._resampler_out_rate = 0

        # Probing & device cache
        self._probe_cache = {}  # (norm_name, api) -> {"label": ..., "rates": [...], "dtypes_by_rate": {r: [...]}}

        # SPSC Ring Buffer (producer writes _write_idx; callback reads/updates _read_idx)
        self._ring_cap = 96000
        self._ring = np.zeros((self._ring_cap, 2), dtype=np.float32)
        self._vis_ring = np.zeros(self._ring_cap, dtype=np.float32)
        self._read_idx = 0
        self._write_idx = 0
        self._producer_eof = False
        self._drain_on_eof = True
        self._paused_cb = True
        self.ended = False

        # Adaptive pre-buffer & underrun state
        self.prebuffer_ms = PREBUF_DEFAULT_MS
        self._underrun_count = 0
        self._underrun_flag = False
        self._last_tuned_underrun = 0

        # Fade-in state (producer side)
        self._fade_in_rem = 0
        self._fade_in_total = 0

        # Playback state & timeline segments (for accurate played position + gapless UI sync)
        self.paused = True
        self._stream_transitioning = False
        self._dead_poll_count = 0
        self.vis_capture = False
        self._tl_lock = threading.Lock()
        self._segments = deque(maxlen=64)  # dicts: write_start, path, dur, rg_db, src_rate, src_bits, src_spec, tempo, start_sec
        self._last_pos_sec = 0.0
        self._reported_track_path = ""
        self._pending_rate_reopen = False

        # GUI-polled event queue
        self._ui_events = queue.Queue()
        self._cmd_queue = queue.Queue()
        self._wake = threading.Event()
        self._shutdown = False
        self._pending_halting_cmds = 0
        self._cmd_count_lock = threading.Lock()

        # Defer offline WASAPI probing until after window launches so startup never blocks
        self._probe_started = False

        self._worker = threading.Thread(target=self._producer_loop, name="AudioProducer", daemon=True)
        self._worker.start()

    def start_background_probe(self):
        if self._probe_started or self._shutdown:
            return
        self._probe_started = True
        def _bg():
            time.sleep(0.5)
            if not self._shutdown:
                self.probe_all_wasapi(force=False)
        threading.Thread(target=_bg, name="WasapiProbe", daemon=True).start()

    # ----------------------------------------------------------- parameter setters (non-blocking)
    def set_bands(self, freqs, q, gains):
        with self.param_lock:
            self._band_freqs = list(freqs)
            self._band_q = float(q)
            self._band_gains = [float(g) for g in gains]
            self._dsp_dirty = True

    def set_band(self, i, db):
        with self.param_lock:
            if 0 <= i < len(self._band_gains):
                self._band_gains[i] = float(db)
                self._dsp_dirty = True

    def set_preamp(self, db):
        with self.param_lock:
            self._preamp_db = float(db)
            self._dsp_dirty = True

    def set_replaygain(self, db):
        with self.param_lock:
            self.rg_db_applied = None if db is None else float(db)
            self._dsp_dirty = True

    def set_bass(self, db):
        with self.param_lock:
            self._bass_db = float(db)
            self._dsp_dirty = True

    def set_treble(self, db):
        with self.param_lock:
            self._treble_db = float(db)
            self._dsp_dirty = True

    def set_stereo(self, pct):
        self.stereo_width = max(0.0, min(2.0, float(pct) / 100.0))

    def set_balance(self, pct):
        self.balance = max(-1.0, min(1.0, float(pct) / 100.0))

    def set_tempo(self, speed):
        new_t = max(0.5, min(2.0, float(speed)))
        with self.param_lock:
            self._tempo_target = new_t

    def _sync_from_dvc(self):
        """Read current Windows endpoint volume WITHOUT ever modifying Windows volume."""
        if not (self._dvc_enabled and self._dvc_active and not self._dvc_failed_excl):
            return False
        scalar = self._dvc.get_scalar()
        if scalar is None:
            return False
        synced_pct = max(0, min(100, int(round(scalar * 100.0))))
        self.volume_pct = synced_pct
        self._vol_target = 1.0
        self._vol_cur = 1.0
        self._low_snr_tip = ""
        self._ui_events.put(("volume_synced", synced_pct))
        return True

    def _apply_volume_state(self, push_dvc=False):
        if self._dvc_enabled and self._dvc_active and not self._dvc_failed_excl:
            if not push_dvc:
                # Never overwrite Windows master volume on startup, track change, or reopen.
                if self._sync_from_dvc():
                    return
                self._vol_target = 1.0
                self._low_snr_tip = ""
                return
            # Windows IAudioEndpointVolume scalar is already perceptually tapered (dB),
            # so pass the linear 0.0..1.0 slider fraction — never vol_pct_to_gain()!
            lin_scalar = max(0.0, min(1.0, float(self.volume_pct) / 100.0))
            ok = self._dvc.set_scalar(lin_scalar)
            if ok:
                self._vol_target = 1.0
                self._low_snr_tip = ""
                return
            self._dvc_active = False
            self._dvc_failed_excl = True
        pct = 0 if self._is_muted else self.volume_pct
        self._vol_target = vol_pct_to_gain(pct)
        if not self._is_muted and self.volume_pct <= 35 and self.stream_dtype == "int16":
            self._low_snr_tip = "Low software volume on int16 output; raise in-app volume or enable DVC for lowest hiss."
        else:
            self._low_snr_tip = ""

    def set_volume(self, pct):
        v = max(0, min(100, int(round(float(pct)))))
        self.volume_pct = v
        self._apply_volume_state(push_dvc=True)

    def set_muted(self, muted):
        self._is_muted = bool(muted)
        if self._dvc_enabled and self._dvc_active and not self._dvc_failed_excl:
            ok = self._dvc.set_mute(self._is_muted)
            if ok:
                self._vol_target = 1.0
                self._low_snr_tip = ""
                return
            self._dvc_active = False
            self._dvc_failed_excl = True
        self._apply_volume_state(push_dvc=False)

    def set_dvc(self, enabled):
        self._dvc_enabled = bool(enabled)
        self._dvc_failed_excl = False
        if self._dvc_enabled:
            self._try_bind_dvc()
        else:
            self._dvc_active = False
            self._dvc_bound_name = ""
            self._dvc.close()
        self._apply_volume_state(push_dvc=False)

    def _try_bind_dvc(self):
        if not self._dvc_enabled:
            self._dvc_active = False
            self._dvc_bound_name = ""
            return False
        ok = self._dvc.bind(self.opened_device_label if self.stream is not None else self.device_label)
        if ok:
            self._dvc_active = True
            self._dvc_bound_name = self._dvc.bound_name
            self._dvc_failed_excl = False
            return True
        self._dvc_active = False
        self._dvc_bound_name = ""
        return False

    def set_auto_preamp(self, enabled):
        with self.param_lock:
            self._auto_preamp = bool(enabled)
            self._dsp_dirty = True

    def set_warmth(self, pct):
        with self.param_lock:
            self._warmth_pct = max(0.0, min(100.0, float(pct)))
            self._dsp_dirty = True

    def set_eq_bypass(self, bypassed):
        self._eq_bypass = bool(bypassed)

    def set_system_eq_mode(self, enabled, sync=False):
        return self._post_cmd("set_system_eq", {"enabled": bool(enabled)}, sync=sync)

    def _set_gc_for_playback(self, playing):
        if playing and not self._gc_paused:
            try:
                gc.disable()
                self._gc_paused = True
            except Exception:
                pass
        elif (not playing) and self._gc_paused:
            try:
                gc.enable()
                gc.collect()
                self._gc_paused = False
            except Exception:
                pass

    def set_limiter(self, enabled, db):
        with self.param_lock:
            self._lim_on = bool(enabled)
            self._lim_db = float(db)
            self.limiter_ceil = float(10.0 ** (float(db) / 20.0))
            self._dsp_dirty = True

    def set_sample_rate_mode(self, mode, fixed_rate=96000, sync=False):
        mode = "fixed" if mode == "fixed" else "follow"
        fixed_rate = int(fixed_rate or 96000)
        self.sample_rate_mode = mode
        self.fixed_rate = fixed_rate
        if self._sys_eq_active:
            return self._post_cmd("set_system_eq", {"enabled": True}, sync=sync)
        if self._has_source():
            return self._post_cmd("reopen", {"preserve_pos": True}, sync=sync)
        return True

    # ----------------------------------------------------------- probing & device management
    def _dev_cache_key(self, dev_idx, info=None):
        if dev_idx is None:
            return None
        try:
            d = info if info is not None else sd.query_devices(int(dev_idx))
            api = sd.query_hostapis(int(d["hostapi"]))["name"]
            return (normalize_device_name(d.get("name", "")), api)
        except Exception:
            return None

    def probe_device(self, dev_idx, force=False):
        """Probe exclusive rates and dtypes ONLY when no stream is open on dev_idx."""
        if dev_idx is None or not is_wasapi_device(dev_idx):
            return None
        try:
            info = sd.query_devices(int(dev_idx))
            api = sd.query_hostapis(int(info["hostapi"]))["name"]
            key = (normalize_device_name(info.get("name", "")), api)
        except Exception:
            return None

        if not force and key in self._probe_cache:
            return self._probe_cache[key]

        # Safety guard: NEVER probe while a stream is open on that device
        if self.stream is not None and self.active_device_idx == dev_idx:
            return self._probe_cache.get(key)

        max_ch = min(2, max(1, int(info.get("max_output_channels", 2))))
        try:
            extra = sd.WasapiSettings(exclusive=True)
        except Exception:
            extra = None

        rates_ok = []
        dtypes_by_rate = {}
        if extra is not None:
            for r in PROBE_RATES:
                supported_dts = []
                for dt in DTYPE_LADDER:
                    try:
                        sd.check_output_settings(
                            device=int(dev_idx),
                            samplerate=r,
                            channels=max_ch,
                            dtype=dt,
                            extra_settings=extra,
                        )
                        supported_dts.append(dt)
                    except Exception:
                        pass
                if supported_dts:
                    rates_ok.append(r)
                    dtypes_by_rate[r] = supported_dts

        entry = {
            "label": f"{info.get('name', dev_idx)}  [WASAPI]",
            "rates": rates_ok,
            "dtypes_by_rate": dtypes_by_rate,
            "default_rate": int(round(info.get("default_samplerate", 48000))),
        }
        self._probe_cache[key] = entry
        return entry

    def probe_all_wasapi(self, force=False):
        if force:
            self._probe_cache.clear()
        for d in output_devices_info():
            if self._shutdown:
                break
            if d["is_wasapi"]:
                if self.stream is not None and self.active_device_idx == d["index"]:
                    continue
                self.probe_device(d["index"], force=force)

    def get_probed_rates(self, dev_idx=None):
        idx = self.device if dev_idx is None else dev_idx
        if idx is None or not is_wasapi_device(idx):
            return list(PROBE_RATES)
        res = self.probe_device(idx, force=False)
        if res and res.get("rates"):
            return list(res["rates"])
        return [48000, 44100, 96000]

    def _get_shared_supported_rates(self, dev_idx, info, fast_rate=None):
        """Check which standard rates the shared-mode endpoint accepts without exclusive."""
        def_r = int(round(info.get("default_samplerate", 48000)))
        max_ch = min(2, max(1, int(info.get("max_output_channels", 2))))
        key = self._dev_cache_key(dev_idx, info) if dev_idx is not None else ("System default", "Default")
        cached = self._probe_cache.get(("shared", key))
        if cached is not None:
            return list(cached)
        if fast_rate is not None:
            try:
                sd.check_output_settings(device=dev_idx, samplerate=int(fast_rate), channels=max_ch, dtype="float32")
                return [int(fast_rate)]
            except Exception:
                pass
        ok = []
        for r in PROBE_RATES:
            try:
                sd.check_output_settings(device=dev_idx, samplerate=r, channels=max_ch, dtype="float32")
                ok.append(r)
            except Exception:
                pass
        if not ok and def_r:
            ok = [def_r]
        self._probe_cache[("shared", key)] = list(ok)
        return ok

    # ----------------------------------------------------------- command posting
    _HALTING_CMDS = frozenset(("stop", "load", "pause", "seek", "reopen", "refresh_devices", "stream_died", "set_system_eq"))

    def _post_cmd(self, kind, payload=None, sync=False):
        done = threading.Event() if sync else None
        result = {"ok": True}
        if kind in self._HALTING_CMDS:
            with self._cmd_count_lock:
                self._pending_halting_cmds += 1
        self._cmd_queue.put((kind, payload or {}, done, result))
        self._wake.set()
        if sync and done is not None:
            done.wait(timeout=10.0)
            return result.get("ok", True)
        return True

    def _has_source(self):
        with self._src_meta_lock:
            return self._src_path != ""

    def current_path(self):
        with self._src_meta_lock:
            return self._src_path

    # ----------------------------------------------------------- public transport API
    def load(self, path, autoplay=True, start_pos=0.0, sync=False):
        return self._post_cmd(
            "load",
            {"path": path, "autoplay": bool(autoplay), "start_pos": float(start_pos)},
            sync=sync,
        )

    def play(self):
        self.paused = False
        self._post_cmd("play")

    def pause(self):
        self.paused = True
        self._post_cmd("pause")

    def seek(self, seconds):
        self._post_cmd("seek", {"seconds": float(seconds)})

    def stop(self, sync=False):
        self.paused = True
        self.ended = False
        self._post_cmd("stop", {}, sync=sync)

    def switch_device(self, device, label=None, sync=False):
        self.device = device
        self.device_label = label or "System default"
        if not is_wasapi_device(device):
            self.wasapi_exclusive = False
        if self._sys_eq_active:
            return self._post_cmd("set_system_eq", {"enabled": True}, sync=sync)
        if self._has_source():
            return self._post_cmd("reopen", {"preserve_pos": True}, sync=sync)
        # No source open: safe to probe the newly selected WASAPI endpoint offline
        if is_wasapi_device(device):
            self.probe_device(device, force=False)
        return True

    def set_wasapi_exclusive(self, enabled, sync=False):
        self.wasapi_exclusive = bool(enabled) and is_wasapi_device(self.device)
        if self._sys_eq_active:
            return self._post_cmd("set_system_eq", {"enabled": True}, sync=sync)
        if self._has_source():
            return self._post_cmd("reopen", {"preserve_pos": True}, sync=sync)
        return True

    def refresh_devices(self, saved_label=None, sync=False):
        return self._post_cmd("refresh_devices", {"saved_label": saved_label or self.device_label}, sync=sync)

    def stage_next(self, src2, rg_db=None):
        """Stage pre-decoded next track on worker. Keeps open even if rates differ."""
        self._post_cmd("stage_next", {"src2": src2, "rg_db": rg_db})
        return True

    def clear_next(self):
        self._post_cmd("clear_next")

    def shutdown(self, timeout=0.35):
        self._shutdown = True
        self._paused_cb = True
        self.paused = True
        self._post_cmd("stop", {}, sync=False)
        self._wake.set()
        if self._worker.is_alive():
            self._worker.join(timeout=float(timeout))
        self._close_system_eq_worker()
        s = self.stream
        if s is not None:
            try:
                s.abort()
            except Exception:
                pass
            try:
                s.close()
            except Exception:
                pass
            self.stream = None
        try:
            self._dvc.close()
        except Exception:
            pass
        self._set_gc_for_playback(False)

    def poll_events(self):
        ev = []
        while True:
            try:
                ev.append(self._ui_events.get_nowait())
            except queue.Empty:
                break
        return ev

    # ----------------------------------------------------------- status & telemetry
    def is_playing(self):
        return (self._has_source() or self._sys_eq_active) and not self.paused

    def is_stream_dead(self):
        """Called from GUI timer to detect DAC unplug or unexpected PortAudio death."""
        if (
            self._shutdown
            or self.paused
            or self._paused_cb
            or self._stream_transitioning
            or self.ended
            or not self._has_source()
            or not self._cmd_queue.empty()
        ):
            self._dead_poll_count = 0
            return False
        s = self.stream
        if s is None:
            self._dead_poll_count = 0
            return False
        try:
            active = bool(s.active)
        except Exception:
            active = False
        if active:
            self._dead_poll_count = 0
            return False
        self._dead_poll_count += 1
        return self._dead_poll_count >= 2

    def handle_stream_died(self):
        self.paused = True
        self._post_cmd("stream_died")

    def duration(self):
        with self._src_meta_lock:
            return self._src_dur

    def format_spec(self, tag_bits=None, tag_bitrate=None):
        with self._src_meta_lock:
            if not self._src_path:
                return ""
            parts = [self._src_ext]
            bd = None
            if isinstance(tag_bits, int) and tag_bits > 0:
                bd = f"{tag_bits}-bit"
            else:
                m = _BIT_RE.search(self._src_subtype.upper())
                if m:
                    bd = f"{m.group(1)}-bit"
            if bd:
                parts.append(bd)
            parts.append(f"{self._src_rate / 1000:g} kHz")
            if isinstance(tag_bitrate, (int, float)) and tag_bitrate > 0:
                br = int(round(tag_bitrate / 1000.0))
            elif self._src_dur > 0 and os.path.exists(self._src_path):
                try:
                    br = max(1, int(round(os.path.getsize(self._src_path) * 8.0 / self._src_dur / 1000.0)))
                except Exception:
                    br = None
            else:
                br = None
            if br:
                parts.append(f"{br} kbps")
            return " \u00b7 ".join(parts)

    def _played_ring_index(self):
        r = self._read_idx
        lat_frames = int(round(max(0.0, self._stream_latency) * max(1, self.out_rate)))
        return max(0, r - lat_frames)

    def _active_segment(self):
        played = self._played_ring_index()
        with self._tl_lock:
            if not self._segments:
                return None, played
            chosen = self._segments[0]
            for seg in self._segments:
                if seg["write_start"] <= played:
                    chosen = seg
                else:
                    break
            return chosen, played

    def position(self):
        seg, played = self._active_segment()
        if seg is None:
            return self._last_pos_sec
        elapsed = max(0, played - seg["write_start"])
        sec = seg["start_sec"] + (elapsed / max(1, self.out_rate)) * seg["tempo"]
        if seg["dur"] > 0:
            sec = min(seg["dur"], sec)
        self._last_pos_sec = sec
        return max(0.0, sec)

    def consume_gapless_swapped(self):
        """Return track path when playback at the DAC crosses into a new gapless track."""
        seg, _ = self._active_segment()
        if seg is None:
            return None
        path = seg["path"]
        if path and self._reported_track_path and path != self._reported_track_path:
            self._reported_track_path = path
            return path
        return None

    def consume_ended(self):
        if self.ended and (self.stream is None or not getattr(self.stream, "active", False)):
            self.ended = False
            return True
        return False

    def snapshot_vis(self):
        """Lockless read of already-played mono float32 visualizer audio."""
        played = self._played_ring_index()
        cap = self._ring_cap
        vis = self._vis_ring
        n = self.VIS_N
        if cap <= 0 or n > cap or played <= 0:
            return np.zeros(n, dtype=np.float32), self.out_rate
        start = played - n
        if start < 0:
            out = np.zeros(n, dtype=np.float32)
            cnt = min(played, n)
            idx = 0
            out[n - cnt:] = vis[idx:idx + cnt]
            return out, self.out_rate
        s_idx = start % cap
        e_idx = played % cap
        if s_idx < e_idx:
            return vis[s_idx:e_idx].copy(), self.out_rate
        part1 = vis[s_idx:]
        part2 = vis[:e_idx]
        out = np.empty(n, dtype=np.float32)
        out[:len(part1)] = part1
        out[len(part1):] = part2
        return out, self.out_rate

    def signal_path_info(self, tag_bits=None):
        if self._sys_eq_active:
            src_r = self._sys_in_rate
            segs = [f"System Audio (CABLE Output) / {src_r / 1000:g} kHz", "32-bit Float DSP"]
            if self._warmth_pct > 0.5:
                segs.append(f"Warmth {int(round(self._warmth_pct))}%")
            resampled = (src_r != self.out_rate)
            if resampled:
                segs.append("soxr HQ" if self._resampler_kind == "soxr" else "Linear fallback")
            rate_khz = f"{self.out_rate / 1000:g} kHz"
            short_out = str(self.opened_device_label or "").split("  [")[0].strip()
            if short_out and short_out.lower() != "system default":
                short_out = short_out.replace("(R)", "").replace("  ", " ").strip()
                if len(short_out) > 28:
                    short_out = short_out[:27].rstrip(" (") + "\u2026"
                out_prefix = f"{short_out} · "
            else:
                out_prefix = ""
            out_seg = (
                f"{out_prefix}Exclusive {rate_khz}" if self.stream_exclusive
                else (f"{out_prefix}Shared {rate_khz} (Fallback)" if self.exclusive_fallback else f"{out_prefix}WASAPI Shared {rate_khz}")
            )
            if self._dvc_active:
                out_seg += " · DVC"
            segs.append(out_seg)
            # Amber ONLY when WASAPI Exclusive is not active (Shared / Fallback / MME)
            return " \u203a ".join(segs), (not bool(self.stream_exclusive))
        with self._src_meta_lock:
            if not self._src_path:
                return "", False
            src_ext = self._src_ext
            src_r = self._src_rate
            src_sub = self._src_subtype
        bd = None
        if isinstance(tag_bits, int) and tag_bits > 0:
            bd = f"{tag_bits}-bit"
        else:
            m = _BIT_RE.search(src_sub.upper())
            if m:
                bd = f"{m.group(1)}-bit"
        src_seg = f"{src_ext} {bd} / {src_r / 1000:g} kHz" if bd else f"{src_ext} / {src_r / 1000:g} kHz"
        segs = [src_seg]
        rg = self.rg_db_applied
        if rg is not None:
            segs.append(f"RG {rg:+.1f} dB")
        segs.append("32-bit Float DSP")
        if self._warmth_pct > 0.5:
            segs.append(f"Warmth {int(round(self._warmth_pct))}%")

        resampled = (src_r != self.out_rate)
        if resampled:
            if self._resampler_kind == "soxr":
                eng = "soxr HQ"
            elif self._resampler_kind == "linear" or not HAS_SOXR:
                eng = "Linear fallback"
            else:
                eng = "soxr HQ"
            segs.append(eng)

        rate_khz = f"{self.out_rate / 1000:g} kHz"
        if self.stream_exclusive:
            out_seg = f"Exclusive {rate_khz} ({self.stream_dtype} in)"
        elif self.exclusive_fallback:
            out_seg = f"Shared {rate_khz} ({self.stream_dtype} in, Fallback)"
        elif "WASAPI" in (self.stream_api or "").upper():
            out_seg = f"WASAPI Shared {rate_khz} ({self.stream_dtype} in)"
        else:
            api = self.stream_api or "Shared"
            out_seg = f"{api} {rate_khz} ({self.stream_dtype} in)"
        if self._dvc_active:
            out_seg += " · DVC"
        segs.append(out_seg)
        # Amber ONLY when WASAPI Exclusive is not active; follows album-art accent when Exclusive is ON
        return " \u203a ".join(segs), (not bool(self.stream_exclusive))

    def diagnostics_snapshot(self):
        return {
            "opened_device": self.opened_device_label,
            "stream_api": self.stream_api,
            "opened_mode": (
                "WASAPI Exclusive" if self.stream_exclusive
                else ("WASAPI Shared (Fallback)" if self.exclusive_fallback else f"{self.stream_api or 'System'} Shared")
            ) if self.stream is not None else "Closed",
            "out_rate": self.out_rate,
            "out_channels": self.out_channels,
            "stream_dtype": self.stream_dtype,
            "stream_blocksize": self.stream_blocksize,
            "stream_latency_ms": self._stream_latency * 1000.0,
            "prebuffer_ms": self.prebuffer_ms,
            "dvc_active": self._dvc_active,
            "dvc_bound_name": self._dvc_bound_name,
            "auto_preamp": self._auto_preamp,
            "auto_preamp_db": self._auto_preamp_db,
            "warmth_pct": self._warmth_pct,
            "system_eq_active": self._sys_eq_active,
            "system_capture_name": self._sys_capture_name,
            "gc_paused": self._gc_paused,
            "dsp_last_ms": round(float(self._dsp_last_ms), 2),
            "dsp_peak_ms": round(float(self._dsp_peak_ms), 2),
            "dsp_budget_ms": round(float(self._dsp_budget_ms), 2),
            "exclusive_active": bool(self.stream_exclusive),
            "src_ext": self._src_ext if self._src_path else "",
            "src_rate": int(self._src_rate) if self._src_path else (int(self._sys_in_rate) if self._sys_eq_active else 0),
            "src_subtype": self._src_subtype if self._src_path else "",
            "low_snr_tip": self._low_snr_tip,
            "fallback_reason": self.fallback_reason,
            "last_error": self.last_error,
            "resampler_desc": (
                f"soxr.ResampleStream(HQ) {self._resampler_in_rate}->{self._resampler_out_rate} Hz"
                if self._resampler_kind == "soxr"
                else ("Linear fallback" if self.src and self._src_rate != self.out_rate else "Direct (no resampling)")
            ),
            "underrun_count": self._underrun_count,
            "probe_cache": {
                info["label"]: {
                    "rates": list(info["rates"]),
                    "dtypes_by_rate": {r: list(dts) for r, dts in info["dtypes_by_rate"].items()},
                }
                for key, info in self._probe_cache.items()
                if isinstance(info, dict) and "label" in info
            },
            "devices": output_devices_info(),
        }

    # ----------------------------------------------------------- Real-Time Callback (ZERO LOCKS/ALLOCS)
    def _callback(self, outdata, frames, time_info, status):
        if self._paused_cb:
            outdata.fill(0)
            return

        r = self._read_idx
        w = self._write_idx
        avail = w - r
        if avail < 0:
            avail = 0
        take = frames if avail >= frames else avail

        if take > 0:
            cap = self._ring_cap
            ring = self._ring
            idx = r % cap
            first = cap - idx
            if take <= first:
                outdata[:take] = ring[idx:idx + take]
            else:
                outdata[:first] = ring[idx:]
                rem = take - first
                outdata[first:take] = ring[:rem]
            self._read_idx = r + take

        if take < frames:
            outdata[take:].fill(0)
            if not self._producer_eof:
                self._underrun_count += 1
                self._underrun_flag = True
            elif take == 0 and self._drain_on_eof:
                self._paused_cb = True
                self.ended = True
                raise sd.CallbackStop

    def _ensure_writer_thread(self):
        """Ensure the blocking Exclusive writer thread is alive for the active stream."""
        if not (self.stream_exclusive and self._stream_blocking and self.stream is not None):
            return
        wt = self._writer_thread
        if wt is not None and wt.is_alive():
            return
        self._writer_gen += 1
        gen = self._writer_gen
        wt = threading.Thread(
            target=self._writer_loop,
            args=(self.stream, gen, 1024, self.out_channels, self.stream_dtype),
            name="AudioWriter",
            daemon=True,
        )
        self._writer_thread = wt
        wt.start()

    def _writer_loop(self, stream, gen, step_frames, out_ch, dtype_str):
        """Dedicated blocking stream.write() thread for WASAPI Exclusive (avoids PortAudio callback glitches)."""
        avrt = None
        mmcss_handle = None
        if os.name == "nt":
            try:
                import ctypes
                import ctypes.wintypes
                avrt = ctypes.windll.avrt
                avrt.AvSetMmThreadCharacteristicsW.argtypes = [ctypes.wintypes.LPCWSTR, ctypes.POINTER(ctypes.wintypes.DWORD)]
                avrt.AvSetMmThreadCharacteristicsW.restype = ctypes.wintypes.HANDLE
                avrt.AvRevertMmThreadCharacteristics.argtypes = [ctypes.wintypes.HANDLE]
                avrt.AvRevertMmThreadCharacteristics.restype = ctypes.wintypes.BOOL
                task_idx = ctypes.wintypes.DWORD(0)
                mmcss_handle = avrt.AvSetMmThreadCharacteristicsW("Pro Audio", ctypes.byref(task_idx))
            except Exception:
                mmcss_handle = None

        np_dt = {"float32": np.float32, "int32": np.int32, "int16": np.int16}.get(dtype_str, np.int32)
        out_buf = np.empty((step_frames, out_ch), dtype=np_dt)
        try:
            while not self._shutdown and gen == self._writer_gen:
                try:
                    is_act = bool(stream.active)
                except Exception:
                    break
                if not is_act:
                    time.sleep(0.01)
                    continue
                if self._paused_cb:
                    out_buf.fill(0)
                    try:
                        stream.write(out_buf)
                    except Exception:
                        time.sleep(0.01)
                    continue
                r = self._read_idx
                w = self._write_idx
                avail = w - r
                if avail < 0:
                    avail = 0
                take = step_frames if avail >= step_frames else avail
                if take > 0:
                    try:
                        ring = self._ring
                        cap = len(ring)
                        if ring.shape[1] != out_ch or ring.dtype != np_dt or cap <= 0:
                            out_buf.fill(0)
                            take = 0
                        else:
                            idx = r % cap
                            first = cap - idx
                            if take <= first:
                                out_buf[:take] = ring[idx:idx + take]
                            else:
                                out_buf[:first] = ring[idx:]
                                rem = take - first
                                out_buf[first:take] = ring[:rem]
                            self._read_idx = r + take
                    except Exception:
                        out_buf.fill(0)
                        take = 0
                if take < step_frames:
                    out_buf[take:].fill(0)
                    if not self._producer_eof:
                        self._underrun_count += 1
                        self._underrun_flag = True
                    elif take == 0 and self._drain_on_eof:
                        self._paused_cb = True
                        self.ended = True
                        # Stay alive writing silence so instant Replay works without recreating the thread
                        continue
                try:
                    stream.write(out_buf)
                except Exception as exc:
                    if not self._shutdown and gen == self._writer_gen:
                        self._log.error("Blocking Exclusive write failed: %s", sanitize_text(str(exc)))
                        try:
                            stream.stop()
                        except Exception:
                            pass
                    break
        finally:
            if avrt is not None and mmcss_handle:
                try:
                    avrt.AvRevertMmThreadCharacteristics(mmcss_handle)
                except Exception:
                    pass

    # ----------------------------------------------------------- Producer Internals (Worker Thread ONLY)
    def _reset_ring(self, rate, channels, dtype):
        cap = max(int(rate * 1.5), 16384)
        np_dt = {"float32": np.float32, "int32": np.int32, "int16": np.int16}.get(dtype, np.float32)
        self._read_idx = 0
        self._write_idx = 0
        self._producer_eof = False
        self._drain_on_eof = True
        self._ring_cap = cap
        self._ring = np.zeros((cap, channels), dtype=np_dt)
        self._vis_ring = np.zeros(cap, dtype=np.float32)
        with self._tl_lock:
            self._segments.clear()

    def _close_stream_worker(self, fade_ms=35.0):
        s = self.stream
        if s is None:
            self._paused_cb = True
            return
        try:
            was_running = (not self._shutdown) and bool(s.active) and not self._paused_cb
        except Exception:
            was_running = False

        if was_running and self._write_idx > self._read_idx:
            # Apply smooth fade-out ahead of current callback read cursor on the worker thread
            r = self._read_idx
            safe_ahead = max(2048, int((max(0.02, self._stream_latency) + 0.03) * self.out_rate))
            fade_len = max(256, int((fade_ms / 1000.0) * self.out_rate))
            avail = self._write_idx - r
            start_f = r + safe_ahead
            if avail > safe_ahead + 64:
                end_f = min(self._write_idx, start_f + fade_len)
                actual_fade = end_f - start_f
                if actual_fade > 0:
                    cap = self._ring_cap
                    for k in range(actual_fade):
                        slot = (start_f + k) % cap
                        gain = 1.0 - (k + 1) / float(actual_fade)
                        self._ring[slot] = (self._ring[slot] * gain).astype(self._ring.dtype)
                    # Fill remaining queued tail up to _write_idx with silence
                    for k in range(end_f, self._write_idx):
                        self._ring[k % cap] = 0
                wait_sec = min(0.14, (safe_ahead + actual_fade) / float(max(1, self.out_rate)) + 0.015)
                time.sleep(wait_sec)
            else:
                time.sleep(min(0.06, avail / float(max(1, self.out_rate)) + 0.01))

        self._paused_cb = True
        self._writer_gen += 1
        wt = self._writer_thread
        self._writer_thread = None
        self._stream_blocking = False
        try:
            if self._shutdown:
                s.abort()
            else:
                s.stop()
        except Exception:
            pass
        if wt is not None and wt.is_alive() and wt is not threading.current_thread():
            try:
                wt.join(timeout=0.35)
            except Exception:
                pass
        try:
            s.close()
        except Exception:
            pass
        self.stream = None

    def _begin_fade_in(self, ms=40.0):
        n = max(128, int((ms / 1000.0) * max(1, self.out_rate)))
        self._fade_in_total = n
        self._fade_in_rem = n

    def _sync_pedalboard(self, src_rate):
        with self.param_lock:
            dirty = self._dsp_dirty or (self._pb_rate != src_rate)
            if not dirty:
                tempo = self._tempo_target
                self.tempo_proc.set_tempo(tempo)
                return tempo
            freqs = list(self._band_freqs)
            q = self._band_q
            gains = list(self._band_gains)
            rg_db = 0.0 if (self._sys_eq_active or self.rg_db_applied is None) else self.rg_db_applied
            pre_db = self._preamp_db
            auto_pre = self._auto_preamp
            warm_pct = self._warmth_pct
            bass_db = self._bass_db
            treb_db = self._treble_db
            lim_on = self._lim_on
            lim_db = self._lim_db
            tempo = 1.0 if self._sys_eq_active else self._tempo_target
            self._dsp_dirty = False

        # Compute Auto-Headroom Preamp so EQ boosts don't crush into the limiter
        if auto_pre:
            warm_b = (warm_pct / 100.0) * 1.6
            max_boost = max(0.0, max(gains) if gains else 0.0, bass_db, treb_db) + warm_b
            self._auto_preamp_db = -round(min(18.0, max_boost), 2)
        else:
            self._auto_preamp_db = 0.0

        self._warmth_body_db = (warm_pct / 100.0) * 1.6
        self._warmth_edge_db = -(warm_pct / 100.0) * 1.1

        rate_changed = (self._pb_rate != src_rate) or (len(self.filters) != len(freqs))
        self.rg_gain.gain_db = rg_db
        self.preamp.gain_db = pre_db + self._auto_preamp_db
        self.warmth_body.gain_db = self._warmth_body_db
        self.warmth_edge.gain_db = self._warmth_edge_db
        self.bass_shelf.gain_db = bass_db
        self.treble_shelf.gain_db = treb_db
        self.limiter.threshold_db = lim_db
        self.tempo_proc.set_tempo(tempo)

        nyq_limit = max(8000.0, float(src_rate) * 0.49)
        if rate_changed:
            self._pb_rate = int(src_rate)
            self.filters = [
                PeakFilter(cutoff_frequency_hz=min(float(f), nyq_limit), gain_db=g, q=q)
                for f, g in zip(freqs, gains)
            ]
            # Clamp treble shelf safely if playing low-SR file
            self.treble_shelf.cutoff_frequency_hz = min(8000.0, nyq_limit)
            self.warmth_edge.cutoff_frequency_hz = min(7800.0, nyq_limit)
            self.eq_board = Pedalboard([
                self.rg_gain, self.preamp, self.warmth_body, self.warmth_edge,
                self.bass_shelf, *self.filters, self.treble_shelf,
            ])
            self.lim_board = Pedalboard([self.limiter]) if lim_on else None
            self.eq_board.reset()
            if self.lim_board is not None:
                self.lim_board.reset()
        else:
            for flt, g in zip(self.filters, gains):
                flt.gain_db = g
            need_lim_rebuild = (self.lim_board is None) == bool(lim_on)
            if need_lim_rebuild:
                self.lim_board = Pedalboard([self.limiter]) if lim_on else None
                if self.lim_board is not None:
                    self.lim_board.reset()
        return tempo

    def _init_resampler(self, in_rate, out_rate, channels):
        if int(in_rate) != int(out_rate):
            if soxr is not None:
                self.resampler = soxr.ResampleStream(
                    int(in_rate), int(out_rate), int(channels),
                    dtype="float32", quality="HQ",
                )
                self._resampler_kind = "soxr"
                self._resampler_in_rate = int(in_rate)
                self._resampler_out_rate = int(out_rate)
            else:
                self.resampler = None
                self._resampler_kind = "linear"
                self._resampler_in_rate = int(in_rate)
                self._resampler_out_rate = int(out_rate)
        else:
            self.resampler = None
            self._resampler_kind = "none"
            self._resampler_in_rate = 0
            self._resampler_out_rate = 0

    def _open_stream_worker(self, src_rate, src_ch, autoplay=False, low_latency=False):
        self._close_stream_worker(fade_ms=35.0)
        self.fallback_reason = ""
        self.last_error = ""

        dev_idx = self.device
        is_wasapi = is_wasapi_device(dev_idx)
        want_excl = bool(self.wasapi_exclusive) and is_wasapi

        # Verify target device still exists when explicit index was set (NEVER switch to laptop speakers)
        if dev_idx is not None:
            try:
                info = sd.query_devices(int(dev_idx))
                if int(info.get("max_output_channels", 0)) <= 0:
                    raise RuntimeError("Device has zero output channels")
                dev_label = f"{info.get('name', dev_idx)}  [{'WASAPI' if is_wasapi else device_host_api(dev_idx)}]"
            except Exception as exc:
                self.last_error = _classify_portaudio_error(exc)
                self._log.error("Target audio endpoint missing/unplugged: %s", self.last_error)
                self._ui_events.put(("error", f"Audio device unavailable: {self.last_error}"))
                return False
        else:
            try:
                def_idx = sd.default.device[1]
                info = sd.query_devices(int(def_idx)) if def_idx is not None and int(def_idx) >= 0 else {"default_samplerate": 48000, "max_output_channels": 2, "default_high_output_latency": 0.05, "name": "System default"}
                dev_label = "System default"
            except Exception as exc:
                self.last_error = _classify_portaudio_error(exc)
                self._ui_events.put(("error", f"Audio device error: {self.last_error}"))
                return False

        out_ch = 2 if int(info.get("max_output_channels", 2)) >= 2 else 1
        def_rate = int(round(info.get("default_samplerate", 48000)))
        def_high_lat = float(info.get("default_high_output_latency", 0.05) or 0.05)
        latency_ladder = ["low", 0.012, 0.020, 0.035, def_high_lat, "high"] if low_latency else [0.1, 0.15, "high", def_high_lat, 0.2]

        opened = None
        out_r = def_rate
        out_dt = "float32"
        excl_active = False
        excl_errs = []

        if want_excl:
            probe = self.probe_device(dev_idx, force=False)
            probed_rates = probe["rates"] if probe else list(PROBE_RATES)
            target_rate = select_target_rate(
                src_rate, probed_rates, def_rate,
                mode=self.sample_rate_mode, fixed_rate=self.fixed_rate,
            )
            rate_candidates = [target_rate]
            if self.sample_rate_mode == "follow":
                for cand in (def_rate, 96000, 48000, 44100):
                    if cand not in rate_candidates and (not probed_rates or cand in probed_rates):
                        rate_candidates.append(cand)

            try:
                wasapi_extra = sd.WasapiSettings(exclusive=True)
            except Exception as exc:
                wasapi_extra = None
                excl_errs.append(_classify_portaudio_error(exc))

            if wasapi_extra is not None:
                is_usb = is_usb_dac_name(dev_label)
                dt_order = USB_DTYPE_LADDER if is_usb else DTYPE_LADDER
                bs_order = (128, 256, 512, 0) if low_latency else (USB_BLOCKSIZE_LADDER if is_usb else (0, 512, 1024, 2048))
                use_blocking = (not low_latency)
                for tr_r in rate_candidates:
                    allowed_dts = (
                        probe["dtypes_by_rate"].get(tr_r, dt_order)
                        if (probe and probe.get("dtypes_by_rate"))
                        else dt_order
                    )
                    if not allowed_dts:
                        allowed_dts = dt_order
                    for tr_dt in dt_order:
                        if tr_dt not in allowed_dts and probed_rates:
                            continue
                        for tr_bs in bs_order:
                            for lat in latency_ladder:
                                s = None
                                try:
                                    self._reset_ring(tr_r, out_ch, tr_dt)
                                    self._paused_cb = True
                                    kw = dict(
                                        samplerate=tr_r,
                                        channels=out_ch,
                                        dtype=tr_dt,
                                        blocksize=tr_bs,
                                        latency=lat,
                                        device=dev_idx,
                                        extra_settings=wasapi_extra,
                                    )
                                    if not use_blocking:
                                        kw["callback"] = self._callback
                                    s = sd.OutputStream(**kw)
                                    s.start()
                                    if not autoplay:
                                        s.stop()
                                    opened = s
                                    out_r = tr_r
                                    out_dt = tr_dt
                                    self.stream_blocksize = int(tr_bs)
                                    excl_active = True
                                    self._stream_blocking = use_blocking
                                    break
                                except Exception as exc:
                                    if s is not None:
                                        try:
                                            s.close()
                                        except Exception:
                                            pass
                                    excl_errs.append(f"{tr_r}Hz/{tr_dt}/bs={tr_bs}/lat={lat}: {_classify_portaudio_error(exc)}")
                            if opened is not None:
                                break
                        if opened is not None:
                            break
                    if opened is not None:
                        break

            if not excl_active and excl_errs:
                self.fallback_reason = excl_errs[0]
                self._log.warning("WASAPI Exclusive fallback to Shared: %s", self.fallback_reason)

        if opened is None:
            # Shared-mode ladder on the SAME selected device ONLY (never switch physical endpoints)
            fast_r = src_rate if self.sample_rate_mode == "follow" else None
            shared_rates = self._get_shared_supported_rates(dev_idx, info, fast_rate=fast_r)
            shared_target = select_target_rate(
                src_rate, shared_rates, def_rate,
                mode=self.sample_rate_mode, fixed_rate=self.fixed_rate,
            )
            shared_candidates = []
            for r in (shared_target, def_rate, 48000, 44100):
                if r not in shared_candidates:
                    shared_candidates.append(r)

            shared_err = ""
            shared_extras = [None]
            if is_wasapi:
                try:
                    shared_extras.append(sd.WasapiSettings(exclusive=False, auto_convert=True))
                except Exception:
                    pass
            shared_bs_order = (128, 256, 0) if low_latency else (0,)
            shared_lats = ("low", 0.010, 0.018, 0.030, def_high_lat, "high") if low_latency else (0.1, 0.15, "high", def_high_lat, 0.2)
            for extra_sh in shared_extras:
                for tr_r in shared_candidates:
                    for sh_bs in shared_bs_order:
                        for lat in shared_lats:
                            s = None
                            try:
                                self._reset_ring(tr_r, out_ch, "float32")
                                self._paused_cb = True
                                s = sd.OutputStream(
                                    samplerate=tr_r,
                                    channels=out_ch,
                                    dtype="float32",
                                    blocksize=sh_bs,
                                    latency=lat,
                                    device=dev_idx,
                                    extra_settings=extra_sh,
                                    callback=self._callback,
                                )
                                s.start()
                                if not autoplay:
                                    s.stop()
                                opened = s
                                out_r = tr_r
                                out_dt = "float32"
                                self.stream_blocksize = int(sh_bs)
                                break
                            except Exception as exc:
                                if s is not None:
                                    try:
                                        s.close()
                                    except Exception:
                                        pass
                                shared_err = _classify_portaudio_error(exc)
                        if opened is not None:
                            break
                    if opened is not None:
                        break
                if opened is not None:
                    break

            if opened is None:
                self.last_error = shared_err or "Failed to open audio output stream."
                self._log.error("Stream open failed on %s: %s", sanitize_text(dev_label), self.last_error)
                self._ui_events.put(("error", f"Audio output failed: {self.last_error}"))
                return False

        self.stream = opened
        self.active_device_idx = dev_idx
        self.opened_device_label = dev_label
        self.stream_api = device_host_api(dev_idx)
        self.out_rate = int(out_r)
        self.out_channels = int(out_ch)
        self.stream_dtype = out_dt
        try:
            self._stream_latency = float(opened.latency or 0.02)
        except Exception:
            self._stream_latency = 0.02
        self.stream_exclusive = excl_active
        self.exclusive_fallback = bool(want_excl and not excl_active)
        self.ended = False

        if excl_active and self._stream_blocking:
            self._ensure_writer_thread()
        else:
            self._stream_blocking = False

        self._init_resampler(src_rate, self.out_rate, self.out_channels)
        if not excl_active and not low_latency:
            self.stream_blocksize = 0
        self._try_bind_dvc()
        self._apply_volume_state(push_dvc=False)
        if autoplay:
            self._begin_fade_in(40.0)
        self._log.info(
            "Opened %s: %d Hz, %d ch, dtype=%s, bs=%d, lat=%.1f ms, io=%s, dvc=%s",
            "WASAPI Exclusive" if excl_active else "Shared",
            self.out_rate, self.out_channels, self.stream_dtype,
            self.stream_blocksize, self._stream_latency * 1000.0,
            "write" if self._stream_blocking else "cb",
            self._dvc_active,
        )
        return True

    # ----------------------------------------------------------- Channel Adapt & Dither/Convert
    @staticmethod
    def _adapt_channels(data, dst_ch):
        if len(data) == 0:
            return np.zeros((0, dst_ch), dtype=np.float32)
        ch = data.shape[1]
        if ch == dst_ch:
            return data
        if ch == 1 and dst_ch == 2:
            return np.repeat(data, 2, axis=1)
        if dst_ch == 1:
            return np.mean(data, axis=1, keepdims=True, dtype=np.float32)
        if ch >= 6 and dst_ch == 2:
            # Standard 5.1/7.1 downmix (FL, FR, FC, LFE, BL, BR, ...) with normalization
            l = 0.65 * data[:, 0] + 0.45 * data[:, 2] + 0.45 * data[:, 4]
            r = 0.65 * data[:, 1] + 0.45 * data[:, 2] + 0.45 * data[:, 5]
            if ch >= 8:
                l = l + 0.35 * data[:, 6]
                r = r + 0.35 * data[:, 7]
            return np.stack((l, r), axis=1).astype(np.float32)
        if ch > 2 and dst_ch == 2:
            l = np.mean(data[:, 0::2], axis=1, dtype=np.float32)
            r = np.mean(data[:, 1::2], axis=1, dtype=np.float32)
            return np.stack((l, r), axis=1).astype(np.float32)
        return data[:, :dst_ch]

    @staticmethod
    def _linear_resample(data, src_rate, dst_rate):
        if src_rate == dst_rate or len(data) == 0:
            return data
        out_len = max(1, int(round(len(data) * dst_rate / src_rate)))
        x_old = np.linspace(0.0, 1.0, len(data), endpoint=False)
        x_new = np.linspace(0.0, 1.0, out_len, endpoint=False)
        out = np.empty((out_len, data.shape[1]), dtype=np.float32)
        for c in range(data.shape[1]):
            out[:, c] = np.interp(x_new, x_old, data[:, c])
        return out

    def _to_stream_dtype(self, y):
        dt = self.stream_dtype
        if dt == "float32":
            return np.ascontiguousarray(y, dtype=np.float32)
        if dt == "int32":
            scaled = np.clip(np.asarray(y, dtype=np.float64) * 2147483520.0, -2147483520.0, 2147483520.0)
            return np.ascontiguousarray(np.rint(scaled), dtype=np.int32)
        if dt == "int16":
            # Skip dither completely on digital silence so silent passages have zero added noise floor
            if len(y) == 0 or float(np.max(np.abs(y))) < 1e-6:
                return np.zeros(y.shape, dtype=np.int16)
            # 1st-order high-pass noise-shaped TPDF dither (pushes energy above ~16 kHz)
            yf = np.asarray(y, dtype=np.float64)
            if self._dither_err is None or self._dither_err.shape != (yf.shape[1],):
                self._dither_err = np.zeros((yf.shape[1],), dtype=np.float64)
            out = np.empty_like(yf)
            tpdf = (self._rng.random(yf.shape) - self._rng.random(yf.shape)) * (1.0 / 32768.0)
            shaped_tpdf = tpdf.copy()
            if yf.shape[0] > 1:
                shaped_tpdf[1:] -= 0.85 * tpdf[:-1]
            shaped_tpdf[0] -= 0.85 * self._dither_err
            self._dither_err = tpdf[-1].copy()
            dith = np.clip(yf + shaped_tpdf, -1.0, 1.0)
            out = np.clip(np.rint(dith * 32767.0), -32768, 32767)
            return np.ascontiguousarray(out, dtype=np.int16)
        return np.ascontiguousarray(y, dtype=np.float32)

    def _apply_dsp_chain(self, y, src_rate, src_eof=False):
        """Corrected v5.5 DSP order: EQ/Warmth/Tone -> Stereo/Bal -> soxr HQ -> Limiter -> ready for Volume/Clip/Dither."""
        if len(y) > 0 and not self._eq_bypass:
            # Optional even-harmonic warmth saturation (bypassed cleanly at 0%)
            w_end = max(0.0, min(1.0, self._warmth_pct / 100.0))
            w_start = self._warmth_cur
            if w_end > 1e-4 or w_start > 1e-4:
                amt = np.linspace(w_start, w_end, len(y), dtype=np.float32)[:, None] if abs(w_end - w_start) > 1e-4 else np.float32(w_end)
                drive = np.float32(1.0) + amt * np.float32(0.55)
                sat = np.tanh(y * drive) / np.tanh(drive)
                y = y * (np.float32(1.0) - amt * np.float32(0.35)) + sat * (amt * np.float32(0.35))
                self._warmth_cur = w_end

            buf = np.ascontiguousarray(y.T, dtype=np.float32)
            out = self.eq_board(buf, src_rate, reset=False)
            y = np.ascontiguousarray(out.T, dtype=np.float32)

            # Smoothed Stereo Expand (anti-zipper)
            sw_end = self.stereo_width
            sw_start = self._stereo_cur
            if y.shape[1] == 2 and (abs(sw_end - 1.0) > 0.01 or abs(sw_start - 1.0) > 0.01):
                w = np.linspace(sw_start, sw_end, len(y), dtype=np.float32) if abs(sw_end - sw_start) > 1e-4 else np.float32(sw_end)
                mid = 0.5 * (y[:, 0] + y[:, 1])
                side = 0.5 * (y[:, 0] - y[:, 1]) * w
                y[:, 0] = mid + side
                y[:, 1] = mid - side
            self._stereo_cur = sw_end

            # Smoothed Balance (anti-zipper)
            b_end = self.balance
            b_start = self._balance_cur
            if y.shape[1] == 2 and (abs(b_end) > 0.01 or abs(b_start) > 0.01):
                bv = np.linspace(b_start, b_end, len(y), dtype=np.float32) if abs(b_end - b_start) > 1e-4 else np.float32(b_end)
                y[:, 0] *= np.clip(1.0 - bv, 0.0, 1.0)
                y[:, 1] *= np.clip(1.0 + bv, 0.0, 1.0)
            self._balance_cur = b_end

        # Resample to out_rate BEFORE the safety limiter (eliminates intersample peaks hitting hard np.clip!)
        if src_rate != self.out_rate:
            if self.resampler is not None:
                y = self.resampler.resample_chunk(
                    np.ascontiguousarray(y, dtype=np.float32),
                    last=src_eof,
                )
            elif len(y) > 0:
                y = self._linear_resample(y, src_rate, self.out_rate)

        if len(y) > 0 and self.lim_board is not None:
            lim_out = self.lim_board(np.ascontiguousarray(y.T, dtype=np.float32), self.out_rate, reset=False)
            y = np.ascontiguousarray(lim_out.T, dtype=np.float32)
            ceil = self.limiter_ceil
            peak = float(np.max(np.abs(y)))
            if peak > ceil:
                y *= np.float32(ceil / peak)
        return y

    def _process_and_push_chunk(self):
        if self.src is None or self._producer_eof:
            return False

        src = self.src
        src_rate = src.rate
        src_ch = src.channels
        tempo = self._sync_pedalboard(src_rate)

        chunk_out_frames = max(128, int(round(self.out_rate * CHUNK_SEC)))
        need_in = chunk_out_frames if src_rate == self.out_rate else max(128, int(round(chunk_out_frames * src_rate / self.out_rate)))

        cur_src_pos = src.tell() / float(max(1, src_rate))
        chunk, src_eof = self.tempo_proc.process(src.read, need_in, src_ch)
        chunk = self._adapt_channels(chunk, self.out_channels)

        y = np.zeros((0, self.out_channels), dtype=np.float32)
        if len(chunk) > 0 or src_eof:
            _t0 = time.perf_counter()
            y = self._apply_dsp_chain(chunk, src_rate, src_eof=src_eof)
            _dt_ms = (time.perf_counter() - _t0) * 1000.0
            self._dsp_last_ms = _dt_ms
            if _dt_ms > self._dsp_peak_ms:
                self._dsp_peak_ms = _dt_ms
            self._dsp_budget_ms = (chunk_out_frames / float(max(1, self.out_rate))) * 1000.0

        # Blend outgoing tail buffer for smooth matching-rate crossfades (150-300 ms)
        if len(y) > 0 and self._xfade_rem > 0 and self._xfade_buf is not None:
            done = self._xfade_total - self._xfade_rem
            k = min(len(y), self._xfade_rem, max(0, len(self._xfade_buf) - done))
            if k > 0:
                fi = np.linspace(done / float(max(1, self._xfade_total)), (done + k) / float(max(1, self._xfade_total)), k, dtype=np.float32)[:, None]
                fo = 1.0 - fi
                y[:k] = y[:k] * fi + self._xfade_buf[done:done + k] * fo
                self._xfade_rem -= k
            if self._xfade_rem <= 0 or k <= 0:
                self._xfade_buf = None
                self._xfade_rem = 0

        n_samp = len(y)
        if n_samp > 0:
            # Ensure timeline segment exists & stays synced if tempo changed
            with self._tl_lock:
                if not self._segments or self._segments[-1]["path"] != src.path:
                    self._segments.append({
                        "write_start": self._write_idx,
                        "path": src.path,
                        "dur": src.frames / float(max(1, src.rate)),
                        "tempo": tempo,
                        "start_sec": cur_src_pos,
                    })
                elif abs(self._segments[-1]["tempo"] - tempo) > 1e-4:
                    prev = self._segments[-1]
                    prev_elapsed = (self._write_idx - prev["write_start"]) / float(max(1, self.out_rate)) * prev["tempo"]
                    self._segments.append({
                        "write_start": self._write_idx,
                        "path": src.path,
                        "dur": src.frames / float(max(1, src.rate)),
                        "tempo": tempo,
                        "start_sec": prev["start_sec"] + prev_elapsed,
                    })

            # Apply smooth open/resume fade-in envelope
            if self._fade_in_rem > 0:
                k = min(n_samp, self._fade_in_rem)
                done = self._fade_in_total - self._fade_in_rem
                env = np.linspace(
                    done / float(max(1, self._fade_in_total)),
                    (done + k) / float(max(1, self._fade_in_total)),
                    k, dtype=np.float32,
                )[:, None]
                y[:k] *= env
                self._fade_in_rem -= k

            # Master volume (last gain stage, smooth ramp per ~10-12ms chunk)
            v_end = self._vol_target
            v_start = self._vol_cur
            if abs(v_end - v_start) > 1e-5:
                y *= np.linspace(v_start, v_end, n_samp, dtype=np.float32)[:, None]
                self._vol_cur = v_end
            elif abs(v_end - 1.0) > 1e-5:
                y *= np.float32(v_end)
                self._vol_cur = v_end
            else:
                self._vol_cur = 1.0

            # Hard clip -1.0..1.0 before dither/dtype conversion
            np.clip(y, -1.0, 1.0, out=y)

            # Write visualizer mono float32 + finished stream-dtype PCM into SPSC ring buffer
            vis_mono = y.mean(axis=1) if y.shape[1] > 1 else y[:, 0]
            pcm = self._to_stream_dtype(y)

            cap = self._ring_cap
            w = self._write_idx
            idx = w % cap
            first = cap - idx
            if n_samp <= first:
                self._ring[idx:idx + n_samp] = pcm
                self._vis_ring[idx:idx + n_samp] = vis_mono
            else:
                self._ring[idx:] = pcm[:first]
                self._vis_ring[idx:] = vis_mono[:first]
                rem = n_samp - first
                self._ring[:rem] = pcm[first:]
                self._vis_ring[:rem] = vis_mono[first:]
            self._write_idx = w + n_samp

        if src_eof:
            self._handle_source_eof()
        return True

    def _handle_source_eof(self):
        if self._next_src is None:
            self._producer_eof = True
            self._drain_on_eof = True
            return

        src2 = self._next_src
        rg2 = self._next_rg_db
        self._next_src = None
        self._next_rg_db = None

        # Decide whether next track needs a stream reopen (Follow mode rate mismatch)
        need_reopen = False
        if self.sample_rate_mode == "follow":
            if self.stream_exclusive:
                probe = self.probe_device(self.active_device_idx, force=False)
                sup = probe["rates"] if probe else PROBE_RATES
                next_r = select_target_rate(src2.rate, sup, self.out_rate, mode="follow")
                need_reopen = (next_r != self.out_rate)
            else:
                # Shared mode Follow: check if source rate matches current rate or if device accepts it differently
                if self.active_device_idx is not None:
                    info = sd.query_devices(int(self.active_device_idx))
                    sup = self._get_shared_supported_rates(self.active_device_idx, info)
                    next_r = select_target_rate(src2.rate, sup, info.get("default_samplerate", 48000), mode="follow")
                    need_reopen = (next_r != self.out_rate)
                else:
                    need_reopen = False

        if need_reopen:
            # Drain Track 1 cleanly to EOF -> fade -> reopen at new rate -> continue Track 2
            self._pending_rate_reopen = (src2, rg2)
            self._producer_eof = True
            self._drain_on_eof = True
            return

        # True gapless transition in ring buffer (Fixed mode never reopens; Follow with same rate never reopens!)
        try:
            self.src.close()
        except Exception:
            pass
        self.src = src2
        with self._src_meta_lock:
            self._src_path = src2.path
            self._src_rate = src2.rate
            self._src_channels = src2.channels
            self._src_frames = src2.frames
            self._src_ext = src2.ext
            self._src_subtype = src2.subtype
            self._src_dur = src2.frames / float(max(1, src2.rate))

        self.tempo_proc.reset()
        self.set_replaygain(rg2)
        self._init_resampler(src2.rate, self.out_rate, self.out_channels)
        self._sync_pedalboard(src2.rate)
        with self._tl_lock:
            self._segments.append({
                "write_start": self._write_idx,
                "path": src2.path,
                "dur": src2.frames / float(max(1, src2.rate)),
                "tempo": self.tempo_proc.tempo,
                "start_sec": 0.0,
            })
        self._producer_eof = False

    def _finish_pending_rate_reopen(self):
        pending = self._pending_rate_reopen
        if not pending:
            return
        src2, rg2 = pending
        self._pending_rate_reopen = None
        self._stream_transitioning = True
        try:
            self._close_stream_worker(fade_ms=35.0)
            if self.src is not None:
                try:
                    self.src.close()
                except Exception:
                    pass
            self.src = src2
            self._last_pos_sec = 0.0
            with self._src_meta_lock:
                self._src_path = src2.path
                self._src_rate = src2.rate
                self._src_channels = src2.channels
                self._src_frames = src2.frames
                self._src_ext = src2.ext
                self._src_subtype = src2.subtype
                self._src_dur = src2.frames / float(max(1, src2.rate))

            self.tempo_proc.reset()
            self.set_replaygain(rg2)
            self._sync_pedalboard(src2.rate)
            self.ended = False
            if self._open_stream_worker(src2.rate, src2.channels, autoplay=True):
                with self._tl_lock:
                    self._segments.append({
                        "write_start": 0,
                        "path": src2.path,
                        "dur": src2.frames / float(max(1, src2.rate)),
                        "tempo": self.tempo_proc.tempo,
                        "start_sec": 0.0,
                    })
                self._prefill_ring()
                self._paused_cb = False
                self._reported_track_path = src2.path
                self._ui_events.put(("gapless_reopened", src2.path))
            else:
                self.paused = True
                self._paused_cb = True
        finally:
            self._stream_transitioning = False

    def _prefill_ring(self):
        target_ms = max(PREBUF_MIN_MS, min(PREBUF_MAX_MS, int(self.prebuffer_ms)))
        target_frames = int(round((target_ms / 1000.0) * max(1, self.out_rate)))
        max_avail = self._ring_cap - max(2048, int(self.out_rate * 0.05))
        target_frames = min(target_frames, max_avail)
        while not self._shutdown and not self._producer_eof and (self._write_idx - self._read_idx) < target_frames:
            if not self._process_and_push_chunk():
                break

    def _close_system_eq_worker(self):
        s_in = self._sys_in_stream
        self._sys_in_stream = None
        if s_in is not None:
            try:
                s_in.stop()
            except Exception:
                pass
            try:
                s_in.close()
            except Exception:
                pass
        self._sys_eq_active = False
        self._sys_in_resampler = None
        self._sys_capture_name = ""
        self._sys_read_idx = 0
        self._sys_write_idx = 0
        self._sys_win_last_vol = None
        self._sys_win_last_mute = None
        try:
            self._sys_win_vol.close()
        except Exception:
            pass

    def _sys_in_callback(self, indata, frames, _time_info, _status):
        cap = self._sys_ring_cap
        w = self._sys_write_idx
        r = self._sys_read_idx
        # Bounded ring overflow protection (drop oldest audio if clock drifts ahead)
        if (w - r) + frames > cap - 256:
            self._sys_read_idx = w - max(0, cap // 4)
        idx = w % cap
        first = cap - idx
        src_data = indata[:, :2] if indata.shape[1] >= 2 else np.repeat(indata[:, :1], 2, axis=1)
        if frames <= first:
            self._sys_ring[idx:idx + frames] = src_data
        else:
            self._sys_ring[idx:] = src_data[:first]
            rem = frames - first
            self._sys_ring[:rem] = src_data[first:]
        self._sys_write_idx = w + frames

    def _open_system_eq_worker(self):
        self._stop_and_clear_sources()
        vb = detect_vb_cable()
        if not vb["installed"]:
            self._ui_events.put(("vb_cable_missing",))
            return False
        # Echo-loop prevention: refuse routing back into CABLE Input (including via System default)!
        eff_dev_name = str(self.device_label or "")
        if self.device is None:
            try:
                def_out = sd.default.device[1]
                if def_out is not None and int(def_out) >= 0:
                    eff_dev_name = str(sd.query_devices(int(def_out)).get("name", ""))
            except Exception:
                pass
        if (
            (self.device is not None and int(self.device) == int(vb["render_idx"]))
            or "cable input" in eff_dev_name.lower()
            or "cable in " in eff_dev_name.lower()
        ):
            self.last_error = "Select your real Headphones / DAC as Output Device (cannot route back to CABLE Input)."
            self._ui_events.put(("error", self.last_error))
            return False

        self._sys_in_rate = int(vb["capture_rate"] or 48000)
        self._sys_capture_name = vb["capture_name"]
        self._sys_ring_cap = max(48000, self._sys_in_rate)
        self._sys_ring = np.zeros((self._sys_ring_cap, 2), dtype=np.float32)
        self._sys_read_idx = 0
        self._sys_write_idx = 0
        self._sys_eq_active = True
        self._sync_pedalboard(self._sys_in_rate)

        if not self._open_stream_worker(self._sys_in_rate, 2, autoplay=True, low_latency=False):
            self._sys_eq_active = False
            self._sys_capture_name = ""
            return False

        in_opened = None
        in_err = None
        for in_bs in (256, 512, 0):
            s_in = None
            try:
                s_in = sd.InputStream(
                    samplerate=self._sys_in_rate,
                    channels=2,
                    dtype="float32",
                    blocksize=in_bs,
                    latency="low",
                    device=vb["capture_idx"],
                    callback=self._sys_in_callback,
                )
                s_in.start()
                in_opened = s_in
                break
            except Exception as exc:
                in_err = exc
                if s_in is not None:
                    try:
                        s_in.close()
                    except Exception:
                        pass
        if in_opened is None:
            self.last_error = _classify_portaudio_error(in_err or "Failed to open capture stream")
            self._log.error("VB-Cable capture open failed: %s", self.last_error)
            self._close_system_eq_worker()
            self._close_stream_worker(fade_ms=0.0)
            self._ui_events.put(("error", f"VB-Cable capture failed: {self.last_error}"))
            return False
        self._sys_in_stream = in_opened

        # Mirror Windows volume/mute changes on "CABLE Input" -> real output device in System-Wide EQ Mode
        try:
            if self._sys_win_vol.bind("CABLE Input"):
                self._sys_win_last_vol = self._sys_win_vol.get_scalar()
                self._sys_win_last_mute = self._sys_win_vol.get_mute()
            else:
                self._sys_win_last_vol = None
                self._sys_win_last_mute = None
        except Exception:
            self._sys_win_last_vol = None
            self._sys_win_last_mute = None
        self._sys_win_poll_ts = time.monotonic()

        # Pre-fill one target cushion of silence so the output callback never fires fake
        # startup underruns while VB-Cable delivers its first captured audio blocks.
        prefill_frames = max(256, int(round(self.out_rate * 0.045)))
        prefill_frames = min(prefill_frames, self._ring_cap - 256)
        np_dt = self._ring.dtype
        self._ring[:prefill_frames] = np.zeros((prefill_frames, self.out_channels), dtype=np_dt)
        self._vis_ring[:prefill_frames] = 0.0
        self._read_idx = 0
        self._write_idx = prefill_frames
        self._underrun_count = 0
        self._underrun_flag = False
        self._last_tuned_underrun = 0

        self.paused = False
        self._paused_cb = False
        self._set_gc_for_playback(True)
        self._log.info("System-Wide EQ Mode active: %s (%d Hz) -> %s (%d Hz)", self._sys_capture_name, self._sys_in_rate, self.opened_device_label, self.out_rate)
        self._ui_events.put(("system_eq_changed", True))
        return True

    def _process_system_eq_chunk(self):
        if not self._sys_eq_active or self._sys_in_stream is None:
            return False
        self._sync_pedalboard(self._sys_in_rate)
        r = self._sys_read_idx
        w = self._sys_write_idx
        avail = w - r
        chunk_frames = max(128, int(round(self._sys_in_rate * 0.010)))  # ~10 ms clean chunks
        if avail < chunk_frames:
            return False

        # Bounded watermark recovery for clock drift between VB-Cable & DAC clocks
        max_water = int(round(self._sys_in_rate * 0.060))
        if avail > max_water:
            r = w - int(round(self._sys_in_rate * (SYSEQ_TARGET_MS / 1000.0)))
            self._sys_read_idx = r

        cap = self._sys_ring_cap
        idx = r % cap
        first = cap - idx
        if chunk_frames <= first:
            chunk = self._sys_ring[idx:idx + chunk_frames].copy()
        else:
            rem = chunk_frames - first
            chunk = np.vstack((self._sys_ring[idx:], self._sys_ring[:rem]))
        self._sys_read_idx = r + chunk_frames

        _t0 = time.perf_counter()
        y = self._apply_dsp_chain(chunk, self._sys_in_rate, src_eof=False)
        _dt_ms = (time.perf_counter() - _t0) * 1000.0
        self._dsp_last_ms = _dt_ms
        if _dt_ms > self._dsp_peak_ms:
            self._dsp_peak_ms = _dt_ms
        self._dsp_budget_ms = (chunk_frames / float(max(1, self._sys_in_rate))) * 1000.0
        n_samp = len(y)
        if n_samp <= 0:
            return False

        v_end = self._vol_target
        v_start = self._vol_cur
        if abs(v_end - v_start) > 1e-5:
            y *= np.linspace(v_start, v_end, n_samp, dtype=np.float32)[:, None]
            self._vol_cur = v_end
        elif abs(v_end - 1.0) > 1e-5:
            y *= np.float32(v_end)
            self._vol_cur = v_end
        else:
            self._vol_cur = 1.0

        np.clip(y, -1.0, 1.0, out=y)
        vis_mono = y.mean(axis=1) if y.shape[1] > 1 else y[:, 0]
        pcm = self._to_stream_dtype(y)

        rcap = self._ring_cap
        rw = self._write_idx
        ridx = rw % rcap
        rfirst = rcap - ridx
        if n_samp <= rfirst:
            self._ring[ridx:ridx + n_samp] = pcm
            self._vis_ring[ridx:ridx + n_samp] = vis_mono
        else:
            self._ring[ridx:] = pcm[:rfirst]
            self._vis_ring[ridx:] = vis_mono[:rfirst]
            rrem = n_samp - rfirst
            self._ring[:rrem] = pcm[rfirst:]
            self._vis_ring[:rrem] = vis_mono[rfirst:]
        self._write_idx = rw + n_samp
        return True

    def _stop_and_clear_sources(self):
        self._close_system_eq_worker()
        self.paused = True
        self._paused_cb = True
        self.ended = False
        self._pending_rate_reopen = None
        self._set_gc_for_playback(False)
        self._close_stream_worker(fade_ms=35.0)
        for attr in ("src", "_next_src"):
            s = getattr(self, attr, None)
            setattr(self, attr, None)
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
        self._next_rg_db = None
        with self._src_meta_lock:
            self._src_path = ""
            self._src_dur = 0.0
        self._reported_track_path = ""
        self._last_pos_sec = 0.0
        self._reset_ring(48000, 2, "float32")
        self.tempo_proc.reset()

    def _exec_cmd(self, kind, p):
        self._stream_transitioning = True
        self._dead_poll_count = 0
        try:
            return self._exec_cmd_inner(kind, p)
        finally:
            self._stream_transitioning = False

    def _exec_cmd_inner(self, kind, p):
        if kind == "stop":
            self._stop_and_clear_sources()
            return True

        if kind == "set_system_eq":
            want = bool(p.get("enabled", False))
            if want:
                return self._open_system_eq_worker()
            self._close_system_eq_worker()
            self._stop_and_clear_sources()
            self._ui_events.put(("system_eq_changed", False))
            return True

        if kind == "load":
            path = p["path"]
            autoplay = bool(p.get("autoplay", True))
            start_pos = float(p.get("start_pos", 0.0))
            # Capture smooth matching-rate crossfade tail when switching active tracks
            xfade_tail = None
            prev_out_rate = self.out_rate
            if (
                autoplay and self.src is not None and not self.paused
                and not self._sys_eq_active and self.stream is not None
                and self.stream_dtype == "float32"
            ):
                tail_n = min(int(round(prev_out_rate * (CROSSFADE_MS / 1000.0))), max(0, self._write_idx - self._read_idx))
                if tail_n >= 256:
                    r0 = self._read_idx % self._ring_cap
                    if r0 + tail_n <= self._ring_cap:
                        xfade_tail = self._ring[r0:r0 + tail_n].copy()
                    else:
                        f1 = self._ring_cap - r0
                        xfade_tail = np.vstack((self._ring[r0:], self._ring[:tail_n - f1])).copy()
            self._stop_and_clear_sources()
            try:
                src = Source(path)
            except Exception as exc:
                self.last_error = sanitize_text(str(exc))
                self._log.error("Failed loading track: %s", self.last_error)
                self._ui_events.put(("load_failed", path, str(exc)))
                return False

            self.src = src
            self._reported_track_path = path
            dur = src.frames / float(max(1, src.rate))
            clamped = min(start_pos, max(0.0, dur - 0.5)) if (start_pos > 0.0 and dur > 0.0) else 0.0
            if clamped > 0.0:
                src.seek(clamped * src.rate)
            self._last_pos_sec = clamped

            with self._src_meta_lock:
                self._src_path = src.path
                self._src_rate = src.rate
                self._src_channels = src.channels
                self._src_frames = src.frames
                self._src_ext = src.ext
                self._src_subtype = src.subtype
                self._src_dur = dur

            self._sync_pedalboard(src.rate)
            self.paused = not autoplay
            if not self._open_stream_worker(src.rate, src.channels, autoplay=autoplay):
                self.paused = True
                self._paused_cb = True
                self._ui_events.put(("loaded", path, clamped, False))
                return False

            with self._tl_lock:
                self._segments.append({
                    "write_start": 0,
                    "path": path,
                    "dur": dur,
                    "tempo": self.tempo_proc.tempo,
                    "start_sec": clamped,
                })
            if autoplay and self._pending_halting_cmds == 0:
                if xfade_tail is not None and self.out_rate == prev_out_rate and self.out_channels == xfade_tail.shape[1]:
                    self._xfade_buf = xfade_tail
                    self._xfade_total = len(xfade_tail)
                    self._xfade_rem = len(xfade_tail)
                else:
                    self._xfade_buf = None
                    self._xfade_rem = 0
                self._prefill_ring()
                if self._pending_halting_cmds == 0:
                    self._set_gc_for_playback(True)
                    self._paused_cb = False
            else:
                self._paused_cb = True
            self._ui_events.put(("loaded", path, clamped, True))
            return True

        if kind == "play":
            if self.src is None:
                return False
            self.paused = False
            if self._producer_eof and (self._write_idx - self._read_idx) <= 0:
                self.src.seek(0)
                self._reset_ring(self.out_rate, self.out_channels, self.stream_dtype)
                self._init_resampler(self.src.rate, self.out_rate, self.out_channels)
            if self.stream is None:
                if not self._open_stream_worker(self.src.rate, self.src.channels, autoplay=True):
                    self.paused = True
                    return False
            self._begin_fade_in(40.0)
            self._prefill_ring()
            self._set_gc_for_playback(True)
            try:
                if self.stream is not None and not self.stream.active:
                    self.stream.start()
            except Exception as exc:
                self.last_error = _classify_portaudio_error(exc)
                self._log.error("stream.start failed on play: %s", self.last_error)
                if not self._open_stream_worker(self.src.rate, self.src.channels, autoplay=True):
                    self.paused = True
                    self._paused_cb = True
                    return False
                self._prefill_ring()
            self._ensure_writer_thread()
            self._paused_cb = False
            self._ui_events.put(("state_changed",))
            return True

        if kind == "pause":
            self.paused = True
            self._last_pos_sec = self.position()
            self._paused_cb = True
            self._set_gc_for_playback(False)
            self._ui_events.put(("state_changed",))
            return True

        if kind == "seek":
            if self.src is None:
                return False
            if self._next_src is not None:
                try:
                    self._next_src.close()
                except Exception:
                    pass
                self._next_src = None
                self._next_rg_db = None
            self._pending_rate_reopen = None

            was_playing = not self.paused
            self._paused_cb = True
            sec = max(0.0, min(self._src_dur or 0.0, float(p.get("seconds", 0.0))))
            self.src.seek(sec * self.src.rate)
            self._last_pos_sec = sec
            self.tempo_proc.reset()
            self._reset_ring(self.out_rate, self.out_channels, self.stream_dtype)
            self._init_resampler(self.src.rate, self.out_rate, self.out_channels)
            with self._tl_lock:
                self._segments.append({
                    "write_start": 0,
                    "path": self.src.path,
                    "dur": self._src_dur,
                    "tempo": self.tempo_proc.tempo,
                    "start_sec": sec,
                })
            if was_playing:
                self._begin_fade_in(20.0)
                self._prefill_ring()
                self._ensure_writer_thread()
                self._paused_cb = False
            self._ui_events.put(("state_changed",))
            return True

        if kind == "reopen":
            if self.src is None:
                return True
            was_playing = not self.paused
            cur_sec = self.position() if p.get("preserve_pos", True) else 0.0
            self._paused_cb = True
            self._close_stream_worker(fade_ms=35.0)
            self.src.seek(cur_sec * self.src.rate)
            self._last_pos_sec = cur_sec
            self.tempo_proc.reset()
            ok = self._open_stream_worker(self.src.rate, self.src.channels, autoplay=was_playing)
            if not ok:
                self.paused = True
                self._paused_cb = True
                return False
            with self._tl_lock:
                self._segments.append({
                    "write_start": 0,
                    "path": self.src.path,
                    "dur": self._src_dur,
                    "tempo": self.tempo_proc.tempo,
                    "start_sec": cur_sec,
                })
            if was_playing and self._pending_halting_cmds == 0:
                self._begin_fade_in(40.0)
                self._prefill_ring()
                self._ensure_writer_thread()
                if self._pending_halting_cmds == 0:
                    self._paused_cb = False
            self._ui_events.put(("state_changed",))
            return True

        if kind == "refresh_devices":
            saved_lbl = p.get("saved_label") or self.device_label
            was_playing = (self.src is not None and not self.paused)
            cur_sec = self.position() if self.src is not None else 0.0
            self._paused_cb = True
            self.paused = True
            # Pause producer, stop & close ALL streams BEFORE re-initializing PortAudio
            self._close_stream_worker(fade_ms=35.0)
            try:
                sd._terminate()
                sd._initialize()
            except Exception as exc:
                self._log.error("PortAudio re-initialize failed: %s", sanitize_text(str(exc)))

            info_list = output_devices_info()
            dev_idx, matched_label, is_w = resolve_saved_device(saved_lbl, info_list)
            self.device = dev_idx
            self.device_label = matched_label
            if not is_w:
                self.wasapi_exclusive = False
            self.probe_all_wasapi(force=True)

            if self.src is not None:
                self.src.seek(cur_sec * self.src.rate)
                self._last_pos_sec = cur_sec
                self.tempo_proc.reset()
                ok = self._open_stream_worker(self.src.rate, self.src.channels, autoplay=was_playing)
                if ok:
                    with self._tl_lock:
                        self._segments.append({
                            "write_start": 0,
                            "path": self.src.path,
                            "dur": self._src_dur,
                            "tempo": self.tempo_proc.tempo,
                            "start_sec": cur_sec,
                        })
                    if was_playing:
                        self.paused = False
                        self._begin_fade_in(40.0)
                        self._prefill_ring()
                        self._ensure_writer_thread()
                        self._paused_cb = False

            self._ui_events.put(("devices_refreshed", matched_label, info_list))
            return True

        if kind == "stage_next":
            src2 = p.get("src2")
            rg2 = p.get("rg_db")
            if self._next_src is not None and self._next_src is not src2:
                try:
                    self._next_src.close()
                except Exception:
                    pass
            self._next_src = src2
            self._next_rg_db = rg2
            return True

        if kind == "clear_next":
            if self._next_src is not None:
                try:
                    self._next_src.close()
                except Exception:
                    pass
                self._next_src = None
            self._next_rg_db = None
            self._pending_rate_reopen = None
            return True

        if kind == "stream_died":
            self.paused = True
            self._paused_cb = True
            self._close_stream_worker(fade_ms=0.0)
            self.last_error = "Audio device disconnected or stopped responding."
            self._log.error("Audio stream stopped unexpectedly (DAC unplugged?).")
            self._ui_events.put(("error", self.last_error))
            return True

        return False

    def _producer_loop(self):
        # PortAudio WASAPI requires COM initialized on the thread that opens/starts streams.
        # COINIT_MULTITHREADED (0) matches dvc_win.py so DVC & PortAudio share one apartment.
        import sys as _sys
        com_hr = None
        if _sys.platform == "win32":
            try:
                import ctypes
                com_hr = ctypes.windll.ole32.CoInitializeEx(None, 0)
            except Exception:
                com_hr = None
        try:
            self._producer_loop_body()
        finally:
            if _sys.platform == "win32" and com_hr in (0, 1):
                try:
                    import ctypes
                    ctypes.windll.ole32.CoUninitialize()
                except Exception:
                    pass

    def _producer_loop_body(self):
        while not self._shutdown:
            # Drain any pending lifecycle/seek commands first
            processed_cmd = False
            while True:
                try:
                    kind, payload, done, res = self._cmd_queue.get_nowait()
                except queue.Empty:
                    break
                processed_cmd = True
                if kind in self._HALTING_CMDS:
                    with self._cmd_count_lock:
                        self._pending_halting_cmds = max(0, self._pending_halting_cmds - 1)
                try:
                    ok = self._exec_cmd(kind, payload)
                    res["ok"] = ok
                except Exception as exc:
                    res["ok"] = False
                    self.last_error = sanitize_text(str(exc))
                    self._log.exception("Producer command '%s' failed", kind)
                finally:
                    if done is not None:
                        done.set()

            # Check underrun auto-tuning
            if self._underrun_flag:
                self._underrun_flag = False
                if self._underrun_count > self._last_tuned_underrun:
                    self._last_tuned_underrun = self._underrun_count
                    if self.prebuffer_ms < PREBUF_MAX_MS:
                        self.prebuffer_ms = min(PREBUF_MAX_MS, self.prebuffer_ms + 100)
                        self._log.warning(
                            "Audio underrun #%d detected -> raised pre-buffer target to %d ms",
                            self._underrun_count, self.prebuffer_ms,
                        )
                    self._ui_events.put(("state_changed",))

            # Handle Follow-mode seamless track transition when next track needed a new sample rate
            if self._pending_rate_reopen and self.ended:
                self._finish_pending_rate_reopen()

            # System-Wide EQ Mode low-latency live loop (20-40 ms target)
            if self._sys_eq_active and not self.paused:
                now_sv = time.monotonic()
                if (now_sv - self._sys_win_poll_ts) >= 0.06 and self._sys_win_vol.available:
                    self._sys_win_poll_ts = now_sv
                    win_v = self._sys_win_vol.get_scalar()
                    if win_v is not None:
                        if self._sys_win_last_vol is None:
                            self._sys_win_last_vol = win_v
                        elif abs(win_v - self._sys_win_last_vol) >= 0.004:
                            self._sys_win_last_vol = win_v
                            new_pct = max(0, min(100, int(round(win_v * 100.0))))
                            self.volume_pct = new_pct
                            self._apply_volume_state(push_dvc=True)
                    win_m = self._sys_win_vol.get_mute()
                    if win_m is not None:
                        if self._sys_win_last_mute is None:
                            self._sys_win_last_mute = win_m
                        elif win_m != self._sys_win_last_mute:
                            self._sys_win_last_mute = win_m
                            self.set_muted(win_m)
                target_frames = int(round((SYSEQ_TARGET_MS / 1000.0) * max(1, self.out_rate)))
                avail = self._write_idx - self._read_idx
                if avail < target_frames and self._process_system_eq_chunk():
                    continue
                self._wake.clear()
                if not processed_cmd:
                    self._wake.wait(timeout=0.004)
                continue

            # Fill ring buffer when active (local playback)
            if self.src is not None and not self.paused and not self._producer_eof:
                target_ms = max(PREBUF_MIN_MS, min(PREBUF_MAX_MS, int(self.prebuffer_ms)))
                target_frames = int(round((target_ms / 1000.0) * max(1, self.out_rate)))
                max_avail = self._ring_cap - max(2048, int(self.out_rate * 0.05))
                target_frames = min(target_frames, max_avail)
                avail = self._write_idx - self._read_idx
                if avail < target_frames:
                    self._process_and_push_chunk()
                    continue

            self._wake.clear()
            if not processed_cmd:
                self._wake.wait(timeout=0.008)
