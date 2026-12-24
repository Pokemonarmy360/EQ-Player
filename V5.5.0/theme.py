import colorsys
from PySide6.QtCore import QEasingCurve, QObject, QVariantAnimation, Signal
from PySide6.QtGui import QColor

DEFAULT_ACCENT = "#1DB9C3"

THEMES = {
    "black_glass": {
        "id": "black_glass",
        "label": "Black Glass",
        "is_dark": True,
        "adaptive": True,
        "neon": False,
        "low": False,
        "glass": True,
        "blur_bg": True,
        "crossfade": True,
        "cover_glow": True,
        "shadows": True,
        "vis_interval_ms": 16,
        "canvas": (12, 14, 18),
        "panel": (15, 15, 20, 175),
        "panel_solid": (16, 18, 24, 242),
        "panel_border": (255, 255, 255, 58),
        "text": "#EDF1F5",
        "text_muted": "#B8BDC4",
        "text_subtle": "#8F9AA5",
        "default_accent": DEFAULT_ACCENT,
        "btn_bg": "rgba(255,255,255,22)",
        "btn_hover": "rgba(255,255,255,44)",
        "btn_border": "rgba(255,255,255,34)",
        "list_bg": "rgba(8,12,16,95)",
        "input_bg": "rgba(8,12,16,130)",
        "popup_bg": "#14181e",
        "groove": "rgba(255,255,255,42)",
    },
    "white_glass": {
        "id": "white_glass",
        "label": "White Glass",
        "is_dark": False,
        "adaptive": True,
        "neon": False,
        "low": False,
        "glass": True,
        "blur_bg": True,
        "crossfade": True,
        "cover_glow": True,
        "shadows": True,
        "vis_interval_ms": 16,
        "canvas": (238, 242, 248),
        "panel": (248, 250, 255, 205),
        "panel_solid": (248, 250, 255, 244),
        "panel_border": (255, 255, 255, 245),
        "text": "#14161A",
        "text_muted": "#444C58",
        "text_subtle": "#646E7D",
        "default_accent": "#0B8089",
        "btn_bg": "rgba(255,255,255,155)",
        "btn_hover": "rgba(255,255,255,225)",
        "btn_border": "rgba(255,255,255,245)",
        "list_bg": "rgba(255,255,255,145)",
        "input_bg": "rgba(255,255,255,190)",
        "popup_bg": "#f4f7fc",
        "groove": "rgba(20,22,26,38)",
    },
    "black_neon_green": {
        "id": "black_neon_green",
        "label": "Black Neon Green",
        "is_dark": True,
        "adaptive": False,
        "neon": True,
        "low": False,
        "glass": True,
        "blur_bg": False,
        "crossfade": True,
        "cover_glow": True,
        "shadows": True,
        "vis_interval_ms": 16,
        "canvas": (0, 0, 0),
        "panel": (5, 5, 5, 235),
        "panel_solid": (6, 8, 6, 246),
        "panel_border": (57, 255, 20, 145),
        "text": "#F2FFF4",
        "text_muted": "#9CE6A8",
        "text_subtle": "#69B878",
        "default_accent": "#39FF14",
        "btn_bg": "rgba(57,255,20,18)",
        "btn_hover": "rgba(57,255,20,42)",
        "btn_border": "rgba(57,255,20,115)",
        "list_bg": "rgba(6,8,6,230)",
        "input_bg": "rgba(6,10,6,235)",
        "popup_bg": "#060806",
        "groove": "rgba(57,255,20,38)",
    },
    "black_neon_orange": {
        "id": "black_neon_orange",
        "label": "Black Neon Orange",
        "is_dark": True,
        "adaptive": False,
        "neon": True,
        "low": False,
        "glass": True,
        "blur_bg": False,
        "crossfade": True,
        "cover_glow": True,
        "shadows": True,
        "vis_interval_ms": 16,
        "canvas": (0, 0, 0),
        "panel": (5, 5, 5, 235),
        "panel_solid": (8, 6, 4, 246),
        "panel_border": (255, 107, 0, 150),
        "text": "#FFF6EE",
        "text_muted": "#F2B688",
        "text_subtle": "#BA8358",
        "default_accent": "#FF6B00",
        "btn_bg": "rgba(255,107,0,18)",
        "btn_hover": "rgba(255,107,0,42)",
        "btn_border": "rgba(255,107,0,115)",
        "list_bg": "rgba(8,6,5,230)",
        "input_bg": "rgba(10,7,5,235)",
        "popup_bg": "#0a0705",
        "groove": "rgba(255,107,0,38)",
    },
    "low": {
        "id": "low",
        "label": "Low (Performance)",
        "is_dark": True,
        "adaptive": True,
        "neon": False,
        "low": True,
        "glass": False,
        "blur_bg": False,
        "crossfade": False,
        "cover_glow": False,
        "shadows": False,
        "vis_interval_ms": 50,  # 20 fps cap
        "canvas": (10, 10, 13),
        "panel": (20, 20, 26, 255),
        "panel_solid": (20, 20, 26, 255),
        "panel_border": (44, 46, 58, 255),
        "text": "#E8ECF2",
        "text_muted": "#9EA6B2",
        "text_subtle": "#727A86",
        "default_accent": DEFAULT_ACCENT,
        "btn_bg": "#1e2028",
        "btn_hover": "#2a2d38",
        "btn_border": "#323544",
        "list_bg": "#14141A",
        "input_bg": "#101016",
        "popup_bg": "#14141A",
        "groove": "#2e313d",
    },
}


def _srgb_channel(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def rel_luminance(rgb):
    r, g, b = rgb[0], rgb[1], rgb[2]
    return 0.2126 * _srgb_channel(r) + 0.7152 * _srgb_channel(g) + 0.0722 * _srgb_channel(b)


def contrast_ratio(rgb1, rgb2):
    l1 = rel_luminance(rgb1)
    l2 = rel_luminance(rgb2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def derive_adaptive_accent(cover_rgb, theme_id, effective_dark=True):
    """Derive a WCAG-checked harmonized accent from cover dominant hue."""
    spec = THEMES.get(theme_id, THEMES["black_glass"])
    if not spec["adaptive"]:
        c = QColor(spec["default_accent"])
        return c, c

    fallback_hex = "#1DB9C3" if effective_dark else spec["default_accent"]
    if cover_rgb is None:
        base_c = QColor(fallback_hex)
        return base_c, base_c

    r, g, b = [max(0.0, min(255.0, float(x))) for x in cover_rgb[:3]]
    span = max(r, g, b) - min(r, g, b)
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    # Grayscale or muddy cover -> default accent
    if span < 22.0 or s < 0.16 or v < 0.12:
        base_c = QColor(fallback_hex)
        return base_c, base_c

    backdrop = (16, 18, 24) if effective_dark else (244, 247, 252)
    if effective_dark:
        ctrl_s = max(0.55, min(0.88, s * 1.12))
        ctrl_v = max(0.76, min(0.95, v * 1.15))
        rc, gc, bc = colorsys.hsv_to_rgb(h, ctrl_s, ctrl_v)
        ctrl_rgb = [int(round(rc * 255)), int(round(gc * 255)), int(round(bc * 255))]
        while contrast_ratio(ctrl_rgb, backdrop) < 3.0 and ctrl_v < 0.99:
            ctrl_v = min(0.99, ctrl_v + 0.04)
            ctrl_s = max(0.35, ctrl_s - 0.03)
            rc, gc, bc = colorsys.hsv_to_rgb(h, ctrl_s, ctrl_v)
            ctrl_rgb = [int(round(rc * 255)), int(round(gc * 255)), int(round(bc * 255))]

        txt_v = ctrl_v
        txt_s = ctrl_s
        txt_rgb = list(ctrl_rgb)
        while contrast_ratio(txt_rgb, backdrop) < 4.5 and (txt_v < 0.99 or txt_s > 0.25):
            if txt_v < 0.99:
                txt_v = min(0.99, txt_v + 0.04)
            else:
                txt_s = max(0.25, txt_s - 0.05)
            rc, gc, bc = colorsys.hsv_to_rgb(h, txt_s, txt_v)
            txt_rgb = [int(round(rc * 255)), int(round(gc * 255)), int(round(bc * 255))]
    else:
        ctrl_s = max(0.68, min(0.94, s * 1.18))
        ctrl_v = max(0.36, min(0.56, v * 0.72))
        rc, gc, bc = colorsys.hsv_to_rgb(h, ctrl_s, ctrl_v)
        ctrl_rgb = [int(round(rc * 255)), int(round(gc * 255)), int(round(bc * 255))]
        while contrast_ratio(ctrl_rgb, backdrop) < 3.0 and ctrl_v > 0.14:
            ctrl_v = max(0.14, ctrl_v - 0.04)
            rc, gc, bc = colorsys.hsv_to_rgb(h, ctrl_s, ctrl_v)
            ctrl_rgb = [int(round(rc * 255)), int(round(gc * 255)), int(round(bc * 255))]

        txt_v = ctrl_v
        txt_rgb = list(ctrl_rgb)
        while contrast_ratio(txt_rgb, backdrop) < 4.5 and txt_v > 0.12:
            txt_v = max(0.12, txt_v - 0.04)
            rc, gc, bc = colorsys.hsv_to_rgb(h, ctrl_s, txt_v)
            txt_rgb = [int(round(rc * 255)), int(round(gc * 255)), int(round(bc * 255))]

    return QColor(*ctrl_rgb), QColor(*txt_rgb)


class Palette(QObject):
    """Centralized theme & smooth adaptive accent manager."""
    changed = Signal()

    def __init__(self, theme_id="black_glass", parent=None):
        super().__init__(parent)
        self.theme_id = theme_id if theme_id in THEMES else "black_glass"
        self.vis_override = False
        self._cover_rgb = None

        init_c, init_t = derive_adaptive_accent(None, self.theme_id, self.effective_dark)
        self.accent = QColor(init_c)
        self.accent_text = QColor(init_t)
        self._start_accent = QColor(init_c)
        self._target_accent = QColor(init_c)
        self._start_accent_text = QColor(init_t)
        self._target_accent_text = QColor(init_t)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(300)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(self._on_anim_step)

    @property
    def spec(self):
        return THEMES[self.theme_id]

    @property
    def effective_dark(self):
        return True if self.vis_override else bool(self.spec["is_dark"])

    @property
    def is_neon(self):
        return bool(self.spec["neon"])

    @property
    def is_low(self):
        return bool(self.spec["low"])

    @property
    def is_white(self):
        return self.theme_id == "white_glass"

    @property
    def text_color(self):
        if self.vis_override:
            return QColor("#EDF1F5")
        return QColor(self.spec["text"])

    @property
    def muted_color(self):
        if self.vis_override:
            return QColor("#B8BDC4")
        return QColor(self.spec["text_muted"])

    @property
    def subtle_color(self):
        if self.vis_override:
            return QColor("#8F9AA5")
        return QColor(self.spec["text_subtle"])

    @property
    def panel_text_color(self):
        return QColor(self.spec["text"])

    @property
    def panel_muted_color(self):
        return QColor(self.spec["text_muted"])

    def slider_stylesheet(self):
        sp = self.spec
        acc_hex = self.accent.name()
        is_dark = sp["is_dark"]
        hover_acc = self.accent.lighter(115).name() if is_dark else self.accent.darker(112).name()
        h_groove = "rgba(255,255,255,48)" if self.vis_override else sp["groove"]
        return f"""
            QSlider::groove:horizontal {{ background: {h_groove}; height: 4px; border-radius: 2px; }}
            QSlider::sub-page:horizontal {{ background: {acc_hex}; border-radius: 2px; }}
            QSlider::handle:horizontal {{ background: {acc_hex}; width: 14px; margin: -5px 0; border-radius: 7px; }}
            QSlider::handle:horizontal:hover {{ background: {hover_acc}; }}
        """

    def _on_anim_step(self, frac):
        t = float(frac)
        self.accent = QColor(
            int(self._start_accent.red() + (self._target_accent.red() - self._start_accent.red()) * t),
            int(self._start_accent.green() + (self._target_accent.green() - self._start_accent.green()) * t),
            int(self._start_accent.blue() + (self._target_accent.blue() - self._start_accent.blue()) * t),
        )
        self.accent_text = QColor(
            int(self._start_accent_text.red() + (self._target_accent_text.red() - self._start_accent_text.red()) * t),
            int(self._start_accent_text.green() + (self._target_accent_text.green() - self._start_accent_text.green()) * t),
            int(self._start_accent_text.blue() + (self._target_accent_text.blue() - self._start_accent_text.blue()) * t),
        )
        self.changed.emit()

    def _update_accent(self, animate=True):
        c, t = derive_adaptive_accent(self._cover_rgb, self.theme_id, self.effective_dark)
        self._anim.stop()
        if not animate or self.is_low or not self.spec["crossfade"]:
            self.accent = QColor(c)
            self.accent_text = QColor(t)
            self.changed.emit()
        else:
            self._start_accent = QColor(self.accent)
            self._start_accent_text = QColor(self.accent_text)
            self._target_accent = QColor(c)
            self._target_accent_text = QColor(t)
            self._anim.start()

    def set_cover_color(self, cover_rgb, animate=True):
        self._cover_rgb = cover_rgb
        self._update_accent(animate=animate)

    def set_theme(self, theme_id):
        nid = theme_id if theme_id in THEMES else "black_glass"
        self.theme_id = nid
        self._update_accent(animate=False)

    def set_vis_override(self, vis_on):
        new_val = bool(vis_on)
        if new_val != self.vis_override:
            self.vis_override = new_val
            self._update_accent(animate=False)

    def build_stylesheet(self):
        sp = self.spec
        acc_hex = self.accent.name()
        acc_txt = self.accent_text.name()
        acc_rgb = f"{self.accent.red()},{self.accent.green()},{self.accent.blue()}"
        fg = sp["text"]
        muted = sp["text_muted"]
        is_dark = sp["is_dark"]
        on_acc_fg = "#070b0d" if rel_luminance((self.accent.red(), self.accent.green(), self.accent.blue())) > 0.36 else "#ffffff"
        hover_acc = self.accent.lighter(115).name() if is_dark else self.accent.darker(112).name()
        sel_bg = f"rgba({acc_rgb},78)" if is_dark else f"rgba({acc_rgb},52)"
        tab_bg = "rgba(255,255,255,14)" if is_dark else "rgba(255,255,255,140)"
        tab_bd = "rgba(255,255,255,24)" if is_dark else "rgba(20,22,26,28)"
        val_hover = "rgba(255,255,255,36)" if is_dark else "rgba(20,22,26,24)"
        list_hover = "rgba(255,255,255,24)" if is_dark else "rgba(20,22,26,18)"
        item_sel_fg = acc_txt if is_dark else "#0c141c"
        sb_handle = "rgba(255,255,255,48)" if is_dark else "rgba(20,22,26,48)"
        sb_hover = "rgba(255,255,255,88)" if is_dark else "rgba(20,22,26,88)"
        h_groove = "rgba(255,255,255,48)" if self.vis_override else sp["groove"]
        return f"""
            QWidget {{ color: {fg}; font-family: 'Segoe UI'; font-size: 13px; }}
            StageCanvas, LyricsBlossomCard, CoverGlow {{ background: transparent; border: none; }}
            QPushButton {{ background: {sp['btn_bg']}; border: 1px solid {sp['btn_border']};
                           border-radius: 10px; padding: 7px 12px; color: {fg}; }}
            QPushButton:hover {{ background: {sp['btn_hover']}; border-color: {acc_hex if self.is_neon else sp['btn_border']}; }}
            QPushButton:pressed {{ background: {sp['btn_bg']}; }}
            QPushButton#accent {{ background: {acc_hex}; color: {on_acc_fg}; font-weight: bold;
                                  border: 1px solid rgba(255,255,255,85); }}
            QPushButton#accent:hover {{ background: {hover_acc}; }}
            QPushButton#tab {{ background: {tab_bg}; border: 1px solid {tab_bd};
                               border-radius: 9px; padding: 5px 14px; font-size: 12px; color: {muted}; }}
            QPushButton#tab[active="true"] {{ background: rgba({acc_rgb},55); border-color: {acc_hex};
                                              color: {fg}; font-weight: 700; }}
            QPushButton#segTab {{ background: {tab_bg}; border: 1px solid {tab_bd};
                                  border-radius: 8px; padding: 4px 6px; font-size: 11px; color: {muted}; }}
            QPushButton#segTab[active="true"] {{ background: rgba({acc_rgb},58); border-color: {acc_hex};
                                                 color: {fg}; font-weight: 700; }}
            QPushButton#smallBtn {{ background: {tab_bg}; border: 1px solid {tab_bd};
                                    border-radius: 7px; padding: 3px 8px; font-size: 11px; color: {muted}; }}
            QPushButton#smallBtn:hover {{ background: {sp['btn_hover']}; color: {fg}; }}
            QScrollArea {{ background: transparent; border: none; }}
            QScrollArea > QWidget > QWidget {{ background: transparent; }}
            QPushButton#val {{ background: transparent; border: none; padding: 2px 6px; font-size: 11px; color: {muted}; }}
            QPushButton#val:hover {{ background: {val_hover}; border-radius: 5px; }}
            QLineEdit#inlineVal {{ background: {sp['input_bg']}; border: 1px solid {acc_hex};
                                   border-radius: 5px; padding: 1px 4px; font-size: 11px; color: {fg}; }}
            QLineEdit#search {{ background: {sp['input_bg']}; border: 1px solid {sp['btn_border']};
                                border-radius: 11px; padding: 7px 12px; color: {fg};
                                selection-background-color: {acc_hex}; selection-color: {on_acc_fg}; }}
            QLineEdit#search:focus {{ border-color: {acc_hex}; }}
            QListWidget, QListView {{ background: {sp['list_bg']}; border: 1px solid {sp['btn_border']};
                                      border-radius: 12px; padding: 6px; outline: 0; color: {fg}; }}
            QListWidget::item {{ padding: 7px 10px; border-radius: 8px; margin: 1px 0; }}
            QListWidget::item:hover {{ background: {list_hover}; }}
            QListWidget::item:selected {{ background: {sel_bg}; color: {item_sel_fg}; font-weight: 600; }}
            QScrollBar:vertical {{ background: transparent; width: 7px; margin: 4px 2px; }}
            QScrollBar::handle:vertical {{ background: {sb_handle}; border-radius: 3px; min-height: 24px; }}
            QScrollBar::handle:vertical:hover {{ background: {sb_hover}; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
            QComboBox {{ background: {sp['btn_bg']}; border: 1px solid {sp['btn_border']};
                         border-radius: 10px; padding: 6px 26px 6px 10px; color: {fg}; }}
            QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: top right;
                                    width: 22px; border: none; background: transparent;
                                    border-top-right-radius: 10px; border-bottom-right-radius: 10px; }}
            QComboBox:hover {{ background: {sp['btn_hover']}; }}
            QComboBox QAbstractItemView {{ background: {sp['popup_bg']}; color: {fg};
                                           border: 1px solid {sp['btn_border']};
                                           selection-background-color: {acc_hex}; selection-color: {on_acc_fg}; }}
            QSlider::groove:vertical {{ background: {sp['groove']}; width: 4px; border-radius: 2px; }}
            QSlider::sub-page:vertical {{ background: {sp['groove']}; border-radius: 2px; }}
            QSlider::add-page:vertical {{ background: {acc_hex}; border-radius: 2px; }}
            QSlider::handle:vertical {{ background: {acc_hex}; height: 14px; width: 14px;
                                        margin: 0 -5px; border-radius: 7px; }}
            QSlider::handle:vertical:hover {{ background: {hover_acc}; }}
            QSlider::groove:horizontal {{ background: {h_groove}; height: 4px; border-radius: 2px; }}
            QSlider::sub-page:horizontal {{ background: {acc_hex}; border-radius: 2px; }}
            QSlider::handle:horizontal {{ background: {acc_hex}; width: 14px; margin: -5px 0; border-radius: 7px; }}
            QSlider::handle:horizontal:hover {{ background: {hover_acc}; }}
        """