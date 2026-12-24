"""Liquid-glass frosted overlay for non-destructive tag, song, album, artist, and composer editing."""

import hashlib
import os
import re
import threading
from PIL import Image
from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QVBoxLayout, QWidget,
)

from library_db import (
    ART_SOURCES_PERSON, ART_SOURCES_RELEASE, LYRICS_SOURCES,
    _extract_embedded_cover_bytes, extract_embedded_artworks, fetch_online_artwork, fetch_online_lyrics,
    split_multi_tag,
)

_IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
_LRC_TS_RE = re.compile(r"\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]")


def _looks_synced_lrc(text):
    return bool(text and _LRC_TS_RE.search(text))


def format_lyrics_for_export(text, ext=".lrc", title="", artist="", album="", duration_sec=0.0):
    """Format lyrics as standard UTF-8 .lrc (with ID metadata headers for synced files) or .txt."""
    body = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not body:
        return ""
    if str(ext).lower() == ".lrc" and _looks_synced_lrc(body):
        headers = []
        if title and not re.search(r"^\s*\[ti:[^\]]*\]", body, re.M | re.I):
            headers.append(f"[ti:{title.strip()}]")
        if artist and not re.search(r"^\s*\[ar:[^\]]*\]", body, re.M | re.I):
            headers.append(f"[ar:{artist.strip()}]")
        if album and not re.search(r"^\s*\[al:[^\]]*\]", body, re.M | re.I):
            headers.append(f"[al:{album.strip()}]")
        if duration_sec and float(duration_sec) > 1.0 and not re.search(r"^\s*\[length:[^\]]*\]", body, re.M | re.I):
            total_s = int(round(float(duration_sec)))
            headers.append(f"[length:{total_s // 60:02d}:{total_s % 60:02d}]")
        if headers:
            return "\n".join(headers) + "\n\n" + body + "\n"
    return body + "\n"


def import_custom_art(src_path, custom_art_dir, max_dim=1000):
    """Resize/save user-chosen artwork (max 1000x1000 px) into local custom_art cache."""
    if not src_path or not os.path.isfile(src_path):
        return ""
    os.makedirs(custom_art_dir, exist_ok=True)
    with open(src_path, "rb") as f:
        digest = hashlib.sha1(f.read()).hexdigest()[:16]
    dst = os.path.join(custom_art_dir, f"{digest}.png")
    im = Image.open(src_path).convert("RGBA")
    if im.width > max_dim or im.height > max_dim:
        im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    im.save(dst, "PNG")
    return dst


def _rounded_pixmap(src_pm, size_px, radius=16, circular=False):
    if src_pm is None or src_pm.isNull():
        return QPixmap()
    scaled = src_pm.scaled(
        size_px, size_px, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation
    )
    sx = max(0, (scaled.width() - size_px) // 2)
    sy = max(0, (scaled.height() - size_px) // 2)
    cropped = scaled.copy(sx, sy, size_px, size_px)
    out = QPixmap(size_px, size_px)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    path = QPainterPath()
    if circular:
        path.addEllipse(QRectF(0, 0, size_px, size_px))
    else:
        path.addRoundedRect(QRectF(0, 0, size_px, size_px), radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, cropped)
    p.end()
    return out


class _DropPreview(QWidget):
    """Focused artwork preview supporting click-to-browse and drag-and-drop with a dashed frame."""

    fileDropped = Signal(str)
    clicked = Signal()

    def __init__(self, size_px=220, circular=False, parent=None):
        super().__init__(parent)
        self._size_px = int(size_px)
        self._circular = bool(circular)
        self._pixmap = QPixmap()
        self._empty_text = "Drop image or click"
        self._drag_hover = False
        self._enabled = True
        self._accent = QColor("#1DB9C3")
        self._is_dark = True
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(self._size_px + 12, self._size_px + 12)

    def configure(self, size_px, circular, enabled=True):
        self._size_px = int(size_px)
        self._circular = bool(circular)
        self._enabled = bool(enabled)
        self.setAcceptDrops(self._enabled)
        self.setCursor(Qt.PointingHandCursor if self._enabled else Qt.ArrowCursor)
        self.setFixedSize(self._size_px + 12, self._size_px + 12)
        self.update()

    def set_theme(self, accent_hex, is_dark):
        self._accent = QColor(accent_hex)
        self._is_dark = bool(is_dark)
        self.update()

    def set_pixmap(self, pm, empty_text="Drop image or click"):
        self._pixmap = pm if (pm is not None and not pm.isNull()) else QPixmap()
        self._empty_text = empty_text
        self.update()

    def mousePressEvent(self, e):
        if self._enabled and e.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(e)

    def dragEnterEvent(self, e):
        if not self._enabled:
            return
        md = e.mimeData()
        if md.hasUrls():
            for u in md.urls():
                if u.isLocalFile() and u.toLocalFile().lower().endswith(_IMG_EXTS):
                    self._drag_hover = True
                    self.update()
                    e.acceptProposedAction()
                    return

    def dragLeaveEvent(self, _e):
        if self._drag_hover:
            self._drag_hover = False
            self.update()

    def dropEvent(self, e):
        self._drag_hover = False
        self.update()
        if not self._enabled:
            return
        for u in e.mimeData().urls():
            if u.isLocalFile():
                fp = u.toLocalFile()
                if fp.lower().endswith(_IMG_EXTS) and os.path.isfile(fp):
                    self.fileDropped.emit(fp)
                    e.acceptProposedAction()
                    return

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)

        outer = QRectF(2.0, 2.0, self.width() - 4.0, self.height() - 4.0)
        inner = QRectF(6.0, 6.0, self._size_px, self._size_px)
        rad = 18.0 if self._size_px >= 190 else 14.0

        # Dashed drop border around preview
        if self._drag_hover:
            pen_col = self._accent
            fill_col = QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 26)
        else:
            pen_col = QColor(255, 255, 255, 58) if self._is_dark else QColor(20, 26, 36, 54)
            fill_col = QColor(255, 255, 255, 10) if self._is_dark else QColor(20, 26, 36, 10)

        p.setBrush(fill_col)
        p.setPen(QPen(pen_col, 1.5, Qt.DashLine))
        if self._circular:
            p.drawEllipse(outer)
        else:
            p.drawRoundedRect(outer, rad + 3.0, rad + 3.0)

        # Inner artwork or clean empty state
        if not self._pixmap.isNull():
            rnd = _rounded_pixmap(self._pixmap, self._size_px, radius=int(rad), circular=self._circular)
            p.drawPixmap(int(inner.x()), int(inner.y()), rnd)
            # Subtle hairline ring so dark covers stay crisp
            p.setBrush(Qt.NoBrush)
            ring_col = QColor(255, 255, 255, 42) if self._is_dark else QColor(20, 26, 36, 34)
            p.setPen(QPen(ring_col, 1.0))
            if self._circular:
                p.drawEllipse(inner)
            else:
                p.drawRoundedRect(inner, rad, rad)
        else:
            p.setPen(QColor("#b7c2ce") if self._is_dark else QColor("#4d5866"))
            f = p.font()
            f.setPointSize(10 if self._size_px >= 190 else 9)
            f.setBold(True)
            p.setFont(f)
            p.drawText(inner, Qt.AlignCenter | Qt.TextWordWrap, self._empty_text)
        p.end()


class TagEditorOverlay(QWidget):
    """Theme-aware frosted modal for Song Tag editing and Artist/Album/Composer Artwork editing."""

    _ART_TABS = (("song", "Song"), ("album", "Album"), ("artist", "Artist"), ("composer", "Composer"))
    _MAIN_TABS = (("info", "Info && Artwork"), ("lyrics", "Lyrics"))
    _fetchFinished = Signal(int, str, str, str, str)  # req_id, tab, saved_path, src_label, err_msg
    _lyricsFetchFinished = Signal(int, str, bool, str, str)  # req_id, lyrics_txt, is_synced, src_label, err_msg

    def __init__(
        self, library_db, custom_art_dir, photo_fetcher=None,
        lyrics_fetcher=None, read_embedded_lyrics_fn=None,
        on_applied=None, parent=None,
    ):
        super().__init__(parent)
        self.db = library_db
        self.custom_art_dir = custom_art_dir
        self.photo_fetcher = photo_fetcher
        self.lyrics_fetcher = lyrics_fetcher
        self._read_embedded_lyrics_fn = read_embedded_lyrics_fn
        self.on_applied = on_applied
        self._palette = None

        self._mode = "track"  # "track" or "entity"
        self._main_tab = "info"  # "info" or "lyrics"
        self._path = ""
        self._entity_kind = "artist"
        self._entity_key = ""
        self._entity_name = ""
        self._sample_path = ""
        self._active_tab = "song"

        self._orig_fields = {}
        self._pending_art = {"song": None, "album": None, "artist": None, "composer": None}
        self._embedded_pm = None
        self._embedded_pms = {}
        self._online_artist_cache = {}  # lower(name) -> QPixmap | None
        self._fetch_seq = 0
        self._fetch_state = {"song": "", "album": "", "artist": "", "composer": ""}       # "", "busy", "ok", "error"
        self._fetch_msg = {"song": "", "album": "", "artist": "", "composer": ""}
        self._pending_src_label = {"song": "", "album": "", "artist": "", "composer": ""}
        self._fetch_source_by_tab = {"song": "auto", "album": "auto", "artist": "auto", "composer": "auto"}
        self._src_combo_kind = None  # "person" | "release" (avoid rebuilding QComboBox on every click!)
        self._fetchFinished.connect(self._on_fetch_finished)

        self._lyr_duration = 0.0
        self._orig_lyrics_override = ""
        self._orig_lyrics_fallback = ""
        self._orig_lyrics_fallback_src = "none"  # "embedded" | "cached" | "none"
        self._orig_lyrics_display = ""
        self._lyr_pending_reset = False
        self._lyr_src_label = ""  # "LRCLIB Search", "Local File", etc.
        self._lyr_source_id = "auto"
        self._lyr_fetch_seq = 0
        self._lyr_fetch_state = ""  # "", "busy", "ok", "imported", "exported", "error"
        self._lyr_fetch_msg = ""
        self._lyricsFetchFinished.connect(self._on_lyrics_fetch_finished)

        self._build_ui()
        self._esc_sc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self._esc_sc.setContext(Qt.WidgetWithChildrenShortcut)
        self._esc_sc.activated.connect(self.hide)
        self.refresh_theme()
        self.hide()

    def bind_palette(self, palette):
        self._palette = palette
        self.refresh_theme()

    # ------------------------------------------------------------ UI construction
    def _build_ui(self):
        self.setAttribute(Qt.WA_StyledBackground, True)

        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(20, 20, 20, 20)
        self._outer.setAlignment(Qt.AlignCenter)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        self._scroll_host = QWidget()
        self._scroll_host.setStyleSheet("background: transparent;")
        sh_lay = QVBoxLayout(self._scroll_host)
        sh_lay.setContentsMargins(0, 0, 0, 0)
        sh_lay.setAlignment(Qt.AlignCenter)

        self.box = QFrame()
        self.box.setObjectName("tagEditBox")
        self.box.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        bl = QVBoxLayout(self.box)
        bl.setContentsMargins(24, 20, 24, 20)
        bl.setSpacing(14)

        # Header
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.hdr_lbl = QLabel("Edit Song")
        self.hdr_lbl.setObjectName("tagHdrTitle")
        self.sub_lbl = QLabel("In-app overlay only \u2014 original audio file is never modified.")
        self.sub_lbl.setObjectName("tagHdrSub")
        self.sub_lbl.setWordWrap(True)
        title_col.addWidget(self.hdr_lbl)
        title_col.addWidget(self.sub_lbl)
        hdr.addLayout(title_col, 1)

        self.close_btn = QPushButton("\u2715")
        self.close_btn.setObjectName("tagCloseBtn")
        self.close_btn.setFixedSize(30, 30)
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.setFocusPolicy(Qt.NoFocus)
        self.close_btn.clicked.connect(self.hide)
        hdr.addWidget(self.close_btn, 0, Qt.AlignTop)
        bl.addLayout(hdr)

        # Top-level mode switch (track mode only): Info & Artwork | Lyrics
        self.main_tabs_wrap = QFrame()
        self.main_tabs_wrap.setObjectName("tagTabsBar")
        mt_lay = QHBoxLayout(self.main_tabs_wrap)
        mt_lay.setContentsMargins(3, 3, 3, 3)
        mt_lay.setSpacing(3)
        self._main_tab_btns = {}
        for mid, mlabel in self._MAIN_TABS:
            mb = QPushButton(mlabel)
            mb.setObjectName("tagTabBtn")
            mb.setCursor(Qt.PointingHandCursor)
            mb.setFocusPolicy(Qt.NoFocus)
            mb.clicked.connect(lambda _=False, k=mid: self._select_main_tab(k))
            self._main_tab_btns[mid] = mb
            mt_lay.addWidget(mb, 1)
        bl.addWidget(self.main_tabs_wrap)

        # Stacked body: Page 0 = Info & Artwork / Entity Art, Page 1 = Lyrics Editor
        self.body_stack = QStackedWidget()
        self.body_stack.setStyleSheet("background: transparent;")

        self.info_page = QWidget()
        self.info_page.setStyleSheet("background: transparent;")
        # Body (switches cleanly between Entity focused view and Track 2-column view)
        self.body_row = QHBoxLayout(self.info_page)
        self.body_row.setSpacing(22)
        self.body_row.setContentsMargins(0, 0, 0, 0)

        # Art Column (used in both modes!)
        self.art_col = QWidget()
        self.art_col.setStyleSheet("background: transparent;")
        ac_lay = QVBoxLayout(self.art_col)
        ac_lay.setContentsMargins(0, 0, 0, 0)
        ac_lay.setSpacing(10)
        ac_lay.setAlignment(Qt.AlignTop | Qt.AlignHCenter)

        # Segmented artwork tabs (track mode only)
        self.tabs_wrap = QFrame()
        self.tabs_wrap.setObjectName("tagTabsBar")
        tabs_lay = QHBoxLayout(self.tabs_wrap)
        tabs_lay.setContentsMargins(3, 3, 3, 3)
        tabs_lay.setSpacing(2)
        self._tab_btns = {}
        for tid, tlabel in self._ART_TABS:
            b = QPushButton(tlabel)
            b.setObjectName("tagTabBtn")
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, k=tid: self._select_art_tab(k))
            self._tab_btns[tid] = b
            tabs_lay.addWidget(b, 1)
        ac_lay.addWidget(self.tabs_wrap)

        # Centered drop preview
        self.preview_widget = _DropPreview(size_px=220, circular=True)
        self.preview_widget.clicked.connect(self._pick_active_art)
        self.preview_widget.fileDropped.connect(self._on_file_dropped)
        ac_lay.addWidget(self.preview_widget, 0, Qt.AlignHCenter)

        # Source badge + target hint under preview
        self.badge_lbl = QLabel("None")
        self.badge_lbl.setAlignment(Qt.AlignCenter)
        ac_lay.addWidget(self.badge_lbl, 0, Qt.AlignHCenter)

        self.hint_lbl = QLabel("Square image, up to 1000\u00d71000 px")
        self.hint_lbl.setObjectName("tagArtHint")
        self.hint_lbl.setAlignment(Qt.AlignCenter)
        self.hint_lbl.setWordWrap(True)
        ac_lay.addWidget(self.hint_lbl)

        # Action buttons in one compact row
        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        act_row.setAlignment(Qt.AlignCenter)
        self.upload_btn = QPushButton("Upload / Replace")
        self.upload_btn.setObjectName("tagGhostBtn")
        self.upload_btn.setCursor(Qt.PointingHandCursor)
        self.upload_btn.setFocusPolicy(Qt.NoFocus)
        self.upload_btn.clicked.connect(self._pick_active_art)

        self.reset_art_btn = QPushButton("Reset to original")
        self.reset_art_btn.setObjectName("tagSubtleBtn")
        self.reset_art_btn.setCursor(Qt.PointingHandCursor)
        self.reset_art_btn.setFocusPolicy(Qt.NoFocus)
        self.reset_art_btn.clicked.connect(self._reset_active_art)

        act_row.addWidget(self.upload_btn)
        act_row.addWidget(self.reset_art_btn)
        ac_lay.addLayout(act_row)

        # Compact online library selector + Fetch button (non-blocking)
        src_row = QHBoxLayout()
        src_row.setSpacing(6)
        self.src_box = QComboBox()
        self.src_box.setObjectName("tagSrcCombo")
        self.src_box.setFocusPolicy(Qt.NoFocus)
        self.src_box.setToolTip("Choose which online library to fetch alternate artwork from")
        self.src_box.currentIndexChanged.connect(self._on_src_changed)

        self.fetch_btn = QPushButton("Fetch Online")
        self.fetch_btn.setObjectName("tagGhostBtn")
        self.fetch_btn.setCursor(Qt.PointingHandCursor)
        self.fetch_btn.setFocusPolicy(Qt.NoFocus)
        self.fetch_btn.clicked.connect(lambda: self._start_online_fetch(auto_silent=False))

        src_row.addWidget(self.src_box, 1)
        src_row.addWidget(self.fetch_btn)
        ac_lay.addLayout(src_row)

        self.body_row.addWidget(self.art_col, 0, Qt.AlignTop)

        # Right Column: stacked metadata fields with per-field reset icon (track mode only)
        self.fields_wrap = QWidget()
        self.fields_wrap.setStyleSheet("background: transparent;")
        fl = QVBoxLayout(self.fields_wrap)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(10)

        self.edits = {}
        self._field_resets = {}
        for key, label in (
            ("title", "Title"),
            ("artist", "Artist"),
            ("album_artist", "Album Artist"),
            ("album", "Album"),
            ("composer", "Composer"),
        ):
            grp = QVBoxLayout()
            grp.setSpacing(4)
            grp.setContentsMargins(0, 0, 0, 0)

            lbl = QLabel(label)
            lbl.setObjectName("tagFieldLabel")
            grp.addWidget(lbl)

            row = QHBoxLayout()
            row.setSpacing(6)
            ed = QLineEdit()
            ed.setPlaceholderText(f"Enter {label.lower()}\u2026")
            ed.setMinimumHeight(34)
            ed.textChanged.connect(lambda _t, k=key: self._on_field_changed(k))
            ed.returnPressed.connect(self._on_enter_pressed)
            self.edits[key] = ed

            rst = QPushButton("\u21ba")
            rst.setObjectName("tagFieldReset")
            rst.setFixedSize(30, 30)
            rst.setCursor(Qt.PointingHandCursor)
            rst.setFocusPolicy(Qt.NoFocus)
            rst.setToolTip(f"Reset {label}")
            rst.clicked.connect(lambda _=False, k=key: self._reset_field(k))
            rst.setVisible(False)
            self._field_resets[key] = rst

            row.addWidget(ed, 1)
            row.addWidget(rst)
            grp.addLayout(row)
            fl.addLayout(grp)

        fl.addStretch(1)
        self.body_row.addWidget(self.fields_wrap, 1)
        self.body_stack.addWidget(self.info_page)

        # Page 1: Lyrics Editor (track mode only)
        self.lyrics_page = QWidget()
        self.lyrics_page.setStyleSheet("background: transparent;")
        ll = QVBoxLayout(self.lyrics_page)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(10)

        lyr_bar = QHBoxLayout()
        lyr_bar.setSpacing(8)
        self.lyr_src_box = QComboBox()
        self.lyr_src_box.setObjectName("tagSrcCombo")
        self.lyr_src_box.setFocusPolicy(Qt.NoFocus)
        self.lyr_src_box.setToolTip("Choose which online lyrics repository to search")
        for sid, slabel in LYRICS_SOURCES:
            self.lyr_src_box.addItem(slabel, sid)
        self.lyr_src_box.currentIndexChanged.connect(self._on_lyr_src_changed)

        self.lyr_fetch_btn = QPushButton("Fetch Online")
        self.lyr_fetch_btn.setObjectName("tagGhostBtn")
        self.lyr_fetch_btn.setCursor(Qt.PointingHandCursor)
        self.lyr_fetch_btn.setFocusPolicy(Qt.NoFocus)
        self.lyr_fetch_btn.clicked.connect(self._start_lyrics_fetch)

        lyr_bar.addWidget(self.lyr_src_box, 1)
        lyr_bar.addWidget(self.lyr_fetch_btn)
        ll.addLayout(lyr_bar)

        lyr_status_row = QHBoxLayout()
        lyr_status_row.setSpacing(8)
        self.lyr_badge_lbl = QLabel("None")
        self.lyr_badge_lbl.setAlignment(Qt.AlignCenter)
        self.lyr_fmt_lbl = QLabel("")
        self.lyr_fmt_lbl.setAlignment(Qt.AlignCenter)
        self.lyr_fmt_lbl.hide()
        self.lyr_hint_lbl = QLabel("Paste lyrics below, import a file, or click Fetch Online.")
        self.lyr_hint_lbl.setObjectName("tagArtHint")
        self.lyr_hint_lbl.setWordWrap(True)
        lyr_status_row.addWidget(self.lyr_badge_lbl, 0)
        lyr_status_row.addWidget(self.lyr_fmt_lbl, 0)
        lyr_status_row.addWidget(self.lyr_hint_lbl, 1)
        ll.addLayout(lyr_status_row)

        self.lyr_edit = QPlainTextEdit()
        self.lyr_edit.setObjectName("tagLyricsEdit")
        self.lyr_edit.setPlaceholderText(
            "Paste plain or timed LRC lyrics here, e.g.\n"
            "[00:12.50] First line of lyrics...\n\n"
            "Or pick a repository above and click Fetch Online."
        )
        self.lyr_edit.setFixedHeight(200)
        self.lyr_edit.textChanged.connect(self._on_lyrics_text_changed)
        ll.addWidget(self.lyr_edit)

        lyr_file_row = QHBoxLayout()
        lyr_file_row.setSpacing(8)
        self.lyr_import_btn = QPushButton("Import .lrc / .txt")
        self.lyr_import_btn.setObjectName("tagGhostBtn")
        self.lyr_import_btn.setCursor(Qt.PointingHandCursor)
        self.lyr_import_btn.setFocusPolicy(Qt.NoFocus)
        self.lyr_import_btn.setToolTip("Import a local .lrc or .txt lyrics file")
        self.lyr_import_btn.clicked.connect(self._import_lyrics_file)

        self.lyr_export_btn = QPushButton("Export .lrc / .txt")
        self.lyr_export_btn.setObjectName("tagGhostBtn")
        self.lyr_export_btn.setCursor(Qt.PointingHandCursor)
        self.lyr_export_btn.setFocusPolicy(Qt.NoFocus)
        self.lyr_export_btn.setToolTip("Export lyrics as a standard .lrc (synced) or .txt (plain) file for tag editors and other players")
        self.lyr_export_btn.clicked.connect(self._export_lyrics_file)

        self.lyr_reset_btn = QPushButton("Reset")
        self.lyr_reset_btn.setObjectName("tagSubtleBtn")
        self.lyr_reset_btn.setCursor(Qt.PointingHandCursor)
        self.lyr_reset_btn.setFocusPolicy(Qt.NoFocus)
        self.lyr_reset_btn.clicked.connect(self._reset_lyrics)

        lyr_file_row.addWidget(self.lyr_import_btn)
        lyr_file_row.addWidget(self.lyr_export_btn)
        lyr_file_row.addStretch(1)
        lyr_file_row.addWidget(self.lyr_reset_btn)
        ll.addLayout(lyr_file_row)

        self.body_stack.addWidget(self.lyrics_page)
        bl.addWidget(self.body_stack)

        # Divider
        self._divider = QFrame()
        self._divider.setFixedHeight(1)
        self._divider.setObjectName("tagDivider")
        bl.addWidget(self._divider)

        # Footer
        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.file_lbl = QLabel("")
        self.file_lbl.setObjectName("tagFileHint")
        foot.addWidget(self.file_lbl, 1)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("tagGhostBtn")
        self.cancel_btn.setCursor(Qt.PointingHandCursor)
        self.cancel_btn.setFocusPolicy(Qt.NoFocus)
        self.cancel_btn.setMinimumHeight(34)
        self.cancel_btn.clicked.connect(self.hide)

        self.apply_btn = QPushButton("Save Changes")
        self.apply_btn.setObjectName("tagApplyBtn")
        self.apply_btn.setCursor(Qt.PointingHandCursor)
        self.apply_btn.setFocusPolicy(Qt.NoFocus)
        self.apply_btn.setMinimumHeight(34)
        self.apply_btn.clicked.connect(self._apply)

        foot.addWidget(self.cancel_btn)
        foot.addWidget(self.apply_btn)
        bl.addLayout(foot)

        sh_lay.addWidget(self.box)
        self._scroll.setWidget(self._scroll_host)
        self._outer.addWidget(self._scroll)

    # ------------------------------------------------------------ theme
    def _theme_tokens(self):
        pal = self._palette
        is_dark = True if pal is None else bool(getattr(pal, "is_dark", True))
        accent = "#1DB9C3" if pal is None else pal.accent.name()
        accent_hov = QColor(accent).lighter(115).name()
        if is_dark:
            return dict(
                is_dark=True,
                accent=accent,
                accent_hov=accent_hov,
                scrim="rgba(3, 5, 9, 224)",
                card="rgba(18, 22, 30, 252)",
                tabs_bg="rgba(255, 255, 255, 14)",
                border="rgba(255, 255, 255, 42)",
                border_soft="rgba(255, 255, 255, 24)",
                divider="rgba(255, 255, 255, 20)",
                input_bg="rgba(9, 12, 18, 240)",
                fg="#f5f8fc",
                sub="#b8c4d1",
                muted="#9ba8b7",
                btn_bg="rgba(255, 255, 255, 20)",
                btn_hov="rgba(255, 255, 255, 34)",
                dis_bg="rgba(255, 255, 255, 18)",
                dis_fg="rgba(255, 255, 255, 95)",
            )
        return dict(
            is_dark=False,
            accent=accent,
            accent_hov=accent_hov,
            scrim="rgba(15, 20, 28, 165)",
            card="rgba(249, 251, 254, 253)",
            tabs_bg="rgba(20, 26, 36, 14)",
            border="rgba(20, 26, 36, 40)",
            border_soft="rgba(20, 26, 36, 24)",
            divider="rgba(20, 26, 36, 20)",
            input_bg="rgba(255, 255, 255, 250)",
            fg="#12171e",
            sub="#3f4a58",
            muted="#556170",
            btn_bg="rgba(20, 26, 36, 16)",
            btn_hov="rgba(20, 26, 36, 28)",
            dis_bg="rgba(20, 26, 36, 14)",
            dis_fg="rgba(20, 26, 36, 95)",
        )

    def refresh_theme(self):
        t = self._theme_tokens()
        self.setStyleSheet(f"TagEditorOverlay {{ background: {t['scrim']}; }}")
        self.box.setStyleSheet(
            f"QFrame#tagEditBox {{ background: {t['card']}; border: 1px solid {t['border']}; border-radius: 18px; }}"
            f"QFrame#tagTabsBar {{ background: {t['tabs_bg']}; border: 1px solid {t['border_soft']}; border-radius: 10px; }}"
            f"QFrame#tagDivider {{ background: {t['divider']}; border: none; }}"
            f"QLabel#tagHdrTitle {{ color: {t['fg']}; font-size: 17px; font-weight: 700; background: transparent; }}"
            f"QLabel#tagHdrSub {{ color: {t['sub']}; font-size: 11.5px; background: transparent; }}"
            f"QLabel#tagArtHint {{ color: {t['sub']}; font-size: 11px; background: transparent; }}"
            f"QLabel#tagFieldLabel {{ color: {t['sub']}; font-size: 11.5px; font-weight: 600; background: transparent; }}"
            f"QLabel#tagFileHint {{ color: {t['muted']}; font-size: 11px; background: transparent; }}"
            f"QLineEdit {{ background: {t['input_bg']}; color: {t['fg']}; border: 1px solid {t['border_soft']}; "
            f"border-radius: 8px; padding: 5px 10px; font-size: 13px; }}"
            f"QLineEdit:focus {{ border: 1px solid {t['accent']}; }}"
            f"QPlainTextEdit#tagLyricsEdit {{ background: {t['input_bg']}; color: {t['fg']}; "
            f"border: 1px solid {t['border_soft']}; border-radius: 10px; padding: 10px; "
            f"font-family: Consolas, 'Cascadia Mono', 'Courier New', monospace; font-size: 12px; }}"
            f"QPlainTextEdit#tagLyricsEdit:focus {{ border: 1px solid {t['accent']}; }}"
            f"QPushButton#tagCloseBtn {{ background: {t['btn_bg']}; border: 1px solid {t['border_soft']}; "
            f"border-radius: 15px; color: {t['fg']}; font-size: 12px; font-weight: 700; }}"
            f"QPushButton#tagCloseBtn:hover {{ background: {t['btn_hov']}; }}"
            f"QPushButton#tagGhostBtn {{ background: {t['btn_bg']}; border: 1px solid {t['border']}; "
            f"border-radius: 8px; color: {t['fg']}; padding: 6px 14px; font-size: 11.5px; font-weight: 600; }}"
            f"QPushButton#tagGhostBtn:hover {{ background: {t['btn_hov']}; }}"
            f"QPushButton#tagGhostBtn:disabled {{ color: {t['dis_fg']}; background: {t['dis_bg']}; border-color: {t['border_soft']}; }}"
            f"QPushButton#tagSubtleBtn {{ background: transparent; border: 1px solid {t['border_soft']}; "
            f"border-radius: 8px; color: {t['sub']}; padding: 6px 12px; font-size: 11.5px; font-weight: 600; }}"
            f"QPushButton#tagSubtleBtn:hover {{ background: {t['btn_bg']}; color: {t['fg']}; }}"
            f"QPushButton#tagFieldReset {{ background: {t['btn_bg']}; border: 1px solid {t['border_soft']}; "
            f"border-radius: 8px; color: {t['accent']}; font-size: 13px; font-weight: 700; padding: 0; }}"
            f"QPushButton#tagFieldReset:hover {{ background: {t['btn_hov']}; }}"
            f"QPushButton#tagApplyBtn {{ background: {t['accent']}; color: #051014; border: none; "
            f"border-radius: 8px; padding: 6px 20px; font-size: 12px; font-weight: 700; }}"
            f"QPushButton#tagApplyBtn:hover {{ background: {t['accent_hov']}; }}"
            f"QPushButton#tagApplyBtn:disabled {{ background: {t['dis_bg']}; color: {t['dis_fg']}; }}"
            f"QPushButton#tagTabBtn {{ background: transparent; border: none; border-radius: 7px; "
            f"color: {t['sub']}; padding: 5px 8px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton#tagTabBtn:hover {{ color: {t['fg']}; }}"
            f"QPushButton#tagTabBtn[active=\"true\"] {{ background: {t['accent']}; color: #051014; font-weight: 700; }}"
            f"QComboBox#tagSrcCombo {{ background: {t['input_bg']}; color: {t['fg']}; border: 1px solid {t['border_soft']}; "
            f"border-radius: 8px; padding: 4px 8px; font-size: 11px; min-height: 26px; }}"
            f"QComboBox#tagSrcCombo::drop-down {{ border: none; width: 18px; }}"
            f"QComboBox#tagSrcCombo QAbstractItemView {{ background: {t['card']}; color: {t['fg']}; "
            f"selection-background-color: {t['accent']}; selection-color: #051014; border: 1px solid {t['border']}; }}"
        )
        self.preview_widget.set_theme(t["accent"], t["is_dark"])
        if self.isVisible():
            self._refresh_art_view()
            self._refresh_lyrics_view()

    def _style_badge_label(self, lbl, text, t):
        lbl.setText(text)
        if text.startswith("From ") or text in (
            "Found", "Custom", "New Local Image", "Imported", "Imported File", "Exported", "Edited",
        ):
            bg, fg, bd = t["accent"], "#051014", t["accent"]
        elif text == "Searching\u2026":
            bg, fg, bd = "rgba(243,196,107,38)", "#f3c46b", "rgba(243,196,107,130)"
        elif text == "Failed":
            bg, fg, bd = "rgba(255,107,107,38)", "#ff8585", "rgba(255,107,107,140)"
        elif text in ("Embedded", "Online", "Cached", "Cached Online"):
            bg = "rgba(255,255,255,28)" if t["is_dark"] else "rgba(20,26,36,22)"
            fg = t["fg"]
            bd = t["border"]
        else:
            bg = "rgba(255,255,255,14)" if t["is_dark"] else "rgba(20,26,36,12)"
            fg = t["muted"]
            bd = t["border_soft"]
        lbl.setStyleSheet(
            f"background: {bg}; color: {fg}; border: 1px solid {bd}; "
            "border-radius: 10px; padding: 2px 10px; font-size: 10.5px; font-weight: 700;"
        )

    # ------------------------------------------------------------ artwork helpers
    def _load_embedded_pixmaps(self, path):
        pms = {}
        if not path or not os.path.isfile(path):
            return pms
        try:
            arts = extract_embedded_artworks(path)
            for role, raw in arts.items():
                if not raw:
                    continue
                pm = QPixmap()
                if pm.loadFromData(raw):
                    pms[role] = pm
        except Exception:
            pass
        return pms

    def _load_embedded_pixmap(self, path):
        return self._load_embedded_pixmaps(path).get("song")

    def _load_path_pixmap(self, path):
        if not path or not os.path.isfile(path):
            return None
        pm = QPixmap(path)
        return pm if not pm.isNull() else None

    def _load_online_artist_pixmap(self, name):
        nm = (name or "").strip()
        if not nm or self.photo_fetcher is None:
            return None
        key = nm.lower()
        if key in self._online_artist_cache:
            return self._online_artist_cache[key]
        pm = None
        try:
            cached = self.photo_fetcher.get_cached(nm)
            if cached and os.path.isfile(cached):
                pm = self._load_path_pixmap(cached)
        except Exception:
            pm = None
        self._online_artist_cache[key] = pm
        return pm

    def _target_for_tab(self, tab):
        """Return (entity_kind, db_key, display_name, is_circular)."""
        if self._mode == "entity":
            return (
                self._entity_kind,
                self._entity_key,
                self._entity_name or self._entity_key,
                self._entity_kind in ("artist", "composer"),
            )
        if tab == "song":
            return ("song", self._path, "this song", False)
        if tab == "album":
            alb = self.edits["album"].text().strip()
            aa = self.edits["album_artist"].text().strip() or self._first_tag("artist")
            key = f"{alb}::{aa}" if alb else ""
            return ("album", key, alb, False)
        if tab == "artist":
            nm = self._first_tag("artist")
            return ("artist", nm, nm, True)
        if tab == "composer":
            nm = self._first_tag("composer")
            return ("composer", nm, nm, True)
        return ("song", self._path, "this song", False)

    def _first_tag(self, field):
        raw = self.edits[field].text().strip() if field in self.edits else ""
        if not raw:
            return ""
        parts = split_multi_tag(raw)
        return parts[0] if parts else raw

    def _resolve_art_state(self, tab):
        """Return (pixmap, badge_text, hint_text, can_reset, upload_enabled)."""
        ek, db_key, disp, _circ = self._target_for_tab(tab)
        if not db_key:
            return (None, "None", f"Enter {ek} name first to set artwork.", False, False)

        pending = self._pending_art.get(tab)
        if ek == "song":
            ov = self.db.get_track_override(self._path) or {}
            custom_p = ov.get("song_art_path") or ""
            has_ov = bool(custom_p and os.path.isfile(custom_p))
            fallback_pm = self._embedded_pms.get("song") or self._embedded_pm
            fallback_lbl = "Embedded" if fallback_pm is not None else "None"
        else:
            custom_p = self.db.get_entity_art_override(ek, db_key)
            has_ov = bool(custom_p and os.path.isfile(custom_p))
            if ek == "artist":
                emb_artist = self._embedded_pms.get("artist")
                if emb_artist is not None:
                    fallback_pm = emb_artist
                    fallback_lbl = "Embedded"
                else:
                    fallback_pm = self._load_online_artist_pixmap(disp)
                    fallback_lbl = "Online" if fallback_pm is not None else "None"
            elif ek == "album":
                fallback_pm = self._embedded_pms.get("album") or self._embedded_pms.get("song") or self._embedded_pm
                fallback_lbl = "Embedded" if fallback_pm is not None else "None"
            elif ek == "composer":
                fallback_pm = self._embedded_pms.get("composer")
                fallback_lbl = "Embedded" if fallback_pm is not None else "None"
            else:
                fallback_pm = None
                fallback_lbl = "None"

        if pending:
            return (
                self._load_path_pixmap(pending),
                "Pending",
                "New image ready \u2014 click Save Changes to apply.",
                True,
                True,
            )
        if pending == "":
            return (
                fallback_pm,
                fallback_lbl,
                "Custom artwork will be reset to original on Save.",
                False,
                True,
            )
        if has_ov:
            return (
                self._load_path_pixmap(custom_p),
                "Custom",
                "Square image, up to 1000\u00d71000 px",
                True,
                True,
            )
        if fallback_pm is not None:
            return (
                fallback_pm,
                fallback_lbl,
                "Square image, up to 1000\u00d71000 px",
                False,
                True,
            )
        return (
            None,
            "None",
            "Square image, up to 1000\u00d71000 px",
            False,
            True,
        )

    def _populate_src_combo(self, tab):
        want_kind = "person" if tab in ("artist", "composer") else "release"
        want_sid = self._fetch_source_by_tab.get(tab, "auto")
        if self._src_combo_kind != want_kind:
            opts = ART_SOURCES_PERSON if want_kind == "person" else ART_SOURCES_RELEASE
            self.src_box.blockSignals(True)
            self.src_box.clear()
            for sid, slabel in opts:
                self.src_box.addItem(slabel, sid)
            self.src_box.blockSignals(False)
            self._src_combo_kind = want_kind
        idx = self.src_box.findData(want_sid)
        if idx >= 0 and self.src_box.currentIndex() != idx:
            self.src_box.blockSignals(True)
            self.src_box.setCurrentIndex(idx)
            self.src_box.blockSignals(False)

    def _on_src_changed(self, _idx):
        tab = self._active_tab if self._mode == "track" else self._entity_kind
        sid = self.src_box.currentData()
        if sid:
            self._fetch_source_by_tab[tab] = str(sid)
            if self._fetch_state.get(tab) == "error":
                self._fetch_state[tab] = ""
                self._fetch_msg[tab] = ""
                self._refresh_art_view()

    def _can_fetch_online(self, tab):
        if self._mode == "entity":
            return bool(self._entity_name or self._entity_key)
        if tab in ("artist", "composer"):
            return bool(self._first_tag(tab))
        return bool(self._first_tag("artist") or self.edits["album"].text().strip() or self.edits["title"].text().strip())

    def _start_online_fetch(self, auto_silent=False):
        tab = self._active_tab if self._mode == "track" else self._entity_kind
        if not self._can_fetch_online(tab):
            if not auto_silent:
                self._fetch_state[tab] = "error"
                self._fetch_msg[tab] = "Enter an artist, album, or title name first."
                self._refresh_art_view()
            return
        self._populate_src_combo(tab)
        src_id = self._fetch_source_by_tab.get(tab, "auto")
        if self._mode == "entity":
            ek = self._entity_kind
            nm = self._entity_name or self._entity_key.split("::")[0]
            aa = self._entity_key.split("::", 1)[1] if ("::" in self._entity_key) else ""
            artist = nm if ek == "artist" else aa
            album = nm if ek == "album" else ""
            title = ""
        else:
            ek = tab
            nm = self._first_tag(tab) if tab in ("artist", "composer") else ""
            artist = self._first_tag("artist") or self.edits["album_artist"].text().strip()
            album = self.edits["album"].text().strip()
            title = self.edits["title"].text().strip() if tab == "song" else ""

        self._fetch_seq += 1
        req_id = self._fetch_seq
        self._fetch_state[tab] = "busy"
        src_lbl = self.src_box.currentText() if hasattr(self, "src_box") else src_id
        self._fetch_msg[tab] = f"Searching {src_lbl}\u2026"
        self._refresh_art_view()

        def _worker():
            saved, used, err = fetch_online_artwork(
                ek, name=nm, artist=artist, album=album, title=title,
                source=src_id, dest_dir=self.custom_art_dir, max_dim=1000,
            )
            self._fetchFinished.emit(req_id, tab, saved, used, err)

        threading.Thread(target=_worker, name="ArtSourceFetch", daemon=True).start()

    def _on_fetch_finished(self, req_id, tab, saved_path, used_label, err_msg):
        if req_id != self._fetch_seq:
            return
        if saved_path and os.path.isfile(saved_path):
            self._pending_art[tab] = saved_path
            self._pending_src_label[tab] = used_label or "Online"
            self._fetch_state[tab] = "ok"
            self._fetch_msg[tab] = f"Loaded from {used_label} \u2014 click Save Changes to apply."
        else:
            self._fetch_state[tab] = "error"
            reason = err_msg or "No image found"
            self._fetch_msg[tab] = f"{reason} \u2014 try another source."
        self._refresh_art_view()
        self.preview_widget.repaint()

    def _resolve_art_state(self, tab):
        """Return (pixmap, badge_text, hint_text, can_reset, upload_enabled)."""
        ek, db_key, disp, _circ = self._target_for_tab(tab)
        if not db_key:
            return (None, "None", f"Enter {ek} name first to set artwork.", False, False)

        pending = self._pending_art.get(tab)
        if ek == "song":
            ov = self.db.get_track_override(self._path) or {}
            custom_p = ov.get("song_art_path") or ""
            has_ov = bool(custom_p and os.path.isfile(custom_p))
            fallback_pm = self._embedded_pms.get("song") or self._embedded_pm
            fallback_lbl = "Embedded" if fallback_pm is not None else "None"
        else:
            custom_p = self.db.get_entity_art_override(ek, db_key)
            has_ov = bool(custom_p and os.path.isfile(custom_p))
            if ek == "artist":
                emb_artist = self._embedded_pms.get("artist")
                if emb_artist is not None:
                    fallback_pm = emb_artist
                    fallback_lbl = "Embedded"
                else:
                    fallback_pm = self._load_online_artist_pixmap(disp)
                    fallback_lbl = "Online" if fallback_pm is not None else "None"
            elif ek == "album":
                fallback_pm = self._embedded_pms.get("album") or self._embedded_pms.get("song") or self._embedded_pm
                fallback_lbl = "Embedded" if fallback_pm is not None else "None"
            elif ek == "composer":
                fallback_pm = self._embedded_pms.get("composer")
                fallback_lbl = "Embedded" if fallback_pm is not None else "None"
            else:
                fallback_pm = None
                fallback_lbl = "None"

        if pending:
            src_name = self._pending_src_label.get(tab) or "Local File"
            badge = f"From {src_name}" if src_name != "Local File" else "New Local Image"
            hint = f"Preview ready ({src_name}) \u2014 click Save Changes to keep it."
            return (self._load_path_pixmap(pending), badge, hint, True, True)
        if pending == "":
            return (
                fallback_pm,
                fallback_lbl,
                "Custom artwork will be reset to original on Save.",
                False,
                True,
            )
        if has_ov:
            return (
                self._load_path_pixmap(custom_p),
                "Custom",
                "Saved custom artwork. Pick a source or upload to replace.",
                True,
                True,
            )
        if fallback_pm is not None:
            return (
                fallback_pm,
                fallback_lbl,
                "Square image, up to 1000\u00d71000 px",
                False,
                True,
            )
        return (
            None,
            "None",
            "Square image, up to 1000\u00d71000 px",
            False,
            True,
        )

    def _apply_tab_btn_styles(self, t):
        acc_c = QColor(t["accent"])
        if acc_c.isValid():
            sub_bg = f"rgba({acc_c.red()},{acc_c.green()},{acc_c.blue()},{64 if t['is_dark'] else 78})"
            sub_bd = t["accent"]
        else:
            sub_bg = t["accent"]
            sub_bd = t["accent"]
        sub_fg = "#ffffff" if t["is_dark"] else "#0a1014"
        for tid, btn in self._tab_btns.items():
            is_act = (tid == self._active_tab)
            if is_act:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {sub_bg}; border: 1px solid {sub_bd}; border-radius: 7px; "
                    f"color: {sub_fg}; padding: 4px 8px; font-size: 11px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: transparent; border: 1px solid transparent; border-radius: 7px; "
                    f"color: {t['sub']}; padding: 4px 8px; font-size: 11px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {t['fg']}; background: rgba(255,255,255,14); }}"
                )
        for mid, btn in self._main_tab_btns.items():
            is_act = (mid == self._main_tab)
            if is_act:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {t['accent']}; border: none; border-radius: 7px; "
                    f"color: #051014; padding: 5px 8px; font-size: 11px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: transparent; border: none; border-radius: 7px; "
                    f"color: {t['sub']}; padding: 5px 8px; font-size: 11px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {t['fg']}; }}"
                )

    def _refresh_art_view(self):
        t = self._theme_tokens()
        tab = self._active_tab if self._mode == "track" else self._entity_kind
        _ek, _db_key, disp, is_circ = self._target_for_tab(tab)
        pm, badge, hint, can_reset, up_enabled = self._resolve_art_state(tab)

        self._populate_src_combo(tab)
        fstate = self._fetch_state.get(tab, "")
        is_busy = (fstate == "busy")
        can_fetch = (not is_busy) and self._can_fetch_online(tab)
        self.src_box.setEnabled(not is_busy)
        self.fetch_btn.setEnabled(can_fetch)
        if is_busy:
            badge = "Searching\u2026"
            hint = self._fetch_msg.get(tab) or "Searching online\u2026"
            self.fetch_btn.setText("Searching\u2026")
        elif fstate == "error":
            badge = "Failed"
            hint = self._fetch_msg.get(tab) or "Fetch failed \u2014 try another source."
            self.fetch_btn.setText("Retry")
        else:
            if fstate == "ok" and self._fetch_msg.get(tab):
                hint = self._fetch_msg[tab]
            self.fetch_btn.setText("Fetch Online")

        prev_sz = 160 if self._mode == "track" else 220
        self.preview_widget.configure(prev_sz, is_circ, enabled=up_enabled)
        empty_txt = "Drop image\nor click" if up_enabled else f"No {tab} name"
        self.preview_widget.set_pixmap(pm, empty_text=empty_txt)

        self.badge_lbl.setText(badge)
        self._style_badge_label(self.badge_lbl, badge, t)

        self.hint_lbl.setText(hint)
        self.upload_btn.setEnabled(up_enabled)
        self.reset_art_btn.setVisible(can_reset)
        self.reset_art_btn.setEnabled(can_reset)

        self._apply_tab_btn_styles(t)

        self._update_dirty_state()

    def _select_main_tab(self, tab_id):
        if self._mode != "track" or tab_id not in self._main_tab_btns:
            return
        if tab_id == self._main_tab:
            return
        self._main_tab = tab_id
        self.body_stack.setCurrentIndex(0 if tab_id == "info" else 1)
        self._apply_tab_btn_styles(self._theme_tokens())
        if tab_id == "lyrics":
            self._refresh_lyrics_view()
        else:
            self._refresh_art_view()
        self._fit_to_parent()

    # ------------------------------------------------------------ lyrics helpers
    def _on_lyr_src_changed(self, _idx):
        sid = self.lyr_src_box.currentData()
        if sid:
            self._lyr_source_id = str(sid)
            if self._lyr_fetch_state == "error":
                self._lyr_fetch_state = ""
                self._lyr_fetch_msg = ""
                self._refresh_lyrics_view()

    def _on_lyrics_text_changed(self):
        if self._mode != "track":
            return
        cur = self.lyr_edit.toPlainText().replace("\r\n", "\n").strip()
        if self._lyr_pending_reset and cur != self._orig_lyrics_fallback.replace("\r\n", "\n").strip():
            self._lyr_pending_reset = False
        if self._lyr_fetch_state != "busy":
            self._lyr_src_label = "Manual Edit"
            self._lyr_fetch_state = ""
            self._lyr_fetch_msg = ""
        self._refresh_lyrics_view()

    def _lyrics_dirty(self):
        if self._mode != "track":
            return False
        if self._lyr_pending_reset and bool(self._orig_lyrics_override.strip()):
            return True
        cur = self.lyr_edit.toPlainText().replace("\r\n", "\n").strip()
        orig_disp = self._orig_lyrics_display.replace("\r\n", "\n").strip()
        return cur != orig_disp

    def _refresh_lyrics_view(self):
        if self._mode != "track":
            return
        t = self._theme_tokens()
        cur = self.lyr_edit.toPlainText().replace("\r\n", "\n").strip()
        orig_disp = self._orig_lyrics_display.replace("\r\n", "\n").strip()
        is_busy = (self._lyr_fetch_state == "busy")
        has_title = bool(self.edits["title"].text().strip())

        self.lyr_src_box.setEnabled(not is_busy)
        self.lyr_fetch_btn.setEnabled((not is_busy) and has_title)
        self.lyr_import_btn.setEnabled(not is_busy)
        self.lyr_export_btn.setEnabled((not is_busy) and bool(cur))

        can_reset = bool(
            (self._orig_lyrics_override.strip() and not self._lyr_pending_reset)
            or (cur != orig_disp)
        )
        self.lyr_reset_btn.setVisible(can_reset)
        self.lyr_reset_btn.setEnabled(can_reset and not is_busy)

        if is_busy:
            badge = "Searching\u2026"
            hint = self._lyr_fetch_msg or "Searching online\u2026"
            self.lyr_fetch_btn.setText("Searching\u2026")
        elif self._lyr_fetch_state == "error":
            badge = "Failed"
            hint = self._lyr_fetch_msg or "Not found \u2014 try another repository."
            self.lyr_fetch_btn.setText("Retry")
        elif self._lyr_fetch_state == "exported":
            badge = "Exported"
            hint = self._lyr_fetch_msg or "Saved lyrics file."
            self.lyr_fetch_btn.setText("Fetch Online")
        else:
            self.lyr_fetch_btn.setText("Fetch Online")
            if self._lyr_pending_reset:
                fb_map = {"embedded": "Embedded", "cached": "Cached", "none": "None"}
                badge = fb_map.get(self._orig_lyrics_fallback_src, "None")
                hint = "Custom lyrics will be cleared on Save Changes."
            elif cur != orig_disp:
                if self._lyr_fetch_state == "imported" or self._lyr_src_label == "Local File":
                    badge = "Imported"
                    hint = self._lyr_fetch_msg or "Click Save Changes to apply."
                elif self._lyr_fetch_state == "ok" and self._lyr_src_label:
                    badge = "Found"
                    hint = self._lyr_fetch_msg or f"From {self._lyr_src_label} \u2014 click Save Changes to apply."
                else:
                    badge = "Edited" if cur else "None"
                    hint = (
                        "Unsaved edits \u2014 click Save Changes to keep them."
                        if cur else "Clearing text will remove custom lyrics on Save Changes."
                    )
            elif self._lyr_fetch_state == "ok" and self._lyr_src_label:
                badge = "Found"
                hint = self._lyr_fetch_msg or f"From {self._lyr_src_label}."
            elif self._orig_lyrics_override.strip():
                badge = "Custom"
                hint = "Saved custom lyrics. Edit, import, export, or replace."
            elif self._orig_lyrics_fallback_src == "embedded":
                badge = "Embedded"
                hint = "From audio tag / sidecar .lrc file."
            elif self._orig_lyrics_fallback_src == "cached":
                badge = "Cached"
                hint = "From local cache. Pick a repository to fetch others."
            else:
                badge = "None"
                hint = "Paste lyrics below, import a file, or click Fetch Online."

        self._style_badge_label(self.lyr_badge_lbl, badge, t)
        if cur:
            is_syn = _looks_synced_lrc(cur)
            fmt_txt = "Synced (.lrc)" if is_syn else "Plain"
            fg_col = t["accent"] if is_syn else t["sub"]
            bd_col = t["accent"] if is_syn else t["border_soft"]
            bg_col = (
                f"rgba({QColor(t['accent']).red()},{QColor(t['accent']).green()},{QColor(t['accent']).blue()},28)"
                if is_syn else ("rgba(255,255,255,16)" if t["is_dark"] else "rgba(20,26,36,14)")
            )
            self.lyr_fmt_lbl.setText(fmt_txt)
            self.lyr_fmt_lbl.setStyleSheet(
                f"background: {bg_col}; color: {fg_col}; border: 1px solid {bd_col}; "
                "border-radius: 10px; padding: 2px 9px; font-size: 10.5px; font-weight: 700;"
            )
            self.lyr_fmt_lbl.show()
        else:
            self.lyr_fmt_lbl.hide()

        self.lyr_hint_lbl.setText(hint)
        self._update_dirty_state()

    def _start_lyrics_fetch(self):
        title = self.edits["title"].text().strip()
        if not title:
            self._lyr_fetch_state = "error"
            self._lyr_fetch_msg = "Enter a song title on the Info tab first."
            self._refresh_lyrics_view()
            return
        artist = self.edits["artist"].text().strip() or self.edits["album_artist"].text().strip()
        album = self.edits["album"].text().strip()
        src_id = self._lyr_source_id or "auto"
        src_lbl = self.lyr_src_box.currentText()
        dur = float(self._lyr_duration or 0.0)

        self._lyr_fetch_seq += 1
        req_id = self._lyr_fetch_seq
        self._lyr_fetch_state = "busy"
        self._lyr_fetch_msg = f"Checking {src_lbl}\u2026"
        self._refresh_lyrics_view()

        def _worker():
            txt, is_syn, used, err = fetch_online_lyrics(
                artist=artist, title=title, album=album, duration=dur, source=src_id,
            )
            self._lyricsFetchFinished.emit(req_id, txt, bool(is_syn), used, err)

        threading.Thread(target=_worker, name="LyricsSourceFetch", daemon=True).start()

    def _on_lyrics_fetch_finished(self, req_id, lyrics_txt, is_synced, used_label, err_msg):
        if req_id != self._lyr_fetch_seq:
            return
        if lyrics_txt and lyrics_txt.strip():
            self._lyr_pending_reset = False
            self._lyr_src_label = used_label or "Online"
            self._lyr_fetch_state = "ok"
            kind_txt = "synced" if is_synced else "plain"
            self._lyr_fetch_msg = f"From {self._lyr_src_label} ({kind_txt}) \u2014 click Save Changes to apply."
            self.lyr_edit.blockSignals(True)
            self.lyr_edit.setPlainText(lyrics_txt)
            self.lyr_edit.blockSignals(False)
        else:
            self._lyr_fetch_state = "error"
            reason = err_msg or "Not found"
            self._lyr_fetch_msg = f"{reason} \u2014 try another repository."
        self._refresh_lyrics_view()
        self.lyr_badge_lbl.repaint()
        self.lyr_edit.repaint()

    def _import_lyrics_file(self):
        fp, _ = QFileDialog.getOpenFileName(
            self,
            "Import Lyrics File",
            os.path.dirname(self._path) if self._path else "",
            "Lyrics (*.lrc *.txt);;All Files (*.*)",
        )
        if not fp:
            return
        try:
            with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                txt = f.read().replace("\r\n", "\n").strip()
        except OSError as exc:
            self._lyr_fetch_state = "error"
            self._lyr_fetch_msg = f"Could not read file ({type(exc).__name__})."
            self._refresh_lyrics_view()
            return
        if not txt:
            self._lyr_fetch_state = "error"
            self._lyr_fetch_msg = "Selected file is empty."
            self._refresh_lyrics_view()
            return
        self._lyr_pending_reset = False
        self._lyr_src_label = "Local File"
        self._lyr_fetch_state = "imported"
        self._lyr_fetch_msg = f"{os.path.basename(fp)} \u2014 click Save Changes to apply."
        self.lyr_edit.blockSignals(True)
        self.lyr_edit.setPlainText(txt)
        self.lyr_edit.blockSignals(False)
        self._refresh_lyrics_view()

    def _export_lyrics_file(self):
        raw_txt = self.lyr_edit.toPlainText().replace("\r\n", "\n").strip()
        if not raw_txt:
            return
        is_syn = _looks_synced_lrc(raw_txt)
        default_ext = ".lrc" if is_syn else ".txt"
        if self._path:
            default_path = os.path.splitext(self._path)[0] + default_ext
        else:
            stem = self.edits["title"].text().strip() or "lyrics"
            default_path = stem + default_ext
        flt = (
            "LRC Lyrics (*.lrc);;Plain Text (*.txt);;All Files (*.*)"
            if is_syn else
            "Plain Text (*.txt);;LRC Lyrics (*.lrc);;All Files (*.*)"
        )
        fp, _sel = QFileDialog.getSaveFileName(self, "Export Lyrics File", default_path, flt)
        if not fp:
            return
        root, ext = os.path.splitext(fp)
        if not ext:
            ext = default_ext
            fp = root + ext
        out_txt = format_lyrics_for_export(
            raw_txt,
            ext=ext,
            title=self.edits["title"].text().strip(),
            artist=self.edits["artist"].text().strip(),
            album=self.edits["album"].text().strip(),
            duration_sec=float(self._lyr_duration or 0.0),
        )
        try:
            with open(fp, "w", encoding="utf-8", newline="\n") as f:
                f.write(out_txt)
        except OSError as exc:
            self._lyr_fetch_state = "error"
            self._lyr_fetch_msg = f"Export failed ({type(exc).__name__})."
            self._refresh_lyrics_view()
            return
        self._lyr_fetch_state = "exported"
        self._lyr_fetch_msg = f"Saved {os.path.basename(fp)}"
        self._refresh_lyrics_view()

    def _reset_lyrics(self):
        self._lyr_fetch_seq += 1
        self._lyr_fetch_state = ""
        self._lyr_fetch_msg = ""
        self._lyr_src_label = ""
        self._lyr_pending_reset = bool(self._orig_lyrics_override.strip())
        self.lyr_edit.blockSignals(True)
        self.lyr_edit.setPlainText(self._orig_lyrics_fallback)
        self.lyr_edit.blockSignals(False)
        self._refresh_lyrics_view()

    def _select_art_tab(self, tab_id):
        if tab_id in self._tab_btns and tab_id != self._active_tab:
            self._active_tab = tab_id
            self._refresh_art_view()

    # ------------------------------------------------------------ dirty / reset tracking
    def _is_dirty(self):
        if self._mode == "track":
            for k, orig in self._orig_fields.items():
                if self.edits[k].text().strip() != orig:
                    return True
            if any(v is not None for v in self._pending_art.values()):
                return True
            return self._lyrics_dirty()
        return self._pending_art.get(self._entity_kind) is not None

    def _update_dirty_state(self):
        dirty = self._is_dirty()
        self.apply_btn.setEnabled(dirty)

    def _on_field_changed(self, key):
        if self._mode != "track":
            return
        changed = self.edits[key].text().strip() != self._orig_fields.get(key, "")
        self._field_resets[key].setVisible(changed)
        if key in ("artist", "album", "album_artist", "composer") and self._active_tab == key:
            self._refresh_art_view()
        elif key == "album_artist" and self._active_tab == "album":
            self._refresh_art_view()
        else:
            self._update_dirty_state()

    def _reset_field(self, key):
        if key in self._orig_fields:
            self.edits[key].setText(self._orig_fields[key])
            self._field_resets[key].setVisible(False)
            self._refresh_art_view()

    # ------------------------------------------------------------ size fitting
    def _fit_to_parent(self):
        if self.parent() is not None:
            pr = self.parent().rect()
            self.setGeometry(pr)
            self._scroll.setMaximumHeight(max(240, pr.height() - 40))
            self._scroll.setMaximumWidth(max(320, pr.width() - 40))
        self.box.adjustSize()
        self.box.setFixedHeight(self.box.sizeHint().height())

    # ------------------------------------------------------------ public openers
    def open_track(self, path):
        self._mode = "track"
        self._main_tab = "info"
        self._path = path
        self._active_tab = "song"
        self._pending_art = {"song": None, "album": None, "artist": None, "composer": None}
        self._online_artist_cache.clear()

        eff = self.db.get_effective_track(path)
        self.hdr_lbl.setText("Edit Song")
        self.sub_lbl.setText("In-app overlay only \u2014 original audio file is never modified.")
        self.sub_lbl.show()
        self.main_tabs_wrap.show()
        self.body_stack.setCurrentIndex(0)
        self.tabs_wrap.show()
        self.fields_wrap.show()
        self.art_col.setFixedWidth(272)
        self.box.setFixedWidth(680)
        self.hint_lbl.setFixedWidth(260)

        self._orig_fields = {}
        for k in ("title", "artist", "album_artist", "album", "composer"):
            val = str(eff.get(k) or "").strip()
            self._orig_fields[k] = val
            self.edits[k].blockSignals(True)
            self.edits[k].setText(val)
            self.edits[k].blockSignals(False)
            self._field_resets[k].setVisible(False)

        self._lyr_duration = float(eff.get("duration") or 0.0)
        self._lyr_fetch_seq += 1
        self._lyr_fetch_state = ""
        self._lyr_fetch_msg = ""
        self._lyr_src_label = ""
        self._lyr_pending_reset = False

        emb_txt = ""
        if callable(self._read_embedded_lyrics_fn):
            try:
                emb_txt = (self._read_embedded_lyrics_fn(path) or "").replace("\r\n", "\n").strip()
            except Exception:
                emb_txt = ""
        cached_txt = ""
        if not emb_txt and self.lyrics_fetcher is not None:
            try:
                cached_txt = (
                    self.lyrics_fetcher.get_cached_lrc(
                        self._orig_fields.get("title", ""),
                        self._orig_fields.get("artist", ""),
                        self._orig_fields.get("album", ""),
                    ) or ""
                ).replace("\r\n", "\n").strip()
            except Exception:
                cached_txt = ""
        if emb_txt:
            self._orig_lyrics_fallback = emb_txt
            self._orig_lyrics_fallback_src = "embedded"
        elif cached_txt:
            self._orig_lyrics_fallback = cached_txt
            self._orig_lyrics_fallback_src = "cached"
        else:
            self._orig_lyrics_fallback = ""
            self._orig_lyrics_fallback_src = "none"

        ov = self.db.get_track_override(path) or {}
        ov_lrc = str(ov.get("lyrics_override") or "").replace("\r\n", "\n").strip()
        self._orig_lyrics_override = ov_lrc
        self._orig_lyrics_display = ov_lrc if ov_lrc else self._orig_lyrics_fallback
        self.lyr_edit.blockSignals(True)
        self.lyr_edit.setPlainText(self._orig_lyrics_display)
        self.lyr_edit.blockSignals(False)

        self._embedded_pms = self._load_embedded_pixmaps(path)
        self._embedded_pm = self._embedded_pms.get("song")
        self._fetch_seq += 1
        self._fetch_state = {"song": "", "album": "", "artist": "", "composer": ""}
        self._fetch_msg = {"song": "", "album": "", "artist": "", "composer": ""}
        self._pending_src_label = {"song": "", "album": "", "artist": "", "composer": ""}
        self.file_lbl.setText(os.path.basename(path))

        self.refresh_theme()
        self._refresh_art_view()
        self._refresh_lyrics_view()
        self.show()
        self._fit_to_parent()
        self.raise_()
        # Auto-fetch online ONLY when the song has neither custom nor embedded art
        has_custom = bool((ov.get("song_art_path") or "") and os.path.isfile(ov.get("song_art_path") or ""))
        if not has_custom and self._embedded_pm is None and self._can_fetch_online("song"):
            self._start_online_fetch(auto_silent=True)

    def open_entity_art(self, kind, key, display_name="", sample_path=""):
        self._mode = "entity"
        self._main_tab = "info"
        self._entity_kind = kind
        self._entity_key = key
        self._entity_name = display_name or key
        self._sample_path = sample_path or ""
        self._active_tab = kind
        self._pending_art = {"song": None, "album": None, "artist": None, "composer": None}
        self._online_artist_cache.clear()
        self._lyr_fetch_seq += 1

        self.hdr_lbl.setText(f"{kind.title()} Artwork \u2014 {self._entity_name}")
        self.sub_lbl.setText("Saved locally inside EQ Player \u2014 overrides online/embedded art.")
        self.sub_lbl.show()
        self.main_tabs_wrap.hide()
        self.body_stack.setCurrentIndex(0)
        self.tabs_wrap.hide()
        self.fields_wrap.hide()
        self.art_col.setMinimumWidth(0)
        self.art_col.setMaximumWidth(16777215)
        self.box.setFixedWidth(440)
        self.hint_lbl.setFixedWidth(360)
        self.file_lbl.setText("")

        self._embedded_pms = self._load_embedded_pixmaps(self._sample_path) if self._sample_path else {}
        self._embedded_pm = self._embedded_pms.get(kind) or (self._embedded_pms.get("song") if kind == "album" else None)
        self._fetch_seq += 1
        self._fetch_state = {"song": "", "album": "", "artist": "", "composer": ""}
        self._fetch_msg = {"song": "", "album": "", "artist": "", "composer": ""}
        self._pending_src_label = {"song": "", "album": "", "artist": "", "composer": ""}

        self.refresh_theme()
        self._refresh_art_view()
        self.show()
        self._fit_to_parent()
        self.raise_()

    # ------------------------------------------------------------ actions
    def _import_and_stage(self, src_path):
        tab = self._active_tab if self._mode == "track" else self._entity_kind
        try:
            saved = import_custom_art(src_path, self.custom_art_dir, max_dim=1000)
            if saved:
                self._pending_art[tab] = saved
                self._pending_src_label[tab] = "Local File"
                self._fetch_state[tab] = "ok"
                self._fetch_msg[tab] = "Local image ready \u2014 click Save Changes to keep it."
                self._refresh_art_view()
        except Exception:
            pass

    def _on_file_dropped(self, fp):
        self._import_and_stage(fp)

    def _pick_active_art(self):
        tab = self._active_tab if self._mode == "track" else self._entity_kind
        ek, db_key, disp, _ = self._target_for_tab(tab)
        if not db_key:
            return
        fp, _ = QFileDialog.getOpenFileName(
            self,
            f"Select {tab.title()} Artwork" + (f" — {disp}" if disp and disp != "this song" else ""),
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if fp:
            self._import_and_stage(fp)

    def _reset_active_art(self):
        tab = self._active_tab if self._mode == "track" else self._entity_kind
        self._pending_art[tab] = ""
        self._pending_src_label[tab] = ""
        self._fetch_state[tab] = ""
        self._fetch_msg[tab] = ""
        self._refresh_art_view()

    def _on_enter_pressed(self):
        if self.apply_btn.isEnabled():
            self._apply()

    def _apply(self):
        if not self._is_dirty():
            return
        if self._mode == "track":
            kwargs = {k: self.edits[k].text().strip() for k in ("title", "artist", "album_artist", "album", "composer")}
            if self._pending_art["song"] is not None:
                kwargs["song_art_path"] = self._pending_art["song"]
            if self._lyrics_dirty():
                kwargs["lyrics_override"] = (
                    "" if self._lyr_pending_reset
                    else self.lyr_edit.toPlainText().replace("\r\n", "\n").strip()
                )
            self.db.set_track_override(self._path, **kwargs)

            for tab in ("album", "artist", "composer"):
                val = self._pending_art.get(tab)
                if val is not None:
                    ek, db_key, _disp, _ = self._target_for_tab(tab)
                    if db_key:
                        self.db.set_entity_art_override(ek, db_key, val)
                        if callable(self.on_applied):
                            self.on_applied(ek, db_key)
            if callable(self.on_applied):
                self.on_applied("track", self._path)
        else:
            val = self._pending_art.get(self._entity_kind)
            if val is not None:
                self.db.set_entity_art_override(self._entity_kind, self._entity_key, val)
            if callable(self.on_applied):
                self.on_applied(self._entity_kind, self._entity_key)
        self.hide()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.isVisible():
            self._scroll.setMaximumHeight(max(240, self.height() - 40))
            self._scroll.setMaximumWidth(max(320, self.width() - 40))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.hide()
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            if self.lyr_edit.hasFocus() or self._main_tab == "lyrics":
                super().keyPressEvent(e)
                return
            if self.apply_btn.isEnabled():
                self._apply()
                return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):
        # Close when clicking outside the dialog card
        card_geo = self.box.geometry()
        mapped = self._scroll_host.mapTo(self, card_geo.topLeft())
        if not QRectF(mapped.x(), mapped.y(), card_geo.width(), card_geo.height()).contains(e.position()):
            self.hide()
        super().mousePressEvent(e)
