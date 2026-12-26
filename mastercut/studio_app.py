#!/usr/bin/env python
"""MasterCut: every ad on one screen, its storyboard, and its editor, as a normal Windows program (no browser, no server).

    python mastercut/studio_app.py [<ref>]          # open MasterCut, optionally straight on one ad (it runs once:
                                                # a second start brings the open window forward)
    python mastercut/studio_app.py --icon           # put a MasterCut shortcut on the desktop

Claude edits an ad with mastercut/edit_core.py while it is open here; the changes show at once. Shot approvals and notes are
read with: python mastercut/edit_core.py <ref> notes
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QMainWindow, QScrollArea, QStackedWidget,
                               QTabBar, QVBoxLayout, QWidget)

import briefs as BR
import edit_core as EC
import ticket as TK
from studio_editor import Editor, reveal
from studio_look import C, QSS, button, cover, font, label
from studio_player import Player
from studio_board import Board, sketch

ROOT = Path(__file__).resolve().parent.parent
STAGES = {"brief": "Brief", "script": "Script", "board": "Storyboard", "timeline": "Planning shots", "edit": "Editing",
          "delivered": "Delivered"}


def app_icon() -> QIcon:
    """A T: its bar is a clip on the timeline, its stem is the blade that cuts it in two."""
    out = QIcon()
    for s in (16, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(s, s)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#2f2f35"), s * 0.02))
        p.setBrush(QColor(C.panel))
        edge = s * 0.01
        p.drawRoundedRect(QRectF(edge, edge, s - 2 * edge, s - 2 * edge), s * 0.22, s * 0.22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C.blue))
        for x in (0.14, 0.62):
            p.drawRoundedRect(QRectF(s * x, s * 0.23, s * 0.24, s * 0.21), s * 0.04, s * 0.04)
        blade = QPainterPath(QPointF(s * 0.42, s * 0.15))
        for x, y in ((0.58, 0.15), (0.58, 0.70), (0.42, 0.87)):
            blade.lineTo(s * x, s * y)
        blade.closeSubpath()
        p.setBrush(QColor("white"))
        p.drawPath(blade)
        p.end()
        out.addPixmap(pm)
    return out


def shots_of(proj: Path) -> list[dict]:
    try:
        j = json.loads(EC.board_file(proj).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [{**s, "n": str(s.get("n") or s.get("id") or i)} for i, s in
            enumerate(j.get("shots") or [s for sc in j.get("scenes", []) for s in sc.get("shots", [])], 1)]


def poster_of(proj: Path) -> tuple[str, float] | None:
    for f in (proj / "08-edit/studio.json", proj / "05-storyboard/timeline/edit.json"):
        try:
            e = json.loads(f.read_text(encoding="utf-8"))
            c = next(c for t in e["tracks"] if t["kind"] == "video" for c in t["clips"] if c["enabled"] and Path(c.get("src") or "-").is_file())
            return c["src"], c["in"] + 0.5
        except (OSError, ValueError, KeyError, StopIteration):
            continue
    stills = sorted(f for f in (proj / "05-storyboard/stills").glob("*") if f.suffix.lower() in EC.IMAGES)
    return (str(stills[0]), 0.0) if stills else None


def has_cut(proj: Path) -> bool:
    own = proj / "08-edit/studio.json"  # an empty one only means somebody looked at the Edit tab
    try:
        return '"src"' in own.read_text(encoding="utf-8")
    except OSError:
        return any((proj / f).exists() for f in ("05-storyboard/timeline/edit.json", "08-edit/edl.json"))


def all_ads() -> list[dict]:
    return [t for t in TK.load()["tickets"] if not t["slug"].startswith("_") and TK.proj_of(t).is_dir()]


def all_briefs() -> list[dict]:
    try:
        return BR.load()
    except BR.BriefError:
        return []


def turn(t: dict) -> tuple[str, str]:
    """(who has to act, what), read from the ticket's next step."""
    m = re.match(r"\s*(user|claude)\b[:\s]*(.*)", t.get("next") or "", re.I | re.S)
    if t["stage"] == "delivered":
        return "", "Done"
    if not m:
        text = t.get("next") or TK.NEXT_DEFAULT[t["stage"]]
        return "", text[:1].upper() + text[1:]
    return ("you" if m[1].lower() == "user" else "claude"), m[2][:1].upper() + m[2][1:]


# ---------- home ----------

class Card(QWidget):
    open = Signal(object)

    def __init__(self, t: dict, media, of: str = ""):
        super().__init__()
        self.of = of  # "Ad 2 of Morning Routine"
        self.t, self.media, self.proj = t, media, TK.proj_of(t)
        self.poster, self.drawn, self.over = poster_of(self.proj), None, False
        if not self.poster:
            s = shots_of(self.proj)
            self.drawn = sketch(s[0], 300) if s else None
        self.setFixedHeight(168)
        self.setMinimumWidth(330)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(t["name"])
        media.ready.connect(self.update)

    def enterEvent(self, _):
        self.over = True
        self.update()

    def leaveEvent(self, _):
        self.over = False
        self.update()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(ev.position().toPoint()):
            self.open.emit(self.t)

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Space):
            self.open.emit(self.t)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        W, H = self.width(), self.height()
        p.setPen(QPen(QColor(C.blue if self.hasFocus() else C.line2 if self.over else C.line), 1))
        p.setBrush(QColor("#1d1d21" if self.over else C.card))
        p.drawRoundedRect(QRectF(0.5, 0.5, W - 1, H - 1), 12, 12)
        r = QRectF(10, 10, 84, H - 20)
        pm = self.media.thumb(*self.poster, 300) if self.poster else self.drawn
        if pm and not pm.isNull():
            cover(p, r, pm, 7)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C.hover))
            p.drawRoundedRect(r, 7, 7)
        x, w = 110.0, W - 126.0
        who, what = turn(self.t)
        f = font(10.5, 600)
        p.setFont(f)
        p.setPen(QColor(C.text))
        p.drawText(QRectF(x, 13, w, 22), Qt.AlignmentFlag.AlignVCenter, QFontMetricsF(f).elidedText(self.t["name"], Qt.TextElideMode.ElideRight, w))
        p.setFont(font(9))
        p.setPen(QColor(C.faint))
        sub = STAGES[self.t["stage"]] + (f", version {self.t['version']}" if self.t["version"] > 1 else "")
        sub = QFontMetricsF(p.font()).elidedText(f"{self.of}  ·  {sub}" if self.of else sub, Qt.TextElideMode.ElideRight, w)
        p.drawText(QRectF(x, 35, w, 18), Qt.AlignmentFlag.AlignVCenter, sub)
        n = TK.STAGES.index(self.t["stage"])
        bw = (min(w, 190) - 5 * 4) / 6
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(6):
            p.setBrush(QColor(C.muted if i <= n else C.hover))
            p.drawRoundedRect(QRectF(x + i * (bw + 4), 61, bw, 3), 1.5, 1.5)
        y = 78.0
        if who:
            p.setBrush(QColor(C.amber if who == "you" else C.blue))
            p.drawEllipse(QPointF(x + 4, y + 9), 3.5, 3.5)
            p.setFont(font(9, 600))
            p.setPen(QColor(C.text))
            p.drawText(QRectF(x + 14, y, w, 18), Qt.AlignmentFlag.AlignVCenter, "Your turn" if who == "you" else "Claude's turn")
            y += 21
        f = font(9)
        p.setFont(f)
        p.setPen(QColor(C.muted))
        m, line, lines = QFontMetricsF(f), "", []
        for word in what.split():
            if line and m.horizontalAdvance(f"{line} {word}") > w:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        lines.append(line)
        room = int((H - 12 - y) // 17)
        if len(lines) > room:
            lines = [*lines[:room - 1], m.elidedText(" ".join(lines[room - 1:]), Qt.TextElideMode.ElideRight, w)]
        for i, s in enumerate(lines):
            p.drawText(QRectF(x, y + i * 17, w, 17), Qt.AlignmentFlag.AlignVCenter, m.elidedText(s, Qt.TextElideMode.ElideRight, w))


class BriefList(QWidget):
    """Every brief by brand, with its ads and a button to start another one."""
    open, made = Signal(object), Signal(object)  # made: the new ticket, or a sentence saying why not

    def __init__(self):
        super().__init__()
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(0, 0, 0, 0)
        self.v.setSpacing(8)
        self.busy = False
        self.made.connect(self.done)

    def fill(self):
        while self.v.count():
            w = self.v.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        try:
            rows, reg = BR.load(), TK.load()
        except (BR.BriefError, OSError, ValueError) as e:
            self.v.addWidget(label(str(e), "muted", wrap=True))
            return
        brand = None
        for b in rows:
            if b["brand"] != brand:
                if brand:
                    self.v.addWidget(label(""))
                brand = b["brand"]
                self.v.addWidget(label(brand, "head"))
            self.v.addWidget(self.row(b, [t for t in BR.ads(b["brief_id"], reg) if TK.proj_of(t).is_dir()]))

    def row(self, b: dict, ads: list[dict]) -> QWidget:
        w = QFrame(objectName="brief")
        h = QHBoxLayout(w)
        h.setContentsMargins(16, 10, 12, 10)
        h.setSpacing(8)
        v = QVBoxLayout()
        v.setSpacing(2)
        v.addWidget(label(b["brief_name"], "head"))
        n = len(BR.hooks(b))
        v.addWidget(label("  ·  ".join(x for x in (b["brief_id"], f"{n} hook{'s' * (n != 1)}" if n else "", ", ".join(BR.aspects(b))) if x), "muted"))
        h.addLayout(v)
        h.addStretch(1)
        for t in ads:
            h.addWidget(button(f"Ad {t['ad']}  ·  {STAGES[t['stage']]}", tip=t["name"], kind="line", click=lambda t=t: self.open.emit(t)))
        ok = BR.has_script(b)
        new = button("New ad" if ok else "No script yet", "plus" if ok else "", click=lambda: self.make(b["brief_id"], new))
        new.setEnabled(ok and not self.busy)
        h.addWidget(new)
        return w

    def make(self, brief_id: str, b):
        if self.busy:
            return
        self.busy = True
        b.setText("Making it…")
        b.setEnabled(False)

        def work():
            try:
                self.made.emit(BR.make_ad(brief_id))
            except (Exception, SystemExit) as e:
                self.made.emit(f"Could not make the ad: {e}")
        threading.Thread(target=work).start()

    def done(self, _):
        self.busy = False
        self.fill()


class AdTabs(QTabBar):
    """The strip along the very top: all ads, then every ad being edited, one click apart."""
    home, picked = Signal(), Signal(object)

    def __init__(self):
        super().__init__()
        self.setDrawBase(False)
        self.setExpanding(False)
        self.setUsesScrollButtons(True)
        self.setElideMode(Qt.TextElideMode.ElideRight)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName("Active ads")
        self.ads, self.seen, self.on, self.stamp = [], set(), "", None
        self.addTab("All ads")
        self.currentChanged.connect(self.pick)
        self.poll = QTimer(self, interval=1500, timeout=self.load)
        self.poll.start()
        self.load()

    def tabSizeHint(self, i):
        s = super().tabSizeHint(i)
        return QSize(min(s.width(), 220), s.height())

    def load(self, force: bool = False):
        try:
            st = TK.REG.stat().st_mtime_ns
            if st == self.stamp and not force:
                return
            ads = all_ads()
        except (OSError, ValueError):
            return
        self.stamp = st
        self.ads = [t for t in ads if t["slug"] in self.seen or t["stage"] != "delivered" and (t["stage"] == "edit" or has_cut(TK.proj_of(t)))]
        self.blockSignals(True)
        while self.count() > len(self.ads) + 1:
            self.removeTab(self.count() - 1)
        for i, t in enumerate(self.ads, 1):
            if i == self.count():
                self.addTab("")
            self.setTabText(i, t["name"].replace("&", "&&"))
            self.setTabToolTip(i, f"{t['name']}  ({STAGES[t['stage']]})")
        self.setCurrentIndex(next((i for i, t in enumerate(self.ads, 1) if t["slug"] == self.on), 0))
        self.blockSignals(False)

    def show_ad(self, slug: str = ""):
        """Mark the ad that is open now; none means the page with all ads."""
        self.on = slug
        if slug:
            self.seen.add(slug)
        self.load(True)

    def pick(self, i: int):
        if i > 0:
            self.picked.emit(self.ads[i - 1])
        else:
            self.home.emit()


class Home(QWidget):
    open = Signal(object)

    def __init__(self, media):
        super().__init__(objectName="page")
        self.media, self.cards, self.stamp, self.cols = media, [], None, 0
        self.grid = QGridLayout()
        self.grid.setSpacing(14)
        self.count = label("", "muted")
        self.filter = QButtonGroup(self)
        head = QHBoxLayout()
        head.setSpacing(4)
        logo = label("")
        logo.setPixmap(app_icon().pixmap(28, 28))
        head.addWidget(logo)
        head.addSpacing(6)
        head.addWidget(label("MasterCut", "title"))
        head.addSpacing(10)
        head.addWidget(self.count)
        head.addStretch(1)
        for i, n in enumerate(("All", "Your turn", "Claude's turn", "Briefs")):
            b = button(n, kind="tab")
            b.setCheckable(True)
            b.setChecked(i == 0)
            self.filter.addButton(b, i)
            head.addWidget(b)
        self.filter.idClicked.connect(lambda *_: self.place())
        head.addSpacing(8)
        head.addWidget(button("New ad", "plus", "Start an empty ad", "main", self.new))
        self.briefs = BriefList()
        self.briefs.open.connect(self.open)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(36, 28, 36, 36)
        v.setSpacing(20)
        v.addLayout(head)
        v.addLayout(self.grid)
        v.addWidget(self.briefs)
        v.addStretch(1)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(body)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(area)
        self.poll = QTimer(self, interval=1500, timeout=self.load)
        self.load()

    def showEvent(self, _):
        self.load(True)
        self.poll.start()

    def hideEvent(self, _):
        self.poll.stop()

    def load(self, force: bool = False):
        try:
            st = TK.REG.stat().st_mtime_ns if TK.REG.exists() else 0  # 0 = no ads made yet
            if st == self.stamp and not force:
                return
            tickets = all_ads()
        except (OSError, ValueError):
            return
        self.stamp = st
        order = {"you": 0, "claude": 1, "": 2}
        tickets.sort(key=lambda t: (t["stage"] == "delivered", order[turn(t)[0]], -t["n"]))
        for c in self.cards:
            c.deleteLater()
        rows = all_briefs()
        self.cards = [Card(t, self.media, BR.label(t, rows)) for t in tickets]
        for c in self.cards:
            c.open.connect(self.open)
        self.place()

    def new(self):
        name, ok = QInputDialog.getText(self, "New ad", "Name of the ad")
        if ok and name.strip():
            self.open.emit(TK.new_ad(" ".join(name.split())))

    def place(self):
        while self.grid.count():
            self.grid.takeAt(0)
        want = ("", "you", "claude", "briefs")[self.filter.checkedId()]
        if want == "briefs" and not self.briefs.busy:
            self.briefs.fill()
        self.briefs.setVisible(want == "briefs")
        on = [c for c in self.cards if not want or turn(c.t)[0] == want]
        for c in self.cards:
            c.setVisible(c in on)
        for i in range(self.cols):
            self.grid.setColumnStretch(i, 0)
        self.cols = max(1, (self.width() - 72 + 14) // (380 + 14))
        for i, c in enumerate(on):
            self.grid.addWidget(c, i // self.cols, i % self.cols)
        for i in range(self.cols):
            self.grid.setColumnStretch(i, 1)
        self.count.setText("" if want == "briefs" else str(len(on)) if on else "Nothing here right now" if self.cards else "No ads yet. Press New ad to start one")

    def resizeEvent(self, _):
        if max(1, (self.width() - 72 + 14) // (380 + 14)) != self.cols:
            self.place()


# ---------- shots ----------

# ---------- window ----------

class Toast(QFrame):
    def __init__(self, parent):
        super().__init__(parent, objectName="toast")
        self.setStyleSheet(f"QFrame#toast {{ background: {C.hover}; border: 1px solid {C.line2}; border-radius: 10px; }}")
        self.text, self.file = label("", wrap=True), None
        self.b = button("Show file", kind="line", click=lambda: reveal(Path(self.file)))
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 8, 10, 8)
        h.addWidget(self.text)
        h.addWidget(self.b)
        self.gone = QTimer(self, singleShot=True, timeout=self.hide)
        self.hide()

    def say(self, text: str, file=None):
        self.text.setText(text[:400])
        self.file = file
        self.b.setVisible(bool(file))
        m = self.text.fontMetrics().horizontalAdvance(text[:400])
        self.text.setFixedWidth(min(560, m + 8))
        self.adjustSize()
        self.setFixedHeight(self.layout().heightForWidth(self.width()) if m > 552 else self.sizeHint().height())
        self.place()
        self.show()
        self.raise_()
        self.gone.start(12000 if file else 3000 + 40 * len(text))

    def place(self):
        self.move((self.parent().width() - self.width()) // 2, 100)


class Window(QMainWindow):
    def __init__(self, settings: QSettings):
        super().__init__()
        self.settings, self.t = settings, None
        self.setWindowTitle("MasterCut")
        self.setWindowIcon(app_icon())
        self.editor = Editor()
        self.home, self.board = Home(self.editor.media), Board(self.editor.media)
        self.pages = QStackedWidget()
        for w in (self.home, self.board, self.editor):
            self.pages.addWidget(w)
        self.bar = QWidget(objectName="bar")
        self.bar.setFixedHeight(48)
        h = QHBoxLayout(self.bar)
        h.setContentsMargins(10, 0, 12, 0)
        h.setSpacing(6)
        self.tabs = QButtonGroup(self)
        for i, n in ((1, "Storyboard"), (2, "Edit")):
            b = button(n, kind="tab")
            b.setCheckable(True)
            self.tabs.addButton(b, i)
            h.addWidget(b)
        self.tabs.idClicked.connect(self.go)
        h.addStretch(1)
        h.addWidget(self.board.b_send)
        h.addWidget(self.editor.b_panels)
        h.addWidget(self.editor.b_check)
        h.addWidget(self.editor.b_export)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.ads = AdTabs()
        self.ads.home.connect(self.go_home)
        self.ads.picked.connect(self.switch)
        v.addWidget(self.ads)
        v.addWidget(self.bar)
        v.addWidget(self.pages, 1)
        self.setCentralWidget(body)
        self.bar.hide()
        self.toast = Toast(self)
        self.editor.toast.connect(self.toast.say)
        Player.out = settings.value("speaker") or None
        self.editor.output.connect(lambda n: (settings.setValue("speaker", n), settings.sync()))
        self.board.toast.connect(self.toast.say)
        self.board.placed.connect(self.placed)
        self.home.open.connect(self.open)
        self.home.briefs.made.connect(self.made)
        self.resize(1440, 900)
        self.setMinimumSize(1000, 640)
        if settings.value("place"):
            self.restoreGeometry(settings.value("place"))
        if settings.value("panels"):
            self.editor.panels.load(settings.value("panels"))

    def open(self, t: dict):
        self.t = t
        self.ads.show_ad(t["slug"])
        proj = TK.proj_of(t)
        self.go(1 if (proj / "05-storyboard/storyboard.json").exists() and not has_cut(proj) else 2)

    def switch(self, t: dict):
        """From one ad straight to another; the open one is left the normal way, so its work is saved."""
        self.editor.leave()
        self.board.leave()
        self.open(t)

    def made(self, t):
        if isinstance(t, str):
            return self.toast.say(t)
        n = len(BR.hooks(BR.find(t["brief"])))
        self.toast.say(f"{t['name']} is ready: ticket {t['n']}, with a sequence for each of its {n} hooks" if n > 1 else f"{t['name']} is ready: ticket {t['n']}")
        if self.pages.currentIndex() == 0:  # they may have opened another ad meanwhile
            self.open(t)

    def front(self, slug: str = ""):
        """MasterCut was started again: come to the front, on that ad if one was named."""
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized | Qt.WindowState.WindowActive)
        self.raise_()
        self.activateWindow()
        if slug and not QApplication.activeModalWidget() and not (self.t and self.t["slug"] == slug and self.pages.currentIndex()):
            self.switch(TK.resolve(TK.load(), slug))

    def placed(self, proj, cid: str):
        """A 3D scene, clip or still went on the timeline: show it there, unless another ad is open by now."""
        if self.t and self.pages.currentIndex() == 1 and TK.proj_of(self.t) == proj:
            self.editor.want = cid
            self.go(2)

    def go(self, page: int):
        if self.pages.currentIndex() == 1 and page != 1:
            self.board.leave()
        if self.pages.currentIndex() == 2 and page != 2:
            self.editor.leave()
        self.bar.show()
        self.tabs.button(page).setChecked(True)
        self.board.b_send.setVisible(page != 2)
        for b in (self.editor.b_panels, self.editor.b_check, self.editor.b_export):
            b.setVisible(page == 2)
        self.pages.setCurrentIndex(page)
        if page == 1:
            self.board.show_ad(TK.proj_of(self.t))
        else:
            self.editor.open(TK.proj_of(self.t))

    def go_home(self):
        self.editor.leave()
        self.board.leave()
        self.bar.hide()
        self.pages.setCurrentIndex(0)
        self.ads.show_ad()

    def keyPressEvent(self, ev):
        if self.pages.currentIndex() == 1 and self.board.key(ev):
            return
        if ev.key() == Qt.Key.Key_Escape and self.pages.currentIndex():
            self.go_home()

    def resizeEvent(self, _):
        self.toast.place()

    def closeEvent(self, ev):
        if self.editor.exporting:
            self.toast.say("The export is still running. Close again when it is done")
            return ev.ignore()
        self.board.commit()
        self.board.close()
        self.editor.commit_text()
        self.settings.setValue("place", self.saveGeometry())
        self.settings.setValue("panels", self.editor.panels.save())
        self.editor.player.close()


APP_ID = "MasterCut.OpenEditor"
ICO = ROOT / "tools" / "studio" / "mastercut.ico"


def save_ico() -> None:
    """Every size in one .ico, so the taskbar gets a sharp one."""
    sizes, pngs = (16, 24, 32, 48, 64, 128, 256), []
    for s in sizes:
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        app_icon().pixmap(QSize(s, s), 1.0).save(buf, "PNG")  # 1.0: real pixels, whatever the screen scaling
        pngs.append(bytes(data))
    at, head = 6 + 16 * len(sizes), struct.pack("<3H", 0, 1, len(sizes))
    for s, png in zip(sizes, pngs):
        head += struct.pack("<4B2H2I", s % 256, s % 256, 0, 0, 1, 32, len(png), at)
        at += len(png)
    ICO.write_bytes(head + b"".join(pngs))


def pythonw() -> Path:
    return Path(sys.executable).with_name("pythonw.exe")


def taskbar_identity(hwnd: int = 0, link: str = "") -> None:
    """Our own name and icon in the taskbar, for a window or a shortcut. Python from the Microsoft Store is a packaged
    app, so Windows shows Python's icon for its windows unless the window itself says otherwise."""
    try:
        from win32com.propsys import propsys, pscon
    except ImportError:
        return
    if link:
        store = propsys.SHGetPropertyStoreFromParsingName(link, None, 2, propsys.IID_IPropertyStore)  # 2 = read and write
        values = {}
    else:
        store = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
        values = {pscon.PKEY_AppUserModel_RelaunchCommand: f'"{pythonw()}" "{Path(__file__).resolve()}"',
                  pscon.PKEY_AppUserModel_RelaunchDisplayNameResource: "MasterCut",
                  pscon.PKEY_AppUserModel_RelaunchIconResource: f"{ICO},0"}
    for key, value in {**values, pscon.PKEY_AppUserModel_ID: APP_ID}.items():
        store.SetValue(key, propsys.PROPVARIANTType(value))
    if link:
        store.Commit()


def desktop_icon() -> None:
    """A normal shortcut that starts MasterCut without a console window."""
    app = QApplication.instance() or QApplication([])  # noqa: F841  (pixmaps need it)
    save_ico()
    ps = ("$w=New-Object -ComObject WScript.Shell;$d=[Environment]::GetFolderPath('Desktop');$s=$w.CreateShortcut(\"$d\\MasterCut.lnk\");"
          f"$s.TargetPath='{pythonw()}';$s.Arguments='\"{Path(__file__).resolve()}\"';$s.WorkingDirectory='{ROOT}';"
          f"$s.IconLocation='{ICO}';$s.Description='MasterCut: storyboard and edit every ad';$s.Save();$s.FullName")
    link = subprocess.run(["powershell", "-NoProfile", "-Command", "-"], input=ps, capture_output=True, text=True, check=True).stdout.strip()
    taskbar_identity(link=link)
    print(link)


class Once(QLocalServer):
    """Only one MasterCut runs at a time. Starting it again brings the open window forward, on the ad that was asked for."""
    asked = Signal(str)

    def __init__(self, key: str = APP_ID):
        super().__init__()
        self.key, self.lock = key, None
        self.newConnection.connect(self.hear)

    def first(self, ref: str = "", wait: float = 10) -> bool:
        """True: this is the only one. False: the one that is open has been told. Windows frees the lock even after a crash."""
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype, k.CreateMutexW.argtypes = ctypes.c_void_p, (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
        k.CloseHandle.argtypes = (ctypes.c_void_p,)
        end = time.monotonic() + wait
        while True:
            lock = k.CreateMutexW(None, 0, self.key)
            if lock and ctypes.get_last_error() != 183:  # 183 = somebody has it already
                self.lock = lock
                self.listen(self.key)
                return True
            if lock:
                k.CloseHandle(lock)
            if self.tell(ref) or time.monotonic() > end:
                return False
            time.sleep(0.2)  # the other one is just starting or just closing

    def tell(self, ref: str) -> bool:
        s = QLocalSocket()
        s.connectToServer(self.key)
        if not s.waitForConnected(500):
            return False
        ctypes.windll.user32.AllowSetForegroundWindow(-1)  # Windows lets only the program just clicked hand over the front
        s.write((ref + "\n").encode())
        return s.waitForBytesWritten(1000) and (s.waitForReadyRead(5000) or s.bytesAvailable() > 0)

    def hear(self):
        while s := self.nextPendingConnection():
            s.disconnected.connect(s.deleteLater)
            s.readyRead.connect(lambda s=s: self.read(s))
            self.read(s)

    def read(self, s: QLocalSocket):
        if s.canReadLine():
            ref = bytes(s.readLine()).decode().strip()
            s.write(b"ok")
            s.flush()
            self.asked.emit(ref)


def main() -> None:
    args = sys.argv[1:]
    if args and args[0] in ("-h", "--help"):
        return print(__doc__)
    if args and args[0] == "--icon":
        return desktop_icon()
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)  # its own taskbar button
    app = QApplication(sys.argv[:1])
    ad = TK.resolve(TK.load(), args[0]) if args else None
    once = Once()
    if not once.first(ad["slug"] if ad else ""):
        return
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    w = Window(QSettings(str(ROOT / "mastercut" / "studio" / "window.ini"), QSettings.Format.IniFormat))
    if ad:
        w.open(ad)
    once.asked.connect(w.front)
    if not ICO.exists():
        save_ico()
    taskbar_identity(int(w.winId()))
    w.show()
    code = app.exec()
    w.settings.sync()
    os._exit(code)  # everything is saved by now; waiting for the video decoders to unwind can hang the process


if __name__ == "__main__":
    main()
