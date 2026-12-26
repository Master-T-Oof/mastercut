"""MasterCut follows edits made by another program, runs once, and its keys, sequences and export work."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mastercut"))
import edit_core as EC
from test_edit_core import project


ONCE = """
import sys, time
from PySide6.QtCore import QCoreApplication, QTimer
from studio_app import Once
app = QCoreApplication([])
o = Once(sys.argv[1])
first = o.first(sys.argv[2])
print("first" if first else "told", flush=True)
if first:
    o.asked.connect(lambda ref: print("asked", ref, flush=True))
    QTimer.singleShot(40000, app.quit)
    app.exec()
"""


class RunsOnce(unittest.TestCase):
    def test_second_start_goes_to_the_first(self):
        key = f"MasterCut.test.{os.getpid()}"

        def start(ref):
            return subprocess.Popen([sys.executable, "-c", ONCE, key, ref], stdout=subprocess.PIPE, text=True,
                                    cwd=Path(__file__).resolve().parents[1] / "mastercut")
        both = [start("a"), start("b")]  # a double double-click: exactly one may win
        try:
            said = [p.stdout.readline().strip() for p in both]
            self.assertEqual(sorted(said), ["first", "told"])
            one = both[said.index("first")]
            self.assertEqual(one.stdout.readline().strip(), "asked " + "ab"[said.index("told")])
            one.kill()  # a crash must not lock the next start out
            one.wait()
            again = start("c")
            both.append(again)
            self.assertEqual(again.stdout.readline().strip(), "first")
        finally:
            for p in both:
                p.kill()
                p.wait()
                p.stdout.close()


class Live(unittest.TestCase):
    def test_edit_from_outside_shows(self):
        """Run in a program of its own: Qt windows and their threads end with it."""
        r = subprocess.run([sys.executable, __file__, "window"], capture_output=True, text=True, timeout=90)
        self.assertIn("live ok", r.stdout, r.stderr[-2000:])

    def test_timeline_keys(self):
        r = subprocess.run([sys.executable, __file__, "keys"], capture_output=True, text=True, timeout=90)
        self.assertIn("keys ok", r.stdout, r.stdout[-500:] + r.stderr[-2000:])

    def test_sequences_panels_export(self):
        r = subprocess.run([sys.executable, __file__, "premiere"], capture_output=True, text=True, timeout=240)
        self.assertIn("premiere ok", r.stdout, r.stdout[-500:] + r.stderr[-2000:])


def keys():
    """Every timeline key does its job, and typing in a text box never sets one off."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import studio_player as SP
    from studio_editor import TOOLS, Editor
    from studio_look import QSS
    d = Path(tempfile.mkdtemp())
    SP.THUMBS = d / "thumbs"
    cut = project(d)
    add = lambda f, i, t, a, b: ("add", "", {"src": str(d / f), "track": t, "start": a, "dur": b - a, "id": i})
    cut.apply([add("red.mp4", "a", "V1", 0, 3), add("blue one.mp4", "b", "V1", 3, 5), add("red.mp4", "c", "V1", 5, 7),
               add("tone.wav", "s", "A2", 0, 3), ("capadd", "", {"start": 0, "end": 2, "text": "hello there"})])
    app = QApplication([])
    app.setStyleSheet(QSS)
    ed = Editor()
    ed.toast.connect(lambda m, *_: print("toast:", m))
    ed.resize(1200, 800)
    ed.show()
    ed.activateWindow()
    ed.open(d)

    def run(sec):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(.005)
    t0 = time.time()
    while not ed.e and time.time() - t0 < 20:
        run(.05)
    K, C, Sh, No = Qt.Key, Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.NoModifier

    def key(k, m=No):
        QTest.keyClick(ed.focusWidget() or ed, k, m)
        run(.12)

    def is_(want, what):
        got = {c["id"]: (t, round(c["start"], 2), round(c["end"], 2)) for t, c in ed.tl.items()}
        for i, w in want.items():
            if got.get(i) != w:
                raise SystemExit(f"{what}: {i} is {got.get(i)}, not {w}")
        return got
    ed.tl.setFocus()
    for n, k, _ in TOOLS[1:] + TOOLS[:1]:
        key(getattr(K, "Key_" + k))
        assert ed.tl.tool == n and ed.tools[n].isChecked(), n
    key(K.Key_S)
    assert not ed.tl.magnet
    key(K.Key_S)
    assert ed.tl.magnet
    start = {"a": ("V1", 0, 3), "b": ("V1", 3, 5), "c": ("V1", 5, 7), "s": ("A2", 0, 3)}

    def undo(what):
        key(K.Key_Z, C)
        if len(is_(start, "undo " + what)) != 5:
            raise SystemExit("left over after " + what)
    ed.go(45)
    key(K.Key_K, C)
    is_({"a": ("V1", 0, 1.5), "s": ("A2", 0, 3)}, "Ctrl+K")
    undo("Ctrl+K")
    key(K.Key_K, C | Sh)
    is_({"a": ("V1", 0, 1.5), "s": ("A2", 0, 1.5)}, "Ctrl+Shift+K")
    undo("Ctrl+Shift+K")
    ed.go(105)
    key(K.Key_Q)
    is_({"b": ("V1", 3, 4.5), "c": ("V1", 4.5, 6.5)}, "Q")
    assert ed.player.pos == 90, "Q puts the playhead on the cut"
    undo("Q")
    ed.go(105)
    key(K.Key_W)
    is_({"b": ("V1", 3, 3.5), "c": ("V1", 3.5, 5.5)}, "W")
    undo("W")
    ed.tl.pick(["b", "s"])
    key(K.Key_C, C)
    ed.go(240)
    key(K.Key_V, C)
    got = sorted(v for k, v in is_(start, "paste").items() if k not in start and v[0] != "captions")
    assert got == [("A2", 7, 10), ("V1", 10, 12)], got
    undo("paste")
    key(K.Key_A, C)
    assert len(ed.tl.sel) == 5
    ed.tl.pick(["b"])
    key(K.Key_X, C)
    assert "b" not in {c["id"] for _, c in ed.tl.items()}
    undo("Ctrl+X")
    from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit
    ed.tl.pick(["t1"])
    run(.3)
    boxes = [w for kind in (QLineEdit, QPlainTextEdit, QTextEdit) for w in ed.findChildren(kind) if w.isVisible() and w.isEnabled()]
    assert boxes, "no text box to try"
    for w in boxes:
        w.setFocus()
        rev = cut.load()["rev"]
        for k in "SCRBQW":
            QTest.keyClick(w, getattr(K, "Key_" + k))
        run(.1)
        assert ed.tl.tool == "select" and ed.tl.magnet and cut.load()["rev"] == rev, "typing set off a tool"
    print("keys ok")
    sys.stdout.flush()
    os._exit(0)


def premiere():
    """Sequences, the Project panel's clips, in and out, markers, moving panels and a real export."""
    import subprocess
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QTabBar
    import studio_player as SP
    from studio_editor import Editor
    from studio_look import QSS
    d = Path(tempfile.mkdtemp())
    SP.THUMBS = d / "thumbs"
    cut = project(d)
    talk = d / "talk.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(d / "red.mp4"), "-i", str(d / "tone.wav"), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                    "-c:a", "aac", "-t", "2", str(talk)], check=True)
    app = QApplication([])
    app.setStyleSheet(QSS)
    ed, said = Editor(), []
    ed.toast.connect(lambda m, *_: said.append(m))
    ed.resize(1400, 850)
    ed.show()
    ed.activateWindow()
    ed.open(d)

    def until(ok, what, secs=20):
        t = time.time()
        while not ok():
            app.processEvents()
            time.sleep(.005)
            if time.time() - t > secs:
                raise SystemExit(f"never happened: {what} {said}")

    def run(sec):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(.005)
    K, C, Sh, No = Qt.Key, Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.NoModifier

    def key(k, m=No):
        QTest.keyClick(ed.focusWidget() or ed, k, m)
        run(.12)
    spots = lambda: sorted((t, round(c["start"], 2), round(c["end"], 2)) for t, c in ed.tl.items())
    until(lambda: ed.e, "the cut opens")
    every = [k.strip() for _, rows in ed.keys() for ks, _, _ in rows for k in ks.split("  ")]
    assert len(every) == len(set(every)), "one key does two things"

    ed.place([{"src": str(talk), "dur": 2}])
    until(lambda: len(spots()) == 2, "a clip comes in with its sound")
    assert spots() == [("A2", 0, 2), ("V1", 0, 2)], spots()
    ed.go(30)
    ed.place([{"src": str(d / "blue one.mp4"), "dur": 1}], True)
    until(lambda: ed.tl.items() and len(spots()) == 5, "an insert splits what is there")
    assert spots() == [("A2", 0, 1), ("A2", 2, 3), ("V1", 0, 1), ("V1", 1, 2), ("V1", 2, 3)], spots()

    ed.tl.setFocus()
    ed.go(30)
    key(K.Key_I)
    ed.go(59)
    key(K.Key_O)
    assert [round(x, 2) for x in ed.e["inout"]] == [1, 2], ed.e["inout"]
    key(K.Key_Apostrophe)
    assert spots() == [("A2", 0, 1), ("A2", 1, 2), ("V1", 0, 1), ("V1", 1, 2)], spots()
    key(K.Key_Z, C)
    if len(spots()) != 5:
        key(K.Key_Z, C)
    key(K.Key_I)
    ed.go(59)
    key(K.Key_O)
    ed.go(30)
    key(K.Key_I)
    key(K.Key_Semicolon)
    assert spots() == [("A2", 0, 1), ("A2", 2, 3), ("V1", 0, 1), ("V1", 2, 3)], spots()
    ed.go(15)
    key(K.Key_M)
    assert len(ed.e["markers"]) == 1, ed.e["markers"]
    key(K.Key_L)
    until(lambda: ed.player.pos > 20, "L plays")
    key(K.Key_K)
    at = ed.player.pos
    run(.3)
    assert ed.player.pos == at and not ed.player.is_playing, "K stops"

    q = ed.pr.new_seq("Hook 1")
    assert q["label"] == "Hook 1 V1", q
    ed.show_seq(q["id"])
    until(lambda: ed.cut and ed.cut.seq == q["id"] and ed.e and not spots(), "the new sequence opens empty")
    ed.place([{"src": str(d / "blue one.mp4"), "dur": 1}])
    until(lambda: len(spots()) >= 1, "a clip goes on it")
    ed.pr.lock_seq(q["id"])
    until(lambda: ed.e.get("locked"), "the lock shows")
    ed.tl.pick([c["id"] for _, c in ed.tl.items()])
    n = len(spots())
    ed.delete()
    run(.2)
    assert len(spots()) == n, "an approved sequence changed"
    v2 = ed.pr.dup_seq(q["id"])
    assert v2["label"] == "Hook 1 V2", v2
    ed.show_seq(v2["id"])
    until(lambda: ed.cut.seq == v2["id"] and ed.e and not ed.e.get("locked") and len(spots()) == n, "V2 opens unlocked with the same clips")
    ed.show_seq("main")
    until(lambda: ed.cut.seq == "main" and len(spots()) == 4, "back to Main")

    P = ed.panels
    first, keep = P.docks["project"], P.save()
    first.setFloating(True)
    first.move(QPoint(60, 60))
    run(.2)
    assert first.isFloating()
    P.load(keep)
    run(.2)
    assert not first.isFloating(), "a saved layout did not come back"
    P.set_active("timeline")
    big = P.docks["timeline"].width()
    P.maximise()
    run(.2)
    assert P.docks["timeline"].width() >= big and sum(d.isVisible() for d in P.docks.values()) == 1, "one big panel"
    P.maximise()
    run(.2)
    assert P.docks["project"].isVisible() or not P.docks["project"].isHidden()
    P.tabifyDockWidget(P.docks["program"], P.docks["project"])
    run(.2)
    P.reset()
    run(.2)
    bars = [b for b in P.findChildren(QTabBar) if b.isVisible() and b.parent() is P]
    assert len(bars) == 1, "old tab names stayed on screen"

    out, over = ed.out, []
    out.done.connect(over.append)
    out.ask(ed.pr, "main")
    for s, c in out.shapes.items():
        c.setChecked(s == "9:16")
    files = []
    for part, size in ((0, 0), (0, 1)):
        out.part.setCurrentIndex(part)
        out.size.setCurrentIndex(size)
        out.start()
        until(lambda: len(over) > len(files), "the export ends", 60)
        assert not isinstance(over[-1], Exception), over[-1]
        files.append(Path(over[-1]["file"]))
    assert len(set(files)) == 2 and all(f.is_file() for f in files), files
    info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration", "-of", "csv=p=0", str(files[0])],
                          capture_output=True, text=True, check=True).stdout
    assert "video" in info and "audio" in info and abs(float(info.split()[-1]) - 3) < .15, info
    out.everything()
    until(lambda: len(over) > 2, "everything is exported", 90)
    names = sorted(f.name for f in over[-1]["files"])
    assert not over[-1]["failed"] and len(names) == 6, over[-1]  # Main and Hook 1 V2 (not V1), three shapes each
    assert sum("Hook-1-V2" in n for n in names) == 3 and all(any(x in n for n in names) for x in ("9x16", "4x5", "1x1")), names
    out.close()

    import ad_check
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage
    look = lambda: ed.screen.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
    plain = look()
    for app_ in ad_check.PHONE:
        ed.see_phone(app_)
        run(.1)
        assert look() != plain, f"{app_} draws nothing"
    ed.see_shape("1:1")
    until(lambda: ed.b_shape.text() == "1:1" and ed.screen.e["width"] == ed.screen.e["height"], "the square view")
    assert (ed.e["width"], ed.e["height"]) == (216, 384), "looking at a shape changed the edit"
    ed.see_phone("TikTok")
    assert ed.b_shape.text() == "9:16", "the phone preview needs the tall shape"
    ed.see_phone("")

    ad_check.listen = lambda wav: []
    ed.check()
    until(lambda: not ed.checker.running, "the check ends", 40)
    rows = ed.checker.list
    assert rows.count() and "stopped" not in ed.checker.sum.text(), ed.checker.sum.text()
    last = rows.item(rows.count() - 1)
    ed.checker._go(last)
    run(.2)
    at = last.data(Qt.ItemDataRole.UserRole)["at"]
    assert abs(ed.screen.f - round(at * ed.e["fps"])) <= 1, (ed.screen.f, at)
    ed.show_seq(v2["id"])
    until(lambda: ed.cut.seq == v2["id"] and ed.poll.isActive(), "V2 opens")
    ed.go(0)
    ed.checker._go(last)  # from another sequence: opens the checked one, at the spot
    until(lambda: ed.cut.seq == "main" and ed.poll.isActive() and abs(ed.screen.f - round(at * ed.e["fps"])) <= 1, "the finding opens its own sequence")
    ed.cut.apply(EC.parse_ops("capadd start=0 end=1 text=hello"), by="claude")
    until(lambda: "changed" in ed.checker.sum.text(), "an edit makes the check old")
    assert not [m for m in said if "Cannot show" in m], said
    print("premiere ok", flush=True)
    os._exit(0)


def window():
    from PySide6.QtWidgets import QApplication
    import studio_player as SP
    from studio_editor import Editor
    from studio_look import QSS
    d = tempfile.mkdtemp()
    SP.THUMBS = Path(d) / "thumbs"
    cut = project(d)
    app = QApplication([])
    app.setStyleSheet(QSS)
    ed = Editor()
    ed.resize(1200, 800)
    ed.show()
    ed.open(Path(d))

    def until(ok, what):
        t = time.time()
        while not ok():
            app.processEvents()
            time.sleep(.005)
            if time.time() - t > 20:
                raise SystemExit("never happened: " + what)
    until(lambda: ed.e, "the cut opens")
    cut.apply(EC.parse_ops("capadd start=0 end=1 text=hello"), by="claude")
    until(lambda: [c["text"] for c in ed.e["captions"]] == ["hello"], "the edit shows")
    print("live ok", flush=True)
    os._exit(0)


if __name__ == "__main__":
    {"window": window, "keys": keys, "premiere": premiere}.get(sys.argv[-1], unittest.main)()
