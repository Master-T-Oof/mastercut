#!/usr/bin/env python
"""MasterCut edit engine: one cut file per ad, edited in its window and by Claude, exported with ffmpeg.

    python mastercut/edit_core.py <ref> show [track]              # compact timeline (ids, times, source in-points)
    python mastercut/edit_core.py <ref> do "trim r3 end=9.2; split r5 at=12.3; cap c4 text='new words'"
    python mastercut/edit_core.py <ref> undo | redo
    python mastercut/edit_core.py <ref> frame <seconds> [out.jpg] # one finished frame, captions included
    python mastercut/edit_core.py <ref> notes                     # what the user asked for in the studio (shots, clips)
    python mastercut/edit_core.py <ref> export [out.mp4] [--shape 1:1]   # unchanged parts come from the cache; --shape also on frame
    python mastercut/edit_core.py <ref> check                     # script, captions, picture, sound and phone buttons, changes nothing
    python mastercut/edit_core.py <ref> seq [new|dup|open|lock|unlock|rename|del] [name]    # the ad's sequences
    python mastercut/edit_core.py <ref> bin [new|del|move|import|hide] ...                  # its Project panel (studio_project.py)
    python mastercut/edit_core.py <ref> approve "Beat 1 V1" [ok|redo|clear] ["note"]        # lock a take, or ask for another

<ref> is a ticket ref (2, #tag, slug) or projects/<slug>. Commands work on the sequence that is open in MasterCut;
--seq "Hook 1 V2" picks another. The first sequence is 08-edit/studio.json, seeded once from
05-storyboard/timeline/edit.json (else 08-edit/edl.json); those files are never written. The others are in 08-edit/sequences. Every change is applied to the
newest file under a lock, so an open studio window picks up Claude's edits and nobody overwrites anybody.

Ops (times in timeline seconds, snapped to frames; one `do` = one undo step; if any op fails, nothing changes):
  add src=<file> track=V2 start=1 [in=0] [dur=2 | end=3] [speed=] [gain=] [audio=] [label=..]     move <id> [start=] [track=]
  trim <id> [start=] [end=]    slip <id> in=    split <id> at=    del <id> [ripple=1]    swap <id> src= [in=]
  stretch <id> speed=1.5 [ripple=1] | [start=] [end=]   (same footage, faster or slower; 1 = normal)
  ripple <id> start= | end=   (trim, and what follows closes up)    roll <id> start= | end=   (move the cut between two clips)
  slide <id> start=   (move between neighbours that give way)    shift "<id> <id>" by=-0.5   (move several together)
  copy <id> start= [track=]    unlink <id>    link "<video id> <sound id>"
  set <id> [enabled=0|1] [gain=<dB>] [audio=0|1] [label=] [note=]
  place <id> [shape=1:1] [x=0..1] [y=0..1]   (which part of the picture stays when it is cut to that shape; .5 .5 = the middle)
  cap <id> [text=] [start=] [end=]    capadd start= end= text=    capdel <id>    autocaps    (captions from the VO words)
  insert src=<file> track=V1 at=2 [in=] [dur=]   (like add, but what follows moves up)
  lift start= end=   (empty this stretch on every open track)    extract start= end=   (the same, and close the gap)
  mark at=2 [text=]    unmark <id>    inout [in=] [out=]   (without times: clear)
  style [size=] [y=] [color=] [outline=] [font=] [show=0|1]    track <id> [locked=] [hidden=] [gain=]    addtrack <id>
A video that has sound brings it along as a linked clip on an audio track (add … audio=0 leaves it out, set <id> audio=0|1
takes it off or puts it back); edits to one half move both until you unlink them.
Placing a clip overwrites what is under it on that track, like Premiere. The VO track (A1) cannot be edited.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
STYLE = {"size": 78, "y": 0.68, "color": "#FFFFFF", "outline": 5, "font": "Segoe UI Black", "show": True}
SHAPES = {"9:16": (9, 16), "4:5": (4, 5), "1:1": (1, 1)}
MUSIC_GAIN = -18.0   # dB under a VO normalised to -14 LUFS
UNDO_MAX = 200
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class EditError(ValueError):
    pass


def run(cmd: list, **kw) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=NO_WINDOW, **kw)


def ffmpeg(*args) -> None:
    r = run(["ffmpeg", "-y", "-v", "error", *args])
    if r.returncode:
        raise EditError("ffmpeg: " + r.stderr.strip()[-600:])


def media_dur(p: str) -> float | None:
    if Path(p).suffix.lower() in IMAGES:
        return None
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p])
    try:
        return round(float(r.stdout.strip()), 3)
    except ValueError:
        raise EditError(f"cannot read media: {p}") from None


_SOUND: dict = {}


def has_sound(p: str) -> bool:
    """Does this file carry an audio stream? Asked once per version of a file."""
    if Path(p).suffix.lower() in IMAGES:
        return False
    k = tuple(stamp(p))
    if k not in _SOUND:
        _SOUND[k] = bool(run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", p]).stdout.strip())
    return _SOUND[k]


def boolean(v) -> bool:
    return v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")


# ---------- project file ----------

class Cut:
    """The cut of one ad on disk. `apply` is the only way to change it."""

    def __init__(self, proj: Path, seq: str = "main"):
        self.proj, self.seq = proj, seq
        self.path = proj / "08-edit" / ("studio.json" if seq == "main" else f"sequences/{seq}.json")
        self.hist = proj / "08-edit" / ("studio_history" if seq == "main" else f"sequences/{seq}_history")
        self.cache = proj / "08-edit" / "studio_cache"

    @contextlib.contextmanager
    def lock(self):
        lk = self.path.with_suffix(".lock")
        lk.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        while True:
            try:
                fd = os.open(lk, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except (FileExistsError, PermissionError):
                with contextlib.suppress(OSError):
                    if time.time() - lk.stat().st_mtime > 30:  # left behind by a crash; edits take milliseconds
                        lk.unlink()
                        continue
                if time.time() - t0 > 10:
                    raise EditError("the cut file is busy") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            os.close(fd)
            lk.unlink(missing_ok=True)

    def load(self) -> dict:
        if not self.path.exists():
            if self.seq != "main":
                raise EditError("this sequence is gone")
            with self.lock():
                if not self.path.exists():
                    self._write(self.path, seed(self.proj))
        for _ in range(20):
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except PermissionError:  # Windows: another process is replacing it right now
                time.sleep(0.02)
        raise EditError("the cut file is busy")

    @staticmethod
    def _write(p: Path, d: dict) -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
        for i in range(50):
            try:
                return tmp.replace(p)
            except PermissionError:  # a reader has it open for a moment
                if i == 49:
                    raise
                time.sleep(0.02)

    def apply(self, ops: list[tuple[str, str, dict]], by: str = "claude") -> dict:
        self.load()
        with self.lock():
            old = json.loads(self.path.read_text(encoding="utf-8"))
            self._open(old)
            new = trial(old, ops, self)
            pos = old["undo"] + 1
            for f in self.hist.glob("*.json"):  # a new edit drops the redo branch and the oldest steps
                if int(f.stem) >= pos or int(f.stem) < pos - UNDO_MAX:
                    f.unlink()
            self._write(self.hist / f"{old['undo']:06d}.json", old)
            new.update(rev=old["rev"] + 1, undo=pos, by=by)
            self._write(self.path, new)
        return new

    @staticmethod
    def _open(e: dict) -> None:
        if e.get("locked"):
            raise EditError("This sequence is approved and locked. Make a new version to keep editing")

    def set_locked(self, on: bool) -> dict:
        """Approved: nobody changes this sequence any more. Not an undo step."""
        self.load()
        with self.lock():
            e = json.loads(self.path.read_text(encoding="utf-8"))
            e.update(locked=on, rev=e["rev"] + 1)
            self._write(self.path, e)
        return e

    def step(self, d: int) -> dict:
        """Undo (-1) or redo (+1), shared by the window and Claude."""
        self.load()
        with self.lock():
            cur = json.loads(self.path.read_text(encoding="utf-8"))
            self._open(cur)
            f = self.hist / f"{cur['undo'] + d:06d}.json"
            if not f.exists():
                raise EditError("nothing to " + ("undo" if d < 0 else "redo"))
            self._write(self.hist / f"{cur['undo']:06d}.json", cur)
            new = json.loads(f.read_text(encoding="utf-8"))
            new["rev"] = cur["rev"] + 1
            self._write(self.path, new)
        return new


def trial(e: dict, ops: list[tuple[str, str, dict]], cut: Cut | None = None) -> dict:
    """The cut as it would be after these edits; nothing is saved. The timeline draws this while you drag."""
    new = json.loads(json.dumps(e))
    for verb, target, kw in ops:
        fn = OPS.get(verb)
        if not fn:
            raise EditError(f"unknown op '{verb}' (known: {', '.join(OPS)})")
        if verb in LED:
            target = lead(new, target)
        try:
            fn(cut, new, target, dict(kw))
        except KeyError as x:
            raise EditError(f"{verb} needs {x.args[0]}=") from None
        sync(new)
    for t in new["tracks"]:
        t["clips"].sort(key=lambda c: c["start"])
    new["captions"].sort(key=lambda c: c["start"])
    return new


def seed(proj: Path) -> dict:
    import starter as ST
    src = proj / "05-storyboard" / "timeline" / "edit.json"
    raw = json.loads(src.read_text(encoding="utf-8")) if src.exists() else ST.seed_from_edl(proj)
    tracks = {t["id"]: t for t in raw["tracks"]}
    vo = ST.find_vo_audio(proj)
    if vo and not (tracks.get("A1") or {}).get("clips"):
        dur = media_dur(str(vo))
        tracks["A1"] = ST.new_track("A1", "audio", True)
        tracks["A1"]["clips"] = [{"id": "vo", "start": 0.0, "end": dur, "src": str(vo), "in": 0.0, "mdur": dur,
                                  "label": "VO", "enabled": True, "note": ""}]
    for tid, kind in (("V1", "video"), ("V2", "video"), ("A1", "audio"), ("A2", "audio")):
        tracks.setdefault(tid, ST.new_track(tid, kind, tid == "A1"))
    for t in tracks.values():
        t["gain"] = MUSIC_GAIN if t["kind"] == "audio" and t["id"] != "A1" else 0.0
        for c in t["clips"]:
            c.setdefault("gain", 0.0)
            c.setdefault("audio", False)
            if not c.get("mdur") and c.get("src") and Path(c["src"]).exists():
                c["mdur"] = media_dur(c["src"])
    if not src.exists() and not (proj / "08-edit" / "edl.json").exists():
        with contextlib.suppress(OSError, ValueError, KeyError, ZeroDivisionError):  # a new ad takes its board's shape
            w, h = (float(x) for x in json.loads(board_file(proj).read_text(encoding="utf-8"))["aspect"].split()[0].split(":"))
            k = 1080 / min(w, h)
            raw.update(width=round(w * k / 2) * 2, height=round(h * k / 2) * 2)
    order = sorted(tracks.values(), key=lambda t: (t["kind"] != "video", t["id"]))
    e = {"version": 2, "rev": 1, "undo": 0, "by": "seed", "fps": raw.get("fps", 30), "width": raw.get("width", 1080),
         "height": raw.get("height", 1920), "tracks": order, "captions": [], "style": dict(STYLE)}
    with contextlib.suppress(EditError):
        op_autocaps(Cut(proj), e, "", {})
    return e


# ---------- shot review (the studio's Storyboard page) ----------

PREVIS = "previs:"  # a 3D previs is marked in the same file as the shots, under this prefix


def board_file(proj: Path) -> Path:
    return proj / "05-storyboard" / "storyboard.json"


def shot_marks(proj: Path) -> dict:
    """{shot: {status: ok|redo|"", note}} as the user left them in the studio."""
    f = proj / "05-storyboard" / "studio_notes.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def mark_shot(proj: Path, n: str, **kw) -> dict:
    m = shot_marks(proj)
    m[n] = {**{"status": "", "note": ""}, **m.get(n, {}), **kw}
    Cut._write(proj / "05-storyboard" / "studio_notes.json", {k: v for k, v in m.items() if v["status"] or v["note"]})
    return shot_marks(proj)


def notes(proj: Path) -> str:
    """Everything the user asked for in the studio, in one short list."""
    import studio_project as SP
    say = {"redo": "REDO", "ok": "approved", "": "note"}
    pr = SP.Project(proj)
    out = [f"shot {n}: {say[v['status']]} {v['note']}".rstrip() for n, v in shot_marks(proj).items()
           if not n.startswith(PREVIS) and (v["status"] == "redo" or v["note"])]
    out += [f"{n}: {say[v['status']]} {v['note']}".rstrip() for n, v in pr.marks().items() if v["status"] == "redo" or v["note"]]
    ok = [n for n, v in shot_marks(proj).items() if v["status"] == "ok" and not n.startswith(PREVIS)]
    if ok:
        out.append("approved shots: " + ", ".join(ok))
    ok = [n for n, v in pr.marks().items() if v["status"] == "ok"]
    if ok:
        out.append("approved and locked (leave these files alone, a new attempt is the next V): " + ", ".join(ok))
    for q in pr.sequences():
        if Cut(proj, q["id"]).path.exists():
            e = Cut(proj, q["id"]).load()
            where = "" if len(pr.sequences()) == 1 else f"{q['label']}, "
            out += [f"{where}clip {c['id']} ({t['id']} {c['start']:.2f}-{c['end']:.2f}): {c['note']}"
                    for t in e["tracks"] for c in t["clips"] if c.get("note")]
            out += [f"{where}marker at {m['at']:.2f}: {m['text']}" for m in e.get("markers", []) if m.get("text")]
            if e.get("locked"):
                out.append(f"{q['label']} is approved and locked")
    return "\n".join(out) or "no notes"


# ---------- helpers ----------

def snap(e: dict, t) -> float:
    return round(max(0, round(float(t) * e["fps"])) / e["fps"], 4)


def duration(e: dict) -> float:
    ends = [c["end"] for t in e["tracks"] if not t["hidden"] for c in t["clips"] if c["enabled"]]
    return max(ends, default=0.0)


def speed(c: dict) -> float:
    return c.get("speed") or 1.0


def src_at(c: dict, t: float) -> float:
    """The second of the source file that a clip shows at timeline second `t`."""
    return c["in"] + (t - c["start"]) * speed(c)


def track(e: dict, tid: str) -> dict:
    t = next((t for t in e["tracks"] if t["id"] == tid), None)
    if not t:
        raise EditError(f"no track {tid}")
    return t


def find(e: dict, cid: str, write: bool = True) -> tuple[dict, dict]:
    for t in e["tracks"]:
        for c in t["clips"]:
            if c["id"] == cid:
                if write:
                    editable(t)
                return t, c
    raise EditError(f"no clip {cid}")


def is_vo(t: dict) -> bool:
    """A1 holds the voiceover, except in sequences that started empty."""
    return t["id"] == "A1" and not t.get("free")


def editable(t: dict) -> None:
    if is_vo(t):
        raise EditError("A1 is the voiceover; it cannot be edited")
    if t["locked"]:
        raise EditError(f"{t['id']} is locked (unlock it with: track {t['id']} locked=0)")


def new_id(e: dict, prefix: str = "n") -> str:
    used = {c["id"] for t in e["tracks"] for c in t["clips"]} | {c["id"] for c in e["captions"]}
    i = 1
    while f"{prefix}{i}" in used:
        i += 1
    return f"{prefix}{i}"


def carve(e: dict, t: dict, keep: dict) -> None:
    """Overwrite: cut away whatever `keep` now covers on its track."""
    s, x, out = keep["start"], keep["end"], []
    for c in t["clips"]:
        if c is keep or c["end"] <= s or c["start"] >= x:
            out.append(c)
            continue
        if c["start"] < s:
            out.append(dict(c, end=s))
        if c["end"] > x:
            right = dict(c, start=x, **{"in": round(src_at(c, x), 4)})
            if c["start"] < s:
                right["id"] = new_id(e)
            out.append(right)
    t["clips"] = out


def fits(c: dict) -> None:
    if c["end"] <= c["start"]:
        raise EditError(f"{c['id']}: end must be after start")
    if c["in"] < 0:
        raise EditError(f"{c['id']}: the source has no footage before its start")
    if c.get("mdur") and src_at(c, c["end"]) > c["mdur"] + 0.05:
        raise EditError(f"{c['id']}: needs source up to {src_at(c, c['end']):.2f}s but it is only {c['mdur']:.2f}s long")


# ---------- a video and its own sound ----------
# Like Premiere: the sound of a video sits on an audio track as its own clip, tied by the same "link". The picture leads:
# after every edit `sync` gives the sound the same place, source and speed. `unlink` sets it free.

LED = {"trim", "stretch", "ripple", "roll", "slide", "slip", "split", "del", "swap"}
FOLLOW = ("start", "end", "src", "in", "mdur", "speed")


def pairs(e: dict) -> dict[str, dict]:
    """{link: {"video": (track, clip), "audio": (track, clip)}}"""
    out: dict = {}
    for t in e["tracks"]:
        for c in t["clips"]:
            if c.get("link"):
                out.setdefault(c["link"], {}).setdefault(t["kind"], (t, c))
    return out


def partner(e: dict, cid: str) -> str | None:
    """The other half of a linked video and sound."""
    for p in pairs(e).values():
        ids = [c["id"] for _, c in p.values()]
        if cid in ids and len(ids) == 2:
            return ids[1 - ids.index(cid)]
    return None


def lead(e: dict, cid: str) -> str:
    """The clip that an edit of this one really changes: the picture, for a linked sound."""
    return next((p["video"][1]["id"] for p in pairs(e).values() if len(p) == 2 and p["audio"][1]["id"] == cid), cid)


def leads(e: dict, ids: list[str]) -> list[str]:
    """The same clips without the sounds whose picture is in the list too, so an edit is not done twice."""
    return [i for i in ids if lead(e, i) == i or lead(e, i) not in ids]


def new_link(e: dict) -> str:
    used, i = {c.get("link") for t in e["tracks"] for c in t["clips"]}, 1
    while f"L{i}" in used:
        i += 1
    return f"L{i}"


def seat(e: dict, c: dict, home: dict | None = None) -> dict:
    """An audio track where this sound covers nothing: its own, else a full-volume one, else a new one."""
    free = lambda t: all(o is c or o["end"] <= c["start"] + 1e-6 or o["start"] >= c["end"] - 1e-6 for o in t["clips"])
    for t in ([home] if home else []) + [t for t in e["tracks"] if t["kind"] == "audio" and not is_vo(t) and not t["gain"]
                                         and not t["locked"] and not t["hidden"]]:
        if free(t):
            return t
    n = max([1, *(int(t["id"][1:]) for t in e["tracks"] if t["kind"] == "audio")]) + 1
    op_addtrack(None, e, f"A{n}", {})
    t = track(e, f"A{n}")
    t["gain"] = 0.0
    return t


def tie(e: dict, v: dict, gain: float = 0.0) -> None:
    """Put the sound of this video clip on an audio track, linked to it."""
    v["link"], v["audio"] = new_link(e), False
    a = {**v, "id": new_id(e), "gain": gain, "note": ""}
    v["gain"] = 0.0
    seat(e, a)["clips"].append(a)


def unsound(e: dict, v: dict) -> None:
    """Take the video's own sound off the timeline."""
    v["audio"] = False
    for t in e["tracks"]:
        if t["kind"] == "audio" and v.get("link"):
            t["clips"] = [a for a in t["clips"] if a.get("link") != v["link"]]
    v.pop("link", None)


def sync(e: dict) -> None:
    seen: set = set()
    for t in [t for t in e["tracks"] if t["kind"] == "video"]:
        for v in t["clips"]:
            if v.get("audio"):  # cuts made before sounds had their own clip
                tie(e, v, v.get("gain", 0.0))
            k = v.get("link")
            if not k:
                continue
            home, a = pairs(e)[k].get("audio", (None, None))
            if not a:
                del v["link"]
                continue
            if k in seen:  # a copy, or the second half of a cut: it gets a sound of its own
                v["link"] = new_link(e)
                a = dict(a, id=new_id(e), link=v["link"])
                home["clips"].append(a)
            seen.add(v["link"])
            for f in FOLLOW:
                a.pop(f, None)
                if f in v:
                    a[f] = v[f]
    for p in pairs(e).values():  # only now, when every sound has its new time, can two of them really be in each other's way
        if len(p) == 2:
            home, a = p["audio"]
            to = seat(e, a, home)
            if to is not home:
                home["clips"].remove(a)
                to["clips"].append(a)
    first: set = set()
    for t in [t for t in e["tracks"] if t["kind"] == "audio"]:
        for a in list(t["clips"]):
            k = a.get("link")
            if k and k not in seen:
                t["clips"].remove(a)  # its picture was deleted
            elif k in first:
                del a["link"]
            elif k:
                first.add(k)


# ---------- ops ----------

def source(src: str) -> str:
    p = Path(src)
    if not p.is_file():
        raise EditError(f"file not found: {src}")
    return str(p.resolve())


def good_speed(v) -> float:
    v = float(v)
    if not 0.1 <= v <= 10:
        raise EditError("speed must be between 0.1 (10%) and 10 (1000%)")
    return round(v, 6)


def push(e: dict, t: dict, after: float, d: float, skip: dict | None = None) -> None:
    """Move every clip of a track that starts at or after `after` by `d` seconds."""
    for o in t["clips"]:
        if o is not skip and o["start"] >= after - 1e-6:
            o["start"], o["end"] = snap(e, o["start"] + d), snap(e, o["end"] + d)


def beside(t: dict, c: dict) -> tuple[dict | None, dict | None]:
    """The clips that touch this one, before and after."""
    return (next((o for o in t["clips"] if abs(o["end"] - c["start"]) < 1e-3), None),
            next((o for o in t["clips"] if abs(o["start"] - c["end"]) < 1e-3), None))


def set_start(e: dict, c: dict, s: float) -> None:
    """Trim or open the head; the rest of the clip keeps its place."""
    s = snap(e, s)
    if c.get("mdur"):
        c["in"] = round(src_at(c, s), 4)
    c["start"] = s


def op_add(cut, e, _, k):
    t = track(e, k["track"])
    editable(t)
    src = source(k["src"])
    s, mdur, inn, v = snap(e, k["start"]), media_dur(src), float(k.get("in", 0)), good_speed(k.get("speed", 1))
    end = k.get("end") or s + float(k.get("dur") or ((mdur - inn) / v if mdur else 3))
    c = {"id": k.get("id") or new_id(e), "start": s, "end": snap(e, end), "src": src, "in": inn, "mdur": mdur,
         "label": k.get("label") or Path(src).stem, "enabled": True, "note": "", "gain": float(k.get("gain", 0)), "audio": False}
    if v != 1 and mdur:
        c["speed"] = v
    fits(c)
    t["clips"].append(c)
    carve(e, t, c)
    if t["kind"] == "video" and boolean(k.get("audio", 1)) and has_sound(src):
        sync(e)  # what this clip covered takes its sound along first, which frees the audio track
        tie(e, c, c["gain"])


def op_move(cut, e, cid, k):
    t, c = find(e, cid)
    if lead(e, cid) != cid:  # a linked sound: change its own track here, its time with the picture
        to = track(e, k.pop("track", t["id"]))
        editable(to)
        if to["kind"] != "audio":
            raise EditError("cannot move between video and audio tracks")
        if "start" in k:
            op_move(cut, e, lead(e, cid), {"start": k["start"]})
        if to is not t:
            c.update({f: find(e, lead(e, cid))[1][f] for f in ("start", "end")})
            t["clips"].remove(c)
            to["clips"].append(c)
            carve(e, to, c)
        return
    to = track(e, k.get("track", t["id"]))
    editable(to)
    if to["kind"] != t["kind"]:
        raise EditError("cannot move between video and audio tracks")
    d = c["end"] - c["start"]
    c["start"] = snap(e, k.get("start", c["start"]))
    c["end"] = snap(e, c["start"] + d)
    if to is not t:
        t["clips"].remove(c)
        to["clips"].append(c)
    carve(e, to, c)


def op_trim(cut, e, cid, k):
    t, c = find(e, cid)
    if "start" in k:
        set_start(e, c, k["start"])
    if "end" in k:
        c["end"] = snap(e, k["end"])
    fits(c)
    carve(e, t, c)


def op_stretch(cut, e, cid, k):
    """Same footage, faster or slower. By speed the clip grows at its end, up to the next clip (ripple=1 moves those)."""
    t, c = find(e, cid)
    if not c.get("mdur"):
        raise EditError(f"{cid} is a still picture: use trim to make it longer or shorter")
    was, span = c["end"], (c["end"] - c["start"]) * speed(c)
    if "speed" in k:
        v = good_speed(k["speed"])
        c["end"] = max(snap(e, c["start"] + 1 / e["fps"]), snap(e, c["start"] + span / v))
        if boolean(k.get("ripple", 0)):
            push(e, t, was, c["end"] - was, c)
        else:
            c["end"] = min([c["end"], *(o["start"] for o in t["clips"] if o["start"] >= was - 1e-6)])
    else:
        c["start"], c["end"] = snap(e, k.get("start", c["start"])), snap(e, k.get("end", c["end"]))
        if c["end"] <= c["start"]:
            raise EditError(f"{cid}: end must be after start")
        v = good_speed(span / (c["end"] - c["start"]))
    c["speed"] = v
    if v == 1:
        del c["speed"]
    fits(c)
    carve(e, t, c)


def op_ripple(cut, e, cid, k):
    """Trim one end; everything after it on the track moves along, so no gap opens and nothing is covered."""
    t, c = find(e, cid)
    was = c["end"]
    if "start" in k:  # the clip stays where it is and shows more or less of its beginning
        d = round((float(k["start"]) - c["start"]) * e["fps"]) / e["fps"]
        if c.get("mdur"):
            c["in"] = round(c["in"] + d * speed(c), 4)
        c["end"] = snap(e, c["end"] - d)
    if "end" in k:
        c["end"] = snap(e, k["end"])
    fits(c)
    push(e, t, was, c["end"] - was, c)


def op_roll(cut, e, cid, k):
    """Move the cut between two touching clips: one gets longer, the other shorter."""
    t, c = find(e, cid)
    a, b = beside(t, c)
    if "start" in k:
        a, b, at = a, c, k["start"]
    else:
        a, b, at = c, b, k["end"]
    if not a or not b:
        raise EditError(f"{cid}: no clip touches it there, so there is no cut to roll")
    set_start(e, b, at)
    a["end"] = b["start"]
    fits(a)
    fits(b)


def op_slide(cut, e, cid, k):
    """Move a clip between its neighbours: they give and take the time, the clip itself does not change."""
    t, c = find(e, cid)
    a, b = beside(t, c)
    d = c["end"] - c["start"]
    c["start"] = snap(e, k["start"])
    c["end"] = snap(e, c["start"] + d)
    if a:
        a["end"] = c["start"]
        fits(a)
    if b:
        set_start(e, b, c["end"])
        fits(b)
    carve(e, t, c)


def op_shift(cut, e, ids, k):
    """Move several clips and captions together."""
    ids, d = list(dict.fromkeys(lead(e, i) for i in ids.split())), float(k["by"])
    caps = [c for c in e["captions"] if c["id"] in ids]
    clips = [find(e, i) for i in ids if i not in {c["id"] for c in caps}]
    both = [*caps, *(c for _, c in clips)]
    if not both:
        raise EditError("nothing to move")
    d = max(d, -min(c["start"] for c in both))
    for c in both:
        c["start"], c["end"] = snap(e, c["start"] + d), snap(e, c["end"] + d)
    for t, c in clips:
        carve(e, t, c)
    for c in caps:
        cap_ok(e, c)


def op_copy(cut, e, cid, k):
    t, c = find(e, cid, write=False)
    to = track(e, k.get("track", t["id"]))
    editable(to)
    if to["kind"] != t["kind"]:
        raise EditError("cannot copy between video and audio tracks")
    s = snap(e, k["start"])
    new = dict(c, id=k.get("id") or new_id(e), start=s, end=snap(e, s + c["end"] - c["start"]))
    to["clips"].append(new)
    carve(e, to, new)


def op_slip(cut, e, cid, k):
    _, c = find(e, cid)
    c["in"] = round(float(k["in"]), 4)
    fits(c)


def op_split(cut, e, cid, k):
    t, c = find(e, cid)
    at = snap(e, k["at"])
    if not c["start"] < at < c["end"]:
        raise EditError(f"{cid} does not cover {at}s")
    t["clips"].append(dict(c, id=new_id(e), start=at, **{"in": round(src_at(c, at), 4)}))
    c["end"] = at


def op_del(cut, e, cid, k):
    t, c = find(e, cid)
    t["clips"].remove(c)
    if boolean(k.get("ripple", 0)):
        push(e, t, c["end"], c["start"] - c["end"])


def op_swap(cut, e, cid, k):
    t, c = find(e, cid)
    had = has_sound(c["src"]) if c.get("src") and Path(c["src"]).is_file() else False  # its sound was taken off on purpose
    c["src"] = source(k["src"])
    c.update(mdur=media_dur(c["src"]), label=k.get("label") or Path(c["src"]).stem, clip_id="", thumb="")
    c["in"] = float(k.get("in", 0))
    fits(c)
    if t["kind"] == "video":
        if not has_sound(c["src"]):
            unsound(e, c)
        elif not c.get("link") and not had:
            tie(e, c)


def op_set(cut, e, cid, k):
    t, c = find(e, cid)
    other = pairs(e).get(c.get("link"), {}).get("audio", (None, None))[1] if t["kind"] == "video" else None
    for key, v in k.items():
        if key == "enabled":
            c[key] = boolean(v)
            if other:
                other[key] = c[key]
        elif key == "audio":
            if t["kind"] != "video":
                raise EditError(f"{cid} is a sound already; turn it off with enabled=0")
            if not boolean(v):
                unsound(e, c)
            elif not other:
                if not has_sound(c["src"]):
                    raise EditError(f"{Path(c['src']).name} has no sound in it")
                tie(e, c, c.get("gain", 0.0))
        elif key == "gain":
            (other or c)[key] = float(v)
        elif key in ("label", "note"):
            c[key] = str(v)
        else:
            raise EditError(f"set cannot change '{key}'")


def op_place(cut, e, cid, k):
    t, c = find(e, cid)
    if t["kind"] != "video":
        raise EditError(f"{cid} is a sound; only pictures can be moved")
    shape = str(k.get("shape") or shape_of(e))
    if shape not in SHAPES and shape != shape_of(e):
        raise EditError(f"shape is one of {', '.join(SHAPES)}")
    now = (c.get("pos") or {}).get(shape, [.5, .5])
    at = [round(min(1.0, max(0.0, float(k.get(a, v)))), 4) for a, v in zip("xy", now)]
    pos = {**(c.get("pos") or {}), shape: at}  # a new dict: both halves of a split clip can hold the old one
    if at == [.5, .5]:
        del pos[shape]
    c.pop("pos", None)
    if pos:
        c["pos"] = pos


def op_unlink(cut, e, cid, k):
    """Set a video and its sound free of each other."""
    other = partner(e, cid)
    if not other:
        raise EditError(f"{cid} is not linked")
    for i in (cid, other):
        find(e, i)[1].pop("link")


def op_link(cut, e, ids, k):
    """Tie a video clip to its own sound again, and put them back in sync."""
    got = {t["kind"]: c for t, c in (find(e, i) for i in ids.split())}
    if len(got) != 2 or got["video"].get("src") != got["audio"].get("src"):
        raise EditError("link needs one video clip and one sound clip from the same file")
    got["video"]["link"] = got["audio"]["link"] = new_link(e)


def cap(e, cid) -> dict:
    c = next((c for c in e["captions"] if c["id"] == cid), None)
    if not c:
        raise EditError(f"no caption {cid}")
    return c


def cap_ok(e, c):
    if c["end"] <= c["start"]:
        raise EditError(f"caption {c['id']}: end must be after start")
    clash = next((o for o in e["captions"] if o is not c and o["start"] < c["end"] - 1e-6 and o["end"] > c["start"] + 1e-6), None)
    if clash:
        raise EditError(f"caption {c['id']} overlaps {clash['id']} ('{clash['text']}')")


def op_cap(cut, e, cid, k):
    c = cap(e, cid)
    if "text" in k:
        c["text"] = str(k["text"])
    for key in ("start", "end"):
        if key in k:
            c[key] = snap(e, k[key])
    cap_ok(e, c)


def op_capadd(cut, e, _, k):
    c = {"id": new_id(e, "t"), "start": snap(e, k["start"]), "end": snap(e, k["end"]), "text": str(k["text"])}
    e["captions"].append(c)
    cap_ok(e, c)


def op_capdel(cut, e, cid, k):
    e["captions"].remove(cap(e, cid))


def op_autocaps(cut, e, _, k):
    import starter as ST
    f = cut.proj / "01-analysis" / "vo" / "vo-words.json"
    if not f.exists():
        raise EditError("no word timings for the voice-over yet; run: python mastercut/transcribe.py <voice file> --ad <ad>")
    ws = [(w["w"], float(w["s"]), float(w["e"])) for w in ST.parse_words(json.loads(f.read_text(encoding="utf-8")))]
    if not ws:
        raise EditError("the VO word file is empty")
    e["captions"] = []
    for c in ST.chunk_captions(ws, [(0, len(ws) - 1)]):
        s, x = snap(e, c["start"]), snap(e, c["end"])
        if x > s:
            e["captions"].append({"id": f"t{len(e['captions']) + 1}", "start": s, "end": x, "text": c["text"]})


def op_style(cut, e, _, k):
    for key, v in k.items():
        if key not in STYLE:
            raise EditError(f"style has no '{key}'")
        e["style"][key] = boolean(v) if key == "show" else str(v) if key in ("color", "font") else float(v)


def op_track(cut, e, tid, k):
    t = track(e, tid)
    for key, v in k.items():
        if key == "gain":
            t[key] = float(v)
        elif key == "hidden" or (key == "locked" and not is_vo(t)):
            t[key] = boolean(v)
        else:
            raise EditError(f"track {tid} cannot change '{key}'")


def op_addtrack(cut, e, tid, k):
    if tid[:1] not in ("V", "A") or not tid[1:].isdigit() or any(t["id"] == tid for t in e["tracks"]):
        raise EditError("addtrack needs a new id like V5 or A3")
    kind = "video" if tid[0] == "V" else "audio"
    e["tracks"].append({"id": tid, "kind": kind, "brief": "", "locked": False, "hidden": False, "clips": [],
                        "gain": MUSIC_GAIN if kind == "audio" else 0.0})
    e["tracks"].sort(key=lambda t: (t["kind"] != "video", int(t["id"][1:])))


def has_vo(e: dict) -> bool:
    return any(is_vo(t) and t["clips"] for t in e["tracks"])


def cut_out(e: dict, s: float, x: float) -> None:
    """Empty a stretch of time on every track that is open. Linked sounds follow their pictures."""
    if x <= s:
        raise EditError("the end must be after the start")
    for t in e["tracks"]:
        if is_vo(t) or t["locked"]:
            continue
        for c in list(t["clips"]):
            if c["end"] <= s or c["start"] >= x or lead(e, c["id"]) != c["id"]:
                continue
            if c["end"] > x and c["start"] < s:
                t["clips"].append(dict(c, id=new_id(e), start=x, **{"in": round(src_at(c, x), 4)}))
                c["end"] = s
            elif c["end"] > x:
                c["in"], c["start"] = round(src_at(c, x), 4), x
            elif c["start"] < s:
                c["end"] = s
            else:
                t["clips"].remove(c)
    if not has_vo(e):  # captions belong to the voiceover, which stays
        e["captions"] = [c for c in e["captions"] if c["end"] <= s or c["start"] >= x]


def shift_all(e: dict, after: float, d: float) -> None:
    for t in e["tracks"]:
        if not is_vo(t) and not t["locked"]:
            push(e, t, after, d)
    if not has_vo(e):
        push(e, {"clips": e["captions"]}, after, d)
    for m in e.get("markers", []):
        if m["at"] >= after - 1e-6:
            m["at"] = snap(e, m["at"] + d)


def op_lift(cut, e, _, k):
    cut_out(e, snap(e, k["start"]), snap(e, k["end"]))


def op_extract(cut, e, _, k):
    s, x = snap(e, k["start"]), snap(e, k["end"])
    cut_out(e, s, x)
    shift_all(e, x, s - x)


def op_insert(cut, e, _, k):
    """Make room at a point on every open track, then add the clip there."""
    at = snap(e, k.pop("at"))
    add = {**k, "start": at}
    probe = trial({**e, "tracks": [{**t, "clips": []} for t in e["tracks"]]}, [("add", "", {**add, "audio": 0})])
    d = duration(probe) - at
    for t in e["tracks"]:
        if not is_vo(t) and not t["locked"]:
            for c in [c for c in t["clips"] if c["start"] < at < c["end"] and lead(e, c["id"]) == c["id"]]:
                op_split(cut, e, c["id"], {"at": at})
    sync(e)
    shift_all(e, at, d)
    op_add(cut, e, "", add)


def op_mark(cut, e, mid, k):
    """A new marker, or new text or time for one that is there."""
    ms = e.setdefault("markers", [])
    m = next((m for m in ms if m["id"] == mid), None)
    if mid and not m:
        raise EditError(f"no marker {mid}")
    if not m:
        n = 1 + max((int(m["id"][1:]) for m in ms), default=0)
        m = {"id": f"m{n}", "at": snap(e, k["at"]), "text": ""}
        ms.append(m)
    if "at" in k:
        m["at"] = snap(e, k["at"])
    m["text"] = str(k.get("text", m["text"]))
    ms.sort(key=lambda m: m["at"])


def op_unmark(cut, e, mid, k):
    left = [m for m in e.get("markers", []) if m["id"] != mid]
    if mid != "all" and len(left) == len(e.get("markers", [])):
        raise EditError(f"no marker {mid}")
    e["markers"] = [] if mid == "all" else left


def op_inout(cut, e, _, k):
    """In and out points [in, out]; either can be None."""
    if not k:
        e["inout"] = [None, None]
        return
    io = list(e.get("inout") or [None, None])
    for i, n in enumerate(("in", "out")):
        if n in k:
            io[i] = snap(e, k[n])
    if None not in io and io[1] <= io[0]:  # like Premiere: the one just set wins
        io[1 if "in" in k else 0] = None
    e["inout"] = io


def span(e: dict) -> tuple[float, float]:
    """The stretch between the in and out points, or the whole cut."""
    a, b = e.get("inout") or (None, None)
    end = duration(e)
    a, b = min(a or 0.0, end), min(end if b is None else b, end)
    return (a, b) if b > a else (0.0, end)


OPS = {n[3:]: f for n, f in list(globals().items()) if n.startswith("op_")}


def parse_ops(text: str) -> list[tuple[str, str, dict]]:
    lex = shlex.shlex(text, posix=True, punctuation_chars=";")
    lex.whitespace_split = True
    lex.escape = lex.commenters = ""  # Windows paths and # stay as typed
    ops, cur = [], []
    for tok in [*lex, ";"]:
        if set(tok) == {";"}:
            if cur:
                kw = dict(a.split("=", 1) for a in cur[1:] if "=" in a)
                ids = [a for a in cur[1:] if "=" not in a]
                if len(ids) > 1:
                    raise EditError(f"'{' '.join(cur)}': put quotes around text with spaces")
                ops.append((cur[0], ids[0] if ids else "", kw))
            cur = []
        else:
            cur.append(tok)
    if not ops:
        raise EditError("no edits given")
    return ops


# ---------- export ----------

def shape_of(e: dict) -> str:
    """The name of the edit's shape, or WxH when it is none of the known ones."""
    return next((n for n, (w, h) in SHAPES.items() if abs(e["width"] / e["height"] - w / h) < .01), f"{e['width']}x{e['height']}")


def shaped(e: dict, shape: str) -> dict:
    """The same edit in another shape. The clips are shared, so only read from it."""
    if not shape or shape == shape_of(e):
        return e
    if shape not in SHAPES:
        raise EditError(f"shape is one of {', '.join(SHAPES)}")
    (w, h), side = SHAPES[shape], min(e["width"], e["height"])
    return {**e, "width": side, "height": round(side * h / w / 2) * 2}


def place(e: dict, c: dict | None) -> tuple[float, float]:
    """Which part of a clip's picture stays when it is cut to this shape: 0 is left or top, 1 is right or bottom."""
    x, y = ((c or {}).get("pos") or {}).get(shape_of(e), (.5, .5))
    return x, y


def segments(e: dict) -> list[tuple[int, int, dict | None]]:
    """(first frame, end frame, clip) for the whole cut: the top visible clip wins, None = black."""
    fps = e["fps"]
    n = round(duration(e) * fps)
    vis = [[c for c in t["clips"] if c["enabled"] and c.get("src")] for t in reversed(e["tracks"])
           if t["kind"] == "video" and not t["hidden"]]
    cuts = sorted({0, n} | {round(c[k] * fps) for cs in vis for c in cs for k in ("start", "end")})
    out: list = []
    for a, b in zip(cuts, cuts[1:]):
        top = next((c for cs in vis for c in cs if round(c["start"] * fps) <= a < round(c["end"] * fps)), None)
        if out and out[-1][2] is top:
            out[-1] = (out[-1][0], b, top)
        else:
            out.append((a, b, top))
    return out


def ass_time(t: float) -> str:
    cs = round(t * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def ass(e: dict, a: float, b: float) -> str:
    """Captions of [a, b) as an ASS file that starts at 0; '' when there are none."""
    st, W, H = e["style"], e["width"], e["height"]
    caps = [c for c in e["captions"] if c["start"] < b - 1e-6 and c["end"] > a + 1e-6] if st["show"] else []
    if not caps:
        return ""
    r, g, bl = (st["color"].lstrip("#")[i:i + 2] for i in (0, 2, 4))
    head = (f"[Script Info]\nPlayResX: {W}\nPlayResY: {H}\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
            "Format: Name,Fontname,Fontsize,PrimaryColour,OutlineColour,BackColour,Bold,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
            f"Style: c,{st['font']},{st['size'] * W / 1080:.1f},&H00{bl}{g}{r},&H00000000,&H80000000,0,1,{st['outline'] * W / 1080:.1f},0,5,40,40,0,1\n\n"
            "[Events]\nFormat: Layer,Start,End,Style,Text\n")
    half = 0.5 / e["fps"]  # cue edges sit between frames, so rounding never flips a frame
    for c in caps:
        txt = c["text"].replace("{", "(").replace("}", ")").replace("\n", "\\N")
        s, x = max(0.0, c["start"] - a - half), max(0.0, min(c["end"], b) - a - half)
        head += f"Dialogue: 0,{ass_time(s)},{ass_time(x)},c,{{\\pos({W / 2:.0f},{st['y'] * H:.0f})}}{txt}\n"
    return head


def encoder() -> list:
    global _ENC
    if _ENC is None:
        ok = run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=320x320:d=0.1", "-c:v", "h264_nvenc", "-f", "null", "-"]).returncode == 0
        _ENC = (["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "19", "-b:v", "0", "-maxrate", "40M", "-bufsize", "80M"]
                if ok else ["-c:v", "libx264", "-preset", "medium", "-crf", "17"])
    return _ENC


_ENC: list | None = None


def picture_args(e: dict, clip: dict | None, at: float, frames: int, cap_file: str) -> list:
    """ffmpeg input and filters for `frames` frames of one clip, from timeline second `at`."""
    W, H, fps = e["width"], e["height"], e["fps"]
    d = frames / fps
    if clip is None:
        inp = ["-f", "lavfi", "-i", f"color=black:s={W}x{H}:r={fps}:d={d + 1}"]
    elif Path(clip["src"]).suffix.lower() in IMAGES:
        inp = ["-loop", "1", "-framerate", str(fps), "-t", f"{d + 1}", "-i", clip["src"]]
    else:
        inp = ["-ss", f"{src_at(clip, at):.4f}", "-t", f"{(d + 1) * speed(clip)}", "-i", clip["src"]]
    pace = f"setpts=PTS/{speed(clip)}," if clip and speed(clip) != 1 else ""
    x, y = place(e, clip)
    at_xy = "" if (x, y) == (.5, .5) else f":(iw-ow)*{x}:(ih-oh)*{y}"
    vf = (f"{pace}fps={fps},scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H}{at_xy},setsar=1,"
          "tpad=stop_mode=clone:stop_duration=1,format=yuv420p")
    return [*inp, "-an", "-vf", vf + (f",ass={cap_file}" if cap_file else ""), "-frames:v", str(frames)]


def stamp(p: str) -> list:
    st = os.stat(p)
    return [p, st.st_size, st.st_mtime_ns]


def key(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:20]


def check_media(e: dict) -> None:
    gone = sorted({c["src"] for t in e["tracks"] if not t["hidden"] for c in t["clips"]
                   if c["enabled"] and c.get("src") and not Path(c["src"]).is_file()})
    if gone:
        raise EditError("missing media:\n  " + "\n  ".join(gone))


def render_segment(cut: Cut, e: dict, seg: tuple) -> Path:
    a, b, clip = seg
    at = a / e["fps"]
    subs = ass(e, at, b / e["fps"])
    src = [stamp(clip["src"]), round(src_at(clip, at), 4)] if clip else None
    if clip and speed(clip) != 1:  # only then, so parts made before speeds existed stay good
        src.append(speed(clip))
    if place(e, clip) != (.5, .5):
        src.append(["pos", *place(e, clip)])
    k = key(src, b - a, e["width"], e["height"], e["fps"], subs, encoder())
    out = cut.cache / f"v_{k}.mp4"
    if out.exists():
        os.utime(out)
        return out
    capf = ""
    if subs:
        capf = f"c_{k}.ass"
        (cut.cache / capf).write_text(subs, encoding="utf-8")
    tmp = cut.cache / f"v_{k}.part.mp4"
    r = run(["ffmpeg", "-y", "-v", "error", *picture_args(e, clip, at, b - a, capf), *encoder(), "-bf", "0", "-g", str(e["fps"]),
             "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
             "-video_track_timescale", str(e["fps"] * 512), tmp], cwd=cut.cache)  # relative .ass path: no filter escaping
    if capf:
        (cut.cache / capf).unlink(missing_ok=True)
    if r.returncode:
        raise EditError(f"{clip['id'] if clip else 'black'} at {at:.2f}s: {r.stderr.strip()[-500:]}")
    tmp.replace(out)
    return out


def mix(cut: Cut, e: dict) -> Path:
    """The finished sound as a 48 kHz WAV; the window plays this same file, so preview and export match."""
    import starter as ST
    cut.cache.mkdir(parents=True, exist_ok=True)
    dur, parts = duration(e), []
    for t in e["tracks"]:
        if t["hidden"]:
            continue
        for c in t["clips"]:
            if not c["enabled"] or not c.get("src") or (t["kind"] == "video" and not c["audio"]):
                continue
            src = c["src"]
            if is_vo(t):
                src = str(ST.ensure_normalized_vo(cut.proj, Path(src)))
            parts.append([src, c["in"], c["start"], c["end"], t["gain"] + c["gain"], is_vo(t), *([speed(c)] if speed(c) != 1 else [])])
    out = cut.cache / f"a_{key([[stamp(p[0]), *p[1:]] for p in parts], dur)}.wav"
    if out.exists():
        os.utime(out)
        return out
    inp, fl = ["-f", "lavfi", "-t", f"{dur}", "-i", "anullsrc=r=48000:cl=stereo"], []
    for i, (src, inn, s, x, gain, voice, *v) in enumerate(parts, 1):
        d, v, pace = x - s, v[0] if v else 1.0, ""
        inp += ["-ss", f"{inn}", "-t", f"{d * v}", "-i", src]
        while v != 1:  # the pitch stays; steps of at most 2x keep it clean
            step = max(0.5, min(2.0, v))
            pace += f",atempo={step}"
            v = round(v / step, 6)
        fade = "" if voice else f",afade=t=in:d=0.02,afade=t=out:st={max(0, d - 0.3):.3f}:d=0.3"
        fl.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo{pace},volume={gain}dB{fade},adelay={round(s * 1000)}:all=1[a{i}]")
    labels = "".join(f"[a{i}]" for i in range(1, len(parts) + 1))
    fl.append(f"[0:a]{labels}amix=inputs={len(parts) + 1}:normalize=0:duration=first,alimiter=limit=0.89:level=0[o]")
    tmp = out.with_suffix(f".{os.getpid()}-{threading.get_ident()}.part.wav")  # two renders of one mix must not share a file
    try:
        ffmpeg(*inp, "-filter_complex", ";".join(fl), "-map", "[o]", "-t", f"{dur}", "-c:a", "pcm_s16le", tmp)
        try:
            tmp.replace(out)
        except PermissionError:  # the same mix, finished by someone else and being read right now
            if not out.exists():
                raise
    finally:
        tmp.unlink(missing_ok=True)
    return out


def export(cut: Cut, out: Path, progress=lambda done, total: None, part: tuple[float, float] | None = None, small: bool = False,
           shape: str = "") -> dict:
    """The finished video, or only `part` of it (seconds). small: half size, for sending around. shape: 9:16, 4:5 or 1:1."""
    e = shaped(cut.load(), shape)
    check_media(e)
    segs = segments(e)
    if not segs:
        raise EditError("the timeline is empty")
    a, b = (round(x * e["fps"]) for x in part) if part else (0, segs[-1][1])
    segs = [(max(a, s), min(b, x), c) for s, x, c in segs if s < b and x > a]
    if not segs:
        raise EditError("there is nothing in that part")
    cut.cache.mkdir(parents=True, exist_ok=True)
    encoder()
    t0, done = time.time(), 0
    have = set(cut.cache.glob("v_*.mp4"))
    with ThreadPoolExecutor(3) as ex:  # 3 at once keeps the PC usable and stays under the NVENC session limit
        sound = ex.submit(mix, cut, e)
        files = []
        for f in ex.map(lambda s: render_segment(cut, e, s), segs):
            files.append(f)
            done += 1
            progress(done, len(segs))
        wav = sound.result()
    lst = cut.cache / f"concat_{os.getpid()}_{threading.get_ident()}.txt"
    lst.write_text("".join(f"file '{f.name}'\n" for f in files), encoding="utf-8")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part.mp4")
    look = ["-vf", "scale='max(160,trunc(iw/4)*2)':-2", *encoder()] if small else ["-c:v", "copy"]
    try:
        ffmpeg("-f", "concat", "-safe", "0", "-i", lst, "-ss", f"{a / e['fps']}", "-t", f"{(b - a) / e['fps']}", "-i", wav, "-map", "0:v", "-map", "1:a", *look, "-c:a", "aac",
               "-b:a", "256k", "-movflags", "+faststart", tmp)
    finally:
        lst.unlink(missing_ok=True)
    tmp.replace(out)
    old = sorted(cut.cache.glob("[va]_*.*"), key=lambda p: p.stat().st_mtime, reverse=True)
    for f in old[600:]:
        f.unlink(missing_ok=True)
    return {"file": str(out), "rev": e["rev"], "seconds": round((b - a) / e["fps"], 3), "frames": b - a, "parts": len(segs),
            "from_cache": sum(f in have for f in files), "took": round(time.time() - t0, 1)}


def frame(cut: Cut, t: float, out: Path, shape: str = "") -> Path:
    e = shaped(cut.load(), shape)
    f = int(t * e["fps"] + 1e-6)
    seg = next((s for s in segments(e) if s[0] <= f < s[1]), None)
    if not seg:
        raise EditError(f"{t}s is past the end")
    cut.cache.mkdir(parents=True, exist_ok=True)
    capf, at = f"frame_{os.getpid()}.ass", f / e["fps"]
    subs = ass(e, at, (f + 1) / e["fps"])
    (cut.cache / capf).write_text(subs, encoding="utf-8")
    r = run(["ffmpeg", "-y", "-v", "error", *picture_args(e, seg[2], at, 1, capf if subs else ""), "-update", "1", out.resolve()], cwd=cut.cache)
    (cut.cache / capf).unlink(missing_ok=True)
    if r.returncode:
        raise EditError(r.stderr.strip()[-500:])
    return out


# ---------- command line ----------

def show(e: dict, only: str | None = None) -> str:
    out = [f"rev {e['rev']} · {e['width']}x{e['height']} · {e['fps']} fps · {duration(e):.2f}s" + (" · LOCKED" if e.get("locked") else "")]
    io = e.get("inout") or [None, None]
    if io != [None, None]:
        out.append("in {} out {}".format(*("-" if x is None else f"{x:.2f}" for x in io)))
    out += [f"marker {m['id']} {m['at']:.2f} {m['text']}".rstrip() for m in e.get("markers", [])]
    for t in e["tracks"]:
        if only and t["id"] != only:
            continue
        flags = "".join(f" {f}" for f in ("locked", "hidden") if t[f]) + (f" {t['gain']:g}dB" if t["gain"] else "")
        out.append(f"{t['id']}{flags}" + ("" if t["clips"] else " (empty)"))
        for c in t["clips"]:
            out.append(f"  {c['id']} {c['start']:.2f}-{c['end']:.2f} in {c['in']:.2f}{f" {speed(c):.0%}" if speed(c) != 1 else ""} {c.get('label', '')[:44]}{f" [{c['link']}]" if c.get('link') else ""}" + ("" if c["enabled"] else " OFF"))
    if not only or only == "caps":
        out.append(f"captions: {len(e['captions'])}" + ("" if only else " (list them with: show caps)"))
        if only:
            out += [f"  {c['id']} {c['start']:.2f}-{c['end']:.2f} {c['text']}" for c in e["captions"]]
    return "\n".join(out)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ref")
    ap.add_argument("cmd", choices=["show", "do", "undo", "redo", "frame", "export", "notes", "seq", "bin", "approve", "check"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--seq", default="", help="the sequence to work on (default: the one open in MasterCut)")
    ap.add_argument("--shape", default="", help="export and frame: 9:16, 4:5 or 1:1 (default: the shape of the edit)")
    a = ap.parse_args()
    import studio_project as SP
    import ticket as TK
    pr = SP.Project(TK.folder(a.ref))
    arg = a.args[0] if a.args else None
    try:
        cut = pr.cut(a.seq)
        if a.cmd in ("seq", "bin", "approve"):
            print(getattr(SP, f"cmd_{a.cmd}")(pr, a.args))
        elif a.cmd == "show":
            if len(pr.sequences()) > 1:
                print(pr.seq(cut.seq)["label"])
            print(show(cut.load(), arg))
        elif a.cmd == "do":
            e = cut.apply(parse_ops(arg or sys.stdin.read()))
            print(f"done, rev {e['rev']}, {duration(e):.2f}s" + (f" ({pr.seq(cut.seq)['label']})" if len(pr.sequences()) > 1 else ""))
        elif a.cmd in ("undo", "redo"):
            print(f"{a.cmd} ok, rev {cut.step(-1 if a.cmd == 'undo' else 1)['rev']}")
        elif a.cmd == "notes":
            print(notes(cut.proj))
        elif a.cmd == "frame":
            print(frame(cut, float(arg or 0), Path(a.args[1]) if len(a.args) > 1 else cut.cache / "frame.jpg", a.shape))
        elif a.cmd == "check":
            import ad_check
            print(ad_check.report(ad_check.check(pr, cut)))
        else:
            out = Path(arg) if arg else pr.export_file(cut.seq)
            if a.shape and not arg:
                out = out.with_stem(f"{out.stem}_{a.shape.replace(':', 'x')}")
            print(json.dumps(export(cut, out, shape=a.shape)))
    except EditError as x:
        sys.exit(f"error: {x}")


if __name__ == "__main__":
    main()
