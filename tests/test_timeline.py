"""Every timeline tool, used with a real mouse press, drag and release on the painted widget."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mastercut"))
from PySide6.QtCore import QObject, QPointF, Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

import edit_core as EC
import studio_timeline as ST
from test_edit_core import do, project

app = QApplication.instance() or QApplication([])
Key, L = Qt.KeyboardModifier, Qt.MouseButton.LeftButton


class Media(QObject):
    ready = Signal()

    def thumb(self, *_):
        return None

    wave = thumb


class Tools(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.cut = project(d.name)
        add = lambda i, s, tid="V1", n=1: f"add src='{Path(d.name) / 'red.mp4'}' track={tid} start={s} in=1 dur={n} id={i}"
        do(self.cut, "; ".join([add("a", 0, n=2), add("b", 2), add("c", 3, n=2), add("top", 2, "V2"), "capadd start=0 end=1 text=hi"]))
        self.tl = ST.Timeline(Media())
        self.tl.resize(1000, 400)
        self.tl.set_cut(self.cut.load(), True)
        self.tl.pps, self.tl.pos = 100.0, 270  # playhead at 9 s, out of the way
        self.said = []
        self.tl.ops.connect(self._ops)

    def _ops(self, ops):
        self.said = ops
        self.tl.set_cut(self.cut.apply(ops))

    def mouse(self, kind, t, row, mods=Key.NoModifier):
        y = next(y + h / 2 for tid, y, h, _ in self.tl.rows() if tid == row)
        p = QPointF(self.x(t), y)
        up = kind == QMouseEvent.Type.MouseButtonRelease
        ev = QMouseEvent(kind, p, p, Qt.MouseButton.NoButton if kind == QMouseEvent.Type.MouseMove else L, Qt.MouseButton.NoButton if up else L, mods)
        {QMouseEvent.Type.MouseMove: self.tl.mouseMoveEvent, QMouseEvent.Type.MouseButtonPress: self.tl.mousePressEvent,
         QMouseEvent.Type.MouseButtonRelease: self.tl.mouseReleaseEvent}[kind](ev)
        self.tl.grab()  # paint it, as the screen would

    def drag(self, a, b, row="V1", to=None, tool="select", mods=Key.NoModifier):
        self.tl.use(tool)
        self.said = []
        x0, pps = self.tl.x0, self.tl.pps
        self.x = lambda t: ST.HEAD + (t - x0) * pps  # screen places, even if the view moves
        T = QMouseEvent.Type
        self.mouse(T.MouseButtonPress, a, row, mods)
        if a != b or to:
            self.mouse(T.MouseMove, (a + b) / 2, to or row, mods)
            self.mouse(T.MouseMove, b, to or row, mods)
        self.mouse(T.MouseButtonRelease, b, to or row, mods)
        return {c["id"]: (tid, c["start"], c["end"], c.get("in"), EC.speed(c)) for tid, c in self.tl.items()}

    def is_(self, got, **want):
        for i, w in want.items():
            w = (w[0], *w[1:4], w[4] if len(w) > 4 else 1.0)
            self.assertEqual([round(x, 2) if isinstance(x, float) else x for x in got[i]], [*w], i)

    def test_select(self):
        self.is_(self.drag(4.98, 4.48), c=("V1", 3, 4.5, 1))                                  # trim the end
        self.is_(self.drag(4, 6, to="V2"), c=("V2", 5, 6.5, 1))                              # move to another track
        self.is_(self.drag(1, 6, mods=Key.AltModifier), a=("V1", 0, 2, 1), n1=("V1", 5, 7, 1))  # copy
        self.tl.magnet = False
        self.is_(self.drag(2.5, 2.44), b=("V1", 1.93, 2.93, 1))
        self.tl.magnet = True
        self.is_(self.drag(2.5, 2.56), b=("V1", 2, 3, 1))                                    # snaps to the cut above it

    def test_several(self):
        self.drag(6.5, 2.2, to="V2")                                                         # a box over empty space
        self.assertEqual(sorted(self.tl.sel), ["b", "c", "top"])
        self.assertEqual(self.said, [])
        self.is_(self.drag(4, 5), b=("V1", 3, 4, 1), c=("V1", 4, 6, 1), top=("V2", 3, 4, 1), a=("V1", 0, 2, 1))
        self.assertEqual(len(self.said), 1)                                                  # one step for undo
        self.is_(self.drag(3.5, 5.5, tool="forward"), b=("V1", 5, 6, 1), c=("V1", 6, 8, 1), top=("V2", 5, 6, 1), a=("V1", 0, 2, 1))
        self.is_(self.drag(5.5, 6.5, tool="forward", mods=Key.ShiftModifier), b=("V1", 6, 7, 1), top=("V2", 5, 6, 1))
        self.drag(5.5, 5.5)
        self.assertEqual(self.tl.sel, [])

    def test_trimming_tools(self):
        self.is_(self.drag(1.98, 1.48, tool="ripple"), a=("V1", 0, 1.5, 1), b=("V1", 1.5, 2.5, 1), c=("V1", 2.5, 4.5, 1))
        self.is_(self.drag(0.02, 0.52, tool="ripple"), a=("V1", 0, 1, 1.5), b=("V1", 1, 2, 1))
        self.is_(self.drag(1.02, 0.72, tool="roll"), a=("V1", 0, 0.7, 1.5), b=("V1", 0.7, 2, 0.7))
        self.is_(self.drag(1.5, 1.8, tool="slide"), a=("V1", 0, 1, 1.5), b=("V1", 1, 2.3, 0.7), c=("V1", 2.3, 4, 1.3))
        self.is_(self.drag(1.5, 1.8, tool="slip"), b=("V1", 1, 2.3, 0.4))
        self.is_(self.drag(1.5, 9, tool="slip"), b=("V1", 1, 2.3, 0))                        # stops where the file begins

    def test_stretch_and_razor(self):
        self.is_(self.drag(4.98, 3.98, tool="stretch"), c=("V1", 3, 4, 1, 2.0))
        self.is_(self.drag(3.02, 2.52, tool="stretch"), c=("V1", 2.5, 4, 1, 1.33), b=("V1", 2, 2.5, 1))
        self.is_(self.drag(1, 1, tool="razor"), a=("V1", 0, 1, 1), n1=("V1", 1, 2, 2))
        self.is_(self.drag(2.3, 2.3, tool="razor", mods=Key.ShiftModifier), b=("V1", 2, 2.3, 1), top=("V2", 2, 2.3, 1))
        self.assertEqual(len(self.said), 2)

    def test_locked_and_captions(self):
        do(self.cut, "track V1 locked=1")
        self.tl.set_cut(self.cut.load())
        for tool in ("select", "ripple", "roll", "stretch", "slip", "slide"):
            self.drag(1.95, 1.2, tool=tool)
            self.assertEqual(self.said, [], tool)
        self.is_(self.drag(0.5, 2.5, row="captions", tool="slide"), t1=("captions", 2, 3, None))

    def test_look_around(self):
        self.drag(3, 2, tool="hand")
        self.assertAlmostEqual(self.tl.x0, 1, 2)
        self.drag(3, 3, tool="zoom")
        self.assertAlmostEqual(self.tl.pps, 160)
        self.drag(3, 3, tool="zoom", mods=Key.AltModifier)
        self.assertAlmostEqual(self.tl.pps, 100)


if __name__ == "__main__":
    r = unittest.main(exit=False).result
    sys.stdout.flush()
    os._exit(not r.wasSuccessful())
