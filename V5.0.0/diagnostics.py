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


def init_logging(app_version="5.0.0"):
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


def build_diagnostics_report(app_version, player, cfg):
    """Build sanitized plain-text diagnostics report with zero personal paths."""
    diag = player.diagnostics_snapshot()
    lines = [
        f"EQ Player Diagnostics (v{app_version})",
        f"OS: {windows_version_string()}",
        f"Python: {platform.python_version()}",
        "",
        "--- Settings ---",
        f"Saved Device: {sanitize_text(cfg.get('device', 'System default'))}",
        f"Sample Rate Mode: {cfg.get('sample_rate_mode', 'follow')} (Fixed={cfg.get('fixed_rate', 96000)} Hz)",
        f"WASAPI Exclusive Setting: {'ON' if cfg.get('wasapi_exclusive') else 'OFF'}",
        f"Theme: {cfg.get('theme', 'black_glass')}",
        "",
        "--- Active Audio Stream ---",
        f"Opened Device: {sanitize_text(diag.get('opened_device', 'None'))}",
        f"Host API: {diag.get('stream_api') or 'N/A'}",
        f"Mode: {diag.get('opened_mode', 'Stopped')}",
        f"Negotiated Format: {diag.get('out_rate', 0)} Hz, {diag.get('out_channels', 0)} ch, dtype={diag.get('stream_dtype', 'N/A')}",
        f"Stream Latency: {diag.get('stream_latency_ms', 0.0):.1f} ms | Buffer Target: {diag.get('prebuffer_ms', 250)} ms (min 150 ms, max 500 ms)",
        f"Resampler: {diag.get('resampler_desc', 'None')}",
        f"Underrun Count: {diag.get('underrun_count', 0)}",
    ]
    if diag.get("fallback_reason"):
        lines.append(f"Fallback Reason: {sanitize_text(diag['fallback_reason'])}")
    if diag.get("last_error"):
        lines.append(f"Last Stream Error: {sanitize_text(diag['last_error'])}")

    lines.append("")
    lines.append("--- Probed Output Capabilities (Exclusive) ---")
    probe_cache = diag.get("probe_cache", {})
    if not probe_cache:
        lines.append("(No exclusive probe data cached yet)")
    else:
        for dev_label, info in probe_cache.items():
            rates = info.get("rates", [])
            rate_strs = []
            dtypes_by_rate = info.get("dtypes_by_rate", {})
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
