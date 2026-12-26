"""The studio edit engine: edits, undo, two writers at once, and a frame-exact export with sound and captions."""
import contextlib
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mastercut"))
import edit_core as EC


def clip(p, color, secs, fps=25):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=320x240:r={fps}:d={secs}",
                    "-pix_fmt", "yuv420p", str(p)], check=True)


def project(d):
    d = Path(d)
    clip(d / "red.mp4", "red", 4), clip(d / "blue one.mp4", "blue", 4, 30)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=440:d=4", str(d / "tone.wav")], check=True)
    tr = lambda i, k: {"id": i, "kind": k, "brief": "", "locked": i == "A1", "hidden": False, "gain": 0.0, "clips": []}
    e = {"version": 2, "rev": 1, "undo": 0, "by": "t", "fps": 30, "width": 216, "height": 384, "captions": [],
         "style": dict(EC.STYLE), "tracks": [tr("V1", "video"), tr("V2", "video"), tr("A1", "audio"), tr("A2", "audio")]}
    c = EC.Cut(d)
    c._write(c.path, e)
    return c


def do(c, s):
    return c.apply(EC.parse_ops(s))


def hammer(a):
    c = EC.Cut(Path(a[0]))
    for i in range(15):
        do(c, f"capadd start={a[1] + i} end={a[1] + i + 0.5} text=x")


class EditCore(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.c = project(self.d)

    def clips(self, tid="V1"):
        return [(x["id"], x["start"], x["end"], x["in"]) for x in EC.track(self.c.load(), tid)["clips"]]

    def test_video_brings_its_sound(self):
        talk = self.d / "talk.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(self.d / "red.mp4"), "-i", str(self.d / "tone.wav"), "-shortest", "-c:v", "copy", str(talk)], check=True)
        same = lambda: self.assertEqual([c[1:] for c in self.clips()], [c[1:] for c in self.clips("A2")])
        do(self.c, f"add src='{talk}' track=V1 start=0 id=a; add src='{talk}' track=V1 start=4 id=b")
        self.assertEqual(len(self.clips("A2")), 2)
        for s in ("split a at=2", "ripple a end=1", "move b start=5", "roll n3 end=3", "slip b in=0", "trim b end=7", "stretch b speed=2"):
            with contextlib.suppress(EC.EditError):
                do(self.c, s)
            same()
        e = self.c.load()
        snd = EC.partner(e, "b")
        do(self.c, f"move {snd} start=20")  # moving the sound moves the picture
        self.assertEqual(self.clips()[-1][:2], ("b", 20))
        do(self.c, f"unlink {snd}; move {snd} start=30")
        self.assertEqual((self.clips()[-1][1], self.clips("A2")[-1][1]), (20, 30))
        do(self.c, f"link 'b {snd}'"), same()
        do(self.c, "del b"), same()
        do(self.c, "set a audio=0")
        self.assertEqual(len(self.clips("A2")), len(self.clips()) - 1)
        do(self.c, "set a audio=1"), same()
        do(self.c, f"copy a start=10; add src='{talk}' track=V2 start=0 dur=1 id=over")  # A2 is taken there: a new track
        self.assertEqual(self.clips("A3"), [(EC.partner(self.c.load(), "over"), 0, 1, 0)])
        do(self.c, f"add src='{talk}' track=V1 start=0 dur=4 id=big"), same()
        do(self.c, "del big"), same()
        do(self.c, f"add src='{self.d / 'red.mp4'}' track=V1 start=0 dur=1 id=mute")  # no sound in the file
        self.assertEqual((len(self.clips()), len(self.clips("A2"))), (2, 1))  # the copy at 10 s and the mute one

    def test_edits_and_undo(self):
        do(self.c, f"add src='{self.d / 'red.mp4'}' track=V1 start=0 id=a")
        do(self.c, f"add src='{self.d / 'blue one.mp4'}' track=V1 start=1 dur=1 id=b")  # lands in the middle of a
        self.assertEqual(self.clips(), [("a", 0, 1, 0), ("b", 1, 2, 0), ("n1", 2, 4, 2)])
        do(self.c, "del b ripple=1")
        self.assertEqual(self.clips(), [("a", 0, 1, 0), ("n1", 1, 3, 2)])
        self.c.step(-1), self.c.step(-1)
        self.assertEqual(self.clips(), [("a", 0, 4, 0)])
        self.c.step(1)
        self.assertEqual(len(self.clips()), 3)
        do(self.c, "trim n1 start=2.5; split a at=0.5; move b start=6")
        self.assertEqual(self.clips(), [("a", 0, 0.5, 0), ("n2", 0.5, 1, 0.5), ("n1", 2.5, 4, 2.5), ("b", 6, 7, 0)])
        with self.assertRaises(EC.EditError):
            self.c.step(1)

    def test_premiere_tools(self):
        red = self.d / "red.mp4"
        start = lambda: [do(self.c, "; ".join(f"del {i}" for i, *_ in self.clips()) or "track V1 gain=0"),
                         do(self.c, f"add src='{red}' track=V1 start=0 in=1 dur=2 id=a; add src='{red}' track=V1 start=2 in=1 dur=1 id=b;"
                                    f"add src='{red}' track=V1 start=3 in=1 dur=2 id=c")]
        A, B, C = ("a", 0, 2, 1), ("b", 2, 3, 1), ("c", 3, 5, 1)
        for ops, want in {
                "ripple a end=1.5": [("a", 0, 1.5, 1), ("b", 1.5, 2.5, 1), ("c", 2.5, 4.5, 1)],
                "ripple b start=2.5": [A, ("b", 2, 2.5, 1.5), ("c", 2.5, 4.5, 1)],
                "ripple a start=-0.5": [("a", 0, 2.5, 0.5), ("b", 2.5, 3.5, 1), ("c", 3.5, 5.5, 1)],
                "roll b start=1.5": [("a", 0, 1.5, 1), ("b", 1.5, 3, 0.5), C],
                "roll b end=3.5": [A, ("b", 2, 3.5, 1), ("c", 3.5, 5, 1.5)],
                "slide b start=1.5": [("a", 0, 1.5, 1), ("b", 1.5, 2.5, 1), ("c", 2.5, 5, 0.5)],
                "shift 'b c' by=1": [A, ("b", 3, 4, 1), ("c", 4, 6, 1)],
                "shift 'b c' by=-1": [("a", 0, 1, 1), ("b", 1, 2, 1), ("c", 2, 4, 1)],
                "copy b start=5 id=d": [A, B, C, ("d", 5, 6, 1)],
                "stretch b speed=2": [A, ("b", 2, 2.5, 1), C],
                "stretch b speed=2 ripple=1": [A, ("b", 2, 2.5, 1), ("c", 2.5, 4.5, 1)],
                "stretch b speed=0.5": [A, B, C],  # no room to grow, so it shows less of the file
                "stretch b speed=0.5 ripple=1": [A, ("b", 2, 4, 1), ("c", 4, 6, 1)],
                "stretch b end=2.5; split b at=2.2": [A, ("b", 2, 2.2, 1), ("n1", 2.2, 2.5, 1.4), C],
                "stretch b end=2.5; trim b start=2.2": [A, ("b", 2.2, 2.5, 1.4), C]}.items():
            start()
            do(self.c, ops)
            self.assertEqual(self.clips(), want, ops)
        start()
        for bad in ("roll a start=1", "stretch a speed=20", "slip b in=3.5", "ripple a start=-2", "roll b start=0", "stretch b end=2"):
            with self.assertRaises(EC.EditError, msg=bad):
                do(self.c, bad)
        self.assertEqual(self.clips(), [A, B, C])

    def test_speed_is_real(self):
        """At 2x, second 1 of the clip shows second 2 of the file, with its sound twice as short and at the same pitch."""
        import numpy as np
        src = self.d / "turn.mp4"  # red for 2 s, then blue; 300 Hz, then 900 Hz
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=red:s=320x240:r=30:d=2", "-f", "lavfi", "-i", "color=blue:s=320x240:r=30:d=2",
                        "-f", "lavfi", "-i", "sine=300:d=2", "-f", "lavfi", "-i", "sine=900:d=2", "-filter_complex",
                        "[0][2][1][3]concat=n=2:v=1:a=1[v][a]", "-map", "[v]", "-map", "[a]", "-pix_fmt", "yuv420p", str(src)], check=True)
        for v, turn, total in ((2, 30, 60), (0.4, 150, 300)):
            do(self.c, "; ".join(f"del {i}" for i, *_ in self.clips()) or "track V1 gain=0")
            do(self.c, f"add src='{src}' track=V1 start=0 id=a speed={v} audio=1")
            out = self.d / "o.mp4"
            self.assertEqual(EC.export(self.c, out)["frames"], total)
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
            blue = [raw[i + 2] > raw[i] for i in range(0, len(raw), 3)]
            self.assertEqual(len(blue), total)
            self.assertLessEqual(abs(blue.index(True) - turn), 1)
            pcm = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-ac", "1", "-ar", "48000", "-f", "f32le", "-"], capture_output=True).stdout, "f4")
            for at, hz in ((turn / 60, 300), (turn / 30 + (total - turn) / 60, 900)):
                x = pcm[int(at * 48000) - 8000:int(at * 48000) + 8000]
                self.assertLess(abs(np.abs(np.fft.rfft(x)).argmax() * 3 - hz), 12, (v, at))

    def test_refusals_change_nothing(self):
        do(self.c, f"add src='{self.d / 'red.mp4'}' track=V1 start=0 id=a; capadd start=0 end=1 text='one two'")
        before = self.c.path.read_text(encoding="utf-8")
        for bad in ("trim a end=9", "split a at=2; move nope start=1", "track V1 locked=1; del a", "capadd start=0.5 end=2 text=x",
                    f"add src='{self.d / 'red.mp4'}' track=A1 start=0", "cap t1 text=two words", "slip a", "zap a", ""):
            with self.assertRaises(EC.EditError, msg=bad):
                do(self.c, bad)
        self.assertEqual(before, self.c.path.read_text(encoding="utf-8"))

    def test_two_writers_lose_nothing(self):
        with ProcessPoolExecutor(3) as ex:
            list(ex.map(hammer, [(str(self.d), 0), (str(self.d), 100), (str(self.d), 200)]))
        e = self.c.load()
        self.assertEqual((len(e["captions"]), len({c["id"] for c in e["captions"]}), e["rev"]), (45, 45, 46))

    def test_export(self):
        do(self.c, f"add src='{self.d / 'red.mp4'}' track=V1 start=0 dur=2 id=a; add src='{self.d / 'blue one.mp4'}' track=V2 start=0.5 dur=0.5 id=b;"
                   f"add src='{self.d / 'red.mp4'}' track=V1 start=2.5 dur=1 id=z; add src='{self.d / 'tone.wav'}' track=A2 start=1 dur=2; capadd start=1.5 end=2 text='HELLO'")
        out = self.d / "o.mp4"
        r = EC.export(self.c, out)
        self.assertEqual((r["frames"], r["parts"], r["from_cache"]), (105, 5, 0))
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
        n = 216 * 384 * 3
        self.assertEqual(len(raw), 105 * n)
        name = lambda f: (lambda p: "red" if p[0] > 150 else "blue" if p[2] > 150 else "black")(raw[f * n:f * n + 3])
        got = [name(f) for f in range(105)]
        self.assertEqual(got, ["red"] * 15 + ["blue"] * 15 + ["red"] * 30 + ["black"] * 15 + ["red"] * 30)
        white = [sum(1 for i in range(f * n, (f + 1) * n, 3) if raw[i + 1] > 180) > 50 for f in range(40, 65)]
        self.assertEqual(white, [f in range(45, 60) for f in range(40, 65)])  # the caption shows on exactly its own frames
        import numpy as np
        pcm = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-ac", "1", "-ar", "48000", "-f", "f32le", "-"], capture_output=True).stdout, "f4")
        self.assertLess(abs(pcm[:46000]).max(), 0.01)
        self.assertGreater(abs(pcm[60000:120000]).max(), 0.02)
        do(self.c, "swap z src='" + str(self.d / "blue one.mp4") + "'")
        self.assertEqual(EC.export(self.c, out)["from_cache"], 4)

    def test_other_shapes(self):
        src = self.d / "half.mp4"  # 384 x 216, left half red, right half blue
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=red:s=192x216:r=30:d=1", "-f", "lavfi", "-i", "color=blue:s=192x216:r=30:d=1",
                        "-filter_complex", "hstack", "-pix_fmt", "yuv420p", str(src)], check=True)
        do(self.c, f"add src='{src}' track=V1 start=0 id=a; place a shape=1:1 x=0; place a x=1")
        e = self.c.load()
        self.assertEqual(EC.track(e, "V1")["clips"][0]["pos"], {"1:1": [0, .5], "9:16": [1, .5]})
        for shape, size, color in (("", (216, 384), "blue"), ("1:1", (216, 216), "red"), ("4:5", (216, 270), "both")):
            out = self.d / "s.mp4"
            EC.export(self.c, out, shape=shape)
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
            self.assertEqual(len(raw), size[0] * size[1] * 3, shape)
            ends = ["red" if p[0] > 150 else "blue" for p in (raw[:3], raw[size[0] * 3 - 3:size[0] * 3])]
            # the 1:1 crop of a 16:9 picture is wider than one half, so only its outer edge is sure
            self.assertEqual(ends[1 if color == "blue" else 0], "red" if color == "both" else color, shape)
        do(self.c, "place a shape=1:1 x=.5; place a x=.5")
        self.assertNotIn("pos", EC.track(self.c.load(), "V1")["clips"][0])
        for no in ("place a shape=3:7 x=0", "place nope x=0"):
            with self.assertRaises(EC.EditError):
                do(self.c, no)

    def test_same_mix_twice_at_once(self):
        """A quick mute and unmute asks for one mix twice: neither may fail, and no half-made file stays."""
        from concurrent.futures import ThreadPoolExecutor
        do(self.c, f'add track=A2 src="{self.d / "tone.wav"}" start=0 end=3')
        e = self.c.load()
        with ThreadPoolExecutor(6) as ex:
            got = {f.result() for f in [ex.submit(EC.mix, self.c, e) for _ in range(6)]}
        self.assertEqual(len(got), 1)
        self.assertEqual(list(self.c.cache.glob("*.part.wav")), [])


if __name__ == "__main__":
    unittest.main()
