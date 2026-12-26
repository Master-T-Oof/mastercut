"""Ads made from the briefs file: tickets, the script word for word, a board with every hook, one sequence per hook."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mastercut"))
import briefs as BR
import studio_project as SP
import ticket as TK


def line(o, sec, name, text, card="", pic=""):
    return {"line_id": f"L{o}", "order": o, "section": sec, "line": name, "script_voiceover": text, "on_screen": card, "visuals": pic}


BRIEFS = {"brands": [{"brand": "Acme", "product": "Soap", "offer": "", "briefs": [
    {"brief_id": "ACM-1", "brief_name": "Clean Start", "status": "Done", "sizes": ["1080x1080 (1x1)", "1080x1920 (9x16)"], "script_lines": [
        line(1, "Hook", "H1", "Your soap is\nlying to you.", pic="A man\nsniffs soap"), line(2, "Hook", "H2", "Smell that? Nobody can."),
        line(3, "Hook", "H3", "Three showers. Still sad."), line(4, "Body", "Body 1: why", "Most soap washes off in a minute.", "GONE IN 60 SECONDS"),
        line(5, "CTA", "CTA", "Try Acme today."), line(6, "Extra hook", "Extra", "Not used in the ad.")]},
    {"brief_id": "ACM-2", "brief_name": "Empty", "status": "Script not written", "sizes": [], "script_lines": []}]}]}


class BriefsTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        d = Path(t.name)
        f = d / "briefs.json"
        f.write_text(json.dumps(BRIEFS), encoding="utf-8")
        self.projects = d / "projects"
        self.projects.mkdir()
        for p in (mock.patch.object(TK, "PROJECTS", self.projects), mock.patch.object(TK, "REG", self.projects / "tickets.json"),
                  mock.patch.dict(os.environ, {"VIDEO_BRIEFS": str(f)})):
            p.start()
            self.addCleanup(p.stop)

    def test_ad_without_a_brief(self):
        t = TK.new_ad("My First Ad")
        self.assertTrue((self.projects / t["slug"]).is_dir())
        self.assertEqual([t["n"]], [x["n"] for x in TK.load()["tickets"]])
        self.assertEqual(["main"], [q["id"] for q in SP.Project(self.projects / t["slug"]).sequences()])

    def test_no_briefs_file(self):
        with mock.patch.dict(os.environ, {"VIDEO_BRIEFS": str(self.projects / "none.json")}):
            with self.assertRaises(BR.BriefError):
                BR.load()

    def test_ad_from_a_brief(self):
        t = BR.make_ad("acm-1")
        p = self.projects / t["slug"]
        self.assertEqual(("ACM-1", 1, "board", "cleanstart"), (t["brief"], t["ad"], t["stage"], t["tag"]))
        script = (p / "02-script.md").read_text(encoding="utf-8")
        for x in ("> Your soap is lying to you.", "> Smell that? Nobody can.", "> Most soap washes off in a minute.", "> Try Acme today."):
            self.assertIn(x, script)
        self.assertNotIn("Not used in the ad", script)
        self.assertIn("On screen: GONE IN 60 SECONDS", script)
        board = json.loads((p / "05-storyboard/storyboard.json").read_text(encoding="utf-8"))
        self.assertEqual("1:1", board["aspect"])
        self.assertEqual(["Hook 1", "Hook 2", "Hook 3", "Body 1: why", "CTA"], [s["shots"][0]["beat"] for s in board["scenes"]])
        self.assertEqual(["Hook 1", "Body 1: why", "CTA"], [b["name"] for b in board["beats"]])
        self.assertEqual(1, len({s["shots"][0]["start"] for s in board["scenes"][:3]}))
        pr = SP.Project(p)
        self.assertEqual(["Hook 1 V1", "Hook 2 V1", "Hook 3 V1"], [q["label"] for q in pr.sequences()])
        self.assertEqual("main", pr.active())
        e = pr.cut().load()
        self.assertEqual(e["width"], e["height"])
        self.assertIn("ACM-1, ad 1", (p / "TICKET.md").read_text(encoding="utf-8"))

    def test_more_ads_from_one_brief(self):
        a, b = BR.make_ad("ACM-1"), BR.make_ad("ACM-1")
        self.assertEqual((1, 2), (a["ad"], b["ad"]))
        self.assertNotEqual((a["slug"], a["tag"]), (b["slug"], b["tag"]))
        self.assertEqual([a["n"], b["n"]], [t["n"] for t in BR.ads("ACM-1")])

    def test_no_script_makes_nothing(self):
        with self.assertRaises(BR.BriefError):
            BR.make_ad("ACM-2")
        with self.assertRaises(BR.BriefError):
            BR.make_ad("NOPE")
        self.assertEqual([], list(self.projects.iterdir()))

    def test_a_failure_leaves_no_folder(self):
        with mock.patch.object(BR, "hook_sequences", side_effect=OSError("full")), self.assertRaises(OSError):
            BR.make_ad("ACM-1")
        self.assertEqual([], [p for p in self.projects.iterdir() if p.is_dir()])
        self.assertEqual([], TK.load()["tickets"])

    def test_link_an_ad_that_exists(self):
        (self.projects / "old").mkdir()
        TK.main(["register", "old", "--tag", "old"])
        TK.main(["link", "old", "acm-1"])
        TK.main(["link", "old", "acm-1"])
        self.assertEqual(("ACM-1", 1), (TK.load()["tickets"][0]["brief"], TK.load()["tickets"][0]["ad"]))
        self.assertEqual(2, BR.make_ad("ACM-1")["ad"])

    def test_new_ad_in_mastercut(self):
        r = subprocess.run([sys.executable, __file__, "app"], capture_output=True, text=True, timeout=90,
                           env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "TEST_PROJECTS": str(self.projects)})
        self.assertIn("app ok", r.stdout, r.stderr)


def app():
    """New ad on the Briefs page, every hook as a tab, and the strip on top going from ad to ad."""
    TK.PROJECTS = Path(os.environ["TEST_PROJECTS"])
    TK.REG = TK.PROJECTS / "tickets.json"
    one = BR.make_ad("ACM-1")
    import studio_app as A
    q = A.QApplication([])
    w = A.Window(A.QSettings(str(TK.PROJECTS / "x.ini"), A.QSettings.Format.IniFormat))
    w.show()

    def until(ok, what):
        t = time.time()
        while not ok():
            q.processEvents()
            time.sleep(.005)
            if time.time() - t > 20:
                raise SystemExit("never happened: " + what)

    def names(bar):
        return [bar.tabText(i) for i in range(bar.count())]
    assert names(w.ads) == ["All ads"], names(w.ads)  # nothing is being edited yet
    w.home.filter.button(3).click()
    b = {x.text().strip(): x for x in w.home.briefs.findChildren(A.QWidget) if hasattr(x, "click") and x.isVisible()}
    assert not b["No script yet"].isEnabled() and "Ad 1  ·  Storyboard" in b
    b["New ad"].click()
    until(lambda: w.t, "the new ad opens")
    two = TK.load()["tickets"][1]
    assert w.t["slug"] == two["slug"] and two["ad"] == 2 and w.pages.currentIndex() == 1
    assert names(w.ads) == ["All ads", two["name"]] and w.ads.currentIndex() == 1
    w.go(2)
    tabs = w.editor.tabs
    until(lambda: any("Hook 3 V1" in names(x) for x in tabs.findChildren(A.QTabBar)), "a tab for every hook")
    w.switch(one)
    assert w.ads.currentIndex() == 1 and w.ads.count() == 3 and w.t["slug"] == one["slug"]
    w.ads.setCurrentIndex(2)
    assert w.t["slug"] == two["slug"]
    w.ads.setCurrentIndex(0)
    assert w.pages.currentIndex() == 0
    print("app ok", flush=True)
    os._exit(0)


if __name__ == "__main__":
    app() if sys.argv[-1] == "app" else unittest.main()
