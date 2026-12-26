"""Check my ad: the words, the picture, the captions, the phone buttons and the takes. No speech model is run."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mastercut"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ad_check as A
import edit_core as EC
from test_edit_core import clip, do, project


def heard(text):
    return [{"word": w, "start": i / 2, "end": i / 2 + .4} for i, w in enumerate(text.split())]


class Words(unittest.TestCase):
    def test_one_spelling(self):
        self.assertEqual(A.words("It’s 25% off — SAVE $5 & go!"), "it's twenty five percent off save five and go".split())

    def test_directions_are_not_spoken(self):
        self.assertEqual(A.spoken('MIA (whispering): Look at this. [door slams] ON SCREEN: "50% OFF" It works.'), "Look at this. It works.")

    def check(self, said, *beats):
        lines = [{"beat": f"Body {i}", "words": A.words(t), "raw": t} for i, t in enumerate(beats, 1)]
        return [(f["level"], f["text"]) for f in A.voice(lines, heard(said))]

    def test_voice(self):
        a, b = "I took one step that night", "and the train finally came for me"
        self.assertEqual(self.check(f"{a} {b}", a, b), [])
        self.assertEqual(self.check(a, a, b), [("bad", "Not in the voice: Body 2.")])
        self.assertEqual(self.check("I took one that night " + b, a, b), [("bad", "Missing from the voice: “step”.")])
        self.assertEqual(self.check("I took one big step that night " + b, a, b), [("bad", "Said but not in the script: “big”.")])
        self.assertEqual(self.check(f"{a} and the trains finally came for me", a, b)[0][0], "warn")
        self.assertEqual(self.check("something else was spoken here", a, b), [("bad", "The voice does not match this brief's script.")])


class Checks(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.c = project(self.d)

    def test_captions(self):
        do(self.c, "capadd start=0 end=1 text='one setp'; capadd start=1 end=2 text='one step'")
        e = self.c.load()
        e["captions"][1]["start"] = .8  # an edit can't make this, an imported file can
        got = [f["text"] for f in A.captions(e, {"one", "step"})]
        self.assertEqual(len(got), 2, got)
        self.assertTrue(any("“setp”" in t and "“step”" in t for t in got) and any("at once" in t for t in got), got)

    def test_phone(self):
        do(self.c, "capadd start=0 end=1 text='hello'")
        e = self.c.load()
        e["style"]["y"] = .8
        got = A.phone(e)
        self.assertEqual(len(got), 2, got)
        free = int(got[0]["text"].split("height ")[1].split("%")[0])
        e["style"]["y"] = free / 100
        self.assertFalse([f for f in A.phone(e) if "TikTok" in f["text"]])
        self.assertEqual(A.phone({**e, "height": 216}), [])

    def test_takes(self):
        do(self.c, f"add src='{self.d / 'red.mp4'}' track=V1 start=0 id=a")
        item = {"path": str(self.d / "red.mp4"), "label": "Beat 1 V1", "bin": "clips", "status": ""}
        got = lambda **k: [f["level"] for f in A.takes(self.c.load(), [{**item, **k}])]
        self.assertEqual([got(), got(status="ok"), got(status="redo"), got(auto="3d", status="ok")], [["warn"], [], ["bad"], ["bad"]])

    def test_whole_check(self):
        clip(self.d / "dark.mp4", "black", 1)
        do(self.c, f"add src='{self.d / 'red.mp4'}' track=V1 start=0 dur=1; add src='{self.d / 'dark.mp4'}' track=V1 start=1 dur=.5 id=k;"
                   f"add src='{self.d / 'red.mp4'}' track=V1 start=2 dur=1; add src='{self.d / 'tone.wav'}' track=A2 start=0 dur=1")
        pr = mock.Mock(items=lambda *_: [], seq=lambda _: {"name": "Main"})
        with mock.patch.object(A, "listen", return_value=[]):
            r = A.check(pr, self.c)
        text = "\n".join(f["text"] for f in r["findings"])
        for want in ("“dark” is black for 0.", "There is no picture for 0.50 s.", "There is no sound for 2.0 s."):
            self.assertIn(want, text)
        self.assertEqual(next(f["id"] for f in r["findings"] if "black" in f["text"]), "k")
        (self.d / "dark.mp4").unlink()
        self.assertIn("is gone", A.check(pr, self.c)["findings"][0]["text"])


if __name__ == "__main__":
    unittest.main()
