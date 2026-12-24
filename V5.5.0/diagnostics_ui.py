"""Poweramp-style 4-section Audio Diagnostics Dashboard + Capability Verdict + Full AI Report."""

import os
from PySide6.QtCore import Qt, QRectF, QTimer, QPropertyAnimation, QEasingCurve, Property
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPen, QBrush, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit,
    QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from diagnostics import (
    build_diagnostics_report, detect_endpoint_category,
    get_codec_readiness, get_system_hardware_info,
)


def _score_color(score):
    if score >= 85:
        return QColor("#2ce59b")
    if score >= 68:
        return QColor("#f3c46b")
    return QColor("#ff6b6b")


def _verdict_for(exclusive_on, underruns, dsp_pct, has_error):
    if has_error or underruns >= 3 or dsp_pct >= 75.0:
        return (
            "BOTTLENECKED",
            "#ff6b6b",
            "High DSP load, stream error, or buffer underruns detected — raise buffer size or disable heavy visuals.",
        )
    if exclusive_on and underruns == 0:
        return (
            "OPTIMAL (BIT-PERFECT)",
            "#2ce59b",
            "WASAPI Exclusive active, zero underruns, and DSP headroom is clean.",
        )
    return (
        "CAPABLE (SHARED / RESAMPLING)",
        "#f3c46b",
        "Playback is smooth, but Windows Shared/MME mode is active — switch to WASAPI Exclusive for direct hardware output.",
    )


class _ScoreRing(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(88, 88)
        self._val = 0.0
        self._target = 0.0

    def get_val(self):
        return self._val

    def set_val(self, v):
        self._val = float(v)
        self.update()

    val = Property(float, get_val, set_val)

    def animate_to(self, target):
        self._target = max(0.0, min(100.0, float(target)))
        self._anim = QPropertyAnimation(self, b"val", self)
        self._anim.setDuration(750)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(self._target)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.start()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(8, 8, self.width() - 16, self.height() - 16)
        p.setPen(QPen(QColor(255, 255, 255, 32), 7, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(rect, 0, 360 * 16)
        col = _score_color(self._val)
        p.setPen(QPen(col, 7, Qt.SolidLine, Qt.RoundCap))
        span = int(-round((self._val / 100.0) * 360.0) * 16)
        p.drawArc(rect, 90 * 16, span)
        p.setPen(QColor("#f2f6fa"))
        p.setFont(QFont("Segoe UI", 20, QFont.Bold))
        p.drawText(rect, Qt.AlignCenter, f"{int(round(self._val))}")
        p.end()


class _HealthBar(QWidget):
    def __init__(self, score=100, parent=None):
        super().__init__(parent)
        self.setFixedHeight(6)
        self._score = max(0, min(100, int(score)))

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0, 0, self.width(), self.height())
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor(255, 255, 255, 22)))
        p.drawRoundedRect(r, 3.0, 3.0)
        w = max(4.0, (self._score / 100.0) * self.width()) if self._score > 0 else 0.0
        if w > 0:
            p.setBrush(QBrush(_score_color(self._score)))
            p.drawRoundedRect(QRectF(0, 0, w, self.height()), 3.0, 3.0)
        p.end()


class _SectionCard(QFrame):
    """Compact structured diagnostics card displaying a title, badge, and clean key-value rows."""

    def __init__(self, title, badge_text, badge_color, rows, score, is_dark=True, parent=None):
        super().__init__(parent)
        self.setObjectName("diagSectionCard")
        bg = "rgba(255,255,255,11)" if is_dark else "rgba(20,26,36,9)"
        bd = "rgba(255,255,255,26)" if is_dark else "rgba(20,26,36,24)"
        fg = "#f4f7fb" if is_dark else "#141920"
        sub = "#a9b5c2" if is_dark else "#495463"
        val_col = "#e9eff6" if is_dark else "#1a2029"
        pill_bg = "rgba(255,255,255,14)" if is_dark else "rgba(20,26,36,12)"

        self.setStyleSheet(
            f"QFrame#diagSectionCard {{ background: {bg}; border: 1px solid {bd}; border-radius: 14px; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)

        top = QHBoxLayout()
        tl = QLabel(title)
        tl.setStyleSheet(f"color: {fg}; font-size: 12.5px; font-weight: 700; background: transparent;")
        bl = QLabel(badge_text)
        bl.setStyleSheet(
            f"color: {badge_color}; font-size: 10px; font-weight: 700; "
            f"padding: 2px 8px; border-radius: 8px; background: {pill_bg};"
        )
        top.addWidget(tl, 1)
        top.addWidget(bl)
        lay.addLayout(top)

        for k, v in rows:
            r = QHBoxLayout()
            r.setSpacing(8)
            kl = QLabel(k)
            kl.setStyleSheet(f"color: {sub}; font-size: 11px; background: transparent;")
            vl = QLabel(v)
            vl.setWordWrap(True)
            vl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            vl.setStyleSheet(f"color: {val_col}; font-size: 11px; font-weight: 600; background: transparent;")
            r.addWidget(kl, 0)
            r.addWidget(vl, 1)
            lay.addLayout(r)

        lay.addStretch(1)
        lay.addWidget(_HealthBar(score))


class DiagnosticsOverlay(QWidget):
    """Poweramp-style frosted overlay: Verdict Banner + 4 Sections + Detailed Values + Copy Full Report."""

    def __init__(self, app_version, player, cfg, lib_stats_fn, discord_status_fn, fps_fn=None, has_soxr=True, parent=None):
        super().__init__(parent)
        self.app_version = app_version
        self.player = player
        self.cfg = cfg
        self.lib_stats_fn = lib_stats_fn
        self.discord_status_fn = discord_status_fn
        self.fps_fn = fps_fn
        self.has_soxr = has_soxr
        self._report_text = ""
        self._palette = None
        self._build_ui()
        self._esc_sc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self._esc_sc.setContext(Qt.WidgetWithChildrenShortcut)
        self._esc_sc.activated.connect(self.hide)
        self.hide()

    def bind_palette(self, palette):
        self._palette = palette
        self.refresh_theme()

    def refresh_theme(self):
        if self._palette is None:
            return
        sp = self._palette.spec
        is_dark = sp["is_dark"]
        bg = "rgba(16, 20, 28, 248)" if is_dark else "rgba(246, 249, 253, 250)"
        scrim = "rgba(4, 7, 11, 210)" if is_dark else "rgba(16, 20, 28, 145)"
        fg = sp["text"]
        mut = sp["text_muted"]
        bd = "rgba(255,255,255,44)" if is_dark else "rgba(20,24,30,38)"
        self.setStyleSheet(f"DiagnosticsOverlay {{ background: {scrim}; }}")
        self.box.setStyleSheet(
            f"QFrame#diagBox {{ background: {bg}; border: 1px solid {bd}; border-radius: 18px; }}"
        )
        self.title_lbl.setStyleSheet(f"color: {fg}; font-size: 17px; font-weight: 700; background: transparent;")
        self.summary_lbl.setStyleSheet(f"color: {mut}; font-size: 11.5px; background: transparent;")

    def close_overlay(self):
        self.hide()

    def _build_ui(self):
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("DiagnosticsOverlay { background: rgba(4, 7, 11, 210); }")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.setAlignment(Qt.AlignCenter)

        self.box = QFrame()
        self.box.setMinimumSize(760, 500)
        self.box.setMaximumSize(900, 640)
        self.box.setObjectName("diagBox")
        self.box.setStyleSheet(
            "QFrame#diagBox { background: rgba(16, 20, 28, 248); "
            "border: 1px solid rgba(255,255,255,44); border-radius: 18px; }"
        )
        bl = QVBoxLayout(self.box)
        bl.setContentsMargins(20, 16, 20, 16)
        bl.setSpacing(12)

        # Capability Verdict Banner (Top)
        hdr = QHBoxLayout()
        hdr.setSpacing(14)
        self.ring = _ScoreRing()
        hdr.addWidget(self.ring)

        hinfo = QVBoxLayout()
        hinfo.setSpacing(4)
        trow = QHBoxLayout()
        self.title_lbl = QLabel("Audio Diagnostics")
        self.title_lbl.setStyleSheet("color: #f4f7fb; font-size: 17px; font-weight: 700; background: transparent;")
        self.badge_lbl = QLabel("SCANNING")
        self.badge_lbl.setStyleSheet(
            "color: #1DB9C3; font-size: 10px; font-weight: 700; padding: 3px 10px; "
            "border-radius: 9px; background: rgba(29,185,195,30);"
        )
        trow.addWidget(self.title_lbl)
        trow.addWidget(self.badge_lbl)
        trow.addStretch(1)
        hinfo.addLayout(trow)

        self.summary_lbl = QLabel("Analyzing audio pipeline, real-time DSP load, decoders, and endpoint capabilities...")
        self.summary_lbl.setWordWrap(True)
        self.summary_lbl.setStyleSheet("color: #a9b5c2; font-size: 11.5px; background: transparent;")
        hinfo.addWidget(self.summary_lbl)
        hdr.addLayout(hinfo, 1)

        close_btn = QPushButton("\u2715")
        close_btn.setFixedSize(32, 32)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setFocusPolicy(Qt.NoFocus)
        close_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,20); border: 1px solid rgba(255,255,255,36); "
            "border-radius: 16px; color: #f2f6fa; font-size: 13px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(255,255,255,40); }"
        )
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(close_btn, 0, Qt.AlignTop)
        bl.addLayout(hdr)

        # Stacked body: Page 0 = 4 Poweramp-Style Sections, Page 1 = Full Raw Detailed Values
        self.stack = QStackedWidget()

        p_cards_wrap = QScrollArea()
        p_cards_wrap.setWidgetResizable(True)
        p_cards_wrap.setFrameShape(QFrame.NoFrame)
        p_cards_wrap.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        self.cards_host = QWidget()
        self.cards_host.setStyleSheet("background: transparent;")
        self.cards_grid = QGridLayout(self.cards_host)
        self.cards_grid.setContentsMargins(0, 2, 4, 2)
        self.cards_grid.setSpacing(10)
        p_cards_wrap.setWidget(self.cards_host)
        self.stack.addWidget(p_cards_wrap)

        p_raw = QWidget()
        p_raw.setStyleSheet("background: transparent;")
        rl = QVBoxLayout(p_raw)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(8)
        self.raw_edit = QPlainTextEdit()
        self.raw_edit.setReadOnly(True)
        self.raw_edit.setStyleSheet(
            "QPlainTextEdit { background: rgba(8,12,18,225); color: #dce5ef; "
            "border: 1px solid rgba(255,255,255,28); border-radius: 10px; "
            "font-family: 'Consolas', monospace; font-size: 11px; padding: 10px; }"
        )
        rl.addWidget(self.raw_edit, 1)
        self.stack.addWidget(p_raw)

        bl.addWidget(self.stack, 1)

        # Footer — ALWAYS keeps both Copy Full Report and Detailed Values buttons!
        foot = QHBoxLayout()
        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color: #2ce59b; font-size: 11px; background: transparent;")
        foot.addWidget(self.status_lbl)
        foot.addStretch(1)

        self.copy_btn = QPushButton("Copy Full Report")
        self.copy_btn.setCursor(Qt.PointingHandCursor)
        self.copy_btn.setFocusPolicy(Qt.NoFocus)
        self.copy_btn.clicked.connect(self._copy_report)
        foot.addWidget(self.copy_btn)

        self.toggle_btn = QPushButton("Detailed Values")
        self.toggle_btn.setCursor(Qt.PointingHandCursor)
        self.toggle_btn.setFocusPolicy(Qt.NoFocus)
        self.toggle_btn.setStyleSheet(
            "QPushButton { background: rgba(29,185,195,48); border: 1px solid #1DB9C3; "
            "border-radius: 9px; padding: 6px 14px; color: #f4f7fb; font-weight: 600; }"
            "QPushButton:hover { background: rgba(29,185,195,85); }"
        )
        self.toggle_btn.clicked.connect(self._toggle_view)
        foot.addWidget(self.toggle_btn)
        bl.addLayout(foot)

        outer.addWidget(self.box, 1)

    def _toggle_view(self):
        if self.stack.currentIndex() == 0:
            self.stack.setCurrentIndex(1)
            self.toggle_btn.setText("Dashboard")
        else:
            self.stack.setCurrentIndex(0)
            self.toggle_btn.setText("Detailed Values")

    def _copy_report(self):
        if QApplication.clipboard() is not None and self._report_text:
            QApplication.clipboard().setText(self._report_text)
            self.status_lbl.setText("Full AI-ready report copied!")
            QTimer.singleShot(2500, lambda: self.status_lbl.setText(""))

    def open_scan(self):
        if self.parent() is not None:
            self.setGeometry(self.parent().rect())
        self.stack.setCurrentIndex(0)
        self.toggle_btn.setText("Detailed Values")
        self.badge_lbl.setText("SCANNING")
        self.summary_lbl.setText("Scanning audio pipeline, DSP headroom, codecs, and hardware capabilities...")
        self.ring.set_val(0)
        self.show()
        self.raise_()
        QTimer.singleShot(300, self._populate)

    def _populate(self):
        is_dark = True if self._palette is None else bool(self._palette.spec.get("is_dark", True))
        diag = self.player.diagnostics_snapshot()
        hw = get_system_hardware_info()
        codecs = get_codec_readiness()
        lib = self.lib_stats_fn() if callable(self.lib_stats_fn) else {"tracks": 0, "artists": 0, "albums": 0, "overrides": 0}
        discord_state = self.discord_status_fn() if callable(self.discord_status_fn) else "Inactive"
        vis_fps = float(self.fps_fn()) if callable(self.fps_fn) else 0.0

        # Audio pipeline metrics
        dev_lbl = str(diag.get("opened_device") or self.cfg.get("device") or "System default")
        cat = detect_endpoint_category(dev_lbl)
        mode_str = str(diag.get("opened_mode") or "Closed")
        excl_on = bool(diag.get("exclusive_active", "Exclusive" in mode_str))
        out_r = int(diag.get("out_rate") or 0)
        src_r = int(diag.get("src_rate") or 0)
        src_ext = str(diag.get("src_ext") or "")
        dt = str(diag.get("stream_dtype") or "N/A")
        bs = int(diag.get("stream_blocksize") or 0)
        lat_ms = float(diag.get("stream_latency_ms") or 0.0)
        dvc_act = bool(diag.get("dvc_active", False))
        rs_desc = str(diag.get("resampler_desc") or "Direct")
        last_err = str(diag.get("last_error") or "")
        fb_reason = str(diag.get("fallback_reason") or "")
        resampled = bool(src_r and out_r and src_r != out_r)

        if src_r and out_r:
            src_tag = f"{src_ext + ' ' if src_ext else ''}{src_r / 1000:g} kHz"
            chain_txt = f"{src_tag} \u2192 32-bit DSP \u2192 {out_r / 1000:g} kHz ({dt})"
            if resampled:
                chain_txt += " [Resampled]"
        elif out_r:
            chain_txt = f"32-bit DSP \u2192 {out_r / 1000:g} kHz ({dt})"
        else:
            chain_txt = "Idle (no active stream)"

        s1 = 96 if (excl_on and not last_err) else (80 if (out_r > 0 and not last_err) else (45 if last_err else 72))
        b1_txt = "EXCLUSIVE ACTIVE" if excl_on else ("ERROR" if last_err else "SHARED / BYPASSED")
        b1_col = "#2ce59b" if excl_on else ("#ff6b6b" if last_err else "#f3c46b")

        # Real-time DSP & visualizer performance
        dsp_last = float(diag.get("dsp_last_ms") or 0.0)
        dsp_peak = float(diag.get("dsp_peak_ms") or 0.0)
        dsp_budget = max(1.0, float(diag.get("dsp_budget_ms") or 12.0))
        dsp_pct = (dsp_last / dsp_budget) * 100.0 if dsp_last > 0 else 0.0
        underruns = int(diag.get("underrun_count") or 0)
        iso = "Isolated Process" if diag.get("isolated_process") else "In-Process"
        fps_txt = f"{vis_fps:.0f} FPS (Qt Raster/GPU)" if vis_fps > 0 else "Idle (visualizer off)"
        s2 = max(35, 100 - min(50, underruns * 12) - (25 if dsp_pct >= 75 else 0))
        b2_txt = "SMOOTH" if (underruns == 0 and dsp_pct < 60) else ("HIGH LOAD" if dsp_pct >= 75 else "CHECK XRUNS")
        b2_col = "#2ce59b" if s2 >= 85 else ("#f3c46b" if s2 >= 65 else "#ff6b6b")

        # Codec & library readiness
        decs = codecs["decoders"]
        ok_names = [k for k, v in decs.items() if v]
        miss_names = [k for k, v in decs.items() if not v]
        dec_summary = f"{codecs['ready_count']}/{codecs['total_count']} ready" + (f" (missing: {', '.join(miss_names[:2])})" if miss_names else "")
        db_txt = f"{'OK' if codecs['db_ok'] else 'Check'} ({codecs['db_size_kb']:.0f} KB)"
        s3 = 96 if (not miss_names and codecs["db_ok"]) else (82 if codecs["db_ok"] else 60)
        b3_txt = "ALL READY" if (not miss_names and codecs["db_ok"]) else "CHECK"
        b3_col = "#2ce59b" if s3 >= 90 else "#f3c46b"

        # System capability & exclusive probing
        probe_cache = diag.get("probe_cache") or {}
        matched_probe = None
        dl_low = dev_lbl.lower()
        for plbl, pinfo in probe_cache.items():
            if plbl.lower() == dl_low or (dl_low and (dl_low.split("[")[0].strip() in plbl.lower())):
                matched_probe = pinfo
                break
        if matched_probe and matched_probe.get("rates"):
            rates = sorted(int(r) for r in matched_probe["rates"])
            r_txt = f"{rates[0]/1000:g}\u2013{rates[-1]/1000:g} kHz ({len(rates)} rates)"
            dts_all = sorted({dt_i for ds in matched_probe.get("dtypes_by_rate", {}).values() for dt_i in ds})
            probe_txt = f"{r_txt} · {', '.join(dts_all)}"
            s4 = 95
            b4_txt, b4_col = "PROBED OK", "#2ce59b"
        else:
            probe_txt = "Not probed yet (pick a [WASAPI] device)"
            s4 = 80
            b4_txt, b4_col = "READY", "#f3c46b"

        # Build comprehensive AI-ready full report (ALWAYS preserved in Detailed Values + Copy Full Report!)
        extra = {
            "Capability Verdict": _verdict_for(excl_on, underruns, dsp_pct, bool(last_err))[0],
            "DSP Load": f"{dsp_last:.2f} ms last / {dsp_peak:.2f} ms peak / {dsp_budget:.1f} ms budget ({dsp_pct:.1f}%)",
            "Visualizer FPS": fps_txt,
            "Decoders Ready": f"{', '.join(ok_names)}" + (f" | Missing: {', '.join(miss_names)}" if miss_names else ""),
            "SQLite DB Health": db_txt,
            "Library Tracks": lib.get("tracks", 0),
            "Artists / Albums": f"{lib.get('artists', 0)} / {lib.get('albums', 0)}",
            "Manual Overrides": lib.get("overrides", 0),
            "Discord RPC": discord_state,
        }
        self._report_text = build_diagnostics_report(self.app_version, self.player, self.cfg, extra=extra)
        self.raw_edit.setPlainText(self._report_text)

        # Verdict Banner
        v_badge, v_col, v_msg = _verdict_for(excl_on, underruns, dsp_pct, bool(last_err))
        overall = int(round((s1 + s2 + s3 + s4) / 4.0))
        self.ring.animate_to(overall)
        self.badge_lbl.setText(v_badge)
        self.badge_lbl.setStyleSheet(
            f"color: {v_col}; font-size: 10px; font-weight: 700; padding: 3px 10px; "
            f"border-radius: 9px; background: rgba(255,255,255,14);"
        )
        self.summary_lbl.setText(v_msg)

        # Populate 4 Poweramp-style section cards
        while self.cards_grid.count():
            item = self.cards_grid.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

        sections = [
            (
                "1. Audio Pipeline & Hardware",
                b1_txt, b1_col,
                [
                    ("Output Device", f"{dev_lbl[:38]} ({cat})"),
                    ("Backend / Mode", mode_str),
                    ("Signal Chain", chain_txt),
                    ("Buffer / Latency", f"{lat_ms:.1f} ms" + (f" · {bs} samples" if bs else " · Auto block")),
                    ("Exclusive / DVC", f"{'ACTIVE' if excl_on else 'BYPASSED'} · DVC {'ON' if dvc_act else 'OFF'}"),
                ],
                s1,
            ),
            (
                "2. Real-Time DSP & Performance",
                b2_txt, b2_col,
                [
                    ("DSP Time / Budget", f"{dsp_last:.2f} / {dsp_budget:.1f} ms ({dsp_pct:.0f}% · peak {dsp_peak:.2f} ms)"),
                    ("Underruns (XRuns)", f"{underruns} dropouts"),
                    ("Visualizer FPS", fps_txt),
                    ("Audio Engine", f"{iso} · {'1ms timer' if diag.get('timer_1ms') else 'default'}"),
                    ("App RAM Footprint", f"{hw['app_ram_mb']:.0f} MB ({hw['ram_avail_gb']:.1f} GB PC free)"),
                ],
                s2,
            ),
            (
                "3. Codec & Library Readiness",
                b3_txt, b3_col,
                [
                    ("Decoders", dec_summary),
                    ("Core DSP Libs", f"soxr {'OK' if decs.get('soxr HQ') else 'MISSING'} · pedalboard {'OK' if decs.get('pedalboard') else 'MISSING'}"),
                    ("Formats", "FLAC · WAV · MP3 · OGG · M4A · Opus"),
                    ("Library Index", f"{lib.get('tracks', 0)} tracks · {lib.get('artists', 0)} artists · {lib.get('albums', 0)} albums"),
                    ("SQLite Database", f"{db_txt} · {lib.get('overrides', 0)} manual edits"),
                ],
                s3,
            ),
            (
                "4. System & Exclusive Capability",
                b4_txt, b4_col,
                [
                    ("Exclusive Probe", probe_txt),
                    ("Resampler", rs_desc[:42]),
                    ("System-Wide EQ", "ACTIVE (VB-Cable)" if diag.get("system_eq_active") else "Standby"),
                    ("OS / CPU", f"{hw['os_str']} · {hw['cpu_cores']} threads"),
                    ("CPU Model", hw["cpu_name"][:38]),
                ],
                s4,
            ),
        ]
        for idx, (title, bt, bc, rows, sc) in enumerate(sections):
            card = _SectionCard(title, bt, bc, rows, sc, is_dark=is_dark)
            self.cards_grid.addWidget(card, idx // 2, idx % 2)

    def mousePressEvent(self, e):
        if not self.box.geometry().contains(e.pos()):
            self.hide()
        super().mousePressEvent(e)