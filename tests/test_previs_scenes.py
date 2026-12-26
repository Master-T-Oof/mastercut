"""MasterCut's 3D scenes: made, changed, stopped and placed, with a fake maker in the real one's place (free, local)."""
import json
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
import previs_scenes as PS

MAKER = '''
import json, subprocess, sys, time
from pathlib import Path
a = sys.argv[1:]
opt = {x.split("=", 1)[0][2:]: x.split("=", 1)[1] for x in a[1:] if x.startswith("--") and "=" in x}
rest = [x for x in a[1:] if not x.startswith("--")]
d = Path(rest[0]) / "05-storyboard" / "previs_cpp" / opt["name"]
said = " ".join(x for x in a[1:] if "=" not in x or x.startswith("--notes=")) + opt.get("notes", "")
(d / "said.txt").open("a").write(a[0] + " " + " ".join(a[1:]) + "\\n")
if a[0] == "plan":
    (d / "scene.cpp").write_text("one")
    (d / "shots.json").write_text(json.dumps([{"id": "1", "start": 0, "end": 1, "action": "walks in"}]))
if a[0] == "change":
    (d / "scene.cpp").write_text("two")
if "SLOW" in said:
    time.sleep(60)
if "BREAK" in said:
    print("the scene does not compile")
    sys.exit("the scene does not compile")
if a[0] == "render":
    color = "red" if (d / "scene.cpp").read_text() == "one" else "blue"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=54x96:r=24:d=1", str(d / "previs.mp4")], check=True)
'''


def ad(d) -> Path:
    d = Path(d)
    (d / "05-storyboard").mkdir()
    shots = [{"id": str(i), "dur": 1.5, "action": f"action {i}"} for i in (1, 2, 3)]
    (d / "05-storyboard" / "storyboard.json").write_text(json.dumps({"shots": shots}))
    (d / "maker.py").write_text(MAKER)
    os.environ["MASTERCUT_3D_MAKER"] = str(d / "maker.py")
    return d


def wait(ok, what, app=None, secs=15):
    t = time.time()
    while not ok():
        app.processEvents() if app else None
        time.sleep(.02)
        if time.time() - t > secs:
            raise AssertionError("never happened: " + what)


class Scenes(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.p = ad(t.name)

    def job(self, n):
        return PS.job_state(PS.folder(self.p) / n)

    def ends(self, n):
        wait(lambda: self.job(n).get("state") != "running", n + " ends")
        return self.job(n)

    def test_make_change_use_place(self):
        n = PS.make(self.p, ["2"], "she waves", "", [])
        self.assertEqual(n, "2")
        self.assertEqual(self.ends(n)["state"], "done", self.job(n))
        s = PS.scenes(self.p)[0]
        self.assertEqual((s["name"], s["shots"]), ("2", ["2"]))
        self.assertTrue(s["video"])
        self.assertEqual(PS.by_shot(self.p)["2"]["name"], "2")
        self.assertEqual(PS.make(self.p, ["2"], "", "", []), "2-take2")  # never over the first one
        self.ends("2-take2")
        d = PS.folder(self.p) / n
        EC.mark_shot(self.p, EC.PREVIS + n, status="redo", note="slower")
        PS.change(self.p, n, "slower")
        self.assertEqual(self.ends(n)["state"], "done", self.job(n))
        self.assertEqual((d / "scene.cpp").read_text(), "two")
        self.assertFalse(EC.shot_marks(self.p).get(EC.PREVIS + n, {}).get("note"))
        self.assertEqual([v.name for v in PS.versions(d)], ["v1"])
        PS.use(self.p, n, "v1")
        self.assertEqual((d / "scene.cpp").read_text(), "one")
        self.assertEqual(len(PS.versions(d)), 2)
        cid, was = PS.place(self.p, n, "you")
        self.assertFalse(was)
        t, c = EC.find(EC.Cut(self.p).load(), cid)
        self.assertEqual((c["start"], c["end"], t["kind"]), (1.5, 2.5, "video"))
        self.assertEqual(PS.place(self.p, n, "you"), (cid, True))

    def test_failed_change_keeps_the_old_one(self):
        n = PS.make(self.p, ["1"], "", "", [])
        self.ends(n)
        d = PS.folder(self.p) / n
        EC.mark_shot(self.p, EC.PREVIS + n, note="BREAK it")
        PS.change(self.p, n, "BREAK it")
        self.assertEqual(self.ends(n)["state"], "failed")
        self.assertEqual((d / "scene.cpp").read_text(), "one")
        self.assertTrue((d / "previs.mp4").exists())
        self.assertEqual(EC.shot_marks(self.p)[EC.PREVIS + n]["note"], "BREAK it")

    def test_stop(self):
        n = PS.make(self.p, ["3"], "SLOW", "", [])
        with self.assertRaises(PS.ScenesError):
            PS.change(self.p, n, "again")
        for _ in range(100):  # a busy computer can take a while to start it
            if self.job(n).get("pid") and PS.locked(PS.folder(self.p) / n):
                break
            time.sleep(0.1)
        PS.stop(self.p, n)
        self.assertNotEqual(self.job(n).get("state"), "running")

    def test_words(self):
        n = PS.make(self.p, ["1"], '--yes "quotes" & more', "", [])
        self.assertEqual(self.ends(n)["state"], "done")
        self.assertIn('--yes "quotes" & more', (PS.folder(self.p) / n / "said.txt").read_text())
        with self.assertRaises(PS.ScenesError):
            PS.make(self.p, ["nope"], "", "", [])

    def test_page(self):
        self.program("page")

    def test_window(self):
        self.program("window")

    def program(self, what):
        r = subprocess.run([sys.executable, __file__, what], capture_output=True, text=True, timeout=60)
        self.assertIn("page ok", r.stdout, r.stderr[-2500:])


def page():
    """The Storyboard page: make a 3D scene, change it, look at each version, approve it, put it on the timeline."""
    from PySide6.QtWidgets import QApplication
    import studio_player as SP
    from studio_board import Board
    from studio_look import QSS
    p = ad(tempfile.mkdtemp())
    SP.THUMBS = p / "thumbs"
    app = QApplication([])
    app.setStyleSheet(QSS)
    w, said, put = Board(SP.Media()), [], []
    w.toast.connect(lambda t, _: said.append(t))
    w.placed.connect(lambda _, c: put.append(c))
    w.resize(1300, 800)
    w.show()
    w.show_ad(p)
    wait(lambda: list(w.rows) == ["Beat 1", "Beat 2", "Beat 3"], "the beats are listed", app)
    w.pick_beat("Beat 2")
    wait(lambda: w.sel == "shot/2", "a beat with nothing made shows its shot", app)
    w.new()
    for n, b in w.make.chips.all.items():
        if b.isChecked() != (n == "2"):
            b.click()
    w.make.text.setPlainText("she waves")
    w.make.b_make.click()
    red = lambda: not w.screen.img.isNull() and w.screen.img.pixelColor(20, 20).red() > 150
    wait(lambda: w.sel == "3d/2#1" and w.playing_file, "V1 shows by itself when it is done", app)
    wait(red, "it is red", app)
    wait(lambda: w.player.is_playing and w.player.pos > 3, "it runs", app)
    wait(lambda: w.player.pos <= 2, "it loops", app)
    w._place()
    wait(lambda: put, "it is on the timeline", app)
    from studio_editor import Note
    n = w.side.findChild(Note)
    n.setPlainText("bluer")
    w._change("2", w.item()["ver"], n)
    wait(lambda: w.sel == "3d/2#2", "V2 shows by itself when it is done", app)
    wait(lambda: w.screen.img.pixelColor(20, 20).blue() > 150, "the new video shows, not the old one", app)
    w.pick("3d/2#1")
    wait(red, "V1 plays", app)
    from PySide6.QtWidgets import QPushButton
    ok = next(b for b in w.side.findChildren(QPushButton) if b.text().strip() == "Approve")
    ok.click()
    wait(lambda: w.item("3d/2#1")["status"] == "ok", "V1 is locked", app)
    assert w.item("3d/2#2")["status"] != "ok"
    w.leave()
    assert not w.player.is_playing
    print("page ok", flush=True)
    os._exit(0)


def window():
    """The whole program: the Storyboard page opens on the scene that is there, and placing it lands on that clip in Edit."""
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    import studio_app as SA
    import studio_player as SP
    p = ad(tempfile.mkdtemp())
    SP.THUMBS = p / "thumbs"
    n = PS.make(p, ["2"], "", "", [])
    wait(lambda: PS.job_state(PS.folder(p) / n).get("state") == "done", "it is made")
    SA.TK.proj_of = lambda t: p
    app = QApplication([])
    app.setStyleSheet(SA.QSS)
    w = SA.Window(QSettings(str(p / "s.ini"), QSettings.Format.IniFormat))
    said = []
    for x in (w.board, w.editor):
        x.toast.connect(lambda t, _: said.append(t))
    w.show()
    w.open({"name": "Test", "tag": "test", "slug": "test"})
    assert w.pages.currentWidget() is w.board
    wait(lambda: w.board.rows, "the board is read", app)
    w.board.pick_beat("Beat 2")
    wait(lambda: w.board.sel == "3d/2#1" and w.board.playing_file, "it plays", app)
    for _ in range(2):  # the second time it is there already
        w.go(1)
        w.board._place()
        wait(lambda: w.pages.currentWidget() is w.editor and w.editor.tl.sel and not w.editor.want, "Edit shows the placed clip", app)
        assert not w.board.player.is_playing
        assert w.editor.player.pos == round(1.5 * w.editor.e["fps"]), w.editor.player.pos
        w.editor.tl.pick([])
    assert not any("Claude" in t for t in said), said
    w.close()
    print("page ok", flush=True)
    os._exit(0)


if __name__ == "__main__":
    {"page": page, "window": window}.get(sys.argv[-1], unittest.main)()
