import io
import os
import re
import sys
import json
import math
import ctypes
import ctypes.wintypes
import random
import threading
import numpy as np
from PIL import Image, ImageFilter, ImageEnhance
Image.init()  # pre-load image plugins before Shiboken hooks __import__
from mutagen import File as MutagenFile

# Import audio_engine (pedalboard, sounddevice, soundfile, miniaudio, soxr) BEFORE PySide6
from audio_engine import (
    Player, Source, output_devices, has_wasapi_support, HAS_SOXR,
)

from PySide6.QtCore import (
    Qt, QAbstractNativeEventFilter, QEvent, QTimer, QPropertyAnimation,
    QEasingCurve, QRectF, QRect, QPointF, QPoint, QSize, Property,
)
from PySide6.QtGui import (
    QPixmap, QImage, QIcon, QPainter, QColor, QPen, QBrush, QFont,
    QPolygonF, QPainterPath, QRadialGradient, QKeySequence,
    QShortcut, QFontMetrics, QLinearGradient, QTextLayout,
)
from PySide6.QtWidgets import (
    QApplication, QWidget, QLabel, QPushButton, QSlider,
    QVBoxLayout, QHBoxLayout, QListWidget, QListWidgetItem,
    QComboBox, QCheckBox, QFileDialog, QFrame, QLineEdit,
    QAbstractItemView, QSizePolicy, QStackedWidget,
)

__author__ = "Pokemonarmy360"
__publisher__ = "Pokemonarmy360"
__version__ = "4.6.0"

APP = "EQPlayer"              # same folder as V3/V4, so settings carry over
PUBLISHER = "Pokemonarmy360"
APP_USER_MODEL_ID = "Pokemonarmy360.EQPlayer.4.6"
ACCENT = "#1DB9C3"
EXTS = (".flac", ".mp3", ".wav", ".ogg", ".m4a", ".aac", ".mp4", ".opus")
Q_NORMAL, Q_ADV = 1.4, 4.3

BANDS_NORMAL = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
BANDS_ADV = [
    20, 25, 31, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500,
    630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300,
    8000, 10000, 12500, 16000, 20000,
]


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
    if icon.isNull():
        icon = QIcon(ico_path)
    return icon, ico_path


# ---------------------------------------------------------------- settings
def data_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    p = os.path.join(base, APP)
    try:
        os.makedirs(p, exist_ok=True)
    except Exception:
        p = os.path.join(os.path.expanduser("~"), APP)
        try:
            os.makedirs(p, exist_ok=True)
        except Exception:
            pass
    return p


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


def load_settings():
    base = {
        "mode": "normal", "pre": 0.0, "normal": [0.0] * 10, "adv": [0.0] * 31,
        "bass": 0.0, "treble": 0.0, "stereo": 100.0, "balance": 0.0,
        "tempo": 1.0, "volume": 100, "replaygain": "off",
        "wasapi_exclusive": False, "media_keys": True,
        "limiter_on": True, "limiter_db": -1.0,
        "visualizer": False, "presets": {}, "device": "System default",
        "folder": "", "shuffle": False, "loop": "off",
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
    if len(base.get("normal", [])) != 10:
        base["normal"] = [0.0] * 10
    if len(base.get("adv", [])) != 31:
        base["adv"] = [0.0] * 31
    if base.get("loop") not in ("off", "one", "all"):
        base["loop"] = "off"
    if base.get("replaygain") not in ("off", "track", "album"):
        base["replaygain"] = "off"
    try:
        base["volume"] = max(0, min(100, int(round(float(base.get("volume", 100))))))
    except Exception:
        base["volume"] = 100
    base["wasapi_exclusive"] = bool(base.get("wasapi_exclusive", False))
    base["media_keys"] = bool(base.get("media_keys", True))
    return base


def save_settings(s):
    try:
        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
    except Exception:
        pass


# -------------------------------------------------------------- tags/lyrics/RG/AutoEQ
LRC = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
WORD_LRC = re.compile(r"<\d+:\d+(?:\.\d+)?>")
_RG_DB_RE = re.compile(r"([+-]?\d+(?:[.,]\d+)?)")
_FILTER_RE = re.compile(r"^\s*Filter(?:\s+\d+)?\s*:", re.IGNORECASE | re.MULTILINE)
_GRAPHEQ_RE = re.compile(r"GraphicEQ\s*:\s*(.+)", re.IGNORECASE | re.DOTALL)


def parse_lyrics(text):
    """Return (lines, is_synced). Supports timed LRC and plain unsynced lyrics."""
    if not text or not text.strip():
        return [], False
    synced = []
    for raw in text.splitlines():
        stamps = LRC.findall(raw)
        line = WORD_LRC.sub("", LRC.sub("", raw)).strip()
        for m, s in stamps:
            synced.append((int(m) * 60 + float(s), line))
    if synced:
        synced.sort(key=lambda x: x[0])
        return synced, True
    plain = [(None, ln.strip()) for ln in text.splitlines() if ln.strip()]
    return plain, False


def _tag_text(v):
    if isinstance(v, list):
        v = v[0] if v else ""
    if hasattr(v, "text"):
        v = v.text[0] if v.text else ""
    return str(v)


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

            def prefix(*names):
                for n in names:
                    for k in tags.keys():
                        if str(k).lower().startswith(n.lower()):
                            return _tag_text(tags[k])
                return ""

            title = exact("title", "TIT2", "\xa9nam") or title
            artist = exact("artist", "TPE1", "\xa9ART")
            album = exact("album", "TALB", "\xa9alb")
            lyrics = (exact("syncedlyrics", "lyrics", "unsyncedlyrics", "\xa9lyr")
                      or prefix("USLT", "SYLT"))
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
    lrc_path = os.path.splitext(path)[0] + ".lrc"
    if os.path.exists(lrc_path):
        try:
            with open(lrc_path, "r", encoding="utf-8", errors="ignore") as f:
                lyrics = f.read()
        except Exception:
            pass
    parsed, is_synced = parse_lyrics(lyrics)
    return title, artist, album, art, parsed, is_synced, bits, bitrate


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


def parse_autoeq_text(raw_text):
    if not raw_text or not raw_text.strip():
        raise ValueError("The selected AutoEQ file is empty.")
    m = _GRAPHEQ_RE.search(raw_text)
    if not m:
        if _FILTER_RE.search(raw_text):
            raise ValueError(
                "Parametric 'Filter:' AutoEQ files are not supported yet. "
                "Please export Equalizer APO GraphicEQ (.txt) format."
            )
        raise ValueError("Could not find a 'GraphicEQ:' curve in this file.")

    body = m.group(1).splitlines()[0]
    pairs = []
    for seg in body.split(";"):
        toks = seg.strip().split()
        if len(toks) < 2:
            continue
        try:
            freq = float(toks[0].replace(",", "."))
            db = float(toks[1].replace(",", "."))
            if freq > 0:
                pairs.append((freq, db))
        except ValueError:
            continue
    if len(pairs) < 2:
        raise ValueError("GraphicEQ line did not contain enough valid frequency/gain pairs.")

    pairs.sort(key=lambda x: x[0])
    src_f = np.array([p[0] for p in pairs], dtype=np.float64)
    src_g = np.array([p[1] for p in pairs], dtype=np.float64)
    raw_interp = np.interp(np.log10(BANDS_ADV), np.log10(src_f), src_g)
    clamped = bool(np.any((raw_interp > 12.0) | (raw_interp < -12.0)))
    bands = [round(float(max(-12.0, min(12.0, v))), 1) for v in raw_interp]
    preamp = max(-12.0, min(0.0, round(-max(0.0, max(bands)), 1)))
    return {"bands": bands, "preamp": preamp, "clamped": clamped}


def parse_autoeq_file(path):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return parse_autoeq_text(f.read())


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


def blurred_background(img, w, h):
    small = img.convert("RGB").resize((160, 160)).filter(ImageFilter.GaussianBlur(14))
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
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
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
        p.setBrush(QColor(14, 18, 24, 215))
        p.setPen(QPen(QColor(29, 185, 195, 130), 1.0))
        p.drawRoundedRect(r, r.height() / 2.0, r.height() / 2.0)
        p.setPen(QColor("#eef4f8"))
        f = QFont("Segoe UI", 11)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.drawText(r, Qt.AlignCenter, self._text)
        p.end()


# ------------------------------------------------------- liquid glass panel
class GlassPanel(QFrame):
    """Frosted liquid-glass container with specular highlight & luminous rim."""
    def __init__(self, radius=18, tint=None, solid=False, parent=None):
        super().__init__(parent)
        self._radius = radius
        self._solid = solid
        self._tint = QColor(tint) if tint else QColor(ACCENT)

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

        body = QLinearGradient(r.topLeft(), r.bottomRight())
        if self._solid:
            body.setColorAt(0.0, QColor(20, 24, 30, 240))
            body.setColorAt(1.0, QColor(12, 15, 20, 246))
        else:
            body.setColorAt(0.0, QColor(18, 22, 28, 168))
            body.setColorAt(0.55, QColor(12, 15, 20, 150))
            body.setColorAt(1.0, QColor(10, 12, 16, 174))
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

        tcol = QColor(self._tint)
        tcol.setAlpha(18)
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

        if dual:
            outer_r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            outer_rad = outer_r.height() * 0.5
            cap_grad = QLinearGradient(outer_r.topLeft(), outer_r.bottomLeft())
            cap_grad.setColorAt(0.0, QColor(255, 255, 255, 24 if self._hovered else 18))
            cap_grad.setColorAt(1.0, QColor(255, 255, 255, 10))
            p.setBrush(QBrush(cap_grad))
            p.setPen(QPen(QColor(255, 255, 255, 58 if self._hovered else 40), 1.0))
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

        # Glowing album-accent cross-fade behind/inside track
        acc = self._accent
        if t > 0.02:
            glow = QRadialGradient(track.center(), track.width() * 0.72)
            gc0 = QColor(acc.red(), acc.green(), acc.blue(), int(72 * t))
            gc1 = QColor(acc.red(), acc.green(), acc.blue(), 0)
            glow.setColorAt(0.0, gc0)
            glow.setColorAt(1.0, gc1)
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(glow))
            p.drawRoundedRect(track.adjusted(-3, -3, 3, 3), rad + 3, rad + 3)

        off_bg = QColor(255, 255, 255, 36 if self._hovered else 28)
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

        # Specular top/outer glass rim border on track
        rim = QLinearGradient(track.topLeft(), track.bottomLeft())
        rim.setColorAt(0.0, QColor(255, 255, 255, int(65 + 45 * t)))
        rim.setColorAt(1.0, QColor(255, 255, 255, 26))
        p.setPen(QPen(QBrush(rim), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(track, rad, rad)

        # Morphing glass thumb (squish / pill stretch mid-slide + OutBack overshoot)
        margin = 2.5
        thumb_d = track.height() - 2.0 * margin
        stretch = math.sin(t * math.pi)
        thumb_w = thumb_d * (1.0 + 0.34 * stretch)
        min_cx = track.left() + margin + thumb_d * 0.5
        max_cx = track.right() - margin - thumb_d * 0.5
        raw_cx = min_cx + (max_cx - min_cx) * self._pos
        thumb_x = max(track.left() + 1.2, min(track.right() - 1.2 - thumb_w, raw_cx - thumb_w * 0.5))
        thumb_rect = QRectF(thumb_x, track.top() + margin, thumb_w, thumb_d)
        thumb_rad = thumb_d * 0.5

        # Soft drop shadow under thumb
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 56))
        p.drawRoundedRect(thumb_rect.translated(0.0, 1.3), thumb_rad, thumb_rad)
        p.setBrush(QColor(0, 0, 0, 28))
        p.drawRoundedRect(thumb_rect.adjusted(-0.6, 0.5, 0.6, 2.0), thumb_rad + 0.5, thumb_rad + 0.5)

        # Glass thumb body with subtle inner glass highlight
        tg = QLinearGradient(thumb_rect.topLeft(), thumb_rect.bottomLeft())
        tg.setColorAt(0.0, QColor(255, 255, 255, 252))
        tg.setColorAt(0.55, QColor(242, 247, 251, 244))
        tg.setColorAt(1.0, QColor(216, 226, 234, 232))
        p.setBrush(QBrush(tg))
        p.setPen(QPen(QColor(255, 255, 255, 210), 0.8))
        p.drawRoundedRect(thumb_rect, thumb_rad, thumb_rad)

        # Inner top specular crescent highlight
        inner = thumb_rect.adjusted(2.2, 1.5, -2.2, -thumb_d * 0.48)
        if inner.width() > 2.0 and inner.height() > 1.0:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 130))
            p.drawRoundedRect(inner, inner.height() * 0.5, inner.height() * 0.5)

        # Label painting
        if dual:
            f = QFont(self.font())
            f.setPixelSize(12)
            # Normal label (highlighted when t < 0.5)
            f.setWeight(QFont.Bold if t < 0.5 else QFont.Medium)
            p.setFont(f)
            norm_a = int(145 + 110 * (1.0 - t))
            p.setPen(QColor(242, 248, 252, norm_a))
            left_rect = QRectF(10.0, 0.0, lw + 2.0, self.height())
            p.drawText(left_rect, Qt.AlignVCenter | Qt.AlignLeft, self._left_label)

            # Pro label (highlighted & accent-glowing when t >= 0.5)
            f.setWeight(QFont.Bold if t >= 0.5 else QFont.Medium)
            p.setFont(f)
            pro_r = int(176 + (min(255, acc.red() + 95) - 176) * t)
            pro_g = int(186 + (min(255, acc.green() + 95) - 186) * t)
            pro_b = int(196 + (min(255, acc.blue() + 95) - 196) * t)
            pro_a = int(145 + 110 * t)
            p.setPen(QColor(pro_r, pro_g, pro_b, pro_a))
            right_rect = QRectF(track.right() + 7.0, 0.0, self.width() - track.right() - 15.0, self.height())
            p.drawText(right_rect, Qt.AlignVCenter | Qt.AlignLeft, self._right_label)
        else:
            lbl = self.text().strip()
            if lbl:
                p.setFont(self.font())
                a = int(206 + 49 * max(t, 0.4 if self._hovered else 0.0))
                p.setPen(QColor(237, 242, 247, a))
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

        p.setPen(QPen(QColor(255, 255, 255, 36), 4.0, Qt.SolidLine, Qt.RoundCap))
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
            p.setPen(QPen(QColor(ACCENT), 4.2, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(arc_r, int(round(a0)), int(round(da)))

        cap_r = QRectF(pad + 8, pad + 8, s - 2 * (pad + 8), s - 2 * (pad + 8))
        cap_grad = QLinearGradient(cap_r.topLeft(), cap_r.bottomRight())
        cap_grad.setColorAt(0.0, QColor(42, 48, 58, 220))
        cap_grad.setColorAt(1.0, QColor(18, 22, 28, 240))
        p.setBrush(QBrush(cap_grad))
        p.setPen(QPen(QColor(255, 255, 255, 78 if self.dial._hover else 42), 1.1))
        p.drawEllipse(cap_r)

        ang_deg = 225.0 - 270.0 * frac
        rad = np.deg2rad(ang_deg)
        r_in = (cap_r.width() / 2.0) * 0.35
        r_out = (cap_r.width() / 2.0) * 0.78
        p1 = QPointF(cx + r_in * np.cos(rad), cy - r_in * np.sin(rad))
        p2 = QPointF(cx + r_out * np.cos(rad), cy - r_out * np.sin(rad))
        p.setPen(QPen(QColor(ACCENT if abs(self.dial.value - self.dial.default) > 1e-4 else "#eef3f7"),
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
        self.setFixedSize(size, size)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)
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

    def set_sub_mode(self, mode):
        self.sub_mode = mode
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        inset = 2.0 - 1.2 * self._hover if self.accent else 1.5 - 0.5 * self._hover
        r = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        cx, cy, s = r.center().x(), r.center().y(), min(r.width(), r.height())

        if self.accent:
            base = QColor(ACCENT)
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
            glow_alpha = int((68 if self.active else 40) + 45 * self._hover)
            g = QRadialGradient(QPointF(cx, cy), s * 0.56)
            gc = QColor(ACCENT if self.active else "#e8f2f5")
            gc.setAlpha(glow_alpha)
            g.setColorAt(0.0, gc)
            gc2 = QColor(gc)
            gc2.setAlpha(0)
            g.setColorAt(1.0, gc2)
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(g))
            p.drawEllipse(r)
            if self._hover > 0.05 or self.active:
                p.setBrush(QColor(255, 255, 255, int(18 * self._hover + (22 if self.active else 0))))
                p.setPen(QPen(QColor(29, 185, 195, int(125 if self.active else 55 * self._hover)), 1.0))
                p.drawEllipse(r)
        else:
            alpha = int((65 if self.active else 26) + 34 * self._hover)
            p.setBrush(QColor(255, 255, 255, alpha))
            p.setPen(QPen(QColor(255, 255, 255, int(28 + 42 * self._hover)), 1.0))
            p.drawEllipse(r)

        if self.accent:
            col = QColor(8, 12, 14)
        elif self.active:
            col = QColor(ACCENT)
        else:
            col = QColor(235, 240, 245, int(190 + 65 * self._hover))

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
        elif self.kind == "loop":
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
        p.end()


# ------------------------------------------------------------ glow widget
class CoverGlow(QWidget):
    """Pre-rendered rounded album art & radial glow for low CPU usage."""
    ART = 244
    PAD = 72

    def __init__(self, parent=None):
        super().__init__(parent)
        n = self.ART + self.PAD * 2
        self.setFixedSize(n, n)
        self.pix = None
        self.prev_pix = None
        self.color = QColor(ACCENT)
        self._glow_pix = self._render_glow(self.color)
        self._fade = 1.0

        self._fade_anim = QPropertyAnimation(self, b"coverFade", self)
        self._fade_anim.setDuration(360)
        self._fade_anim.setEasingCurve(QEasingCurve.OutCubic)

    def _render_glow(self, color):
        n = self.width()
        pm = QPixmap(n, n)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        c = QPointF(n / 2, n / 2)
        g = QRadialGradient(c, n / 2)
        for pos, a in ((0.0, 165), (0.45, 122), (0.65, 68), (0.82, 24), (1.0, 0)):
            col = QColor(color)
            col.setAlpha(a)
            g.setColorAt(pos, col)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(g))
        p.drawRect(0, 0, n, n)
        p.end()
        return pm

    def _round_cover(self, img):
        raw = pil_to_pixmap(img.convert("RGB").resize((self.ART, self.ART), Image.LANCZOS))
        out = QPixmap(self.ART, self.ART)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, self.ART, self.ART), 18, 18)
        p.setClipPath(path)
        p.drawPixmap(0, 0, raw)
        sheen = QLinearGradient(0, 0, 0, self.ART * 0.35)
        sheen.setColorAt(0.0, QColor(255, 255, 255, 28))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(0, 0, self.ART, int(self.ART * 0.35), QBrush(sheen))
        p.setClipping(False)
        p.setPen(QPen(QColor(255, 255, 255, 48), 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.ART - 1, self.ART - 1), 18, 18)
        p.end()
        return out

    def get_fade(self):
        return self._fade

    def set_fade(self, v):
        self._fade = v
        self.update()

    coverFade = Property(float, get_fade, set_fade)

    def set_cover(self, img, color):
        self.prev_pix = self.pix
        self.pix = self._round_cover(img) if img else None
        self.color = QColor(*color) if color else QColor(ACCENT)
        self._glow_pix = self._render_glow(self.color)
        self._fade_anim.stop()
        self._fade = 0.0
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.start()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.drawPixmap(0, 0, self._glow_pix)
        r = QRectF(self.PAD, self.PAD, self.ART, self.ART)
        if not self.pix:
            p.setRenderHint(QPainter.Antialiasing)
            p.setOpacity(self._fade)
            p.setBrush(QColor(255, 255, 255, 20))
            p.setPen(QPen(QColor(255, 255, 255, 42), 1.0))
            p.drawRoundedRect(r, 18, 18)
            p.setPen(QColor(255, 255, 255, 70))
            p.setFont(QFont("Segoe UI", 34))
            p.drawText(r, Qt.AlignCenter, "\u266b")
        if self.prev_pix and self._fade < 1.0:
            p.setOpacity(1.0 - self._fade)
            p.drawPixmap(self.PAD, self.PAD, self.prev_pix)
        if self.pix:
            p.setOpacity(self._fade)
            p.drawPixmap(self.PAD, self.PAD, self.pix)
        p.end()


# ----------------------------------------------------------- LyricsBlossom-style view
class LyricsBlossomCard(QWidget):
    """Floating borderless LyricsBlossom-inspired view with wrapped non-clipping lines."""
    def __init__(self, on_seek_ts=None, parent=None):
        super().__init__(parent)
        self.on_seek_ts = on_seek_ts
        self.lines = []
        self.synced = True
        self.idx = -1
        self.line_progress = 0.0
        self.scroll_y = 0.0
        self._t = 1.0
        self._hit_boxes = []
        self._blur_cache = {}
        self.setCursor(Qt.PointingHandCursor)

        self.anim = QPropertyAnimation(self, b"glide", self)
        self.anim.setDuration(380)
        self.anim.setEasingCurve(QEasingCurve.InOutCubic)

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
        key = (k, int(text_w))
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
        qp.setPen(QColor(255, 255, 255, 235))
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

        p.save()
        p.setPen(QColor(255, 255, 255, 110))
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
            p.setClipRect(QRectF(x0 - 2.0, top_y + r.top() - 4.0, cut_w + 4.0, r.height() + 8.0))
            p.setPen(QColor(255, 255, 255, 250))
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

        if not self.synced:
            font = QFont("Segoe UI", 1)
            font.setPixelSize(19)
            font.setWeight(QFont.DemiBold)
            p.setFont(font)
            p.setPen(QColor(255, 255, 255, 225))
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
        ease = self._t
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


# ------------------------------------------------------------- main window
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

        self.setMinimumSize(980, 740)
        self._restore_geometry()

        self.player = Player(BANDS_NORMAL, Q_NORMAL)
        self.devices = output_devices()
        self.queue, self.order, self.pos = [], [], -1
        self.lyrics = []
        self.lyrics_synced = True
        self.seeking = False

        self._eq_dirty_normal = False
        self._eq_dirty_adv = False
        self._eq_page = 0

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
        self._vis_timer = QTimer(self)
        self._vis_timer.timeout.connect(self._vis_tick)

        self.cover_color = None
        self.sliders = []
        self._full_title = "No track loaded"
        self._full_artist = "Open Files to add music"
        self._full_album = ""
        self._file_spec = ""
        self._last_tag_bits = None
        self._predecode_target = None
        self._predecode_lock = threading.Lock()

        self.setStyleSheet(f"""
            QWidget {{ color: #edf1f5; font-family: 'Segoe UI'; font-size: 13px; }}
            QPushButton {{ background: rgba(255,255,255,22); border: 1px solid rgba(255,255,255,34);
                           border-radius: 10px; padding: 7px 12px; }}
            QPushButton:hover {{ background: rgba(255,255,255,44); border-color: rgba(255,255,255,62); }}
            QPushButton:pressed {{ background: rgba(255,255,255,18); }}
            QPushButton#accent {{ background: {ACCENT}; color: #070b0d; font-weight: bold; border: 1px solid rgba(255,255,255,80); }}
            QPushButton#accent:hover {{ background: #41d4de; }}
            QPushButton#tab {{ background: rgba(255,255,255,14); border: 1px solid rgba(255,255,255,24);
                               border-radius: 9px; padding: 5px 14px; font-size: 12px; color: #b8c2cc; }}
            QPushButton#tab[active="true"] {{ background: rgba(29,185,195,55); border-color: {ACCENT}; color: #eef8fa; font-weight: 700; }}
            QPushButton#val {{ background: transparent; border: none; padding: 2px 6px; font-size: 11px; color: #c6ccd3; }}
            QPushButton#val:hover {{ background: rgba(255,255,255,36); border-radius: 5px; }}
            QLineEdit#inlineVal {{ background: rgba(8,12,16,210); border: 1px solid {ACCENT};
                                   border-radius: 5px; padding: 1px 4px; font-size: 11px; color: #eef2f6; }}
            QLineEdit#search {{ background: rgba(8,12,16,130); border: 1px solid rgba(255,255,255,36);
                                border-radius: 11px; padding: 7px 12px; color: #eef2f6;
                                selection-background-color: {ACCENT}; selection-color: #080c0e; }}
            QLineEdit#search:focus {{ border-color: {ACCENT}; background: rgba(8,12,16,175); }}
            QListWidget {{ background: rgba(8,12,16,95); border: 1px solid rgba(255,255,255,24);
                           border-radius: 12px; padding: 6px; outline: 0; }}
            QListWidget::item {{ padding: 7px 10px; border-radius: 8px; margin: 1px 0; }}
            QListWidget::item:hover {{ background: rgba(255,255,255,24); }}
            QListWidget::item:selected {{ background: rgba(29,185,195,78); color: #8af4fa; font-weight: 600; }}
            QScrollBar:vertical {{ background: transparent; width: 7px; margin: 4px 2px; }}
            QScrollBar::handle:vertical {{ background: rgba(255,255,255,45); border-radius: 3px; min-height: 24px; }}
            QScrollBar::handle:vertical:hover {{ background: rgba(255,255,255,85); }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
            QComboBox {{ background: rgba(255,255,255,24); border: 1px solid rgba(255,255,255,32);
                         border-radius: 10px; padding: 6px 10px; }}
            QComboBox:hover {{ background: rgba(255,255,255,38); }}
            QComboBox QAbstractItemView {{ background: #14181e; border: 1px solid rgba(255,255,255,40);
                                           selection-background-color: {ACCENT}; selection-color: black; }}
            QSlider::groove:vertical {{ background: rgba(255,255,255,40); width: 4px; border-radius: 2px; }}
            QSlider::sub-page:vertical {{ background: rgba(255,255,255,40); border-radius: 2px; }}
            QSlider::add-page:vertical {{ background: {ACCENT}; border-radius: 2px; }}
            QSlider::handle:vertical {{ background: {ACCENT}; height: 14px; width: 14px;
                                        margin: 0 -5px; border-radius: 7px; }}
            QSlider::handle:vertical:hover {{ background: #64e7f0; }}
            QSlider::groove:horizontal {{ background: rgba(255,255,255,40); height: 4px; border-radius: 2px; }}
            QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
            QSlider::handle:horizontal {{ background: {ACCENT}; width: 14px; margin: -5px 0; border-radius: 7px; }}
            QSlider::handle:horizontal:hover {{ background: #64e7f0; }}
        """)

        self.build_ui()
        self.fill_presets()
        self.apply_mode(self.cfg["mode"])
        self.apply_fx_from_cfg()
        self.player.set_volume(self.cfg.get("volume", 100))
        self.restore_device()
        self.player.wasapi_exclusive = bool(self.cfg.get("wasapi_exclusive", False))
        self._sync_wasapi_controls()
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

        if self.cfg.get("folder") and os.path.isdir(self.cfg["folder"]):
            self.load_folder(self.cfg["folder"], autoplay=False)
        self._restore_last_session()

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
        w = max(980, int(self.cfg.get("win_w") or 1240))
        h = max(740, int(self.cfg.get("win_h") or 880))
        self.resize(w, h)
        x, y = self.cfg.get("win_x"), self.cfg.get("win_y")
        if isinstance(x, int) and isinstance(y, int):
            for scr in QApplication.screens():
                if scr.availableGeometry().intersects(self.frameGeometry().translated(x - self.x(), y - self.y())):
                    self.move(x, y)
                    break

    def _restore_last_session(self):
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
        if hasattr(self, "mid_lay"):
            self.mid_lay.setContentsMargins(8, 0, 8, max(0, self._vis_shift))
            self._position_vol_pill()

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

        middle = QHBoxLayout()
        middle.setSpacing(16)

        self.files_panel = GlassPanel(radius=18)
        self.files_panel.setFixedWidth(0)
        self.files_panel.hide()
        fl = QVBoxLayout(self.files_panel)
        fl.setContentsMargins(12, 12, 12, 12)
        fl.setSpacing(10)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_box = QLineEdit()
        self.search_box.setObjectName("search")
        self.search_box.setPlaceholderText("Search songs... (Ctrl+F)")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.textChanged.connect(self.filter_list)
        self.search_box.returnPressed.connect(lambda: self.setFocus())
        search_row.addWidget(self.search_box, 1)

        self.count_lbl = QLabel("0 tracks")
        self.count_lbl.setStyleSheet("color: #9ba4ae; font-size: 11px; background: transparent;")
        search_row.addWidget(self.count_lbl)
        fl.addLayout(search_row)

        self.list = QListWidget()
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.itemClicked.connect(self.on_item_clicked)
        fl.addWidget(self.list, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        for text, fn, acc in (("Add Songs", self.add_songs, True),
                              ("Open Folder", self.open_folder, True),
                              ("Clear", self.clear, False)):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            if acc:
                b.setObjectName("accent")
            b.clicked.connect(fn)
            btn_row.addWidget(b)
        fl.addLayout(btn_row)
        middle.addWidget(self.files_panel)

        self._files_anim = QPropertyAnimation(self.files_panel, b"drawerWidth", self)
        self._files_anim.setDuration(240)
        self._files_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._files_anim.finished.connect(self._on_files_anim_done)

        self.center_wrap = QWidget()
        self.mid_lay = QVBoxLayout(self.center_wrap)
        mid = self.mid_lay
        mid.setContentsMargins(8, 0, 8, 0)
        mid.setSpacing(5)
        mid.addStretch(1)

        self.cover = CoverGlow()
        mid.addWidget(self.cover, 0, Qt.AlignHCenter)
        self.vol_pill = VolumePill(self.center_wrap)

        self.title_lbl = QLabel(self._full_title)
        self.title_lbl.setAlignment(Qt.AlignCenter)
        self.title_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.title_lbl.setStyleSheet("font-size: 24px; font-weight: 700; background: transparent;")

        self.artist_lbl = QLabel(self._full_artist)
        self.artist_lbl.setAlignment(Qt.AlignCenter)
        self.artist_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.artist_lbl.setStyleSheet("color: #b8bdc4; font-size: 14px; background: transparent;")

        self.album_lbl = QLabel("")
        self.album_lbl.setAlignment(Qt.AlignCenter)
        self.album_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.album_lbl.setStyleSheet(f"color: {ACCENT}; font-size: 12px; background: transparent;")

        self.meta_lbl = QLabel("")
        self.meta_lbl.setAlignment(Qt.AlignCenter)
        self.meta_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.meta_lbl.setStyleSheet("color: #9ba5b0; font-size: 12px; letter-spacing: 0.4px; background: transparent;")

        for w in (self.title_lbl, self.artist_lbl, self.album_lbl, self.meta_lbl):
            mid.addWidget(w)

        self.sig_pill = QLabel("")
        self.sig_pill.setAlignment(Qt.AlignCenter)
        self.sig_pill.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self.sig_pill.setStyleSheet(
            "color: #b4dce0; font-size: 11px; padding: 3px 11px; "
            "background: rgba(255,255,255,14); border: 1px solid rgba(255,255,255,30); border-radius: 10px;"
        )
        self.sig_pill.hide()
        mid.addWidget(self.sig_pill, 0, Qt.AlignHCenter)

        mid.addSpacing(10)
        tr = QHBoxLayout()
        tr.setSpacing(10)
        tr.addStretch(1)
        self.shuf_btn = IconButton("shuffle", 38, bare=True)
        self.shuf_btn.setToolTip("Shuffle")
        self.shuf_btn.clicked.connect(self.toggle_shuffle)

        self.prev_btn = IconButton("prev", 46)
        self.prev_btn.clicked.connect(self.prev_track)

        self.play_btn = IconButton("play", 58, accent=True)
        self.play_btn.clicked.connect(self.toggle_play)

        self.next_btn = IconButton("next", 46)
        self.next_btn.clicked.connect(self.next_track)

        self.loop_btn = IconButton("loop", 38, bare=True)
        self.loop_btn.clicked.connect(self.cycle_loop)

        for b in (self.shuf_btn, self.prev_btn, self.play_btn, self.next_btn, self.loop_btn):
            tr.addWidget(b)
        tr.addStretch(1)
        mid.addLayout(tr)

        sk = QHBoxLayout()
        sk.setSpacing(10)
        self.t_now = QLabel("0:00")
        self.t_total = QLabel("0:00")
        for lbl in (self.t_now, self.t_total):
            lbl.setStyleSheet("color: #aeb4bb; font-size: 11px; background: transparent;")
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setFocusPolicy(Qt.NoFocus)
        self.seek.setRange(0, 1000)
        self.seek.setMaximumWidth(560)
        self.seek.sliderPressed.connect(lambda: setattr(self, "seeking", True))
        self.seek.sliderMoved.connect(lambda v: self.t_now.setText(fmt(v / 1000 * self.player.duration())))
        self.seek.sliderReleased.connect(self.on_seek_release)
        sk.addStretch(1)
        sk.addWidget(self.t_now)
        sk.addWidget(self.seek, 3)
        sk.addWidget(self.t_total)
        sk.addStretch(1)
        mid.addLayout(sk)
        mid.addStretch(1)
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

        for d in (self.dial_bass, self.dial_treble, self.dial_stereo, self.dial_balance, self.dial_tempo):
            fx_lay.addWidget(d)

        lim_box = GlassPanel(radius=14)
        lim_lay = QVBoxLayout(lim_box)
        lim_lay.setContentsMargins(14, 10, 14, 8)
        lim_lay.setSpacing(4)
        self.lim_cb = GlassToggleSwitch("Hard Limiter (IEM Safe)")
        self.lim_cb.setChecked(True)
        self.lim_cb.toggled.connect(self.on_limiter_toggle)
        self._glass_switches.append(self.lim_cb)
        lim_lay.addWidget(self.lim_cb, 0, Qt.AlignHCenter)
        self.dial_limiter = RotaryDial(
            "Ceiling", -18.0, -0.1, -1.0, step=0.1, bipolar=False,
            fmt_fn=lambda v: f"{v:.1f} dB", on_change=self.on_limiter_dial, size=70)
        lim_lay.addWidget(self.dial_limiter, 0, Qt.AlignHCenter)
        fx_lay.addWidget(lim_box)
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
        self.settings_panel.setFixedWidth(400)
        self.settings_panel.setFixedHeight(0)
        self.settings_panel.hide()
        sl = QVBoxLayout(self.settings_panel)
        sl.setContentsMargins(18, 16, 18, 16)
        sl.setSpacing(10)

        hdr = QLabel("Settings")
        hdr.setStyleSheet("font-size: 15px; font-weight: 700; background: transparent;")
        sl.addWidget(hdr)

        dev_lbl = QLabel("Output Device")
        dev_lbl.setStyleSheet("color: #a9b3bd; font-size: 11px; background: transparent;")
        sl.addWidget(dev_lbl)
        self.dev_box = QComboBox()
        self.dev_box.setFocusPolicy(Qt.NoFocus)
        self.dev_box.addItems(["System default"] + [n for _, n in self.devices])
        self.dev_box.activated.connect(self.pick_device)
        sl.addWidget(self.dev_box)

        self.excl_cb = GlassToggleSwitch("WASAPI Exclusive")
        self.excl_cb.setChecked(bool(self.cfg.get("wasapi_exclusive", False)))
        self.excl_cb.toggled.connect(self.on_wasapi_exclusive_toggle)
        self._glass_switches.append(self.excl_cb)
        sl.addWidget(self.excl_cb)

        self.excl_sub = QLabel("Locks the audio device for direct playback. Windows and other apps will have no sound.")
        self.excl_sub.setWordWrap(True)
        self.excl_sub.setStyleSheet("color: #8f9aa5; font-size: 11px; padding-left: 6px; background: transparent;")
        sl.addWidget(self.excl_sub)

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
        sl.addWidget(self.vis_cb)

        self.media_cb = GlassToggleSwitch("Use media keys (Play/Pause, Next, Prev, Stop)")
        self.media_cb.setChecked(bool(self.cfg.get("media_keys", True)))
        self.media_cb.toggled.connect(self.on_media_keys_toggle)
        self._glass_switches.append(self.media_cb)
        sl.addWidget(self.media_cb)

        rg_row = QHBoxLayout()
        rg_row.setSpacing(10)
        rg_lbl = QLabel("ReplayGain")
        rg_lbl.setStyleSheet("color: #a9b3bd; font-size: 11px; background: transparent;")
        self.rg_box = QComboBox()
        self.rg_box.setFocusPolicy(Qt.NoFocus)
        self.rg_box.addItems(["Off", "Track", "Album"])
        cur_rg = {"off": "Off", "track": "Track", "album": "Album"}.get(self.cfg.get("replaygain", "off"), "Off")
        self.rg_box.setCurrentText(cur_rg)
        self.rg_box.activated.connect(self.on_replaygain_changed)
        rg_row.addWidget(rg_lbl)
        rg_row.addWidget(self.rg_box, 1)
        sl.addLayout(rg_row)

        sc_hdr = QLabel("Keyboard Shortcuts")
        sc_hdr.setStyleSheet("color: #a9b3bd; font-size: 11px; margin-top: 2px; background: transparent;")
        sl.addWidget(sc_hdr)
        sc_txt = QLabel(
            "Space: Play / Pause    Left / Right: Seek \u00b15s\n"
            "Up / Down: Volume \u00b15%    Ctrl+F: Search\n"
            "F11: Full-screen    Esc: Clear / Close / Exit Full-screen"
        )
        sc_txt.setStyleSheet("color: #cfd7df; font-size: 11px; line-height: 1.45; background: transparent;")
        sl.addWidget(sc_txt)

        self._settings_anim = QPropertyAnimation(self.settings_panel, b"drawerHeight", self)
        self._settings_anim.setDuration(220)
        self._settings_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._settings_anim.finished.connect(self._on_settings_anim_done)

        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.focus_search)

    # ---------------------------------------------------- Visualizer
    def on_visualizer_toggle(self, on):
        self.cfg["visualizer"] = bool(on)
        self.schedule_save()
        self._sync_visualizer_state()

    def _sync_visualizer_state(self):
        active = bool(self.cfg.get("visualizer", False)) and self.player.is_playing()
        self.player.vis_capture = active
        if active:
            if not self._vis_timer.isActive():
                self._vis_timer.start(33)
        else:
            if self._vis_timer.isActive():
                self._vis_timer.stop()
            self._vis_bands.fill(0.0)
            self._vis_peaks.fill(0.0)
        target_shift = min(260, max(150, int(self.height() * 0.28))) if active else 0
        if self._vis_shift_anim.endValue() != target_shift:
            self._vis_shift_anim.stop()
            self._vis_shift_anim.setStartValue(self._vis_shift)
            self._vis_shift_anim.setEndValue(target_shift)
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
        if not (bool(self.cfg.get("visualizer", False)) and self.player.is_playing()):
            self._sync_visualizer_state()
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
        self.files_btn.set_active(opening)
        self._animate_drawer(self.files_panel, self._files_anim, opening, 340)

    def _on_files_anim_done(self):
        if self._files_anim.endValue() == 0:
            self.files_panel.hide()

    def toggle_eq_panel(self):
        opening = not self.eq_panel.isVisible() or self._eq_anim.endValue() == 0
        self.eq_btn.set_active(opening)
        self._animate_drawer(self.eq_panel, self._eq_anim, opening, 305)

    def _on_eq_anim_done(self):
        if self._eq_anim.endValue() == 0:
            self.eq_panel.hide()

    def toggle_settings_panel(self):
        opening = not self.settings_panel.isVisible() or self._settings_anim.endValue() == 0
        self.settings_btn.set_active(opening)
        if opening:
            pos = self.settings_btn.mapTo(self, QPoint(0, self.settings_btn.height() + 8))
            self.settings_panel.move(pos)
            self.settings_panel.raise_()
        content_h = self.settings_panel.layout().sizeHint().height() + 6
        target_h = max(410, content_h) if opening else 0
        self._animate_drawer(self.settings_panel, self._settings_anim, opening, target_h)

    def _on_settings_anim_done(self):
        if self._settings_anim.endValue() == 0:
            self.settings_panel.hide()

    def _position_vol_pill(self):
        if not hasattr(self, "vol_pill") or not hasattr(self, "cover"):
            return
        cov = self.cover
        px = int(cov.x() + (cov.width() - self.vol_pill.width()) / 2)
        py = int(cov.y() + cov.PAD + cov.ART - 20)
        self.vol_pill.move(px, py)

    def adjust_volume(self, delta_pct):
        cur = int(self.cfg.get("volume", 100))
        nxt = max(0, min(100, cur + int(delta_pct)))
        self.cfg["volume"] = nxt
        self.player.set_volume(nxt)
        self.schedule_save()
        self._position_vol_pill()
        self.vol_pill.show_volume(nxt)

    def seek_relative(self, delta_sec):
        if not self.player.src:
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

    def _handle_escape(self):
        if self.search_box.text():
            self.search_box.clear()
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

    def _update_track_labels(self):
        for lbl, text in ((self.title_lbl, self._full_title),
                          (self.artist_lbl, self._full_artist),
                          (self.album_lbl, self._full_album),
                          (self.meta_lbl, self._file_spec)):
            fm = QFontMetrics(lbl.font())
            w = max(160, lbl.width() - 8)
            lbl.setText(fm.elidedText(text, Qt.ElideRight, w))

    def _refresh_bg_cache(self):
        sz = self.size()
        self._bg_scaled = self.bg.scaled(sz, Qt.IgnoreAspectRatio, Qt.SmoothTransformation) if self.bg else None
        self._prev_bg_scaled = self._prev_bg.scaled(sz, Qt.IgnoreAspectRatio, Qt.SmoothTransformation) if self._prev_bg else None

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_track_labels()
        self._refresh_bg_cache()
        self._position_vol_pill()
        if bool(self.cfg.get("visualizer", False)) and self.player.is_playing() and not self._vis_shift_anim.state():
            self.set_vis_shift(min(260, max(150, int(self.height() * 0.28))))
        if self.settings_panel.isVisible():
            pos = self.settings_btn.mapTo(self, QPoint(0, self.settings_btn.height() + 8))
            self.settings_panel.move(pos)

    # ----------------------------------------------------- background & visualizer
    def paintEvent(self, _e):
        p = QPainter(self)
        vis_on = bool(self.cfg.get("visualizer", False)) and self.player.is_playing()
        if vis_on:
            p.fillRect(self.rect(), QColor(3, 4, 6))
            self._paint_visualizer(p)
            p.end()
            return

        p.fillRect(self.rect(), QColor(12, 14, 18))
        if self._prev_bg_scaled is not None and self._bg_blend < 1.0:
            p.setOpacity(1.0 - self._bg_blend)
            p.drawPixmap(0, 0, self._prev_bg_scaled)
        if self._bg_scaled is not None:
            p.setOpacity(self._bg_blend)
            p.drawPixmap(0, 0, self._bg_scaled)
        p.end()

    def _paint_visualizer(self, p):
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        base_col = QColor(*self.cover_color) if self.cover_color else QColor(ACCENT)
        acc_col = QColor(ACCENT)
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
        seek_bottom = float(self.seek.mapTo(self, QPoint(0, self.seek.height())).y()) + 18.0
        eq_top = float(self.eq_panel.y()) if self.eq_panel.isVisible() else h
        bottom_bound = min(h * 0.92, eq_top - 16.0)
        base_y = max(seek_bottom + 42.0, bottom_bound)
        avail_h = max(32.0, base_y - seek_bottom)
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
            p.drawRoundedRect(QRectF(x, base_y - bh, bar_w, bh), bar_w * 0.45, bar_w * 0.45)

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
        lab.setStyleSheet("font-size: 10px; color: #aeb4bb; background: transparent;")
        col.addWidget(vc, 0, Qt.AlignHCenter)
        col.addWidget(s, 1, Qt.AlignHCenter)
        col.addWidget(lab, 0, Qt.AlignHCenter)
        self.eq_row.addLayout(col, 1)
        return s, vc

    def clear_row(self):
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
        self.schedule_save()

    def on_band(self, i, v):
        if self.cfg["mode"] == "adv":
            self.cfg["adv"][i] = v
            self._eq_dirty_adv = True
        else:
            self.cfg["normal"][i] = v
            self._eq_dirty_normal = True
        self.player.set_band(i, v)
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

    def fill_presets(self):
        self.preset_box.clear()
        self.preset_box.addItem("Presets")
        self.preset_box.addItems(list(self.all_presets().keys()))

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
            self, "Import AutoEQ GraphicEQ", "", "AutoEQ Text (*.txt);;All files (*.*)"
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
        clamp_note = " Some bands exceeded \u00b112 dB and were clamped." if res["clamped"] else ""
        self._show_eq_notice(
            f"Imported '{stem}' (31 bands, Preamp {res['preamp']:+.1f} dB).{clamp_note} "
            f"Press Enter to save preset or Esc to keep without saving.",
            warn=res["clamped"],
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
        if self.player.src is not None:
            self.player.set_replaygain(compute_replaygain_db(self.player.src.path, mode))
            self._refresh_signal_path()

    def _sync_wasapi_controls(self):
        can_wasapi = has_wasapi_support()
        self.excl_cb.setEnabled(can_wasapi)
        self.excl_cb.setToolTip(
            "Direct exclusive access via Windows WASAPI (uses matching WASAPI endpoint automatically)"
            if can_wasapi else "No Windows WASAPI output device detected on this system"
        )

    def on_wasapi_exclusive_toggle(self, on):
        self.cfg["wasapi_exclusive"] = bool(on)
        self.schedule_save()
        try:
            self.player.set_wasapi_exclusive(bool(on))
        except Exception:
            pass
        self._refresh_signal_path()

    def on_media_keys_toggle(self, on):
        self.cfg["media_keys"] = bool(on)
        self.schedule_save()
        if on:
            self._media_filter.register_all(int(self.winId()))
        else:
            self._media_filter.unregister_all()

    def stop_playback(self):
        if self.player.src is not None:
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
        if not txt:
            self.sig_pill.hide()
            return
        if is_amber:
            self.sig_pill.setStyleSheet(
                "color: #f3c46b; font-size: 11px; padding: 3px 11px; "
                "background: rgba(243,196,107,18); border: 1px solid rgba(243,196,107,85); border-radius: 10px;"
            )
        else:
            self.sig_pill.setStyleSheet(
                "color: #b4dce0; font-size: 11px; padding: 3px 11px; "
                "background: rgba(255,255,255,14); border: 1px solid rgba(255,255,255,30); border-radius: 10px;"
            )
        self.sig_pill.setText(txt)
        self.sig_pill.show()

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

    # ---------------------------------------------------- song list & search
    def add_songs(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select songs", "", "Audio (*.flac *.mp3 *.wav *.ogg *.m4a *.aac *.mp4 *.opus);;All files (*.*)")
        if paths:
            self.set_queue(paths)

    def open_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select a music folder")
        if folder:
            self.cfg["folder"] = folder
            self.schedule_save()
            self.load_folder(folder, autoplay=True)

    def load_folder(self, folder, autoplay=True):
        found = []
        for root_dir, _, files in os.walk(folder):
            for f in files:
                if f.lower().endswith(EXTS):
                    found.append(os.path.join(root_dir, f))
        if found:
            self.set_queue(found, autoplay=autoplay)

    def set_queue(self, paths, autoplay=True):
        self.queue = sorted(paths, key=lambda p: os.path.basename(p).lower())
        self.pos = -1
        self.rebuild_order()
        self.filter_list(self.search_box.text())
        if autoplay:
            self.next_track()

    def filter_list(self, text):
        q = text.strip().lower()
        cur_idx = self.order[self.pos] if 0 <= self.pos < len(self.order) else None
        self.list.clear()
        matched = 0
        current_item = None
        for i, pth in enumerate(self.queue):
            name = os.path.splitext(os.path.basename(pth))[0]
            if not q or q in name.lower():
                item = QListWidgetItem(name)
                item.setData(Qt.UserRole, i)
                self.list.addItem(item)
                if i == cur_idx:
                    current_item = item
                matched += 1
        if current_item is not None:
            self.list.setCurrentItem(current_item)
            self.list.scrollToItem(current_item, QAbstractItemView.EnsureVisible)
        total = len(self.queue)
        self.count_lbl.setText(f"{matched} / {total}" if q else f"{total} track{'s' if total != 1 else ''}")

    def _select_queue_item(self, idx):
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.data(Qt.UserRole) == idx:
                self.list.setCurrentItem(item)
                self.list.scrollToItem(item, QAbstractItemView.EnsureVisible)
                return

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

    def on_item_clicked(self, item):
        self.setFocus()
        self._next_shuffled_order = None
        idx = item.data(Qt.UserRole)
        if idx in self.order:
            self.pos = self.order.index(idx)
            self.play_current()

    def clear(self):
        self._invalidate_predecode()
        self.player.stop()
        self.queue, self.order, self.pos = [], [], -1
        self.cfg["folder"] = ""
        self.cfg["last_song"] = ""
        self.cfg["play_position"] = 0.0
        self.schedule_save()
        self.search_box.clear()
        self.list.clear()
        self.count_lbl.setText("0 tracks")
        self._full_title = "No track loaded"
        self._full_artist = "Open Files to add music"
        self._full_album = ""
        self._file_spec = ""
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
                src2 = Source(nxt_path)
                rg2 = compute_replaygain_db(nxt_path, rg_mode)
            except Exception:
                return
            with self._predecode_lock:
                still_valid = (self._predecode_target == (nxt_pos, nxt_path))
            if not still_valid:
                src2.close()
                return
            self.player.stage_next(src2, rg2)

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
            try:
                self.player.load(path)
            except Exception:
                self.player.stop()
            self.play_btn.set_kind("play")
            self.seek.setValue(0)
            self.t_now.setText("0:00")
            self._sync_visualizer_state()

    def next_track(self):
        if not self.order:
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
        self.play_btn.set_kind("pause" if self.player.is_playing() else "play")
        self._sync_visualizer_state()

    def _apply_loaded_track_ui(self, path, idx, clamped_pos=0.0):
        dur = self.player.duration() or 0.0
        self.cfg["last_song"] = path
        self.cfg["play_position"] = clamped_pos
        self.schedule_save()

        title, artist, album, art, lyrics, synced, tag_bits, tag_bitrate = read_tags(path)
        self._full_title = title
        self._full_artist = artist or "Unknown artist"
        self._full_album = album
        self._last_tag_bits = tag_bits

        src = self.player.src
        self._file_spec = src.format_spec(tag_bits, tag_bitrate) if src else ""
        self._update_track_labels()
        self._refresh_signal_path()

        self._select_queue_item(idx)
        self.set_art(art)
        self.lyrics = lyrics
        self.lyrics_synced = synced
        self.card.set_lines(lyrics, synced, self.cover_color)
        self.lyr_btn.setVisible(bool(lyrics))
        if not lyrics:
            self._hide_card()

        self.t_total.setText(fmt(dur))
        self.t_now.setText(fmt(clamped_pos))
        self.seek.setValue(int(min(1.0, clamped_pos / (dur or 1.0)) * 1000))

    def play_current(self, autoplay=True, start_pos=0.0):
        self._invalidate_predecode()
        self._next_shuffled_order = None
        idx = self.order[self.pos]
        path = self.queue[idx]
        try:
            self.player.load(path)
        except Exception as e:
            self._full_title = "Cannot play this file"
            self._full_artist = str(e)[:80]
            self._full_album = ""
            self._file_spec = ""
            self._last_tag_bits = None
            self._refresh_signal_path()
            self._update_track_labels()
            self.play_btn.set_kind("play")
            self._sync_visualizer_state()
            return

        dur = self.player.duration() or 0.0
        if start_pos > 0.0 and dur > 0.0:
            clamped_pos = min(start_pos, max(0.0, dur - 0.5))
            self.player.seek(clamped_pos)
        else:
            clamped_pos = 0.0

        self.player.set_replaygain(compute_replaygain_db(path, self.cfg.get("replaygain", "off")))
        self._apply_loaded_track_ui(path, idx, clamped_pos)

        if autoplay:
            self.player.play()
            self.play_btn.set_kind("pause")
        else:
            self.player.pause()
            self.play_btn.set_kind("play")
        self._sync_visualizer_state()

    def set_art(self, art):
        self._prev_bg = self.bg
        if not art:
            self.cover.set_cover(None, None)
            self.bg = None
            self.cover_color = None
        else:
            try:
                img = Image.open(io.BytesIO(art)).convert("RGB")
                self.cover_color = dominant_color(img)
                self.cover.set_cover(img, self.cover_color)
                self.bg = blurred_background(img, 480, 360)
            except Exception:
                self.cover.set_cover(None, None)
                self.bg = None
                self.cover_color = None
        self.files_panel.set_tint(self.cover_color)
        self.eq_panel.set_tint(self.cover_color)
        for sw in self._glass_switches:
            sw.set_accent(self.cover_color)
        self._refresh_bg_cache()
        self._bg_anim.stop()
        self._bg_blend = 0.0
        self._bg_anim.setStartValue(0.0)
        self._bg_anim.setEndValue(1.0)
        self._bg_anim.start()

    def pick_device(self, _i):
        choice = self.dev_box.currentText()
        dev = None
        for i, n in self.devices:
            if n == choice:
                dev = i
        self.cfg["device"] = choice
        self.schedule_save()
        try:
            self.player.switch_device(dev)
        except Exception:
            self.player.device = dev
        self._sync_wasapi_controls()
        self._refresh_signal_path()

    def restore_device(self):
        name = self.cfg.get("device", "System default")
        i = self.dev_box.findText(name)
        if i >= 0:
            self.dev_box.setCurrentIndex(i)
            for di, n in self.devices:
                if n == name:
                    self.player.device = di
        self._sync_wasapi_controls()

    # ---------------------------------------------------------------- lyrics
    def _show_card(self):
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
        if self.player.src and ts is not None:
            self._invalidate_predecode()
            self.player.seek(ts)
            self.t_now.setText(fmt(ts))
            self.update_lyrics(ts)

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
        if self.player.src:
            sec = self.seek.value() / 1000 * self.player.duration()
            self._invalidate_predecode()
            self.player.seek(sec)
            self.t_now.setText(fmt(sec))
            self.update_lyrics(sec)
            self.cfg["play_position"] = sec
            self.schedule_save()
        self.seeking = False

    def tick(self):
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
        if self.player.src and self.player.is_playing() and not self.seeking:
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
        self._invalidate_predecode()
        if hasattr(self, "_media_filter"):
            self._media_filter.unregister_all()
        if QApplication.instance() is not None:
            QApplication.instance().removeEventFilter(self)
        self.timer.stop()
        self._vis_timer.stop()
        self._vis_shift_anim.stop()
        self._bg_anim.stop()
        self._files_anim.stop()
        self._eq_anim.stop()
        self._card_anim.stop()
        self._settings_anim.stop()

        if self.isFullScreen():
            norm = self.normalGeometry()
            if norm.isValid() and norm.width() >= 980 and norm.height() >= 740:
                self.cfg["win_w"] = norm.width()
                self.cfg["win_h"] = norm.height()
                self.cfg["win_x"] = norm.x()
                self.cfg["win_y"] = norm.y()
        else:
            self.cfg["win_w"] = self.width()
            self.cfg["win_h"] = self.height()
            self.cfg["win_x"] = self.x()
            self.cfg["win_y"] = self.y()
        if self.player.src is not None:
            self.cfg["last_song"] = self.player.src.path
            self.cfg["play_position"] = self.player.position()
        elif 0 <= self.pos < len(self.order):
            self.cfg["last_song"] = self.queue[self.order[self.pos]]
            self.cfg["play_position"] = 0.0

        self.flush_save()
        self.player.stop()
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


if __name__ == "__main__":
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setOrganizationName(PUBLISHER)
    app.setOrganizationDomain("pokemonarmy360.local")
    app.setApplicationName("EQ Player")
    app.setApplicationVersion(__version__)

    app_icon, _ = build_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    w = Window()
    if not app_icon.isNull():
        w.setWindowIcon(app_icon)
    w.show()
    sys.exit(app.exec())
