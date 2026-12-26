"""The 3D parts of MasterCut's Storyboard page: the form for a new scene, and small pieces. The work is in previs_scenes.py."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QGridLayout, QHBoxLayout, QLineEdit, QListView, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QStackedWidget, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

import previs_scenes as PS
from studio_look import C, button, cover, font, label
from studio_project import beats, shot_names

RED = "#ff8a87"


def ago(t: float) -> str:
    m = int((time.time() - t) / 60)
    return "just started" if m < 1 else f"{m} min"


def chips(shots: list[dict], chosen: list[str], cols: int, click, names: dict[str, str]) -> QWidget:
    """The board's shots as small buttons; click() after each press."""
    w = QWidget()
    g = QGridLayout(w)
    g.setContentsMargins(0, 0, 0, 0)
    g.setSpacing(5)
    w.all = {}
    for i, s in enumerate(shots):
        b = button(names.get(s["n"], s["n"]), kind="chip", tip=str(s.get("action") or s.get("vo") or ""))
        b.setCheckable(True)
        b.setChecked(s["n"] in chosen)
        b.clicked.connect(lambda *_: click())
        w.all[s["n"]] = b
        g.addWidget(b, i // cols, i % cols)
    for c in range(cols):
        g.setColumnStretch(c, 1)
    w.chosen = lambda: [n for n, b in w.all.items() if b.isChecked()]
    return w


class Strip(QWidget):
    """The shots inside the video, as wide as they are long. Click to jump."""
    seek = Signal(float)

    def __init__(self):
        super().__init__()
        self.shots, self.dur, self.t = [], 0.0, 0.0
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Shots in this previs")

    def mousePressEvent(self, ev):
        self.seek.emit(max(0.0, min(1.0, ev.position().x() / max(1, self.width()))) * self.dur)

    mouseMoveEvent = mousePressEvent

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(font(8.5, 600))
        k = self.width() / self.dur if self.dur else 0
        for s in self.shots or [{"id": "", "start": 0, "end": self.dur}]:
            on = s["start"] <= self.t < s["end"]
            r = QRectF(s["start"] * k + 1, 2, max(2, (s["end"] - s["start"]) * k - 2), 26)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C.hover if on else C.lane))
            p.drawRoundedRect(r, 5, 5)
            p.setPen(QColor(C.text if on else C.faint))
            if QFontMetricsF(p.font()).horizontalAdvance(str(s["id"])) < r.width() - 6:
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, str(s["id"]))
        p.setPen(QPen(QColor(C.white), 1.5))
        p.drawLine(int(self.t * k), 0, int(self.t * k), 30)


class Tile(QStyledItemDelegate):
    """A picture from the library with its name; picked ones get a blue edge."""

    def __init__(self, w: int, h: int, parent):
        super().__init__(parent)
        self.w, self.h, self.pix = w, h, {}

    def sizeHint(self, *_):
        return QSize(self.w, self.h)

    def paint(self, p, o, ix):
        c = ix.data(Qt.ItemDataRole.UserRole)
        if c["name"] not in self.pix:
            pm = QPixmap(c["pic"]) if c["pic"] else QPixmap()
            self.pix[c["name"]] = pm if pm.isNull() else pm.scaledToWidth(self.w * 2, Qt.TransformationMode.SmoothTransformation)
        pm, on = self.pix[c["name"]], bool(o.state & QStyle.StateFlag.State_Selected)
        p.save()
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(o.rect).adjusted(5, 5, -5, -29)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C.lane))
        p.drawRoundedRect(r, 8, 8)
        if not pm.isNull():
            cover(p, r, pm, 8)
        if on or o.state & QStyle.StateFlag.State_MouseOver:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(C.blue if on else C.line2), 2.5 if on else 1.5))
            p.drawRoundedRect(r, 8, 8)
        f = font(9, 600 if on else 400)
        p.setFont(f)
        p.setPen(QColor(C.text if on else C.muted))
        t = QRectF(r.left(), r.bottom() + 4, r.width(), 18)
        p.drawText(t, Qt.AlignmentFlag.AlignCenter, QFontMetricsF(f).elidedText(nice(c["name"]), Qt.TextElideMode.ElideRight, t.width()))
        p.restore()


def nice(name: str) -> str:
    return name.replace("_", " ").capitalize()


class Shelf(QListWidget):
    """Library pictures; one or many can be picked, and a second click lets go."""

    def __init__(self, items: list[dict], many: bool, w: int, h: int, name: str):
        super().__init__()
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setDragEnabled(False)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setItemDelegate(Tile(w, h, self))
        self.setAccessibleName(name)
        for c in items:
            it = QListWidgetItem()
            it.setData(Qt.ItemDataRole.UserRole, c)
            it.setData(Qt.ItemDataRole.AccessibleTextRole, nice(c["name"]))
            it.setToolTip(c["about"])
            self.addItem(it)
        if not many:
            self.itemPressed.connect(self._only)

    def _only(self, it):
        for x in self.selectedItems():
            if x is not it:
                x.setSelected(False)

    def chosen(self) -> list[str]:
        return [self.item(i).data(Qt.ItemDataRole.UserRole)["name"] for i in range(self.count()) if self.item(i).isSelected()]

    def find(self, q: str):
        for i in range(self.count()):
            c = self.item(i).data(Qt.ItemDataRole.UserRole)
            self.item(i).setHidden(not all(w in f"{nice(c['name'])} {c['about']}".lower() for w in q.lower().split()))


class NewPrevis(QWidget):
    """Pick shots, a starting scene and models, say what happens, press Make."""
    made = Signal(str)
    toast = Signal(str, object)

    def __init__(self):
        super().__init__()
        self.proj, self.shots, self.chips = None, [], None
        h = QHBoxLayout(self)
        h.setContentsMargins(32, 26, 20, 0)
        h.setSpacing(32)
        form = QWidget()
        form.setFixedWidth(340)
        v = QVBoxLayout(form)
        v.setContentsMargins(0, 0, 0, 24)
        v.setSpacing(8)
        v.addWidget(label("New 3D scene", "title"))
        v.addSpacing(12)
        v.addWidget(label("Which shots?", "head"))
        self.spot = QVBoxLayout()
        v.addLayout(self.spot)
        self.about = label("", "faint", True)
        v.addWidget(self.about)
        v.addSpacing(12)
        v.addWidget(label("What should happen?", "head"))
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText("The storyboard's own words are already included. Add anything else: where people stand, how the camera moves, what they hold.")
        self.text.setAccessibleName("What should happen")
        self.text.setTabChangesFocus(True)
        self.text.setFixedHeight(130)
        v.addWidget(self.text)
        self.picked = label("", "muted", True)
        v.addWidget(self.picked)
        v.addSpacing(6)
        self.b_make = button("Make 3D scene", "play", kind="main", click=self.make)
        v.addWidget(self.b_make)
        v.addWidget(label("It is built in the background, usually in 5 to 15 minutes. You can keep working or close MasterCut.",
                          "faint", True))
        v.addStretch(1)
        h.addWidget(form)
        right = QVBoxLayout()
        right.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(4)
        starts, models = PS.library()
        self.starts, self.models = Shelf(starts, False, 128, 222, "Starting scenes"), Shelf(models, True, 128, 147, "Models")
        self.tabs = QButtonGroup(self)
        for i, n in enumerate(("Starting scenes", "Models")):
            b = button(n, kind="tab")
            b.setCheckable(True)
            self.tabs.addButton(b, i)
            top.addWidget(b)
        self.tabs.button(0).setChecked(True)
        top.addStretch(1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setAccessibleName("Search the library")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(200)
        top.addWidget(self.search)
        right.addLayout(top)
        self.stack = QStackedWidget()
        for s in (self.starts, self.models):
            self.stack.addWidget(s)
            s.itemSelectionChanged.connect(self._say)
            self.search.textChanged.connect(s.find)
        self.tabs.idClicked.connect(self.stack.setCurrentIndex)
        right.addWidget(self.stack, 1)
        h.addLayout(right, 1)

    def set_ad(self, proj: Path):
        same = proj == self.proj
        keep = self.chips.chosen() if same and self.chips else []
        if not same:
            self.text.clear()
            self.starts.clearSelection()
            self.models.clearSelection()
        self.proj, self.shots = proj, PS.board(proj)
        if self.chips:
            self.chips.setParent(None)
            self.chips.deleteLater()
        self.chips = chips(self.shots, keep, 5, self._say, shot_names(beats(proj)))
        self.spot.addWidget(self.chips)
        self._say()

    def _say(self):
        got = self.chips.chosen() if self.chips else []
        secs = sum(float(s.get("dur") or 2) for s in self.shots if s["n"] in got)
        self.about.setText(f"{len(got)} {'shot' if len(got) == 1 else 'shots'}, {secs:g} s" if got else
                           "Pick one or more." if self.shots else "This ad has no storyboard yet, so there is nothing to build from.")
        a, b = self.starts.chosen(), self.models.chosen()
        self.picked.setText("\n".join(x for x in ("Starts from: " + nice(a[0]) if a else "", "Uses: " + ", ".join(map(nice, b)) if b else "") if x))
        self.picked.setVisible(bool(a or b))
        self.b_make.setEnabled(bool(got))

    def make(self):
        try:
            name = PS.make(self.proj, self.chips.chosen(), self.text.toPlainText(), (self.starts.chosen() or [""])[0], self.models.chosen())
        except (PS.ScenesError, OSError) as x:
            return self.toast.emit(str(x), None)
        self.text.clear()
        self.starts.clearSelection()
        self.models.clearSelection()
        for b in self.chips.all.values():
            b.setChecked(False)
        self._say()
        self.made.emit(name)
