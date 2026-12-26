"""The studio's look: colours, fonts, icons and the few shared widgets. One place, so every screen matches."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSlider, QWidget


class C:
    bg, panel, lane, card, hover = "#0b0b0c", "#111113", "#18181b", "#18181b", "#27272b"
    line, line2 = "#232327", "#3a3a40"
    white, text, muted, faint, dim = "#ffffff", "#ececee", "#a0a0a8", "#74747d", "#55555d"
    blue, amber, red, green = "#3b82f6", "#f5b700", "#ef5350", "#5cc98a"
    play = "#ffffff"
    video, video_bar, cap, voice, music = "#4f7fd9", "#263a61", "#b98a2f", "#3f9d78", "#7d6bd6"


ICON = {"eye": "\ue7b3", "hide": "\ued1a", "lock": "\ue72e", "unlock": "\ue785", "play": "\uf5b0", "pause": "\uf8ae",
        "undo": "\ue7a7", "redo": "\ue7a6", "back": "\ue72b", "split": "\ue8c6", "delete": "\ue74d", "minus": "\ue738",
        "plus": "\ue710", "fit": "\ue9a6", "export": "\uede1", "prev": "\ue892", "next": "\ue893", "check": "\ue73e",
        "refresh": "\ue72c", "folder": "\ue8b7", "copy": "\ue8c8", "search": "\ue721", "sound": "\ue767", "mute": "\ue74f", "link": "\ue71b",
        "phone": "\ue8ea", "heart": "\ueb51", "chat": "\ue8f2", "share": "\ue72d"}

# line icons for the timeline tools, 24 x 24; hand, magnet and zoom follow Lucide (lucide.dev, ISC)
DRAWN = {"select": "M5 4l6.5 16 2.4-6.6L20.5 11z", "forward": "M3.5 12h7M7.5 8l4 4-4 4M13 12h7M17 8l4 4-4 4",
         "ripple": "M9 4.5H5.5v15H9M11 12h9M16.5 8.5L20 12l-3.5 3.5", "roll": "M10 4.5v15M14 4.5v15M6.5 9l-3 3 3 3M17.5 9l3 3-3 3",
         "stretch": "M3.5 4.5v15M20.5 4.5v15M7 12h10M9.5 9l-3 3 3 3M14.5 9l3 3-3 3",
         "razor": "M3.5 14.5l11-11 6 6-11 11zM9 15l6-6", "slip": "M4 4.5h3M4 4.5v15h3M20 4.5h-3M20 4.5v15h-3M10.5 9l-3 3 3 3M13.5 9l3 3-3 3",
         "slide": "M8.5 5.5h7v13h-7zM5 9l-3 3 3 3M19 9l3 3-3 3",
         "hand": "M18 11V6a2 2 0 0 0-4 0M14 10V4a2 2 0 0 0-4 0v2M10 10.5V6a2 2 0 0 0-4 0v8M18 8a2 2 0 1 1 4 0v6a8 8 0 0 1-8 8h-2"
                 "c-2.8 0-4.5-.86-5.99-2.34l-3.6-3.6a2 2 0 0 1 2.83-2.82L7 15",
         "zoom": "M18 11a7 7 0 1 1-14 0 7 7 0 0 1 14 0zM21 21l-5-5M11 8v6M8 11h6",
         "magnet": "M6 15l-4-4 6.75-6.77a7.79 7.79 0 0 1 11 11L13 22l-4-4 6.39-6.36a2.14 2.14 0 0 0-3-3L6 15M5 8l4 4M12 15l4 4"}


def font(size: float = 9.5, weight: int = 400) -> QFont:
    f = QFont("Segoe UI Variable Text")
    f.setPointSizeF(size)
    f.setWeight(QFont.Weight(weight))
    return f


def icon_font(size: float = 11) -> QFont:
    f = QFont("Segoe Fluent Icons")
    f.setPointSizeF(size)
    return f


def icon(name: str, color: str = C.text) -> QIcon:
    out = QIcon()
    for mode, col in ((QIcon.Mode.Normal, color), (QIcon.Mode.Disabled, C.dim)):
        pm = QPixmap(48, 48)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        if name in DRAWN:
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{col}" stroke-width="1.7" '
                   f'stroke-linecap="round" stroke-linejoin="round"><path d="{DRAWN[name]}"/></svg>')
            QSvgRenderer(svg.encode()).render(p)
        else:
            f = icon_font()
            f.setPixelSize(42)
            p.setFont(f)
            p.setPen(QColor(col))
            p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, ICON[name])
        p.end()
        out.addPixmap(pm, mode)
    return out


def button(text: str = "", ic: str = "", tip: str = "", kind: str = "", click=None) -> QPushButton:
    """kind: '' quiet, 'main' the one filled button on a screen, 'line' outlined."""
    b = QPushButton(f" {text}" if text and ic else text)  # the space keeps the icon off the words
    b.setProperty("kind", kind or ("icon" if not text else "quiet"))
    if ic:
        b.setIcon(icon(ic, C.white if kind == "main" else C.text))
        b.setIconSize(QSize(15, 15))
    b.setToolTip(tip)
    b.setAccessibleName(text or tip)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if click:
        b.clicked.connect(lambda *_: click())
    return b


def label(text: str = "", kind: str = "", wrap: bool = False) -> QLabel:
    x = QLabel(text)
    x.setTextFormat(Qt.TextFormat.PlainText)
    x.setProperty("kind", kind)
    x.setWordWrap(wrap)
    return x


def cover(p: QPainter, r: QRectF, pm: QPixmap, radius: float = 0) -> None:
    """A picture filling r, cropped, with rounded corners."""
    k = max(r.width() / pm.width(), r.height() / pm.height())
    w, h = r.width() / k, r.height() / k
    p.save()
    if radius:
        path = QPainterPath()
        path.addRoundedRect(r, radius, radius)
        p.setClipPath(path, Qt.ClipOperation.IntersectClip)
    p.drawPixmap(r, pm, QRectF((pm.width() - w) / 2, (pm.height() - h) / 2, w, h))
    p.restore()


class Slide(QWidget):
    """Label, slider and value; `done` fires once per change, not on every pixel."""
    done = Signal(float)
    moving = Signal(float)

    def __init__(self, name, lo, hi, value, step=1.0, unit=""):
        super().__init__()
        self.step, self.unit = step, unit
        self.s = QSlider(Qt.Orientation.Horizontal)
        self.s.setRange(round(lo / step), round(hi / step))
        self.s.setValue(round(value / step))
        self.s.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.s.setAccessibleName(name)
        self.s.wheelEvent = lambda ev: ev.ignore()
        self.v = label("", "value")
        self.v.setFixedWidth(52)
        self.v.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        n = label(name, "muted")
        n.setFixedWidth(64)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        for w in (n, self.s, self.v):
            row.addWidget(w)
        self.wait = QTimer(self, singleShot=True, interval=250, timeout=self._done)
        self.s.valueChanged.connect(self._change)
        self.s.sliderReleased.connect(self._done)
        self._text()

    def value(self) -> float:
        return round(self.s.value() * self.step, 4)

    def _text(self):
        self.v.setText(f"{self.value():g}{self.unit}")

    def _change(self, _):
        self._text()
        self.moving.emit(self.value())
        if not self.s.isSliderDown():
            self.wait.start()

    def _done(self):
        self.wait.stop()
        self.done.emit(self.value())


TICK = (Path(__file__).resolve().parent / "studio" / "tick.svg").as_posix()

QSS = f"""
* {{ font-family: "Segoe UI Variable Text", "Segoe UI"; font-size: 13px; color: {C.text}; outline: 0; }}
QMainWindow, QWidget#page {{ background: {C.bg}; }}
QWidget#panel, QWidget#bar {{ background: {C.panel}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: 0; }}
QLabel {{ background: transparent; }}
QLabel[kind="muted"] {{ color: {C.muted}; }}
QLabel[kind="faint"] {{ color: {C.faint}; font-size: 12px; }}
QLabel[kind="value"] {{ color: {C.muted}; font-size: 12px; }}
QLabel[kind="head"] {{ font-size: 13px; font-weight: 600; }}
QLabel[kind="title"] {{ font-size: 24px; font-weight: 600; font-family: "Segoe UI Variable Display"; }}
QLabel[kind="time"] {{ font-size: 13px; color: {C.muted}; }}
QPushButton {{ border: 1px solid transparent; border-radius: 7px; padding: 6px 12px; background: transparent; }}
QPushButton[kind="icon"] {{ padding: 6px; min-width: 18px; }}
QPushButton[kind="tool"] {{ padding: 6px; min-width: 18px; }}
QPushButton:hover {{ background: {C.hover}; }}
QPushButton[kind="tool"]:checked {{ background: #1d3357; }}
QPushButton:pressed {{ background: {C.line2}; }}
QPushButton:disabled {{ color: {C.dim}; background: transparent; }}
QPushButton[kind="main"] {{ background: {C.blue}; color: white; font-weight: 600; padding: 6px 16px; }}
QPushButton[kind="main"]:hover {{ background: #5292f7; }}
QPushButton[kind="main"]:disabled {{ background: {C.hover}; color: {C.muted}; }}
QPushButton[kind="line"] {{ border-color: {C.line2}; }}
QPushButton[kind="tab"] {{ color: {C.faint}; padding: 5px 12px; font-weight: 600; }}
QPushButton[kind="tab"]:checked {{ color: {C.text}; background: {C.hover}; }}
QPushButton[kind="chip"] {{ border-color: {C.line2}; padding: 5px 4px; font-size: 12px; color: {C.muted}; }}
QPushButton[kind="chip"]:checked {{ background: #1d3357; border-color: {C.blue}; color: {C.text}; }}
QPushButton[kind="ok"]:checked {{ background: #1e3a2b; color: {C.green}; }}
QPushButton[kind="no"]:checked {{ background: #402325; color: #ff8a87; }}
QPushButton[kind="ok"], QPushButton[kind="no"] {{ border-color: {C.line2}; }}
QLineEdit, QPlainTextEdit, QDoubleSpinBox {{ background: {C.lane}; border: 1px solid {C.line}; border-radius: 7px; padding: 6px 8px;
  selection-background-color: {C.blue}; }}
QLineEdit:focus, QPlainTextEdit:focus, QDoubleSpinBox:focus {{ border-color: {C.blue}; }}
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 0; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator, QListWidget::indicator {{ width: 16px; height: 16px; border-radius: 5px; border: 1px solid {C.line2}; background: {C.lane}; }}
QCheckBox::indicator:checked, QListWidget::indicator:checked {{ background: {C.blue}; border-color: {C.blue}; image: url("{TICK}"); }}
QSlider::groove:horizontal {{ height: 4px; background: {C.hover}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {C.blue}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; background: {C.white}; }}
QListWidget {{ background: transparent; border: 0; }}
QListWidget::item {{ border-radius: 7px; padding: 3px; color: {C.muted}; }}
QListWidget::item:hover {{ background: {C.lane}; }}
QListWidget::item:selected {{ background: {C.hover}; color: {C.text}; }}
QScrollBar:vertical {{ width: 10px; background: transparent; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {C.hover}; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {C.line2}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; background: transparent; }}
QScrollBar:horizontal {{ height: 0; }}
QSplitter::handle {{ background: {C.bg}; }}
QMenu {{ background: {C.card}; border: 1px solid {C.line2}; border-radius: 8px; padding: 5px; }}
QMenu::item {{ padding: 6px 26px 6px 12px; border-radius: 5px; }}
QMenu::item:selected {{ background: {C.hover}; }}
QMenu::item:checked {{ color: {C.white}; font-weight: 600; }}
QMenu::item:disabled {{ color: {C.dim}; }}
QMenu::separator {{ height: 1px; background: {C.line}; margin: 5px 8px; }}
QMainWindow#panels::separator {{ background: {C.bg}; width: 5px; height: 5px; }}
QMainWindow#panels::separator:hover {{ background: {C.blue}; }}
QDockWidget {{ border: 0; }}
QFrame#brief {{ background: {C.card}; border: 1px solid {C.line}; border-radius: 10px; }}
QWidget#dockname {{ background: {C.panel}; border-top: 2px solid transparent; }}
QWidget#dockname[on="true"] {{ border-top-color: {C.blue}; }}
QLabel[kind="dock"] {{ color: {C.muted}; font-size: 12px; font-weight: 600; }}
QLabel[kind="dock"][on="true"] {{ color: {C.text}; }}
QPushButton[kind="mini"] {{ color: {C.dim}; font-size: 10px; padding: 2px 5px; border-radius: 5px; }}
QPushButton[kind="mini"]:hover {{ color: {C.text}; }}
QPushButton[kind="glyph"] {{ font-family: "Segoe Fluent Icons", "Segoe MDL2 Assets"; font-size: 14px; padding: 7px 7px; color: {C.muted}; }}
QPushButton[kind="glyph"]:hover {{ color: {C.text}; }}
QTabBar {{ background: transparent; border: 0; }}
QTabBar::tab {{ background: transparent; color: {C.faint}; font-size: 12px; font-weight: 600; padding: 6px 13px; border: 0; border-top: 2px solid transparent; }}
QTabBar::tab:hover {{ color: {C.muted}; }}
QTabBar::tab:selected {{ background: {C.panel}; color: {C.text}; border-top-color: {C.blue}; }}
QTabBar QToolButton {{ background: {C.panel}; border: 0; }}
QTreeWidget {{ background: transparent; border: 0; }}
QTreeWidget::item, QTreeWidget::item:selected, QTreeWidget::item:hover {{ background: transparent; }}
QTreeView::branch, QTreeView::branch:selected, QTreeView::branch:hover {{ background: transparent; }}
QDialog, QMessageBox, QInputDialog {{ background: {C.panel}; }}
QComboBox {{ background: {C.lane}; border: 1px solid {C.line}; border-radius: 7px; padding: 6px 10px; }}
QComboBox:hover {{ border-color: {C.line2}; }}
QComboBox::drop-down {{ border: 0; width: 24px; }}
QComboBox QAbstractItemView {{ background: {C.card}; border: 1px solid {C.line2}; padding: 4px; selection-background-color: {C.hover}; }}
QProgressBar {{ background: {C.hover}; border: 0; border-radius: 3px; max-height: 6px; min-height: 6px; }}
QProgressBar::chunk {{ background: {C.blue}; border-radius: 3px; }}
QToolTip {{ background: {C.hover}; color: {C.text}; border: 1px solid {C.line2}; padding: 4px 7px; }}
"""
