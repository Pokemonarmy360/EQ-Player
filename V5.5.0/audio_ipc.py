"""Multiprocessing audio-engine isolation with SharedMemory, Windows Job Object, and 1ms timer precision.

Keeps pedalboard / sounddevice / soxr / PortAudio callbacks in a separate OS process
(dedicated GIL) so PySide6 UI repaints, SQLite, and image decoding never jitter audio.
"""

import ctypes
import ctypes.wintypes
import json
import multiprocessing as mp
from multiprocessing import shared_memory
import os
import queue
import struct
import sys
import threading
import time
import numpy as np

# Fixed ~74 KB SharedMemory layout (no locks, no pipe blocking)
# Header (128 bytes):
#   d position, d duration, i out_rate, i vis_rate,
#   i is_playing, i paused, i ended, i stream_dead,
#   i underrun_count, i prebuffer_ms, f stream_latency_ms,
#   i sys_eq_active, i dvc_active, i gc_paused, i timer_1ms, i seq
_HDR_FMT = "<ddiiiiiiii fiiiii".replace(" ", "")
_HDR_SIZE = struct.calcsize(_HDR_FMT)  # 76 bytes, padded to 128
_HDR_PAD = 128
_VIS_SAMPLES = 2048
_VIS_OFFSET = _HDR_PAD
_VIS_BYTES = _VIS_SAMPLES * 4  # 8192 bytes (float32)
_META_OFFSET = _VIS_OFFSET + _VIS_BYTES
_META_MAX_BYTES = 65536  # 64 KB so probed device lists + diagnostics NEVER truncate JSON!
_SHM_SIZE = _META_OFFSET + _META_MAX_BYTES  # 73,856 bytes


def _is_pid_alive(pid):
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return False
            try:
                code = ctypes.c_ulong(0)
                if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return int(code.value) == STILL_ACTIVE
                return False
            finally:
                k32.CloseHandle(h)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _attach_job_object(child_pid):
    """Attach child audio process to a Windows Job Object with KILL_ON_JOB_CLOSE."""
    if sys.platform != "win32" or not child_pid:
        return None
    try:
        k32 = ctypes.windll.kernel32
        JobObjectExtendedLimitInformation = 9
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        PROCESS_ALL_ACCESS = 0x001F0FFF

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class _BASIC_LIMIT(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", ctypes.c_ulong),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_ulong),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_ulong),
                ("SchedulingClass", ctypes.c_ulong),
            ]

        class _EXT_LIMIT(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BASIC_LIMIT),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.OpenProcess.restype = ctypes.c_void_p
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _EXT_LIMIT()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info))
        proc_h = k32.OpenProcess(PROCESS_ALL_ACCESS, False, int(child_pid))
        if proc_h:
            try:
                k32.AssignProcessToJobObject(job, proc_h)
            finally:
                k32.CloseHandle(proc_h)
        return job
    except Exception:
        return None


def _boost_audio_process_priority():
    timer_ok = False
    if sys.platform == "win32":
        try:
            # 1 ms multimedia timer precision for rock-solid WASAPI ring buffer timing
            res = ctypes.windll.winmm.timeBeginPeriod(1)
            timer_ok = (res == 0)
        except Exception:
            pass
        try:
            ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
            k32 = ctypes.windll.kernel32
            k32.SetPriorityClass(k32.GetCurrentProcess(), ABOVE_NORMAL_PRIORITY_CLASS)
        except Exception:
            pass
    return timer_ok


def _audio_worker_main(shm_name, cmd_q, evt_q, parent_pid, initial_bands, initial_q):
    """Entry point for the isolated child audio OS process."""
    timer_1ms = _boost_audio_process_priority()
    shm = shared_memory.SharedMemory(name=shm_name)
    buf = shm.buf
    vis_view = np.frombuffer(buf, dtype=np.float32, count=_VIS_SAMPLES, offset=_VIS_OFFSET)

    # Import heavy audio libraries ONLY inside the child process (keeps GUI startup lean!)
    from audio_engine import Player, output_devices_info

    player = Player(initial_bands, initial_q)
    seq = 0
    meta_seq = 0
    last_diag_ts = 0.0
    last_parent_chk = time.monotonic()

    def _write_meta(obj):
        nonlocal meta_seq
        try:
            max_payload = _META_MAX_BYTES - 8
            raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
            # Never slice JSON mid-string; shed bulky optional lists first if ever over budget.
            if len(raw) > max_payload:
                trimmed = dict(obj)
                if isinstance(trimmed.get("diag"), dict):
                    td = dict(trimmed["diag"])
                    td["devices"] = []
                    trimmed["diag"] = td
                raw = json.dumps(trimmed, separators=(",", ":")).encode("utf-8")
            if len(raw) > max_payload:
                trimmed["probed_rates"] = {}
                if isinstance(trimmed.get("diag"), dict):
                    td = dict(trimmed["diag"])
                    td["probe_cache"] = {}
                    trimmed["diag"] = td
                raw = json.dumps(trimmed, separators=(",", ":")).encode("utf-8")
            if len(raw) > max_payload:
                return
            # Odd sequence while writing, even sequence once complete (lock-free torn-read guard).
            meta_seq = (meta_seq + 1) | 1
            struct.pack_into("<II", buf, _META_OFFSET, meta_seq & 0xFFFFFFFF, 0)
            buf[_META_OFFSET + 8:_META_OFFSET + 8 + len(raw)] = raw
            meta_seq = (meta_seq + 1) & 0xFFFFFFFE
            struct.pack_into("<II", buf, _META_OFFSET, meta_seq, len(raw))
        except Exception:
            pass

    def _publish(force_meta=False):
        nonlocal seq, last_diag_ts
        now = time.monotonic()
        seq = (seq + 1) & 0x7FFFFFFF
        is_pl = 1 if player.is_playing() else 0
        pos = float(player.position())
        dur = float(player.duration())
        out_r = int(player.out_rate)
        dead = 1 if player.is_stream_dead() else 0
        ended = 1 if player.consume_ended() else 0
        if ended:
            evt_q.put(("ended",))
        swapped = player.consume_gapless_swapped()
        if swapped:
            evt_q.put(("gapless_swapped", swapped))

        vis_arr, vis_rate = player.snapshot_vis()
        if vis_arr is not None and len(vis_arr) > 0:
            n = min(len(vis_arr), _VIS_SAMPLES)
            if n < _VIS_SAMPLES:
                vis_view[:_VIS_SAMPLES - n] = 0.0
            vis_view[_VIS_SAMPLES - n:] = vis_arr[-n:]
        else:
            vis_view[:] = 0.0
            vis_rate = out_r

        struct.pack_into(
            _HDR_FMT, buf, 0,
            pos, dur, out_r, int(vis_rate or out_r),
            is_pl, 1 if player.paused else 0, ended, dead,
            int(player._underrun_count), int(player.prebuffer_ms),
            float(player._stream_latency * 1000.0),
            1 if player._sys_eq_active else 0,
            1 if player._dvc_active else 0,
            1 if player._gc_paused else 0,
            1 if timer_1ms else 0,
            seq,
        )
        if force_meta or (now - last_diag_ts) >= 0.12:
            last_diag_ts = now
            sig_txt, sig_warn = player.signal_path_info()
            diag = player.diagnostics_snapshot()
            diag["isolated_process"] = True
            diag["timer_1ms"] = timer_1ms
            with player._src_meta_lock:
                _s_ext = str(player._src_ext)
                _s_rate = int(player._src_rate)
                _s_sub = str(player._src_subtype)
                _s_dur = float(player._src_dur)
            _write_meta({
                "current_path": player.current_path(),
                "format_spec": player.format_spec(),
                "src_ext": _s_ext,
                "src_rate": _s_rate,
                "src_subtype": _s_sub,
                "src_dur": _s_dur,
                "sig_text": sig_txt,
                "sig_warn": bool(sig_warn),
                "probed_rates": {
                    str(k): list(v["rates"])
                    for k, v in player._probe_cache.items()
                    if isinstance(v, dict) and "rates" in v
                },
                "diag": diag,
            })

    try:
        _publish(force_meta=True)
        while True:
            now = time.monotonic()
            if (now - last_parent_chk) >= 0.18:
                last_parent_chk = now
                if not _is_pid_alive(parent_pid):
                    break

            processed = False
            while True:
                try:
                    msg = cmd_q.get_nowait()
                except queue.Empty:
                    break
                processed = True
                kind = msg[0]
                args = msg[1:]
                if kind == "__shutdown__":
                    _publish(force_meta=True)
                    return
                try:
                    if kind == "start_background_probe":
                        player.start_background_probe()
                    elif kind == "set_bands":
                        player.set_bands(*args)
                    elif kind == "set_band":
                        player.set_band(*args)
                    elif kind == "set_preamp":
                        player.set_preamp(*args)
                    elif kind == "set_replaygain":
                        player.set_replaygain(*args)
                    elif kind == "set_bass":
                        player.set_bass(*args)
                    elif kind == "set_treble":
                        player.set_treble(*args)
                    elif kind == "set_stereo":
                        player.set_stereo(*args)
                    elif kind == "set_balance":
                        player.set_balance(*args)
                    elif kind == "set_tempo":
                        player.set_tempo(*args)
                    elif kind == "set_volume":
                        player.set_volume(*args)
                    elif kind == "set_muted":
                        player.set_muted(*args)
                    elif kind == "set_dvc":
                        player.set_dvc(*args)
                    elif kind == "set_auto_preamp":
                        player.set_auto_preamp(*args)
                    elif kind == "set_warmth":
                        player.set_warmth(*args)
                    elif kind == "set_eq_bypass":
                        player.set_eq_bypass(*args)
                    elif kind == "set_system_eq_mode":
                        player.set_system_eq_mode(*args)
                    elif kind == "set_limiter":
                        player.set_limiter(*args)
                    elif kind == "set_sample_rate_mode":
                        player.set_sample_rate_mode(*args)
                    elif kind == "load":
                        player.load(*args)
                    elif kind == "play":
                        player.play()
                    elif kind == "pause":
                        player.pause()
                    elif kind == "seek":
                        player.seek(*args)
                    elif kind == "stop":
                        player.stop()
                    elif kind == "switch_device":
                        player.switch_device(*args)
                    elif kind == "set_wasapi_exclusive":
                        player.set_wasapi_exclusive(*args)
                    elif kind == "refresh_devices":
                        player.refresh_devices(*args)
                    elif kind == "stage_next":
                        nxt_p, rg2 = args[0], args[1]
                        from audio_engine import Source as _EngSource
                        try:
                            src2 = _EngSource(nxt_p)
                            player.stage_next(src2, rg2)
                        except Exception:
                            pass
                    elif kind == "clear_next":
                        player.clear_next()
                    elif kind == "handle_stream_died":
                        player.handle_stream_died()
                    elif kind == "set_vis_capture":
                        player.vis_capture = bool(args[0])
                except Exception as exc:
                    evt_q.put(("error", f"Audio worker error ({kind}): {exc}"))
                _publish(force_meta=(kind in (
                    "load", "stop", "set_system_eq_mode", "switch_device",
                    "set_wasapi_exclusive", "set_sample_rate_mode",
                    "set_eq_bypass", "set_dvc", "set_warmth",
                    "set_replaygain", "set_auto_preamp",
                )))

            evs = player.poll_events()
            if evs:
                if any(ev and ev[0] in ("loaded", "state_changed", "gapless_reopened", "system_eq_changed", "devices_refreshed") for ev in evs):
                    _publish(force_meta=True)
                for ev in evs:
                    evt_q.put(ev)

            _publish(force_meta=processed)
            time.sleep(0.012 if player.is_playing() else 0.030)
    finally:
        try:
            player.shutdown(timeout=0.35)
        except Exception:
            pass
        if sys.platform == "win32" and timer_1ms:
            try:
                ctypes.windll.winmm.timeEndPeriod(1)
            except Exception:
                pass
        try:
            del vis_view
            del buf
        except Exception:
            pass
        try:
            shm.close()
        except Exception:
            pass


class AudioClient:
    """GUI-side proxy talking to the isolated AudioProducer OS process via SharedMemory."""

    VIS_N = 1024

    def __init__(self, initial_bands, initial_q):
        self.device = None
        self.device_label = "System default"
        self.wasapi_exclusive = False
        self.sample_rate_mode = "follow"
        self.fixed_rate = 96000
        self.volume_pct = 100
        self._is_muted = False
        self.rg_db_applied = None
        self.prebuffer_ms = 250
        self._vis_capture = False
        self._ended_flag = False
        self._gapless_swapped = ""
        self._pending_events = []
        self._cached_meta = {}
        self._cached_hdr = (0.0, 0.0, 48000, 48000, 0, 1, 0, 0, 0, 250, 0.0, 0, 0, 0, 0, 0)
        self._job_handle = None
        self._shutdown_done = False

        ctx = mp.get_context("spawn")
        self._shm = shared_memory.SharedMemory(create=True, size=_SHM_SIZE)
        self._cmd_q = ctx.Queue()
        self._evt_q = ctx.Queue()
        self._proc = ctx.Process(
            target=_audio_worker_main,
            args=(self._shm.name, self._cmd_q, self._evt_q, os.getpid(), list(initial_bands), float(initial_q)),
            name="EQPlayerAudio",
            daemon=True,
        )
        self._proc.start()
        self._job_handle = _attach_job_object(self._proc.pid)

    @property
    def vis_capture(self):
        return self._vis_capture

    @vis_capture.setter
    def vis_capture(self, val):
        v = bool(val)
        if v != self._vis_capture:
            self._vis_capture = v
            self._send("set_vis_capture", v)

    def _send(self, kind, *args):
        if self._shutdown_done:
            return
        try:
            self._cmd_q.put_nowait((kind, *args))
        except Exception:
            pass

    def _read_hdr(self):
        try:
            hdr = struct.unpack_from(_HDR_FMT, self._shm.buf, 0)
            self._cached_hdr = hdr
            return hdr
        except Exception:
            return self._cached_hdr

    def _read_meta(self):
        try:
            for _ in range(3):
                seq1, ln = struct.unpack_from("<II", self._shm.buf, _META_OFFSET)
                if (seq1 & 1) or ln <= 0 or ln > _META_MAX_BYTES - 8:
                    continue
                raw = bytes(self._shm.buf[_META_OFFSET + 8:_META_OFFSET + 8 + ln])
                seq2, _ = struct.unpack_from("<II", self._shm.buf, _META_OFFSET)
                if seq1 != seq2:
                    continue
                obj = json.loads(raw.decode("utf-8", errors="ignore"))
                if isinstance(obj, dict):
                    self._cached_meta = obj
                    break
        except Exception:
            pass
        return self._cached_meta

    # ----------------------------------------------------------- command API
    def start_background_probe(self):
        self._send("start_background_probe")

    def set_bands(self, freqs, q, gains):
        self._send("set_bands", list(freqs), float(q), [float(g) for g in gains])

    def set_band(self, i, db):
        self._send("set_band", int(i), float(db))

    def set_preamp(self, db):
        self._send("set_preamp", float(db))

    def set_replaygain(self, db):
        self.rg_db_applied = None if db is None else float(db)
        self._send("set_replaygain", self.rg_db_applied)

    def set_bass(self, db):
        self._send("set_bass", float(db))

    def set_treble(self, db):
        self._send("set_treble", float(db))

    def set_stereo(self, pct):
        self._send("set_stereo", float(pct))

    def set_balance(self, pct):
        self._send("set_balance", float(pct))

    def set_tempo(self, speed):
        self._send("set_tempo", float(speed))

    def set_volume(self, pct):
        self.volume_pct = max(0, min(100, int(round(float(pct)))))
        self._send("set_volume", self.volume_pct)

    def set_muted(self, muted):
        self._is_muted = bool(muted)
        self._send("set_muted", self._is_muted)

    def set_dvc(self, enabled):
        self._send("set_dvc", bool(enabled))

    def set_auto_preamp(self, enabled):
        self._send("set_auto_preamp", bool(enabled))

    def set_warmth(self, pct):
        self._send("set_warmth", float(pct))

    def set_eq_bypass(self, bypassed):
        self._send("set_eq_bypass", bool(bypassed))

    def set_system_eq_mode(self, enabled, sync=False):
        self._send("set_system_eq_mode", bool(enabled), False)
        return True

    def set_limiter(self, enabled, db):
        self._send("set_limiter", bool(enabled), float(db))

    def set_sample_rate_mode(self, mode, fixed_rate=96000, sync=False):
        self.sample_rate_mode = "fixed" if mode == "fixed" else "follow"
        self.fixed_rate = int(fixed_rate or 96000)
        self._send("set_sample_rate_mode", self.sample_rate_mode, self.fixed_rate, False)

    def load(self, path, autoplay=True, start_pos=0.0, sync=False):
        self._ended_flag = False
        self._send("load", str(path), bool(autoplay), float(start_pos), False)
        return True

    def play(self):
        self._ended_flag = False
        self._send("play")
        return True

    def pause(self):
        self._send("pause")
        return True

    def seek(self, seconds):
        self._ended_flag = False
        self._send("seek", float(seconds))
        return True

    def stop(self):
        self._ended_flag = False
        self._send("stop")
        return True

    def switch_device(self, dev_idx, label="System default", sync=False):
        self.device = dev_idx
        self.device_label = label
        self._send("switch_device", dev_idx, str(label), False)
        return True

    def set_wasapi_exclusive(self, enabled, sync=False):
        self.wasapi_exclusive = bool(enabled)
        self._send("set_wasapi_exclusive", self.wasapi_exclusive, False)
        return True

    def refresh_devices(self, saved_label=None):
        self._send("refresh_devices", saved_label)

    def stage_next(self, path, rg_db=None, sync=False):
        self._send("stage_next", str(path), rg_db, False)
        return True

    def clear_next(self):
        self._send("clear_next")

    def handle_stream_died(self):
        self._send("handle_stream_died")

    def shutdown(self, timeout=1.0):
        if self._shutdown_done:
            return
        self._shutdown_done = True
        try:
            self._cmd_q.put_nowait(("__shutdown__",))
        except Exception:
            pass
        if self._proc is not None and self._proc.is_alive():
            self._proc.join(timeout=float(timeout))
            if self._proc.is_alive():
                try:
                    self._proc.terminate()
                except Exception:
                    pass
        try:
            self._shm.close()
        except Exception:
            pass
        try:
            self._shm.unlink()
        except Exception:
            pass
        if self._job_handle and sys.platform == "win32":
            try:
                ctypes.windll.kernel32.CloseHandle(self._job_handle)
            except Exception:
                pass
            self._job_handle = None

    # ----------------------------------------------------------- telemetry / polling API
    def poll_events(self):
        out = []
        while True:
            try:
                ev = self._evt_q.get_nowait()
            except queue.Empty:
                break
            if ev and ev[0] == "ended":
                self._ended_flag = True
            elif ev and ev[0] == "gapless_swapped":
                self._gapless_swapped = ev[1]
            elif ev and ev[0] == "volume_synced":
                self.volume_pct = max(0, min(100, int(ev[1])))
                out.append(ev)
            else:
                out.append(ev)
        return out

    def is_playing(self):
        return bool(self._read_hdr()[4])

    def is_stream_dead(self):
        return bool(self._read_hdr()[7])

    def position(self):
        return float(self._read_hdr()[0])

    def duration(self):
        return float(self._read_hdr()[1])

    def _has_source(self):
        return bool(self._read_meta().get("current_path")) or self.duration() > 0.0

    @property
    def _src_path(self):
        return str(self._read_meta().get("current_path", ""))

    @property
    def _underrun_count(self):
        return int(self._read_hdr()[8])

    def current_path(self):
        return str(self._read_meta().get("current_path", ""))

    def format_spec(self, tag_bits=None, tag_bitrate=None):
        meta = self._read_meta()
        cur_p = str(meta.get("current_path", ""))
        if not cur_p:
            return str(meta.get("format_spec", ""))
        # Mirror V5.0 exact format_spec using real mutagen tag_bits & tag_bitrate when provided
        src_ext = str(meta.get("src_ext", "") or "")
        src_r = int(meta.get("src_rate") or 0)
        src_sub = str(meta.get("src_subtype", "") or "")
        src_dur = float(meta.get("src_dur") or 0.0)
        if not src_ext or src_r <= 0:
            return str(meta.get("format_spec", ""))
        parts = [src_ext]
        bd = None
        if isinstance(tag_bits, int) and tag_bits > 0:
            bd = f"{tag_bits}-bit"
        else:
            import re as _re
            m = _re.search(r"(\d+)", src_sub.upper())
            if m:
                bd = f"{m.group(1)}-bit"
        if bd:
            parts.append(bd)
        parts.append(f"{src_r / 1000:g} kHz")
        if isinstance(tag_bitrate, (int, float)) and tag_bitrate > 0:
            br = int(round(tag_bitrate / 1000.0))
        elif src_dur > 0 and os.path.exists(cur_p):
            try:
                br = max(1, int(round(os.path.getsize(cur_p) * 8.0 / src_dur / 1000.0)))
            except Exception:
                br = None
        else:
            br = None
        if br:
            parts.append(f"{br} kbps")
        return " \u00b7 ".join(parts)

    def consume_ended(self):
        if self._ended_flag:
            self._ended_flag = False
            return True
        return False

    def consume_gapless_swapped(self):
        if self._gapless_swapped:
            p = self._gapless_swapped
            self._gapless_swapped = ""
            return p
        return None

    def get_probed_rates(self, dev_idx=None):
        meta = self._read_meta()
        diag = meta.get("diag", {})
        pc = diag.get("probe_cache", {})
        if not pc:
            return []
        rates = set()
        for info in pc.values():
            for r in info.get("rates", []):
                rates.add(int(r))
        return sorted(rates)

    def snapshot_vis(self, n=1024):
        hdr = self._read_hdr()
        vis_rate = int(hdr[3] or 48000)
        try:
            arr = np.frombuffer(self._shm.buf, dtype=np.float32, count=_VIS_SAMPLES, offset=_VIS_OFFSET).copy()
            return arr[-n:], vis_rate
        except Exception:
            return None, vis_rate

    def signal_path_info(self, tag_bits=None):
        meta = self._read_meta()
        txt = str(meta.get("sig_text", ""))
        warn = bool(meta.get("sig_warn", False))
        # Ensure exact mutagen tag_bits (e.g. 24-bit ALAC/FLAC) is preserved in the source segment
        if txt and isinstance(tag_bits, int) and tag_bits > 0 and "System Audio" not in txt:
            src_ext = str(meta.get("src_ext", "") or "")
            src_r = int(meta.get("src_rate") or 0)
            if src_ext and src_r > 0 and " \u203a " in txt:
                _, rest = txt.split(" \u203a ", 1)
                txt = f"{src_ext} {tag_bits}-bit / {src_r / 1000:g} kHz \u203a {rest}"
        return txt, warn

    def diagnostics_snapshot(self):
        meta = self._read_meta()
        diag = dict(meta.get("diag", {}))
        hdr = self._read_hdr()
        diag.setdefault("isolated_process", True)
        diag["underrun_count"] = int(hdr[8])
        diag["prebuffer_ms"] = int(hdr[9])
        diag["stream_latency_ms"] = float(hdr[10])
        diag["system_eq_active"] = bool(hdr[11])
        diag["dvc_active"] = bool(hdr[12])
        diag["gc_paused"] = bool(hdr[13])
        diag["timer_1ms"] = bool(hdr[14])
        diag.setdefault("devices", [])
        return diag