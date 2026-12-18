import os
import re
import threading
import numpy as np
import sounddevice as sd
import soundfile as sf
from pedalboard import Pedalboard, Gain, PeakFilter, LowShelfFilter, HighShelfFilter, Limiter

try:
    import miniaudio  # M4A / AAC / MP4 decoding (must import before PySide6)
except Exception:
    miniaudio = None

try:
    import soxr       # High-quality streaming resampler (must import before PySide6)
except Exception:
    soxr = None

HAS_SOXR = soxr is not None
BLOCK = 2048  # Balanced block size to prevent underrun crackling on older CPUs
_BIT_RE = re.compile(r"(?<!\d)(8|16|24|32|64)(?!\d)")


def output_devices():
    """Return list of (device_index, 'Name  [HostAPI]') for all output devices."""
    out = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_output_channels"] > 0:
            api = sd.query_hostapis(d["hostapi"])["name"]
            out.append((i, f"{d['name']}  [{api}]"))
    return out


def default_wasapi_output_index():
    """Return Windows' default WASAPI output device index (e.g. active 3.5mm/DAC), or None."""
    try:
        for h_idx, h in enumerate(sd.query_hostapis()):
            if "WASAPI" in h.get("name", "").upper():
                dev = h.get("default_output_device", -1)
                if dev is not None and dev >= 0:
                    return int(dev)
        for i, d in enumerate(sd.query_devices()):
            if d["max_output_channels"] > 0:
                if "WASAPI" in sd.query_hostapis(d["hostapi"])["name"].upper():
                    return int(i)
    except Exception:
        pass
    return None


def find_wasapi_counterpart(device_idx):
    """Map System default or MME/DirectSound device to its matching Windows WASAPI endpoint."""
    if device_idx is None:
        return default_wasapi_output_index()
    try:
        info = sd.query_devices(device_idx)
        api = sd.query_hostapis(info["hostapi"])["name"].upper()
        if "WASAPI" in api:
            return int(device_idx)
        target_name = info.get("name", "").strip().lower()
        for i, d in enumerate(sd.query_devices()):
            if d["max_output_channels"] > 0:
                hname = sd.query_hostapis(d["hostapi"])["name"].upper()
                if "WASAPI" in hname and d.get("name", "").strip().lower() == target_name:
                    return int(i)
    except Exception:
        pass
    return default_wasapi_output_index()


def has_wasapi_support():
    return default_wasapi_output_index() is not None


def device_host_api(device_idx=None):
    try:
        idx = sd.default.device[1] if device_idx is None else device_idx
        if idx is None or idx < 0:
            return ""
        info = sd.query_devices(idx)
        return sd.query_hostapis(info["hostapi"])["name"]
    except Exception:
        return ""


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
            self.rate, self.channels, self.frames = self.sf.samplerate, self.sf.channels, self.sf.frames
            self.subtype = self.sf.subtype or ""
        except Exception:
            if miniaudio is None:
                raise
            d = miniaudio.decode_file(path, output_format=miniaudio.SampleFormat.FLOAT32)
            self.data = np.array(d.samples, dtype="float32").reshape(-1, d.nchannels)
            self.rate, self.channels, self.frames = d.sample_rate, d.nchannels, len(self.data)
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
            self.sf.close()
            self.sf = None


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

        if self.in_buf is None:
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
    """Thread-safe 32-bit float audio player with SoxR FIFO, WASAPI Exclusive, and gapless swap."""
    VIS_N = 1024

    def __init__(self, initial_bands, initial_q):
        self.rg_gain = Gain(gain_db=0.0)
        self.rg_db_applied = None
        self.preamp = Gain(gain_db=0.0)
        self.bass_shelf = LowShelfFilter(cutoff_frequency_hz=90.0, gain_db=0.0, q=0.707)
        self.treble_shelf = HighShelfFilter(cutoff_frequency_hz=8000.0, gain_db=0.0, q=0.707)
        self.limiter = Limiter(threshold_db=-1.0, release_ms=45.0)
        self.limiter_on = True
        self.limiter_ceil = float(10.0 ** (-1.0 / 20.0))
        self.stereo_width = 1.0
        self.balance = 0.0
        self.volume_pct = 100
        self._vol_target = 1.0
        self._vol_cur = 1.0

        self.filters = []
        self.eq_board = Pedalboard([self.rg_gain, self.preamp])
        self.lim_board = Pedalboard([self.limiter])
        self.tempo_proc = TempoProcessor()

        self.src = None
        self._next_src = None
        self._next_rg_db = None
        self._retired_srcs = []
        self._gapless_pending_rg = None
        self._gapless_swapped_path = None
        self.stream = None
        self.device = None
        self.active_device_idx = None
        self.wasapi_exclusive = False
        self.stream_exclusive = False
        self.exclusive_fallback = False
        self.stream_api = ""
        self.out_rate = 48000
        self.out_channels = 2
        self.resampler = None
        self._fifo = np.zeros((0, 2), dtype=np.float32)
        self._eof_reached = False
        self.board_lock = threading.Lock()
        self.src_lock = threading.Lock()
        self.vis_lock = threading.Lock()
        self.vis_buf = np.zeros(self.VIS_N, dtype=np.float32)
        self.vis_capture = False
        self.paused = True
        self.ended = False

        self.set_bands(initial_bands, initial_q, [0.0] * len(initial_bands))

    def _rebuild_board_locked(self):
        self.eq_board = Pedalboard([self.rg_gain, self.preamp, self.bass_shelf, *self.filters, self.treble_shelf])
        self.lim_board = Pedalboard([self.limiter]) if self.limiter_on else None

    def set_bands(self, freqs, q, gains):
        with self.board_lock:
            self.filters = [PeakFilter(cutoff_frequency_hz=f, gain_db=g, q=q)
                            for f, g in zip(freqs, gains)]
            self._rebuild_board_locked()

    def set_band(self, i, db):
        with self.board_lock:
            if i < len(self.filters):
                self.filters[i].gain_db = db

    def set_preamp(self, db):
        with self.board_lock:
            self.preamp.gain_db = db

    def set_replaygain(self, db):
        with self.board_lock:
            if db is None:
                self.rg_db_applied = None
                self.rg_gain.gain_db = 0.0
            else:
                self.rg_db_applied = float(db)
                self.rg_gain.gain_db = float(db)

    def set_bass(self, db):
        with self.board_lock:
            self.bass_shelf.gain_db = db

    def set_treble(self, db):
        with self.board_lock:
            self.treble_shelf.gain_db = db

    def set_stereo(self, pct):
        self.stereo_width = max(0.0, min(2.0, float(pct) / 100.0))

    def set_balance(self, pct):
        self.balance = max(-1.0, min(1.0, float(pct) / 100.0))

    def set_tempo(self, speed):
        self.tempo_proc.set_tempo(speed)

    def set_volume(self, pct):
        v = max(0, min(100, int(round(float(pct)))))
        self.volume_pct = v
        self._vol_target = (v / 100.0) ** 2

    def set_limiter(self, enabled, db):
        with self.board_lock:
            changed = (self.limiter_on != bool(enabled))
            self.limiter_on = bool(enabled)
            self.limiter.threshold_db = float(db)
            self.limiter_ceil = float(10.0 ** (float(db) / 20.0))
            if changed:
                self._rebuild_board_locked()

    def snapshot_vis(self):
        with self.vis_lock:
            return self.vis_buf.copy(), self.out_rate

    def stage_next(self, src2, rg_db):
        compatible = False
        stale = None
        with self.src_lock:
            if (self.src is not None and src2 is not None
                    and src2.rate == self.src.rate
                    and src2.channels == self.src.channels):
                stale = self._next_src
                self._next_src = src2
                self._next_rg_db = rg_db
                compatible = True
        if stale is not None:
            stale.close()
        if not compatible and src2 is not None:
            src2.close()
        return compatible

    def clear_next(self):
        with self.src_lock:
            nxt = self._next_src
            self._next_src = None
            self._next_rg_db = None
            self._gapless_swapped_path = None
        if nxt is not None:
            nxt.close()

    def consume_gapless_swapped(self):
        with self.src_lock:
            path = self._gapless_swapped_path
            self._gapless_swapped_path = None
            retired = self._retired_srcs
            self._retired_srcs = []
        for s in retired:
            try:
                s.close()
            except Exception:
                pass
        return path

    def load(self, path):
        self.stop()
        src = Source(path)
        with self.src_lock:
            self.src = src
            self.ended = False
            self._gapless_swapped_path = None
            self._gapless_pending_rg = None
            self.tempo_proc.reset()
        self.open_stream()

    def _close_stream(self):
        if self.stream is not None:
            try:
                self.stream.stop()
            except Exception:
                pass
            try:
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def _init_resampler_locked(self):
        if self.src is not None and self.src.rate != self.out_rate and soxr is not None:
            self.resampler = soxr.ResampleStream(
                self.src.rate, self.out_rate, self.out_channels,
                dtype="float32", quality="HQ",
            )
        else:
            self.resampler = None
        self._fifo = np.zeros((0, max(1, self.out_channels)), dtype=np.float32)
        self._eof_reached = False

    def _try_open_stream(self, dev_idx, rate, channels, blk, extra=None):
        s = sd.OutputStream(
            samplerate=rate, channels=channels, dtype="float32",
            blocksize=blk, device=dev_idx,
            extra_settings=extra, callback=self._callback,
        )
        return s

    def open_stream(self):
        self._close_stream()
        with self.src_lock:
            if self.src is None:
                return
            rate, channels = self.src.rate, self.src.channels
        with self.board_lock:
            self.eq_board.reset()
            if self.lim_board is not None:
                self.lim_board.reset()

        want_excl = bool(self.wasapi_exclusive)
        opened = None
        used_dev = self.device
        out_r, out_c = rate, channels
        excl_active = False

        if want_excl:
            wasapi_dev = find_wasapi_counterpart(self.device)
            if wasapi_dev is not None:
                info_w = sd.query_devices(wasapi_dev)
                w_rate = int(info_w.get("default_samplerate", 48000))
                w_ch = min(channels, max(1, int(info_w.get("max_output_channels", 2))))
                try:
                    wasapi_extra = sd.WasapiSettings(exclusive=True)
                except Exception:
                    wasapi_extra = None
                if wasapi_extra is not None:
                    for tr_r, tr_c, tr_blk in (
                        (rate, channels, BLOCK),
                        (rate, channels, 0),
                        (w_rate, w_ch, BLOCK),
                        (w_rate, w_ch, 0),
                    ):
                        try:
                            opened = self._try_open_stream(wasapi_dev, tr_r, tr_c, tr_blk, extra=wasapi_extra)
                            used_dev = wasapi_dev
                            out_r, out_c = tr_r, tr_c
                            excl_active = True
                            break
                        except Exception:
                            opened = None

        if opened is None:
            # Prefer WASAPI shared counterpart if exclusive failed on WASAPI endpoint
            shared_dev = find_wasapi_counterpart(self.device) if want_excl else self.device
            if shared_dev is None:
                shared_dev = self.device
            idx = sd.default.device[1] if shared_dev is None else shared_dev
            info = sd.query_devices(idx)
            fallback_rate = int(info.get("default_samplerate", 48000))
            fallback_ch = min(channels, max(1, int(info.get("max_output_channels", 2))))
            try:
                opened = self._try_open_stream(shared_dev, rate, channels, BLOCK, extra=None)
                used_dev = shared_dev
                out_r, out_c = rate, channels
            except Exception:
                opened = self._try_open_stream(shared_dev, fallback_rate, fallback_ch, BLOCK, extra=None)
                used_dev = shared_dev
                out_r, out_c = fallback_rate, fallback_ch

        self.stream = opened
        self.active_device_idx = used_dev
        self.out_rate = out_r
        self.out_channels = out_c
        self.stream_api = device_host_api(used_dev)
        self.stream_exclusive = excl_active
        self.exclusive_fallback = bool(want_excl and not excl_active)

        with self.src_lock:
            self._init_resampler_locked()

    def _reopen_preserving_pos(self):
        if self.src is None:
            return
        was_paused = self.paused
        cur_pos = self.position()
        self.paused = True
        self.open_stream()
        self.seek(cur_pos)
        self.paused = was_paused
        if not was_paused and self.stream is not None:
            self.stream.start()

    def switch_device(self, device):
        self.device = device
        self._reopen_preserving_pos()

    def set_wasapi_exclusive(self, enabled):
        self.wasapi_exclusive = bool(enabled)
        self._reopen_preserving_pos()

    @staticmethod
    def _adapt_channels(data, dst_ch):
        if len(data) == 0:
            return np.zeros((0, dst_ch), dtype=np.float32)
        if data.shape[1] == dst_ch:
            return data
        if data.shape[1] == 1 and dst_ch == 2:
            return np.repeat(data, 2, axis=1)
        if data.shape[1] > dst_ch:
            return data[:, :dst_ch]
        pad = np.zeros((len(data), dst_ch), dtype=np.float32)
        pad[:, :data.shape[1]] = data
        return pad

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

    def _callback(self, outdata, frames, time_info, status):
        if self.paused:
            outdata[:] = 0
            return
        if not self.src_lock.acquire(blocking=False):
            outdata[:] = 0
            return
        try:
            if self.src is None:
                outdata[:] = 0
                return
            src_rate = self.src.rate
            src_ch = self.src.channels
            chunks = [self._fifo] if len(self._fifo) > 0 else []
            fifo_len = len(self._fifo)

            while fifo_len < frames and not self._eof_reached:
                need = frames if src_rate == self.out_rate else max(512, int(round(frames * src_rate / self.out_rate)))
                chunk, src_eof = self.tempo_proc.process(self.src.read, need, src_ch)
                swapping = False
                if src_eof and (self._next_src is not None
                                and self._next_src.rate == src_rate
                                and self._next_src.channels == src_ch):
                    self._retired_srcs.append(self.src)
                    self.src = self._next_src
                    self._next_src = None
                    self._gapless_pending_rg = (True, self._next_rg_db)
                    self._next_rg_db = None
                    self._gapless_swapped_path = self.src.path
                    swapping = True

                chunk = self._adapt_channels(chunk, self.out_channels)
                if src_rate != self.out_rate:
                    if self.resampler is not None:
                        chunk = self.resampler.resample_chunk(
                            np.ascontiguousarray(chunk, dtype=np.float32),
                            last=(src_eof and not swapping),
                        )
                    elif len(chunk) > 0:
                        chunk = self._linear_resample(chunk, src_rate, self.out_rate)
                if len(chunk) > 0:
                    chunks.append(chunk)
                    fifo_len += len(chunk)
                if src_eof and not swapping:
                    self._eof_reached = True

            if len(chunks) > 1:
                full = np.concatenate(chunks, axis=0)
            elif len(chunks) == 1:
                full = chunks[0]
            else:
                full = np.zeros((0, self.out_channels), dtype=np.float32)

            take = min(frames, len(full))
            data = full[:take]
            self._fifo = full[take:]
            done_eof = bool(self._eof_reached and len(self._fifo) == 0)
        finally:
            self.src_lock.release()

        if take > 0:
            outdata[:take] = self._process(data, self.out_rate)
        if take < frames:
            outdata[take:] = 0
        if done_eof:
            self.ended = True
            raise sd.CallbackStop

    def _process(self, data, rate):
        buf = np.ascontiguousarray(data.T, dtype=np.float32)
        with self.board_lock:
            pending_rg = self._gapless_pending_rg
            if pending_rg is not None:
                self._gapless_pending_rg = None
                _, rg_val = pending_rg
                if rg_val is None:
                    self.rg_db_applied = None
                    self.rg_gain.gain_db = 0.0
                else:
                    self.rg_db_applied = float(rg_val)
                    self.rg_gain.gain_db = float(rg_val)
            out = self.eq_board(buf, rate, reset=False)
            lim_board = self.lim_board
            lim_on = self.limiter_on
            ceil = self.limiter_ceil

        y = np.ascontiguousarray(out.T, dtype=np.float32)

        w = self.stereo_width
        if y.shape[1] == 2 and abs(w - 1.0) > 0.01:
            mid = 0.5 * (y[:, 0] + y[:, 1])
            side = 0.5 * (y[:, 0] - y[:, 1]) * w
            y[:, 0] = mid + side
            y[:, 1] = mid - side

        bal = self.balance
        if y.shape[1] == 2 and abs(bal) > 0.01:
            if bal > 0:
                y[:, 0] *= (1.0 - bal)
            else:
                y[:, 1] *= (1.0 + bal)

        if lim_on and lim_board is not None:
            with self.board_lock:
                lim_out = lim_board(np.ascontiguousarray(y.T, dtype=np.float32), rate, reset=False)
            y = np.ascontiguousarray(lim_out.T, dtype=np.float32)
            peak = float(np.max(np.abs(y))) if len(y) > 0 else 0.0
            if peak > ceil:
                y *= np.float32(ceil / peak)

        # Master volume is the very last DSP stage with smooth per-block ramp
        v_end = self._vol_target
        v_start = self._vol_cur
        n_samp = len(y)
        if n_samp > 0:
            if abs(v_end - v_start) > 1e-5:
                y *= np.linspace(v_start, v_end, n_samp, dtype=np.float32)[:, None]
                self._vol_cur = v_end
            elif abs(v_end - 1.0) > 1e-5:
                y *= np.float32(v_end)
                self._vol_cur = v_end
            else:
                self._vol_cur = 1.0

        if self.vis_capture and len(y) > 0 and self.vis_lock.acquire(blocking=False):
            try:
                mono = y.mean(axis=1) if y.shape[1] > 1 else y[:, 0]
                m = len(mono)
                if m >= self.VIS_N:
                    self.vis_buf[:] = mono[-self.VIS_N:]
                else:
                    self.vis_buf[:-m] = self.vis_buf[m:]
                    self.vis_buf[-m:] = mono
            finally:
                self.vis_lock.release()

        return y

    def consume_ended(self):
        if self.ended and (self.stream is None or not self.stream.active):
            self.ended = False
            return True
        return False

    def play(self):
        self.paused = False
        if self.stream and not self.stream.active:
            self.stream.start()

    def pause(self):
        self.paused = True

    def is_playing(self):
        return self.src is not None and not self.paused

    def position(self):
        src = self.src
        if not src:
            return 0.0
        buffered = (len(self._fifo) / self.out_rate) if self.out_rate else 0.0
        return max(0.0, (src.tell() / src.rate) - buffered)

    def duration(self):
        src = self.src
        return src.frames / src.rate if src else 0.0

    def seek(self, seconds):
        nxt = None
        with self.src_lock:
            nxt = self._next_src
            self._next_src = None
            self._next_rg_db = None
            self._gapless_swapped_path = None
            self._gapless_pending_rg = None
            if self.src is not None:
                self.src.seek(seconds * self.src.rate)
            self.tempo_proc.reset()
            self._init_resampler_locked()
        if nxt is not None:
            try:
                nxt.close()
            except Exception:
                pass
        with self.board_lock:
            self.eq_board.reset()
            if self.lim_board is not None:
                self.lim_board.reset()

    def stop(self):
        self.paused = True
        self.ended = False
        self._close_stream()
        with self.vis_lock:
            self.vis_buf.fill(0.0)
        with self.src_lock:
            cur = self.src
            nxt = self._next_src
            retired = self._retired_srcs
            self.src = None
            self._next_src = None
            self._next_rg_db = None
            self._retired_srcs = []
            self._gapless_pending_rg = None
            self._gapless_swapped_path = None
            self.resampler = None
            self._fifo = np.zeros((0, 2), dtype=np.float32)
            self._eof_reached = False
            self.tempo_proc.reset()
        for s in [cur, nxt, *retired]:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass

    def signal_path_info(self, tag_bits=None):
        src = self.src
        if src is None:
            return "", False
        bd = src.bit_depth(tag_bits)
        src_seg = f"{src.ext} {bd} / {src.rate / 1000:g} kHz" if bd else f"{src.ext} / {src.rate / 1000:g} kHz"
        segs = [src_seg]
        if self.rg_db_applied is not None:
            segs.append(f"RG {self.rg_db_applied:+.1f} dB")
        resampled = (src.rate != self.out_rate)
        if resampled:
            eng = "SoxR" if self.resampler is not None else "Linear"
            segs.append(f"{eng} {self.out_rate / 1000:g} kHz")
        segs.append("32-bit Float DSP")
        api_u = (self.stream_api or "").upper()
        if self.stream_exclusive:
            out_seg = "WASAPI Exclusive"
        elif self.exclusive_fallback:
            out_seg = "WASAPI Shared (Fallback)"
        elif "WASAPI" in api_u:
            out_seg = "WASAPI Shared"
        elif self.stream_api:
            out_seg = self.stream_api
        else:
            out_seg = "System Output"
        segs.append(out_seg)
        return " \u203a ".join(segs), bool(resampled or self.exclusive_fallback)
