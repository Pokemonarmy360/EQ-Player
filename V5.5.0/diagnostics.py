import os
import re
import sys
import getpass
import logging
import platform
import threading
import traceback
import faulthandler
from logging.handlers import RotatingFileHandler

APP_NAME = "EQPlayer"

_logger = None
_crash_fh = None
_logging_initialized = False

_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"'<>|]+")
_UNC_PATH_RE = re.compile(r"\\\\[^\s\"'<>|]+")


def get_app_data_dir():
    import tempfile
    candidates = []
    if os.environ.get("APPDATA"):
        candidates.append(os.path.join(os.environ["APPDATA"], APP_NAME))
    candidates.append(os.path.join(os.path.expanduser("~"), APP_NAME))
    candidates.append(os.path.join(tempfile.gettempdir(), APP_NAME))
    for p in candidates:
        try:
            os.makedirs(p, exist_ok=True)
            probe = os.path.join(p, ".write_test")
            with open(probe, "wb") as f:
                f.write(b"1")
            os.remove(probe)
            return p
        except Exception:
            continue
    return candidates[-1]


def sanitize_text(text):
    """Scrub personal directory paths and usernames from log/diagnostic lines."""
    if not text:
        return ""
    s = str(text)
    home = os.path.expanduser("~")
    appdata = os.environ.get("APPDATA", "")
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    user = ""
    try:
        user = getpass.getuser()
    except Exception:
        user = os.environ.get("USERNAME", "")

    for prefix, token in (
        (appdata, "<APPDATA>"),
        (local_appdata, "<LOCALAPPDATA>"),
        (home, "<USER_HOME>"),
    ):
        if prefix:
            s = s.replace(prefix, token)
            s = s.replace(prefix.replace("\\", "/"), token)
            s = s.replace(prefix.lower(), token)

    if user and len(user) >= 2:
        s = re.sub(rf"(?i)(\bUsers[/\\]){re.escape(user)}([/\\]|$)", r"\1<USER>\2", s)

    def _redact_drive(m):
        val = m.group(0)
        if val.startswith("<"):
            return val
        tail = os.path.basename(val.rstrip("\\/"))
        if tail.lower().endswith(".py"):
            return f"<CODE>/{tail}"
        return f"<PATH>/{tail}" if tail else "<PATH>"

    s = _DRIVE_PATH_RE.sub(_redact_drive, s)
    s = _UNC_PATH_RE.sub("<NETWORK_PATH>", s)
    return s


class _SanitizingFormatter(logging.Formatter):
    def format(self, record):
        rendered = super().format(record)
        return sanitize_text(rendered)


def init_logging(app_version="5.5.0"):
    """Initialize crash.log faulthandler, rotating app.log, and exception hooks."""
    global _logger, _crash_fh, _logging_initialized
    if _logging_initialized:
        return _logger

    data_dir = get_app_data_dir()
    crash_path = os.path.join(data_dir, "crash.log")
    app_log_path = os.path.join(data_dir, "app.log")

    try:
        _crash_fh = open(crash_path, "a", encoding="utf-8", buffering=1)
        faulthandler.enable(_crash_fh, all_threads=True)
    except Exception:
        _crash_fh = None

    logger = logging.getLogger(APP_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers.clear()

    try:
        fh = RotatingFileHandler(
            app_log_path, maxBytes=1_048_576, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(
            _SanitizingFormatter("%(asctime)s [%(levelname)s] %(threadName)s: %(message)s")
        )
        logger.addHandler(fh)
    except Exception:
        pass

    def _excepthook(exc_type, exc_val, exc_tb):
        tb_txt = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
        sanitized = sanitize_text(tb_txt)
        try:
            logger.critical("Unhandled exception:\n%s", sanitized)
        except Exception:
            pass
        if _crash_fh is not None:
            try:
                _crash_fh.write(f"\n--- Unhandled exception ---\n{sanitized}\n")
                _crash_fh.flush()
            except Exception:
                pass
        sys.__excepthook__(exc_type, exc_val, exc_tb)

    def _thread_excepthook(args):
        tb_txt = "".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
        )
        sanitized = sanitize_text(tb_txt)
        try:
            logger.critical(
                "Unhandled thread exception (%s):\n%s",
                getattr(args.thread, "name", "worker"),
                sanitized,
            )
        except Exception:
            pass
        if _crash_fh is not None:
            try:
                _crash_fh.write(f"\n--- Unhandled thread exception ---\n{sanitized}\n")
                _crash_fh.flush()
            except Exception:
                pass

    sys.excepthook = _excepthook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_excepthook

    _logger = logger
    _logging_initialized = True
    logger.info("EQ Player v%s starting (Python %s)", app_version, platform.python_version())
    return logger


def get_logger():
    if _logger is None:
        return init_logging()
    return _logger


def windows_version_string():
    if sys.platform == "win32":
        try:
            v = sys.getwindowsversion()
            ver = f"Windows {v.major}.{v.minor} (Build {v.build}"
            if v.build >= 22000 and v.major == 10:
                ver = f"Windows 11 (Build {v.build}"
            return f"{ver}, {platform.machine()})"
        except Exception:
            pass
    return sanitize_text(platform.platform())


def detect_endpoint_category(device_label):
    """Classify endpoint category safely without guessing USB-C vs USB-A plug shape."""
    s = str(device_label or "").lower()
    if not s or s == "system default":
        return "System Default"
    if "vb-audio" in s or "cable input" in s or "cable output" in s or "virtual" in s:
        return "Virtual Cable"
    if any(k in s for k in ("bluetooth", "airpods", "buds", "bose", "sony wh-", "hands-free", "a2dp")):
        return "Bluetooth"
    if any(k in s for k in ("hdmi", "displayport", "nvidia high definition", "amd high definition", "monitor", "tv")):
        return "HDMI / Display Audio"
    if any(k in s for k in ("usb", "dac", "spark", "fiio", "moondrop", "khadas", "topping", "ifiaudio", "hidizs", "dongle", "cx31993", "cs43131", "ess", "akm")):
        return "USB Audio / DAC"
    if any(k in s for k in ("realtek", "conexant", "synaptics", "intel smart sound", "onboard", "speakers", "headphones")):
        return "Onboard / 3.5mm Audio"
    return "Audio Output Endpoint"


def get_system_hardware_info():
    """Collect PC CPU name, RAM, and app footprint using built-in Windows APIs (zero psutil)."""
    info = {
        "cpu_name": platform.processor() or "Unknown CPU",
        "cpu_cores": os.cpu_count() or 1,
        "ram_total_gb": 0.0,
        "ram_avail_gb": 0.0,
        "ram_used_pct": 0.0,
        "app_ram_mb": 0.0,
        "os_str": windows_version_string(),
    }
    if sys.platform != "win32":
        return info

    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            val, _ = winreg.QueryValueEx(k, "ProcessorNameString")
            if val:
                info["cpu_name"] = " ".join(str(val).split())
    except Exception:
        pass

    try:
        import ctypes

        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        ms = _MEMORYSTATUSEX()
        ms.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
            total = ms.ullTotalPhys / (1024.0 ** 3)
            avail = ms.ullAvailPhys / (1024.0 ** 3)
            info["ram_total_gb"] = round(total, 1)
            info["ram_avail_gb"] = round(avail, 1)
            info["ram_used_pct"] = float(ms.dwMemoryLoad)
    except Exception:
        pass

    try:
        import ctypes

        class _PMC(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        proc = ctypes.windll.kernel32.GetCurrentProcess()
        if ctypes.windll.psapi.GetProcessMemoryInfo(proc, ctypes.byref(pmc), pmc.cb):
            info["app_ram_mb"] = round(pmc.WorkingSetSize / (1024.0 ** 2), 1)
    except Exception:
        pass

    return info


def get_codec_readiness(db_path=None):
    """Verify bundled decoders, DSP libs, and SQLite health (zero external dependencies)."""
    def _has_mod(mod_name):
        try:
            __import__(mod_name)
            return True
        except Exception:
            return False

    has_sf = _has_mod("soundfile")
    has_ma = _has_mod("miniaudio")
    has_soxr = _has_mod("soxr")
    has_pb = _has_mod("pedalboard")
    has_mut = _has_mod("mutagen")

    sf_fmts = set()
    if has_sf:
        try:
            import soundfile as sf
            sf_fmts = {k.upper() for k in sf.available_formats().keys()}
        except Exception:
            pass

    decoders = {
        "libsndfile": has_sf,
        "FLAC": ("FLAC" in sf_fmts) or has_ma,
        "WAV": ("WAV" in sf_fmts) or has_ma,
        "MP3": ("MP3" in sf_fmts) or has_ma,
        "OGG": ("OGG" in sf_fmts),
        "M4A / AAC": has_ma,
        "Opus": ("OGG" in sf_fmts) or has_sf,
        "soxr HQ": has_soxr,
        "pedalboard": has_pb,
        "mutagen": has_mut,
    }

    db_ok = False
    db_size_kb = 0.0
    target_db = db_path or os.path.join(get_app_data_dir(), "library.db")
    if target_db and os.path.isfile(target_db):
        try:
            import sqlite3
            db_size_kb = round(os.path.getsize(target_db) / 1024.0, 1)
            conn = sqlite3.connect(target_db, timeout=1.5)
            try:
                res = conn.execute("PRAGMA quick_check").fetchone()
                db_ok = bool(res and str(res[0]).lower() == "ok")
            finally:
                conn.close()
        except Exception:
            db_ok = False

    return {
        "decoders": decoders,
        "ready_count": sum(1 for v in decoders.values() if v),
        "total_count": len(decoders),
        "db_ok": db_ok,
        "db_size_kb": db_size_kb,
    }


def build_diagnostics_report(app_version, player, cfg, extra=None):
    """Build sanitized plain-text diagnostics report with zero personal paths."""
    diag = player.diagnostics_snapshot()
    hw = get_system_hardware_info()
    extra = extra or {}
    lines = [
        f"EQ Player Diagnostics (v{app_version})",
        f"OS: {hw['os_str']}",
        f"CPU: {hw['cpu_name']} ({hw['cpu_cores']} threads)",
        f"RAM: {hw['ram_avail_gb']:.1f} GB free / {hw['ram_total_gb']:.1f} GB total ({hw['ram_used_pct']:.0f}% used) | GUI App RSS: {hw['app_ram_mb']:.1f} MB",
        f"Python: {platform.python_version()}",
        "",
        "--- Settings ---",
        f"Saved Device: {sanitize_text(cfg.get('device', 'System default'))}",
        f"Sample Rate Mode: {cfg.get('sample_rate_mode', 'follow')} (Fixed={cfg.get('fixed_rate', 96000)} Hz)",
        f"WASAPI Exclusive Setting: {'ON' if cfg.get('wasapi_exclusive') else 'OFF'}",
        f"DVC (Direct Volume Control): {'ON' if cfg.get('dvc_enabled', True) else 'OFF'} (active={diag.get('dvc_active', False)})",
        f"Auto-Headroom Preamp: {'ON' if cfg.get('auto_preamp', True) else 'OFF'}",
        f"Warmth: {int(round(cfg.get('warmth', 0)))}% | Hard Limiter: {'ON' if cfg.get('limiter_on', True) else 'OFF'} ({cfg.get('limiter_db', -0.3):.1f} dB)",
        f"System-Wide EQ Mode: {'ON' if cfg.get('system_eq_mode', False) else 'OFF'}",
        f"Theme: {cfg.get('theme', 'black_glass')}",
        "",
        "--- Active Audio Stream ---",
        f"Audio Engine Mode: {'Isolated Child Process' if diag.get('isolated_process') else 'In-Process'} | GC Paused: {diag.get('gc_paused', False)} | Timer 1ms: {diag.get('timer_1ms', False)}",
        f"Opened Device: {sanitize_text(diag.get('opened_device', 'None'))} [{detect_endpoint_category(diag.get('opened_device', ''))}]",
        f"Host API: {diag.get('stream_api') or 'N/A'}",
        f"Mode: {diag.get('opened_mode', 'Stopped')}",
        f"Negotiated Format: {diag.get('out_rate', 0)} Hz, {diag.get('out_channels', 0)} ch, dtype={diag.get('stream_dtype', 'N/A')}, blocksize={diag.get('stream_blocksize', 0)}",
        f"Stream Latency: {diag.get('stream_latency_ms', 0.0):.1f} ms | Buffer Target: {diag.get('prebuffer_ms', 250)} ms",
        f"Resampler: {diag.get('resampler_desc', 'None')}",
        f"DSP Block Time: {diag.get('dsp_last_ms', 0.0):.2f} ms (peak {diag.get('dsp_peak_ms', 0.0):.2f} ms / {diag.get('dsp_budget_ms', 12.0):.1f} ms budget)",
        f"Exclusive Mode Active: {diag.get('exclusive_active', False)}",
        f"Underrun Count: {diag.get('underrun_count', 0)}",
    ]
    if diag.get("dvc_bound_name"):
        lines.append(f"DVC Endpoint: {sanitize_text(diag['dvc_bound_name'])}")
    if diag.get("low_snr_tip"):
        lines.append(f"SNR Tip: {diag['low_snr_tip']}")
    if diag.get("fallback_reason"):
        lines.append(f"Fallback Reason: {sanitize_text(diag['fallback_reason'])}")
    if diag.get("last_error"):
        lines.append(f"Last Stream Error: {sanitize_text(diag['last_error'])}")
    if extra:
        lines.append("")
        lines.append("--- Library & Services ---")
        for k, v in extra.items():
            lines.append(f"{k}: {sanitize_text(str(v))}")

    lines.append("")
    lines.append("--- Probed Output Capabilities (Exclusive) ---")
    probe_cache = diag.get("probe_cache", {})
    if not probe_cache:
        lines.append("(No exclusive probe data cached yet)")
    else:
        for dev_label, info_p in probe_cache.items():
            rates = info_p.get("rates", [])
            rate_strs = []
            dtypes_by_rate = info_p.get("dtypes_by_rate", {})
            for r in rates:
                dts = "/".join(dtypes_by_rate.get(r, []))
                rate_strs.append(f"{r} Hz [{dts}]")
            summary = ", ".join(rate_strs) if rate_strs else "No exclusive rates supported"
            lines.append(f"- {sanitize_text(dev_label)}: {summary}")

    lines.append("")
    lines.append("--- Enumerated Output Devices ---")
    for d in diag.get("devices", []):
        lines.append(
            f"- [{d['index']}] {sanitize_text(d['label'])} (default_sr={int(d['default_samplerate'])} Hz, ch={d['max_output_channels']})"
        )

    return sanitize_text("\n".join(lines))