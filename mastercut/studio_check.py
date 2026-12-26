"""The "Check my ad" window: the list that ad_check.py finds, one click away from each spot on the timeline."""
from __future__ import annotations

import threading

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QDialog, QHBoxLayout, QListWidget, QListWidgetItem, QStyle, QStyledItemDelegate, QVBoxLayout

import ad_check
from studio_look import C, button, font, label
from studio_timeline import clock

RED, AMBER = "#f0616d", "#e6b450"
WRAP = Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap


class Row(QStyledItemDelegate):
    LEFT, PAD = 76, 9

    def sizeHint(self, o, ix):
        o.font = font(9.5)
        w = self.parent().viewport().width() - self.LEFT - 16
        fm = self.parent().fontMetrics() if o.widget is None else o.widget.fontMetrics()
        return QSize(100, fm.boundingRect(QRect(0, 0, max(80, w), 2000), WRAP, ix.data()).height() + 2 * self.PAD)

    def paint(self, p, o, ix):
        f, at = ix.data(Qt.ItemDataRole.UserRole), ix.data(Qt.ItemDataRole.UserRole + 1)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if o.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver):
            p.setBrush(QColor(C.hover))
            p.drawRoundedRect(o.rect.adjusted(0, 1, -4, -1), 7, 7)
        r = o.rect.adjusted(0, self.PAD, -16, 0)
        p.setBrush(QColor(RED if f["level"] == "bad" else AMBER))
        p.drawEllipse(r.left() + 12, r.top() + 5, 8, 8)
        p.setFont(o.widget.font())
        p.setPen(QColor(C.muted))
        p.drawText(r.adjusted(30, 0, 0, 0), Qt.AlignmentFlag.AlignTop, at)
        p.setPen(QColor(C.text))
        p.drawText(r.adjusted(self.LEFT, 0, 0, 0), WRAP, ix.data())
        p.restore()


class Check(QDialog):
    picked = Signal(object, float, str)  # the sequence's file, seconds, clip or caption id
    _said = Signal(int, str)
    _over = Signal(int, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Check my ad")
        self.resize(560, 520)
        self.gen, self.running, self.pr, self.cut, self.rev = 0, False, None, None, None
        self.what, self.sum = label("", "head"), label("", "muted", True)
        self.list = QListWidget()
        self.list.setMouseTracking(True)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list.setAccessibleName("What the check found")
        self.list.setItemDelegate(Row(self.list))
        self.list.itemClicked.connect(self._go)
        self.list.itemActivated.connect(self._go)
        self.notes = label("", "faint", True)
        self.b_again = button("Check again", "refresh", kind="line", click=self.start)
        low = QHBoxLayout()
        low.addWidget(self.b_again)
        low.addStretch(1)
        low.addWidget(button("Close", kind="line", click=self.close))
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 18)
        v.setSpacing(10)
        for w in (self.what, self.sum):
            v.addWidget(w)
        v.addWidget(self.list, 1)
        v.addWidget(self.notes)
        v.addLayout(low)
        self._said.connect(lambda gen, text: gen == self.gen and self.sum.setText(f"{text}…"))
        self._over.connect(self._finished)

    def ask(self, pr, cut, title: str):
        """Open the window and check this sequence."""
        if not (self.running and self.cut and self.cut.path == cut.path):
            self.pr, self.cut = pr, cut
            self.what.setText(f"Check {title}")
            self.start()
        self.show()
        self.raise_()
        self.activateWindow()

    def start(self):
        self.gen += 1
        gen, pr, cut = self.gen, self.pr, self.cut
        self.running, self.rev = True, None
        self.list.clear()
        self.notes.setText("")
        self.sum.setText("Starting…")
        self.b_again.setEnabled(False)

        def go():
            try:
                r = ad_check.check(pr, cut, lambda text: self._said.emit(gen, text))
            except Exception as x:
                r = x
            self._over.emit(gen, r)
        threading.Thread(target=go, daemon=True).start()

    def _finished(self, gen: int, r):
        if gen != self.gen:
            return
        self.running = False
        self.b_again.setEnabled(True)
        if isinstance(r, Exception):
            return self.sum.setText(f"The check stopped: {r}")
        self.rev = r["rev"]
        bad = sum(f["level"] == "bad" for f in r["findings"])
        look = len(r["findings"]) - bad
        parts = [f"{n} {one if n == 1 else many}" for n, one, many in ((bad, "problem", "problems"), (look, "thing to look at", "things to look at")) if n]
        self.sum.setText(f"{' and '.join(parts)}. Click one to go there." if parts else "Everything looks good.")
        for f in r["findings"]:
            it = QListWidgetItem(f["text"])
            it.setData(Qt.ItemDataRole.UserRole, f)
            it.setData(Qt.ItemDataRole.UserRole + 1, clock(f["at"], 30))
            self.list.addItem(it)
        self.notes.setText("\n".join(r["notes"]))

    def edited(self, cut, e: dict):
        """The timeline moved on: say so, the times in the list may be off."""
        if self.rev is not None and self.cut.path == cut.path and e["rev"] != self.rev:
            self.rev = None
            self.sum.setText("The edit has changed since this check.")

    def _go(self, it):
        f = it.data(Qt.ItemDataRole.UserRole)
        self.picked.emit(self.cut, f["at"], f["id"])
