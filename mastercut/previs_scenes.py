#!/usr/bin/env python
"""The clay previs scenes of an ad: which shots each one covers, its versions, and making or changing one in the background.

    python mastercut/previs_scenes.py <ref>                                  # list the scenes
    python mastercut/previs_scenes.py <ref> link T02 3A,3B                   # which storyboard shots a scene covers
    python mastercut/previs_scenes.py <ref> make 1A,2A [--start couch] [--models husky,mug] [--notes "..."]
    python mastercut/previs_scenes.py <ref> change T02 "slower push in"      # keeps the old one as a version
    python mastercut/previs_scenes.py <ref> use T02 v1                       # go back to a version
    python mastercut/previs_scenes.py <ref> stop T02 | hide T02 | unhide T02 | place T02

MasterCut's Storyboard page uses these same functions. A job is a process of its own, so it goes on
when MasterCut is closed. It runs your own scene maker, a script named in MASTERCUT_3D_MAKER (docs/3d-maker.md); without one
the scenes that are there can still be watched, approved and placed. Its state is job.json in the
scene's folder; job.lock, held open by the job, says whether it is really running.
"""
from __future__ import annotations

import argparse
import json
import msvcrt
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import edit_core as EC

LIB = HERE / "previs_library"  # optional: a library of 3D models and rooms


def maker() -> str:
    """The script that writes and draws the scenes, if there is one (docs/3d-maker.md)."""
    return os.environ.get("MASTERCUT_3D_MAKER", "")

KEEP = ("scene.cpp", "previs.mp4", "previs_review.mp4", "previs_sheet.png", "check_sheet.png", "shots.json", "times.json", "look.txt")
MAX_JOBS = 3
GRACE = 20  # seconds a new job gets to take its lock


class ScenesError(ValueError):
    pass


def folder(proj: Path) -> Path:
    return proj / "05-storyboard" / "previs_cpp"


def read(p: Path, default):
    for _ in range(20):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except PermissionError:  # Windows: another process is replacing the file right now
            time.sleep(.01)
        except (OSError, ValueError):
            break
    return default


def board(proj: Path) -> list[dict]:
    """The storyboard's shots, each with its number `n` and its `start` in the ad."""
    j = read(EC.board_file(proj), {})
    out, t = [], 0.0
    for i, s in enumerate([s for sc in j.get("scenes", []) for s in sc.get("shots", [])] or j.get("shots") or [], 1):
        out.append({**s, "n": str(s.get("n") or s.get("id") or i), "start": round(t, 2)})
        t += float(s.get("dur") or s.get("duration") or 2)
    return out


# ---------- what is there ----------

def meta(proj: Path) -> dict:
    """{scene: {shots: [...], hidden: bool}}: only what somebody set by hand."""
    return read(proj / "05-storyboard" / "previs_scenes.json", {})


def set_meta(proj: Path, name: str, **kw) -> None:
    m = meta(proj)
    m[name] = {**m.get(name, {}), **kw}
    EC.Cut._write(proj / "05-storyboard" / "previs_scenes.json", m)


def link(proj: Path, name: str, shots: list[str]) -> None:
    there(proj, name)
    order = [s["n"] for s in board(proj)]
    bad = [x for x in shots if x not in order]
    if bad:
        raise ScenesError(f"no shot {', '.join(bad)} on the storyboard; there are: {', '.join(order)}")
    set_meta(proj, name, shots=[x for x in order if x in shots])


def there(proj: Path, name: str) -> Path:
    d = folder(proj) / name
    if not name or Path(name).name != name or not d.is_dir():
        raise ScenesError(f"no previs called {name!r}")
    return d


def versions(d: Path) -> list[Path]:
    return sorted((v for v in d.glob("v[0-9]*") if v.name[1:].isdigit() and (v / "previs.mp4").is_file()), key=lambda v: int(v.name[1:]))


def times(d: Path) -> list[dict]:
    """The shots inside the video: {id, start, end, action}."""
    asked = read(d / "shots.json", [])
    real, clip = d / "times.json", d / "previs.mp4"
    if real.exists() and clip.exists() and real.stat().st_mtime >= clip.stat().st_mtime - 1:
        say = {s["id"]: s.get("action") for s in asked}
        return [{**s, "action": say.get(s["id"]) or s.get("label", "")} for s in read(real, [])]
    return asked


def scenes(proj: Path, hidden: bool = False) -> list[dict]:
    root, m, order = folder(proj), meta(proj), [s["n"] for s in board(proj)]
    out = []
    for d in root.iterdir() if root.is_dir() else ():
        own = m.get(d.name, {})
        job = job_state(d) if d.is_dir() else {}
        if not d.is_dir() or not (job or (d / "scene.cpp").exists() or (d / "previs.mp4").exists()) or (own.get("hidden") and not hidden):
            continue
        shots = own.get("shots")
        if shots is None:
            shots = [s["id"] for s in read(d / "shots.json", []) if s["id"] in order]
        shots = [x for x in shots if x in order]
        clip = d / "previs.mp4"
        out.append({"name": d.name, "dir": d, "video": str(clip) if clip.is_file() else "", "shots": shots, "job": job,
                    "stamp": clip.stat().st_mtime if clip.is_file() else 0.0, "hidden": bool(own.get("hidden"))})
    out.sort(key=lambda s: (order.index(s["shots"][0]) if s["shots"] else len(order), s["name"].lower()))
    return out


def by_shot(proj: Path) -> dict[str, dict]:
    """{shot: its newest scene that has a video}."""
    out: dict = {}
    for s in sorted(scenes(proj), key=lambda s: s["stamp"]):
        if s["video"]:
            out.update({n: s for n in s["shots"]})
    return out


def library() -> tuple[list[dict], list[dict]]:
    """(starting scenes, models), each {name, about, pic}, read from the library's own manual."""
    try:
        text = (LIB / "CATALOG.md").read_text(encoding="utf-8")
    except OSError:
        return [], []
    part, starts, models = "", [], []
    for line in text.splitlines():
        if line.startswith("## "):
            part = line[3:].split(":")[0].strip().lower()
        m = re.match(r"- `(\w+)`([^:]*): (.*)", line)
        if m and part == "templates":
            pics = sorted((LIB / "build/templates" / m[1]).glob("*.png"))
            starts.append({"name": m[1], "about": m[3], "pic": str(pics[0]) if pics else ""})
        elif m and part == "assets":
            pic = LIB / "build/frames" / f"{m[1]}.png"
            models.append({"name": m[1], "about": re.sub(r"^model: |\s*Clips: .*$", "", m[3]), "pic": str(pic) if pic.is_file() else ""})
    return starts, models


# ---------- versions ----------

def snapshot(d: Path) -> Path | None:
    """Keep the scene as it is now in the next vN folder."""
    if not (d / "previs.mp4").exists() and not (d / "scene.cpp").exists():
        return None
    v = d / f"v{max([int(x.name[1:]) for x in d.glob('v[0-9]*') if x.name[1:].isdigit()], default=0) + 1}"
    v.mkdir()
    for n in KEEP:
        if (d / n).exists():
            shutil.copy2(d / n, v / n)
    return v


def restore(d: Path, v: Path) -> None:
    for n in KEEP:
        if (v / n).exists():
            shutil.copy2(v / n, d / n)
        elif n != "shots.json":  # older versions kept no shot list
            (d / n).unlink(missing_ok=True)


def use(proj: Path, name: str, version: str) -> None:
    d = there(proj, name)
    v = d / version
    if v not in versions(d):
        raise ScenesError(f"{name} has no version {version}")
    if job_state(d).get("state") == "running":
        raise ScenesError(f"{name} is being changed right now")
    snapshot(d)
    restore(d, v)


# ---------- jobs ----------

def locked(d: Path) -> bool:
    try:
        with open(d / "job.lock", "r+b") as f:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def save_job(d: Path, **kw) -> dict:
    j = {**read(d / "job.json", {}), **kw}
    EC.Cut._write(d / "job.json", j)
    return j


def job_state(d: Path) -> dict:
    """{} or {state: running|failed|done, what: make|change, step, message, started, ...}."""
    j = read(d / "job.json", {})
    if j.get("state") == "running" and time.time() - j.get("started", 0) > GRACE and not locked(d):
        if read(d / "job.json", {}).get("state") != "running":  # it ended between the two looks
            return read(d / "job.json", {})
        put_back(d, j)
        return save_job(d, state="failed", message="It stopped before it was done.")
    return j


def put_back(d: Path, j: dict) -> None:
    """After a change that failed: the version from before it is the scene again."""
    v = d / j["kept"] if j.get("kept") else None
    if v and v.is_dir():
        restore(d, v)
        shutil.rmtree(v)  # the copy this job made; the same files are back in the scene


def start(proj: Path, name: str, what: str, args: list[str], **kw) -> dict:
    root = folder(proj)
    busy = [j for j in root.parents[3].glob("projects/*/05-storyboard/previs_cpp/*/job.json") if job_state(j.parent).get("state") == "running"]
    if len(busy) >= MAX_JOBS:
        raise ScenesError(f"{MAX_JOBS} previs are already being made. Wait for one to finish")
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "job.lock").touch()
    (d / "job.json").unlink(missing_ok=True)
    j = save_job(d, state="running", what=what, step="Building the scene" if what == "make" else "Making the change",
                 args=args, started=time.time(), pid=0, message="", **{"kept": "", **kw})
    with open(d / "job.log", "w", encoding="utf-8") as log:  # python.exe, not pythonw: the tools it runs need real output
        subprocess.Popen([str(Path(sys.executable).with_name("python.exe")), str(Path(__file__).resolve()), "_job", str(d)], stdin=subprocess.DEVNULL,
                         stdout=log, stderr=subprocess.STDOUT, cwd=str(HERE.parent),
                         env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}, creationflags=EC.NO_WINDOW)
    return j


def make(proj: Path, shots: list[str], notes: str = "", start_from: str = "", models: list[str] = ()) -> str:
    """Start a new previs of these shots; returns its name."""
    order = [s["n"] for s in board(proj)]
    if not shots or any(x not in order for x in shots):
        raise ScenesError("pick at least one shot from the storyboard")
    shots = [x for x in order if x in shots]
    base = re.sub(r"[^\w-]+", "_", shots[0] if len(shots) == 1 else f"{shots[0]}-{shots[-1]}")
    name, i = base, 1
    while (folder(proj) / name).exists():
        i += 1
        name = f"{base}-take{i}"
    say = " ".join(x for x in (notes.strip(), f"Use these library models: {', '.join(models)}." if models else "") if x)
    args = ["plan", str(proj), f"--name={name}", f"--shots={','.join(shots)}"]
    args += [f"--template={start_from}"] if start_from else []
    args += [f"--notes={say}"] if say else []
    start(proj, name, "make", args, notes=notes.strip())
    set_meta(proj, name, shots=shots, hidden=False)
    return name


def change(proj: Path, name: str, notes: str, version: str = "") -> None:
    """Make the next version from the newest one, or from an older one (its vN folder name)."""
    d = there(proj, name)
    if not notes.strip():
        raise ScenesError("write what should change first")
    if not (d / "scene.cpp").exists():
        raise ScenesError(f"{name} has no 3D scene to change, only a video")
    if job_state(d).get("state") == "running":
        raise ScenesError(f"{name} is already being changed")
    kept = ""
    if version:
        if d / version not in versions(d):
            raise ScenesError(f"{name} has no version {version}")
        now = snapshot(d)
        kept = now.name if now else ""
        restore(d, d / version)
    try:
        start(proj, name, "change", ["change", f"--name={name}", "--", str(proj), notes.strip()], notes=notes.strip(), kept=kept)
    except ScenesError:
        put_back(d, {"kept": kept})
        raise


def again(proj: Path, name: str) -> None:
    """Run the last job once more."""
    d = there(proj, name)
    j = job_state(d)
    if j.get("state") != "failed":
        raise ScenesError("there is nothing to try again")
    args = j["args"] + (["--force"] if j["what"] == "make" and "--force" not in j["args"] else [])
    start(proj, name, j["what"], args, notes=j.get("notes", ""))


def stop(proj: Path, name: str) -> None:
    d = there(proj, name)
    j = job_state(d)
    if j.get("state") != "running":
        return
    if not j.get("pid") or not locked(d):
        raise ScenesError("it is just starting; try again in a moment")
    subprocess.run(["taskkill", "/PID", str(j["pid"]), "/T", "/F"], capture_output=True, creationflags=EC.NO_WINDOW)
    for _ in range(100):
        if not locked(d):
            break
        time.sleep(0.05)
    j = read(d / "job.json", {})
    if j.get("state") == "running":
        put_back(d, j)
        save_job(d, state="failed", message="Stopped by you.")


def why(log: str) -> str:
    """The reason a job failed, in one plain line."""
    low = log.lower()
    if re.search(r"quota|rate.?limit|resource_exhausted|\b429\b", low):
        return "The scene maker's allowance is used up for now. Try again later."
    if re.search(r"not logged in|sign.?in|unauthenticated|\b401\b", low):
        return "The scene maker is signed out. Sign in there, then try again."
    if "not compile" in low:
        return "The scene had a mistake in it. Try again, or say it more simply."
    if "timeout" in low or "timed out" in low:
        return "It took too long. Try again, or ask for less at once."
    m = re.findall(r"error: (.+)", log)
    lines = [x for x in log.splitlines() if x.strip()]
    return (m[-1] if m else lines[-1] if lines else "It stopped without saying why.").strip()[:200]


def run_job(d: Path) -> None:
    """The job itself, in its own process: the maker writes the scene, then draws it."""
    lock = open(d / "job.lock", "r+b")
    msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)  # tries for ten seconds; freed by Windows however this ends
    j = save_job(d, pid=os.getpid())
    scene, log = d / "scene.cpp", d / "job.log"
    before = scene.read_bytes() if scene.exists() else None

    def tool(*args):
        return subprocess.run([sys.executable, maker(), *args], stdin=subprocess.DEVNULL, creationflags=EC.NO_WINDOW).returncode
    bad = None
    try:
        if j["what"] == "change" and not j.get("kept"):
            v = snapshot(d)
            j = save_job(d, kept=v.name if v else "")
        code = tool(*j["args"])
        after = scene.read_bytes() if scene.exists() else None
        if code or after is None:
            bad = why(log.read_text(encoding="utf-8", errors="replace"))
        elif after == before:
            text = log.read_text(encoding="utf-8", errors="replace")
            bad = why(text) if "error: " in text else "Nothing changed. Say it another way."
        else:
            save_job(d, step="Drawing the video")
            if tool("render", str(d.parents[2]), f"--name={d.name}"):
                bad = why(log.read_text(encoding="utf-8", errors="replace"))
    except Exception as x:
        bad = str(x)
    if bad:
        put_back(d, j)
        save_job(d, state="failed", message=bad, kept="", ended=time.time())
    else:
        save_job(d, state="done", ended=time.time())
        proj, key = d.parents[2], EC.PREVIS + d.name
        if j["what"] == "change" and key in EC.shot_marks(proj):  # a mark from before every version had its own
            EC.mark_shot(proj, key, status="", note="")


# ---------- timeline ----------

def place(proj: Path, name: str, by: str = "claude", version: str = "") -> tuple[str, bool]:
    """Put a previs on the open sequence (see place_file)."""
    clip = there(proj, name) / version / "previs.mp4"
    if not clip.is_file():
        raise ScenesError(f"{name} has no video yet")
    mine = next((s for s in scenes(proj, True) if s["name"] == name), None)
    return place_file(proj, clip, mine["shots"] if mine else [], f"{name} previs", by)


def place_file(proj: Path, file: Path | str, shots: list[str], label: str, by: str = "claude", dur: float = 0) -> tuple[str, bool]:
    """Put a file on the open sequence where its first shot starts, on a free track above everything there. dur: for a
    still. Returns (clip id, whether it was there already)."""
    import studio_project as SP
    src = str(Path(file).resolve())
    cut = SP.Project(proj).cut()
    e = cut.load()
    for t in e["tracks"]:
        for c in t["clips"]:
            if c.get("src") == src:
                return c["id"], True
    at = next((s["start"] for s in board(proj) if s["n"] in shots), 0.0)
    dur = dur or EC.media_dur(src) or 3.0
    vids = sorted((t for t in e["tracks"] if t["kind"] == "video"), key=lambda t: int(t["id"][1:]))
    over = [i for i, t in enumerate(vids) if any(c["start"] < at + dur and c["end"] > at for c in t["clips"])]
    free = [t for t in vids[over[-1] + 1 if over else 0:] if not t["hidden"] and not t["locked"]]
    ops, tid = [], free[0]["id"] if free else f"V{max((int(t['id'][1:]) for t in vids), default=0) + 1}"
    if not free:
        ops.append(("addtrack", tid, {}))
    cid = EC.new_id(e)
    ops.append(("add", "", {"id": cid, "track": tid, "src": src, "start": at, "dur": dur, "label": label}))
    cut.apply(ops, by=by)
    return cid, False


def show(proj: Path) -> str:
    import studio_project as SP
    out, its = [], {}
    for i in SP.Project(proj).items(True):
        if i["auto"] == "3d" and (not i["ver"] or i["scene"] not in its):
            its[i["scene"]] = i
    for s in scenes(proj, True):
        k, j = its.get(s["name"], {}), s["job"]
        bits = [f"shots {','.join(s['shots']) or 'not linked'}", "" if s["video"] else "no video",
                {"ok": "approved", "redo": "REDO"}.get(k.get("status"), ""), k.get("note", ""),
                f"{j['state']}: {j.get('message') or j.get('step')}" if j.get("state") in ("running", "failed") else "",
                "hidden" if s["hidden"] else "", f"{len(versions(s['dir']))} older" if versions(s["dir"]) else ""]
        out.append(f"{s['name']} ({k['label']}): " * bool(k) + f"{s['name']}: " * (not k) + "; ".join(b for b in bits if b))
    return "\n".join(out) or "no previs yet"


def main() -> None:
    if sys.argv[1:2] == ["_job"]:
        return run_job(Path(sys.argv[2]))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ref")
    ap.add_argument("do", nargs="?", default="list", choices=["list", "link", "make", "change", "again", "use", "stop", "hide", "unhide", "place"])
    ap.add_argument("name", nargs="?", default="")
    ap.add_argument("value", nargs="?", default="")
    ap.add_argument("--start", default="")
    ap.add_argument("--models", default="")
    ap.add_argument("--notes", default="")
    a = ap.parse_args()
    import ticket as TK
    proj = TK.proj_of(TK.resolve(TK.load(), a.ref))
    ids = lambda s: [x.strip() for x in s.split(",") if x.strip()]
    try:
        if a.do == "link":
            link(proj, a.name, ids(a.value))
        elif a.do == "make":
            print(f"started {make(proj, ids(a.name), a.notes, a.start, ids(a.models))}; run this tool with only the ad to see it")
        elif a.do == "change":
            change(proj, a.name, a.value)
        elif a.do == "again":
            again(proj, a.name)
        elif a.do == "use":
            use(proj, a.name, a.value)
        elif a.do == "stop":
            stop(proj, a.name)
        elif a.do in ("hide", "unhide"):
            there(proj, a.name)
            set_meta(proj, a.name, hidden=a.do == "hide")
        elif a.do == "place":
            cid, was = place(proj, a.name)
            print(f"clip {cid}" + (" (already on the timeline)" if was else ""))
    except (ScenesError, EC.EditError) as x:
        sys.exit(str(x))
    print(show(proj))


if __name__ == "__main__":
    main()
