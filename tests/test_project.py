"""The project around the cut: sequences, simple names and versions, approval, bins, and the Premiere-style edits."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mastercut"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import edit_core as EC
import studio_project as SP
from test_edit_core import clip, do, project


def touch(f: Path, at: int) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x")
    os.utime(f, (at, at))


class ProjectTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.c = project(self.d)
        shots = [{"n": "1A", "beat": "Hook 1"}, {"n": "1B", "beat": "Hook 1"}, {"n": "2A", "beat": "Body 1"}, {"n": "2B", "beat": "Body 1"}, {"n": "3A", "beat": "Body 2"}]
        (self.d / "05-storyboard").mkdir()
        (self.d / "05-storyboard/storyboard.json").write_text(json.dumps({"shots": shots}))
        self.pr = SP.Project(self.d)

    def labels(self):
        return {i["key"]: i["label"] for i in self.pr.items()}

    def row(self, tid="V1", c=None):
        return [(x["start"], x["end"], x["in"]) for x in EC.track((c or self.c).load(), tid)["clips"]]

    def test_versions_are_kept(self):
        a, b = "07-animate/1A-1B/take_a.mp4", "07-animate/1A-1B/take_b.mp4"
        touch(self.d / a, 100), touch(self.d / b, 200), touch(self.d / "07-animate/2A/x.mp4", 50)
        touch(self.d / "05-storyboard/stills/1B.png", 10)
        want = {a: "Hook 1 V1", b: "Hook 1 V2", "07-animate/2A/x.mp4": "Beat 1A V1", "05-storyboard/stills/1B.png": "Hook 1B V1"}
        self.assertEqual(self.labels(), want)
        self.pr.mark(a, status="ok", note="good")
        os.utime(self.d / a, (900, 900))  # touched later: keeps its V
        c = "07-animate/1A-1B/older.mp4"
        touch(self.d / c, 5)
        self.assertEqual(self.labels(), {**want, c: "Hook 1 V3"})
        (self.d / b).unlink()
        self.assertEqual(self.labels()[c], "Hook 1 V3")
        self.assertEqual(self.pr.marks(), {"Hook 1 V1": {"status": "ok", "note": "good"}})
        self.assertIn("approved", SP.cmd_bin(self.pr, []))
        SP.cmd_approve(self.pr, ["hook 1 v1", "clear"])
        self.assertEqual(self.pr.item("Hook 1 V1")["status"], "")

    def test_sequences(self):
        pr = self.pr
        do(self.c, "add src='red.mp4' track=V1 start=0".replace("red.mp4", str(self.d / "red.mp4")))
        q = pr.new_seq("Hook 1")
        self.assertEqual((q["label"], pr.active()), ("Hook 1 V1", q["id"]))
        do(pr.cut(), f"add src='{self.d / 'blue one.mp4'}' track=V2 start=1; add src='{self.d / 'tone.wav'}' track=A1 start=0")
        self.assertEqual(len(self.row("A1", pr.cut())), 1)  # A1 is free in a new sequence
        pr.lock_seq("Hook 1 V1")
        with self.assertRaises(EC.EditError):
            do(pr.cut(), "lift start=0 end=1")
        with self.assertRaises(EC.EditError):
            pr.cut().step(-1)
        self.assertEqual(pr.dup_seq()["label"], "Hook 1 V2")
        do(pr.cut(), "lift start=0 end=2")
        self.assertEqual(self.row("V2", pr.cut())[0][0], 2)
        self.assertEqual(self.row("V2", pr.cut("Hook 1 V1"))[0][0], 1)
        self.assertEqual(len(self.row()), 1)
        self.assertEqual(pr.rename_seq("Hook 1 V2", "Main")["label"], "Main V2")
        pr.del_seq("Main V2")
        self.assertEqual((pr.active(), len(pr.sequences())), ("main", 2))
        with self.assertRaises(EC.EditError):
            pr.del_seq("Main")
        self.assertIn("LOCKED", SP.cmd_seq(pr, []))

    def test_bins(self):
        pr, far = self.pr, self.d.parent / (self.d.name + "_far")
        self.addCleanup(lambda: [f.unlink() for f in far.iterdir()] and far.rmdir())
        touch(far / "one.mp4", 1), touch(far / "two.wav", 1), touch(far / "no.txt", 1)
        keys = pr.add_files([far])
        self.assertEqual(len(keys), 2)
        b = pr.bin(far.name)["id"]
        self.assertEqual({i["bin"] for i in pr.items()}, {b})
        inner = pr.new_bin("Picks", b)
        pr.set_items(keys[:1], bin=inner, name="Best")
        self.assertEqual(pr.item("best")["bin"], inner)
        with self.assertRaises(EC.EditError):
            pr.set_bin(b, parent=inner)
        pr.del_bin(b)
        self.assertEqual({x["parent"] for x in pr.bins()}, {""})
        pr.set_items(keys, hidden=True)
        self.assertEqual((pr.items(), len(pr.items(True))), ([], 2))
        pr.set_items(["seq:main"], bin=inner)
        self.assertEqual(pr.sequences()[0]["bin"], inner)

    def test_lift_extract_insert(self):
        red, blue = self.d / "red.mp4", self.d / "blue one.mp4"
        talk = self.d / "talk.mp4"
        EC.ffmpeg("-i", red, "-i", self.d / "tone.wav", "-shortest", "-c:v", "copy", talk)
        do(self.c, f"add src='{talk}' track=V1 start=0 id=a; add src='{talk}' track=V1 start=4 id=b; mark at=6 text=here")
        do(self.c, "lift start=1 end=2")
        self.assertEqual(self.row(), [(0, 1, 0), (2, 4, 2), (4, 8, 0)])
        self.assertEqual(self.row("A2"), self.row())
        self.c.step(-1)
        do(self.c, "extract start=1 end=5")
        self.assertEqual(self.row(), [(0, 1, 0), (1, 4, 1)])
        self.assertEqual((self.row("A2"), self.c.load()["markers"][0]["at"]), (self.row(), 2))
        do(self.c, f"insert src='{blue}' track=V1 at=2 dur=2")
        self.assertEqual(self.row(), [(0, 1, 0), (1, 2, 1), (2, 4, 0), (4, 6, 2)])
        self.assertEqual(self.row("A2"), [(0, 1, 0), (1, 2, 1), (4, 6, 2)])
        do(self.c, "inout in=1 out=3")
        self.assertEqual(EC.span(self.c.load()), (1, 3))
        r = EC.export(self.c, self.d / "part.mp4", part=(1, 3), small=True)
        self.assertEqual((r["frames"], round(EC.media_dur(str(self.d / "part.mp4")), 1)), (60, 2.0))
        do(self.c, "inout in=5")
        self.assertEqual(self.c.load()["inout"], [5, None])
        do(self.c, "inout; unmark all")
        self.assertEqual((EC.span(self.c.load()), self.c.load()["markers"]), ((0, 6), []))


if __name__ == "__main__":
    unittest.main()
