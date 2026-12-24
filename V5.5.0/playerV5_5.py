import io
import os
import re
import sys
import json
import math
import time
import queue
import ctypes
import ctypes.wintypes
import random
import hashlib
import threading
import multiprocessing
from collections import OrderedDict
import numpy as np
from PIL import Image, ImageFilter, ImageEnhance
Image.init()  # pre-load image plugins before Shiboken hooks __import__
from mutagen import File as MutagenFile

# Import diagnostics, audio_ipc & library_db BEFORE PySide6
from diagnostics import (
    init_logging, get_logger, build_diagnostics_report, sanitize_text,
)
from audio_engine import (
    output_devices, output_devices_info,
    has_wasapi_support, is_wasapi_device, resolve_saved_device,
    normalize_device_name, detect_vb_cable, HAS_SOXR, PROBE_RATES,
)
from audio_ipc import AudioClient as Player
from library_db import (
    LibraryDB, LibraryIndexer, ArtistPhotoFetcher, LyricsFetcher,
    lookup_public_cover_url, ADDED_BUCKET, AUDIO_EXTS,
    _extract_embedded_cover_bytes, extract_embedded_artworks,
)
from discord_rpc import DiscordRPC
from diagnostics_ui import DiagnosticsOverlay as ScoreDiagnosticsOverlay
from tag_editor_ui import TagEditorOverlay, import_custom_art

from PySide6.QtCore import (
    Qt, QAbstractNativeEventFilter, QAbstractListModel, QModelIndex,
    QEvent, QTimer, QPropertyAnimation, QEasingCurve, QRectF, QRect,
    QPointF, QPoint, QSize, Property, Signal, QUrl,
)
from PySide6.QtGui import (
    QAction, QDesktopServices, QPixmap, QImage, QIcon, QPainter, QColor, QPen, QBrush, QFont,
    QPolygonF, QPainterPath, QRadialGradient, QKeySequence,
    QShortcut, QFontMetrics, QLinearGradient, QTextLayout,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QWidget, QLabel, QPushButton, QSlider,
    QVBoxLayout, QHBoxLayout, QListView, QStyledItemDelegate,
    QStyle, QComboBox, QCheckBox, QFileDialog, QFrame, QLineEdit,
    QAbstractItemView, QSizePolicy, QStackedWidget, QScrollArea,
    QMenu, QMessageBox, QSystemTrayIcon,
)
from theme import Palette, THEMES, rel_luminance

__author__ = "Pokemonarmy360"
__publisher__ = "Pokemonarmy360"
__version__ = "5.5.0"

APP = "EQPlayer"              # same folder as V3/V4/V5, so settings carry over
PUBLISHER = "Pokemonarmy360"
APP_USER_MODEL_ID = "Pokemonarmy360.EQPlayer.5.5"
ACCENT = "#1DB9C3"
EXTS = (".flac", ".mp3", ".wav", ".ogg", ".m4a", ".aac", ".mp4", ".opus")
Q_NORMAL, Q_ADV = 1.4, 4.3

BANDS_NORMAL = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
BANDS_ADV = [
    20, 25, 31, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500,
    630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300,
    8000, 10000, 12500, 16000, 20000,
]


def win_output_device_signature():
    """Lightweight (~0.1 ms) live Windows output-device snapshot without touching PortAudio streams."""
    if sys.platform != "win32":
        return ()
    try:
        winmm = ctypes.windll.winmm
        count = int(winmm.waveOutGetNumDevs())
        if count <= 0:
            return ()

        class _WAVEOUTCAPSW(ctypes.Structure):
            _fields_ = [
                ("wMid", ctypes.wintypes.WORD),
                ("wPid", ctypes.wintypes.WORD),
                ("vDriverVersion", ctypes.wintypes.DWORD),
                ("szPname", ctypes.c_wchar * 32),
                ("dwFormats", ctypes.wintypes.DWORD),
                ("wChannels", ctypes.wintypes.WORD),
                ("wReserved1", ctypes.wintypes.WORD),
                ("dwSupport", ctypes.wintypes.DWORD),
            ]

        caps = _WAVEOUTCAPSW()
        items = []
        for idx in range(count):
            if winmm.waveOutGetDevCapsW(idx, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                items.append((caps.szPname.strip(), int(caps.wChannels)))
        return tuple(sorted(items))
    except Exception:
        return ()


def resource_path(rel_path):
    """Resolve PyInstaller (_MEIPASS) or script-directory resource paths."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel_path)


def build_app_icon():
    """Load icon.ico with explicit multi-resolution sizes for taskbar, titlebar, and Alt+Tab."""
    ico_path = resource_path("icon.ico")
    if not os.path.isfile(ico_path):
        return QIcon(), ""
    icon = QIcon()
    for sz in (16, 32, 48, 256):
        icon.addFile(ico_path, QSize(sz, sz))
    pm = QPixmap(ico_path)
    if not pm.isNull():
        for sz in (16, 32, 48, 256):
            icon.addPixmap(pm.scaled(sz, sz, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    if icon.isNull():
        icon = QIcon(ico_path)
    return icon, ico_path


# ---------------------------------------------------------------- settings
def data_dir():
    import tempfile
    candidates = []
    if os.environ.get("APPDATA"):
        candidates.append(os.path.join(os.environ["APPDATA"], APP))
    candidates.append(os.path.join(os.path.expanduser("~"), APP))
    candidates.append(os.path.join(tempfile.gettempdir(), APP))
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


SETTINGS_FILE = os.path.join(data_dir(), "settings.json")

DEFAULT_PRESETS = {
    "Flat":             {"pre": 0.0,  "n": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]},
    "Bass boost":       {"pre": -2.5, "n": [4.5, 4.0, 3.0, 1.5, 0, 0, 0, 0, 0, 0]},
    "Treble boost":     {"pre": -2.0, "n": [0, 0, 0, 0, 0, 0.5, 1.5, 3.0, 4.0, 4.0]},
    "Vocal":            {"pre": -1.5, "n": [-2.0, -1.5, -0.5, 0.5, 2.0, 3.5, 3.5, 1.5, 0, -1.0]},
    "Pop":              {"pre": -1.5, "n": [-1.0, 1.5, 3.0, 3.5, 2.0, 0, -1.0, -1.0, 1.5, 2.5]},
    "Rock":             {"pre": -2.0, "n": [4.0, 3.0, 1.5, -0.5, -1.5, 0.5, 2.5, 3.5, 4.0, 4.0]},
    "Jazz":             {"pre": -1.5, "n": [3.0, 2.0, 1.0, 1.5, -1.5, -1.5, 0, 1.5, 2.5, 3.0]},
    "Classical":        {"pre": -1.5, "n": [3.5, 2.5, 1.5, 0.5, -1.0, -1.0, 0, 2.0, 3.0, 3.5]},
    "Electronic / EDM": {"pre": -3.0, "n": [5.0, 4.5, 2.0, 0, -1.5, 1.0, 0.5, 2.0, 4.0, 4.5]},
    "Hip-Hop":          {"pre": -3.0, "n": [5.0, 4.5, 3.0, 1.0, -1.0, -0.5, 1.0, 0.5, 2.0, 3.0]},
    "Acoustic":         {"pre": -1.0, "n": [2.5, 2.0, 1.0, 0.5, 1.5, 1.5, 2.5, 3.0, 2.5, 1.5]},
    "Loudness":         {"pre": -3.0, "n": [5.0, 3.5, 1.5, 0, -1.5, -1.5, 0, 2.0, 4.0, 4.5]},
    "Podcast / Speech": {"pre": -1.0, "n": [-5.0, -4.0, -2.0, 0.5, 2.5, 3.5, 3.5, 2.0, 0, -2.0]},
}


def resample_eq(gains, src_freqs, dst_freqs):
    """Interpolate an EQ curve in log-frequency space so presets carry across modes."""
    if not gains or len(gains) != len(src_freqs):
        return [0.0] * len(dst_freqs)
    vals = np.interp(np.log10(dst_freqs), np.log10(src_freqs), gains)
    return [round(float(max(-12.0, min(12.0, v))), 1) for v in vals]


VALID_THEMES = ("black_glass", "white_glass", "black_neon_green", "black_neon_orange", "low")


def load_settings():
    base = {
        "mode": "normal", "pre": 0.0, "normal": [0.0] * 10, "adv": [0.0] * 31,
        "bass": 0.0, "treble": 0.0, "stereo": 100.0, "balance": 0.0,
        "tempo": 1.0, "volume": 100, "is_muted": False, "replaygain": "off",
        "wasapi_exclusive": False, "sample_rate_mode": "follow", "fixed_rate": 96000,
        "exclusive_warned_devices": {},
        "dvc_enabled": True, "auto_preamp": True, "warmth": 0.0,
        "system_eq_mode": False, "discord_client_id": "",
        "media_keys": True, "limiter_on": True, "limiter_db": -0.3,
        "visualizer": False, "theme": "black_glass",
        "online_artist_photos": True,
        "presets": {}, "device": "System default",
        "folder": "", "root_folders": [], "added_songs": [],
        "shuffle": False, "loop": "off",
        "last_song": "", "play_position": 0.0,
        "win_w": 1240, "win_h": 880, "win_x": None, "win_y": None,
    }
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            if isinstance(loaded, dict):
                base.update(loaded)
    except Exception:
        pass
    if base.get("mode") not in ("normal", "adv"):
        base["mode"] = "normal"
    if not isinstance(base.get("normal"), list) or len(base["normal"]) != 10:
        base["normal"] = [0.0] * 10
    if not isinstance(base.get("adv"), list) or len(base["adv"]) != 31:
        base["adv"] = [0.0] * 31
    if base.get("loop") not in ("off", "one", "all"):
        base["loop"] = "off"
    if base.get("replaygain") not in ("off", "track", "album"):
        base["replaygain"] = "off"
    if base.get("sample_rate_mode") not in ("follow", "fixed"):
        base["sample_rate_mode"] = "follow"
    try:
        fr = int(base.get("fixed_rate", 96000))
        base["fixed_rate"] = fr if fr in PROBE_RATES else 96000
    except Exception:
        base["fixed_rate"] = 96000
    if not isinstance(base.get("exclusive_warned_devices"), dict):
        base["exclusive_warned_devices"] = {}
    if base.get("theme") not in VALID_THEMES:
        base["theme"] = "black_glass"
    if not isinstance(base.get("root_folders"), list):
        base["root_folders"] = []
    # Migrate single V4 folder into root_folders if missing
    if base.get("folder") and isinstance(base["folder"], str) and base["folder"] not in base["root_folders"]:
        base["root_folders"].append(base["folder"])
    if not isinstance(base.get("added_songs"), list):
        base["added_songs"] = []
    try:
        base["volume"] = max(0, min(100, int(round(float(base.get("volume", 100))))))
    except Exception:
        base["volume"] = 100
    base["wasapi_exclusive"] = bool(base.get("wasapi_exclusive", False))
    base["media_keys"] = bool(base.get("media_keys", True))
    base["online_artist_photos"] = bool(base.get("online_artist_photos", False))
    return base


def save_settings(s):
    try:
        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
    except Exception:
        pass


# -------------------------------------------------------------- tags/lyrics/RG/AutoEQ
LRC = re.compile(r"\[(?:(\d+):(\d{1,2}):(\d{1,2})[.,](\d{1,3})|(\d+):(\d{1,2})(?:[.,:](\d{1,3}))?)\]")
WORD_LRC = re.compile(r"<\d+:\d+(?:\.\d+)?>")
_RG_DB_RE = re.compile(r"([+-]?\d+(?:[.,]\d+)?)")
_FILTER_RE = re.compile(
    r"^\s*Filter(?:\s+\d+)?\s*:\s*(ON|OFF)\s+([A-Za-z]+)(.*)$",
    re.IGNORECASE | re.MULTILINE,
)
_PREAMP_RE = re.compile(r"^\s*Preamp\s*:\s*([+-]?\d+(?:[.,]\d+)?)\s*(?:dB)?", re.IGNORECASE | re.MULTILINE)
_GRAPHEQ_RE = re.compile(r"GraphicEQ\s*:\s*(.+)", re.IGNORECASE | re.DOTALL)
_DEC_COMMA_RE = re.compile(r"(?<=\d),(?=\d)")
_TWO_COL_RE = re.compile(r"^\s*[+-]?\d+(?:[.,]\d+)?[\s\t,;]+[+-]?\d+(?:[.,]\d+)?\s*$")


def parse_lyrics(text):
    """Return (lines, is_synced). Supports BOM, [hh:mm:ss.xx], [mm:ss.xx/.xxx/:xx/,xx], [mm:ss], and plain text."""
    if not text:
        return [], False
    clean = text.lstrip("\ufeff")
    if not clean.strip():
        return [], False
    synced = []
    for raw in clean.splitlines():
        stamps = LRC.findall(raw)
        line = WORD_LRC.sub("", LRC.sub("", raw)).strip()
        for hh, hm, hs, hf, m, s, sf in stamps:
            if hh:
                frac = int(hf) / (10 ** len(hf)) if hf else 0.0
                ts = int(hh) * 3600 + int(hm) * 60 + int(hs) + frac
            else:
                frac = int(sf) / (10 ** len(sf)) if sf else 0.0
                ts = int(m) * 60 + int(s) + frac
            synced.append((ts, line))
    if synced:
        synced.sort(key=lambda x: x[0])
        return synced, True
    plain = [(None, ln.strip()) for ln in clean.splitlines() if ln.strip()]
    return plain, False


def _sylt_to_lrc(frame):
    """Convert a mutagen ID3 SYLT frame ([(text, time_ms), ...]) into LRC text."""
    entries = getattr(frame, "text", None)
    if not isinstance(entries, (list, tuple)) or not entries:
        return ""
    lines = []
    for item in entries:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            txt, t_ms = item[0], item[1]
            try:
                sec = max(0.0, float(t_ms) / 1000.0)
                mm = int(sec // 60)
                ss = sec - mm * 60
                lines.append(f"[{mm:02d}:{ss:05.2f}]{str(txt or '').strip()}")
            except Exception:
                continue
    return "\n".join(lines)


def _tag_text(v):
    if isinstance(v, list):
        v = v[0] if v else ""
    if hasattr(v, "text"):
        txt = v.text
        if isinstance(txt, (list, tuple)):
            v = txt[0] if txt else ""
        else:
            v = txt or ""
    return str(v)


def _extract_embedded_lyrics(tags):
    """Extract embedded lyrics preferring synced formats (SYNCEDLYRICS, SYLT) over plain."""
    if not tags:
        return ""

    def exact(*names):
        low = {str(k).lower(): k for k in tags.keys()}
        for n in names:
            if n.lower() in low:
                val = _tag_text(tags[low[n.lower()]])
                if val and val.strip():
                    return val
        return ""

    def prefix_sylt():
        for k in tags.keys():
            if str(k).lower().startswith("sylt"):
                frame = tags[k]
                lrc = _sylt_to_lrc(frame)
                if lrc:
                    return lrc
                val = _tag_text(frame)
                if val and val.strip():
                    return val
        return ""

    def prefix_uslt():
        for k in tags.keys():
            if str(k).lower().startswith("uslt"):
                val = _tag_text(tags[k])
                if val and val.strip():
                    return val
        return ""

    return (
        exact("syncedlyrics")
        or prefix_sylt()
        or exact("lyrics", "unsyncedlyrics", "\xa9lyr")
        or prefix_uslt()
        or ""
    )


def read_tags(path):
    """Return title, artist, album, cover bytes, lyrics, is_synced, bits_per_sample, bitrate."""
    title = os.path.splitext(os.path.basename(path))[0]
    artist, album, art, lyrics, bits, bitrate = "", "", None, "", None, None
    try:
        m = MutagenFile(path)
        if m is not None:
            info = getattr(m, "info", None)
            if info is not None:
                bits = getattr(info, "bits_per_sample", None)
                bitrate = getattr(info, "bitrate", None)
            tags = m.tags or {}

            def exact(*names):
                low = {str(k).lower(): k for k in tags.keys()}
                for n in names:
                    if n.lower() in low:
                        return _tag_text(tags[low[n.lower()]])
                return ""

            title = exact("title", "TIT2", "\xa9nam") or title
            artist = exact("artist", "TPE1", "\xa9ART")
            album = exact("album", "TALB", "\xa9alb")
            lyrics = _extract_embedded_lyrics(tags)
    except Exception:
        pass
    try:
        art = extract_embedded_artworks(path).get("song")
    except Exception:
        art = None
    lrc_path = os.path.splitext(path)[0] + ".lrc"
    if os.path.exists(lrc_path):
        try:
            with open(lrc_path, "r", encoding="utf-8", errors="ignore") as f:
                lyrics = f.read()
        except Exception:
            pass
    parsed, is_synced = parse_lyrics(lyrics)
    return title, artist, album, art, parsed, is_synced, bits, bitrate


def read_raw_lyrics(path):
    """Return raw lyrics text (preserving LRC timestamps) from sidecar .lrc or audio tags."""
    if not path:
        return ""
    lrc_path = os.path.splitext(path)[0] + ".lrc"
    if os.path.exists(lrc_path):
        try:
            with open(lrc_path, "r", encoding="utf-8", errors="ignore") as f:
                txt = f.read().lstrip("\ufeff")
                if txt and txt.strip():
                    return txt
        except Exception:
            pass
    try:
        m = MutagenFile(path)
        if m is not None and m.tags:
            return _extract_embedded_lyrics(m.tags)
    except Exception:
        pass
    return ""


def _parse_rg_float(val):
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        val = val[0] if val else ""
    if hasattr(val, "text"):
        val = val.text[0] if val.text else ""
    if isinstance(val, (bytes, bytearray)):
        val = val.decode("utf-8", errors="ignore")
    m = _RG_DB_RE.search(str(val))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def read_replaygain(path):
    out = {"track_gain": None, "album_gain": None, "track_peak": None, "album_peak": None}
    key_map = {
        "replaygain_track_gain": "track_gain",
        "replaygain_album_gain": "album_gain",
        "replaygain_track_peak": "track_peak",
        "replaygain_album_peak": "album_peak",
    }
    try:
        m = MutagenFile(path)
        if m is None or not m.tags:
            return out
        for k, v in m.tags.items():
            ks = str(k)
            low = ks.lower()
            if low.startswith("txxx:"):
                low = str(getattr(v, "desc", ks[5:])).strip().lower()
            elif low.startswith("----:"):
                low = low.split(":")[-1].strip()
            target = key_map.get(low)
            if target and out[target] is None:
                out[target] = _parse_rg_float(v)
    except Exception:
        pass
    return out


def compute_replaygain_db(path, mode):
    if mode not in ("track", "album") or not path:
        return None
    rg = read_replaygain(path)
    if mode == "album":
        gain = rg["album_gain"] if rg["album_gain"] is not None else rg["track_gain"]
        peak = rg["album_peak"] if rg["album_gain"] is not None else rg["track_peak"]
    else:
        gain = rg["track_gain"]
        peak = rg["track_peak"]
    if gain is None:
        return None
    if peak is not None and peak > 0.0:
        gain = min(gain, -20.0 * math.log10(peak))
    return round(float(gain), 2)


def _biquad_mag_db(ftype, fc, gain_db, q, f_grid, fs=48000.0):
    """Exact Audio EQ Cookbook biquad magnitude response (dB) on frequency grid."""
    if abs(gain_db) < 1e-6:
        return np.zeros_like(f_grid, dtype=np.float64)
    fc_c = max(5.0, min(float(fc), fs * 0.48))
    q_c = max(0.1, float(q))
    a = 10.0 ** (float(gain_db) / 40.0)
    w0 = 2.0 * math.pi * fc_c / fs
    cw = math.cos(w0)
    sw = math.sin(w0)
    alpha = sw / (2.0 * q_c)

    ft = ftype.upper()
    if ft == "PK":
        b0 = 1.0 + alpha * a
        b1 = -2.0 * cw
        b2 = 1.0 - alpha * a
        a0 = 1.0 + alpha / a
        a1 = -2.0 * cw
        a2 = 1.0 - alpha / a
    elif ft in ("LS", "LSC"):
        sqa = 2.0 * math.sqrt(a) * alpha
        b0 = a * ((a + 1.0) - (a - 1.0) * cw + sqa)
        b1 = 2.0 * a * ((a - 1.0) - (a + 1.0) * cw)
        b2 = a * ((a + 1.0) - (a - 1.0) * cw - sqa)
        a0 = (a + 1.0) + (a - 1.0) * cw + sqa
        a1 = -2.0 * ((a - 1.0) + (a + 1.0) * cw)
        a2 = (a + 1.0) + (a - 1.0) * cw - sqa
    elif ft in ("HS", "HSC"):
        sqa = 2.0 * math.sqrt(a) * alpha
        b0 = a * ((a + 1.0) + (a - 1.0) * cw + sqa)
        b1 = -2.0 * a * ((a - 1.0) + (a + 1.0) * cw)
        b2 = a * ((a + 1.0) + (a - 1.0) * cw - sqa)
        a0 = (a + 1.0) - (a - 1.0) * cw + sqa
        a1 = 2.0 * ((a - 1.0) - (a + 1.0) * cw)
        a2 = (a + 1.0) - (a - 1.0) * cw - sqa
    else:
        return np.zeros_like(f_grid, dtype=np.float64)

    w = 2.0 * math.pi * f_grid / fs
    z1 = np.exp(-1j * w)
    z2 = z1 * z1
    num = b0 + b1 * z1 + b2 * z2
    den = a0 + a1 * z1 + a2 * z2
    mag = np.abs(num) / np.maximum(1e-12, np.abs(den))
    return 20.0 * np.log10(np.maximum(1e-9, mag))


def _fit_target_to_31_bands(f_grid, target_db, file_preamp=0.0, fs=48000.0):
    """Fit target dB curve onto the 31 Pro EQ bands (Q 4.3) with ridge + smoothness LSQ."""
    n_bands = len(BANDS_ADV)
    a_mat = np.column_stack([
        _biquad_mag_db("PK", fc, 1.0, Q_ADV, f_grid, fs=fs) for fc in BANDS_ADV
    ])

    diff = np.zeros((n_bands - 1, n_bands), dtype=np.float64)
    for i in range(n_bands - 1):
        diff[i, i] = -1.0
        diff[i, i + 1] = 1.0

    lam_ridge = 0.02
    lam_smooth = 0.08
    reg = lam_ridge * np.eye(n_bands) + lam_smooth * (diff.T @ diff)
    h_full = a_mat.T @ a_mat + reg
    rhs_full = a_mat.T @ target_db

    x = np.linalg.solve(h_full, rhs_full)
    clamped_mask = (x > 12.0) | (x < -12.0)
    clamped = bool(np.any(clamped_mask))
    x = np.clip(x, -12.0, 12.0)

    # Single refit over unclamped bands accounting for clamped biquad response
    free_idx = np.flatnonzero(~clamped_mask)
    clamped_idx = np.flatnonzero(clamped_mask)
    if len(clamped_idx) > 0 and len(free_idx) > 0:
        fixed_resp = np.zeros_like(f_grid)
        for j in clamped_idx:
            fixed_resp += _biquad_mag_db("PK", BANDS_ADV[j], x[j], Q_ADV, f_grid, fs=fs)
        rem_target = target_db - fixed_resp
        h_ff = h_full[np.ix_(free_idx, free_idx)]
        rhs_f = a_mat[:, free_idx].T @ rem_target - reg[np.ix_(free_idx, clamped_idx)] @ x[clamped_idx]
        x_free = np.linalg.solve(h_ff, rhs_f)
        if np.any((x_free > 12.0) | (x_free < -12.0)):
            clamped = True
        x[free_idx] = np.clip(x_free, -12.0, 12.0)

    bands = [round(float(v), 1) for v in x]
    fitted_db = np.zeros_like(f_grid)
    for j, g in enumerate(bands):
        if abs(g) > 1e-4:
            fitted_db += _biquad_mag_db("PK", BANDS_ADV[j], g, Q_ADV, f_grid, fs=fs)

    max_error_db = round(float(np.max(np.abs(fitted_db - target_db))), 2)
    peak_boost = max(0.0, float(np.max(fitted_db)), max(0.0, max(bands)))
    fitted_preamp = round(-peak_boost, 1)
    preamp = max(-12.0, min(0.0, round(min(float(file_preamp), fitted_preamp), 1)))
    return {
        "bands": bands,
        "preamp": preamp,
        "clamped": clamped,
        "max_error_db": max_error_db,
    }


def parse_autoeq_text(raw_text):
    if not raw_text or not raw_text.strip():
        raise ValueError("The selected AutoEQ file is empty.")

    norm_text = _DEC_COMMA_RE.sub(".", raw_text)
    f_grid = np.geomspace(20.0, 20000.0, 256)

    # 1. Try Equalizer APO GraphicEQ
    m = _GRAPHEQ_RE.search(norm_text)
    if m:
        body = m.group(1).splitlines()[0]
        pairs = []
        for seg in body.split(";"):
            toks = seg.strip().split()
            if len(toks) < 2:
                continue
            try:
                freq = float(toks[0])
                db = float(toks[1])
                if freq > 0:
                    pairs.append((freq, db))
            except ValueError:
                continue
        if len(pairs) < 2:
            raise ValueError("GraphicEQ line did not contain enough valid frequency/gain pairs.")
        pairs.sort(key=lambda x: x[0])
        src_f = np.array([p[0] for p in pairs], dtype=np.float64)
        src_g = np.array([p[1] for p in pairs], dtype=np.float64)
        target_db = np.interp(np.log10(f_grid), np.log10(src_f), src_g)
        pm = _PREAMP_RE.search(norm_text)
        file_pre = float(pm.group(1)) if pm else 0.0
        return _fit_target_to_31_bands(f_grid, target_db, file_preamp=file_pre)

    # 2. Try Equalizer APO Parametric Filter lines (PK, LS, HS, LSC, HSC)
    filters = []
    unsupported_types = []
    for fm in _FILTER_RE.finditer(norm_text):
        state, ftype, rest = fm.group(1).upper(), fm.group(2).upper(), fm.group(3)
        if state != "ON":
            continue
        if ftype not in ("PK", "LS", "HS", "LSC", "HSC"):
            unsupported_types.append(ftype)
            continue
        fc_m = re.search(r"\bFc\s+([+-]?\d+(?:\.\d+)?)", rest, re.IGNORECASE)
        g_m = re.search(r"\bGain\s+([+-]?\d+(?:\.\d+)?)", rest, re.IGNORECASE)
        q_m = re.search(r"\bQ\s+([+-]?\d+(?:\.\d+)?)", rest, re.IGNORECASE)
        if not fc_m or not g_m:
            continue
        fc = float(fc_m.group(1))
        gain = float(g_m.group(1))
        default_q = 1.41 if ftype == "PK" else 0.70710678
        q = float(q_m.group(1)) if q_m else default_q
        filters.append((ftype, fc, gain, q))

    if filters:
        target_db = np.zeros_like(f_grid)
        for ftype, fc, gain, q in filters:
            target_db += _biquad_mag_db(ftype, fc, gain, q, f_grid, fs=48000.0)
        pm = _PREAMP_RE.search(norm_text)
        file_pre = float(pm.group(1)) if pm else 0.0
        return _fit_target_to_31_bands(f_grid, target_db, file_preamp=file_pre)

    # 3. Check if this looks like a raw 2-column frequency/dB text file -> ignore with notice
    two_col_lines = sum(
        1 for ln in norm_text.splitlines()
        if ln.strip() and not ln.strip().startswith("#") and _TWO_COL_RE.match(ln)
    )
    if two_col_lines >= 2:
        raise ValueError(
            "Raw two-column EQ files are ignored. Please import an Equalizer APO GraphicEQ or Parametric (.txt) file."
        )
    if unsupported_types:
        raise ValueError(
            f"No supported filters (PK, LS, HS, LSC, HSC) found in file (saw: {', '.join(sorted(set(unsupported_types)))})."
        )
    raise ValueError("Could not find a 'GraphicEQ:' line or Equalizer APO 'Filter' definitions in this file.")


def parse_autoeq_file(path):
    with open(path, "rb") as f:
        raw_bytes = f.read()
    try:
        raw_text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raw_text = raw_bytes.decode("latin-1", errors="replace")
    return parse_autoeq_text(raw_text)


# ----------------------------------------------------------- image helpers
def pil_to_pixmap(img):
    img = img.convert("RGBA")
    data = img.tobytes("raw", "RGBA")
    qimg = QImage(data, img.width, img.height, img.width * 4, QImage.Format_RGBA8888).copy()
    return QPixmap.fromImage(qimg)


def dominant_color(img):
    small = img.copy().convert("RGB").resize((24, 24))
    px = np.array(small).reshape(-1, 3).astype(float)
    keep = px[(px.sum(axis=1) > 120) & (px.sum(axis=1) < 690)]
    c = keep.mean(axis=0) if len(keep) else px.mean(axis=0)
    return tuple(int(v) for v in c)


def blurred_background(img, w, h, light=False):
    small = img.convert("RGB").resize((160, 160)).filter(ImageFilter.GaussianBlur(14))
    if light:
        bright = ImageEnhance.Brightness(small).enhance(1.15)
        veil = Image.new("RGB", (160, 160), (240, 244, 250))
        small = Image.blend(bright, veil, 0.78)
    else:
        small = ImageEnhance.Brightness(small).enhance(0.28)
    return pil_to_pixmap(small.resize((w, h), Image.BILINEAR))


def fmt(t):
    t = int(max(0, t))
    return f"{t // 60}:{t % 60:02d}"


# ------------------------------------------------------- inline edit & pills
class InlineLineEdit(QLineEdit):
    """Inline editor committing on Enter and cancelling on Esc or focus-loss."""
    def __init__(self, on_commit, on_cancel, parent=None):
        super().__init__(parent)
        self._on_commit = on_commit
        self._on_cancel = on_cancel
        self._done = False
        self.setAlignment(Qt.AlignCenter)
        self.returnPressed.connect(self._commit)

    def reset_state(self, text=""):
        self._done = False
        self.setText(text)
        self.setFocus()
        self.selectAll()

    def _commit(self):
        if self._done:
            return
        self._done = True
        self._on_commit(self.text())

    def _cancel(self):
        if self._done:
            return
        self._done = True
        self._on_cancel()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self._cancel()
            e.accept()
            return
        super().keyPressEvent(e)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._cancel()


class InlineValueControl(QStackedWidget):
    """Readout button that swaps in-place into an inline QLineEdit when clicked."""
    def __init__(self, initial_text, edit_text_fn, on_commit, tip="", min_w=54, parent=None):
        super().__init__(parent)
        self._edit_text_fn = edit_text_fn
        self._on_commit = on_commit

        self.btn = QPushButton(initial_text)
        self.btn.setObjectName("val")
        self.btn.setFocusPolicy(Qt.NoFocus)
        self.btn.setCursor(Qt.PointingHandCursor)
        if tip:
            self.btn.setToolTip(tip)
        self.btn.clicked.connect(self.start_edit)

        self.edit = InlineLineEdit(self._commit, self._cancel, self)
        self.edit.setObjectName("inlineVal")
        self.edit.setFixedHeight(22)
        if min_w:
            self.setMinimumWidth(min_w)

        self.addWidget(self.btn)
        self.addWidget(self.edit)
        self.setCurrentIndex(0)
        self.setFixedHeight(22)

    def setText(self, text):
        self.btn.setText(text)

    def start_edit(self):
        self.setCurrentIndex(1)
        self.edit.reset_state(self._edit_text_fn())

    def _commit(self, raw):
        self.setCurrentIndex(0)
        self._on_commit(raw)

    def _cancel(self):
        self.setCurrentIndex(0)


class VolumePill(QWidget):
    """Floating capsule overlay displaying volume % and fading out after ~1.2 s."""
    def __init__(self, parent=None, palette=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self._palette = palette
        self._text = "Volume 100%"
        self._opacity = 0.0
        self.setFixedSize(134, 32)
        self.hide()

        self._fade = QPropertyAnimation(self, b"pillOpacity", self)
        self._fade.setDuration(240)
        self._fade.setEasingCurve(QEasingCurve.OutCubic)
        self._fade.finished.connect(self._on_fade_done)

        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.setInterval(1200)
        self._hold.timeout.connect(self._start_fade_out)

    def bind_palette(self, palette):
        self._palette = palette
        self.update()

    def get_opacity(self):
        return self._opacity

    def set_opacity(self, v):
        self._opacity = float(v)
        self.update()

    pillOpacity = Property(float, get_opacity, set_opacity)

    def show_volume(self, pct):
        self._text = "Muted (0%)" if pct <= 0 else f"Volume {pct}%"
        self._fade.stop()
        self._opacity = 1.0
        self.show()
        self.raise_()
        self.update()
        self._hold.start()

    def _start_fade_out(self):
        self._fade.stop()
        self._fade.setStartValue(self._opacity)
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _on_fade_done(self):
        if self._opacity <= 0.01:
            self.hide()

    def paintEvent(self, _e):
        if self._opacity <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setOpacity(self._opacity)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pal = self._palette
        acc = pal.accent if pal else QColor(ACCENT)
        is_dark = pal.effective_dark if pal else True
        bg = QColor(248, 250, 255, 236) if not is_dark else (QColor(5, 5, 5, 238) if (pal and pal.is_neon) else QColor(14, 18, 24, 215))
        fg = QColor("#14161A") if not is_dark else (pal.text_color if pal else QColor("#eef4f8"))
        if pal and pal.is_neon:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 60), 3.0))
            p.drawRoundedRect(r, r.height() / 2.0, r.height() / 2.0)
        p.setBrush(bg)
        p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 200 if (pal and pal.is_neon) else 140), 1.0))
        p.drawRoundedRect(r, r.height() / 2.0, r.height() / 2.0)
        p.setPen(fg)
        f = QFont("Segoe UI", 11)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.drawText(r, Qt.AlignCenter, self._text)
        p.end()


# ------------------------------------------------------- liquid glass panel
class GlassPanel(QFrame):
    """Frosted liquid-glass, neon, white-glass, or flat low-mode container."""
    def __init__(self, radius=18, tint=None, solid=False, parent=None):
        super().__init__(parent)
        self._radius = radius
        self._solid = solid
        self._tint = QColor(tint) if tint else QColor(ACCENT)
        self._palette = None

    def bind_palette(self, palette):
        self._palette = palette
        self.update()

    def set_tint(self, color):
        self._tint = QColor(*color) if color else QColor(ACCENT)
        self.update()

    def get_drawer_width(self):
        return self.maximumWidth()

    def set_drawer_width(self, v):
        self.setFixedWidth(max(0, int(v)))

    drawerWidth = Property(int, get_drawer_width, set_drawer_width)

    def get_drawer_height(self):
        return self.maximumHeight()

    def set_drawer_height(self, v):
        self.setFixedHeight(max(0, int(v)))

    drawerHeight = Property(int, get_drawer_height, set_drawer_height)

    def paintEvent(self, _e):
        if self.width() < 4 or self.height() < 4:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rad = self._radius
        pal = self._palette

        if pal and pal.is_low:
            sp = pal.spec
            p.setBrush(QColor(*sp["panel"]))
            p.setPen(QPen(QColor(*sp["panel_border"]), 1.0))
            p.drawRoundedRect(r, rad, rad)
            p.end()
            return

        if pal and pal.is_neon:
            sp = pal.spec
            acc = pal.accent
            pcol = sp["panel_solid"] if self._solid else sp["panel"]
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(*pcol))
            p.drawRoundedRect(r, rad, rad)
            for lw, al in ((4.5, 22), (2.2, 65), (1.0, 195)):
                p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), al), lw))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r, rad, rad)
            p.end()
            return

        if pal and pal.is_white:
            sp = pal.spec
            pcol = sp["panel_solid"] if self._solid else sp["panel"]
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(*pcol))
            p.drawRoundedRect(r, rad, rad)
            sheen = QLinearGradient(r.topLeft(), QPointF(r.left(), r.top() + r.height() * 0.45))
            sheen.setColorAt(0.0, QColor(255, 255, 255, 95))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setBrush(QBrush(sheen))
            p.drawRoundedRect(r, rad, rad)
            p.setPen(QPen(QColor(255, 255, 255, 240), 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, rad, rad)
            p.end()
            return

        body = QLinearGradient(r.topLeft(), r.bottomRight())
        if self._solid:
            body.setColorAt(0.0, QColor(20, 22, 28, 240))
            body.setColorAt(1.0, QColor(12, 14, 18, 246))
        else:
            body.setColorAt(0.0, QColor(15, 15, 20, 175))
            body.setColorAt(0.55, QColor(13, 14, 19, 165))
            body.setColorAt(1.0, QColor(10, 11, 15, 182))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(body))
        p.drawRoundedRect(r, rad, rad)

        clip = QPainterPath()
        clip.addRoundedRect(r, rad, rad)
        p.save()
        p.setClipPath(clip)
        sheen = QLinearGradient(r.topLeft(), QPointF(r.left(), r.top() + r.height() * 0.45))
        sheen.setColorAt(0.0, QColor(255, 255, 255, 26))
        sheen.setColorAt(0.45, QColor(255, 255, 255, 8))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setBrush(QBrush(sheen))
        p.drawRect(QRectF(r.left(), r.top(), r.width(), r.height() * 0.48))

        tcol = QColor(pal.accent if pal else self._tint)
        tcol.setAlpha(16)
        p.setBrush(tcol)
        p.drawRect(r)
        p.restore()

        rim = QLinearGradient(r.topLeft(), r.bottomRight())
        rim.setColorAt(0.0, QColor(255, 255, 255, 76))
        rim.setColorAt(0.45, QColor(255, 255, 255, 24))
        rim.setColorAt(1.0, QColor(255, 255, 255, 42))
        p.setPen(QPen(QBrush(rim), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r, rad, rad)
        p.end()


def _normalize_accent(color):
    """Return a luminous QColor suitable for glass accents from an RGB tuple/color."""
    c = QColor(*color) if isinstance(color, (tuple, list)) else (QColor(color) if color else QColor(ACCENT))
    if not c.isValid():
        return QColor(ACCENT)
    h, s, v, _ = c.getHsvF()
    if s < 0.25:
        base = QColor(ACCENT)
        return QColor(
            int(c.red() * 0.35 + base.red() * 0.65),
            int(c.green() * 0.35 + base.green() * 0.65),
            int(c.blue() * 0.35 + base.blue() * 0.65),
        )
    if v < 0.62:
        c = QColor.fromHsvF(max(0.0, h), min(1.0, max(s, 0.55)), 0.78)
    return c


class GlassToggleSwitch(QCheckBox):
    """Custom PySide6 liquid-glass pill toggle switch with morphing thumb physics."""

    def __init__(self, text="", left_label=None, right_label=None, parent=None):
        super().__init__(text, parent)
        self._left_label = left_label
        self._right_label = right_label
        self._accent = QColor(ACCENT)
        self._palette = None
        self._pos = 1.0 if self.isChecked() else 0.0
        self._hovered = False

        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)

        self._anim = QPropertyAnimation(self, b"thumbPos", self)
        self._anim.setDuration(220)
        curve = QEasingCurve(QEasingCurve.OutBack)
        curve.setOvershoot(0.9)
        self._anim.setEasingCurve(curve)

        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def bind_palette(self, palette):
        self._palette = palette
        self._accent = QColor(palette.accent)
        self.update()

    def get_thumb_pos(self):
        return self._pos

    def set_thumb_pos(self, v):
        self._pos = float(v)
        self.update()

    thumbPos = Property(float, get_thumb_pos, set_thumb_pos)

    def set_accent(self, color):
        self._accent = _normalize_accent(color)
        self.update()

    def _animate_to(self, target, animate=True):
        self._anim.stop()
        if animate and self.isVisible():
            self._anim.setStartValue(self._pos)
            self._anim.setEndValue(float(target))
            self._anim.start()
        else:
            self._pos = float(target)
            self.update()

    def setChecked(self, checked):
        super().setChecked(bool(checked))
        self._animate_to(1.0 if checked else 0.0, animate=self.isVisible())

    def nextCheckState(self):
        super().nextCheckState()
        self._animate_to(1.0 if self.isChecked() else 0.0, animate=True)

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def sizeHint(self):
        fm = QFontMetrics(self.font())
        if self._left_label is not None and self._right_label is not None:
            lw = fm.horizontalAdvance(self._left_label)
            rw = fm.horizontalAdvance(self._right_label)
            return QSize(10 + lw + 7 + 38 + 7 + rw + 10, 30)
        tw = fm.horizontalAdvance(self.text().strip()) if self.text().strip() else 0
        w = 42 + (10 + tw + 4 if tw else 0)
        return QSize(w, 26)

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.42)

        t = max(0.0, min(1.0, self._pos))
        dual = self._left_label is not None and self._right_label is not None
        fm = QFontMetrics(self.font())
        pal = self._palette
        is_dark = pal.spec["is_dark"] if pal else True
        is_low = pal.is_low if pal else False
        is_neon = pal.is_neon if pal else False
        acc = pal.accent if pal else self._accent

        if dual:
            outer_r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            outer_rad = outer_r.height() * 0.5
            if is_low:
                p.setBrush(QColor(22, 23, 30))
                p.setPen(QPen(QColor(46, 48, 60), 1.0))
            elif is_dark:
                cap_grad = QLinearGradient(outer_r.topLeft(), outer_r.bottomLeft())
                cap_grad.setColorAt(0.0, QColor(255, 255, 255, 24 if self._hovered else 18))
                cap_grad.setColorAt(1.0, QColor(255, 255, 255, 10))
                p.setBrush(QBrush(cap_grad))
                b_col = QColor(acc.red(), acc.green(), acc.blue(), 120) if is_neon else QColor(255, 255, 255, 58 if self._hovered else 40)
                p.setPen(QPen(b_col, 1.0))
            else:
                p.setBrush(QColor(255, 255, 255, 185 if self._hovered else 155))
                p.setPen(QPen(QColor(255, 255, 255, 245), 1.0))
            p.drawRoundedRect(outer_r, outer_rad, outer_rad)

            lw = fm.horizontalAdvance(self._left_label)
            track_w, track_h = 38.0, 20.0
            track_x = 10.0 + lw + 7.0
            track_y = (self.height() - track_h) * 0.5
            track = QRectF(track_x, track_y, track_w, track_h)
        else:
            track_w, track_h = 42.0, 22.0
            track = QRectF(0.5, (self.height() - track_h) * 0.5, track_w, track_h)

        rad = track.height() * 0.5

        if not is_low and t > 0.02:
            if is_neon:
                for lw_n, al_n in ((4.0, int(45 * t)), (2.0, int(95 * t))):
                    p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), al_n), lw_n))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(track, rad, rad)
            else:
                glow = QRadialGradient(track.center(), track.width() * 0.72)
                gc0 = QColor(acc.red(), acc.green(), acc.blue(), int(72 * t))
                gc1 = QColor(acc.red(), acc.green(), acc.blue(), 0)
                glow.setColorAt(0.0, gc0)
                glow.setColorAt(1.0, gc1)
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(glow))
                p.drawRoundedRect(track.adjusted(-3, -3, 3, 3), rad + 3, rad + 3)

        if is_dark:
            off_bg = QColor(34, 36, 44, 255) if is_low else QColor(255, 255, 255, 36 if self._hovered else 28)
        else:
            off_bg = QColor(20, 22, 26, 46 if self._hovered else 36)
        on_bg = QColor(acc.red(), acc.green(), acc.blue(), 205 if self._hovered else 188)
        tr_col = QColor(
            int(off_bg.red() + (on_bg.red() - off_bg.red()) * t),
            int(off_bg.green() + (on_bg.green() - off_bg.green()) * t),
            int(off_bg.blue() + (on_bg.blue() - off_bg.blue()) * t),
            int(off_bg.alpha() + (on_bg.alpha() - off_bg.alpha()) * t),
        )
        p.setPen(Qt.NoPen)
        p.setBrush(tr_col)
        p.drawRoundedRect(track, rad, rad)

        if is_low:
            p.setPen(QPen(QColor(56, 58, 72), 1.0))
        elif is_neon:
            p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), int(110 + 115 * t)), 1.0))
        elif is_dark:
            rim = QLinearGradient(track.topLeft(), track.bottomLeft())
            rim.setColorAt(0.0, QColor(255, 255, 255, int(65 + 45 * t)))
            rim.setColorAt(1.0, QColor(255, 255, 255, 26))
            p.setPen(QPen(QBrush(rim), 1.0))
        else:
            p.setPen(QPen(QColor(255, 255, 255, 235), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(track, rad, rad)

        margin = 2.5
        thumb_d = track.height() - 2.0 * margin
        stretch = 0.0 if is_low else math.sin(t * math.pi)
        thumb_w = thumb_d * (1.0 + 0.34 * stretch)
        min_cx = track.left() + margin + thumb_d * 0.5
        max_cx = track.right() - margin - thumb_d * 0.5
        raw_cx = min_cx + (max_cx - min_cx) * self._pos
        thumb_x = max(track.left() + 1.2, min(track.right() - 1.2 - thumb_w, raw_cx - thumb_w * 0.5))
        thumb_rect = QRectF(thumb_x, track.top() + margin, thumb_w, thumb_d)
        thumb_rad = thumb_d * 0.5

        if not is_low:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 56))
            p.drawRoundedRect(thumb_rect.translated(0.0, 1.3), thumb_rad, thumb_rad)
            p.setBrush(QColor(0, 0, 0, 28))
            p.drawRoundedRect(thumb_rect.adjusted(-0.6, 0.5, 0.6, 2.0), thumb_rad + 0.5, thumb_rad + 0.5)

        if is_low:
            p.setBrush(QColor("#eef2f6"))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(thumb_rect, thumb_rad, thumb_rad)
        else:
            tg = QLinearGradient(thumb_rect.topLeft(), thumb_rect.bottomLeft())
            tg.setColorAt(0.0, QColor(255, 255, 255, 252))
            tg.setColorAt(0.55, QColor(242, 247, 251, 244))
            tg.setColorAt(1.0, QColor(216, 226, 234, 232))
            p.setBrush(QBrush(tg))
            p.setPen(QPen(QColor(255, 255, 255, 210), 0.8))
            p.drawRoundedRect(thumb_rect, thumb_rad, thumb_rad)

            inner = thumb_rect.adjusted(2.2, 1.5, -2.2, -thumb_d * 0.48)
            if inner.width() > 2.0 and inner.height() > 1.0:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 130))
                p.drawRoundedRect(inner, inner.height() * 0.5, inner.height() * 0.5)

        if dual:
            f = QFont(self.font())
            f.setPixelSize(12)
            base_fg = pal.panel_text_color if pal else QColor(242, 248, 252)
            mut_fg = pal.panel_muted_color if pal else QColor(168, 178, 190)
            f.setWeight(QFont.Bold if t < 0.5 else QFont.Medium)
            p.setFont(f)
            lc = QColor(
                int(base_fg.red() + (mut_fg.red() - base_fg.red()) * t),
                int(base_fg.green() + (mut_fg.green() - base_fg.green()) * t),
                int(base_fg.blue() + (mut_fg.blue() - base_fg.blue()) * t),
            )
            p.setPen(lc)
            left_rect = QRectF(10.0, 0.0, lw + 2.0, self.height())
            p.drawText(left_rect, Qt.AlignVCenter | Qt.AlignLeft, self._left_label)

            f.setWeight(QFont.Bold if t >= 0.5 else QFont.Medium)
            p.setFont(f)
            pro_col = pal.accent_text if pal else acc
            rc = QColor(
                int(mut_fg.red() + (pro_col.red() - mut_fg.red()) * t),
                int(mut_fg.green() + (pro_col.green() - mut_fg.green()) * t),
                int(mut_fg.blue() + (pro_col.blue() - mut_fg.blue()) * t),
            )
            p.setPen(rc)
            right_rect = QRectF(track.right() + 7.0, 0.0, self.width() - track.right() - 15.0, self.height())
            p.drawText(right_rect, Qt.AlignVCenter | Qt.AlignLeft, self._right_label)
        else:
            lbl = self.text().strip()
            if lbl:
                p.setFont(self.font())
                fg = QColor(pal.panel_text_color if pal else "#edf2f7")
                fg.setAlpha(int(206 + 49 * max(t, 0.4 if self._hovered else 0.0)))
                p.setPen(fg)
                txt_rect = QRectF(track.right() + 10.0, 0.0, self.width() - track.right() - 10.0, self.height())
                p.drawText(txt_rect, Qt.AlignVCenter | Qt.AlignLeft, lbl)

        p.end()


# ------------------------------------------------------------ rotary dial
class RotaryDial(QWidget):
    """Smooth liquid-glass rotary knob with inline click-to-type readout."""
    def __init__(self, title, vmin, vmax, default, step=0.5, bipolar=True,
                 fmt_fn=None, on_change=None, size=76, parent=None):
        super().__init__(parent)
        self.title = title
        self.vmin = float(vmin)
        self.vmax = float(vmax)
        self.default = float(default)
        self.value = float(default)
        self.step = float(step)
        self.bipolar = bipolar
        self.fmt_fn = fmt_fn or (lambda v: f"{v:+.1f}")
        self.on_change = on_change
        self.dial_size = size
        self._dragging = False
        self._drag_y = 0.0
        self._drag_val = 0.0
        self._hover = False
        self._palette = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(3)

        self.knob = _DialCanvas(self)
        self.knob.setFixedSize(size, size)
        lay.addWidget(self.knob, 0, Qt.AlignHCenter)

        self.val_ctrl = InlineValueControl(
            self.fmt_fn(self.value),
            lambda: f"{self.value:g}",
            self._commit_typed,
            tip="Click to type exact value",
            min_w=64,
        )
        self.val_btn = self.val_ctrl.btn
        lay.addWidget(self.val_ctrl, 0, Qt.AlignHCenter)

        self.lbl = QLabel(title)
        self.lbl.setAlignment(Qt.AlignCenter)
        self.lbl.setStyleSheet("font-size: 11px; color: #b5bec8; font-weight: 600; background: transparent;")
        lay.addWidget(self.lbl, 0, Qt.AlignHCenter)

    def bind_palette(self, palette):
        self._palette = palette
        self.lbl.setStyleSheet(
            f"font-size: 11px; color: {palette.panel_muted_color.name()}; font-weight: 600; background: transparent;"
        )
        self.knob.update()

    def set_value(self, v, emit=False):
        v = max(self.vmin, min(self.vmax, float(v)))
        self.value = round(v / self.step) * self.step if self.step > 0 else v
        self.value = round(self.value, 2)
        self.val_ctrl.setText(self.fmt_fn(self.value))
        self.knob.update()
        if emit and self.on_change:
            self.on_change(self.value)

    def _commit_typed(self, raw):
        try:
            v = float(raw.strip().replace(",", "."))
        except ValueError:
            return
        self.set_value(v, emit=True)


class _DialCanvas(QWidget):
    def __init__(self, dial):
        super().__init__(dial)
        self.dial = dial
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip(f"{dial.title}: drag up/down, scroll, or double-click to reset")

    def enterEvent(self, e):
        self.dial._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.dial._hover = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.dial._dragging = True
            self.dial._drag_y = e.globalPosition().y()
            self.dial._drag_val = self.dial.value
            self.setCursor(Qt.ClosedHandCursor)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.dial._dragging:
            dy = self.dial._drag_y - e.globalPosition().y()
            span = self.dial.vmax - self.dial.vmin
            new_v = self.dial._drag_val + (dy / 140.0) * span
            self.dial.set_value(new_v, emit=True)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.dial._dragging and e.button() == Qt.LeftButton:
            self.dial._dragging = False
            self.setCursor(Qt.OpenHandCursor)
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.dial.set_value(self.dial.default, emit=True)
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def wheelEvent(self, e):
        delta = 1 if e.angleDelta().y() > 0 else -1
        self.dial.set_value(self.dial.value + delta * self.dial.step, emit=True)
        e.accept()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        s = min(self.width(), self.height())
        pad = 7.0
        arc_r = QRectF(pad, pad, s - 2 * pad, s - 2 * pad)
        cx, cy = self.width() / 2.0, self.height() / 2.0

        pal = self.dial._palette
        acc = pal.accent if pal else QColor(ACCENT)
        is_dark = pal.spec["is_dark"] if pal else True
        is_neon = pal.is_neon if pal else False
        is_low = pal.is_low if pal else False

        groove_col = QColor(46, 48, 60) if is_low else (QColor(255, 255, 255, 36) if is_dark else QColor(20, 22, 26, 36))
        p.setPen(QPen(groove_col, 4.0, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(arc_r, 225 * 16, -270 * 16)

        frac = (self.dial.value - self.dial.vmin) / max(1e-6, self.dial.vmax - self.dial.vmin)
        if self.dial.bipolar:
            def_frac = (self.dial.default - self.dial.vmin) / max(1e-6, self.dial.vmax - self.dial.vmin)
            a0 = (225.0 - 270.0 * def_frac) * 16.0
            da = (-270.0 * (frac - def_frac)) * 16.0
        else:
            a0 = 225.0 * 16.0
            da = (-270.0 * frac) * 16.0

        if abs(da) > 4:
            if is_neon:
                p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 65), 8.0, Qt.SolidLine, Qt.RoundCap))
                p.drawArc(arc_r, int(round(a0)), int(round(da)))
            p.setPen(QPen(acc, 4.2, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(arc_r, int(round(a0)), int(round(da)))

        cap_r = QRectF(pad + 8, pad + 8, s - 2 * (pad + 8), s - 2 * (pad + 8))
        if is_low:
            p.setBrush(QColor(26, 28, 36))
            p.setPen(QPen(QColor(56, 58, 74), 1.0))
        elif is_dark:
            cap_grad = QLinearGradient(cap_r.topLeft(), cap_r.bottomRight())
            cap_grad.setColorAt(0.0, QColor(42, 48, 58, 220))
            cap_grad.setColorAt(1.0, QColor(18, 22, 28, 240))
            p.setBrush(QBrush(cap_grad))
            bd_col = QColor(acc.red(), acc.green(), acc.blue(), 145 if self.dial._hover else 75) if is_neon else QColor(255, 255, 255, 78 if self.dial._hover else 42)
            p.setPen(QPen(bd_col, 1.1))
        else:
            cap_grad = QLinearGradient(cap_r.topLeft(), cap_r.bottomRight())
            cap_grad.setColorAt(0.0, QColor(255, 255, 255, 245))
            cap_grad.setColorAt(1.0, QColor(228, 234, 242, 240))
            p.setBrush(QBrush(cap_grad))
            p.setPen(QPen(QColor(255, 255, 255, 250), 1.1))
        p.drawEllipse(cap_r)

        ang_deg = 225.0 - 270.0 * frac
        rad = np.deg2rad(ang_deg)
        r_in = (cap_r.width() / 2.0) * 0.35
        r_out = (cap_r.width() / 2.0) * 0.78
        p1 = QPointF(cx + r_in * np.cos(rad), cy - r_in * np.sin(rad))
        p2 = QPointF(cx + r_out * np.cos(rad), cy - r_out * np.sin(rad))
        idle_col = pal.panel_text_color if pal else QColor("#eef3f7")
        p.setPen(QPen(acc if abs(self.dial.value - self.dial.default) > 1e-4 else idle_col,
                      2.4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(p1, p2)
        p.end()


# ------------------------------------------------------------ icon buttons
class IconButton(QPushButton):
    """Animated custom-drawn icon button."""
    def __init__(self, kind, size=44, accent=False, bare=False, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.accent = accent
        self.bare = bare
        self.active = False
        self.sub_mode = "off"
        self._hover = 0.0
        self._palette = None
        self.setFixedSize(size, size)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self._anim = QPropertyAnimation(self, b"hoverLevel", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)

    def get_hover(self):
        return self._hover

    def set_hover(self, v):
        self._hover = v
        self.update()

    hoverLevel = Property(float, get_hover, set_hover)

    def enterEvent(self, e):
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(1.0)
        self._anim.start()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(0.0)
        self._anim.start()
        super().leaveEvent(e)

    def set_kind(self, kind):
        self.kind = kind
        self.update()

    def set_active(self, active):
        self.active = bool(active)
        self.update()

    def bind_palette(self, palette):
        self._palette = palette
        self.update()

    def set_sub_mode(self, mode):
        self.sub_mode = mode
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        inset = 2.0 - 1.2 * self._hover if self.accent else 1.5 - 0.5 * self._hover
        r = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        cx, cy, s = r.center().x(), r.center().y(), min(r.width(), r.height())

        pal = self._palette
        acc = pal.accent if pal else QColor(ACCENT)
        is_dark = pal.effective_dark if pal else True
        is_low = pal.is_low if pal else False
        is_neon = pal.is_neon if pal else False
        fg_idle = pal.text_color if pal else QColor(235, 240, 245)

        if self.accent:
            if is_neon:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), int(70 + 60 * self._hover)), 5.0))
                p.drawEllipse(r.adjusted(-1, -1, 1, 1))
            base = QColor(acc)
            if self.isDown():
                base = base.darker(112)
            elif self._hover > 0:
                base = QColor(
                    min(255, int(base.red() + 28 * self._hover)),
                    min(255, int(base.green() + 18 * self._hover)),
                    min(255, int(base.blue() + 15 * self._hover)),
                )
            p.setBrush(base)
            p.setPen(QPen(QColor(255, 255, 255, 70), 1.0))
            p.drawEllipse(r)
        elif self.bare:
            if not is_low:
                glow_alpha = int((68 if self.active else 34) + 45 * self._hover)
                g = QRadialGradient(QPointF(cx, cy), s * 0.56)
                gc = QColor(acc if self.active else fg_idle)
                gc.setAlpha(glow_alpha if not is_neon else int(glow_alpha * 1.35))
                g.setColorAt(0.0, gc)
                gc2 = QColor(gc); gc2.setAlpha(0)
                g.setColorAt(1.0, gc2)
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(g))
                p.drawEllipse(r)
            if self._hover > 0.05 or self.active:
                fill_bg = QColor(acc.red(), acc.green(), acc.blue(), 34 if self.active else 16) if (is_neon or not is_dark) else QColor(255, 255, 255, int(18 * self._hover + (22 if self.active else 0)))
                p.setBrush(fill_bg)
                p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), int((160 if is_neon else 125) if self.active else 55 * self._hover)), 1.0))
                p.drawEllipse(r)
        else:
            if is_low:
                p.setBrush(QColor(26, 28, 36))
                p.setPen(QPen(QColor(acc if self.active else "#343746"), 1.0))
            elif is_dark:
                alpha = int((65 if self.active else 26) + 34 * self._hover)
                p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 42) if is_neon else QColor(255, 255, 255, alpha))
                bd = QColor(acc.red(), acc.green(), acc.blue(), int(125 + 85 * self._hover)) if is_neon else QColor(255, 255, 255, int(28 + 42 * self._hover))
                p.setPen(QPen(bd, 1.0))
            else:
                p.setBrush(QColor(255, 255, 255, int(165 + 55 * self._hover)))
                p.setPen(QPen(QColor(255, 255, 255, 240), 1.0))
            p.drawEllipse(r)

        if self.accent:
            col = QColor(8, 12, 14) if rel_luminance((acc.red(), acc.green(), acc.blue())) > 0.36 else QColor("#ffffff")
        elif self.active:
            col = QColor(pal.accent_text if pal else acc)
        else:
            col = QColor(fg_idle.red(), fg_idle.green(), fg_idle.blue(), int(195 + 60 * self._hover))

        p.setBrush(col)
        p.setPen(Qt.NoPen)

        if self.kind == "play":
            u = s * 0.22
            p.drawPolygon(QPolygonF([QPointF(cx - u * 0.65, cy - u * 1.15),
                                     QPointF(cx - u * 0.65, cy + u * 1.15),
                                     QPointF(cx + u * 1.25, cy)]))
        elif self.kind == "pause":
            w, h = s * 0.10, s * 0.38
            p.drawRoundedRect(QRectF(cx - w * 1.7, cy - h / 2, w, h), 2, 2)
            p.drawRoundedRect(QRectF(cx + w * 0.7, cy - h / 2, w, h), 2, 2)
        elif self.kind in ("prev", "next"):
            u = s * 0.15
            d = -1 if self.kind == "prev" else 1
            p.drawPolygon(QPolygonF([QPointF(cx - d * u * 0.2, cy - u * 1.2),
                                     QPointF(cx - d * u * 0.2, cy + u * 1.2),
                                     QPointF(cx + d * u * 1.4, cy)]))
            p.drawRoundedRect(QRectF(cx + (d * -u * 1.0) - u * 0.2, cy - u * 1.2, u * 0.4, u * 2.4), 1, 1)
        elif self.kind == "lyrics":
            h = 2.4
            for dy, wd in ((-5.5, 11), (0, 17), (5.5, 11)):
                p.drawRoundedRect(QRectF(cx - wd / 2, cy + dy - h / 2, wd, h), 1.2, 1.2)
        elif self.kind == "files":
            pen = QPen(col, 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            path = QPainterPath()
            w, h = s * 0.46, s * 0.36
            x0, y0 = cx - w / 2, cy - h / 2
            path.moveTo(x0, y0 + 2)
            path.lineTo(x0, y0 + h - 2)
            path.quadTo(x0, y0 + h, x0 + 2, y0 + h)
            path.lineTo(x0 + w - 2, y0 + h)
            path.quadTo(x0 + w, y0 + h, x0 + w, y0 + h - 2)
            path.lineTo(x0 + w, y0 + h * 0.30 + 2)
            path.quadTo(x0 + w, y0 + h * 0.30, x0 + w - 2, y0 + h * 0.30)
            path.lineTo(x0 + w * 0.48, y0 + h * 0.30)
            path.lineTo(x0 + w * 0.36, y0)
            path.lineTo(x0 + 2, y0)
            path.quadTo(x0, y0, x0, y0 + 2)
            p.drawPath(path)
        elif self.kind == "eq":
            pen = QPen(col, 1.7, Qt.SolidLine, Qt.RoundCap)
            p.setPen(pen)
            for dx, _ in ((-5.5, -2.5), (0.0, 3.0), (5.5, -1.0)):
                p.drawLine(QPointF(cx + dx, cy - 7.5), QPointF(cx + dx, cy + 7.5))
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            for dx, ky in ((-5.5, -2.5), (0.0, 3.0), (5.5, -1.0)):
                p.drawEllipse(QPointF(cx + dx, cy + ky), 2.3, 2.3)
        elif self.kind == "settings":
            pen = QPen(col, 1.7, Qt.SolidLine, Qt.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), 3.6, 3.6)
            p.drawEllipse(QPointF(cx, cy), 6.8, 6.8)
            for ang in range(0, 360, 45):
                rad = np.deg2rad(ang)
                p.drawLine(
                    QPointF(cx + 6.8 * np.cos(rad), cy + 6.8 * np.sin(rad)),
                    QPointF(cx + 9.0 * np.cos(rad), cy + 9.0 * np.sin(rad)),
                )
        elif self.kind == "shuffle":
            p.save()
            p.translate(cx, cy)
            sc = min(1.0, s / 34.0)
            p.scale(sc, sc)
            p.translate(-cx, -cy)
            pen = QPen(col, 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            w, h = 7.5, 4.8
            p.drawLine(QPointF(cx - w, cy - h), QPointF(cx - 2.0, cy - h))
            p.drawLine(QPointF(cx - 2.0, cy - h), QPointF(cx + 2.5, cy + h))
            p.drawLine(QPointF(cx + 2.5, cy + h), QPointF(cx + w, cy + h))
            p.drawLine(QPointF(cx - w, cy + h), QPointF(cx - 2.0, cy + h))
            p.drawLine(QPointF(cx - 2.0, cy + h), QPointF(cx + 2.5, cy - h))
            p.drawLine(QPointF(cx + 2.5, cy - h), QPointF(cx + w, cy - h))
            p.drawLine(QPointF(cx + w - 2.6, cy - h - 2.3), QPointF(cx + w, cy - h))
            p.drawLine(QPointF(cx + w - 2.6, cy - h + 2.3), QPointF(cx + w, cy - h))
            p.drawLine(QPointF(cx + w - 2.6, cy + h - 2.3), QPointF(cx + w, cy + h))
            p.drawLine(QPointF(cx + w - 2.6, cy + h + 2.3), QPointF(cx + w, cy + h))
            if self.active:
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(cx, cy + 10.5), 1.8, 1.8)
            p.restore()
        elif self.kind == "loop":
            p.save()
            p.translate(cx, cy)
            sc = min(1.0, s / 34.0)
            p.scale(sc, sc)
            p.translate(-cx, -cy)
            if self.sub_mode == "all":
                # Crisp miniature folder silhouette surrounded by circular loop arrows
                pen = QPen(col, 1.55, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                arc_r = 9.4
                arc_rect = QRectF(cx - arc_r, cy - arc_r - 0.5, arc_r * 2.0, arc_r * 2.0)
                # Top circular arc (clockwise from 155 deg to 25 deg)
                p.drawArc(arc_rect, 25 * 16, 130 * 16)
                # Bottom circular arc (clockwise from 335 deg to 205 deg)
                p.drawArc(arc_rect, 205 * 16, 130 * 16)

                # Top-right arrowhead (clockwise)
                tx = cx + arc_r * math.cos(math.radians(25))
                ty = (cy - 0.5) - arc_r * math.sin(math.radians(25))
                p.drawLine(QPointF(tx - 3.6, ty - 0.8), QPointF(tx, ty))
                p.drawLine(QPointF(tx - 0.2, ty - 3.6), QPointF(tx, ty))

                # Bottom-left arrowhead (clockwise)
                bx = cx + arc_r * math.cos(math.radians(205))
                by = (cy - 0.5) - arc_r * math.sin(math.radians(205))
                p.drawLine(QPointF(bx + 3.6, by + 0.8), QPointF(bx, by))
                p.drawLine(QPointF(bx + 0.2, by + 3.6), QPointF(bx, by))

                # Miniature folder silhouette centered inside the loop ring
                fw, fh = 10.6, 7.6
                fx0, fy0 = cx - fw / 2.0, cy - fh / 2.0 - 0.3
                fpath = QPainterPath()
                fpath.moveTo(fx0, fy0 + 1.3)
                fpath.lineTo(fx0, fy0 + fh - 1.3)
                fpath.quadTo(fx0, fy0 + fh, fx0 + 1.3, fy0 + fh)
                fpath.lineTo(fx0 + fw - 1.3, fy0 + fh)
                fpath.quadTo(fx0 + fw, fy0 + fh, fx0 + fw, fy0 + fh - 1.3)
                fpath.lineTo(fx0 + fw, fy0 + fh * 0.30 + 1.1)
                fpath.quadTo(fx0 + fw, fy0 + fh * 0.30, fx0 + fw - 1.1, fy0 + fh * 0.30)
                fpath.lineTo(fx0 + fw * 0.48, fy0 + fh * 0.30)
                fpath.lineTo(fx0 + fw * 0.35, fy0)
                fpath.lineTo(fx0 + 1.3, fy0)
                fpath.quadTo(fx0, fy0, fx0, fy0 + 1.3)
                p.setPen(QPen(col, 1.35, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.setBrush(QColor(col.red(), col.green(), col.blue(), 46))
                p.drawPath(fpath)
            else:
                pen = QPen(col, 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                w, h = 7.2, 4.6
                p.drawLine(QPointF(cx - w, cy - h + 2.2), QPointF(cx - w, cy - h))
                p.drawLine(QPointF(cx - w, cy - h), QPointF(cx + w, cy - h))
                p.drawLine(QPointF(cx + w - 2.5, cy - h - 2.3), QPointF(cx + w, cy - h))
                p.drawLine(QPointF(cx + w - 2.5, cy - h + 2.3), QPointF(cx + w, cy - h))
                p.drawLine(QPointF(cx + w, cy + h - 2.2), QPointF(cx + w, cy + h))
                p.drawLine(QPointF(cx + w, cy + h), QPointF(cx - w, cy + h))
                p.drawLine(QPointF(cx - w + 2.5, cy + h - 2.3), QPointF(cx - w, cy + h))
                p.drawLine(QPointF(cx - w + 2.5, cy + h + 2.3), QPointF(cx - w, cy + h))
                if self.sub_mode == "one":
                    f = QFont("Segoe UI", 8)
                    f.setBold(True)
                    p.setFont(f)
                    p.drawText(QRectF(cx - 5, cy - 5, 10, 10), Qt.AlignCenter, "1")
            if self.active:
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(cx, cy + 11.2 if self.sub_mode == "all" else cy + 10.5), 1.8, 1.8)
            p.restore()
        p.end()


# ------------------------------------------------------------ glow widget
class CoverGlow(QWidget):
    """Square album art with LRU-cached scaled art & ambient glow by (track, theme, size)."""
    ART = 244
    PAD = 0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.art_size = self.ART
        self.setFixedSize(self.art_size, self.art_size)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self._img = None
        self._track_key = None
        self._theme_id = "black_glass"
        self._palette = None
        self.pix = None
        self.prev_pix = None
        self.color = QColor(ACCENT)
        self._glow_cache = OrderedDict()
        self._art_cache = OrderedDict()
        self._glow_pix = self._get_or_render_glow(self.color, self.art_size)
        self._fade = 1.0

        self._fade_anim = QPropertyAnimation(self, b"coverFade", self)
        self._fade_anim.setDuration(360)
        self._fade_anim.setEasingCurve(QEasingCurve.OutCubic)

    def bind_palette(self, palette):
        self._palette = palette
        self.set_theme_id(palette.theme_id)

    def set_theme_id(self, theme_id):
        if theme_id != self._theme_id:
            self._theme_id = theme_id
            self._glow_pix = self._get_or_render_glow(self.color, self.art_size)
            self.pix = self._get_or_render_art(self._img, self.art_size) if self._img else None
            self.update()
            if self.parentWidget() is not None:
                self.parentWidget().update()

    def _lru_put(self, cache, key, val, limit=8):
        if key in cache:
            cache.move_to_end(key)
        cache[key] = val
        while len(cache) > limit:
            cache.popitem(last=False)

    def _get_or_render_glow(self, color, size):
        size_step = max(64, int(round(size / 8.0) * 8))
        pal = self._palette
        if pal and pal.is_low:
            return None
        glow_col = QColor(pal.accent if (pal and pal.is_neon) else color)
        n = size_step + (170 if (pal and pal.is_neon) else 144)
        key = (glow_col.name() if (pal and pal.is_neon) else (self._track_key or glow_col.name()), self._theme_id, n)
        if key in self._glow_cache:
            self._glow_cache.move_to_end(key)
            return self._glow_cache[key]
        pm = QPixmap(n, n)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        c = QPointF(n / 2.0, n / 2.0)
        g = QRadialGradient(c, n / 2.0)
        if pal and pal.is_neon:
            stops = ((0.0, 215), (0.45, 165), (0.65, 95), (0.84, 34), (1.0, 0))
        elif pal and pal.is_white:
            stops = ((0.0, 120), (0.48, 82), (0.72, 34), (1.0, 0))
        else:
            stops = ((0.0, 165), (0.45, 122), (0.65, 68), (0.82, 24), (1.0, 0))
        for pos, a in stops:
            col = QColor(glow_col)
            col.setAlpha(a)
            g.setColorAt(pos, col)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(g))
        p.drawRect(0, 0, n, n)
        p.end()
        self._lru_put(self._glow_cache, key, pm, limit=8)
        return pm

    def _get_or_render_art(self, img, size):
        if img is None:
            return None
        size_step = max(48, int(size))
        pal = self._palette
        key = (self._track_key or id(img), self._theme_id, size_step)
        if key in self._art_cache:
            self._art_cache.move_to_end(key)
            return self._art_cache[key]
        raw = pil_to_pixmap(img.convert("RGB").resize((size_step, size_step), Image.LANCZOS))
        out = QPixmap(size_step, size_step)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        rad = max(10.0, min(18.0, size_step * 0.08))
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, size_step, size_step), rad, rad)
        p.setClipPath(path)
        p.drawPixmap(0, 0, raw)
        if not (pal and pal.is_low):
            sheen = QLinearGradient(0, 0, 0, size_step * 0.35)
            sheen.setColorAt(0.0, QColor(255, 255, 255, 28))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(0, 0, size_step, int(size_step * 0.35), QBrush(sheen))
        p.setClipping(False)
        if pal and pal.is_neon:
            bd = QColor(pal.accent.red(), pal.accent.green(), pal.accent.blue(), 190)
        elif pal and pal.is_white:
            bd = QColor(255, 255, 255, 220)
        elif pal and pal.is_low:
            bd = QColor(48, 50, 62, 255)
        else:
            bd = QColor(255, 255, 255, 48)
        p.setPen(QPen(bd, 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, size_step - 1, size_step - 1), rad, rad)
        p.end()
        self._lru_put(self._art_cache, key, out, limit=8)
        return out

    def set_art_size(self, size):
        sz = max(48, int(size))
        if sz == self.art_size:
            return
        self.art_size = sz
        self.setFixedSize(sz, sz)
        self._glow_pix = self._get_or_render_glow(self.color, sz)
        if self._img is not None:
            q_sz = max(48, int(round(sz / 16.0) * 16))
            base_pm = self._get_or_render_art(self._img, q_sz)
            if base_pm is not None and base_pm.width() != sz:
                self.pix = base_pm.scaled(sz, sz, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            else:
                self.pix = base_pm
        else:
            self.pix = None
        if self.prev_pix is not None:
            self.prev_pix = self.prev_pix.scaled(sz, sz, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self.update()

    def get_fade(self):
        return self._fade

    def set_fade(self, v):
        self._fade = v
        self.update()

    coverFade = Property(float, get_fade, set_fade)

    def set_cover(self, img, color, track_key=None):
        self.prev_pix = self.pix
        self._img = img
        self._track_key = track_key or ("none" if img is None else str(id(img)))
        self.color = QColor(*color) if color else QColor(ACCENT)
        self._glow_pix = self._get_or_render_glow(self.color, self.art_size)
        self.pix = self._get_or_render_art(img, self.art_size) if img else None
        self._fade_anim.stop()
        if self._palette and self._palette.is_low:
            self._fade = 1.0
            self.prev_pix = None
            self.update()
        else:
            self._fade = 0.0
            self._fade_anim.setStartValue(0.0)
            self._fade_anim.setEndValue(1.0)
            self._fade_anim.start()
        if self.parentWidget() is not None:
            self.parentWidget().update()

    def paintEvent(self, _e):
        p = QPainter(self)
        s = float(self.art_size)
        r = QRectF(0.0, 0.0, s, s)
        rad = max(10.0, min(18.0, s * 0.08))
        pal = self._palette
        if not self.pix:
            p.setRenderHint(QPainter.Antialiasing)
            p.setOpacity(self._fade)
            if pal and pal.is_low:
                p.setBrush(QColor(20, 20, 26))
                p.setPen(QPen(QColor(46, 48, 60), 1.0))
            elif pal and pal.is_white:
                p.setBrush(QColor(255, 255, 255, 165))
                p.setPen(QPen(QColor(255, 255, 255, 240), 1.0))
            else:
                p.setBrush(QColor(255, 255, 255, 20))
                p.setPen(QPen(QColor(255, 255, 255, 42), 1.0))
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)
            note_col = pal.muted_color if pal else QColor(255, 255, 255, 70)
            p.setPen(QColor(note_col.red(), note_col.green(), note_col.blue(), 110))
            p.setFont(QFont("Segoe UI", max(18, int(s * 0.14))))
            p.drawText(r, Qt.AlignCenter, "\u266b")
        if self.prev_pix and self._fade < 1.0:
            p.setOpacity(1.0 - self._fade)
            p.drawPixmap(0, 0, self.prev_pix)
        if self.pix:
            p.setOpacity(self._fade)
            p.drawPixmap(0, 0, self.pix)
        p.end()


class StageCanvas(QWidget):
    """Central stage container drawing pre-rendered cover radial glow behind positioned widgets."""
    def __init__(self, win, parent=None):
        super().__init__(parent)
        self._win = win
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)
        self.setAttribute(Qt.WA_NoSystemBackground, True)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._win._layout_stage()

    def paintEvent(self, _e):
        cov = getattr(self._win, "cover", None)
        pal = getattr(self._win, "theme_pal", None)
        if cov is None or not cov.isVisible() or (pal and pal.is_low):
            return
        pm = cov._glow_pix
        if pm is None or pm.isNull():
            return
        p = QPainter(self)
        c = cov.geometry().center()
        p.drawPixmap(c.x() - pm.width() // 2, c.y() - pm.height() // 2, pm)
        p.end()


# ----------------------------------------------------------- LyricsBlossom-style view
class LyricsBlossomCard(QWidget):
    """Floating borderless LyricsBlossom-inspired view with wrapped non-clipping lines."""
    def __init__(self, on_seek_ts=None, parent=None):
        super().__init__(parent)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.on_seek_ts = on_seek_ts
        self.lines = []
        self.synced = True
        self.idx = -1
        self.line_progress = 0.0
        self.scroll_y = 0.0
        self._t = 1.0
        self._hit_boxes = []
        self._blur_cache = {}
        self._palette = None
        self._last_cache_theme = "black_glass"
        self.setCursor(Qt.PointingHandCursor)

        self.anim = QPropertyAnimation(self, b"glide", self)
        self.anim.setDuration(380)
        self.anim.setEasingCurve(QEasingCurve.InOutCubic)

    def bind_palette(self, palette):
        self._palette = palette
        cid = f"{palette.theme_id}_{palette.effective_dark}"
        if cid != self._last_cache_theme:
            self._last_cache_theme = cid
            self._blur_cache.clear()
        self.update()

    def sizeHint(self):
        return QSize(420, 500)

    def get_drawer_width(self):
        return self.maximumWidth()

    def set_drawer_width(self, v):
        self.setFixedWidth(max(0, int(v)))

    drawerWidth = Property(int, get_drawer_width, set_drawer_width)

    def get_glide(self):
        return self._t

    def set_glide(self, v):
        self._t = v
        self.update()

    glide = Property(float, get_glide, set_glide)

    def set_lines(self, lines, synced, _color=None):
        self.lines = lines
        self.synced = synced
        self.idx = -1
        self.line_progress = 0.0
        self.scroll_y = 0.0
        self._blur_cache.clear()
        self.update()

    def set_state(self, idx, progress):
        if not self.synced:
            return
        changed = (idx != self.idx)
        self.line_progress = max(0.0, min(1.0, float(progress)))
        if changed:
            self.idx = idx
            self.anim.stop()
            self._t = 0.0
            self.anim.setStartValue(0.0)
            self.anim.setEndValue(1.0)
            self.anim.start()
        else:
            self.update()

    def _unsynced_total_height(self, text_w):
        font = QFont("Segoe UI", 1)
        font.setPixelSize(19)
        font.setWeight(QFont.DemiBold)
        fm = QFontMetrics(font)
        total = 32.0
        for _, txt in self.lines:
            rect = fm.boundingRect(QRect(0, 0, int(text_w), 2000), Qt.AlignLeft | Qt.TextWordWrap, txt)
            total += max(30, rect.height()) + 14.0
        return total

    def wheelEvent(self, e):
        if not self.synced and self.lines:
            text_w = max(80.0, self.width() - 40.0)
            max_scroll = max(0.0, self._unsynced_total_height(text_w) - self.height() + 40.0)
            self.scroll_y = max(0.0, min(max_scroll, self.scroll_y - e.angleDelta().y() * 0.45))
            self.update()
            e.accept()
            return
        super().wheelEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.synced and self.on_seek_ts:
            pos = e.position()
            for box, ts in self._hit_boxes:
                if ts is not None and box.contains(pos):
                    self.on_seek_ts(ts)
                    return
        super().mousePressEvent(e)

    def _layout_lines(self, txt, font, text_w):
        tl = QTextLayout(txt, font)
        tl.beginLayout()
        y = 0.0
        lines = []
        while True:
            ln = tl.createLine()
            if not ln.isValid():
                break
            ln.setLineWidth(text_w)
            ln.setPosition(QPointF(0.0, y))
            lines.append(ln)
            y += ln.height() + 3.0
        tl.endLayout()
        return tl, lines, max(1.0, y)

    def _get_blurred_pixmap(self, k, txt, text_w, blur_r=2.2):
        pal = self._palette
        tkey = pal.theme_id if pal else "black_glass"
        dark_eff = pal.effective_dark if pal else True
        key = (k, tkey, dark_eff, int(text_w))
        if key in self._blur_cache:
            return self._blur_cache[key]

        font = QFont("Segoe UI", 1)
        font.setPixelSize(24)
        font.setWeight(QFont.Bold)
        tl, _, total_h = self._layout_lines(txt, font, text_w)

        pad = 14
        iw = max(16, int(text_w) + pad * 2)
        ih = max(16, int(np.ceil(total_h)) + pad * 2)
        qimg = QImage(iw, ih, QImage.Format_RGBA8888)
        qimg.fill(Qt.transparent)
        qp = QPainter(qimg)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.setRenderHint(QPainter.TextAntialiasing)
        base_fg = pal.text_color if pal else QColor(255, 255, 255)
        qp.setPen(QColor(base_fg.red(), base_fg.green(), base_fg.blue(), 235))
        tl.draw(qp, QPointF(pad, pad))
        qp.end()

        raw_bytes = bytes(qimg.constBits())
        pil = Image.frombytes("RGBA", (iw, ih), raw_bytes, "raw", "RGBA")
        blurred = pil.filter(ImageFilter.GaussianBlur(blur_r))
        pm = pil_to_pixmap(blurred)
        if len(self._blur_cache) > 120:
            self._blur_cache.clear()
        self._blur_cache[key] = (pm, total_h, pad)
        return pm, total_h, pad

    def _line_height_for(self, k, txt, text_w, active=False):
        pal = self._palette
        if pal and pal.is_low and not active:
            font = QFont("Segoe UI", 1)
            font.setPixelSize(22)
            font.setWeight(QFont.DemiBold)
            _, _, total_h = self._layout_lines(txt, font, text_w)
            return total_h
        if not active:
            _, total_h, _ = self._get_blurred_pixmap(k, txt, text_w)
            return total_h
        font = QFont("Segoe UI", 1)
        font.setPixelSize(26)
        font.setWeight(QFont.Bold)
        _, _, total_h = self._layout_lines(txt, font, text_w)
        return total_h

    def _draw_progressive_active(self, p, txt, x0, cy, text_w, progress):
        font = QFont("Segoe UI", 1)
        font.setPixelSize(26)
        font.setWeight(QFont.Bold)
        tl, vlines, total_h = self._layout_lines(txt, font, text_w)
        top_y = cy - total_h / 2.0
        pal = self._palette
        base_fg = pal.text_color if pal else QColor(255, 255, 255)
        act_fg = pal.accent_text if pal else QColor(ACCENT)
        is_neon = bool(pal and pal.is_neon)

        p.save()
        p.setPen(QColor(base_fg.red(), base_fg.green(), base_fg.blue(), 110))
        tl.draw(p, QPointF(x0, top_y))
        p.restore()

        total_chars = max(1, len(txt))
        f_char = progress * total_chars
        i0 = min(total_chars, int(f_char))
        frac = f_char - int(f_char)

        for ln in vlines:
            start = ln.textStart()
            end = start + ln.textLength()
            if i0 <= start and frac <= 0.0:
                continue
            r = ln.rect()
            if i0 >= end:
                cut_w = r.width() + 4.0
            else:
                res0 = ln.cursorToX(i0)
                x_a = res0[0] if isinstance(res0, tuple) else res0
                res1 = ln.cursorToX(min(end, i0 + 1))
                x_b = res1[0] if isinstance(res1, tuple) else res1
                cut_w = max(0.0, x_a + (x_b - x_a) * frac)

            if cut_w <= 0.5:
                continue
            p.save()
            p.setClipRect(QRectF(x0 - 4.0, top_y + r.top() - 4.0, cut_w + 8.0, r.height() + 8.0))
            if is_neon:
                # Multi-pass subtle neon bloom on active lyric line (zero QGraphicsEffect)
                glow_col = QColor(act_fg.red(), act_fg.green(), act_fg.blue(), 75)
                p.setPen(glow_col)
                for dx, dy in ((-1.0, 0.0), (1.0, 0.0), (0.0, -1.0), (0.0, 1.0)):
                    tl.draw(p, QPointF(x0 + dx, top_y + dy))
            p.setPen(QColor(act_fg.red(), act_fg.green(), act_fg.blue(), 252))
            tl.draw(p, QPointF(x0, top_y))
            p.restore()
        return total_h

    def paintEvent(self, _e):
        if self.width() < 24 or self.height() < 24:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)

        w, h = self.width(), self.height()
        x0 = 20.0
        text_w = max(80.0, w - 40.0)
        self._hit_boxes = []

        pal = self._palette
        base_fg = pal.text_color if pal else QColor(255, 255, 255)
        is_low = bool(pal and pal.is_low)

        if not self.synced:
            font = QFont("Segoe UI", 1)
            font.setPixelSize(19)
            font.setWeight(QFont.DemiBold)
            p.setFont(font)
            p.setPen(QColor(base_fg.red(), base_fg.green(), base_fg.blue(), 225))
            fm = QFontMetrics(font)
            y = 26.0 - self.scroll_y
            for _, txt in self.lines:
                rect = fm.boundingRect(QRect(0, 0, int(text_w), 2000), Qt.AlignLeft | Qt.TextWordWrap, txt)
                line_h = max(30.0, float(rect.height()) + 8.0)
                if -line_h - 10 < y < h + 20:
                    box = QRectF(x0, y, text_w, line_h)
                    p.drawText(box, Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, txt)
                y += line_h + 12.0
            p.end()
            return

        anchor_y = h * 0.40
        min_gap = max(24.0, min(36.0, h * 0.055))
        ease = 1.0 if is_low else self._t
        slots = (-3, -2, -1, 0, 1, 2, 3, 4)

        heights = {}
        for slot in slots:
            k = self.idx + slot
            if 0 <= k < len(self.lines):
                _, txt = self.lines[k]
                heights[slot] = self._line_height_for(k, txt or "\u266a", text_w, active=(slot == 0))

        centers_target = {0: anchor_y}
        cur_y = anchor_y - heights.get(0, 34.0) * 0.5
        for slot in (-1, -2, -3):
            lh = heights.get(slot, 34.0)
            cur_y -= min_gap + lh * 0.5
            centers_target[slot] = cur_y
            cur_y -= lh * 0.5

        cur_y = anchor_y + heights.get(0, 34.0) * 0.5
        for slot in (1, 2, 3, 4):
            lh = heights.get(slot, 34.0)
            cur_y += min_gap + lh * 0.5
            centers_target[slot] = cur_y
            cur_y += lh * 0.5

        for slot in slots:
            k = self.idx + slot
            if not (0 <= k < len(self.lines)):
                continue
            ts, txt = self.lines[k]
            if not txt:
                txt = "\u266a"
            s = slot + (1.0 - ease)
            target_cy = centers_target[slot]
            prev_cy = centers_target.get(slot + 1, target_cy + 58.0)
            cy = prev_cy + (target_cy - prev_cy) * ease

            if abs(s) < 0.35:
                total_h = self._draw_progressive_active(p, txt, x0, cy, text_w, self.line_progress)
                box = QRectF(x0, cy - total_h / 2.0 - 8, text_w, total_h + 16)
            elif is_low:
                font = QFont("Segoe UI", 1)
                font.setPixelSize(22)
                font.setWeight(QFont.DemiBold)
                tl, _, total_h = self._layout_lines(txt, font, text_w)
                dist = abs(s)
                alpha = max(0.15, (0.48 - 0.10 * dist))
                p.save()
                p.setPen(QColor(base_fg.red(), base_fg.green(), base_fg.blue(), int(255 * alpha)))
                tl.draw(p, QPointF(x0, cy - total_h / 2.0))
                p.restore()
                box = QRectF(x0, cy - total_h / 2.0 - 6, text_w, total_h + 12)
            else:
                pm, total_h, pad = self._get_blurred_pixmap(k, txt, text_w)
                dist = abs(s)
                alpha = max(0.0, (0.42 - 0.11 * dist) if s < 0 else (0.48 - 0.10 * dist))
                if alpha > 0.02:
                    p.save()
                    p.setOpacity(alpha)
                    p.drawPixmap(int(x0 - pad), int(cy - total_h / 2.0 - pad), pm)
                    p.restore()
                box = QRectF(x0, cy - total_h / 2.0 - 6, text_w, total_h + 12)
            self._hit_boxes.append((box, ts))
        p.end()


# ---------------------------------------------------- swipeable EQ panel
class SwipeableGlassPanel(GlassPanel):
    """EQ GlassPanel supporting mouse horizontal drag-to-slide between pages."""
    def __init__(self, on_swipe=None, **kw):
        super().__init__(**kw)
        self.on_swipe = on_swipe
        self._swipe_x = None

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._swipe_x = e.position().x()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if self._swipe_x is not None and e.button() == Qt.LeftButton:
            dx = e.position().x() - self._swipe_x
            self._swipe_x = None
            if abs(dx) >= 48 and self.on_swipe:
                self.on_swipe(-1 if dx > 0 else 1)
                e.accept()
                return
        super().mouseReleaseEvent(e)


# --------------------------------------------------- Windows media key filter
class MediaKeyFilter(QAbstractNativeEventFilter):
    """Global Windows media key handler bound to persistent HWND with deferred callback dispatch."""
    WM_HOTKEY = 0x0312
    VK_MEDIA_NEXT_TRACK = 0xB0
    VK_MEDIA_PREV_TRACK = 0xB1
    VK_MEDIA_STOP = 0xB2
    VK_MEDIA_PLAY_PAUSE = 0xB3
    MOD_NOREPEAT = 0x4000

    def __init__(self, handlers):
        super().__init__()
        self._handlers = handlers
        self._registered = set()
        self._hwnd = None
        self._installed = False

    def register_all(self, hwnd=None):
        if sys.platform != "win32":
            return
        if hwnd:
            self._hwnd = int(hwnd)
        app = QApplication.instance()
        if app is not None and not self._installed:
            app.installNativeEventFilter(self)
            self._installed = True
        user32 = ctypes.windll.user32
        target_hwnd = ctypes.wintypes.HWND(self._hwnd) if self._hwnd else None
        for hk_id, (vk, _) in self._handlers.items():
            if hk_id in self._registered:
                continue
            try:
                ok = user32.RegisterHotKey(target_hwnd, hk_id, self.MOD_NOREPEAT, vk)
                if not ok:
                    ok = user32.RegisterHotKey(target_hwnd, hk_id, 0, vk)
                if ok:
                    self._registered.add(hk_id)
            except Exception:
                pass

    def unregister_all(self):
        if sys.platform == "win32":
            user32 = ctypes.windll.user32
            target_hwnd = ctypes.wintypes.HWND(self._hwnd) if self._hwnd else None
            for hk_id in list(self._registered):
                try:
                    user32.UnregisterHotKey(target_hwnd, hk_id)
                except Exception:
                    pass
                self._registered.discard(hk_id)
        app = QApplication.instance()
        if app is not None and self._installed:
            try:
                app.removeNativeEventFilter(self)
            except Exception:
                pass
            self._installed = False

    def nativeEventFilter(self, eventType, message):
        if sys.platform == "win32" and eventType in (b"windows_generic_MSG", "windows_generic_MSG"):
            try:
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == self.WM_HOTKEY:
                    entry = self._handlers.get(int(msg.wParam))
                    if entry is not None:
                        cb = entry[1]
                        QTimer.singleShot(0, cb)
                        return True, 0
            except Exception:
                pass
        return False, 0


# ------------------------------------------- Virtualized library & thumbs
def _name_initials(name):
    parts = [p for p in str(name or "?").strip().split() if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def _monogram_color(name):
    h = int(hashlib.md5(str(name or "").encode("utf-8", errors="ignore")).hexdigest()[:6], 16)
    hue = (h % 360)
    return QColor.fromHsv(hue, 125, 165)


def make_circular_pixmap(pm, size_px):
    if pm is None or pm.isNull():
        return QPixmap()
    out = QPixmap(size_px, size_px)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addEllipse(0, 0, size_px, size_px)
    p.setClipPath(clip)
    scaled = pm.scaled(size_px, size_px, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    sx = max(0, (scaled.width() - size_px) // 2)
    sy = max(0, (scaled.height() - size_px) // 2)
    p.drawPixmap(0, 0, scaled, sx, sy, size_px, size_px)
    p.end()
    return out


def make_rounded_pixmap(pm, size_px, radius=8):
    if pm is None or pm.isNull():
        return QPixmap()
    out = QPixmap(size_px, size_px)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, size_px, size_px), radius, radius)
    p.setClipPath(clip)
    scaled = pm.scaled(size_px, size_px, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    sx = max(0, (scaled.width() - size_px) // 2)
    sy = max(0, (scaled.height() - size_px) // 2)
    p.drawPixmap(0, 0, scaled, sx, sy, size_px, size_px)
    p.end()
    return out


def make_monogram_pixmap(name, size_px, accent=None):
    out = QPixmap(size_px, size_px)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    bg = _monogram_color(name) if name else QColor(accent or "#1DB9C3")
    p.setPen(QPen(QColor(255, 255, 255, 75), 1.2))
    p.setBrush(bg)
    p.drawEllipse(QRectF(1, 1, size_px - 2, size_px - 2))
    p.setPen(QColor("#ffffff"))
    p.setFont(QFont("Segoe UI", max(9, int(size_px * 0.34)), QFont.Bold))
    p.drawText(QRectF(0, 0, size_px, size_px), Qt.AlignCenter, _name_initials(name))
    p.end()
    return out


class ThumbManager:
    """Non-blocking background artwork & Deezer avatar thumbnail decoder + LRU cache."""

    MAX_LRU = 140

    def __init__(self, photo_fetcher, library_db=None):
        self._fetcher = photo_fetcher
        self._db = library_db
        self._lru = OrderedDict()
        self._pending = set()
        self._no_art = set()
        self._lock = threading.Lock()
        self._in_q = queue.Queue()
        self._out_q = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="ThumbLoader", daemon=True)
        self._thread.start()

    def clear_no_art(self):
        with self._lock:
            self._no_art.clear()

    def invalidate_all(self):
        with self._lock:
            self._lru.clear()
            self._no_art.clear()

    def invalidate_artist(self, name):
        k_circ = f"circ:artist:{(name or '').strip().lower()}"
        with self._lock:
            self._lru.pop(k_circ, None)
            self._no_art.discard(k_circ)

    def get_pixmap(self, kind, key_id, sample_path="", name="", size_px=38, circular=False):
        ckey = f"{'circ' if circular else 'sq'}:{kind}:{key_id}"
        with self._lock:
            if ckey in self._lru:
                self._lru.move_to_end(ckey)
                return self._lru[ckey]
            if ckey in self._no_art or ckey in self._pending or self._stop.is_set():
                return None
            self._pending.add(ckey)
        self._in_q.put((ckey, kind, key_id, sample_path, name, size_px, circular))
        return None

    def drain(self, limit=12):
        changed = False
        cnt = 0
        while cnt < limit:
            try:
                ckey, rgba, w, h, size_px, circular = self._out_q.get_nowait()
            except queue.Empty:
                break
            cnt += 1
            if rgba is None:
                with self._lock:
                    self._no_art.add(ckey)
                    self._pending.discard(ckey)
                continue
            qi = QImage(rgba, w, h, w * 4, QImage.Format_RGBA8888).copy()
            raw_pm = QPixmap.fromImage(qi)
            pm = make_circular_pixmap(raw_pm, size_px) if circular else make_rounded_pixmap(raw_pm, size_px, 7)
            with self._lock:
                self._lru[ckey] = pm
                while len(self._lru) > self.MAX_LRU:
                    self._lru.popitem(last=False)
                self._pending.discard(ckey)
            changed = True
        return changed

    def stop(self):
        self._stop.set()
        self._in_q.put(None)
        try:
            self._thread.join(timeout=1.2)
        except Exception:
            pass

    def _run(self):
        try:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentThread.restype = ctypes.wintypes.HANDLE
            k32.SetThreadPriority.argtypes = [ctypes.wintypes.HANDLE, ctypes.c_int]
            k32.SetThreadPriority.restype = ctypes.wintypes.BOOL
            k32.SetThreadPriority(k32.GetCurrentThread(), -2)
        except Exception:
            pass
        while not self._stop.is_set():
            try:
                item = self._in_q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            ckey, kind, key_id, sample_path, name, size_px, circular = item
            raw = None
            deezer_pending = False
            try:
                # 1. Check explicit custom uploaded entity artwork override first (artist/album/composer)
                if self._db is not None and kind in ("artist", "album", "composer"):
                    ov_key = name if kind in ("artist", "composer") else key_id
                    ov_art = self._db.get_entity_art_override(kind, ov_key)
                    if ov_art and os.path.isfile(ov_art):
                        with open(ov_art, "rb") as f:
                            raw = f.read()
                # 2. Check custom per-track artwork override for tracks/albums
                if raw is None and self._db is not None and sample_path and kind in ("track", "album"):
                    tov = self._db.get_track_override(sample_path)
                    sap = (tov or {}).get("song_art_path") or ""
                    if sap and os.path.isfile(sap):
                        with open(sap, "rb") as f:
                            raw = f.read()
                # 3. Embedded artwork role inside the audio file (song / album / artist / composer)
                if raw is None and sample_path and os.path.isfile(sample_path):
                    emb_role = "song" if kind == "track" else kind
                    emb_map = extract_embedded_artworks(sample_path)
                    raw = emb_map.get(emb_role) or (emb_map.get("song") if kind == "album" else None)
                # 4. Online artist photo cache (when no custom override or embedded artist art exists)
                if raw is None and kind == "artist" and self._fetcher._enabled and name:
                    cached = self._fetcher.get_cached(name)
                    if cached:
                        with open(cached, "rb") as f:
                            raw = f.read()
                    elif cached is None:
                        self._fetcher.request_fetch(name)
                        deezer_pending = True
                if raw:
                    im = Image.open(io.BytesIO(raw)).convert("RGBA").resize((92, 92), Image.LANCZOS)
                    self._out_q.put((ckey, im.tobytes("raw", "RGBA"), 92, 92, size_px, circular))
                    continue
            except Exception:
                pass
            if deezer_pending:
                with self._lock:
                    self._pending.discard(ckey)
            else:
                self._out_q.put((ckey, None, 0, 0, size_px, circular))


class LibraryListModel(QAbstractListModel):
    """Lightweight model backing the virtualized QListView for Folders, Songs, Artists, Albums, Composers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = []
        self._active_path = ""

    def set_rows(self, rows):
        self.beginResetModel()
        self._rows = list(rows or [])
        self.endResetModel()

    def set_active_path(self, path):
        new_p = path or ""
        if new_p == self._active_path:
            return
        old_p = self._active_path
        self._active_path = new_p
        for idx_r, row in enumerate(self._rows):
            if row.get("kind") == "track" and row.get("path") in (old_p, new_p):
                mi = self.index(idx_r, 0)
                self.dataChanged.emit(mi, mi)

    def row_at(self, row_idx):
        if 0 <= row_idx < len(self._rows):
            return self._rows[row_idx]
        return None

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        row = self._rows[index.row()]
        if role == Qt.UserRole:
            return row
        if role == Qt.DisplayRole:
            return row.get("title") or row.get("album_name") or row.get("name") or ""
        return None


class LibraryItemDelegate(QStyledItemDelegate):
    """Custom virtualized painter for folder cards, tracks, artists, albums, and composers."""

    ROW_H = 56

    def __init__(self, thumbs, palette=None, parent=None):
        super().__init__(parent)
        self._thumbs = thumbs
        self._palette = palette
        self.hover_row = -1
        self.hover_btn = ""

    def bind_palette(self, palette):
        self._palette = palette

    @staticmethod
    def card_button_rects(rect, is_added=False):
        rem_r = QRect(rect.right() - 66, rect.top() + (rect.height() - 24) // 2, 56, 24)
        res_r = None if is_added else QRect(rem_r.left() - 62, rem_r.top(), 56, 24)
        return res_r, rem_r

    def sizeHint(self, option, _index):
        return QSize(max(120, option.rect.width()), self.ROW_H)

    def paint(self, p, option, index):
        row = index.data(Qt.UserRole)
        if not isinstance(row, dict):
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing)

        pal = self._palette
        sp = pal.spec if pal else None
        acc = pal.accent if pal else QColor(ACCENT)
        acc_txt = pal.accent_text if pal else QColor("#8af4fa")
        is_dark = pal.effective_dark if pal else True
        fg = QColor(sp["text"]) if sp else QColor("#edf1f5")
        muted = QColor(sp["text_muted"]) if sp else QColor("#b8bdc4")
        subtle = QColor(sp["text_subtle"]) if sp else QColor("#8f9aa5")

        r = option.rect.adjusted(2, 2, -2, -2)
        kind = row.get("kind")
        hovered = bool(option.state & QStyle.State_MouseOver)
        active_path = getattr(index.model(), "_active_path", "")
        is_playing = (kind == "track" and row.get("path") == active_path and bool(active_path))
        dimmed = (kind == "folder_card" and not row.get("available", True))

        if is_playing:
            bg_c = QColor(acc)
            bg_c.setAlpha(68 if is_dark else 42)
            bd_c = QColor(acc)
            bd_c.setAlpha(170)
        elif hovered:
            bg_c = QColor(255, 255, 255, 22) if is_dark else QColor(20, 22, 26, 16)
            bd_c = QColor(255, 255, 255, 38) if is_dark else QColor(20, 22, 26, 28)
        elif kind == "folder_card":
            bg_c = QColor(255, 255, 255, 11) if is_dark else QColor(255, 255, 255, 115)
            bd_c = QColor(255, 255, 255, 28) if is_dark else QColor(20, 22, 26, 24)
        else:
            bg_c = Qt.transparent
            bd_c = Qt.transparent

        if bg_c != Qt.transparent:
            p.setPen(QPen(bd_c, 1.0))
            p.setBrush(bg_c)
            p.drawRoundedRect(QRectF(r), 9, 9)

        if is_playing:
            p.setPen(Qt.NoPen)
            p.setBrush(acc)
            p.drawRoundedRect(QRectF(r.left() + 3, r.top() + 10, 3, r.height() - 20), 1.5, 1.5)

        if dimmed:
            p.setOpacity(0.48)

        title_font = QFont("Segoe UI", 10, QFont.DemiBold if (is_playing or kind != "track") else QFont.Normal)
        sub_font = QFont("Segoe UI", 8)
        fm_t = QFontMetrics(title_font)
        fm_s = QFontMetrics(sub_font)

        if kind == "folder_card":
            is_added = bool(row.get("is_added", False))
            res_r, rem_r = self.card_button_rects(option.rect, is_added=is_added)
            text_right = (res_r.left() if res_r else rem_r.left()) - 8
            # Folder icon badge
            ic_r = QRectF(r.left() + 10, r.top() + 14, 24, 24)
            p.setPen(QPen(acc if row.get("available", True) else subtle, 1.5))
            p.setBrush(QColor(acc.red(), acc.green(), acc.blue(), 30) if row.get("available", True) else Qt.NoBrush)
            p.drawRoundedRect(QRectF(ic_r.left() + 2, ic_r.top() + 5, 20, 14), 3, 3)
            p.drawRoundedRect(QRectF(ic_r.left() + 2, ic_r.top() + 2, 9, 5), 2, 2)

            tx = int(ic_r.right() + 10)
            tw = max(40, text_right - tx)
            p.setFont(title_font)
            p.setPen(fg)
            p.drawText(QRect(tx, r.top() + 7, tw, 20), Qt.AlignVCenter | Qt.AlignLeft,
                       fm_t.elidedText(row.get("name", ""), Qt.ElideRight, tw))

            sub_txt = f"{row.get('count', 0)} tracks"
            if not row.get("available", True):
                sub_txt = f"Unavailable · {row.get('count', 0)} cached"
            p.setFont(sub_font)
            p.setPen(QColor("#f3c46b") if (not row.get("available", True) and is_dark) else subtle)
            p.drawText(QRect(tx, r.top() + 27, tw, 17), Qt.AlignVCenter | Qt.AlignLeft,
                       fm_s.elidedText(sub_txt, Qt.ElideRight, tw))

            if dimmed:
                p.setOpacity(0.92)
            p.setFont(QFont("Segoe UI", 8, QFont.DemiBold))
            for btn_name, br in (("rescan", res_r), ("remove", rem_r)):
                if br is None:
                    continue
                is_bh = (index.row() == self.hover_row and self.hover_btn == btn_name)
                if btn_name == "remove" and is_bh:
                    bb = QColor(230, 80, 80, 145)
                    bf = QColor("#ffffff")
                elif is_bh:
                    bb = QColor(acc.red(), acc.green(), acc.blue(), 120)
                    bf = fg
                else:
                    bb = QColor(255, 255, 255, 20) if is_dark else QColor(20, 22, 26, 18)
                    bf = muted
                p.setPen(QPen(QColor(255, 255, 255, 45) if is_dark else QColor(20, 22, 26, 35), 1.0))
                p.setBrush(bb)
                p.drawRoundedRect(QRectF(br), 7, 7)
                p.setPen(bf)
                p.drawText(br, Qt.AlignCenter, "Rescan" if btn_name == "rescan" else "Remove")

        elif kind == "track":
            dur = float(row.get("duration") or 0.0)
            dur_s = fmt(dur) if dur > 0 else ""
            dur_w = fm_s.horizontalAdvance(dur_s) + 8 if dur_s else 0
            tx = r.left() + 12
            tw = max(40, r.width() - 22 - dur_w)
            p.setFont(title_font)
            p.setPen(acc_txt if is_playing else fg)
            p.drawText(QRect(tx, r.top() + 7, tw, 20), Qt.AlignVCenter | Qt.AlignLeft,
                       fm_t.elidedText(row.get("title", ""), Qt.ElideRight, tw))

            parts = [x for x in (row.get("artist"), row.get("album")) if x]
            sub_txt = " · ".join(parts) if parts else row.get("filename", "")
            p.setFont(sub_font)
            p.setPen(muted if is_playing else subtle)
            p.drawText(QRect(tx, r.top() + 27, tw, 17), Qt.AlignVCenter | Qt.AlignLeft,
                       fm_s.elidedText(sub_txt, Qt.ElideRight, tw))
            if dur_s:
                p.setPen(subtle)
                p.drawText(QRect(r.right() - dur_w - 6, r.top() + 7, dur_w, 36), Qt.AlignVCenter | Qt.AlignRight, dur_s)

        elif kind == "person":
            av_sz = 38
            av_x = r.left() + 8
            av_y = r.top() + (r.height() - av_sz) // 2
            ek = row.get("entity_kind", "artist")
            name = row.get("name", "")
            pm = self._thumbs.get_pixmap(ek, name.lower(), sample_path=row.get("sample_path", ""), name=name, size_px=av_sz, circular=True)
            if pm is not None and not pm.isNull():
                p.drawPixmap(av_x, av_y, pm)
            else:
                p.drawPixmap(av_x, av_y, make_monogram_pixmap(name, av_sz, acc))

            tx = av_x + av_sz + 10
            tw = max(40, r.right() - tx - 10)
            p.setFont(title_font)
            p.setPen(fg)
            p.drawText(QRect(tx, r.top() + 7, tw, 20), Qt.AlignVCenter | Qt.AlignLeft,
                       fm_t.elidedText(name, Qt.ElideRight, tw))
            cnt = int(row.get("count", 0))
            p.setFont(sub_font)
            p.setPen(subtle)
            p.drawText(QRect(tx, r.top() + 27, tw, 17), Qt.AlignVCenter | Qt.AlignLeft,
                       f"{cnt} song{'s' if cnt != 1 else ''}")

        elif kind == "album":
            av_sz = 40
            av_x = r.left() + 8
            av_y = r.top() + (r.height() - av_sz) // 2
            alb = row.get("album_name", "Unknown Album")
            aa = row.get("album_artist", "")
            sp_path = row.get("sample_path", "")
            pm = self._thumbs.get_pixmap("album", f"{alb}::{aa}", sample_path=sp_path, size_px=av_sz, circular=False)
            if pm is not None and not pm.isNull():
                p.drawPixmap(av_x, av_y, pm)
            else:
                p.setPen(QPen(QColor(255, 255, 255, 36) if is_dark else QColor(20, 22, 26, 28), 1.0))
                p.setBrush(QColor(255, 255, 255, 16) if is_dark else QColor(20, 22, 26, 14))
                p.drawRoundedRect(QRectF(av_x, av_y, av_sz, av_sz), 7, 7)
                p.setPen(subtle)
                p.setFont(QFont("Segoe UI", 12))
                p.drawText(QRect(av_x, av_y, av_sz, av_sz), Qt.AlignCenter, "\u266b")

            tx = av_x + av_sz + 10
            tw = max(40, r.right() - tx - 10)
            p.setFont(title_font)
            p.setPen(fg)
            p.drawText(QRect(tx, r.top() + 7, tw, 20), Qt.AlignVCenter | Qt.AlignLeft,
                       fm_t.elidedText(alb, Qt.ElideRight, tw))
            cnt = int(row.get("count", 0))
            sub_txt = f"{aa} · {cnt} track{'s' if cnt != 1 else ''}" if aa else f"{cnt} track{'s' if cnt != 1 else ''}"
            p.setFont(sub_font)
            p.setPen(subtle)
            p.drawText(QRect(tx, r.top() + 27, tw, 17), Qt.AlignVCenter | Qt.AlignLeft,
                       fm_s.elidedText(sub_txt, Qt.ElideRight, tw))

        p.restore()


class LibraryListView(QListView):
    """Virtualized list view handling card action pills cleanly without per-row widgets."""

    rescanFolderClicked = Signal(str)
    removeFolderClicked = Signal(str)
    rowActivated = Signal(object)
    editTrackRequested = Signal(str)
    editEntityArtRequested = Signal(str, str, str, str)

    def __init__(self, delegate, parent=None):
        super().__init__(parent)
        self._del = delegate
        self.setItemDelegate(delegate)
        self.setFocusPolicy(Qt.NoFocus)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setUniformItemSizes(True)
        self.setMouseTracking(True)
        self.setSpacing(2)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_ctx_menu)

    def _show_ctx_menu(self, pos):
        idx = self.indexAt(pos)
        if not idx.isValid():
            return
        row = idx.data(Qt.UserRole)
        if not isinstance(row, dict):
            return
        kind = row.get("kind", "")
        menu = QMenu(self)
        if kind == "track" and row.get("path"):
            act = menu.addAction("Edit Song & Artwork\u2026")
            if menu.exec(self.viewport().mapToGlobal(pos)) == act:
                self.editTrackRequested.emit(row["path"])
        elif kind == "person":
            ek = row.get("entity_kind", "artist")
            nm = row.get("name") or ""
            sp = row.get("sample_path") or ""
            act = menu.addAction(f"Upload / Change {ek.title()} Art\u2026")
            if menu.exec(self.viewport().mapToGlobal(pos)) == act:
                self.editEntityArtRequested.emit(ek, nm, nm, sp)
        elif kind == "album":
            nm = row.get("album_name") or "Unknown Album"
            key = f"{nm}::{row.get('album_artist', '')}"
            sp = row.get("sample_path") or ""
            act = menu.addAction("Upload / Change Album Art\u2026")
            if menu.exec(self.viewport().mapToGlobal(pos)) == act:
                self.editEntityArtRequested.emit("album", key, nm, sp)
        elif kind in ("artist", "composer"):
            nm = row.get("name") or ""
            sp = row.get("sample_path") or ""
            act = menu.addAction(f"Upload / Change {kind.title()} Art\u2026")
            if menu.exec(self.viewport().mapToGlobal(pos)) == act:
                self.editEntityArtRequested.emit(kind, nm, nm, sp)

    def _hit_card_button(self, pos):
        idx = self.indexAt(pos)
        if not idx.isValid():
            return -1, ""
        row = idx.data(Qt.UserRole)
        if not isinstance(row, dict) or row.get("kind") != "folder_card":
            return idx.row(), ""
        res_r, rem_r = LibraryItemDelegate.card_button_rects(
            self.visualRect(idx), is_added=bool(row.get("is_added", False))
        )
        if res_r is not None and res_r.contains(pos):
            return idx.row(), "rescan"
        if rem_r.contains(pos):
            return idx.row(), "remove"
        return idx.row(), ""

    def mouseMoveEvent(self, e):
        row_i, btn = self._hit_card_button(e.position().toPoint())
        if row_i != self._del.hover_row or btn != self._del.hover_btn:
            self._del.hover_row = row_i
            self._del.hover_btn = btn
            self.viewport().update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        if self._del.hover_row != -1 or self._del.hover_btn:
            self._del.hover_row = -1
            self._del.hover_btn = ""
            self.viewport().update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            pos = e.position().toPoint()
            idx = self.indexAt(pos)
            if idx.isValid():
                row = idx.data(Qt.UserRole)
                _, btn = self._hit_card_button(pos)
                if btn == "rescan":
                    self.rescanFolderClicked.emit(row.get("path", ""))
                    e.accept()
                    return
                if btn == "remove":
                    self.removeFolderClicked.emit(row.get("path", ""))
                    e.accept()
                    return
                self.rowActivated.emit(row)
        super().mousePressEvent(e)


class _DiagScanCanvas(QWidget):
    """Compact animated techy liquid-glass health scanner ring for in-app Diagnostics."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(112)
        self._phase = 0.0
        self._palette = None
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)

    def bind_palette(self, palette):
        self._palette = palette
        self.update()

    def set_phase(self, p):
        self._phase = float(p)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx, cy = self.width() * 0.5, self.height() * 0.5
        pal = self._palette
        acc = QColor(pal.accent) if pal else QColor(ACCENT)
        muted = QColor(pal.panel_muted_color) if pal else QColor(170, 180, 195)

        for radius, speed, span, width, alpha in (
            (38.0, 1.0, 210, 2.6, 210),
            (28.0, -1.45, 165, 2.0, 150),
            (18.0, 2.2, 130, 1.6, 115),
        ):
            r = QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0)
            track_c = QColor(muted.red(), muted.green(), muted.blue(), 42)
            p.setPen(QPen(track_c, width))
            p.drawEllipse(r)
            start_deg = (self._phase * 360.0 * speed) % 360.0
            c = QColor(acc); c.setAlpha(alpha)
            p.setPen(QPen(c, width, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(r, int(start_deg * 16), int(span * 16))

        pulse = 0.5 + 0.5 * math.sin(self._phase * math.tau * 2.0)
        core_c = QColor(acc); core_c.setAlpha(int(120 + 110 * pulse))
        p.setPen(Qt.NoPen)
        p.setBrush(core_c)
        p.drawEllipse(QPointF(cx, cy), 4.5 + 2.5 * pulse, 4.5 + 2.5 * pulse)
        p.end()


class DiagnosticsOverlay(GlassPanel):
    """In-app frosted liquid-glass Diagnostics panel with simple health summary + clipboard copy."""
    def __init__(self, win, parent=None):
        super().__init__(radius=18, solid=True, parent=parent)
        self._win = win
        self.setFixedSize(460, 420)
        self.hide()

        self._scan_phase = 0.0
        self._scan_ticks = 0
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(33)
        self._scan_timer.timeout.connect(self._on_scan_tick)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.title_lbl = QLabel("System & Audio Diagnostics")
        self.title_lbl.setStyleSheet("font-size: 15px; font-weight: 700; background: transparent;")
        hdr.addWidget(self.title_lbl, 1)
        self.close_btn = QPushButton("Close")
        self.close_btn.setFocusPolicy(Qt.NoFocus)
        self.close_btn.clicked.connect(self.close_overlay)
        hdr.addWidget(self.close_btn)
        lay.addLayout(hdr)

        self.stack = QStackedWidget()
        self.stack.setStyleSheet("background: transparent;")

        # Page 0: brief techy scan animation
        scan_pg = QWidget()
        scan_pg.setStyleSheet("background: transparent;")
        sp_lay = QVBoxLayout(scan_pg)
        sp_lay.setAlignment(Qt.AlignCenter)
        sp_lay.setSpacing(10)
        self.scan_canvas = _DiagScanCanvas()
        sp_lay.addWidget(self.scan_canvas)
        self.scan_status = QLabel("Scanning audio devices, buffers and DSP chain...")
        self.scan_status.setAlignment(Qt.AlignCenter)
        self.scan_status.setWordWrap(True)
        self.scan_status.setStyleSheet("font-size: 12px; background: transparent;")
        sp_lay.addWidget(self.scan_status)
        self.stack.addWidget(scan_pg)

        # Page 1: plain-English cards
        res_pg = QWidget()
        res_pg.setStyleSheet("background: transparent;")
        rp_lay = QVBoxLayout(res_pg)
        rp_lay.setContentsMargins(0, 2, 0, 2)
        rp_lay.setSpacing(8)
        self._cards = []
        for _ in range(4):
            card = QFrame()
            card.setObjectName("diagCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 8, 12, 8)
            cl.setSpacing(2)
            top = QHBoxLayout()
            t_lbl = QLabel("")
            s_lbl = QLabel("")
            top.addWidget(t_lbl, 1)
            top.addWidget(s_lbl)
            d_lbl = QLabel("")
            d_lbl.setWordWrap(True)
            cl.addLayout(top)
            cl.addWidget(d_lbl)
            rp_lay.addWidget(card)
            self._cards.append((card, t_lbl, s_lbl, d_lbl))
        rp_lay.addStretch(1)
        self.stack.addWidget(res_pg)
        lay.addWidget(self.stack, 1)

        ftr = QHBoxLayout()
        ftr.setSpacing(8)
        self.copy_adv_btn = QPushButton("Copy Advanced Results")
        self.copy_adv_btn.setFocusPolicy(Qt.NoFocus)
        self.copy_adv_btn.setObjectName("accent")
        self.copy_adv_btn.clicked.connect(self._copy_advanced)
        self.copied_lbl = QLabel("")
        self.copied_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        ftr.addWidget(self.copy_adv_btn)
        ftr.addWidget(self.copied_lbl, 1)
        lay.addLayout(ftr)

    def bind_palette(self, palette):
        super().bind_palette(palette)
        self.scan_canvas.bind_palette(palette)
        self.refresh_theme()

    def refresh_theme(self):
        pal = self._palette
        if pal is None:
            return
        sp = pal.spec
        fg = sp["text"]
        mut = sp["text_muted"]
        acc = pal.accent_text.name()
        self.title_lbl.setStyleSheet(f"color: {fg}; font-size: 15px; font-weight: 700; background: transparent;")
        self.scan_status.setStyleSheet(f"color: {mut}; font-size: 12px; background: transparent;")
        self.copied_lbl.setStyleSheet(f"color: {acc}; font-size: 11px; background: transparent;")
        card_bg = "rgba(20, 22, 26, 12)" if pal.is_white else "rgba(255, 255, 255, 14)"
        card_bd = "rgba(20, 22, 26, 28)" if pal.is_white else "rgba(255, 255, 255, 30)"
        for card, t_lbl, _s_lbl, d_lbl in self._cards:
            card.setStyleSheet(f"QFrame#diagCard {{ background: {card_bg}; border: 1px solid {card_bd}; border-radius: 10px; }}")
            t_lbl.setStyleSheet(f"color: {fg}; font-size: 12px; font-weight: 700; background: transparent; border: none;")
            d_lbl.setStyleSheet(f"color: {mut}; font-size: 11px; background: transparent; border: none;")

    def start_scan(self):
        self.reposition()
        self.copied_lbl.setText("")
        self.stack.setCurrentIndex(0)
        self._scan_phase = 0.0
        self._scan_ticks = 0
        self.refresh_theme()
        self.show()
        self.raise_()
        self._scan_timer.start()

    def close_overlay(self):
        self._scan_timer.stop()
        self.hide()

    def reposition(self):
        p = self.parentWidget()
        if p is not None:
            x = max(12, (p.width() - self.width()) // 2)
            y = max(48, (p.height() - self.height()) // 2)
            self.move(x, y)

    def _on_scan_tick(self):
        self._scan_ticks += 1
        self._scan_phase = (self._scan_phase + 0.025) % 1.0
        self.scan_canvas.set_phase(self._scan_phase)
        if self._scan_ticks == 18:
            self.scan_status.setText("Checking stream latency, dropouts & sample rate lock...")
        elif self._scan_ticks == 34:
            self.scan_status.setText("Summarizing results...")
        if self._scan_ticks >= 44:
            self._scan_timer.stop()
            self._populate_summary()
            self.stack.setCurrentIndex(1)

    def _populate_summary(self):
        pl = self._win.player
        cfg = self._win.cfg
        dev_name = str(getattr(pl, "device_label", None) or cfg.get("device", "System default"))
        rate_khz = f"{pl.out_rate / 1000.0:g} kHz" if getattr(pl, "out_rate", 0) else "Standby"
        dtype = getattr(pl, "_active_dtype", "float32")
        underruns = int(getattr(pl, "_underrun_count", 0))
        prebuf_ms = int(getattr(pl, "_prebuf_target_ms", 250))
        excl = bool(getattr(pl, "wasapi_exclusive", False))
        fb = getattr(pl, "exclusive_fallback", None)

        if fb:
            m_stat, m_col = "Fallback", "#f3c46b"
            m_desc = f"Exclusive fell back to Shared ({rate_khz}). Reason: {sanitize_text(str(fb))[:72]}"
        elif excl:
            m_stat, m_col = "Good", "#55e39b"
            m_desc = f"Direct WASAPI Exclusive active at {rate_khz} ({dtype}) on {dev_name}."
        else:
            m_stat, m_col = "Good", "#55e39b"
            m_desc = f"Shared mode running smoothly at {rate_khz} ({dtype}) on {dev_name}."

        if underruns == 0:
            b_stat, b_col = "Clean", "#55e39b"
            b_desc = f"Zero dropouts recorded. Ring pre-buffer is holding steady at {prebuf_ms} ms."
        else:
            b_stat, b_col = "Adjusted", "#f3c46b"
            b_desc = f"{underruns} brief buffer dropout(s) occurred; pre-buffer auto-raised to {prebuf_ms} ms."

        if HAS_SOXR:
            r_stat, r_col = "HQ Active", "#55e39b"
            r_desc = "High-quality soxr continuous resampling and FIFO output buffering enabled."
        else:
            r_stat, r_col = "Basic", "#f3c46b"
            r_desc = "soxr is not installed; using built-in linear interpolation fallback."

        lim = "On" if cfg.get("limiter_on", True) else "Off"
        rg = str(cfg.get("replaygain", "off")).title()
        h_stat, h_col = "Ready", "#55e39b"
        h_desc = f"32-bit float DSP · Limiter: {lim} · ReplayGain: {rg} · Theme: {cfg.get('theme', 'black_glass')}"

        rows = (
            ("Output Stream", m_stat, m_col, m_desc),
            ("Buffer Stability", b_stat, b_col, b_desc),
            ("Resampler Engine", r_stat, r_col, r_desc),
            ("DSP & Safety", h_stat, h_col, h_desc),
        )
        for (card, t_lbl, s_lbl, d_lbl), (title, badge, bcol, desc) in zip(self._cards, rows):
            t_lbl.setText(title)
            s_lbl.setText(badge)
            s_lbl.setStyleSheet(f"color: {bcol}; font-size: 11px; font-weight: 700; background: transparent; border: none;")
            d_lbl.setText(desc)
        self.refresh_theme()

    def _copy_advanced(self):
        self._win.copy_diagnostics()
        self.copied_lbl.setText("Copied full technical report!")
        QTimer.singleShot(2500, lambda: self.copied_lbl.setText(""))


# ------------------------------------------------------------- main window
class SystemEqStage(QFrame):
    """Dedicated liquid-glass stage shown when System-Wide EQ Mode (VB-Cable) replaces the music player."""

    bypassToggled = Signal(bool)
    muteToggled = Signal()
    openEqClicked = Signal()
    exitClicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("syseqStage")
        self._palette = None
        self._bypassed = False
        self._muted = False
        self._build_ui()
        self.refresh_theme()

    def _build_ui(self):
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)

        # Top status row
        top = QHBoxLayout()
        top.setSpacing(10)
        self.live_pill = QLabel("\u25cf LIVE")
        self.live_pill.setObjectName("syseqLivePill")
        self.live_pill.setAlignment(Qt.AlignCenter)
        self.lat_pill = QLabel("Low Latency")
        self.lat_pill.setObjectName("syseqLatPill")
        self.lat_pill.setAlignment(Qt.AlignCenter)
        top.addWidget(self.live_pill)
        top.addStretch(1)
        top.addWidget(self.lat_pill)
        lay.addLayout(top)

        # Title + subtitle
        self.title_lbl = QLabel("System-Wide EQ Mode")
        self.title_lbl.setObjectName("syseqTitle")
        self.title_lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.title_lbl)

        self.sub_lbl = QLabel(
            "Routing Windows audio from CABLE Output through your 32-bit EQ. Mic untouched."
        )
        self.sub_lbl.setObjectName("syseqSub")
        self.sub_lbl.setWordWrap(True)
        self.sub_lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.sub_lbl)

        # Live signal-path card
        self.sig_box = QFrame()
        self.sig_box.setObjectName("syseqSigBox")
        sb_lay = QVBoxLayout(self.sig_box)
        sb_lay.setContentsMargins(14, 10, 14, 10)
        sb_lay.setSpacing(3)
        self.sig_hdr = QLabel("ACTIVE SIGNAL PATH")
        self.sig_hdr.setObjectName("syseqSigHdr")
        self.sig_hdr.setAlignment(Qt.AlignCenter)
        self.sig_lbl = QLabel("CABLE Output \u203a 32-bit Float DSP \u203a Headphones")
        self.sig_lbl.setObjectName("syseqSigText")
        self.sig_lbl.setWordWrap(True)
        self.sig_lbl.setAlignment(Qt.AlignCenter)
        sb_lay.addWidget(self.sig_hdr)
        sb_lay.addWidget(self.sig_lbl)
        lay.addWidget(self.sig_box)

        # Action pills
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.setAlignment(Qt.AlignCenter)

        self.bypass_btn = QPushButton("EQ Bypass")
        self.bypass_btn.setObjectName("syseqActionBtn")
        self.bypass_btn.setCursor(Qt.PointingHandCursor)
        self.bypass_btn.setFocusPolicy(Qt.NoFocus)
        self.bypass_btn.setCheckable(True)
        self.bypass_btn.toggled.connect(self._on_bypass_toggled)

        self.mute_btn = QPushButton("Mute")
        self.mute_btn.setObjectName("syseqActionBtn")
        self.mute_btn.setCursor(Qt.PointingHandCursor)
        self.mute_btn.setFocusPolicy(Qt.NoFocus)
        self.mute_btn.clicked.connect(self.muteToggled.emit)

        self.open_eq_btn = QPushButton("Open EQ")
        self.open_eq_btn.setObjectName("syseqPrimaryBtn")
        self.open_eq_btn.setCursor(Qt.PointingHandCursor)
        self.open_eq_btn.setFocusPolicy(Qt.NoFocus)
        self.open_eq_btn.clicked.connect(self.openEqClicked.emit)

        self.exit_btn = QPushButton("Exit to Music Player")
        self.exit_btn.setObjectName("syseqExitBtn")
        self.exit_btn.setCursor(Qt.PointingHandCursor)
        self.exit_btn.setFocusPolicy(Qt.NoFocus)
        self.exit_btn.clicked.connect(self.exitClicked.emit)

        btns.addWidget(self.bypass_btn)
        btns.addWidget(self.mute_btn)
        btns.addWidget(self.open_eq_btn)
        btns.addWidget(self.exit_btn)
        lay.addLayout(btns)

        self.tip_lbl = QLabel("Tip: Space / media Play-Pause safely mutes output without stopping VB-Cable.")
        self.tip_lbl.setObjectName("syseqTip")
        self.tip_lbl.setWordWrap(True)
        self.tip_lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.tip_lbl)

    def _on_bypass_toggled(self, checked):
        self._bypassed = bool(checked)
        self.bypass_btn.setText("EQ Bypassed" if self._bypassed else "EQ Bypass")
        self._apply_button_states()
        self.bypassToggled.emit(self._bypassed)

    def set_muted(self, muted):
        self._muted = bool(muted)
        self.mute_btn.setText("Muted" if self._muted else "Mute")
        self._apply_button_states()

    def set_bypassed(self, bypassed):
        self._bypassed = bool(bypassed)
        self.bypass_btn.blockSignals(True)
        self.bypass_btn.setChecked(self._bypassed)
        self.bypass_btn.blockSignals(False)
        self.bypass_btn.setText("EQ Bypassed" if self._bypassed else "EQ Bypass")
        self._apply_button_states()

    def set_eq_open(self, is_open):
        self.open_eq_btn.setText("Hide EQ" if is_open else "Open EQ")

    def update_telemetry(self, sig_text, latency_ms=None, underruns=0):
        if sig_text and sig_text != self.sig_lbl.text():
            self.sig_lbl.setText(sig_text)
        if latency_ms is not None and latency_ms > 0:
            lat_txt = f"Live Buffer \u00b7 {latency_ms:.0f} ms" + (f" \u00b7 {underruns} drop" if underruns else "")
        else:
            lat_txt = "Live Buffer"
        if lat_txt != self.lat_pill.text():
            self.lat_pill.setText(lat_txt)

    def bind_palette(self, palette):
        self._palette = palette
        self.refresh_theme()

    def _apply_button_states(self):
        if not hasattr(self, "bypass_btn"):
            return
        self.bypass_btn.setProperty("warn", "true" if self._bypassed else "false")
        self.mute_btn.setProperty("warn", "true" if self._muted else "false")
        for b in (self.bypass_btn, self.mute_btn):
            b.style().unpolish(b)
            b.style().polish(b)

    def refresh_theme(self):
        pal = self._palette
        is_dark = True if pal is None else bool(getattr(pal, "is_dark", True))
        accent = "#1DB9C3" if pal is None else pal.accent.name()
        accent_hov = QColor(accent).lighter(115).name()
        if is_dark:
            card = "rgba(17, 21, 29, 214)"
            border = "rgba(255, 255, 255, 36)"
            subcard = "rgba(255, 255, 255, 11)"
            subbd = "rgba(255, 255, 255, 24)"
            fg = "#f5f8fc"
            sub = "#b6c2cf"
            muted = "#8d9aa9"
            btn_bg = "rgba(255, 255, 255, 18)"
            btn_hov = "rgba(255, 255, 255, 32)"
        else:
            card = "rgba(248, 250, 254, 224)"
            border = "rgba(20, 26, 36, 36)"
            subcard = "rgba(20, 26, 36, 10)"
            subbd = "rgba(20, 26, 36, 22)"
            fg = "#131820"
            sub = "#434f5e"
            muted = "#5e6a78"
            btn_bg = "rgba(20, 26, 36, 14)"
            btn_hov = "rgba(20, 26, 36, 26)"

        self.setStyleSheet(
            f"QFrame#syseqStage {{ background: {card}; border: 1px solid {border}; border-radius: 22px; }}"
            f"QFrame#syseqSigBox {{ background: {subcard}; border: 1px solid {subbd}; border-radius: 12px; }}"
            f"QLabel#syseqLivePill {{ background: rgba(44, 229, 155, 32); color: #2ce59b; border: 1px solid rgba(44, 229, 155, 95); "
            f"border-radius: 10px; padding: 3px 11px; font-size: 11px; font-weight: 700; }}"
            f"QLabel#syseqLatPill {{ background: {subcard}; color: {sub}; border: 1px solid {subbd}; "
            f"border-radius: 10px; padding: 3px 11px; font-size: 11px; font-weight: 600; }}"
            f"QLabel#syseqTitle {{ color: {fg}; font-size: 24px; font-weight: 700; background: transparent; }}"
            f"QLabel#syseqSub {{ color: {sub}; font-size: 12px; background: transparent; }}"
            f"QLabel#syseqSigHdr {{ color: {muted}; font-size: 9.5px; font-weight: 700; letter-spacing: 0.8px; background: transparent; }}"
            f"QLabel#syseqSigText {{ color: {fg}; font-size: 11.5px; font-weight: 600; background: transparent; }}"
            f"QLabel#syseqTip {{ color: {muted}; font-size: 10.5px; background: transparent; }}"
            f"QPushButton#syseqActionBtn {{ background: {btn_bg}; color: {fg}; border: 1px solid {subbd}; "
            f"border-radius: 10px; padding: 8px 14px; font-size: 11.5px; font-weight: 600; }}"
            f"QPushButton#syseqActionBtn:hover {{ background: {btn_hov}; }}"
            f"QPushButton#syseqActionBtn[warn=\"true\"] {{ background: rgba(243, 196, 107, 46); color: #f3c46b; border-color: #f3c46b; }}"
            f"QPushButton#syseqPrimaryBtn {{ background: {accent}; color: #051014; border: none; "
            f"border-radius: 10px; padding: 8px 16px; font-size: 11.5px; font-weight: 700; }}"
            f"QPushButton#syseqPrimaryBtn:hover {{ background: {accent_hov}; }}"
            f"QPushButton#syseqExitBtn {{ background: transparent; color: {sub}; border: 1px solid {border}; "
            f"border-radius: 10px; padding: 8px 14px; font-size: 11.5px; font-weight: 600; }}"
            f"QPushButton#syseqExitBtn:hover {{ background: {btn_bg}; color: {fg}; }}"
        )
        self._apply_button_states()


class Window(QWidget):
    VIS_BANDS = 48

    def __init__(self):
        super().__init__()
        self.setWindowTitle("EQ Player")
        self.setFocusPolicy(Qt.StrongFocus)
        self.cfg = load_settings()
        self._was_maximized = False
        self._normal_geometry = None
        self._win_icon_applied = False
        self._hicon_small = None
        self._hicon_big = None
        self._next_shuffled_order = None
        self._glass_switches = []
        self._muted_labels = []
        self._subtle_labels = []
        self._text_labels = []
        self.slider_labels = []
        self._cover_pil = None

        self._lib_events = queue.Queue()
        self._photo_events = queue.Queue()
        self._lyrics_events = queue.Queue()
        self._lib_tab = "folders"
        self._open_folder_view = None
        self._entity_detail = None
        self._queue_cleared = False
        self._last_added_queue = []
        self._force_quit = False
        self._in_tray = False
        self._discord_cover_cache = {}
        self._custom_art_dir = os.path.join(data_dir(), "custom_art")
        os.makedirs(self._custom_art_dir, exist_ok=True)

        self.db = LibraryDB(os.path.join(data_dir(), "library.db"))
        self.photo_fetcher = ArtistPhotoFetcher(
            os.path.join(data_dir(), "artist_cache"),
            on_ready=self._on_artist_photo_ready,
        )
        # Always enabled by default per v5.5 specification
        self.photo_fetcher.set_enabled(True)
        self.lyrics_fetcher = LyricsFetcher(
            os.path.join(data_dir(), "lyrics_cache"),
            on_ready=lambda p, txt: self._lyrics_events.put((p, txt)),
        )
        self.discord_rpc = DiscordRPC(client_id=(self.cfg.get("discord_client_id") or None))
        self.thumbs = ThumbManager(self.photo_fetcher, self.db)
        self.indexer = LibraryIndexer(
            self.db,
            underrun_fn=lambda: self.player._underrun_count if hasattr(self, "player") else 0,
            on_update=self._on_library_indexed,
        )

        self.theme_pal = Palette(self.cfg.get("theme", "black_glass"), self)

        self.setMinimumSize(860, 640)
        self._restore_geometry()

        self.player = Player(BANDS_NORMAL, Q_NORMAL)
        self.player.set_dvc(bool(self.cfg.get("dvc_enabled", True)))
        self.player.set_auto_preamp(bool(self.cfg.get("auto_preamp", True)))
        self.player.set_warmth(float(self.cfg.get("warmth", 0.0)))
        if bool(self.cfg.get("is_muted", False)):
            self.player.set_muted(True)
        self.devices_info = output_devices_info()
        self.devices = [(d["index"], d["label"]) for d in self.devices_info]
        self._pending_load_ui = None
        self.queue, self.order, self.pos = [], [], -1
        self.lyrics = []
        self.lyrics_synced = True
        self.seeking = False

        self._eq_dirty_normal = False
        self._eq_dirty_adv = False
        self._eq_page = 0

        self._split_mode = False
        self._syseq_ui_active = False
        self._syseq_last_telem_ts = 0.0
        self._eq_bypass = False
        self._stage_scale = 1.0
        self._stage_hide_extra = False
        self._vis_active_layout = False
        self._track_key_seq = 0
        self._resize_layout_timer = QTimer(self)
        self._resize_layout_timer.setSingleShot(True)
        self._resize_layout_timer.setInterval(100)
        self._resize_layout_timer.timeout.connect(self._layout_stage)

        self._vis_shift = 0
        self._vis_shift_anim = QPropertyAnimation(self, b"visShift", self)
        self._vis_shift_anim.setDuration(260)
        self._vis_shift_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(300)
        self._save_timer.timeout.connect(self.flush_save)

        self.bg = None
        self._prev_bg = None
        self._bg_scaled = None
        self._prev_bg_scaled = None
        self._bg_blend = 1.0
        self._bg_anim = QPropertyAnimation(self, b"bgBlend", self)
        self._bg_anim.setDuration(420)
        self._bg_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._vis_hann = np.hanning(Player.VIS_N).astype(np.float32)
        self._vis_bands = np.zeros(self.VIS_BANDS, dtype=np.float32)
        self._vis_peaks = np.zeros(self.VIS_BANDS, dtype=np.float32)
        self._vis_bin_cache = {}
        self._vis_fps = 0.0
        self._vis_fps_frames = 0
        self._vis_fps_ts = time.monotonic()
        self._vis_timer = QTimer(self)
        self._vis_timer.timeout.connect(self._vis_tick)

        self.cover_color = None
        self.sliders = []
        self._full_title = "No track loaded"
        self._full_artist = "Open Files to add music"
        self._full_album = ""
        self._file_spec = ""
        self._sig_full_text = ""
        self._sig_amber = False
        self._last_tag_bits = None
        self._predecode_target = None
        self._predecode_lock = threading.Lock()
        self._win_dev_sig = win_output_device_signature()
        self._last_dev_poll_ts = time.monotonic()
        self._devices_hotplug_pending = False
        self._refreshing_devices = False
        self._refreshing_devices_until = 0.0
        self._refresh_restore_vis = False

        self.build_ui()
        self.lib_del.bind_palette(self.theme_pal)
        for _w in (
            self.files_panel, self.eq_panel, self.lim_box, self.settings_panel,
            self.files_btn, self.eq_btn, self.settings_btn, self.lyr_btn,
            self.shuf_btn, self.prev_btn, self.play_btn, self.next_btn, self.loop_btn,
            self.dial_bass, self.dial_treble, self.dial_stereo, self.dial_balance,
            self.dial_tempo, self.dial_limiter, self.vol_pill, self.cover, self.card,
            self.diag_overlay, self.syseq_stage,
        ):
            _w.bind_palette(self.theme_pal)
        for _sw in self._glass_switches:
            _sw.bind_palette(self.theme_pal)
        self.theme_pal.changed.connect(self._on_palette_step)
        self.theme_pal._anim.finished.connect(self._apply_accent_control_styles)
        self._apply_theme_stylesheet()
        self._refresh_theme_widgets()

        self.fill_presets()
        self.apply_mode(self.cfg["mode"])
        self.apply_fx_from_cfg()
        if not bool(self.cfg.get("dvc_enabled", True)):
            self.player.set_volume(self.cfg.get("volume", 100))
        self.restore_device()
        sr_mode = self.cfg.get("sample_rate_mode", "follow")
        fixed_r = int(self.cfg.get("fixed_rate", 96000))
        self.player.set_sample_rate_mode(sr_mode, fixed_r)
        want_excl = bool(self.cfg.get("wasapi_exclusive", False)) and is_wasapi_device(self.player.device)
        self.player.set_wasapi_exclusive(want_excl)
        self._sync_wasapi_controls()
        self._sync_rate_controls()
        self._sync_transport_icons()
        self._sync_visualizer_state()

        if QApplication.instance() is not None:
            QApplication.instance().installEventFilter(self)

        self._media_filter = MediaKeyFilter({
            101: (MediaKeyFilter.VK_MEDIA_PLAY_PAUSE, self.toggle_play),
            102: (MediaKeyFilter.VK_MEDIA_NEXT_TRACK, self.next_track),
            103: (MediaKeyFilter.VK_MEDIA_PREV_TRACK, self.prev_track),
            104: (MediaKeyFilter.VK_MEDIA_STOP, self.stop_playback),
        })
        if self.cfg.get("media_keys", True):
            self._media_filter.register_all(int(self.winId()))

        self._init_library_startup()
        self._restore_last_session()
        if bool(self.cfg.get("system_eq_mode", False)):
            self._apply_syseq_ui(True, auto_open_eq=True)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(45)

    # ------------------------------------------------- persistence helpers
    def schedule_save(self):
        self._save_timer.start()

    def flush_save(self):
        if self._save_timer.isActive():
            self._save_timer.stop()
        save_settings(self.cfg)

    def _restore_geometry(self):
        w = max(860, int(self.cfg.get("win_w") or 1240))
        h = max(640, int(self.cfg.get("win_h") or 880))
        self.resize(w, h)
        x, y = self.cfg.get("win_x"), self.cfg.get("win_y")
        if isinstance(x, int) and isinstance(y, int):
            for scr in QApplication.screens():
                if scr.availableGeometry().intersects(self.frameGeometry().translated(x - self.x(), y - self.y())):
                    self.move(x, y)
                    break

    def _restore_last_session(self):
        if bool(self.cfg.get("system_eq_mode", False)):
            vb = detect_vb_cable()
            if vb["installed"] and "cable input" not in str(self.cfg.get("device", "")).lower():
                self.player.set_system_eq_mode(True)
                self.discord_rpc.clear()
                return
            self.cfg["system_eq_mode"] = False
            if hasattr(self, "syseq_cb"):
                self.syseq_cb.blockSignals(True)
                self.syseq_cb.setChecked(False)
                self.syseq_cb.blockSignals(False)
        last = self.cfg.get("last_song", "")
        if not last or not os.path.isfile(last):
            return
        if last not in self.queue:
            self.queue.append(last)
            self.rebuild_order()
            self.filter_list(self.search_box.text())
        idx = self.queue.index(last)
        if idx in self.order:
            self.pos = self.order.index(idx)
            saved_pos = max(0.0, float(self.cfg.get("play_position", 0.0) or 0.0))
            self.play_current(autoplay=False, start_pos=saved_pos)

    def get_bg_blend(self):
        return self._bg_blend

    def set_bg_blend(self, v):
        self._bg_blend = v
        self.update()

    bgBlend = Property(float, get_bg_blend, set_bg_blend)

    def get_vis_shift(self):
        return self._vis_shift

    def set_vis_shift(self, v):
        self._vis_shift = int(v)
        self._layout_stage()

    visShift = Property(int, get_vis_shift, set_vis_shift)

    # --------------------------------------------------------------- layout
    def build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 16)
        outer.setSpacing(10)

        topbar = QHBoxLayout()
        topbar.setSpacing(8)
        self.files_btn = IconButton("files", 38, bare=True)
        self.files_btn.setToolTip("Files & Song List")
        self.files_btn.clicked.connect(self.toggle_files_panel)

        self.eq_btn = IconButton("eq", 38, bare=True)
        self.eq_btn.setToolTip("Equalizer & Effects")
        self.eq_btn.clicked.connect(self.toggle_eq_panel)

        self.settings_btn = IconButton("settings", 38, bare=True)
        self.settings_btn.setToolTip("Settings")
        self.settings_btn.clicked.connect(self.toggle_settings_panel)

        topbar.addWidget(self.files_btn)
        topbar.addWidget(self.eq_btn)
        topbar.addWidget(self.settings_btn)
        topbar.addStretch(1)

        self.lyr_btn = IconButton("lyrics", 38, bare=True)
        self.lyr_btn.setToolTip("Lyrics")
        self.lyr_btn.clicked.connect(self.toggle_lyrics)
        self.lyr_btn.hide()
        topbar.addWidget(self.lyr_btn)
        outer.addLayout(topbar)

        self.audio_alert_lbl = QLabel("")
        self.audio_alert_lbl.setAlignment(Qt.AlignCenter)
        self.audio_alert_lbl.setWordWrap(True)
        self.audio_alert_lbl.setStyleSheet(
            "color: #f3c46b; font-size: 12px; padding: 6px 14px; "
            "background: rgba(243,196,107,22); border: 1px solid rgba(243,196,107,100); border-radius: 10px;"
        )
        self.audio_alert_lbl.hide()
        outer.addWidget(self.audio_alert_lbl)
        self._alert_timer = QTimer(self)
        self._alert_timer.setSingleShot(True)
        self._alert_timer.setInterval(6000)
        self._alert_timer.timeout.connect(self.audio_alert_lbl.hide)

        middle = QHBoxLayout()
        middle.setSpacing(16)

        self.files_panel = GlassPanel(radius=18)
        self.files_panel.setFixedWidth(0)
        self.files_panel.hide()
        fl = QVBoxLayout(self.files_panel)
        fl.setContentsMargins(10, 10, 10, 10)
        fl.setSpacing(8)

        # Compact segmented selector: Folders, All Songs, Artists, Albums, Composers
        seg_row = QHBoxLayout()
        seg_row.setSpacing(4)
        self._lib_tabs = {}
        for tkey, tlbl in (
            ("folders", "Folders"),
            ("songs", "All Songs"),
            ("artists", "Artists"),
            ("albums", "Albums"),
            ("composers", "Composers"),
        ):
            tb = QPushButton(tlbl)
            tb.setFocusPolicy(Qt.NoFocus)
            tb.setObjectName("segTab")
            tb.setProperty("active", "true" if tkey == self._lib_tab else "false")
            tb.clicked.connect(lambda _=False, k=tkey: self.set_library_tab(k))
            self._lib_tabs[tkey] = tb
            seg_row.addWidget(tb, 1 if tkey in ("songs", "composers") else 0)
        fl.addLayout(seg_row)

        self.search_box = QLineEdit()
        self.search_box.setObjectName("search")
        self.search_box.setPlaceholderText("Search library... (Ctrl+F)")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.textChanged.connect(self.filter_list)
        self.search_box.returnPressed.connect(lambda: self.setFocus())
        fl.addWidget(self.search_box)

        meta_bar = QHBoxLayout()
        meta_bar.setSpacing(6)
        self.count_lbl = QLabel("0 tracks")
        self.count_lbl.setStyleSheet("color: #9ba4ae; font-size: 11px; background: transparent;")
        self._subtle_labels.append(self.count_lbl)
        meta_bar.addWidget(self.count_lbl)
        meta_bar.addStretch(1)
        self.clear_queue_btn = QPushButton("Clear queue")
        self.clear_queue_btn.setObjectName("smallBtn")
        self.clear_queue_btn.setFocusPolicy(Qt.NoFocus)
        self.clear_queue_btn.setToolTip("Stop playback and clear active playback queue")
        self.clear_queue_btn.clicked.connect(self.clear)
        meta_bar.addWidget(self.clear_queue_btn)
        fl.addLayout(meta_bar)

        # Sticky folder bar (for 1 folder directly, or drilling into a folder card)
        self.folder_sticky_bar = QWidget()
        fs_lay = QHBoxLayout(self.folder_sticky_bar)
        fs_lay.setContentsMargins(2, 2, 2, 2)
        fs_lay.setSpacing(6)
        self.folder_back_btn = QPushButton("\u2190")
        self.folder_back_btn.setObjectName("smallBtn")
        self.folder_back_btn.setFixedWidth(30)
        self.folder_back_btn.setFocusPolicy(Qt.NoFocus)
        self.folder_back_btn.clicked.connect(self._close_folder_card)
        self.folder_hdr_lbl = QLabel("")
        self.folder_hdr_lbl.setStyleSheet("font-size: 12px; font-weight: 700; background: transparent;")
        self.folder_rescan_btn = QPushButton("Rescan")
        self.folder_rescan_btn.setObjectName("smallBtn")
        self.folder_rescan_btn.setFocusPolicy(Qt.NoFocus)
        self.folder_rescan_btn.clicked.connect(self._rescan_current_sticky_folder)
        self.folder_remove_btn = QPushButton("Remove")
        self.folder_remove_btn.setObjectName("smallBtn")
        self.folder_remove_btn.setFocusPolicy(Qt.NoFocus)
        self.folder_remove_btn.clicked.connect(self._remove_current_sticky_folder)
        fs_lay.addWidget(self.folder_back_btn)
        fs_lay.addWidget(self.folder_hdr_lbl, 1)
        fs_lay.addWidget(self.folder_rescan_btn)
        fs_lay.addWidget(self.folder_remove_btn)
        self.folder_sticky_bar.hide()
        fl.addWidget(self.folder_sticky_bar)

        # Circular entity detail header (Artists / Albums / Composers)
        self.entity_header_bar = QWidget()
        eh_lay = QHBoxLayout(self.entity_header_bar)
        eh_lay.setContentsMargins(2, 2, 2, 4)
        eh_lay.setSpacing(8)
        self.entity_back_btn = QPushButton("\u2190")
        self.entity_back_btn.setObjectName("smallBtn")
        self.entity_back_btn.setFixedWidth(30)
        self.entity_back_btn.setFocusPolicy(Qt.NoFocus)
        self.entity_back_btn.clicked.connect(self._close_entity_detail)
        self.entity_avatar = QLabel()
        self.entity_avatar.setFixedSize(46, 46)
        self.entity_avatar.setAlignment(Qt.AlignCenter)
        eh_txt = QVBoxLayout()
        eh_txt.setContentsMargins(0, 0, 0, 0)
        eh_txt.setSpacing(1)
        self.entity_title_lbl = QLabel("")
        self.entity_title_lbl.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent;")
        self.entity_sub_lbl = QLabel("")
        self.entity_sub_lbl.setStyleSheet("font-size: 11px; color: #9ba4ae; background: transparent;")
        eh_txt.addWidget(self.entity_title_lbl)
        eh_txt.addWidget(self.entity_sub_lbl)
        eh_lay.addWidget(self.entity_back_btn)
        eh_lay.addWidget(self.entity_avatar)
        eh_lay.addLayout(eh_txt, 1)
        self.entity_art_btn = QPushButton("Edit Art")
        self.entity_art_btn.setObjectName("smallBtn")
        self.entity_art_btn.setFocusPolicy(Qt.NoFocus)
        self.entity_art_btn.setCursor(Qt.PointingHandCursor)
        self.entity_art_btn.setToolTip("Upload or change artwork")
        self.entity_art_btn.clicked.connect(self._open_current_entity_art_editor)
        eh_lay.addWidget(self.entity_art_btn)
        self.entity_header_bar.hide()
        fl.addWidget(self.entity_header_bar)

        self.lib_model = LibraryListModel(self)
        self.lib_del = LibraryItemDelegate(self.thumbs, self.theme_pal, self)
        self.lib_view = LibraryListView(self.lib_del, self)
        self.lib_view.setModel(self.lib_model)
        self.lib_view.rowActivated.connect(self.on_library_row_activated)
        self.lib_view.rescanFolderClicked.connect(self.rescan_folder)
        self.lib_view.removeFolderClicked.connect(self.remove_folder)
        self.lib_view.editTrackRequested.connect(self.open_tag_editor_for_track)
        self.lib_view.editEntityArtRequested.connect(self.open_entity_art_editor)
        fl.addWidget(self.lib_view, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        for text, fn in (("Add Songs", self.add_songs), ("Add Folder", self.open_folder)):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.setObjectName("accent")
            b.clicked.connect(fn)
            btn_row.addWidget(b)
        fl.addLayout(btn_row)
        middle.addWidget(self.files_panel)

        self._files_anim = QPropertyAnimation(self.files_panel, b"drawerWidth", self)
        self._files_anim.setDuration(240)
        self._files_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._files_anim.finished.connect(self._on_files_anim_done)

        self.center_wrap = StageCanvas(self)
        self.center_wrap.setMinimumSize(180, 160)

        self.cover = CoverGlow(self.center_wrap)
        self.cover.setContextMenuPolicy(Qt.CustomContextMenu)
        self.cover.customContextMenuRequested.connect(self._show_cover_ctx_menu)
        self.vol_pill = VolumePill(self.center_wrap)

        self.title_lbl = QLabel(self._full_title, self.center_wrap)
        self.title_lbl.setAlignment(Qt.AlignCenter)
        self.title_lbl.setStyleSheet("font-size: 24px; font-weight: 700; background: transparent;")

        self.artist_lbl = QLabel(self._full_artist, self.center_wrap)
        self.artist_lbl.setAlignment(Qt.AlignCenter)
        self.artist_lbl.setStyleSheet("color: #b8bdc4; font-size: 14px; background: transparent;")

        self.album_lbl = QLabel("", self.center_wrap)
        self.album_lbl.setAlignment(Qt.AlignCenter)
        self.album_lbl.setStyleSheet(f"color: {ACCENT}; font-size: 12px; background: transparent;")

        self.meta_lbl = QLabel("", self.center_wrap)
        self.meta_lbl.setAlignment(Qt.AlignCenter)
        self.meta_lbl.setStyleSheet("color: #9ba5b0; font-size: 12px; letter-spacing: 0.4px; background: transparent;")

        self.sig_pill = QLabel("", self.center_wrap)
        self.sig_pill.setAlignment(Qt.AlignCenter)
        self.sig_pill.setStyleSheet(
            "color: #b4dce0; font-size: 11px; padding: 3px 11px; "
            "background: rgba(255,255,255,14); border: 1px solid rgba(255,255,255,30); border-radius: 10px;"
        )
        self.sig_pill.hide()

        self.shuf_btn = IconButton("shuffle", 38, bare=True, parent=self.center_wrap)
        self.shuf_btn.setToolTip("Shuffle")
        self.shuf_btn.clicked.connect(self.toggle_shuffle)

        self.prev_btn = IconButton("prev", 46, parent=self.center_wrap)
        self.prev_btn.clicked.connect(self.prev_track)

        self.play_btn = IconButton("play", 58, accent=True, parent=self.center_wrap)
        self.play_btn.clicked.connect(self.toggle_play)

        self.next_btn = IconButton("next", 46, parent=self.center_wrap)
        self.next_btn.clicked.connect(self.next_track)

        self.loop_btn = IconButton("loop", 38, bare=True, parent=self.center_wrap)
        self.loop_btn.clicked.connect(self.cycle_loop)

        self.t_now = QLabel("0:00", self.center_wrap)
        self.t_total = QLabel("0:00", self.center_wrap)
        for lbl in (self.t_now, self.t_total):
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet("color: #aeb4bb; font-size: 11px; background: transparent;")
        self.seek = QSlider(Qt.Horizontal, self.center_wrap)
        self.seek.setFocusPolicy(Qt.NoFocus)
        self.seek.setRange(0, 1000)
        self.seek.sliderPressed.connect(lambda: setattr(self, "seeking", True))
        self.seek.sliderMoved.connect(lambda v: self.t_now.setText(fmt(v / 1000 * self.player.duration())))
        self.seek.sliderReleased.connect(self.on_seek_release)

        self.syseq_stage = SystemEqStage(self.center_wrap)
        self.syseq_stage.bypassToggled.connect(self._on_syseq_bypass_toggled)
        self.syseq_stage.muteToggled.connect(self.toggle_mute)
        self.syseq_stage.openEqClicked.connect(self.toggle_eq_panel)
        self.syseq_stage.exitClicked.connect(self._exit_syseq_mode)
        self.syseq_stage.hide()

        middle.addWidget(self.center_wrap, 1)

        self.card = LyricsBlossomCard(on_seek_ts=self.seek_to_timestamp)
        self.card.setFixedWidth(0)
        self.card.hide()
        middle.addWidget(self.card)

        self._card_anim = QPropertyAnimation(self.card, b"drawerWidth", self)
        self._card_anim.setDuration(240)
        self._card_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._card_anim.finished.connect(self._on_card_anim_done)

        outer.addLayout(middle, 1)

        # ---- Bottom EQ drawer (2 swipeable pages)
        self.eq_panel = SwipeableGlassPanel(on_swipe=self._swipe_eq_page, radius=18)
        self.eq_panel.setFixedHeight(0)
        self.eq_panel.hide()
        ev = QVBoxLayout(self.eq_panel)
        ev.setContentsMargins(14, 10, 14, 12)
        ev.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.tab_bands = QPushButton("Bands")
        self.tab_bands.setFocusPolicy(Qt.NoFocus)
        self.tab_bands.setObjectName("tab")
        self.tab_bands.setProperty("active", "true")
        self.tab_bands.clicked.connect(lambda: self.set_eq_page(0))

        self.tab_fx = QPushButton("Tone, Tempo & Limiter")
        self.tab_fx.setFocusPolicy(Qt.NoFocus)
        self.tab_fx.setObjectName("tab")
        self.tab_fx.setProperty("active", "false")
        self.tab_fx.clicked.connect(lambda: self.set_eq_page(1))

        bar.addWidget(self.tab_bands)
        bar.addWidget(self.tab_fx)
        bar.addStretch(1)

        self.mode_cb = GlassToggleSwitch(left_label="Normal", right_label="Pro")
        self.mode_cb.setToolTip("Switch between Normal (10-band) and Pro (31-band) Equalizer")
        self.mode_cb.toggled.connect(self.on_mode_switch)
        self._glass_switches.append(self.mode_cb)
        bar.addWidget(self.mode_cb)

        self.preset_box = QComboBox()
        self.preset_box.setFocusPolicy(Qt.NoFocus)
        self.preset_box.setMinimumWidth(175)
        self.preset_box.activated.connect(self.load_preset)
        bar.addWidget(self.preset_box)

        self.save_preset_stack = QStackedWidget()
        self.save_preset_stack.setFixedHeight(32)
        self.save_preset_btn = QPushButton("Save preset")
        self.save_preset_btn.setFocusPolicy(Qt.NoFocus)
        self.save_preset_btn.setObjectName("accent")
        self.save_preset_btn.clicked.connect(self.start_save_preset)
        self.save_preset_edit = InlineLineEdit(self._commit_save_preset, self._cancel_save_preset)
        self.save_preset_edit.setObjectName("search")
        self.save_preset_edit.setPlaceholderText("Preset name...")
        self.save_preset_edit.setAlignment(Qt.AlignLeft)
        self.save_preset_edit.setMinimumWidth(150)
        self.save_preset_stack.addWidget(self.save_preset_btn)
        self.save_preset_stack.addWidget(self.save_preset_edit)
        bar.addWidget(self.save_preset_stack)

        for text, fn in (("Delete", self.delete_preset),
                         ("Import AutoEQ", self.import_autoeq_dialog),
                         ("Reset", self.reset_eq)):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(fn)
            bar.addWidget(b)
        ev.addLayout(bar)

        self.eq_notice_lbl = QLabel("")
        self.eq_notice_lbl.setStyleSheet("color: #f3c46b; font-size: 11px; background: transparent; padding: 0 2px;")
        self.eq_notice_lbl.hide()
        ev.addWidget(self.eq_notice_lbl)
        self._eq_notice_timer = QTimer(self)
        self._eq_notice_timer.setSingleShot(True)
        self._eq_notice_timer.setInterval(6500)
        self._eq_notice_timer.timeout.connect(self.eq_notice_lbl.hide)

        self.eq_stack = QStackedWidget()
        p_bands = QWidget()
        self.eq_row = QHBoxLayout(p_bands)
        self.eq_row.setContentsMargins(0, 4, 0, 0)
        self.eq_row.setSpacing(2)
        self.eq_stack.addWidget(p_bands)

        p_fx = QWidget()
        fx_lay = QHBoxLayout(p_fx)
        fx_lay.setContentsMargins(12, 6, 12, 4)
        fx_lay.setSpacing(14)
        fx_lay.addStretch(1)

        self.dial_bass = RotaryDial(
            "Bass", -12.0, 12.0, 0.0, step=0.5, bipolar=True,
            fmt_fn=lambda v: f"{v:+.1f} dB", on_change=self.on_bass_dial)
        self.dial_treble = RotaryDial(
            "Treble", -12.0, 12.0, 0.0, step=0.5, bipolar=True,
            fmt_fn=lambda v: f"{v:+.1f} dB", on_change=self.on_treble_dial)
        self.dial_stereo = RotaryDial(
            "Stereo Expand", 0.0, 200.0, 100.0, step=5.0, bipolar=True,
            fmt_fn=lambda v: f"{int(round(v))}%", on_change=self.on_stereo_dial)
        self.dial_balance = RotaryDial(
            "Balance", -100.0, 100.0, 0.0, step=5.0, bipolar=True,
            fmt_fn=lambda v: "Center" if abs(v) < 1 else (f"L {int(abs(v))}%" if v < 0 else f"R {int(v)}%"),
            on_change=self.on_balance_dial)
        self.dial_tempo = RotaryDial(
            "Tempo", 0.50, 2.00, 1.00, step=0.05, bipolar=True,
            fmt_fn=lambda v: f"{v:.2f}x", on_change=self.on_tempo_dial)
        self.dial_warmth = RotaryDial(
            "Warmth", 0.0, 100.0, float(self.cfg.get("warmth", 0.0)), step=5.0, bipolar=False,
            fmt_fn=lambda v: f"{int(round(v))}%", on_change=self.on_warmth_dial)

        for d in (self.dial_bass, self.dial_treble, self.dial_warmth, self.dial_stereo, self.dial_balance, self.dial_tempo):
            fx_lay.addWidget(d)

        self.lim_box = GlassPanel(radius=14)
        lim_lay = QVBoxLayout(self.lim_box)
        lim_lay.setContentsMargins(14, 10, 14, 8)
        lim_lay.setSpacing(4)
        self.auto_pre_cb = GlassToggleSwitch("Auto-Headroom Preamp")
        self.auto_pre_cb.setChecked(bool(self.cfg.get("auto_preamp", True)))
        self.auto_pre_cb.toggled.connect(self.on_auto_preamp_toggle)
        self._glass_switches.append(self.auto_pre_cb)
        lim_lay.addWidget(self.auto_pre_cb, 0, Qt.AlignHCenter)
        self.lim_cb = GlassToggleSwitch("Hard Limiter (IEM Safe)")
        self.lim_cb.setChecked(True)
        self.lim_cb.toggled.connect(self.on_limiter_toggle)
        self._glass_switches.append(self.lim_cb)
        lim_lay.addWidget(self.lim_cb, 0, Qt.AlignHCenter)
        self.dial_limiter = RotaryDial(
            "Ceiling", -18.0, -0.1, float(self.cfg.get("limiter_db", -0.3)), step=0.1, bipolar=False,
            fmt_fn=lambda v: f"{v:.1f} dB", on_change=self.on_limiter_dial, size=70)
        lim_lay.addWidget(self.dial_limiter, 0, Qt.AlignHCenter)
        fx_lay.addWidget(self.lim_box)
        fx_lay.addStretch(1)

        self.eq_stack.addWidget(p_fx)
        ev.addWidget(self.eq_stack, 1)
        outer.addWidget(self.eq_panel)

        self._eq_anim = QPropertyAnimation(self.eq_panel, b"drawerHeight", self)
        self._eq_anim.setDuration(240)
        self._eq_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._eq_anim.finished.connect(self._on_eq_anim_done)

        # ---- Floating Settings popover
        self.settings_panel = GlassPanel(radius=16, solid=True, parent=self)
        self.settings_panel.setFixedWidth(432)
        self.settings_panel.setFixedHeight(0)
        self.settings_panel.hide()
        s_outer = QVBoxLayout(self.settings_panel)
        s_outer.setContentsMargins(16, 14, 14, 14)
        s_outer.setSpacing(8)

        hdr = QLabel("Settings")
        hdr.setStyleSheet("font-size: 15px; font-weight: 700; background: transparent;")
        self._text_labels.append(hdr)
        s_outer.addWidget(hdr)
        self._settings_hdr = hdr

        self.settings_scroll = QScrollArea()
        self.settings_scroll.setWidgetResizable(True)
        self.settings_scroll.setFrameShape(QFrame.NoFrame)
        self.settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.settings_scroll.setFocusPolicy(Qt.NoFocus)
        self._settings_inner = QWidget()
        sl = QVBoxLayout(self._settings_inner)
        sl.setContentsMargins(0, 0, 6, 0)
        sl.setSpacing(8)
        self.settings_scroll.setWidget(self._settings_inner)
        s_outer.addWidget(self.settings_scroll, 1)

        dev_lbl = QLabel("Output Device")
        dev_lbl.setStyleSheet("color: #a9b3bd; font-size: 11px; background: transparent;")
        self._muted_labels.append(dev_lbl)
        sl.addWidget(dev_lbl)
        dev_row = QHBoxLayout()
        dev_row.setSpacing(6)
        self.dev_box = QComboBox()
        self.dev_box.setFocusPolicy(Qt.NoFocus)
        self.dev_box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.dev_box.setMinimumContentsLength(22)
        self.dev_box.addItems(["System default"] + [n for _, n in self.devices])
        self.dev_box.activated.connect(self.pick_device)
        self.refresh_dev_btn = QPushButton("Refresh")
        self.refresh_dev_btn.setFocusPolicy(Qt.NoFocus)
        self.refresh_dev_btn.setToolTip("Re-scan Windows audio devices and exclusive rates")
        self.refresh_dev_btn.clicked.connect(self.refresh_devices_clicked)
        dev_row.addWidget(self.dev_box, 1)
        dev_row.addWidget(self.refresh_dev_btn)
        sl.addLayout(dev_row)

        self.excl_cb = GlassToggleSwitch("WASAPI Exclusive")
        self.excl_cb.setChecked(bool(self.cfg.get("wasapi_exclusive", False)))
        self.excl_cb.toggled.connect(self.on_wasapi_exclusive_toggle)
        self._glass_switches.append(self.excl_cb)
        sl.addWidget(self.excl_cb)

        self.excl_sub = QLabel("Silences Windows sounds and other apps while active.")
        self.excl_sub.setWordWrap(True)
        self.excl_sub.setStyleSheet("color: #8f9aa5; font-size: 11px; padding-left: 6px; background: transparent;")
        self._subtle_labels.append(self.excl_sub)
        sl.addWidget(self.excl_sub)

        sr_row = QHBoxLayout()
        sr_row.setSpacing(8)
        sr_lbl = QLabel("Sample Rate")
        sr_lbl.setStyleSheet("color: #a9b3bd; font-size: 11px; background: transparent;")
        self._muted_labels.append(sr_lbl)
        self.sr_mode_box = QComboBox()
        self.sr_mode_box.setFocusPolicy(Qt.NoFocus)
        self.sr_mode_box.addItem("Follow Track Rate", "follow")
        self.sr_mode_box.addItem("Fixed Output Rate", "fixed")
        self.sr_mode_box.setCurrentIndex(1 if self.cfg.get("sample_rate_mode") == "fixed" else 0)
        self.sr_mode_box.activated.connect(self.on_sample_rate_mode_changed)

        self.fixed_rate_box = QComboBox()
        self.fixed_rate_box.setFocusPolicy(Qt.NoFocus)
        self.fixed_rate_box.activated.connect(self.on_fixed_rate_changed)
        sr_row.addWidget(sr_lbl)
        sr_row.addWidget(self.sr_mode_box, 1)
        sr_row.addWidget(self.fixed_rate_box)
        sl.addLayout(sr_row)

        if not HAS_SOXR:
            self.soxr_warn = QLabel("Note: 'soxr' is missing — using linear resampler fallback.")
            self.soxr_warn.setWordWrap(True)
            self.soxr_warn.setStyleSheet("color: #f3c46b; font-size: 11px; background: transparent;")
            sl.addWidget(self.soxr_warn)
        else:
            self.soxr_warn = None

        self.vis_cb = GlassToggleSwitch("Music Visualizer (reactive pitch-black mode)")
        self.vis_cb.setChecked(bool(self.cfg.get("visualizer", False)))
        self.vis_cb.toggled.connect(self.on_visualizer_toggle)
        self._glass_switches.append(self.vis_cb)
        if self.cfg.get("theme") == "low":
            self.vis_cb.setChecked(False)
            self.vis_cb.setEnabled(False)
        sl.addWidget(self.vis_cb)

        self.dvc_cb = GlassToggleSwitch("DVC (Direct Volume Control — zero hiss)")
        self.dvc_cb.setChecked(bool(self.cfg.get("dvc_enabled", True)))
        self.dvc_cb.toggled.connect(self.on_dvc_toggle)
        self._glass_switches.append(self.dvc_cb)
        sl.addWidget(self.dvc_cb)

        self.dvc_sub = QLabel("Hardware volume for lowest hiss floor.")
        self.dvc_sub.setWordWrap(True)
        self.dvc_sub.setStyleSheet("color: #8f9aa5; font-size: 11px; padding-left: 6px; background: transparent;")
        self._subtle_labels.append(self.dvc_sub)
        sl.addWidget(self.dvc_sub)

        self.syseq_cb = GlassToggleSwitch("System-Wide EQ Mode (VB-Cable)")
        self.syseq_cb.setChecked(bool(self.cfg.get("system_eq_mode", False)))
        self.syseq_cb.toggled.connect(self.on_system_eq_toggle)
        self._glass_switches.append(self.syseq_cb)
        sl.addWidget(self.syseq_cb)

        self.syseq_sub = QLabel("Route apps via CABLE Input \u2192 EQ \u2192 your headphones.")
        self.syseq_sub.setWordWrap(True)
        self.syseq_sub.setStyleSheet("color: #8f9aa5; font-size: 11px; padding-left: 6px; background: transparent;")
        self._subtle_labels.append(self.syseq_sub)
        sl.addWidget(self.syseq_sub)

        rg_row = QHBoxLayout()
        rg_row.setSpacing(10)
        rg_lbl = QLabel("ReplayGain")
        rg_lbl.setStyleSheet("color: #a9b3bd; font-size: 11px; background: transparent;")
        self._muted_labels.append(rg_lbl)
        self.rg_box = QComboBox()
        self.rg_box.setFocusPolicy(Qt.NoFocus)
        self.rg_box.addItems(["Off", "Track", "Album"])
        cur_rg = {"off": "Off", "track": "Track", "album": "Album"}.get(self.cfg.get("replaygain", "off"), "Off")
        self.rg_box.setCurrentText(cur_rg)
        self.rg_box.activated.connect(self.on_replaygain_changed)
        rg_row.addWidget(rg_lbl)
        rg_row.addWidget(self.rg_box, 1)
        sl.addLayout(rg_row)

        theme_row = QHBoxLayout()
        theme_row.setSpacing(10)
        theme_lbl = QLabel("Theme")
        theme_lbl.setStyleSheet("color: #a9b3bd; font-size: 11px; background: transparent;")
        self._muted_labels.append(theme_lbl)
        self.theme_box = QComboBox()
        self.theme_box.setFocusPolicy(Qt.NoFocus)
        cur_tid = self.cfg.get("theme", "black_glass")
        sel_t = 0
        for idx_t, (tid, tspec) in enumerate(THEMES.items()):
            self.theme_box.addItem(tspec["label"], tid)
            if tid == cur_tid:
                sel_t = idx_t
        self.theme_box.setCurrentIndex(sel_t)
        self.theme_box.activated.connect(self.on_theme_changed)
        theme_row.addWidget(theme_lbl)
        theme_row.addWidget(self.theme_box, 1)
        sl.addLayout(theme_row)

        sc_hdr = QLabel("Keyboard Shortcuts")
        sc_hdr.setStyleSheet("color: #a9b3bd; font-size: 11px; margin-top: 2px; background: transparent;")
        self._muted_labels.append(sc_hdr)
        sl.addWidget(sc_hdr)
        sc_txt = QLabel(
            "Space: Play / Pause    Left / Right: Seek \u00b15s\n"
            "Up / Down: Volume \u00b15%    Ctrl+F: Search\n"
            "F11: Full-screen    Esc: Clear / Close / Exit Full-screen"
        )
        sc_txt.setStyleSheet("color: #cfd7df; font-size: 11px; line-height: 1.45; background: transparent;")
        self._text_labels.append(sc_txt)
        sl.addWidget(sc_txt)

        diag_row = QHBoxLayout()
        diag_row.setSpacing(8)
        self.copy_diag_btn = QPushButton("Diagnostics")
        self.copy_diag_btn.setFocusPolicy(Qt.NoFocus)
        self.copy_diag_btn.clicked.connect(self.open_diagnostics_panel)
        self.settings_status_lbl = QLabel("")
        self.settings_status_lbl.setStyleSheet("color: #7ce7ed; font-size: 11px; background: transparent;")
        diag_row.addWidget(self.copy_diag_btn)
        diag_row.addWidget(self.settings_status_lbl, 1)
        sl.addLayout(diag_row)

        self.diag_overlay = ScoreDiagnosticsOverlay(
            __version__, self.player, self.cfg,
            lib_stats_fn=self.db.library_stats,
            discord_status_fn=lambda: self.discord_rpc.status_text,
            fps_fn=lambda: (float(self._vis_fps) if self._vis_timer.isActive() else 0.0),
            has_soxr=HAS_SOXR, parent=self,
        )
        self.tag_editor = TagEditorOverlay(
            self.db, self._custom_art_dir,
            photo_fetcher=self.photo_fetcher,
            lyrics_fetcher=self.lyrics_fetcher,
            read_embedded_lyrics_fn=read_raw_lyrics,
            on_applied=self._on_tag_override_applied,
            parent=self,
        )
        self.tag_editor.bind_palette(self.theme_pal)
        self._setup_system_tray()

        self._settings_anim = QPropertyAnimation(self.settings_panel, b"drawerHeight", self)
        self._settings_anim.setDuration(220)
        self._settings_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._settings_anim.finished.connect(self._on_settings_anim_done)

        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.focus_search)

    # ---------------------------------------------------- Visualizer
    def _is_visualizer_active(self):
        if getattr(self, "_layout_test_vis", False):
            return True
        if not bool(self.cfg.get("visualizer", False)):
            return False
        if self.player.is_playing():
            return True
        if getattr(self, "_refreshing_devices", False) and time.monotonic() < getattr(self, "_refreshing_devices_until", 0.0):
            return bool(getattr(self, "_refresh_restore_vis", False))
        p = self._pending_load_ui
        return bool(p and p[2])

    def on_visualizer_toggle(self, on):
        self.cfg["visualizer"] = bool(on)
        self.schedule_save()
        self._sync_visualizer_state()

    def _sync_visualizer_state(self):
        active = self._is_visualizer_active()
        self.player.vis_capture = active
        interval_ms = int(self.theme_pal.spec["vis_interval_ms"]) if hasattr(self, "theme_pal") else 33
        if active and not getattr(self, "_layout_test_vis", False):
            if self._vis_timer.interval() != interval_ms:
                self._vis_timer.setInterval(interval_ms)
            if not self._vis_timer.isActive():
                self._vis_timer.start(interval_ms)
        else:
            if self._vis_timer.isActive():
                self._vis_timer.stop()
            if not active:
                self._vis_bands.fill(0.0)
                self._vis_peaks.fill(0.0)
        if hasattr(self, "theme_pal"):
            prev_ov = self.theme_pal.vis_override
            self.theme_pal.set_vis_override(active and self.theme_pal.is_white)
            if self.theme_pal.vis_override != prev_ov:
                self._apply_theme_stylesheet()
            self._refresh_theme_widgets()

        target_shift = min(195, max(88, int(self.height() * 0.22))) if active else 0
        self._vis_active_layout = active
        if getattr(self, "_layout_test_vis", False):
            self._vis_shift_anim.stop()
            self._vis_shift = target_shift
            self._layout_stage()
        elif self._vis_shift != target_shift or self._vis_shift_anim.state() == QPropertyAnimation.Running:
            if self._vis_shift_anim.endValue() != target_shift or self._vis_shift_anim.state() != QPropertyAnimation.Running:
                self._vis_shift_anim.stop()
                self._vis_shift_anim.setStartValue(int(self._vis_shift))
                self._vis_shift_anim.setEndValue(int(target_shift))
                self._vis_shift_anim.start()
        self.update()

    def _get_vis_bins(self, rate):
        rate_k = max(8000, int(rate))
        if rate_k not in self._vis_bin_cache:
            freqs = np.fft.rfftfreq(Player.VIS_N, 1.0 / rate_k)
            edges = np.geomspace(35.0, min(16000.0, rate_k * 0.45), self.VIS_BANDS + 1)
            bins = []
            for i in range(self.VIS_BANDS):
                mask = (freqs >= edges[i]) & (freqs < edges[i + 1])
                if np.any(mask):
                    bins.append(np.flatnonzero(mask))
                else:
                    idx = min(len(freqs) - 1, int(np.searchsorted(freqs, edges[i])))
                    bins.append(np.array([idx], dtype=np.intp))
            self._vis_bin_cache[rate_k] = bins
        return self._vis_bin_cache[rate_k]

    def _vis_tick(self):
        if not self._is_visualizer_active():
            self._sync_visualizer_state()
            return
        if not self.player.is_playing():
            # Soft decay while next async track is decoding so spectrum never flickers/disappears
            self._vis_bands *= 0.86
            self._vis_peaks *= 0.94
            self.update()
            return
        buf, rate = self.player.snapshot_vis()
        spec = np.abs(np.fft.rfft(buf * self._vis_hann)) / (Player.VIS_N * 0.25)
        bins = self._get_vis_bins(rate)
        targets = np.empty(self.VIS_BANDS, dtype=np.float32)
        for i, idxs in enumerate(bins):
            val = float(np.max(spec[idxs]))
            targets[i] = np.clip((20.0 * math.log10(val + 1e-5) + 52.0) / 48.0, 0.0, 1.0)

        up = targets > self._vis_bands
        self._vis_bands[up] = self._vis_bands[up] * 0.42 + targets[up] * 0.58
        self._vis_bands[~up] = self._vis_bands[~up] * 0.80 + targets[~up] * 0.20
        self._vis_peaks = np.maximum(self._vis_peaks * 0.96, self._vis_bands)
        self._vis_fps_frames += 1
        _fn = time.monotonic()
        _fd = _fn - self._vis_fps_ts
        if _fd >= 0.5:
            self._vis_fps = round(self._vis_fps_frames / _fd, 1)
            self._vis_fps_frames = 0
            self._vis_fps_ts = _fn
        self.update()

    # ---------------------------------------------------- EQ page switch
    def _swipe_eq_page(self, direction):
        self.set_eq_page(max(0, min(1, self._eq_page + direction)))

    def set_eq_page(self, idx):
        if idx == self._eq_page:
            return
        old_w = self.eq_stack.currentWidget()
        new_w = self.eq_stack.widget(idx)
        self._eq_page = idx
        self.tab_bands.setProperty("active", "true" if idx == 0 else "false")
        self.tab_fx.setProperty("active", "true" if idx == 1 else "false")
        for b in (self.tab_bands, self.tab_fx):
            b.style().unpolish(b)
            b.style().polish(b)

        w, h = self.eq_stack.width(), self.eq_stack.height()
        if w < 20:
            self.eq_stack.setCurrentIndex(idx)
            return

        direction = 1 if idx > self.eq_stack.currentIndex() else -1
        new_w.setGeometry(direction * w, 0, w, h)
        new_w.show()
        new_w.raise_()

        self._slide_in = QPropertyAnimation(new_w, b"pos", self)
        self._slide_in.setDuration(220)
        self._slide_in.setEasingCurve(QEasingCurve.OutCubic)
        self._slide_in.setStartValue(QPoint(direction * w, 0))
        self._slide_in.setEndValue(QPoint(0, 0))

        self._slide_out = QPropertyAnimation(old_w, b"pos", self)
        self._slide_out.setDuration(220)
        self._slide_out.setEasingCurve(QEasingCurve.OutCubic)
        self._slide_out.setStartValue(QPoint(0, 0))
        self._slide_out.setEndValue(QPoint(-direction * w, 0))
        self._slide_out.finished.connect(lambda: self.eq_stack.setCurrentIndex(idx))

        self._slide_in.start()
        self._slide_out.start()

    # ---------------------------------------------------- drawer & shortcuts
    def _animate_drawer(self, widget, anim, target_open, open_size):
        anim.stop()
        cur = widget.width() if anim.propertyName() == b"drawerWidth" else widget.height()
        if not widget.isVisible():
            cur = 0
            widget.show()
        anim.setStartValue(cur)
        anim.setEndValue(open_size if target_open else 0)
        anim.start()

    def toggle_files_panel(self):
        opening = not self.files_panel.isVisible() or self._files_anim.endValue() == 0
        if opening and self.width() < 1150 and self._is_drawer_open(self.card, self._card_anim):
            self._hide_card()
        self.files_btn.set_active(opening)
        self._animate_drawer(self.files_panel, self._files_anim, opening, 340)

    def _on_files_anim_done(self):
        if self._files_anim.endValue() == 0:
            self.files_panel.hide()
        self._layout_stage()

    def toggle_eq_panel(self):
        opening = not self._is_drawer_open(self.eq_panel, self._eq_anim)
        self.eq_btn.set_active(opening)
        if hasattr(self, "syseq_stage"):
            self.syseq_stage.set_eq_open(opening)
        self._animate_drawer(self.eq_panel, self._eq_anim, opening, 305)

    def _on_eq_anim_done(self):
        if self._eq_anim.endValue() == 0:
            self.eq_panel.hide()
        self._layout_stage()

    def toggle_settings_panel(self):
        opening = not self.settings_panel.isVisible() or self._settings_anim.endValue() == 0
        self.settings_btn.set_active(opening)
        if opening:
            _cur_sig = win_output_device_signature()
            if (
                getattr(self, "_devices_hotplug_pending", False)
                or _cur_sig != self._win_dev_sig
            ) and self.refresh_dev_btn.isEnabled():
                self._win_dev_sig = _cur_sig
                self.refresh_devices_clicked()
            pos = self.settings_btn.mapTo(self, QPoint(0, self.settings_btn.height() + 8))
            self.settings_panel.move(pos)
            self.settings_panel.raise_()
        max_avail = max(320, self.height() - (self.settings_btn.y() + self.settings_btn.height() + 22))
        content_h = self._settings_inner.layout().sizeHint().height() + self._settings_hdr.sizeHint().height() + 44
        target_h = min(max_avail, max(440, content_h)) if opening else 0
        self._animate_drawer(self.settings_panel, self._settings_anim, opening, target_h)

    def _on_settings_anim_done(self):
        if self._settings_anim.endValue() == 0:
            self.settings_panel.hide()

    def _position_vol_pill(self):
        if not hasattr(self, "vol_pill"):
            return
        anchor = self.syseq_stage if (getattr(self, "_syseq_ui_active", False) and hasattr(self, "syseq_stage")) else getattr(self, "cover", None)
        if anchor is None:
            return
        px = int(anchor.x() + (anchor.width() - self.vol_pill.width()) / 2)
        py = max(4, int(anchor.y() + anchor.height() - self.vol_pill.height() - 10))
        self.vol_pill.move(px, py)
        self.vol_pill.raise_()

    def adjust_volume(self, delta_pct):
        cur = int(self.cfg.get("volume", 100))
        nxt = max(0, min(100, cur + int(delta_pct)))
        self.cfg["volume"] = nxt
        self.player.set_volume(nxt)
        self.schedule_save()
        self._position_vol_pill()
        self.vol_pill.show_volume(nxt)

    def seek_relative(self, delta_sec):
        if getattr(self, "_syseq_ui_active", False) or not self.player._has_source():
            return
        dur = self.player.duration() or 0.0
        target = max(0.0, min(dur, self.player.position() + float(delta_sec)))
        self._invalidate_predecode()
        self.player.seek(target)
        if not self.seeking:
            self.seek.setValue(int(min(1.0, target / (dur or 1.0)) * 1000))
        self.t_now.setText(fmt(target))
        self.update_lyrics(target)
        self.cfg["play_position"] = target
        self.schedule_save()
        self._sync_current_discord_state(target)

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.exit_fullscreen()
        else:
            self._was_maximized = self.isMaximized()
            if not self._was_maximized:
                self._normal_geometry = self.saveGeometry()
            self.showFullScreen()

    def exit_fullscreen(self):
        if not self.isFullScreen():
            return
        self.showNormal()
        if getattr(self, "_was_maximized", False):
            self.showMaximized()
        elif getattr(self, "_normal_geometry", None):
            self.restoreGeometry(self._normal_geometry)

    def _is_drawer_open(self, panel, anim):
        return panel.isVisible() and anim.endValue() != 0

    def _widget_contains_global(self, widget, global_pos):
        if not widget or not widget.isVisible():
            return False
        top_left = widget.mapToGlobal(QPoint(0, 0))
        return QRect(top_left, widget.size()).contains(global_pos)

    def _handle_click_outside_drawers(self, obj, e):
        if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
            return
        if not isinstance(obj, QWidget) or obj.window() is not self:
            return
        gp = e.globalPosition().toPoint() if hasattr(e, "globalPosition") else e.globalPos()
        drawers = (
            (self.settings_panel, self._settings_anim, self.settings_btn, self.toggle_settings_panel),
            (self.eq_panel, self._eq_anim, self.eq_btn, self.toggle_eq_panel),
            (self.files_panel, self._files_anim, self.files_btn, self.toggle_files_panel),
        )
        for panel, anim, btn, toggle_fn in drawers:
            if self._is_drawer_open(panel, anim):
                if not self._widget_contains_global(panel, gp) and not self._widget_contains_global(btn, gp):
                    toggle_fn()
        if hasattr(self, "diag_overlay") and self.diag_overlay.isVisible():
            if not self._widget_contains_global(self.diag_overlay, gp) and not self._widget_contains_global(self.copy_diag_btn, gp):
                self.diag_overlay.close_overlay()

    def _handle_escape(self):
        if self.search_box.text():
            self.search_box.clear()
            return True
        if hasattr(self, "diag_overlay") and self.diag_overlay.isVisible():
            self.diag_overlay.close_overlay()
            return True
        if self._is_drawer_open(self.settings_panel, self._settings_anim):
            self.toggle_settings_panel()
            return True
        if self._is_drawer_open(self.eq_panel, self._eq_anim):
            self.toggle_eq_panel()
            return True
        if self._is_drawer_open(self.files_panel, self._files_anim):
            self.toggle_files_panel()
            return True
        if self._is_drawer_open(self.card, self._card_anim):
            self._hide_card()
            return True
        if self.isFullScreen():
            self.exit_fullscreen()
            return True
        return False

    def focus_search(self):
        if not self.files_panel.isVisible() or self._files_anim.endValue() == 0:
            self.toggle_files_panel()
        self.search_box.setFocus()
        self.search_box.selectAll()

    def eventFilter(self, obj, e):
        et = e.type()
        if et == QEvent.MouseButtonPress and isinstance(obj, QWidget):
            if obj is self or self.isAncestorOf(obj):
                self._handle_click_outside_drawers(obj, e)
                if not isinstance(obj, QLineEdit):
                    fw = QApplication.focusWidget()
                    if isinstance(fw, QLineEdit):
                        self.setFocus(Qt.MouseFocusReason)
        elif et == QEvent.KeyPress and self.isVisible():
            fw = QApplication.focusWidget()
            if e.key() == Qt.Key_F11 and not e.isAutoRepeat():
                self.toggle_fullscreen()
                return True
            if e.key() == Qt.Key_Escape:
                if isinstance(fw, InlineLineEdit):
                    return False
                if self._handle_escape():
                    return True
            if not (e.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)):
                if isinstance(fw, QLineEdit):
                    return False
                k = e.key()
                if k == Qt.Key_Space:
                    self.toggle_play()
                    return True
                if k == Qt.Key_Left:
                    self.seek_relative(-5.0)
                    return True
                if k == Qt.Key_Right:
                    self.seek_relative(5.0)
                    return True
                if k == Qt.Key_Up:
                    self.adjust_volume(5)
                    return True
                if k == Qt.Key_Down:
                    self.adjust_volume(-5)
                    return True
        return super().eventFilter(obj, e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape and self._handle_escape():
            e.accept()
            return
        super().keyPressEvent(e)

    @staticmethod
    def _elide_dots(fm, text, max_w):
        if not text:
            return ""
        elided = fm.elidedText(text, Qt.ElideRight, max(40, int(max_w)))
        if "\u2026" in elided:
            base = elided.split("\u2026")[0]
            while base and fm.horizontalAdvance(base + "...") > max_w:
                base = base[:-1]
            return base + "..."
        return elided

    def _apply_stage_fonts_and_buttons(self, s, align_left=False):
        t_sz = max(12, int(round(24 * s)))
        a_sz = max(10, int(round(14 * s)))
        al_sz = max(9, int(round(12 * s)))
        m_sz = max(9, int(round(12 * s)))
        sg_sz = max(9, int(round(11 * s)))
        tm_sz = max(9, int(round(11 * s)))

        al = (Qt.AlignLeft | Qt.AlignVCenter) if align_left else Qt.AlignCenter
        for lbl in (self.title_lbl, self.artist_lbl, self.album_lbl, self.meta_lbl):
            lbl.setAlignment(al)

        pal = getattr(self, "theme_pal", None)
        acc_txt = pal.accent_text.name() if pal else ACCENT
        acc_ctrl = pal.accent.name() if pal else ACCENT
        muted_col = pal.muted_color.name() if pal else "#b8bdc4"
        subtle_col = pal.subtle_color.name() if pal else "#9ba5b0"
        is_dark = pal.effective_dark if pal else True
        is_neon = pal.is_neon if pal else False

        self.title_lbl.setStyleSheet(f"color: {acc_txt}; font-size: {t_sz}px; font-weight: 700; background: transparent;")
        self.artist_lbl.setStyleSheet(f"color: {muted_col}; font-size: {a_sz}px; background: transparent;")
        self.album_lbl.setStyleSheet(f"color: {acc_txt}; font-size: {al_sz}px; background: transparent;")
        self.meta_lbl.setStyleSheet(f"color: {subtle_col}; font-size: {m_sz}px; letter-spacing: 0.4px; background: transparent;")
        for lbl in (self.t_now, self.t_total):
            lbl.setStyleSheet(f"color: {muted_col}; font-size: {tm_sz}px; background: transparent;")

        is_amber = self._sig_amber
        if is_amber:
            if is_dark:
                self.sig_pill.setStyleSheet(
                    f"color: #f3c46b; font-size: {sg_sz}px; padding: 3px 10px; "
                    "background: rgba(243,196,107,18); border: 1px solid rgba(243,196,107,85); border-radius: 10px;"
                )
            else:
                self.sig_pill.setStyleSheet(
                    f"color: #8f5000; font-size: {sg_sz}px; padding: 3px 10px; "
                    "background: rgba(243,196,107,52); border: 1px solid rgba(180,110,0,125); border-radius: 10px;"
                )
        else:
            if is_dark:
                bd = acc_ctrl if is_neon else "rgba(255,255,255,34)"
                bg = "rgba(8,10,8,200)" if is_neon else "rgba(255,255,255,14)"
                self.sig_pill.setStyleSheet(
                    f"color: {acc_txt}; font-size: {sg_sz}px; padding: 3px 10px; "
                    f"background: {bg}; border: 1px solid {bd}; border-radius: 10px;"
                )
            else:
                self.sig_pill.setStyleSheet(
                    f"color: {acc_txt}; font-size: {sg_sz}px; padding: 3px 10px; "
                    "background: rgba(255,255,255,165); border: 1px solid rgba(20,22,26,38); border-radius: 10px;"
                )

        bs = max(24, int(round(38 * max(0.66, s))))
        bm = max(28, int(round(46 * max(0.66, s))))
        bl = max(34, int(round(58 * max(0.66, s))))
        self.shuf_btn.setFixedSize(bs, bs)
        self.prev_btn.setFixedSize(bm, bm)
        self.play_btn.setFixedSize(bl, bl)
        self.next_btn.setFixedSize(bm, bm)
        self.loop_btn.setFixedSize(bs, bs)
        return bs, bm, bl, t_sz, a_sz, al_sz, m_sz, sg_sz

    @staticmethod
    def _lbl_h(px):
        return max(16, int(round(px * 1.38 + 2)))

    def _layout_stage(self):
        if not hasattr(self, "center_wrap") or not hasattr(self, "cover"):
            return
        cw = self.center_wrap.width()
        ch = self.center_wrap.height()
        if cw < 40 or ch < 40:
            return

        vis_on = bool(self._vis_active_layout)
        if getattr(self, "_layout_test_vis", False):
            vis_reserve = min(int(ch * 0.38), min(195, max(88, int(self.height() * 0.22))))
        elif vis_on or self._vis_shift > 0:
            vis_reserve = min(int(ch * 0.38), max(0, int(self._vis_shift)))
        else:
            vis_reserve = 0
        free_w = max(120, cw)
        free_h = max(140, ch - vis_reserve)

        if getattr(self, "_syseq_ui_active", False) and hasattr(self, "syseq_stage"):
            card_w = min(600, max(360, free_w - 36))
            if self.syseq_stage.width() != card_w:
                self.syseq_stage.setFixedWidth(card_w)
                self.syseq_stage.adjustSize()
            card_h = max(self.syseq_stage.height(), self.syseq_stage.sizeHint().height())
            sx = max(8, (free_w - card_w) // 2)
            sy = max(12, (free_h - card_h) // 2)
            self.syseq_stage.setGeometry(sx, sy, card_w, card_h)
            if not self.syseq_stage.isVisible():
                self.syseq_stage.show()
            self._position_vol_pill()
            return

        # Hysteresis between Vertical and Split modes
        if free_w < 620:
            self._split_mode = False
        else:
            if not self._split_mode and free_h < 560:
                self._split_mode = True
            elif self._split_mode and free_h >= 560 + 48:
                self._split_mode = False

        has_album = bool(self._full_album)
        has_meta = bool(self._file_spec)
        has_sig = bool(self._sig_full_text)

        attempts = (
            (1.0, False), (0.88, False), (0.76, False), (0.64, False), (0.52, False),
            (0.76, True), (0.64, True), (0.52, True),
        )

        chosen = None
        for s, hide_extra in attempts:
            bs = max(24, int(round(38 * max(0.66, s))))
            bm = max(28, int(round(46 * max(0.66, s))))
            bl = max(34, int(round(58 * max(0.66, s))))
            btn_gap = max(5, int(round(10 * s)))
            tr_w = bs * 2 + bm * 2 + bl + btn_gap * 4
            tr_h = bl

            t_px = max(12, int(round(24 * s)))
            a_px = max(10, int(round(14 * s)))
            al_px = max(9, int(round(12 * s)))
            m_px = max(9, int(round(12 * s)))
            sg_px = max(9, int(round(11 * s)))

            show_album = has_album and not hide_extra
            show_meta = has_meta and not hide_extra
            show_sig = has_sig and not hide_extra

            th = self._lbl_h(t_px)
            ah = self._lbl_h(a_px)
            alh = self._lbl_h(al_px) if show_album else 0
            mh = self._lbl_h(m_px) if show_meta else 0
            sh = (max(20, int(round(22 * max(0.8, s)))) if show_sig else 0)
            vgap = max(2, int(round(5 * s)))
            tr_top_gap = max(4, int(round(10 * s)))
            seek_gap = max(5, int(round(12 * s)))
            seek_h = max(20, int(round(24 * max(0.8, s))))

            if self._split_mode:
                col_gap = max(18, int(round(28 * max(0.75, s))))
                upper_h = free_h - seek_h - seek_gap - 16
                if upper_h < 68:
                    continue

                right_items_h = th + vgap + ah
                if show_album:
                    right_items_h += vgap + alh
                if show_meta:
                    right_items_h += vgap + mh
                if show_sig:
                    right_items_h += vgap + sh
                right_items_h += tr_top_gap + tr_h

                min_art = 150 if s == 1.0 else max(72, int(round(150 * s)))
                max_art = 320 if s == 1.0 else max(96, int(round(320 * s)))
                avail_art_w = free_w - col_gap - max(tr_w, 220) - 24
                if avail_art_w < min_art:
                    continue
                art_sz = min(max_art, avail_art_w, int(upper_h * 0.96))
                if art_sz < min_art or right_items_h > upper_h:
                    continue

                right_w = max(tr_w, min(int(440 * max(0.8, s)), free_w - art_sz - col_gap - 24))
                block_w = art_sz + col_gap + right_w
                if block_w > free_w - 16:
                    continue

                chosen = {
                    "mode": "split", "s": s, "hide_extra": hide_extra, "art_sz": art_sz,
                    "right_w": right_w, "block_w": block_w, "col_gap": col_gap,
                    "right_h": right_items_h, "vgap": vgap, "tr_top_gap": tr_top_gap,
                    "btn_gap": btn_gap, "seek_gap": seek_gap, "seek_h": seek_h,
                    "th": th, "ah": ah, "alh": alh, "mh": mh, "sh": sh,
                    "bs": bs, "bm": bm, "bl": bl, "tr_w": tr_w, "tr_h": tr_h,
                    "show_album": show_album, "show_meta": show_meta, "show_sig": show_sig,
                }
                break
            else:
                text_h = th + vgap + ah
                if show_album:
                    text_h += vgap + alh
                if show_meta:
                    text_h += vgap + mh
                if show_sig:
                    text_h += vgap + sh
                fixed_other_h = 12 + vgap + text_h + tr_top_gap + tr_h + seek_gap + seek_h

                max_art_h = free_h - fixed_other_h - 10
                target_art = 244 if s == 1.0 else max(48, int(round(220 * s)))
                art_sz = min(target_art, max(48, min(free_w - 32, max_art_h)))
                total_h = art_sz + vgap + text_h + tr_top_gap + tr_h + seek_gap + seek_h
                min_allowed_art = 150 if (s == 1.0 and free_h >= 560) else max(48, int(round(88 * s)))
                if total_h <= free_h - 6 and art_sz >= min_allowed_art and tr_w <= free_w - 16:
                    chosen = {
                        "mode": "vertical", "s": s, "hide_extra": hide_extra, "art_sz": art_sz,
                        "text_h": text_h, "total_h": total_h, "vgap": vgap, "tr_top_gap": tr_top_gap,
                        "btn_gap": btn_gap, "seek_gap": seek_gap, "seek_h": seek_h,
                        "th": th, "ah": ah, "alh": alh, "mh": mh, "sh": sh,
                        "bs": bs, "bm": bm, "bl": bl, "tr_w": tr_w, "tr_h": tr_h,
                        "show_album": show_album, "show_meta": show_meta, "show_sig": show_sig,
                    }
                    break

        if chosen is None:
            # Emergency tight clamp (never overlap)
            bs, bm, bl = 24, 28, 34
            btn_gap = 5
            tr_w = bs * 2 + bm * 2 + bl + btn_gap * 4
            th, ah = 18, 15
            seek_h, vgap, tr_top_gap, seek_gap = 20, 2, 4, 4
            fixed_h = vgap + th + vgap + ah + tr_top_gap + bl + seek_gap + seek_h
            art_sz = max(48, min(free_w - 24, free_h - fixed_h - 6))
            chosen = {
                "mode": "vertical", "s": 0.52, "hide_extra": True, "art_sz": art_sz,
                "text_h": th + vgap + ah, "total_h": art_sz + fixed_h,
                "vgap": vgap, "tr_top_gap": tr_top_gap, "btn_gap": btn_gap,
                "seek_gap": seek_gap, "seek_h": seek_h, "th": th, "ah": ah,
                "alh": 0, "mh": 0, "sh": 0, "bs": bs, "bm": bm, "bl": bl,
                "tr_w": tr_w, "tr_h": bl, "show_album": False, "show_meta": False, "show_sig": False,
            }
            self._split_mode = False

        self._stage_scale = chosen["s"]
        self._stage_hide_extra = chosen["hide_extra"]
        self._apply_stage_fonts_and_buttons(chosen["s"], align_left=(chosen["mode"] == "split"))

        self.cover.set_art_size(chosen["art_sz"])
        self.album_lbl.setVisible(chosen["show_album"])
        self.meta_lbl.setVisible(chosen["show_meta"])
        self.sig_pill.setVisible(chosen["show_sig"])

        tw_w = max(34, QFontMetrics(self.t_now.font()).horizontalAdvance("00:00") + 6)
        tt_w = max(34, QFontMetrics(self.t_total.font()).horizontalAdvance("00:00") + 6)

        if chosen["mode"] == "split":
            upper_h = max(chosen["art_sz"], chosen["right_h"])
            block_h = upper_h + chosen["seek_gap"] + chosen["seek_h"]
            top_y = max(6, (free_h - block_h) // 2)
            art_x = max(8, (free_w - chosen["block_w"]) // 2)
            upper_cy = top_y + upper_h // 2
            art_y = upper_cy - chosen["art_sz"] // 2
            self.cover.setGeometry(art_x, art_y, chosen["art_sz"], chosen["art_sz"])

            rx = art_x + chosen["art_sz"] + chosen["col_gap"]
            rw = chosen["right_w"]
            ry = upper_cy - chosen["right_h"] // 2

            self.title_lbl.setGeometry(rx, ry, rw, chosen["th"])
            ry += chosen["th"] + chosen["vgap"]
            self.artist_lbl.setGeometry(rx, ry, rw, chosen["ah"])
            ry += chosen["ah"]
            if chosen["show_album"]:
                ry += chosen["vgap"]
                self.album_lbl.setGeometry(rx, ry, rw, chosen["alh"])
                ry += chosen["alh"]
            if chosen["show_meta"]:
                ry += chosen["vgap"]
                self.meta_lbl.setGeometry(rx, ry, rw, chosen["mh"])
                ry += chosen["mh"]
            if chosen["show_sig"]:
                ry += chosen["vgap"]
                fm_s = QFontMetrics(self.sig_pill.font())
                sig_txt = self._elide_dots(fm_s, self._sig_full_text, rw - 24)
                self.sig_pill.setText(sig_txt)
                pill_w = min(rw, fm_s.horizontalAdvance(sig_txt) + 24)
                self.sig_pill.setGeometry(rx, ry, pill_w, chosen["sh"])
                ry += chosen["sh"]

            ry += chosen["tr_top_gap"]
            bx = rx
            for btn, sz in (
                (self.shuf_btn, chosen["bs"]),
                (self.prev_btn, chosen["bm"]),
                (self.play_btn, chosen["bl"]),
                (self.next_btn, chosen["bm"]),
                (self.loop_btn, chosen["bs"]),
            ):
                by = ry + (chosen["tr_h"] - sz) // 2
                btn.setGeometry(bx, by, sz, sz)
                bx += sz + chosen["btn_gap"]

            last_btn_right = bx - chosen["btn_gap"]
            seek_left = art_x
            seek_right = min(free_w - 8, max(seek_left + 140, last_btn_right))
            seek_y = top_y + upper_h + chosen["seek_gap"]
            self.t_now.setGeometry(seek_left, seek_y, tw_w, chosen["seek_h"])
            self.t_total.setGeometry(seek_right - tt_w, seek_y, tt_w, chosen["seek_h"])
            sl_x = seek_left + tw_w + 8
            sl_w = max(40, (seek_right - tt_w - 8) - sl_x)
            self.seek.setGeometry(sl_x, seek_y, sl_w, chosen["seek_h"])
        else:
            y = max(4, (free_h - chosen["total_h"]) // 2)
            cx = free_w // 2
            art_sz = chosen["art_sz"]
            self.cover.setGeometry(cx - art_sz // 2, y, art_sz, art_sz)
            y += art_sz + chosen["vgap"]

            lbl_w = max(120, free_w - 24)
            lbl_x = cx - lbl_w // 2
            self.title_lbl.setGeometry(lbl_x, y, lbl_w, chosen["th"])
            y += chosen["th"] + chosen["vgap"]
            self.artist_lbl.setGeometry(lbl_x, y, lbl_w, chosen["ah"])
            y += chosen["ah"]
            if chosen["show_album"]:
                y += chosen["vgap"]
                self.album_lbl.setGeometry(lbl_x, y, lbl_w, chosen["alh"])
                y += chosen["alh"]
            if chosen["show_meta"]:
                y += chosen["vgap"]
                self.meta_lbl.setGeometry(lbl_x, y, lbl_w, chosen["mh"])
                y += chosen["mh"]
            if chosen["show_sig"]:
                y += chosen["vgap"]
                fm_s = QFontMetrics(self.sig_pill.font())
                sig_txt = self._elide_dots(fm_s, self._sig_full_text, lbl_w - 26)
                self.sig_pill.setText(sig_txt)
                pill_w = min(lbl_w, fm_s.horizontalAdvance(sig_txt) + 24)
                self.sig_pill.setGeometry(cx - pill_w // 2, y, pill_w, chosen["sh"])
                y += chosen["sh"]

            y += chosen["tr_top_gap"]
            bx = cx - chosen["tr_w"] // 2
            for btn, sz in (
                (self.shuf_btn, chosen["bs"]),
                (self.prev_btn, chosen["bm"]),
                (self.play_btn, chosen["bl"]),
                (self.next_btn, chosen["bm"]),
                (self.loop_btn, chosen["bs"]),
            ):
                by = y + (chosen["tr_h"] - sz) // 2
                btn.setGeometry(bx, by, sz, sz)
                bx += sz + chosen["btn_gap"]

            y += chosen["tr_h"] + chosen["seek_gap"]
            seek_span = min(free_w - 24, max(200, int(round(560 * max(0.75, chosen["s"]))) + tw_w + tt_w + 16))
            sx0 = cx - seek_span // 2
            self.t_now.setGeometry(sx0, y, tw_w, chosen["seek_h"])
            self.t_total.setGeometry(sx0 + seek_span - tt_w, y, tt_w, chosen["seek_h"])
            sl_x = sx0 + tw_w + 8
            sl_w = max(40, (sx0 + seek_span - tt_w - 8) - sl_x)
            self.seek.setGeometry(sl_x, y, sl_w, chosen["seek_h"])

        self._update_track_labels()
        self._position_vol_pill()
        self.center_wrap.update()

    def _update_track_labels(self):
        for lbl, text in ((self.title_lbl, self._full_title),
                          (self.artist_lbl, self._full_artist),
                          (self.album_lbl, self._full_album),
                          (self.meta_lbl, self._file_spec)):
            if not lbl.isVisible():
                continue
            fm = QFontMetrics(lbl.font())
            w = max(80, lbl.width() - 6)
            lbl.setText(self._elide_dots(fm, text, w))
        if self._sig_full_text and self.sig_pill.isVisible():
            max_sig_w = max(100, (self.center_wrap.width() if hasattr(self, "center_wrap") else self.width()) - 28)
            fm_sig = QFontMetrics(self.sig_pill.font())
            txt = self._elide_dots(fm_sig, self._sig_full_text, min(max_sig_w - 22, self.sig_pill.width()))
            self.sig_pill.setText(txt)

    def _refresh_bg_cache(self):
        sz = self.size()
        self._bg_scaled = self.bg.scaled(sz, Qt.IgnoreAspectRatio, Qt.SmoothTransformation) if self.bg else None
        self._prev_bg_scaled = self._prev_bg.scaled(sz, Qt.IgnoreAspectRatio, Qt.SmoothTransformation) if self._prev_bg else None

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._refresh_bg_cache()
        self._layout_stage()
        if self.settings_panel.isVisible():
            pos = self.settings_btn.mapTo(self, QPoint(0, self.settings_btn.height() + 8))
            self.settings_panel.move(pos)
        if hasattr(self, "diag_overlay") and self.diag_overlay.isVisible():
            self.diag_overlay.setGeometry(self.rect())
        if hasattr(self, "tag_editor") and self.tag_editor.isVisible():
            self.tag_editor.setGeometry(self.rect())

    # ----------------------------------------------------- background & visualizer
    def paintEvent(self, _e):
        p = QPainter(self)
        vis_on = self._is_visualizer_active()
        if vis_on and not getattr(self, "_syseq_ui_active", False):
            p.fillRect(self.rect(), QColor(3, 4, 6))
            self._paint_visualizer(p)
            p.end()
            return
        if vis_on and getattr(self, "_syseq_ui_active", False):
            p.fillRect(self.rect(), QColor(3, 4, 6))
            self._paint_visualizer(p)
            p.end()
            return

        sp = self.theme_pal.spec
        p.fillRect(self.rect(), QColor(*sp["canvas"]))
        if sp["blur_bg"] and not getattr(self, "_syseq_ui_active", False):
            if sp["crossfade"] and self._prev_bg_scaled is not None and self._bg_blend < 1.0:
                p.setOpacity(1.0 - self._bg_blend)
                p.drawPixmap(0, 0, self._prev_bg_scaled)
            if self._bg_scaled is not None:
                p.setOpacity(self._bg_blend if sp["crossfade"] else 1.0)
                p.drawPixmap(0, 0, self._bg_scaled)
        p.end()

    def _paint_visualizer(self, p):
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        acc_col = QColor(self.theme_pal.accent)
        is_neon = self.theme_pal.is_neon
        base_col = QColor(acc_col) if is_neon else (QColor(*self.cover_color) if self.cover_color else QColor(acc_col))
        bass = float(np.mean(self._vis_bands[:6])) if len(self._vis_bands) >= 6 else 0.0

        rg = QRadialGradient(QPointF(w * 0.5, h * 0.92), w * (0.45 + 0.12 * bass))
        c0 = QColor(base_col); c0.setAlpha(int(45 + 95 * bass))
        rg.setColorAt(0.0, c0)
        c1 = QColor(base_col); c1.setAlpha(0)
        rg.setColorAt(1.0, c1)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(rg))
        p.drawRect(self.rect())

        n = self.VIS_BANDS
        margin = w * 0.05
        usable_w = w - 2.0 * margin
        step = usable_w / max(1, n)
        bar_w = max(3.0, step * 0.52)
        if getattr(self, "_syseq_ui_active", False) and hasattr(self, "syseq_stage") and self.syseq_stage.isVisible():
            seek_bottom = float(self.syseq_stage.mapTo(self, QPoint(0, self.syseq_stage.height())).y()) + 14.0
        else:
            seek_bottom = float(self.seek.mapTo(self, QPoint(0, self.seek.height())).y()) + 12.0
        eq_top = float(self.eq_panel.y()) if self.eq_panel.isVisible() else h
        bottom_bound = min(h * 0.94, eq_top - 14.0)
        base_y = max(seek_bottom + 24.0, bottom_bound)
        avail_h = max(20.0, base_y - (seek_bottom + 8.0))
        max_h = min(h * 0.22, avail_h)

        wave_path = QPainterPath()
        pts = []
        for i in range(n):
            val = float(self._vis_bands[i])
            bh = max(3.0, val * max_h)
            x = margin + i * step + (step - bar_w) * 0.5
            pts.append(QPointF(x + bar_w * 0.5, base_y - bh))

        if pts:
            wave_path.moveTo(margin, base_y)
            wave_path.lineTo(pts[0])
            for i in range(len(pts) - 1):
                mid = QPointF((pts[i].x() + pts[i + 1].x()) * 0.5, (pts[i].y() + pts[i + 1].y()) * 0.5)
                wave_path.quadTo(pts[i], mid)
            wave_path.lineTo(pts[-1])
            wave_path.lineTo(w - margin, base_y)
            wave_path.closeSubpath()

            wg = QLinearGradient(0, base_y - max_h, 0, base_y)
            wc0 = QColor(acc_col); wc0.setAlpha(52)
            wc1 = QColor(base_col); wc1.setAlpha(6)
            wg.setColorAt(0.0, wc0)
            wg.setColorAt(1.0, wc1)
            p.setBrush(QBrush(wg))
            p.setPen(QPen(QColor(acc_col.red(), acc_col.green(), acc_col.blue(), 110), 1.5))
            p.drawPath(wave_path)

        bar_grad = QLinearGradient(0, base_y - max_h, 0, base_y)
        bc_top = QColor(acc_col); bc_top.setAlpha(210)
        bc_bot = QColor(base_col); bc_bot.setAlpha(90)
        bar_grad.setColorAt(0.0, bc_top)
        bar_grad.setColorAt(1.0, bc_bot)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(bar_grad))

        for i in range(n):
            val = float(self._vis_bands[i])
            pk = float(self._vis_peaks[i])
            bh = max(3.0, val * max_h)
            x = margin + i * step + (step - bar_w) * 0.5
            r = QRectF(x, base_y - bh, bar_w, bh)
            if is_neon:
                for pad, al in ((4.0, 28), (2.0, 75)):
                    p.setPen(QPen(QColor(acc_col.red(), acc_col.green(), acc_col.blue(), al), pad))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(r, bar_w * 0.45, bar_w * 0.45)
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(bar_grad))
            p.drawRoundedRect(r, bar_w * 0.45, bar_w * 0.45)

            ref_h = bh * 0.25
            p.save()
            p.setOpacity(0.22)
            p.drawRoundedRect(QRectF(x, base_y + 3.0, bar_w, ref_h), bar_w * 0.45, bar_w * 0.45)
            p.restore()

            py = base_y - max(3.0, pk * max_h) - 4.0
            p.save()
            p.setBrush(QColor(255, 255, 255, 165))
            p.drawRoundedRect(QRectF(x, py, bar_w, 2.2), 1.1, 1.1)
            p.restore()

    # ------------------------------------------------------------ EQ & FX
    def apply_fx_from_cfg(self):
        bass = float(self.cfg.get("bass", 0.0))
        treble = float(self.cfg.get("treble", 0.0))
        stereo = float(self.cfg.get("stereo", 100.0))
        bal = float(self.cfg.get("balance", 0.0))
        tempo = float(self.cfg.get("tempo", 1.0))
        lim_on = bool(self.cfg.get("limiter_on", True))
        lim_db = float(self.cfg.get("limiter_db", -1.0))

        self.dial_bass.set_value(bass, emit=False)
        self.dial_treble.set_value(treble, emit=False)
        self.dial_stereo.set_value(stereo, emit=False)
        self.dial_balance.set_value(bal, emit=False)
        self.dial_tempo.set_value(tempo, emit=False)
        self.lim_cb.blockSignals(True)
        self.lim_cb.setChecked(lim_on)
        self.lim_cb.blockSignals(False)
        self.dial_limiter.set_value(lim_db, emit=False)

        self.player.set_bass(bass)
        self.player.set_treble(treble)
        self.player.set_stereo(stereo)
        self.player.set_balance(bal)
        self.player.set_tempo(tempo)
        self.player.set_limiter(lim_on, lim_db)

    def on_bass_dial(self, v):
        self.cfg["bass"] = v
        self.player.set_bass(v)
        self.schedule_save()

    def on_treble_dial(self, v):
        self.cfg["treble"] = v
        self.player.set_treble(v)
        self.schedule_save()

    def on_stereo_dial(self, v):
        self.cfg["stereo"] = v
        self.player.set_stereo(v)
        self.schedule_save()

    def on_balance_dial(self, v):
        self.cfg["balance"] = v
        self.player.set_balance(v)
        self.schedule_save()

    def on_tempo_dial(self, v):
        self.cfg["tempo"] = v
        self.player.set_tempo(v)
        self.schedule_save()

    def on_limiter_toggle(self, on):
        self.cfg["limiter_on"] = bool(on)
        self.player.set_limiter(on, self.cfg.get("limiter_db", -1.0))
        self.schedule_save()

    def on_limiter_dial(self, db):
        self.cfg["limiter_db"] = db
        self.player.set_limiter(self.cfg.get("limiter_on", True), db)
        self.schedule_save()

    def make_slider(self, name, cb, value, tip=""):
        col = QVBoxLayout()
        col.setSpacing(2)
        s = QSlider(Qt.Vertical)
        s.setFocusPolicy(Qt.NoFocus)
        s.setRange(-120, 120)
        s.setValue(int(round(value * 10)))
        s.setMinimumHeight(140)
        if tip:
            s.setToolTip(tip)

        def commit_typed(raw):
            try:
                db = max(-12.0, min(12.0, round(float(raw.strip().replace(",", ".")), 1)))
            except ValueError:
                return
            s.setValue(int(round(db * 10)))

        vc = InlineValueControl(
            f"{value:+.1f}",
            lambda: f"{round(s.value() / 10.0, 1):g}",
            commit_typed,
            tip="Click to type exact dB (-12 to +12)",
            min_w=46,
        )

        def changed(v):
            db = round(v / 10.0, 1)
            vc.setText(f"{db:+.1f}")
            cb(db)

        s.valueChanged.connect(changed)
        lab = QLabel(name)
        lab.setAlignment(Qt.AlignCenter)
        mcol = self.theme_pal.spec["text_muted"] if hasattr(self, "theme_pal") else "#aeb4bb"
        lab.setStyleSheet(f"font-size: 10px; color: {mcol}; background: transparent;")
        self.slider_labels.append(lab)
        col.addWidget(vc, 0, Qt.AlignHCenter)
        col.addWidget(s, 1, Qt.AlignHCenter)
        col.addWidget(lab, 0, Qt.AlignHCenter)
        self.eq_row.addLayout(col, 1)
        return s, vc

    def clear_row(self):
        self.slider_labels = []
        while self.eq_row.count():
            item = self.eq_row.takeAt(0)
            lay = item.layout()
            if lay:
                while lay.count():
                    sub = lay.takeAt(0)
                    w = sub.widget()
                    if w:
                        w.deleteLater()
                lay.deleteLater()

    def rebuild_sliders(self):
        self.clear_row()
        adv = self.cfg["mode"] == "adv"
        freqs = BANDS_ADV if adv else BANDS_NORMAL
        gains = self.cfg["adv"] if adv else self.cfg["normal"]
        self.sliders = []
        self.pre_s, _ = self.make_slider("Pre", self.on_pre, self.cfg["pre"], "Preamp gain (dB)")
        for i, f in enumerate(freqs):
            name = f"{f / 1000:g}k" if f >= 1000 else str(f)
            s, _ = self.make_slider(name, lambda v, i=i: self.on_band(i, v), gains[i], f"{f} Hz")
            self.sliders.append(s)

    def apply_mode(self, mode):
        self.cfg["mode"] = mode
        adv = mode == "adv"
        self.mode_cb.blockSignals(True)
        self.mode_cb.setChecked(adv)
        self.mode_cb.blockSignals(False)
        freqs = BANDS_ADV if adv else BANDS_NORMAL
        gains = self.cfg["adv"] if adv else self.cfg["normal"]
        self.player.set_bands(freqs, Q_ADV if adv else Q_NORMAL, gains)
        self.player.set_preamp(self.cfg["pre"])
        self.rebuild_sliders()
        self._sync_preset_selection()

    def on_mode_switch(self, checked):
        target = "adv" if checked else "normal"
        if target == "adv" and self._eq_dirty_normal:
            self.cfg["adv"] = resample_eq(self.cfg["normal"], BANDS_NORMAL, BANDS_ADV)
            self._eq_dirty_normal = False
        elif target == "normal" and self._eq_dirty_adv:
            self.cfg["normal"] = resample_eq(self.cfg["adv"], BANDS_ADV, BANDS_NORMAL)
            self._eq_dirty_adv = False
        self.apply_mode(target)
        self.schedule_save()

    def on_pre(self, v):
        self.cfg["pre"] = v
        self.player.set_preamp(v)
        self._sync_preset_selection()
        self.schedule_save()

    def on_band(self, i, v):
        if self.cfg["mode"] == "adv":
            self.cfg["adv"][i] = v
            self._eq_dirty_adv = True
        else:
            self.cfg["normal"][i] = v
            self._eq_dirty_normal = True
        self.player.set_band(i, v)
        self._sync_preset_selection()
        self.schedule_save()

    def reset_eq(self):
        self.cfg["pre"] = 0.0
        self.cfg["normal"] = [0.0] * 10
        self.cfg["adv"] = [0.0] * 31
        self.cfg["bass"] = 0.0
        self.cfg["treble"] = 0.0
        self.cfg["stereo"] = 100.0
        self.cfg["balance"] = 0.0
        self.cfg["tempo"] = 1.0
        self.cfg["limiter_on"] = True
        self.cfg["limiter_db"] = -1.0
        self._eq_dirty_normal = False
        self._eq_dirty_adv = False
        self.preset_box.setCurrentIndex(0)
        self.apply_mode(self.cfg["mode"])
        self.apply_fx_from_cfg()
        self.schedule_save()

    # --------------------------------------------------------------- presets / AutoEQ / Settings
    def all_presets(self):
        p = dict(DEFAULT_PRESETS)
        p.update(self.cfg.get("presets", {}))
        return p

    def _find_matching_preset(self):
        adv = (self.cfg.get("mode") == "adv")
        cur_pre = float(self.cfg.get("pre", 0.0))
        cur_gains = self.cfg.get("adv" if adv else "normal", [])
        n_expected = len(BANDS_ADV if adv else BANDS_NORMAL)
        if len(cur_gains) != n_expected:
            return ""
        tol = 0.15
        for name, p in self.all_presets().items():
            if not isinstance(p, dict):
                continue
            p_pre = float(p.get("pre", 0.0))
            if abs(cur_pre - p_pre) > tol:
                continue
            if adv:
                if "adv" in p and len(p["adv"]) == len(BANDS_ADV):
                    cand = p["adv"]
                elif "n" in p and len(p["n"]) == len(BANDS_NORMAL):
                    cand = resample_eq(p["n"], BANDS_NORMAL, BANDS_ADV)
                else:
                    continue
            else:
                if "n" in p and len(p["n"]) == len(BANDS_NORMAL):
                    cand = p["n"]
                elif "adv" in p and len(p["adv"]) == len(BANDS_ADV):
                    cand = resample_eq(p["adv"], BANDS_ADV, BANDS_NORMAL)
                else:
                    continue
            if all(abs(float(a) - float(b)) <= tol for a, b in zip(cur_gains, cand)):
                return name
        return ""

    def _sync_preset_selection(self):
        if not hasattr(self, "preset_box"):
            return
        match = self._find_matching_preset()
        self.preset_box.blockSignals(True)
        if match:
            idx = self.preset_box.findText(match)
            self.preset_box.setCurrentIndex(idx if idx >= 0 else 0)
        else:
            self.preset_box.setCurrentIndex(0)
        self.preset_box.blockSignals(False)

    def fill_presets(self):
        self.preset_box.blockSignals(True)
        self.preset_box.clear()
        self.preset_box.addItem("Presets")
        self.preset_box.addItems(list(self.all_presets().keys()))
        self.preset_box.blockSignals(False)
        self._sync_preset_selection()

    def start_save_preset(self):
        self.save_preset_stack.setCurrentIndex(1)
        self.save_preset_edit.reset_state("")

    def _commit_save_preset(self, raw):
        self.save_preset_stack.setCurrentIndex(0)
        name = raw.strip()
        if not name:
            return
        adv = self.cfg["mode"] == "adv"
        self.cfg.setdefault("presets", {})[name] = {
            "pre": self.cfg["pre"],
            "adv" if adv else "n": list(self.cfg["adv"] if adv else self.cfg["normal"]),
        }
        self.flush_save()
        self.fill_presets()
        self.preset_box.setCurrentText(name)

    def _cancel_save_preset(self):
        self.save_preset_stack.setCurrentIndex(0)

    def _show_eq_notice(self, msg, warn=False):
        col = "#f3c46b" if warn else "#7ce7ed"
        self.eq_notice_lbl.setStyleSheet(f"color: {col}; font-size: 11px; background: transparent; padding: 0 2px;")
        self.eq_notice_lbl.setText(msg)
        self.eq_notice_lbl.show()
        self._eq_notice_timer.start()

    def import_autoeq_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import AutoEQ (GraphicEQ or Parametric)", "", "AutoEQ Text (*.txt);;All files (*.*)"
        )
        if path:
            self.import_autoeq_file(path)

    def import_autoeq_file(self, path):
        try:
            res = parse_autoeq_file(path)
        except ValueError as err:
            self._show_eq_notice(str(err), warn=True)
            return False
        except Exception as err:
            self._show_eq_notice(f"Failed to import AutoEQ file: {err}", warn=True)
            return False

        self.cfg["adv"] = list(res["bands"])
        self.cfg["pre"] = float(res["preamp"])
        self.cfg["normal"] = resample_eq(self.cfg["adv"], BANDS_ADV, BANDS_NORMAL)
        self._eq_dirty_normal = False
        self._eq_dirty_adv = False
        self.apply_mode("adv")
        self.schedule_save()

        stem = os.path.splitext(os.path.basename(path))[0]
        err_db = float(res.get("max_error_db", 0.0))
        high_err = err_db > 1.5
        clamp_note = " Clamped to \u00b112 dB." if res["clamped"] else ""
        err_note = f" Max fit error: {err_db:.2f} dB" + (" (high error >1.5 dB!)." if high_err else ".")
        self._show_eq_notice(
            f"Imported '{stem}' (Pro 31-band, Preamp {res['preamp']:+.1f} dB).{err_note}{clamp_note} "
            f"Enter to save preset, Esc to skip.",
            warn=(res["clamped"] or high_err),
        )
        self.save_preset_stack.setCurrentIndex(1)
        self.save_preset_edit.reset_state(stem)
        return True

    def on_replaygain_changed(self, _i=None):
        mode = self.rg_box.currentText().strip().lower()
        if mode not in ("off", "track", "album"):
            mode = "off"
        self.cfg["replaygain"] = mode
        self.schedule_save()
        cur_path = self.player.current_path()
        if cur_path:
            self.player.set_replaygain(compute_replaygain_db(cur_path, mode))
            self._refresh_signal_path()

    def _show_audio_alert(self, msg, warn=True, ms=6000):
        col = "#f3c46b" if warn else "#7ce7ed"
        bg = "rgba(243,196,107,22)" if warn else "rgba(29,185,195,24)"
        bd = "rgba(243,196,107,100)" if warn else "rgba(29,185,195,100)"
        self.audio_alert_lbl.setStyleSheet(
            f"color: {col}; font-size: 12px; padding: 6px 14px; background: {bg}; "
            f"border: 1px solid {bd}; border-radius: 10px;"
        )
        self.audio_alert_lbl.setText(msg)
        self.audio_alert_lbl.show()
        self._alert_timer.setInterval(ms)
        self._alert_timer.start()

    def open_diagnostics_panel(self):
        if self._is_drawer_open(self.settings_panel, self._settings_anim):
            self.toggle_settings_panel()
        if hasattr(self, "diag_overlay"):
            self.diag_overlay.open_scan()

    def _setup_system_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = None
            return
        self._tray = QSystemTrayIcon(self.windowIcon(), self)
        self._tray.setToolTip("EQ Player")
        menu = QMenu()
        act_open = QAction("EQ Player", menu)
        f_b = act_open.font(); f_b.setBold(True); act_open.setFont(f_b)
        act_open.triggered.connect(self._restore_from_tray)
        act_pp = QAction("Play / Pause", menu)
        act_pp.triggered.connect(self.toggle_play)
        act_next = QAction("Next", menu)
        act_next.triggered.connect(self.next_track)
        act_prev = QAction("Previous", menu)
        act_prev.triggered.connect(self.prev_track)
        self._tray_mute_act = QAction("Unmute" if self.cfg.get("is_muted") else "Mute", menu)
        self._tray_mute_act.triggered.connect(self.toggle_mute)
        act_quit = QAction("Quit", menu)
        act_quit.triggered.connect(self._quit_completely)
        menu.addAction(act_open)
        menu.addSeparator()
        menu.addAction(act_pp)
        menu.addAction(act_next)
        menu.addAction(act_prev)
        menu.addAction(self._tray_mute_act)
        menu.addSeparator()
        menu.addAction(act_quit)
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(lambda reason: self._restore_from_tray() if reason == QSystemTrayIcon.Trigger else None)
        self._tray.show()

    def _restore_from_tray(self):
        self._in_tray = False
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def toggle_mute(self):
        m = not bool(self.cfg.get("is_muted", False))
        self.cfg["is_muted"] = m
        self.player.set_muted(m)
        if hasattr(self, "_tray_mute_act") and self._tray_mute_act is not None:
            self._tray_mute_act.setText("Unmute" if m else "Mute")
        if hasattr(self, "syseq_stage"):
            self.syseq_stage.set_muted(m)
        self.schedule_save()

    def _quit_completely(self):
        self._force_quit = True
        if getattr(self, "_tray", None) is not None:
            self._tray.hide()
        self.close()

    def on_dvc_toggle(self, on):
        self.cfg["dvc_enabled"] = bool(on)
        self.player.set_dvc(bool(on))
        self.schedule_save()
        self._refresh_signal_path()

    def on_auto_preamp_toggle(self, on):
        self.cfg["auto_preamp"] = bool(on)
        self.player.set_auto_preamp(bool(on))
        self.schedule_save()

    def on_warmth_dial(self, val):
        self.cfg["warmth"] = float(val)
        self.player.set_warmth(float(val))
        self.schedule_save()
        self._refresh_signal_path()

    def _open_eq_drawer_if_closed(self):
        if hasattr(self, "eq_panel") and not self._is_drawer_open(self.eq_panel, self._eq_anim):
            self.toggle_eq_panel()

    def _on_syseq_bypass_toggled(self, bypassed):
        self._eq_bypass = bool(bypassed)
        self.player.set_eq_bypass(self._eq_bypass)

    def _exit_syseq_mode(self):
        if hasattr(self, "syseq_cb"):
            self.syseq_cb.setChecked(False)
        else:
            self.on_system_eq_toggle(False)

    def _apply_syseq_ui(self, active, auto_open_eq=False):
        active = bool(active)
        changed = (active != bool(getattr(self, "_syseq_ui_active", False)))
        self._syseq_ui_active = active
        if not changed:
            if active and auto_open_eq:
                self._open_eq_drawer_if_closed()
            return
        if active:
            if hasattr(self, "files_panel") and self._is_drawer_open(self.files_panel, self._files_anim):
                self.toggle_files_panel()
            self._hide_card()
            if hasattr(self, "files_btn"):
                self.files_btn.hide()
            if hasattr(self, "lyr_btn"):
                self.lyr_btn.hide()
            for w in (
                self.cover, self.title_lbl, self.artist_lbl, self.album_lbl,
                self.meta_lbl, self.sig_pill, self.shuf_btn, self.prev_btn,
                self.play_btn, self.next_btn, self.loop_btn,
                self.t_now, self.seek, self.t_total,
            ):
                w.hide()
            if hasattr(self, "syseq_stage"):
                self.syseq_stage.set_muted(bool(self.cfg.get("is_muted", False)))
                self.syseq_stage.set_bypassed(bool(self._eq_bypass))
                self.syseq_stage.show()
            if auto_open_eq:
                self._open_eq_drawer_if_closed()
        else:
            if self._eq_bypass:
                self._eq_bypass = False
                self.player.set_eq_bypass(False)
            if hasattr(self, "syseq_stage"):
                self.syseq_stage.set_bypassed(False)
                self.syseq_stage.hide()
            if hasattr(self, "files_btn"):
                self.files_btn.show()
            for w in (
                self.cover, self.title_lbl, self.artist_lbl, self.album_lbl,
                self.meta_lbl, self.shuf_btn, self.prev_btn,
                self.play_btn, self.next_btn, self.loop_btn,
                self.t_now, self.seek, self.t_total,
            ):
                w.show()
            if hasattr(self, "play_btn"):
                self.play_btn.set_kind("play")
            if self._sig_full_text:
                self.sig_pill.show()
            if self.lyrics and hasattr(self, "lyr_btn"):
                self.lyr_btn.show()
        self._layout_stage()
        self.update()

    def on_system_eq_toggle(self, on):
        want = bool(on)
        if want:
            vb = detect_vb_cable()
            if not vb["installed"]:
                self.syseq_cb.blockSignals(True)
                self.syseq_cb.setChecked(False)
                self.syseq_cb.blockSignals(False)
                self.cfg["system_eq_mode"] = False
                box = QMessageBox(self)
                box.setWindowTitle("VB-Cable Required for System-Wide EQ")
                box.setText("System-Wide EQ Mode uses the free, Microsoft-signed VB-Cable virtual audio driver.\n\nInstall VB-Cable, set 'CABLE Input' as your Windows default output, then toggle System-Wide EQ Mode ON.")
                open_btn = box.addButton("Download VB-Cable", QMessageBox.AcceptRole)
                box.addButton("Cancel", QMessageBox.RejectRole)
                box.exec()
                if box.clickedButton() == open_btn:
                    QDesktopServices.openUrl(QUrl("https://vb-audio.com/Cable/"))
                return
            if "cable input" in str(self.cfg.get("device", "")).lower():
                self.syseq_cb.blockSignals(True)
                self.syseq_cb.setChecked(False)
                self.syseq_cb.blockSignals(False)
                self._show_audio_alert("Select your real Headphones / DAC as Output Device first (cannot route back to CABLE Input).", warn=True, ms=7500)
                return
        self.cfg["system_eq_mode"] = want
        self.schedule_save()
        if hasattr(self, "dial_tempo"):
            self.dial_tempo.setEnabled(not want)
        if hasattr(self, "rg_box"):
            self.rg_box.setEnabled(not want)
        if want:
            self.discord_rpc.clear()
            self.player.set_tempo(1.0)
        self.player.set_system_eq_mode(want)
        self._apply_syseq_ui(want, auto_open_eq=want)
        self._refresh_signal_path()
        self._sync_visualizer_state()

    def open_tag_editor_for_track(self, path):
        if path and hasattr(self, "tag_editor"):
            self.tag_editor.open_track(path)

    def open_entity_art_editor(self, kind, key, display_name="", sample_path=""):
        if hasattr(self, "tag_editor"):
            self.tag_editor.open_entity_art(kind, key, display_name, sample_path=sample_path)

    def _open_current_entity_art_editor(self):
        det = self._entity_detail
        if not det:
            return
        kind = det["kind"]
        name = det.get("title", "")
        key = name if kind in ("artist", "composer") else f"{name}::{det['key'][1] if isinstance(det['key'], tuple) else ''}"
        self.open_entity_art_editor(kind, key, name, sample_path=det.get("sample_path", ""))

    def _show_cover_ctx_menu(self, pos):
        cur_p = self.player.current_path() or (self.queue[self.order[self.pos]] if 0 <= self.pos < len(self.order) else "")
        if not cur_p:
            return
        menu = QMenu(self)
        act_add = menu.addAction("Add / Replace Song Artwork\u2026")
        act_rem = menu.addAction("Remove Song Artwork")
        menu.addSeparator()
        act_edit = menu.addAction("Edit Song\u2026")
        chosen = menu.exec(self.cover.mapToGlobal(pos))
        if chosen == act_add:
            fp, _ = QFileDialog.getOpenFileName(self, "Select Artwork (1:1 recommended, max 1000x1000)", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
            if fp:
                saved = import_custom_art(fp, self._custom_art_dir, max_dim=1000)
                if saved:
                    self.db.set_track_override(cur_p, song_art_path=saved)
                    self._on_tag_override_applied("track", cur_p)
        elif chosen == act_rem:
            self.db.clear_track_song_art(cur_p)
            self._on_tag_override_applied("track", cur_p)
        elif chosen == act_edit:
            self.open_tag_editor_for_track(cur_p)

    def _on_tag_override_applied(self, kind, key):
        self.thumbs.invalidate_all()
        if hasattr(self, "cover") and hasattr(self.cover, "_art_cache"):
            self.cover._art_cache.clear()
        self.filter_list(self.search_box.text())
        if kind == "track":
            cur_p = self.player.current_path()
            if cur_p and cur_p == key and 0 <= self.pos < len(self.order):
                self._apply_loaded_track_ui(cur_p, self.order[self.pos], self.player.position())
        self._refresh_entity_avatar()
        if hasattr(self, "lib_view"):
            self.lib_view.viewport().update()

    def copy_diagnostics(self):
        report = build_diagnostics_report(__version__, self.player, self.cfg)
        if QApplication.clipboard() is not None:
            QApplication.clipboard().setText(report)
        self.settings_status_lbl.setText("Copied!")
        QTimer.singleShot(2500, lambda: self.settings_status_lbl.setText(""))

    def _sync_wasapi_controls(self):
        can_wasapi = has_wasapi_support() and is_wasapi_device(self.player.device)
        self.excl_cb.blockSignals(True)
        self.excl_cb.setEnabled(can_wasapi)
        if not can_wasapi:
            self.excl_cb.setChecked(False)
        else:
            self.excl_cb.setChecked(bool(self.cfg.get("wasapi_exclusive", False)))
        self.excl_cb.blockSignals(False)
        self.excl_cb.setToolTip(
            "Direct WASAPI Exclusive mode on this endpoint"
            if can_wasapi else "Select a [WASAPI] device above to enable Exclusive mode"
        )

    def _sync_rate_controls(self):
        is_fixed = (self.cfg.get("sample_rate_mode", "follow") == "fixed")
        self.sr_mode_box.blockSignals(True)
        self.sr_mode_box.setCurrentIndex(1 if is_fixed else 0)
        self.sr_mode_box.blockSignals(False)

        rates = self.player.get_probed_rates(self.player.device)
        if not rates:
            rates = [44100, 48000, 96000]
        cur_fixed = int(self.cfg.get("fixed_rate", 96000))
        self.fixed_rate_box.blockSignals(True)
        self.fixed_rate_box.clear()
        sel_idx = 0
        for i, r in enumerate(rates):
            lbl = f"{r / 1000:g} kHz (High CPU)" if r == 384000 else f"{r / 1000:g} kHz"
            self.fixed_rate_box.addItem(lbl, r)
            if r == cur_fixed:
                sel_idx = i
        if rates and cur_fixed not in rates:
            best_r = min(rates, key=lambda r: (abs(r - cur_fixed), r != 96000))
            sel_idx = rates.index(best_r)
            self.cfg["fixed_rate"] = best_r
            self.player.fixed_rate = best_r
        self.fixed_rate_box.setCurrentIndex(sel_idx)
        self.fixed_rate_box.setEnabled(is_fixed)
        self.fixed_rate_box.setVisible(is_fixed)
        self.fixed_rate_box.blockSignals(False)

    def on_sample_rate_mode_changed(self, _i=None):
        mode = self.sr_mode_box.currentData() or "follow"
        self.cfg["sample_rate_mode"] = mode
        self._sync_rate_controls()
        fixed_r = int(self.fixed_rate_box.currentData() or self.cfg.get("fixed_rate", 96000))
        self.cfg["fixed_rate"] = fixed_r
        self.schedule_save()
        self.player.set_sample_rate_mode(mode, fixed_r)
        self._refresh_signal_path()

    def on_fixed_rate_changed(self, _i=None):
        r = int(self.fixed_rate_box.currentData() or 96000)
        self.cfg["fixed_rate"] = r
        self.schedule_save()
        self.player.set_sample_rate_mode(self.cfg.get("sample_rate_mode", "follow"), r)
        self._refresh_signal_path()

    def on_wasapi_exclusive_toggle(self, on):
        want = bool(on) and is_wasapi_device(self.player.device)
        self.cfg["wasapi_exclusive"] = want
        if want:
            dev_key = normalize_device_name(self.player.device_label) or "default_wasapi"
            warned = self.cfg.setdefault("exclusive_warned_devices", {})
            if not warned.get(dev_key):
                warned[dev_key] = True
                cur_v = int(self.cfg.get("volume", 100))
                if cur_v > 25:
                    self.cfg["volume"] = 25
                    self.player.set_volume(25)
                    self._position_vol_pill()
                    self.vol_pill.show_volume(25)
                    self._show_audio_alert(
                        "WASAPI Exclusive enabled for the first time on this device — volume set to 25% for ear protection.",
                        warn=True,
                        ms=6500,
                    )
                else:
                    self._show_audio_alert(
                        "WASAPI Exclusive enabled for this device (Windows & other apps are muted).",
                        warn=False,
                        ms=4500,
                    )
        self.schedule_save()
        self.player.set_wasapi_exclusive(want)
        self._refresh_signal_path()

    def refresh_devices_clicked(self):
        self._devices_hotplug_pending = False
        self._refresh_restore_vis = self._is_visualizer_active()
        self._refreshing_devices = True
        self._refreshing_devices_until = time.monotonic() + 6.0
        self.refresh_dev_btn.setText("Refresh")
        self.refresh_dev_btn.setEnabled(False)
        self.settings_status_lbl.setText("Refreshing...")
        self.player.refresh_devices(self.cfg.get("device", "System default"))

    def on_media_keys_toggle(self, on):
        self.cfg["media_keys"] = bool(on)
        self.schedule_save()
        if on:
            self._media_filter.register_all(int(self.winId()))
        else:
            self._media_filter.unregister_all()

    def stop_playback(self):
        if getattr(self, "_syseq_ui_active", False):
            return
        if self.player._has_source():
            self.player.pause()
            self.player.seek(0.0)
        self.play_btn.set_kind("play")
        self.seek.setValue(0)
        self.t_now.setText("0:00")
        self.update_lyrics(0.0)
        self.cfg["play_position"] = 0.0
        self.schedule_save()
        self._sync_visualizer_state()

    def _refresh_signal_path(self):
        txt, is_amber = self.player.signal_path_info(self._last_tag_bits)
        self._sig_full_text = txt
        self._sig_amber = is_amber
        if not txt:
            self.sig_pill.setToolTip("")
            self.sig_pill.hide()
            self._layout_stage()
            return
        self.sig_pill.setToolTip(txt)
        self._layout_stage()

    def load_preset(self, _i):
        p = self.all_presets().get(self.preset_box.currentText())
        if not p:
            return
        self.cfg["pre"] = p.get("pre", 0.0)
        if "n" in p:
            self.cfg["normal"] = list(p["n"])
            self.cfg["adv"] = resample_eq(p["n"], BANDS_NORMAL, BANDS_ADV)
        if "adv" in p:
            self.cfg["adv"] = list(p["adv"])
            if "n" not in p:
                self.cfg["normal"] = resample_eq(p["adv"], BANDS_ADV, BANDS_NORMAL)
        self._eq_dirty_normal = False
        self._eq_dirty_adv = False
        self.apply_mode(self.cfg["mode"])
        self.schedule_save()

    def delete_preset(self):
        name = self.preset_box.currentText()
        if name in self.cfg.get("presets", {}):
            del self.cfg["presets"][name]
            self.flush_save()
            self.fill_presets()

    def on_artist_photos_toggle(self, on):
        self.cfg["online_artist_photos"] = bool(on)
        self.schedule_save()
        self.photo_fetcher.set_enabled(bool(on))
        self.thumbs.clear_no_art()
        self._refresh_entity_avatar()
        self.lib_view.viewport().update()

    # ---------------------------------------------------- Library & queue
    def _on_library_indexed(self, folder_path, done):
        self._lib_events.put((folder_path, bool(done)))

    def _on_artist_photo_ready(self, artist_name):
        self._photo_events.put(artist_name)

    def _active_root_folders(self):
        return [f for f in self.cfg.get("root_folders", []) if os.path.isdir(f)]

    def _build_ordered_queue(self):
        return self.db.get_ordered_queue(self._active_root_folders(), include_added=True)

    def _init_library_startup(self):
        self._queue_cleared = False
        roots = list(self.cfg.get("root_folders", []))
        # Preserve missing/unplugged folders untouched; never auto-delete them
        self.queue = self._build_ordered_queue()
        self.pos = -1
        self.rebuild_order()
        for f in roots:
            if os.path.isdir(f):
                self.indexer.scan_folder(f, force=False)
        if self.cfg.get("added_songs"):
            self.indexer.sync_added_songs(self.cfg["added_songs"])
        self.filter_list(self.search_box.text())

    def _sync_queue_with_library(self):
        if self._queue_cleared:
            self.filter_list(self.search_box.text())
            return
        new_q = self._build_ordered_queue()
        cur_path = self.player.current_path() or (self.queue[self.order[self.pos]] if 0 <= self.pos < len(self.order) else "")
        self.queue = new_q
        if cur_path and cur_path in self.queue:
            cur_idx = self.queue.index(cur_path)
            if self.cfg.get("shuffle"):
                self.rebuild_order()
                if cur_idx in self.order:
                    self.pos = self.order.index(cur_idx)
            else:
                self.order = list(range(len(self.queue)))
                self.pos = cur_idx
        else:
            self.rebuild_order()
        self.filter_list(self.search_box.text())

    def set_library_tab(self, tab_key):
        if tab_key not in ("folders", "artists", "albums", "composers", "songs"):
            return
        self._lib_tab = tab_key
        if tab_key != "folders":
            self._open_folder_view = None
        if tab_key not in ("artists", "albums", "composers"):
            self._entity_detail = None
        else:
            self._entity_detail = None
        for k, btn in self._lib_tabs.items():
            btn.setProperty("active", "true" if k == tab_key else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.filter_list(self.search_box.text())

    def _close_folder_card(self):
        self._open_folder_view = None
        self.filter_list(self.search_box.text())

    def _close_entity_detail(self):
        self._entity_detail = None
        self.filter_list(self.search_box.text())

    def _rescan_current_sticky_folder(self):
        roots = self.cfg.get("root_folders", [])
        target = self._open_folder_view or (roots[0] if len(roots) == 1 else "")
        if target and target != ADDED_BUCKET:
            self.rescan_folder(target)

    def _remove_current_sticky_folder(self):
        roots = self.cfg.get("root_folders", [])
        target = self._open_folder_view or (roots[0] if len(roots) == 1 else "")
        if target:
            self.remove_folder(target)

    def _style_folder_header_label(self):
        if not hasattr(self, "folder_hdr_lbl"):
            return
        sp = self.theme_pal.spec
        unavail = bool(getattr(self, "_sticky_folder_unavail", False))
        col = "#f3c46b" if (unavail and sp["is_dark"]) else ("#9a5a00" if unavail else sp["text"])
        self.folder_hdr_lbl.setStyleSheet(f"color: {col}; font-size: 12px; font-weight: 700; background: transparent;")

    def _refresh_entity_avatar(self):
        if not self._entity_detail or not self.entity_header_bar.isVisible():
            return
        det = self._entity_detail
        kind = det["kind"]
        name = det["title"]
        key_id = name if kind in ("artist", "composer") else f"{name}::{det['key'][1] if isinstance(det['key'], tuple) else ''}"
        sp_path = det.get("sample_path", "")
        pm = self.thumbs.get_pixmap(kind, key_id.lower(), sample_path=sp_path, name=name, size_px=46, circular=True)
        if pm is not None and not pm.isNull():
            self.entity_avatar.setPixmap(pm)
        else:
            self.entity_avatar.setPixmap(make_monogram_pixmap(name, 46, self.theme_pal.accent))

    def rescan_folder(self, folder_path):
        if not folder_path or folder_path == ADDED_BUCKET:
            return
        self.filter_list(self.search_box.text())
        if os.path.isdir(folder_path):
            self.indexer.scan_folder(folder_path, force=False)
            self._show_audio_alert(f"Rescanning {os.path.basename(folder_path) or folder_path}...", warn=False, ms=2500)
        else:
            self._show_audio_alert("Folder is currently unavailable.", warn=True, ms=3500)

    def remove_folder(self, folder_path):
        if not folder_path:
            return
        if folder_path == ADDED_BUCKET:
            self.cfg["added_songs"] = []
            self.db.remove_root(ADDED_BUCKET)
        else:
            roots = list(self.cfg.get("root_folders", []))
            if folder_path in roots:
                roots.remove(folder_path)
                self.cfg["root_folders"] = roots
            if self.cfg.get("folder") == folder_path:
                self.cfg["folder"] = roots[0] if roots else ""
            self.db.remove_root(folder_path)
        if self._open_folder_view == folder_path:
            self._open_folder_view = None
        self.schedule_save()
        cur_p = self.player.current_path()
        self._sync_queue_with_library()
        if cur_p and cur_p not in self.queue:
            self.player.stop()
            self._apply_empty_stage()
            if self.queue:
                self.pos = 0
                self.play_current(autoplay=False)
        elif not self.queue:
            self.player.stop()
            self._apply_empty_stage()

    def add_songs(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select songs", "", "Audio (*.flac *.mp3 *.wav *.ogg *.m4a *.aac *.mp4 *.opus);;All files (*.*)")
        if paths:
            self.add_song_paths(paths, autoplay=True)

    def add_song_paths(self, paths, autoplay=True):
        self._queue_cleared = False
        added = list(self.cfg.get("added_songs", []))
        existing_set = set(added)
        new_valid = []
        for p in paths:
            npth = os.path.normpath(p)
            if npth.lower().endswith(AUDIO_EXTS) and os.path.isfile(npth):
                if npth not in existing_set:
                    added.append(npth)
                    existing_set.add(npth)
                new_valid.append(npth)
        if not new_valid:
            return
        self.cfg["added_songs"] = added
        self.schedule_save()
        self.indexer.sync_added_songs(added)
        for p in new_valid:
            if p not in self.queue:
                self.queue.append(p)
        self.rebuild_order()
        self.filter_list(self.search_box.text())
        if autoplay:
            self._play_path_in_library(new_valid[0])

    def open_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select a music folder")
        if folder:
            self.load_folder(folder, autoplay=True)

    def load_folder(self, folder, autoplay=True):
        self._queue_cleared = False
        folder = os.path.normpath(folder)
        roots = list(self.cfg.get("root_folders", []))
        if folder not in roots:
            roots.append(folder)
            self.cfg["root_folders"] = roots
        self.cfg["folder"] = folder
        self.schedule_save()

        self.indexer.scan_folder(folder, force=False)
        # Collect alphabetical tracks quickly so first playback starts without waiting for full tag index
        found = []
        if os.path.isdir(folder):
            for root_dir, dirs, files in os.walk(folder):
                dirs.sort(key=str.lower)
                for f in sorted(files, key=str.lower):
                    if f.lower().endswith(AUDIO_EXTS):
                        found.append(os.path.join(root_dir, f))
            found.sort(key=lambda p: (os.path.basename(p).lower(), p.lower()))
        if found:
            for p in found:
                if p not in self.queue:
                    self.queue.append(p)
            self.rebuild_order()
        self.filter_list(self.search_box.text())
        if autoplay and found:
            self._play_path_in_library(found[0])

    def set_queue(self, paths, autoplay=True):
        self.queue = sorted(paths, key=lambda p: os.path.basename(p).lower())
        self.pos = -1
        self.rebuild_order()
        self.filter_list(self.search_box.text())
        if autoplay and self.queue:
            self.next_track()

    def filter_list(self, text):
        q = (text or "").strip()
        active_roots = self._active_root_folders()
        roots = list(self.cfg.get("root_folders", []))
        added = list(self.cfg.get("added_songs", []))
        rows = []
        count_txt = ""

        self.folder_sticky_bar.hide()
        self.entity_header_bar.hide()

        if self._lib_tab == "folders":
            total_buckets = len(roots) + (1 if added else 0)
            if len(roots) == 1 and not added:
                rf = roots[0]
                avail = os.path.isdir(rf)
                self._sticky_folder_unavail = not avail
                name = os.path.basename(rf) or rf
                self.folder_hdr_lbl.setText(f"{name} \u00b7 Unavailable" if not avail else name)
                self._style_folder_header_label()
                self.folder_back_btn.hide()
                self.folder_rescan_btn.show()
                self.folder_remove_btn.show()
                self.folder_sticky_bar.show()
                db_tracks = self.db.query_folder_tracks(rf, query=q)
                rows = [{"kind": "track", **r} for r in db_tracks]
                count_txt = f"{len(rows)} track{'s' if len(rows) != 1 else ''}"
            elif total_buckets >= 2 and self._open_folder_view and (self._open_folder_view in roots or self._open_folder_view == ADDED_BUCKET):
                rf = self._open_folder_view
                if rf == ADDED_BUCKET:
                    self._sticky_folder_unavail = False
                    self.folder_hdr_lbl.setText("Added Songs")
                    self.folder_rescan_btn.hide()
                else:
                    avail = os.path.isdir(rf)
                    self._sticky_folder_unavail = not avail
                    name = os.path.basename(rf) or rf
                    self.folder_hdr_lbl.setText(f"{name} \u00b7 Unavailable" if not avail else name)
                    self.folder_rescan_btn.show()
                self._style_folder_header_label()
                self.folder_back_btn.show()
                self.folder_remove_btn.hide()
                self.folder_sticky_bar.show()
                db_tracks = self.db.query_folder_tracks(rf, query=q)
                rows = [{"kind": "track", **r} for r in db_tracks]
                count_txt = f"{len(rows)} track{'s' if len(rows) != 1 else ''}"
            elif total_buckets >= 2:
                counts = self.db.get_root_counts(roots + ([ADDED_BUCKET] if added else []))
                ql = q.lower()
                for rf in roots:
                    nm = os.path.basename(rf) or rf
                    if ql and ql not in nm.lower() and ql not in rf.lower():
                        continue
                    rows.append({
                        "kind": "folder_card",
                        "path": rf,
                        "name": nm,
                        "count": counts.get(rf, 0),
                        "available": os.path.isdir(rf),
                        "is_added": False,
                    })
                if added and (not ql or ql in "added songs"):
                    rows.append({
                        "kind": "folder_card",
                        "path": ADDED_BUCKET,
                        "name": "Added Songs",
                        "count": counts.get(ADDED_BUCKET, len(added)),
                        "available": True,
                        "is_added": True,
                    })
                count_txt = f"{len(rows)} folder{'s' if len(rows) != 1 else ''}"
            else:
                # 0 root folders: show virtual Added Songs directly if present
                if added:
                    self._sticky_folder_unavail = False
                    self.folder_hdr_lbl.setText("Added Songs")
                    self._style_folder_header_label()
                    self.folder_back_btn.hide()
                    self.folder_rescan_btn.hide()
                    self.folder_remove_btn.show()
                    self.folder_sticky_bar.show()
                    db_tracks = self.db.query_folder_tracks(ADDED_BUCKET, query=q)
                    rows = [{"kind": "track", **r} for r in db_tracks]
                count_txt = f"{len(rows)} track{'s' if len(rows) != 1 else ''}"

        elif self._lib_tab == "songs":
            db_tracks = self.db.query_all_songs(active_roots, query=q, include_added=True)
            rows = [{"kind": "track", **r} for r in db_tracks]
            count_txt = f"{len(rows)} song{'s' if len(rows) != 1 else ''}"

        elif self._entity_detail is not None:
            det = self._entity_detail
            self.entity_title_lbl.setText(det["title"])
            self.entity_sub_lbl.setText(det.get("subtitle", ""))
            self.entity_header_bar.show()
            self._refresh_entity_avatar()
            db_tracks = self.db.query_entity_tracks(det["kind"], det["key"], active_roots, query=q, include_added=True)
            rows = [{"kind": "track", **r} for r in db_tracks]
            count_txt = f"{len(rows)} song{'s' if len(rows) != 1 else ''}"

        elif self._lib_tab == "artists":
            ents = self.db.query_entities("artist", active_roots, query=q, include_added=True)
            rows = [
                {"kind": "person", "entity_kind": "artist", "name": r["name"],
                 "count": r["track_count"], "sample_path": r["sample_path"] or ""}
                for r in ents
            ]
            count_txt = f"{len(rows)} artist{'s' if len(rows) != 1 else ''}"

        elif self._lib_tab == "albums":
            albs = self.db.query_albums(active_roots, query=q, include_added=True)
            rows = [
                {"kind": "album", "album_name": r["album_name"], "raw_album": r["raw_album"],
                 "album_artist": r["album_artist"], "count": r["track_count"], "sample_path": r["sample_path"] or ""}
                for r in albs
            ]
            count_txt = f"{len(rows)} album{'s' if len(rows) != 1 else ''}"

        elif self._lib_tab == "composers":
            ents = self.db.query_entities("composer", active_roots, query=q, include_added=True)
            rows = [
                {"kind": "person", "entity_kind": "composer", "name": r["name"],
                 "count": r["track_count"], "sample_path": r["sample_path"] or ""}
                for r in ents
            ]
            count_txt = f"{len(rows)} composer{'s' if len(rows) != 1 else ''}"

        cur_path = self.queue[self.order[self.pos]] if 0 <= self.pos < len(self.order) else self.player.current_path()
        self.lib_model.set_rows(rows)
        self.lib_model.set_active_path(cur_path or "")
        self.count_lbl.setText(count_txt)

    def _select_queue_item(self, idx):
        if 0 <= idx < len(self.queue):
            self.lib_model.set_active_path(self.queue[idx])

    def _play_path_in_library(self, path):
        self.setFocus()
        self._queue_cleared = False
        self._next_shuffled_order = None
        if path not in self.queue:
            q_all = self._build_ordered_queue()
            for p in q_all:
                if p not in self.queue:
                    self.queue.append(p)
            if path not in self.queue:
                self.queue.append(path)
            self.rebuild_order()
        idx = self.queue.index(path)
        if idx not in self.order:
            self.rebuild_order()
        if idx in self.order:
            self.pos = self.order.index(idx)
            self.play_current(autoplay=True)

    def on_library_row_activated(self, row):
        if getattr(self, "_syseq_ui_active", False):
            return
        if not isinstance(row, dict):
            return
        kind = row.get("kind")
        if kind == "folder_card":
            self._open_folder_view = row.get("path")
            self.filter_list(self.search_box.text())
        elif kind == "track":
            pth = row.get("path", "")
            if pth and os.path.isfile(pth):
                self._play_path_in_library(pth)
            else:
                self._show_audio_alert("File is unavailable on disk.", warn=True, ms=3500)
        elif kind == "person":
            ek = row.get("entity_kind", "artist")
            nm = row.get("name", "")
            cnt = int(row.get("count", 0))
            self._entity_detail = {
                "kind": ek,
                "key": nm,
                "title": nm,
                "subtitle": f"{'Artist' if ek == 'artist' else 'Composer'} \u00b7 {cnt} song{'s' if cnt != 1 else ''}",
                "sample_path": row.get("sample_path", ""),
            }
            self.filter_list(self.search_box.text())
        elif kind == "album":
            alb_name = row.get("album_name", "Unknown Album")
            raw_alb = row.get("raw_album", "")
            aa = row.get("album_artist", "")
            cnt = int(row.get("count", 0))
            self._entity_detail = {
                "kind": "album",
                "key": (raw_alb, aa),
                "title": alb_name,
                "subtitle": f"{aa or 'Various Artists'} \u00b7 {cnt} track{'s' if cnt != 1 else ''}",
                "sample_path": row.get("sample_path", ""),
            }
            self.filter_list(self.search_box.text())

    def _apply_empty_stage(self):
        self._full_title = "No track loaded"
        self._full_artist = "Open Files to add music"
        self._full_album = ""
        self._file_spec = ""
        self._sig_full_text = ""
        self._sig_amber = False
        self._last_tag_bits = None
        self._refresh_signal_path()
        self._update_track_labels()
        self.lyrics = []
        self.lyr_btn.hide()
        self._hide_card()
        self.set_art(None)
        self.t_now.setText("0:00")
        self.t_total.setText("0:00")
        self.seek.setValue(0)
        self.play_btn.set_kind("play")
        self._sync_visualizer_state()

    def _make_shuffled_order(self, avoid_idx=None):
        order = list(range(len(self.queue)))
        if len(order) > 1:
            random.shuffle(order)
            if avoid_idx is not None and order[0] == avoid_idx:
                swap_i = random.randrange(1, len(order))
                order[0], order[swap_i] = order[swap_i], order[0]
        return order

    def rebuild_order(self):
        self._next_shuffled_order = None
        cur = self.order[self.pos] if 0 <= self.pos < len(self.order) else None
        self.order = list(range(len(self.queue)))
        if self.cfg.get("shuffle"):
            random.shuffle(self.order)
        if cur is not None and cur in self.order:
            self.order.remove(cur)
            self.order.insert(0, cur)
            self.pos = 0
        else:
            self.pos = -1

    def toggle_shuffle(self):
        self.cfg["shuffle"] = not bool(self.cfg.get("shuffle"))
        self.schedule_save()
        self.rebuild_order()
        self._invalidate_predecode()
        self._sync_transport_icons()

    def cycle_loop(self):
        order = ("off", "one", "all")
        cur = self.cfg.get("loop", "off")
        nxt = order[(order.index(cur) + 1) % len(order)]
        self.cfg["loop"] = nxt
        self._next_shuffled_order = None
        self.schedule_save()
        self._invalidate_predecode()
        self._sync_transport_icons()

    def _sync_transport_icons(self):
        shuf = bool(self.cfg.get("shuffle"))
        self.shuf_btn.set_active(shuf)
        self.shuf_btn.setToolTip("Shuffle: On" if shuf else "Shuffle: Off")
        loop = self.cfg.get("loop", "off")
        self.loop_btn.set_sub_mode(loop)
        self.loop_btn.set_active(loop != "off")
        self.loop_btn.setToolTip({"off": "Loop: Off", "one": "Loop: Current song", "all": "Loop: Folder"}.get(loop, "Loop"))

    def clear(self):
        self._invalidate_predecode()
        self._queue_cleared = True
        self.player.stop()
        self.queue, self.order, self.pos = [], [], -1
        self.cfg["added_songs"] = []
        self.cfg["last_song"] = ""
        self.cfg["play_position"] = 0.0
        self.db.remove_root(ADDED_BUCKET)
        self.schedule_save()
        self.search_box.clear()
        self.lib_model.set_active_path("")
        self.filter_list("")
        self._apply_empty_stage()

    # -------------------------------------------------------------- gapless & playback
    def _invalidate_predecode(self):
        with self._predecode_lock:
            self._predecode_target = None
        self.player.clear_next()

    def _peek_next_track(self):
        if not self.order or self.pos < 0:
            return None
        loop = self.cfg.get("loop", "off")
        shuf = bool(self.cfg.get("shuffle"))
        if loop == "one":
            nxt_pos = self.pos
            return nxt_pos, self.queue[self.order[nxt_pos]]
        if self.pos + 1 < len(self.order):
            nxt_pos = self.pos + 1
            return nxt_pos, self.queue[self.order[nxt_pos]]
        if shuf:
            if self._next_shuffled_order is None or len(self._next_shuffled_order) != len(self.queue):
                last_idx = self.order[self.pos]
                self._next_shuffled_order = self._make_shuffled_order(avoid_idx=last_idx)
            if self._next_shuffled_order:
                return 0, self.queue[self._next_shuffled_order[0]]
            return None
        if loop == "all":
            nxt_pos = 0
            return nxt_pos, self.queue[self.order[nxt_pos]]
        return None

    def _maybe_predecode_next(self):
        nxt = self._peek_next_track()
        if nxt is None:
            return
        nxt_pos, nxt_path = nxt
        with self._predecode_lock:
            if self._predecode_target == (nxt_pos, nxt_path):
                return
            self._predecode_target = (nxt_pos, nxt_path)

        rg_mode = self.cfg.get("replaygain", "off")

        def worker():
            try:
                rg2 = compute_replaygain_db(nxt_path, rg_mode)
            except Exception:
                return
            with self._predecode_lock:
                still_valid = (self._predecode_target == (nxt_pos, nxt_path))
            if not still_valid:
                return
            self.player.stage_next(nxt_path, rg2)

        threading.Thread(target=worker, daemon=True).start()

    def _on_track_ended(self):
        if not self.order:
            return
        loop = self.cfg.get("loop", "off")
        shuf = bool(self.cfg.get("shuffle"))
        if loop == "one":
            self.play_current()
        elif self.pos + 1 < len(self.order):
            self.pos += 1
            self.play_current()
        elif shuf:
            last_idx = self.order[self.pos] if 0 <= self.pos < len(self.order) else None
            if self._next_shuffled_order is not None and len(self._next_shuffled_order) == len(self.queue):
                self.order = self._next_shuffled_order
            else:
                self.order = self._make_shuffled_order(avoid_idx=last_idx)
            self._next_shuffled_order = None
            self.pos = 0
            self.play_current()
        elif loop == "all":
            self.pos = 0
            self.play_current()
        else:
            path = self.queue[self.order[self.pos]]
            self.player.load(path, autoplay=False, start_pos=0.0, sync=False)
            self.play_btn.set_kind("play")
            self.seek.setValue(0)
            self.t_now.setText("0:00")
            self._sync_visualizer_state()

    def next_track(self):
        if getattr(self, "_syseq_ui_active", False) or not self.order:
            return
        if bool(self.cfg.get("shuffle")) and (self.pos + 1 >= len(self.order) or self.pos < 0):
            last_idx = self.order[self.pos] if 0 <= self.pos < len(self.order) else None
            if self._next_shuffled_order is not None and len(self._next_shuffled_order) == len(self.queue):
                self.order = self._next_shuffled_order
            else:
                self.order = self._make_shuffled_order(avoid_idx=last_idx)
            self._next_shuffled_order = None
            self.pos = 0
        else:
            self.pos = (self.pos + 1) % len(self.order)
        self.play_current()

    def prev_track(self):
        if getattr(self, "_syseq_ui_active", False):
            return
        if self.order:
            self.pos = (self.pos - 1) % len(self.order)
            self.play_current()

    def toggle_play(self):
        if getattr(self, "_syseq_ui_active", False):
            self.toggle_mute()
            return
        if not self.player._has_source():
            if self.order:
                self.pos = max(self.pos, 0)
                self.play_current()
            return
        if self.player.is_playing():
            want_playing = False
            self.player.pause()
        else:
            want_playing = True
            self.player.play()
        self.play_btn.set_kind("pause" if want_playing else "play")
        self._sync_visualizer_state()
        self._sync_current_discord_state(playing_override=want_playing)

    def _apply_loaded_track_ui(self, path, idx, clamped_pos=0.0):
        dur = self.player.duration() or 0.0
        self.cfg["last_song"] = path
        self.cfg["play_position"] = clamped_pos
        self.schedule_save()

        title, artist, album, art, lyrics, synced, tag_bits, tag_bitrate = read_tags(path)
        eff = self.db.get_effective_track(path)
        if eff:
            title = eff.get("title") or title
            artist = eff.get("artist") or artist
            album = eff.get("album") or album
            sap = eff.get("song_art_path") or ""
            if sap and os.path.isfile(sap):
                try:
                    with open(sap, "rb") as af:
                        art = af.read()
                except OSError:
                    pass
        self._full_title = title
        self._full_artist = artist or "Unknown artist"
        self._full_album = album
        self._last_tag_bits = tag_bits

        self._file_spec = self.player.format_spec(tag_bits, tag_bitrate)
        self._update_track_labels()
        self._refresh_signal_path()

        self._select_queue_item(idx)
        self.set_art(art, track_key=path)
        ov_lrc = (eff.get("lyrics_override") or "") if eff else ""
        if ov_lrc.strip():
            lyrics, synced = parse_lyrics(ov_lrc)
            self._has_lyrics_override = True
        else:
            self._has_lyrics_override = False
            if not lyrics:
                cached_lrc = self.lyrics_fetcher.get_cached_lrc(title, artist, album)
                if cached_lrc:
                    lyrics, synced = parse_lyrics(cached_lrc)
                else:
                    self.lyrics_fetcher.request_fetch(path, title, artist, album, dur)
        self.lyrics = lyrics
        self.lyrics_synced = synced
        self.card.set_lines(lyrics, synced, self.cover_color)
        self.lyr_btn.setVisible(bool(lyrics))
        if not lyrics:
            self._hide_card()

        # Sync Discord Rich Presence asynchronously (public cover URL cached on disk/memory)
        self._sync_discord_track(path, title, artist, album, dur, clamped_pos, tag_bits)

        self.t_total.setText(fmt(dur))
        self.t_now.setText(fmt(clamped_pos))
        self.seek.setValue(int(min(1.0, clamped_pos / (dur or 1.0)) * 1000))
        self._layout_stage()

    def play_current(self, autoplay=True, start_pos=0.0):
        if getattr(self, "_syseq_ui_active", False):
            return
        self._invalidate_predecode()
        self._next_shuffled_order = None
        idx = self.order[self.pos]
        path = self.queue[idx]
        self._pending_load_ui = (path, idx, bool(autoplay))
        self.player.set_replaygain(compute_replaygain_db(path, self.cfg.get("replaygain", "off")))
        self.player.load(path, autoplay=autoplay, start_pos=start_pos, sync=False)
        self.play_btn.set_kind("pause" if autoplay else "play")
        self._sync_visualizer_state()

    def set_art(self, art, track_key=None):
        sp = self.theme_pal.spec
        self._prev_bg = self.bg if sp["crossfade"] else None
        self._track_key_seq += 1
        base_tk = track_key or self.player.current_path() or f"trk_{self._track_key_seq}"
        if art:
            tk = f"{base_tk}#{hashlib.sha1(art).hexdigest()[:10]}"
        else:
            tk = f"{base_tk}#none"
        if not art:
            self._cover_pil = None
            self.cover_color = None
            self.cover.set_cover(None, None, track_key=tk)
            self.bg = None
        else:
            try:
                img = Image.open(io.BytesIO(art)).convert("RGB")
                self._cover_pil = img.copy()
                self.cover_color = dominant_color(img)
                self.cover.set_cover(img, self.cover_color, track_key=tk)
                self.bg = blurred_background(img, 480, 360, light=self.theme_pal.is_white) if sp["blur_bg"] else None
            except Exception:
                self._cover_pil = None
                self.cover_color = None
                self.cover.set_cover(None, None, track_key=tk)
                self.bg = None
        self.theme_pal.set_cover_color(self.cover_color, animate=sp["crossfade"] and not sp["low"])
        self.files_panel.set_tint(self.cover_color)
        self.eq_panel.set_tint(self.cover_color)
        for sw in self._glass_switches:
            sw.set_accent(self.theme_pal.accent)
        self._refresh_bg_cache()
        self._bg_anim.stop()
        if sp["crossfade"] and not sp["low"] and sp["blur_bg"]:
            self._bg_blend = 0.0
            self._bg_anim.setStartValue(0.0)
            self._bg_anim.setEndValue(1.0)
            self._bg_anim.start()
        else:
            self._bg_blend = 1.0
            self.update()

    def on_theme_changed(self, _i=None):
        tid = self.theme_box.currentData() or "black_glass"
        if tid not in THEMES:
            tid = "black_glass"
        self.cfg["theme"] = tid
        self.schedule_save()
        # Low (Performance) theme auto-disables Music Visualizer
        if hasattr(self, "vis_cb"):
            if tid == "low":
                self.vis_cb.blockSignals(True)
                self.vis_cb.setChecked(False)
                self.vis_cb.setEnabled(False)
                self.vis_cb.blockSignals(False)
                self.cfg["visualizer"] = False
                self._sync_visualizer_state()
            else:
                self.vis_cb.setEnabled(True)
        vis_active = self._is_visualizer_active()
        self.theme_pal.vis_override = bool(vis_active and tid == "white_glass")
        self.theme_pal.set_theme(tid)
        self._apply_theme_stylesheet()
        self._rebuild_background_for_theme()
        self._refresh_theme_widgets()
        if self._vis_timer.isActive():
            self._vis_timer.setInterval(int(self.theme_pal.spec["vis_interval_ms"]))
        self._layout_stage()
        self.update()

    def _apply_theme_stylesheet(self):
        self.setStyleSheet(self.theme_pal.build_stylesheet())
        self._apply_accent_control_styles()

    def _apply_accent_control_styles(self):
        if hasattr(self, "seek"):
            self.seek.setStyleSheet(self.theme_pal.slider_stylesheet())

    def _on_palette_step(self):
        for sw in self._glass_switches:
            sw.set_accent(self.theme_pal.accent)
        self._refresh_theme_widgets()
        self.update()

    def _rebuild_background_for_theme(self):
        sp = self.theme_pal.spec
        if self._cover_pil is not None and sp["blur_bg"]:
            self.bg = blurred_background(self._cover_pil, 480, 360, light=self.theme_pal.is_white)
        else:
            self.bg = None
        self._prev_bg = None
        self._prev_bg_scaled = None
        self._bg_blend = 1.0
        self._refresh_bg_cache()
        if hasattr(self, "cover") and hasattr(self, "player"):
            tk = self.player.current_path() or f"trk_{self._track_key_seq}"
            self.cover.set_cover(self._cover_pil, self.cover_color, track_key=tk)

    def _refresh_theme_widgets(self):
        sp = self.theme_pal.spec
        for lbl in self._text_labels:
            if lbl is not None:
                sz = "15px; font-weight: 700;" if lbl.text() == "Settings" else "11px; line-height: 1.45;"
                lbl.setStyleSheet(f"color: {sp['text']}; font-size: {sz} background: transparent;")
        for lbl in self._muted_labels:
            if lbl is not None:
                mt = "margin-top: 2px;" if lbl.text() == "Keyboard Shortcuts" else ""
                lbl.setStyleSheet(f"color: {sp['text_muted']}; font-size: 11px; {mt} background: transparent;")
        for lbl in self._subtle_labels:
            if lbl is not None:
                pad = "padding-left: 6px;" if ("Windows sounds" in lbl.text() or "Deezer" in lbl.text()) else ""
                lbl.setStyleSheet(f"color: {sp['text_subtle']}; font-size: 11px; {pad} background: transparent;")
        for lbl in self.slider_labels:
            if lbl is not None:
                lbl.setStyleSheet(f"font-size: 10px; color: {sp['text_muted']}; background: transparent;")
        if hasattr(self, "entity_title_lbl"):
            self.entity_title_lbl.setStyleSheet(f"color: {sp['text']}; font-size: 13px; font-weight: 700; background: transparent;")
            self.entity_sub_lbl.setStyleSheet(f"color: {sp['text_muted']}; font-size: 11px; background: transparent;")
        if hasattr(self, "folder_hdr_lbl"):
            self._style_folder_header_label()
        if hasattr(self, "lib_view"):
            self._refresh_entity_avatar()
            self.lib_view.viewport().update()
        if hasattr(self, "settings_status_lbl"):
            self.settings_status_lbl.setStyleSheet(
                f"color: {self.theme_pal.accent_text.name()}; font-size: 11px; background: transparent;"
            )
        if hasattr(self, "diag_overlay"):
            self.diag_overlay.refresh_theme()
        if hasattr(self, "tag_editor"):
            self.tag_editor.refresh_theme()
        if hasattr(self, "syseq_stage"):
            self.syseq_stage.refresh_theme()
        if hasattr(self, "title_lbl"):
            self._apply_stage_fonts_and_buttons(self._stage_scale, align_left=self._split_mode)
        self.update()

    def _sync_current_discord_state(self, pos_sec=None, playing_override=None):
        if bool(self.cfg.get("system_eq_mode", False)) or not self.player._has_source():
            self.discord_rpc.clear()
            return
        cur_p = self.player.current_path()
        if not cur_p:
            return
        if pos_sec is None:
            pos_sec = self.player.position()
        self._sync_discord_track(
            cur_p,
            self._full_title,
            self._full_artist,
            self._full_album,
            self.player.duration() or 0.0,
            pos_sec,
            self._last_tag_bits,
            playing_override=playing_override,
        )

    def _sync_discord_track(self, path, title, artist, album, dur, pos_sec, tag_bits=None, playing_override=None):
        if bool(self.cfg.get("system_eq_mode", False)):
            self.discord_rpc.clear()
            return
        if not title:
            return
        ext = os.path.splitext(path or "")[1].lstrip(".").upper()
        bd = f"{tag_bits}-bit" if (isinstance(tag_bits, int) and tag_bits > 0) else ""
        sr_khz = ""
        spec = self.player.format_spec(tag_bits)
        m_sr = re.search(r"(\d+(?:\.\d+)?)\s*kHz", spec or "")
        if m_sr:
            sr_khz = f"{m_sr.group(1)} kHz"
        ckey = f"{(artist or '').strip().lower()}|{(album or title).strip().lower()}"
        cov_url = self._discord_cover_cache.get(ckey) or self.db.get_cached_cover_url(ckey)
        is_pl = self.player.is_playing() if playing_override is None else bool(playing_override)
        self.discord_rpc.update_track(
            title=title, artist=artist, album=album,
            bit_depth=bd, sample_rate_khz=sr_khz, codec=ext,
            duration_sec=dur, position_sec=pos_sec,
            playing=is_pl, cover_url=cov_url,
        )
        if not cov_url and ckey not in self._discord_cover_cache:
            self._discord_cover_cache[ckey] = ""
            def _bg_cov():
                u = lookup_public_cover_url(artist, album, title)
                if u:
                    self._discord_cover_cache[ckey] = u
                    self.db.set_cached_cover_url(ckey, u)
                    self.discord_rpc.update_track(
                        title=title, artist=artist, album=album,
                        bit_depth=bd, sample_rate_khz=sr_khz, codec=ext,
                        duration_sec=dur, position_sec=self.player.position(),
                        playing=self.player.is_playing(), cover_url=u,
                    )
            threading.Thread(target=_bg_cov, daemon=True).start()

    def pick_device(self, _i):
        choice = self.dev_box.currentText()
        if bool(self.cfg.get("system_eq_mode", False)) and "cable input" in choice.lower():
            self._show_audio_alert("Cannot output to CABLE Input while System-Wide EQ Mode is ON (echo loop prevented).", warn=True, ms=7000)
            prev = self.cfg.get("device", "System default")
            bi = self.dev_box.findText(prev)
            if bi >= 0:
                self.dev_box.blockSignals(True)
                self.dev_box.setCurrentIndex(bi)
                self.dev_box.blockSignals(False)
            return
        dev = None
        for i, n in self.devices:
            if n == choice:
                dev = i
        self.cfg["device"] = choice
        self.schedule_save()
        self.player.switch_device(dev, label=choice)
        self._sync_wasapi_controls()
        self._sync_rate_controls()
        self._refresh_signal_path()

    def restore_device(self):
        name = self.cfg.get("device", "System default")
        dev_idx, matched_label, _ = resolve_saved_device(name, self.devices_info)
        idx_in_box = self.dev_box.findText(matched_label)
        if idx_in_box >= 0:
            self.dev_box.setCurrentIndex(idx_in_box)
        self.player.switch_device(dev_idx, label=matched_label)
        if matched_label != name:
            self.cfg["device"] = matched_label
        self._sync_wasapi_controls()
        self._sync_rate_controls()

    # ---------------------------------------------------------------- lyrics
    def _show_card(self):
        if self.width() < 1150 and self._is_drawer_open(self.files_panel, self._files_anim):
            self.toggle_files_panel()
        self.lyr_btn.set_active(True)
        self._animate_drawer(self.card, self._card_anim, True, 430)

    def _hide_card(self):
        self.lyr_btn.set_active(False)
        if not self.card.isVisible():
            return
        self._animate_drawer(self.card, self._card_anim, False, 0)

    def _on_card_anim_done(self):
        if self._card_anim.endValue() == 0:
            self.card.hide()
        self._layout_stage()

    def toggle_lyrics(self):
        if not self.lyrics:
            return
        opening = not self.card.isVisible() or self._card_anim.endValue() == 0
        if opening:
            self._show_card()
            self.update_lyrics(self.player.position())
        else:
            self._hide_card()

    def seek_to_timestamp(self, ts):
        if self.player._has_source() and ts is not None:
            self._invalidate_predecode()
            self.player.seek(ts)
            self.t_now.setText(fmt(ts))
            self.update_lyrics(ts)
            self._sync_current_discord_state(ts)

    def update_lyrics(self, t):
        if not self.lyrics or not self.lyrics_synced or not self.card.isVisible():
            return
        idx = -1
        for i, (ts, _) in enumerate(self.lyrics):
            if ts is not None and ts <= t:
                idx = i
            else:
                break
        if idx >= 0:
            ts0 = self.lyrics[idx][0]
            ts1 = self.lyrics[idx + 1][0] if idx + 1 < len(self.lyrics) else (self.player.duration() or ts0 + 4.0)
            span = max(0.35, ts1 - ts0)
            prog = (t - ts0) / span
        else:
            prog = 0.0
        self.card.set_state(idx, prog)

    # -------------------------------------------------------------- seek bar
    def on_seek_release(self):
        if self.player._has_source():
            sec = self.seek.value() / 1000 * self.player.duration()
            self._invalidate_predecode()
            self.player.seek(sec)
            self.t_now.setText(fmt(sec))
            self.update_lyrics(sec)
            self.cfg["play_position"] = sec
            self.schedule_save()
            self._sync_current_discord_state(sec)
        self.seeking = False

    def tick(self):
        # Drain library indexer & Deezer avatar events on GUI thread
        lib_dirty = False
        lib_done = False
        while True:
            try:
                _rf, done = self._lib_events.get_nowait()
                lib_dirty = True
                if done:
                    lib_done = True
            except queue.Empty:
                break
        if lib_done:
            self._sync_queue_with_library()
        elif lib_dirty:
            self.filter_list(self.search_box.text())

        photo_dirty = False
        while True:
            try:
                nm = self._photo_events.get_nowait()
                self.thumbs.invalidate_artist(nm)
                photo_dirty = True
            except queue.Empty:
                break
        if self.thumbs.drain(12) or photo_dirty:
            self._refresh_entity_avatar()
            if hasattr(self, "lib_view"):
                self.lib_view.viewport().update()

        # Drain LRCLIB online lyrics fetches
        while True:
            try:
                lp, ltxt = self._lyrics_events.get_nowait()
            except queue.Empty:
                break
            if lp and lp == self.player.current_path() and ltxt and not self.lyrics and not getattr(self, "_has_lyrics_override", False):
                parsed, syn = parse_lyrics(ltxt)
                if parsed:
                    self.lyrics = parsed
                    self.lyrics_synced = syn
                    self.card.set_lines(parsed, syn, self.cover_color)
                    self.lyr_btn.setVisible(True)

        # Silent Windows output-device hot-plug check (every 1.5 s, zero notifications)
        _now_dp = time.monotonic()
        if (_now_dp - self._last_dev_poll_ts) >= 1.5:
            self._last_dev_poll_ts = _now_dp
            _cur_sig = win_output_device_signature()
            if _cur_sig != self._win_dev_sig:
                self._win_dev_sig = _cur_sig
                if (
                    not self.player.is_playing()
                    and not getattr(self, "_syseq_ui_active", False)
                    and self.refresh_dev_btn.isEnabled()
                ):
                    self.refresh_devices_clicked()
                else:
                    self._devices_hotplug_pending = True
                    if self._is_drawer_open(self.settings_panel, self._settings_anim) and self.refresh_dev_btn.isEnabled():
                        self.refresh_devices_clicked()

        # Poll async worker events & hardware stream health
        for ev in self.player.poll_events():
            kind = ev[0]
            if kind == "load_failed":
                err_msg = str(ev[2])[:90]
                self._full_title = "Cannot play this file"
                self._full_artist = err_msg
                self._full_album = ""
                self._file_spec = ""
                self._last_tag_bits = None
                self._refresh_signal_path()
                self._update_track_labels()
                self.play_btn.set_kind("play")
                self._sync_visualizer_state()
                self._show_audio_alert(f"Cannot play file: {err_msg}", warn=True)
            elif kind == "loaded":
                _, path, clamped_pos, ok = ev
                pending = self._pending_load_ui
                self._pending_load_ui = None
                idx = pending[1] if (pending and pending[0] == path) else (self.order[self.pos] if 0 <= self.pos < len(self.order) else 0)
                if path in self.queue and idx != self.queue.index(path):
                    idx = self.queue.index(path)
                self._apply_loaded_track_ui(path, idx, clamped_pos)
                if not ok:
                    self.play_btn.set_kind("play")
                self._sync_visualizer_state()
            elif kind == "gapless_reopened":
                _, swapped_path = ev
                if swapped_path in self.queue:
                    q_idx = self.queue.index(swapped_path)
                    if q_idx in self.order:
                        self.pos = self.order.index(q_idx)
                self._invalidate_predecode()
                if 0 <= self.pos < len(self.order):
                    self._apply_loaded_track_ui(swapped_path, self.order[self.pos], self.player.position())
                self._sync_visualizer_state()
            elif kind == "state_changed":
                self.play_btn.set_kind("pause" if self.player.is_playing() else "play")
                self._refresh_signal_path()
                self._sync_visualizer_state()
                self._sync_current_discord_state()
            elif kind == "devices_refreshed":
                _, matched_label, info_list = ev
                self.devices_info = info_list
                self.devices = [(d["index"], d["label"]) for d in info_list]
                self.dev_box.blockSignals(True)
                self.dev_box.clear()
                self.dev_box.addItems(["System default"] + [n for _, n in self.devices])
                bi = self.dev_box.findText(matched_label)
                if bi >= 0:
                    self.dev_box.setCurrentIndex(bi)
                self.dev_box.blockSignals(False)
                self.cfg["device"] = matched_label
                self._sync_wasapi_controls()
                self._sync_rate_controls()
                self._refresh_signal_path()
                self.refresh_dev_btn.setEnabled(True)
                self.refresh_dev_btn.setText("Refresh")
                self._devices_hotplug_pending = False
                self._refreshing_devices = False
                self._refresh_restore_vis = False
                self._win_dev_sig = win_output_device_signature()
                self._sync_visualizer_state()
                self.update()
                if self.settings_panel.isVisible():
                    self.settings_panel.raise_()
                    self.settings_panel.update()
                self.settings_status_lbl.setText("Devices refreshed")
                QTimer.singleShot(2500, lambda: self.settings_status_lbl.setText(""))
            elif kind == "error":
                self._show_audio_alert(str(ev[1]), warn=True, ms=7500)
                self.play_btn.set_kind("play")
                if getattr(self, "_syseq_ui_active", False) and not self.player.diagnostics_snapshot().get("system_eq_active"):
                    self.cfg["system_eq_mode"] = False
                    if hasattr(self, "syseq_cb"):
                        self.syseq_cb.blockSignals(True)
                        self.syseq_cb.setChecked(False)
                        self.syseq_cb.blockSignals(False)
                    self._apply_syseq_ui(False)
                self._refresh_signal_path()
                self._sync_visualizer_state()
            elif kind == "vb_cable_missing":
                self.cfg["system_eq_mode"] = False
                if hasattr(self, "syseq_cb"):
                    self.syseq_cb.blockSignals(True)
                    self.syseq_cb.setChecked(False)
                    self.syseq_cb.blockSignals(False)
                self._show_audio_alert("VB-Cable is not installed — install from https://vb-audio.com/Cable/ for System-Wide EQ Mode.", warn=True, ms=8000)
                self._apply_syseq_ui(False)
            elif kind == "system_eq_changed":
                active = bool(ev[1])
                self.cfg["system_eq_mode"] = active
                if active:
                    self.discord_rpc.clear()
                self._apply_syseq_ui(active, auto_open_eq=False)
                self._refresh_signal_path()
                self._sync_visualizer_state()
            elif kind == "volume_synced":
                self.cfg["volume"] = max(0, min(100, int(ev[1])))

        if getattr(self, "_syseq_ui_active", False):
            now_ts = time.monotonic()
            if hasattr(self, "syseq_stage") and (now_ts - self._syseq_last_telem_ts) >= 0.6:
                self._syseq_last_telem_ts = now_ts
                hdr = self.player._read_hdr()
                self.syseq_stage.update_telemetry(
                    self._sig_full_text,
                    latency_ms=float(hdr[10] or 0.0),
                    underruns=int(hdr[8] or 0),
                )
            return

        if self.player.is_stream_dead():
            self.player.handle_stream_died()
            self.play_btn.set_kind("play")
            self._sync_visualizer_state()
            return

        swapped_path = self.player.consume_gapless_swapped()
        if swapped_path is not None:
            if (
                self._next_shuffled_order is not None
                and len(self._next_shuffled_order) == len(self.queue)
                and self.queue[self._next_shuffled_order[0]] == swapped_path
            ):
                self.order = self._next_shuffled_order
                self._next_shuffled_order = None
                self.pos = 0
            else:
                nxt = self._peek_next_track()
                if nxt is not None and nxt[1] == swapped_path:
                    self.pos = nxt[0]
                elif swapped_path in self.queue:
                    q_idx = self.queue.index(swapped_path)
                    if q_idx in self.order:
                        self.pos = self.order.index(q_idx)
            self._invalidate_predecode()
            if 0 <= self.pos < len(self.order):
                self._apply_loaded_track_ui(swapped_path, self.order[self.pos], self.player.position())

        if self.player.consume_ended():
            self._invalidate_predecode()
            self._on_track_ended()
            return
        if self.player.is_playing() and not self.seeking:
            d = self.player.duration() or 1
            p = self.player.position()
            self.seek.setValue(int(min(1.0, p / d) * 1000))
            self.t_now.setText(fmt(p))
            self.update_lyrics(p)
            if (d - p) <= 5.0:
                self._maybe_predecode_next()

    def showEvent(self, e):
        super().showEvent(e)
        if sys.platform == "win32" and not self._win_icon_applied:
            self._win_icon_applied = True
            self._apply_win32_taskbar_icon()
        QTimer.singleShot(0, self._layout_stage)

    def _apply_win32_taskbar_icon(self):
        ico_path = resource_path("icon.ico")
        if not os.path.isfile(ico_path):
            return
        try:
            user32 = ctypes.windll.user32
            WM_SETICON = 0x0080
            ICON_SMALL = 0
            ICON_BIG = 1
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010

            user32.LoadImageW.argtypes = [
                ctypes.wintypes.HINSTANCE,
                ctypes.wintypes.LPCWSTR,
                ctypes.wintypes.UINT,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.wintypes.UINT,
            ]
            user32.LoadImageW.restype = ctypes.wintypes.HANDLE
            user32.SendMessageW.argtypes = [
                ctypes.wintypes.HWND,
                ctypes.wintypes.UINT,
                ctypes.wintypes.WPARAM,
                ctypes.wintypes.LPARAM,
            ]
            user32.SendMessageW.restype = ctypes.c_ssize_t

            hwnd = int(self.winId())
            sm_cx = max(16, int(user32.GetSystemMetrics(49) or 16))
            lg_cx = max(32, int(user32.GetSystemMetrics(11) or 48))

            h_small = user32.LoadImageW(None, ico_path, IMAGE_ICON, sm_cx, sm_cx, LR_LOADFROMFILE)
            h_big = user32.LoadImageW(None, ico_path, IMAGE_ICON, lg_cx, lg_cx, LR_LOADFROMFILE)
            if not h_big:
                h_big = user32.LoadImageW(None, ico_path, IMAGE_ICON, 256, 256, LR_LOADFROMFILE)

            if h_small:
                self._hicon_small = h_small
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, int(h_small))
            if h_big:
                self._hicon_big = h_big
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, int(h_big))
        except Exception:
            pass

    def closeEvent(self, e):
        # System Tray rules (v5.5 spec):
        # - Minimize (-) goes to Taskbar (handled natively by Qt)
        # - Close (X) hides to tray & keeps playing if currently playing (or already hidden in tray)
        # - If paused/stopped while visible, exits cleanly unless user clicked Quit in tray
        if (
            not self._force_quit
            and getattr(self, "_tray", None) is not None
            and (self.player.is_playing() or self._in_tray)
        ):
            self._in_tray = True
            self.hide()
            e.ignore()
            return

        self._invalidate_predecode()
        if hasattr(self, "_media_filter"):
            self._media_filter.unregister_all()
        if QApplication.instance() is not None:
            QApplication.instance().removeEventFilter(self)
        self.timer.stop()
        self._resize_layout_timer.stop()
        self._vis_timer.stop()
        self._vis_shift_anim.stop()
        self._bg_anim.stop()
        self._files_anim.stop()
        self._eq_anim.stop()
        self._card_anim.stop()
        self._settings_anim.stop()

        if self.isFullScreen():
            norm = self.normalGeometry()
            if norm.isValid() and norm.width() >= 860 and norm.height() >= 640:
                self.cfg["win_w"] = norm.width()
                self.cfg["win_h"] = norm.height()
                self.cfg["win_x"] = norm.x()
                self.cfg["win_y"] = norm.y()
        else:
            self.cfg["win_w"] = self.width()
            self.cfg["win_h"] = self.height()
            self.cfg["win_x"] = self.x()
            self.cfg["win_y"] = self.y()
        if self.player.is_playing() or self.player._has_source():
            cur_p = self.player._src_path
            if cur_p:
                self.cfg["last_song"] = cur_p
                self.cfg["play_position"] = self.player.position()
        elif 0 <= self.pos < len(self.order):
            self.cfg["last_song"] = self.queue[self.order[self.pos]]
            self.cfg["play_position"] = 0.0

        if hasattr(self, "diag_overlay"):
            self.diag_overlay.hide()
        if hasattr(self, "tag_editor"):
            self.tag_editor.hide()
        if getattr(self, "_tray", None) is not None:
            self._tray.hide()
        self.hide()
        self.flush_save()
        for worker, q_attr in (
            (self.indexer, "_q"),
            (self.thumbs, "_in_q"),
            (self.photo_fetcher, "_q"),
            (self.lyrics_fetcher, "_q"),
        ):
            try:
                worker._stop.set()
                q = getattr(worker, q_attr, None)
                if q is not None:
                    q.put(None if worker is not self.indexer else ("stop", None, False))
            except Exception:
                pass
        try:
            self.discord_rpc.stop()
        except Exception:
            pass
        try:
            self.db.close()
        except Exception:
            pass
        self.player.shutdown(timeout=0.35)
        if sys.platform == "win32":
            for attr in ("_hicon_small", "_hicon_big"):
                h = getattr(self, attr, None)
                if h:
                    try:
                        ctypes.windll.user32.DestroyIcon(h)
                    except Exception:
                        pass
                    setattr(self, attr, None)
        e.accept()
        if QApplication.instance() is not None:
            QApplication.instance().quit()


    def run_layout_test(self):
        """Cycle through key monitor resolutions and all drawer/visualizer combinations checking overlaps."""
        log = get_logger()
        sizes = ((1366, 768), (1536, 864), (1920, 1080), (1920, 1200), (2560, 1440))

        # Populate representative long strings so all stage labels & lyrics card are active
        self._full_title = "Symphony No. 9 in D Minor — Molto Vivace (2026 Hi-Res Remaster)"
        self._full_artist = "London Philharmonic Orchestra & Choir"
        self._full_album = "Beethoven: Complete Symphonies (Collector Edition)"
        self._file_spec = "FLAC · 24-bit · 96 kHz · 2840 kbps"
        self._sig_full_text = "FLAC 24-bit / 96 kHz \u203a RG -6.5 dB \u203a 32-bit Float DSP \u203a Exclusive 96 kHz (float32 in)"
        self.lyrics = [(0.5, "Oh-oh-oh-oh long repeated lyric line wrapping gracefully across card widths")]
        self.lyr_btn.show()
        self._layout_test_vis = False

        overlaps = []
        combos = 0
        for w_px, h_px in sizes:
            self.setFixedSize(w_px, h_px)
            for f_on in (False, True):
                for eq_on in (False, True):
                    for vis_on in (False, True):
                        for lyr_on in (False, True):
                            combos += 1
                            self._files_anim.stop()
                            self.files_panel.setFixedWidth(340 if f_on else 0)
                            self.files_panel.setVisible(f_on)
                            self._eq_anim.stop()
                            self.eq_panel.setFixedHeight(305 if eq_on else 0)
                            self.eq_panel.setVisible(eq_on)
                            self._card_anim.stop()
                            self.card.setFixedWidth(430 if lyr_on else 0)
                            self.card.setVisible(lyr_on)
                            self._layout_test_vis = vis_on
                            self._vis_active_layout = vis_on

                            QApplication.processEvents()
                            self._split_mode = False
                            self._layout_stage()
                            QApplication.processEvents()

                            stage_widgets = [
                                ("art", self.cover),
                                ("title", self.title_lbl),
                                ("artist", self.artist_lbl),
                                ("album", self.album_lbl),
                                ("meta", self.meta_lbl),
                                ("sig_pill", self.sig_pill),
                                ("shuf", self.shuf_btn),
                                ("prev", self.prev_btn),
                                ("play", self.play_btn),
                                ("next", self.next_btn),
                                ("loop", self.loop_btn),
                                ("t_now", self.t_now),
                                ("seek", self.seek),
                                ("t_total", self.t_total),
                            ]
                            vis_rects = [(n, wd.geometry()) for n, wd in stage_widgets if wd.isVisible()]
                            cw, ch = self.center_wrap.width(), self.center_wrap.height()
                            for i in range(len(vis_rects)):
                                n1, r1 = vis_rects[i]
                                if r1.left() < 0 or r1.top() < 0 or r1.right() >= cw or r1.bottom() >= ch:
                                    msg = f"OOB [{w_px}x{h_px} F={int(f_on)} E={int(eq_on)} V={int(vis_on)} L={int(lyr_on)}] {n1}={r1} center=({cw}x{ch})"
                                    overlaps.append(msg)
                                    log.warning(msg)
                                for j in range(i + 1, len(vis_rects)):
                                    n2, r2 = vis_rects[j]
                                    if r1.intersects(r2):
                                        msg = f"OVERLAP [{w_px}x{h_px} F={int(f_on)} E={int(eq_on)} V={int(vis_on)} L={int(lyr_on)}] {n1}={r1} x {n2}={r2}"
                                        overlaps.append(msg)
                                        log.warning(msg)

        summary = f"LAYOUT_TEST: {combos} combinations across {len(sizes)} sizes, overlaps={len(overlaps)}"
        log.info(summary)
        print(summary)
        return len(overlaps)


class LiquidGlassSplash(QWidget):
    """Futuristic liquid-glass HUD launch splash synced with the user's selected theme."""
    def __init__(self, theme_id="black_glass", app_icon=None):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.SplashScreen)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)
        self.setFixedSize(620, 340)
        if theme_id not in THEMES:
            theme_id = "black_glass"
        self._sp = THEMES[theme_id]
        self._acc = QColor(self._sp["default_accent"])
        self._icon = app_icon
        self._icon_pm = app_icon.pixmap(72, 72) if (app_icon and not app_icon.isNull()) else None
        self._phase = 0.0
        self._status = "Initializing audio core..."

        scr = QApplication.primaryScreen()
        if scr is not None:
            g = scr.availableGeometry()
            self.move(g.center().x() - self.width() // 2, g.center().y() - self.height() // 2)

        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_status(self, txt):
        self._status = txt
        self.update()

    def _tick(self):
        self._phase = (self._phase + 0.022) % 1.0
        self.update()

    def closeEvent(self, e):
        self._timer.stop()
        super().closeEvent(e)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        r = QRectF(8.0, 8.0, w - 16.0, h - 16.0)
        rad = 26.0
        sp = self._sp
        acc = self._acc

        # Outer ambient neon / glass shadow rim
        glow_c = QColor(acc); glow_c.setAlpha(38 if sp["neon"] else 22)
        p.setPen(QPen(glow_c, 6.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r, rad, rad)

        # Frosted theme chassis
        bg_c = QColor(*sp["panel"])
        bg_c.setAlpha(242 if sp["low"] else 232)
        p.setPen(QPen(QColor(*sp["panel_border"]), 1.2))
        p.setBrush(bg_c)
        p.drawRoundedRect(r, rad, rad)

        # Moving liquid glass specular sheen across chassis
        clip_path = QPainterPath()
        clip_path.addRoundedRect(r, rad, rad)
        p.save()
        p.setClipPath(clip_path)
        sheen_x = -w * 0.4 + (w * 1.8) * self._phase
        sheen = QLinearGradient(sheen_x, 0.0, sheen_x + w * 0.45, h)
        sheen.setColorAt(0.0, QColor(255, 255, 255, 0))
        sheen.setColorAt(0.5, QColor(255, 255, 255, 28 if not sp["is_dark"] else 18))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(r, QBrush(sheen))

        # Orbital techy rings & radial pulsing spectrum nodes
        cx, cy = w * 0.5, h * 0.40
        for rr, speed, span, lw, al in (
            (72.0, 1.0, 225, 2.4, 210),
            (58.0, -1.5, 175, 1.8, 155),
            (46.0, 2.1, 130, 1.4, 120),
        ):
            arc_r = QRectF(cx - rr, cy - rr, rr * 2.0, rr * 2.0)
            p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 34), lw))
            p.drawEllipse(arc_r)
            deg = (self._phase * 360.0 * speed) % 360.0
            rc = QColor(acc); rc.setAlpha(al)
            p.setPen(QPen(rc, lw, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(arc_r, int(deg * 16), int(span * 16))

        nodes = 24
        for i in range(nodes):
            ang = (i / float(nodes)) * math.tau
            bar_v = 0.35 + 0.65 * abs(math.sin(self._phase * math.tau * 2.0 + i * 0.55))
            r0 = 78.0
            r1 = r0 + 4.0 + 10.0 * bar_v
            c = QColor(acc); c.setAlpha(int(85 + 135 * bar_v))
            p.setPen(QPen(c, 2.2, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(
                QPointF(cx + r0 * math.cos(ang), cy + r0 * math.sin(ang)),
                QPointF(cx + r1 * math.cos(ang), cy + r1 * math.sin(ang)),
            )

        if self._icon_pm is not None and not self._icon_pm.isNull():
            p.drawPixmap(int(cx - 30), int(cy - 30), 60, 60, self._icon_pm)
        p.restore()

        txt_col = QColor(sp["text"])
        mut_col = QColor(sp["text_muted"])
        p.setPen(txt_col)
        p.setFont(QFont("Segoe UI", 17, QFont.Bold))
        p.drawText(QRectF(24.0, h * 0.66, w - 48.0, 28.0), Qt.AlignCenter, "EQ Player")
        p.setPen(QColor(acc))
        p.setFont(QFont("Segoe UI", 10, QFont.DemiBold))
        p.drawText(QRectF(24.0, h * 0.745, w - 48.0, 20.0), Qt.AlignCenter, f"v{__version__}  ·  {PUBLISHER}")
        p.setPen(mut_col)
        p.setFont(QFont("Segoe UI", 10))
        p.drawText(QRectF(24.0, h * 0.825, w - 48.0, 22.0), Qt.AlignCenter, self._status)
        p.end()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    init_logging(__version__)
    layout_test_mode = ("--layout-test" in sys.argv)
    start_minimized = ("--minimized" in sys.argv)
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setOrganizationName(PUBLISHER)
    app.setOrganizationDomain("pokemonarmy360.local")
    app.setApplicationName("EQ Player")
    app.setApplicationVersion(__version__)

    # Single-instance guard: double-clicking the app while it's running/in tray restores the existing window.
    _SINGLE_INSTANCE_KEY = "Pokemonarmy360_EQPlayer_SingleInstance_v5"
    _ipc_server = None
    if not layout_test_mode:
        _probe = QLocalSocket()
        _probe.connectToServer(_SINGLE_INSTANCE_KEY)
        if _probe.waitForConnected(250):
            _probe.write(b"ACTIVATE\n")
            _probe.flush()
            _probe.waitForBytesWritten(250)
            _probe.disconnectFromServer()
            sys.exit(0)
        _probe.abort()
        QLocalServer.removeServer(_SINGLE_INSTANCE_KEY)
        _ipc_server = QLocalServer()
        if not _ipc_server.listen(_SINGLE_INSTANCE_KEY):
            _ipc_server = None

    app_icon, _ = build_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    splash = None
    if not layout_test_mode and not start_minimized:
        boot_theme = "black_glass"
        try:
            boot_theme = load_settings().get("theme", "black_glass")
        except Exception:
            pass
        splash = LiquidGlassSplash(boot_theme, app_icon=app_icon)
        splash.show()
        app.processEvents()

    w = Window()
    if not app_icon.isNull():
        w.setWindowIcon(app_icon)
    if splash is not None:
        splash.set_status("Preparing liquid-glass workspace...")
        t_wait = time.monotonic() + 0.55
        while time.monotonic() < t_wait:
            app.processEvents()
            time.sleep(0.02)
        splash.close()
        splash.deleteLater()
    if start_minimized and getattr(w, "_tray", None) is not None:
        w._in_tray = True
        w.hide()
    else:
        w.show()
    if layout_test_mode:
        ov = w.run_layout_test()
        w.close()
        sys.exit(0 if ov == 0 else 1)

    if _ipc_server is not None:
        def _on_second_instance():
            while _ipc_server.hasPendingConnections():
                sock = _ipc_server.nextPendingConnection()
                if sock is None:
                    continue
                sock.waitForReadyRead(200)
                sock.readAll()
                sock.disconnectFromServer()
                sock.deleteLater()
            w._restore_from_tray()
        _ipc_server.newConnection.connect(_on_second_instance)
        app.aboutToQuit.connect(_ipc_server.close)

    QTimer.singleShot(80, w.player.start_background_probe)
    sys.exit(app.exec())
