"""The studio's editor page: Project, Captions, Program, Details and Timeline, as panels you can move around.

Every change goes through edit_core.Cut.apply, the same door Claude uses, and the page follows the file: an edit made by
Claude appears here within a quarter of a second, lit up on the timeline.
"""
from __future__ import annotations

import functools
import json
import os
import subprocess
import threading
from pathlib import Path

import av
from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QActionGroup, QColor, QIcon, QImage, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QColorDialog, QDialog, QDoubleSpinBox, QFileDialog, QGridLayout, QHBoxLayout, QInputDialog,
                               QListView, QListWidget, QMenu, QPlainTextEdit, QScrollArea, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

import ad_check
import edit_core as EC
import studio_project as SP
from studio_bins import FILES, Bins, SeqTabs
from studio_check import Check
from studio_export import Export
from studio_look import C, ICON, Slide, button, font, icon, label
from studio_player import Media, Player, draw_caption, outputs
from studio_panels import Panels
from studio_timeline import EC_AUDIO, HEAD, RULER, Timeline, clock

TOOLS = [("select", "V", "Select. Drag clips to move them, edges to trim, Alt+drag to copy, empty space to select several"),
         ("forward", "A", "Select everything from here on (Shift: this track only)"),
         ("ripple", "B", "Ripple edit: trim, and everything after closes up"),
         ("roll", "N", "Rolling edit: move the cut between two clips"),
         ("stretch", "R", "Rate stretch: drag an edge to make the clip faster or slower"),
         ("razor", "C", "Cut where you click (Shift: every track)"),
         ("slip", "Y", "Slip: show another part of the footage, same place"),
         ("slide", "U", "Slide: move a clip while its neighbours give way"),
         ("hand", "H", "Hand: drag the timeline around"),
         ("zoom", "Z", "Zoom in where you click (Alt: out)")]


@functools.lru_cache(256)
def picture_size(src: str) -> tuple[int, int] | None:
    """Width and height of a clip or still as it is shown, None when it cannot be read."""
    try:
        with av.open(src) as f:
            v = f.streams.video[0]
            fr = next(f.decode(v))
            return (fr.height, fr.width) if int(getattr(fr, "rotation", 0) or 0) % 180 else (fr.width, fr.height)
    except (OSError, av.error.FFmpegError, IndexError, StopIteration):
        return None


class Screen(QWidget):
    """The picture, letterboxed, with the caption drawn like the export draws it."""

    def __init__(self):
        super().__init__()
        self.img, self.e, self.f, self.typing, self.phone = QImage(), None, 0, None, ""
        self.setMinimumSize(180, 200)

    def show_frame(self, img: QImage, f: int):
        if not img.isNull():
            self.img = img
        self.f = f
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(C.bg))
        if not self.e:
            return
        W, H = self.width() - 24, self.height() - 20
        k = min(W / self.e["width"], H / self.e["height"])
        w, h = self.e["width"] * k, self.e["height"] * k
        r = QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
        p.fillRect(r, QColor("black"))
        if not self.img.isNull():
            p.drawImage(r, self.img)
        e = self.e
        if self.typing:
            cid, text = self.typing
            e = dict(e, captions=[dict(c, text=text) if c["id"] == cid else c for c in e["captions"]])
        p.setClipRect(r)
        draw_caption(p, r, e, self.f / e["fps"])
        if self.phone and EC.shape_of(e) == "9:16":
            self._phone(p, r)

    def _phone(self, p: QPainter, r: QRectF):
        """What the app covers with its own buttons and text. Only on this screen, never in the export."""
        k, area = r.width() / 1080, QPainterPath()
        area.setFillRule(Qt.FillRule.WindingFill)
        for _, x, y, w, h in ad_check.PHONE[self.phone]:
            area.addRect(QRectF(r.left() + x * k, r.top() + y * k, w * k, h * k))
        p.setPen(QPen(QColor(255, 255, 255, 150), 1, Qt.PenStyle.DashLine))
        p.setBrush(QColor(220, 60, 80, 70))
        p.drawPath(area.simplified())
        # a rough picture of the app itself, so it is clear what sits where
        ink = QColor(255, 255, 255, 215)

        def text(x, y, size, s, bold=False, w=700, mid=False):
            f = font(9, 600 if bold else 400)
            f.setPixelSize(max(6, round(size * k)))
            p.setFont(f)
            p.setPen(ink)
            p.drawText(QRectF(r.left() + (x - w / 2 if mid else x) * k, r.top() + y * k, w * k, size * 1.5 * k),
                       Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignHCenter if mid else Qt.AlignmentFlag.AlignLeft), s)
        tiktok = self.phone == "TikTok"
        text(540, 130, 42, "Following   For You" if tiktok else "Reels", True, mid=True)
        for i, (sign, n) in enumerate((("heart", "12K"), ("chat", "340"), ("share", "95"))):
            y = (900 if tiktok else 1130) + i * 165
            p.drawPixmap(QRectF(r.left() + 945 * k, r.top() + y * k, 72 * k, 72 * k), icon(sign, "#ffffff").pixmap(72, 72), QRectF())
            text(981, y + 78, 30, n, w=160, mid=True)
        text(60, 1440, 40, "Your brand", True)
        text(60, 1505, 34, "The ad's text goes here… more")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 60))
        p.drawRoundedRect(QRectF(r.left() + 60 * k, r.top() + 1590 * k, 780 * k, 90 * k), 14 * k, 14 * k)
        text(450, 1605, 36, "Shop now", True, mid=True)


class CapRow(QStyledItemDelegate):
    def sizeHint(self, *_):
        return QSize(100, 34)

    def paint(self, p, o, ix):
        t, text = ix.data(Qt.ItemDataRole.UserRole + 1), ix.data(Qt.ItemDataRole.DisplayRole)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = bool(o.state & QStyle.StateFlag.State_Selected)
        if on or o.state & QStyle.StateFlag.State_MouseOver:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C.hover if on else C.lane))
            p.drawRoundedRect(QRectF(o.rect).adjusted(0, 1, -4, -1), 7, 7)
        r = o.rect.adjusted(10, 0, -12, 0)
        p.setFont(font(8.5))
        p.setPen(QColor(C.faint))
        p.drawText(r, Qt.AlignmentFlag.AlignVCenter, t)
        r.setLeft(r.left() + 46)
        p.setFont(font(9.5))
        p.setPen(QColor(C.text if on else C.muted))
        p.drawText(r, Qt.AlignmentFlag.AlignVCenter, p.fontMetrics().elidedText(text.replace("\n", " "), Qt.TextElideMode.ElideRight, r.width()))
        p.restore()


class Note(QPlainTextEdit):
    """Saves when you leave it or press Enter; Shift+Enter makes a new line."""
    save = Signal(str)

    def __init__(self, text: str, hint: str, h: int = 74):
        super().__init__(text)
        self.was = text
        self.setPlaceholderText(hint)
        self.setAccessibleName(hint)
        self.setFixedHeight(h)
        self.setTabChangesFocus(True)

    def dirty(self) -> bool:
        return self.toPlainText() != self.was

    def commit(self):
        if self.dirty():
            self.was = self.toPlainText()
            self.save.emit(self.was)

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not ev.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            return self.clearFocus()
        if ev.key() == Qt.Key.Key_Escape:
            self.setPlainText(self.was)
            return self.clearFocus()
        super().keyPressEvent(ev)

    def focusOutEvent(self, ev):
        super().focusOutEvent(ev)
        self.commit()


class Meter(QWidget):
    """How loud the sound going to the speaker is, so silence in the ad is never mistaken for a dead speaker."""

    def __init__(self, player: Player):
        super().__init__()
        self.player, self.v = player, 0.0
        self.setFixedSize(46, 16)
        self.setToolTip("Sound going to your speaker")
        self.timer = QTimer(self, interval=40, timeout=self._tick)
        player.playing.connect(lambda on: self.timer.start() if on else None)

    def _tick(self):
        self.v = max(min(1.0, self.player.level ** 0.5), self.v * 0.86)
        if self.v < 0.01 and not self.player.is_playing:
            self.v = 0.0
            self.timer.stop()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setPen(Qt.PenStyle.NoPen)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i in range(8):
            on = self.v * 8 > i + 0.3
            p.setBrush(QColor((C.amber if i > 6 else C.green) if on else C.line2))
            p.drawRoundedRect(QRectF(i * 6, 3, 4, 10), 1.5, 1.5)


class Editor(QWidget):
    clips: list = []  # what Ctrl+C took, shared by every open ad
    output = Signal(str)             # the speaker the user picked, "" for the Windows default
    toast = Signal(str, object)      # text, file to show or None
    _loaded = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.setObjectName("page")
        self.cut: EC.Cut | None = None
        self.e: dict | None = None
        self.stamp, self.pr, self.spots, self.fast = None, None, {}, 0  # spots: where the playhead was in each sequence
        self.want = ""  # a clip to go to once the cut is open: one just placed from the 3D page
        self.media, self.player = Media(self), Player(self)
        self.screen, self.tl = Screen(), Timeline(self.media)
        self.bins, self.out, self.checker = Bins(self.media), Export(self), Check(self)
        self.view_shape = ""  # the shape the picture is shown in, "" = the edit's own
        self._build()
        self.player.shown.connect(self._frame)
        self.player.playing.connect(lambda on: self._play_icon())
        self.player.problem.connect(lambda s: self.toast.emit(s, None))
        self.tl.seek.connect(self._seek)
        self.tl.selected.connect(self._selected)
        self.tl.ops.connect(self.do)
        self.tl.menu.connect(self._menu)
        self._loaded.connect(self._open)
        self.tl.dropped.connect(self.drop)
        self.tl.used.connect(lambda: self.panels.set_active("timeline"))
        self.bins.toast.connect(self.toast)
        self.bins.names.connect(self._names)
        self.bins.use.connect(self.place)
        self.bins.open_seq.connect(self.show_seq)
        self.bins.export_seq.connect(self.export)
        self.bins.changed.connect(self._seqs)
        self.tabs.pick.connect(self.show_seq)
        self.out.state.connect(self._exporting)
        self.out.done.connect(self._export_done)
        self.checker.picked.connect(self._to_finding)
        self.found = None  # (sequence, seconds, id) of a finding whose sequence is still opening
        self.shuttle = QTimer(self, interval=40, timeout=self._roll)
        self.around = None  # (where to stop, where to go back to) while playing around the playhead
        self.poll = QTimer(self, interval=200, timeout=self._poll)
        for _, rows in self.keys():
            for ks, _, fn in rows:
                for k in ks.split("  "):
                    QShortcut(QKeySequence(k), self, activated=fn)

    def keys(self) -> list:
        """Premiere's default keys: (group, [(keys, what it does, function)]). The shortcuts window lists the same table."""
        tl, step, show = self.tl, self.step, self.panels.show_panel
        return [
            ("Play", [("Space", "Play or stop", self.toggle), ("L", "Play forward, again for faster", lambda: self.shuttle_by(1)),
                      ("K", "Stop", lambda: self.shuttle_by(0)), ("J", "Play backward, again for faster", lambda: self.shuttle_by(-1)),
                      ("Shift+K", "Play around the playhead", self.play_around),
                      ("Left", "Back one frame", lambda: self.nudge(-1)), ("Right", "Forward one frame", lambda: self.nudge(1)),
                      ("Shift+Left", "Back five frames", lambda: self.nudge(-5)), ("Shift+Right", "Forward five frames", lambda: self.nudge(5)),
                      ("Up", "Previous cut", lambda: self.jump(-1)), ("Down", "Next cut", lambda: self.jump(1)),
                      ("Home", "Start of the sequence", lambda: self.go(0)), ("End", "End of the sequence", lambda: self.go(10 ** 9))]),
            ("Tools", [(k, tip.split(":")[0].split(".")[0].split(" (")[0], lambda n=n: self.use(n)) for n, k, tip in TOOLS]),
            ("In, out and markers", [("I", "Mark in", lambda: self.io("in")), ("O", "Mark out", lambda: self.io("out")), ("X", "Mark the clip", self.mark_clip),
                                     ("Shift+I", "Go to in", lambda: self.to_io(0)), ("Shift+O", "Go to out", lambda: self.to_io(1)),
                                     ("Ctrl+Shift+I", "Clear in", lambda: self.io("in", True)), ("Ctrl+Shift+O", "Clear out", lambda: self.io("out", True)),
                                     ("Ctrl+Shift+X", "Clear in and out", lambda: self.do([("inout", "", {})])),
                                     (";", "Lift in to out", lambda: self.take_out("lift")), ("'", "Extract in to out, close the gap", lambda: self.take_out("extract")),
                                     ("M", "Add a marker", self.mark), ("Shift+M", "Next marker", lambda: self.to_mark(1)),
                                     ("Ctrl+Shift+M", "Previous marker", lambda: self.to_mark(-1))]),
            ("Edit", [("Ctrl+K", "Split at the playhead", self.split), ("Ctrl+Shift+K", "Split every track", lambda: self.split(True)),
                      ("Q", "Trim the start to the playhead", lambda: self.trim_to("start")), ("W", "Trim the end to the playhead", lambda: self.trim_to("end")),
                      ("Delete  Backspace", "Delete", self.delete), ("Shift+Delete", "Delete and close the gap", lambda: self.delete(True)),
                      ("Ctrl+C", "Copy", self.copy), ("Ctrl+X", "Cut", lambda: self.copy() and self.delete()), ("Ctrl+V", "Paste at the playhead", self.paste),
                      ("Ctrl+Z", "Undo", lambda: step(-1)), ("Ctrl+Shift+Z  Ctrl+Y", "Redo", lambda: step(1)),
                      ("Ctrl+A", "Select all", lambda: tl.pick([c["id"] for _, c in tl.items()])), ("Ctrl+Shift+A", "Select nothing", lambda: tl.pick([])),
                      ("D", "Select the clip at the playhead", self.pick_here), ("Alt+Left", "Move the clip one frame back", lambda: self.shift(-1)),
                      ("Alt+Right", "Move the clip one frame forward", lambda: self.shift(1)), ("Ctrl+L", "Link or unlink the sound", self.unlink),
                      ("Ctrl+R", "Speed", self.ask_speed), ("Shift+E", "Turn the clip on or off", self.enable), ("S", "Snap on or off", lambda: self.b_snap.toggle())]),
            ("Project", [(",", "Insert what is picked in Project", lambda: self.from_bins(True)), (".", "Put what is picked on a free track", lambda: self.from_bins(False)),
                         ("F", "Find this clip in Project", self.find_file), ("Ctrl+N", "New sequence", self.bins.new_seq), ("Ctrl+B", "New bin", self.bins.new_bin),
                         ("Ctrl+I", "Import files", self.bins.import_), ("Ctrl+M", "Export", self.export),
                         ("Ctrl+S", "Save (it saves by itself)", lambda: self.toast.emit("Everything saves by itself", None))]),
            ("View", [("=", "Zoom in", lambda: tl.zoom(1.4)), ("-", "Zoom out", lambda: tl.zoom(1 / 1.4)), ("\\", "Fit the sequence", tl.fit),
                      *((f"Shift+{i}", d.windowTitle(), lambda k=k: show(k)) for i, (k, d) in enumerate(self.panels.docks.items(), 1)),
                      ("`", "Make the panel under the mouse big, and back", self.panels.maximise), ("Ctrl+Alt+K", "Show these shortcuts", self.show_keys)])]

    def show_keys(self):
        d = QDialog(self)
        d.setWindowTitle("Keyboard shortcuts")
        g = QGridLayout()
        g.setHorizontalSpacing(34)
        g.setVerticalSpacing(22)
        columns = [QVBoxLayout() for _ in range(3)]
        for group, rows in self.keys():
            v = min(columns, key=lambda c: c.property("n") or 0)
            v.setProperty("n", (v.property("n") or 0) + len(rows) + 3)
            v.setSpacing(5)
            v.addWidget(label(group, "head"))
            for ks, text, _ in rows:
                h = QHBoxLayout()
                k = label(ks.split("  ")[0].replace("+", " + ") if len(ks) > 1 else ks, "muted")
                k.setFixedWidth(112)
                h.addWidget(k)
                h.addWidget(label(text), 1)
                v.addLayout(h)
            v.addSpacing(16)
        for i, v in enumerate(columns):
            v.addStretch(1)
            g.addLayout(v, 0, i)
        g.setContentsMargins(26, 22, 26, 14)
        d.setLayout(g)
        d.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        d.show()

    # ---------- layout ----------
    def _build(self):
        def panel(*items, w=None, margins=(14, 12, 10, 8)):
            x = QWidget(objectName="panel")
            v = QVBoxLayout(x)
            v.setContentsMargins(*margins)
            v.setSpacing(8)
            for i in items:
                v.addLayout(i) if isinstance(i, QHBoxLayout) else v.addWidget(i)
            return x

        def row(*items, gap=2):
            h = QHBoxLayout()
            h.setSpacing(gap)
            h.setContentsMargins(0, 0, 0, 0)
            for i in items:
                h.addStretch(1) if i is None else h.addWidget(i)
            return h

        self.caps = QListWidget()
        self.caps.setItemDelegate(CapRow(self.caps))
        self.caps.setMouseTracking(True)
        self.caps.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.caps.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.caps.setAccessibleName("Captions")
        self.caps.itemClicked.connect(self._cap_clicked)
        self.box = QWidget()
        self.form = QVBoxLayout(self.box)
        self.form.setContentsMargins(0, 0, 8, 0)
        self.form.setSpacing(10)
        details = QScrollArea()
        details.setWidgetResizable(True)
        details.setWidget(self.box)
        details.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.b_play = button(ic="play", tip="Play or pause (Space)", click=self.toggle)
        self.t_now, self.t_all = label("0:00:00", "head"), label("", "time")
        self.b_out = button(ic="sound", tip="Choose where the sound plays", click=self._out_menu)
        mid = QWidget(objectName="page")
        v = QVBoxLayout(mid)
        v.setContentsMargins(0, 0, 0, 8)
        v.setSpacing(0)
        v.addWidget(self.screen, 1)
        self.b_shape = button("9:16", tip="See and place the picture in another shape", click=self._shape_menu)
        self.b_phone = button(ic="phone", tip="See what TikTok, Reels or Facebook covers with its own buttons", click=self._phone_menu)
        left = QWidget()  # as wide as the sound controls, so the play button stays under the picture
        left.setFixedWidth(96)
        left.setLayout(row(self.b_shape, self.b_phone, None))
        right = QWidget()
        right.setFixedWidth(96)
        right.setLayout(row(None, Meter(self.player), self.b_out, gap=8))
        v.addLayout(row(left, None, self.t_now, button(ic="prev", tip="Previous cut (Up)", click=lambda: self.jump(-1)), self.b_play,
                        button(ic="next", tip="Next cut (Down)", click=lambda: self.jump(1)), self.t_all, None, right, gap=8))

        self.b_undo = button(ic="undo", tip="Undo (Ctrl+Z)", click=lambda: self.step(-1))
        self.b_redo = button(ic="redo", tip="Redo (Ctrl+Y)", click=lambda: self.step(1))
        self.b_split = button("Split", "split", "Split at the playhead (Ctrl+K). Ctrl+Shift+K splits every track", click=self.split)
        self.b_del = button("Delete", "delete", "Delete (Del). Shift+Del also closes the gap", click=self.delete)
        self.tools, kit = {}, QButtonGroup(self)
        for n, k, tip in TOOLS:
            b = self.tools[n] = button(ic=n, tip=f"{tip} ({k})", kind="tool", click=lambda n=n: self.use(n))
            b.setCheckable(True)
            kit.addButton(b)
        self.tools["select"].setChecked(True)
        self.b_snap = button(ic="magnet", tip="Snap to cuts and the playhead (S)", kind="tool")
        self.b_snap.setCheckable(True)
        self.b_snap.setChecked(True)
        self.b_snap.toggled.connect(lambda on: setattr(self.tl, "magnet", on))

        def gap():
            w = QWidget()
            w.setFixedWidth(12)
            return w
        tools = QWidget(objectName="bar")
        tools.setLayout(row(*self.tools.values(), gap(), self.b_snap, gap(), self.b_undo, self.b_redo, self.b_split, self.b_del, None,
                            button(ic="minus", tip="Zoom out (-)", click=lambda: self.tl.zoom(1 / 1.4)),
                            button(ic="plus", tip="Zoom in (=)", click=lambda: self.tl.zoom(1.4)),
                            button("Fit", tip="See the whole sequence (\\)", click=self.tl.fit)))
        tools.layout().setContentsMargins(8, 6, 10, 2)
        self.tabs = SeqTabs(self.bins)
        low = QWidget(objectName="panel")
        v = QVBoxLayout(low)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self.tabs)
        v.addWidget(tools)
        v.addWidget(self.tl, 1)

        self.panels = P = Panels(self)
        docks = {k: P.add(k, n, w) for k, n, w in (("project", "Project", self.bins), ("captions", "Captions", panel(self.caps)), ("timeline", "Timeline", low),
                                                   ("program", "Program", mid), ("details", "Details", panel(details)))}
        for k, w, h in (("project", 220, 150), ("captions", 220, 150), ("timeline", 420, 190), ("program", 260, 200), ("details", 230, 150)):
            docks[k].widget().setMinimumSize(w, h)
        H, V = Qt.Orientation.Horizontal, Qt.Orientation.Vertical
        P.addDockWidget(Qt.DockWidgetArea.TopDockWidgetArea, docks["project"])
        P.splitDockWidget(docks["project"], docks["timeline"], V)
        P.splitDockWidget(docks["project"], docks["program"], H)
        P.splitDockWidget(docks["program"], docks["details"], H)
        P.tabifyDockWidget(docks["project"], docks["captions"])
        docks["project"].raise_()
        P.resizeDocks([docks["project"], docks["program"], docks["details"]], [310, 690, 280], H)
        P.resizeDocks([docks["project"], docks["timeline"]], [470, 400], V)
        P.settle()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(P)
        self.b_export = button("Export", "export", "Export this sequence, or all of them in every shape (Ctrl+M)", "main", self.export)
        self.b_check = button("Check my ad", "check", "Look for mistakes before you export: words, captions, black frames, sound, takes", "line", self.check)
        self.b_panels = button("Panels", tip="Show, hide or put back the panels", kind="line", click=self._panels_menu)

    def _panels_menu(self):
        m = QMenu(self)
        self.panels.fill(m)
        m.addSeparator()
        m.addAction("Keyboard shortcuts", self.show_keys)
        m.exec(self.b_panels.mapToGlobal(self.b_panels.rect().bottomLeft()) + QPoint(0, 4))

    def _above(self, b, m):
        m.exec(b.mapToGlobal(b.rect().topLeft()) - QPoint(0, m.sizeHint().height() + 4))

    def _choices(self, names: list, now: str, done) -> QMenu:
        """A menu to pick one of [(text, value)] from."""
        m = QMenu(self)
        group = QActionGroup(m)
        for text, v in names:
            a = m.addAction(text, lambda v=v: done(v))
            a.setCheckable(True)
            a.setChecked(v == now)
            group.addAction(a)
        return m

    def _shape_menu(self):
        if self.e:
            own = EC.shape_of(self.e)
            self._above(self.b_shape, self._choices([(own, "")] + [(s, s) for s in EC.SHAPES if s != own], self.view_shape, self.see_shape))

    def see_shape(self, shape: str):
        """Show the ad in another shape; the edit itself keeps its own."""
        self.commit_text()
        self.view_shape = "" if self.e and shape == EC.shape_of(self.e) else shape
        if self.e:
            self._take(self.e)

    def _phone_menu(self):
        m = self._choices([("Off", ""), *((a, a) for a in ad_check.PHONE)], self.screen.phone, self.see_phone)
        m.setTitle("Phone preview")
        self._above(self.b_phone, m)

    def see_phone(self, app: str):
        self.screen.phone = app
        if app and self.e and EC.shape_of(self.screen.e) != "9:16":
            if EC.shape_of(self.e) != "9:16":
                self.toast.emit("The phone preview is for 9:16 ads", None)
            else:
                self.see_shape("")
        self.b_phone.setIcon(icon("phone", C.blue if app else C.text))
        self.screen.update()

    def _out_menu(self):
        m = QMenu(self)
        names = outputs()
        for text, name in [("Windows default", None)] + [(n, n) for n in names]:
            a = m.addAction(text, lambda n=name: self._set_out(n))
            a.setCheckable(True)
            a.setChecked(name == Player.out)
        if Player.out and Player.out not in names:
            m.addAction(f"{Player.out} (not connected)").setEnabled(False)
        m.addSeparator()
        m.addAction("Play a test sound", self.player.test_sound)
        self._above(self.b_out, m)

    def _set_out(self, name):
        self.player.set_output(name)
        self.output.emit(name or "")

    # ---------- opening and following the file ----------
    def open(self, proj: Path):
        if self.cut and self.cut.proj == proj:
            self._go_want()  # it may have been there already
            self.bins.refresh()
            return self.poll.start()
        self.close_cut()
        self.pr = SP.Project(proj)
        self.bins.set_project(proj)
        self._switch(self.pr.cut())

    def show_seq(self, ref: str):
        """Open another sequence of this ad."""
        if not self.pr:
            return
        try:
            q = self.pr.open_seq(ref)
        except (EC.EditError, OSError) as x:
            return self.toast.emit(str(x), None)
        self.bins.refresh(True)
        if not self.cut or q["id"] != self.cut.seq:
            self._switch(self.pr.cut())

    def _switch(self, cut):
        self.commit_text()
        self.stop()
        self.poll.stop()
        if self.cut and self.e:
            self.spots[self.cut.path] = self.player.pos
        self.cut = cut

        def go():
            try:
                self._loaded.emit(cut, cut.load())  # the first time, this measures every clip
            except Exception as x:
                self._loaded.emit(cut, x)
        threading.Thread(target=go, daemon=True).start()

    def _seqs(self, seqs: list, on: str):
        """The Project panel read the project again: new names, a lock, or Claude opened another sequence."""
        self.tabs.fill(seqs, on)
        if self.cut and self.pr and on != self.cut.seq:
            self._switch(self.pr.cut(on))

    def _names(self, names: dict):
        self.tl.names = names
        self.tl.update()

    def _open(self, cut, e):
        if cut is not self.cut:
            return
        if isinstance(e, Exception):
            self.cut = None
            return self.toast.emit(f"Could not open the cut: {e}", None)
        placed = self.want  # _take goes to it and forgets it
        self._take(e, fresh=True)
        self.stamp = None  # an edit made while it loaded is picked up by the first look
        self.poll.start()
        if not placed or self.want:
            self.go(self.spots.get(cut.path, 0))
        if self.found and self.found[0] == cut.path:
            self._to_finding(cut, *self.found[1:])
        self.found = None

    def close_cut(self):
        self.commit_text()
        self.stop()
        if self.cut and self.e:
            self.spots[self.cut.path] = self.player.pos
        self.pr = None
        self.bins.set_project(None)
        self.tabs.reset()
        self.poll.stop()
        self.cut = self.e = self.screen.e = None
        self.screen.img = QImage()
        self.player.set_cut(None, None)
        self.tl.set_cut(None, True)
        self.caps.clear()

    def leave(self):
        self.commit_text()
        self.stop()

    def commit_text(self):
        for n in self.box.findChildren(Note):
            n.commit()

    def _stamp(self):
        try:
            return self.cut.path.stat().st_mtime_ns
        except OSError:
            return None

    def _poll(self):
        if not self.cut:
            return
        try:
            of = self.pr.path.stat().st_mtime_ns
        except OSError:
            of = None
        if of != getattr(self, "_of", of):
            self.bins.refresh()
        self._of = of
        st = self._stamp()
        if st is None or st == self.stamp:
            return
        try:
            e = self.cut.load()
        except (EC.EditError, ValueError, OSError):
            return
        self.stamp = st
        if self.e and bool(e.get("locked")) != bool(self.e.get("locked")):
            self.bins.refresh(True)
            self._take(e)
            return self.toast.emit("Approved and locked" if e.get("locked") else "Unlocked, you can edit it again", None)
        if not self.e or e["rev"] == self.e["rev"]:
            return
        old, mine = {c["id"]: (t, c) for t, c in self.tl.items()}, self.want
        self._take(e)
        new = {c["id"]: (t, c) for t, c in self.tl.items()}
        changed = [i for i, v in new.items() if old.get(i) != v]
        self.tl.reveal(changed)
        gone = len(old.keys() - new.keys())
        what = ", ".join(x for x in (f"{len(changed)} changed" if changed else "", f"{gone} removed" if gone else "") if x)
        if not (mine and changed == [mine]):  # that one was placed from the 3D page
            self.toast.emit("Claude edited the timeline" + (f": {what}" if what else ""), None)

    def _go_want(self):
        hit = next((c for _, c in self.tl.items() if c["id"] == self.want), None) if self.want and self.e else None
        if hit:
            self.want = ""
            self.go(round(hit["start"] * self.e["fps"]))
            self.tl.pick([hit["id"]])

    def _take(self, e: dict, fresh: bool = False):
        """Show this version of the cut everywhere."""
        self.e, self.screen.e = e, EC.shaped(e, self.view_shape)
        self.b_shape.setText(EC.shape_of(self.screen.e))
        self.tl.set_cut(e, fresh)
        self.player.set_cut(self.cut, self.screen.e)
        self.checker.edited(self.cut, e)
        self.t_all.setText(clock(EC.duration(e), e["fps"]))
        self._fill_caps()
        self._inspect()
        self._state()
        self.screen.update()
        self._go_want()

    def _state(self):
        if not self.cut or not self.e:
            return
        self.b_undo.setEnabled((self.cut.hist / f"{self.e['undo'] - 1:06d}.json").exists())
        self.b_redo.setEnabled((self.cut.hist / f"{self.e['undo'] + 1:06d}.json").exists())
        self.b_del.setEnabled(bool(self.tl.sel))

    # ---------- edits ----------
    def do(self, ops: list) -> dict | None:
        """Make this change; the new cut, or nothing when it could not be done."""
        if not self.cut or not self.e or not ops:
            return
        try:
            e = self.cut.apply(ops, by="you")
        except (EC.EditError, OSError) as x:
            self.tl.update()
            return self.toast.emit(str(x), None)
        self.stamp = self._stamp()
        self._take(e)
        return e

    def step(self, d: int):
        self.commit_text()
        if not self.cut:
            return
        try:
            e = self.cut.step(d)
        except (EC.EditError, OSError) as x:
            return self.toast.emit(str(x).capitalize(), None)
        self.stamp = self._stamp()
        self._take(e)

    # ---------- clips from the Project panel or from Windows ----------
    @staticmethod
    def length(c: dict) -> float:
        if c.get("dur"):
            return float(c["dur"])
        return 3.0 if Path(c["src"]).suffix.lower() in EC.IMAGES else max(0.1, EC.media_dur(c["src"]) - c.get("in", 0))

    def _add(self, ops: list, end: float):
        """Do it, then select what came in and go to its end, like Premiere."""
        had = {c["id"] for _, c in self.tl.items()}
        if self.do(ops):
            new = [(t, c) for t, c in self.tl.items() if c["id"] not in had]
            made = [c["id"] for t, c in new if any(k.get("src") and Path(k["src"]) == Path(c.get("src") or "") for _, _, k in ops)]
            self.tl.pick(made)
            self.go(round(end * self.e["fps"]))

    def place(self, clips: list, insert: bool = False):
        """At the playhead: on the lowest free track with nothing above it, or pushing everything after it to the right."""
        if not self.e or not clips:
            return
        fps = self.e["fps"]
        at = 0.0 if EC.duration(self.e) == 0 else (self.player.pos + (self.player.pos == self.player.total - 1)) / fps  # the last frame means after it
        try:
            total = sum(self.length(c) for c in clips)
        except (EC.EditError, OSError) as x:
            return self.toast.emit(str(x), None)
        ops, row = [], {}
        for kind in ("V", "A"):
            if not any((Path(c["src"]).suffix.lower() in EC_AUDIO) == (kind == "A") for c in clips):
                continue
            ts = [t for t in self.e["tracks"] if t["id"][0] == kind and not EC.is_vo(t)]
            ts.sort(key=lambda t: int(t["id"][1:]))
            busy = [any(c["start"] < at + total and c["end"] > at for c in t["clips"]) for t in ts]
            free = [t["id"] for i, t in enumerate(ts) if not self.tl.fixed(t["id"]) and not t["hidden"]
                    and (insert or not (any(busy[i:]) if kind == "V" else busy[i]))]
            if free:
                row[kind] = free[0]
            else:
                row[kind] = f"{kind}{1 + max(int(t['id'][1:]) for t in self.e['tracks'] if t['id'][0] == kind)}"
                ops.append(("addtrack", row[kind], {}))
        self._put(ops, clips, lambda c: row["A" if Path(c["src"]).suffix.lower() in EC_AUDIO else "V"], at, insert)

    def _put(self, ops, clips, row, at, insert):
        for c in clips:
            ops.append(("insert", "", {**c, "track": row(c), "at": at}) if insert else ("add", "", {**c, "track": row(c), "start": at}))
            at += self.length(c)
        self._add(ops, at)

    def drop(self, clips: list, track: str, at: float, insert: bool):
        try:
            self._put([], clips, lambda c: track, at, insert)
        except (EC.EditError, OSError) as x:
            self.toast.emit(str(x), None)

    def from_bins(self, insert: bool):
        clips = self.bins.clips()
        self.place(clips, insert) if clips else self.toast.emit("Pick a clip in the Project panel first", None)

    def find_file(self):
        c = self.here()
        if c and c.get("src"):
            self.panels.show_panel("project")
            if not self.bins.show_file(c["src"]):
                self.toast.emit("This file is not in the Project panel", None)

    # ---------- what the keys do ----------
    def here(self) -> dict | None:
        """The selected clip, or the one you see at the playhead."""
        if not self.e:
            return None
        got = [c for t, c in map(self.tl.get, self.tl.sel) if c and t != "captions"]
        return got[0] if got else next((c for a, b, c in EC.segments(self.e) if c and a <= self.player.pos < b), None)

    def pick_here(self):
        self.tl.pick([])
        c = self.here()
        if c:
            self.tl.pick([c["id"]])

    def io(self, side: str, clear: bool = False):
        if self.e:
            f = self.player.pos + (side == "out")  # the frame you are on is the last one in
            self.do([("inout", "", {side: None if clear else f / self.e["fps"]})])

    def to_io(self, i: int):
        x = (self.e.get("inout") or [None, None])[i] if self.e else None
        if x is not None:
            self.go(round(x * self.e["fps"]) - i)

    def mark_clip(self):
        c = self.here()
        if c:
            self.do([("inout", "", {}), ("inout", "", {"in": c["start"], "out": c["end"]})])

    def take_out(self, op: str):
        a, b = (self.e.get("inout") or [None, None]) if self.e else (None, None)
        if a is None and b is None:
            return self.toast.emit("Mark an in and an out point first (I and O)", None)
        a, b = a or 0.0, EC.duration(self.e) if b is None else b
        if self.do([(op, "", {"start": a, "end": b}), ("inout", "", {})]):
            self.go(round(a * self.e["fps"]))

    def mark(self):
        if self.e:
            self.do([("mark", "", {"at": self.player.pos / self.e["fps"], "text": ""})])

    def to_mark(self, d: int):
        if self.e:
            at = sorted(round(m["at"] * self.e["fps"]) for m in self.e.get("markers", []))
            at = [f for f in at if (f > self.player.pos if d > 0 else f < self.player.pos)]
            if at:
                self.go(at[0] if d > 0 else at[-1])

    def name_mark(self, m: dict):
        text, ok = QInputDialog.getText(self, "Marker", "Text", text=m.get("text", ""))
        if ok:
            self.do([("mark", m["id"], {"text": text.strip()})])

    def shift(self, d: int):
        """Move the selected clips by whole frames."""
        got = [(t, c) for t, c in map(self.tl.get, self.tl.sel) if c] if self.e else []
        got = [(t, c) for t, c in got if not (t[0] == "A" and any(EC.partner(self.e, c["id"]) == o["id"] for _, o in got))]  # its video takes it along
        by = d / self.e["fps"] if got else 0
        if not got or min(c["start"] for _, c in got) + by < -1e-6:
            return
        ops = []
        for t, c in sorted(got, key=lambda x: -d * x[1]["start"]):
            if t == "captions":
                k = [("cap", c["id"], {"end": c["end"] + by}), ("cap", c["id"], {"start": c["start"] + by})]
                ops += k if d > 0 else k[::-1]
            else:
                ops.append(("move", c["id"], {"start": c["start"] + by}))
        self.do(ops)

    def ask_speed(self):
        c = self.here()
        if not c or not c.get("mdur"):
            return self.toast.emit("Select a video or sound clip first", None)
        v, ok = QInputDialog.getDouble(self, "Speed", "Percent", 100 * EC.speed(c), 10, 1000, 1)
        if ok and abs(v / 100 - EC.speed(c)) > 1e-4:
            self.do([("stretch", c["id"], {"speed": v / 100})])

    def enable(self):
        got = [c for t, c in map(self.tl.get, self.tl.sel) if c and t != "captions"] if self.e else []
        if got:
            on = not got[0]["enabled"]
            self.do([("set", c["id"], {"enabled": on}) for c in got])

    # ---------- playing: J K L ----------
    def _play_icon(self):
        self.b_play.setIcon(icon("pause" if self.player.is_playing or self.fast else "play"))

    def stop(self):
        self.around = None
        self.shuttle_by(0)

    def toggle(self):
        self.around = None
        if self.fast:
            return self.shuttle_by(0)
        self.player.toggle()

    def shuttle_by(self, d: int):
        """L plays, again doubles it up to 8x; J the same backward; the other way starts over; K stops."""
        now = 1 if self.player.is_playing else self.fast
        self.around = None
        if not d or not self.e:
            v = 0
        elif now * d > 0:
            v = d * min(8, 2 * abs(now))
        else:
            v = d
        was, self.fast = self.fast, 0 if v == 1 else v
        if v == 1:
            self.shuttle.stop()
            self.player.play()
        elif v:
            self.player.pause()
            self.spot = float(self.player.pos)
            self.shuttle.start()
        else:
            self.shuttle.stop()
            self.player.pause()
            if was:
                self.player.seek(self.player.pos)  # the full picture
        self._play_icon()

    def _roll(self):
        self.spot += self.fast * self.e["fps"] * self.shuttle.interval() / 1000
        f = max(0, min(self.player.total - 1, round(self.spot)))
        self.player.seek(f, True)
        self.tl.set_pos(self.player.pos, True)
        if f in (0, self.player.total - 1):
            self.shuttle_by(0)

    def play_around(self):
        if self.e:
            fps, at = self.e["fps"], self.player.pos
            self.stop()
            self.go(max(0, at - round(2 * fps)))
            self.around = (min(self.player.total - 1, at + round(2 * fps)), at)
            self.player.play()

    def use(self, tool: str):
        self.tools[tool].setChecked(True)
        self.tl.use(tool)

    def copy(self) -> bool:
        """Remember the selected clips and captions, with their places relative to the first."""
        got = [self.tl.get(i) for i in self.tl.sel] if self.e else []
        if got:
            loud = {c["link"]: c["gain"] for t, c in self.tl.items() if t[0] == "A" and c.get("link")}
            Editor.clips = [(t, dict(c, **({"audio": c.get("link") in loud, "gain": loud.get(c.get("link"), c["gain"])} if t[0] == "V" else {})))
                            for t, c in got]
        return bool(got)

    def paste(self):
        """At the playhead, on the same tracks. Works from one ad to another too."""
        if not self.e or not self.clips:
            return
        at = self.player.pos + (self.player.pos == self.player.total - 1)  # on the last frame means after it
        by, ops = at / self.e["fps"] - min(c["start"] for _, c in self.clips), []
        have = [t["id"] for t in self.e["tracks"]]
        for t, c in self.clips:
            k = {"start": c["start"] + by, "end": c["end"] + by}
            if t == "captions":
                ops.append(("capadd", "", {**k, "text": c["text"]}))
                continue
            if t not in have or self.tl.fixed(t):  # the voice track, a locked one, or one this ad does not have
                t = next((x for x in have if x[0] == t[0] and not self.tl.fixed(x)), t)
            ops.append(("add", "", {**k, "track": t, "speed": EC.speed(c), **{x: c[x] for x in ("src", "in", "gain", "audio", "label")}}))
        self.do(ops)

    def trim_to(self, side: str):
        """Cut away the start or the end of the clip under the playhead and close the gap."""
        if not self.e:
            return
        at = self.player.pos / self.e["fps"]
        under = [(t, c) for t, c in self.tl.items() if t != "captions" and not self.tl.fixed(t) and c["start"] < at < c["end"]]
        top = next((c for a, b, c in EC.segments(self.e) if a < self.player.pos < b), None)
        c = next((c for _, c in under if c["id"] in self.tl.sel), None) or next((c for _, c in under if top and c["id"] == top["id"]), None)
        if not c:
            return self.toast.emit("Move the playhead over a clip to trim it", None)
        self.do([("ripple", c["id"], {side: at})])
        if side == "start":
            self.go(round(c["start"] * self.e["fps"]))

    def split(self, all_tracks: bool = False):
        if not self.e:
            return
        at = self.player.pos / self.e["fps"]
        if all_tracks:
            return self.do([("split", i, {"at": at}) for i in self.tl.cuttable(at)])
        inside = [c["id"] for t, c in self.tl.items() if c["id"] in self.tl.sel and t != "captions" and c["start"] < at < c["end"]]
        if not inside:
            top = next((c for a, b, c in EC.segments(self.e) if a < self.player.pos < b), None)
            inside = [top["id"]] if top else []
        if not inside:
            return self.toast.emit("Move the playhead over a clip to split it", None)
        self.do([("split", i, {"at": at}) for i in inside])

    def unlink(self):
        """Set a video and its sound free of each other, or tie the two that are selected together again."""
        sel = self.tl.sel
        if len(sel) == 2 and not any(EC.partner(self.e, i) for i in sel):
            return self.do([("link", " ".join(sel), {})])
        self.do([("unlink", i, {}) for i in sel if EC.partner(self.e, i)])

    def delete(self, ripple: bool = False):
        ops = []
        for i in self.tl.sel:
            t, _ = self.tl.get(i)
            ops.append(("capdel", i, {}) if t == "captions" else ("del", i, {"ripple": ripple}))
        self.do(ops)

    # ---------- moving around ----------
    def go(self, f: int):
        if self.e:
            self.player.seek(f)
            self.tl.set_pos(self.player.pos, True)

    def nudge(self, d: int):
        self.stop()
        self.go(self.player.pos + d)

    def jump(self, d: int):
        if not self.e:
            return
        cuts = sorted({a for a, _, _ in EC.segments(self.e)} | {self.player.total - 1})
        p = self.player.pos
        self.go(max((c for c in cuts if c < p), default=0) if d < 0 else min((c for c in cuts if c > p), default=p))

    def _seek(self, f: int, live: bool):
        self.around = None
        if self.fast:
            self.shuttle_by(0)
        self.player.seek(self.player.pos if f < 0 else f, live)
        self.tl.set_pos(self.player.pos)

    def _frame(self, img, f):
        self.screen.show_frame(img, f)
        self.tl.set_pos(f, self.player.is_playing)
        fps = self.e["fps"] if self.e else 30
        self.t_now.setText(clock(f / fps, fps))
        if self.around and self.player.is_playing and f >= self.around[0]:
            back = self.around[1]
            self.stop()
            QTimer.singleShot(0, lambda: self.go(back))
        t = f / fps
        for i in range(self.caps.count()):
            c = self.caps.item(i).data(Qt.ItemDataRole.UserRole)
            if c["start"] <= t + 1e-4 < c["end"]:
                if self.caps.currentRow() != i:
                    self.caps.setCurrentRow(i)
                break

    # ---------- captions ----------
    def _fill_caps(self):
        if self.caps.count() != len(self.e["captions"]):
            self.caps.clear()
            self.caps.addItems([""] * len(self.e["captions"]))
        for i, c in enumerate(self.e["captions"]):
            it = self.caps.item(i)
            if it.data(Qt.ItemDataRole.UserRole) != c:
                it.setText(c["text"])
                it.setData(Qt.ItemDataRole.UserRole, c)
                it.setData(Qt.ItemDataRole.UserRole + 1, clock(c["start"]))

    def _cap_clicked(self, it):
        c = it.data(Qt.ItemDataRole.UserRole)
        self.go(round(c["start"] * self.e["fps"]))
        self.tl.pick([c["id"]])

    # ---------- right side ----------
    def _selected(self, ids: list):
        self.commit_text()
        self._inspect()
        self._state()

    def _inspect(self):
        """Details of whatever is selected; untouched while you are typing in it."""
        e, sel = self.e, self.tl.sel
        if not e:
            return
        tid, c = self.tl.get(sel[0]) if len(sel) == 1 else (None, None)
        shape = json.dumps([sel, c, tid, self.view_shape, None if c else [e["style"], [(t["id"], t["gain"]) for t in e["tracks"]]]], sort_keys=True)
        if shape == getattr(self, "_shape", None):
            return
        if any(n.hasFocus() and n.dirty() for n in self.box.findChildren(Note)) and getattr(self, "_sel", None) == sel:
            return
        self._shape, self._sel, self.screen.typing = shape, list(sel), None
        while self.form.count():
            w = self.form.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        add = self.form.addWidget
        if len(sel) > 1:
            add(label(f"{len(sel)} selected", "head"))
        elif not c:
            self._style_form(add)
        elif tid == "captions":
            self._cap_form(add, c)
        else:
            self._clip_form(add, tid, c)
        self.form.addStretch(1)

    def _style_form(self, add):
        st = self.e["style"]
        add(label("Caption style", "head"))
        show = QCheckBox("Show captions")
        show.setChecked(st["show"])
        show.clicked.connect(lambda on: self.do([("style", "", {"show": on})]))
        add(show)
        for name, key, lo, hi, step, k, unit in (("Size", "size", 30, 160, 1, 1, ""), ("Height", "y", 5, 95, 1, 100, "%"),
                                                 ("Outline", "outline", 0, 16, 0.5, 1, "")):
            s = Slide(name, lo, hi, st[key] * k, step, unit)

            def moving(v, key=key, k=k):  # shown at once, saved on release
                self.screen.e = dict(self.screen.e, style=dict(self.e["style"], **{key: v / k}))
                self.screen.update()
            s.moving.connect(moving)
            s.done.connect(lambda v, key=key, k=k: v / k != self.e["style"][key] and self.do([("style", "", {key: v / k})]))
            add(s)
        b = button(f"  Colour  {st['color']}", kind="line", click=self._color)
        pm = QPixmap(28, 28)
        pm.fill(QColor(st["color"]))
        b.setIcon(QIcon(pm))
        add(b)
        sounds = [t for t in self.e["tracks"] if t["kind"] == "audio" and not EC.is_vo(t) and t["clips"]]
        if sounds:
            self.form.addSpacing(10)
            add(label("Sound level", "head"))
            for t in sounds:
                s = Slide(t["id"], -40, 6, t["gain"], 1, " dB")
                s.done.connect(lambda v, t=t: v != t["gain"] and self.do([("track", t["id"], {"gain": v})]))
                add(s)

    def _color(self):
        c = QColorDialog.getColor(QColor(self.e["style"]["color"]), self, "Caption colour")
        if c.isValid():
            self.do([("style", "", {"color": c.name().upper()})])

    def _cap_form(self, add, c):
        add(label("Caption", "head"))
        n = Note(c["text"], "Caption text")

        def typing():
            self.screen.typing = (c["id"], n.toPlainText())
            self.screen.update()
        n.textChanged.connect(typing)
        n.save.connect(lambda s: self.do([("cap", c["id"], {"text": s})] if s.strip() else [("capdel", c["id"], {})]))
        add(n)
        self._times(add, c, lambda k, v: self.do([("cap", c["id"], {k: v})]))

    def _number(self, add, name, value, save, near, **k):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        n = label(name, "muted")
        n.setFixedWidth(64)
        s = QDoubleSpinBox(**k)
        s.setValue(value)
        s.setAccessibleName(name)
        s.wheelEvent = lambda ev: ev.ignore()
        s.editingFinished.connect(lambda: abs(s.value() - value) > near and save(s.value()))
        h.addWidget(n)
        h.addWidget(s, 1)
        add(w)

    def _times(self, add, c, save):
        for name, key in (("Starts", "start"), ("Ends", "end")):
            self._number(add, name, c[key], lambda v, key=key: save(key, v), 0.006,
                         decimals=2, maximum=36000, singleStep=1 / self.e["fps"], suffix=" s")

    def _speed(self, add, c):
        self._number(add, "Speed", 100 * EC.speed(c), lambda v: self.do([("stretch", c["id"], {"speed": v / 100})]), 0.06,
                     decimals=1, minimum=10, maximum=1000, singleStep=5, suffix=" %")

    def _clip_form(self, add, tid, c):
        fixed, sound, voice = self.tl.fixed(tid), tid[0] == "A", EC.is_vo(EC.track(self.e, tid))
        add(label("Voiceover" if voice else "Sound" if sound else "Clip", "head"))
        nice = self.tl.names.get((c.get("src") or "").lower())
        if nice:
            own = label(nice)
            own.setToolTip(c["src"])
            add(own)
        file = Path(c.get("src") or c.get("label") or "").name or "No file"
        name = label("\u200b".join(file), "muted", True)  # long file names may wrap anywhere
        name.setToolTip(c.get("src") or "")
        if not nice:
            add(name)
        gone = c.get("src") and not Path(c["src"]).is_file()
        if gone:
            add(label("This file is missing", "muted"))
        add(label(f"{c['end'] - c['start']:.2f} s, from {clock(c['in'], self.e['fps'])} of the file" if c.get("mdur")
                  else f"{c['end'] - c['start']:.2f} s, still picture", "faint"))
        if fixed:
            return add(label("The voiceover stays as recorded." if voice else "This track is locked.", "faint", True))
        self._times(add, c, lambda k, v: self.do([("trim" if k == "end" else "move", c["id"], {k: v})]))
        if c.get("mdur"):
            self._speed(add, c)
        on = QCheckBox("Use this clip")
        on.setChecked(c["enabled"])
        on.clicked.connect(lambda v: self.do([("set", c["id"], {"enabled": v})]))
        add(on)
        if not sound and c.get("mdur"):
            own = QCheckBox("Play its own sound")
            own.setChecked(bool(c.get("link") or c["audio"]))
            own.setEnabled(own.isChecked() or Path(c["src"]).is_file() and EC.has_sound(c["src"]))
            own.setToolTip("" if own.isEnabled() else "There is no sound in this file")
            own.clicked.connect(lambda v: self.do([("set", c["id"], {"audio": v})]))
            add(own)
        if not sound:
            self._place_form(add, c)
        loud = c if sound or c["audio"] else self.tl.get(EC.partner(self.e, c["id"]))[1]
        if loud:
            s = Slide("Volume", -40, 12, loud["gain"], 1, " dB")
            s.done.connect(lambda v: v != loud["gain"] and self.do([("set", c["id"], {"gain": v})]))
            add(s)
        add(button("Replace file", "refresh", "Keep the timing, change the footage", "line", lambda: self._swap(c)))
        self.form.addSpacing(6)
        add(label("Note for Claude", "head"))
        n = Note(c.get("note", ""), "What should change here?")
        n.save.connect(lambda s: self.do([("set", c["id"], {"note": s})]))
        add(n)

    def _place_form(self, add, c):
        """Which part of the picture stays, for the shape on screen. Only the way the picture can really move."""
        now, size = self.screen.e, picture_size(c.get("src") or "")
        if not size:
            return
        shape, at = EC.shape_of(now), EC.place(now, c)
        spare = size[0] / size[1] - now["width"] / now["height"]
        if abs(spare) < .01:
            return
        i, name, tip = (0, "Left/right", "0 keeps the left side, 100 the right side") if spare > 0 else (1, "Up/down", "0 keeps the top, 100 the bottom")
        head = label(f"Picture in {shape}", "muted")
        add(head)
        s = Slide(name, 0, 100, at[i] * 100, 1, "%")
        s.setToolTip(tip)
        s.done.connect(lambda v: v != round(at[i] * 100) and self.do([("place", c["id"], {"shape": shape, "xy"[i]: v / 100})]))
        add(s)

    def _swap(self, c):
        f, _ = QFileDialog.getOpenFileName(self, "Replace with", str(Path(c.get("src") or self.cut.proj).parent), FILES)
        if f:
            self.do([("swap", c["id"], {"src": f})])

    def _menu(self, at, cid, t):
        m = QMenu(self)
        e, fps = self.e, self.e["fps"]
        p = self.tl.mapFromGlobal(at)
        mk = self.tl.marker(p.x()) if p.y() < RULER and p.x() > HEAD else None
        if mk:
            m.addAction("Name the marker…", lambda: self.name_mark(mk))
            m.addAction("Delete marker", lambda: self.do([("unmark", mk["id"], {})]))
            m.addAction("Delete every marker", lambda: self.do([("unmark", "all", {})]))
        elif cid:
            tid, c = self.tl.get(cid)
            if tid == "captions":
                m.addAction("Copy", self.copy)
                m.addAction("Delete caption", self.delete)
            else:
                ok = not self.tl.fixed(tid)
                for name, fn in (("Split at playhead", self.split), ("Copy", self.copy), ("Turn off" if c["enabled"] else "Turn on",
                                  lambda: self.do([("set", cid, {"enabled": not c["enabled"]})])),
                                 ("Replace file…", lambda: self._swap(c)),
                                 *([("Unlink sound" if tid[0] == "V" else "Unlink from the video", self.unlink)] if EC.partner(e, cid) else []), (None, None), ("Delete", self.delete),
                                 ("Delete and close the gap", lambda: self.delete(True))):
                    if name:
                        m.addAction(name, fn).setEnabled(ok)
                    else:
                        m.addSeparator()
                if c.get("src"):
                    m.addSeparator()
                    m.addAction("Find in Project", self.find_file)
                    m.addAction("Show the file", lambda: reveal(Path(c["src"])))
        else:
            s = EC.snap(e, t)
            nxt = min((c["start"] for c in e["captions"] if c["end"] > s), default=s + 1.5)
            m.addAction("Add caption here", lambda: self.do([("capadd", "", {"start": s, "end": min(s + 1.5, nxt), "text": "New caption"})]))\
                .setEnabled(nxt - s > 2 / fps)
            m.addAction("Paste at the playhead", self.paste).setEnabled(bool(self.clips))
            m.addAction("Split every track at the playhead", lambda: self.split(True))
            m.addSeparator()
            for kind, name in (("V", "Add video track"), ("A", "Add sound track")):
                n = 1 + max(int(x["id"][1:]) for x in e["tracks"] if x["id"][0] == kind)
                m.addAction(name, lambda i=f"{kind}{n}": self.do([("addtrack", i, {})]))
        m.exec(at)

    # ---------- export ----------
    @property
    def exporting(self) -> bool:
        return self.out.running

    def export(self, ref: str = ""):
        """Open the export window, for this sequence or another one of the ad."""
        if not self.pr or not self.cut:
            return
        self.commit_text()
        try:
            q = self.pr.seq(ref or self.cut.seq)
        except EC.EditError as x:
            return self.toast.emit(str(x), None)
        self.out.ask(self.pr, q["id"])

    def check(self):
        """Look for mistakes in this sequence; the window lists them."""
        if not self.pr or not self.cut:
            return
        self.commit_text()
        self.checker.ask(self.pr, self.cut, self.pr.seq(self.cut.seq)["label"])

    def _to_finding(self, cut, at: float, id_: str):
        if not self.cut or not self.pr or cut.proj != self.cut.proj:
            return self.toast.emit("Open that ad first", None)
        if cut.path != self.cut.path:
            self.found = (cut.path, at, id_)  # it goes there once the sequence is open
            return self.show_seq(cut.seq)
        self.stop()
        self.tl.pick([id_] if id_ and self.tl.get(id_)[1] else [])
        self.go(round(at * self.e["fps"]))

    def _exporting(self, percent: int):
        self.b_export.setText(" Export" if percent < 0 else f" Exporting {percent}%")

    def _export_done(self, r):
        if isinstance(r, Exception):
            return self.toast.emit(f"Export stopped: {r}", None)
        n = len(r["files"])
        text = f"Exported in {r['took']:.0f} s" if n == 1 else f"Exported {n} files in {r['took']:.0f} s"
        self.toast.emit(text + (f", {len(r['failed'])} did not work" if r["failed"] else ""), r["file"])


def reveal(f: Path):
    if f.is_dir():
        os.startfile(f)
    else:
        subprocess.Popen(f'explorer /select,"{f}"')
