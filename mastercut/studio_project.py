"""One ad's project, like a Premiere project: its sequences, its bins, and the simple names of everything in them.

Bins fill themselves from the ad's folders, so a new take shows up without importing it. Names come from the storyboard:
"Hook 1 V1", "Beat 2 V3" (V = the attempt). A file keeps its V for good. An approved version is locked: it stays as it
is, and the next attempt is the next V. Everything a person decided is in 08-edit/project.json; sequences other than the
first are in 08-edit/sequences. No Qt here: the window (studio_bins.py) and the command line share this file.

    python mastercut/edit_core.py <ref> seq                          # list; the open one has a *
    python mastercut/edit_core.py <ref> seq new "Hook 1"             # an empty sequence
    python mastercut/edit_core.py <ref> seq dup ["Main V1"]          # its next version, V2, to work on
    python mastercut/edit_core.py <ref> seq open|lock|unlock|del <name>    |    seq rename <name> <new name>
    python mastercut/edit_core.py <ref> bin                          # everything in the project
    python mastercut/edit_core.py <ref> bin new <name> [in bin]  |  bin move <item> <bin>  |  bin import <file or folder> [bin]
    python mastercut/edit_core.py <ref> bin hide <item>  |  bin del <bin>        (never deletes a file)
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import edit_core as EC

VIDEO = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
BINS = {"seqs": "Sequences", "clips": "Clips", "3d": "3D previs", "stills": "Stills", "assets": "Assets", "audio": "Audio", "footage": "Footage"}
HOOK = re.compile(r"(?<![a-z])hook[ _-]?(\d+)", re.I)
WORK = {"cutout", "seg", "logs", "notes", "review", "contact", "ref-frames", "frames", "cache", "tmp"}  # folders of working files
SIDE = re.compile(r"_vs_|compare|review|contact|^_|\.part$", re.I)  # working files: comparisons, review copies


def kind_of(p: Path) -> str:
    x = p.suffix.lower()
    return "video" if x in VIDEO else "image" if x in EC.IMAGES else "audio" if x in AUDIO else ""


# ---------- names ----------

def beats(proj: Path) -> list[dict]:
    """The storyboard as beats, in order: {name: "Hook 1" | "Beat 2" | "CTA", raw, shots: [shot dicts with n]}."""
    try:
        j = json.loads(EC.board_file(proj).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = [(s.get("beat") or sc.get("title") or sc.get("name") or "", s) for sc in j.get("scenes", []) for s in sc.get("shots", [])]
    rows = rows or [(s.get("beat") or "", s) for s in j.get("shots") or []]
    out: list[dict] = []
    for i, (raw, s) in enumerate(rows, 1):
        s, raw = {**s, "n": str(s.get("n") or s.get("id") or i)}, str(raw).strip()
        if raw and out and out[-1]["raw"] == raw:
            out[-1]["shots"].append(s)
            continue
        used = {b["name"] for b in out}
        if m := re.match(r"(?:hook|h(?=\d))\s*(\d*)", raw, re.I):
            word, n = "Hook", m[1]
        elif re.match(r"(cta\b|call to action)", raw, re.I):
            word, n = "CTA", ""
        else:
            m = re.fullmatch(r"(?:(?:body|beat)\s*)?(\d+)", raw, re.I)
            word, n = "Beat", m[1] if m else ""
        name = f"{word} {n}" if n else word
        if word == "CTA" and name in used or word != "CTA" and (not n or name in used):
            k = 1
            while f"{word} {k}" in used or (word == "CTA" and k == 1):
                k += 1
            name = f"{word} {k}"
        out.append({"name": name, "raw": raw, "shots": [s]})
    return out


def letter(i: int) -> str:
    return chr(65 + i) if i < 26 else f"-{i + 1}"


def shot_names(bs: list[dict]) -> dict[str, str]:
    """{board number: simple name}: 2B -> "Beat 1B"."""
    return {s["n"]: b["name"] + (letter(i) if len(b["shots"]) > 1 else "") for b in bs for i, s in enumerate(b["shots"])}


def cover_name(bs: list[dict], shots: list[str]) -> str:
    """What a file with these shots is called: the beat, or the part of it."""
    out = []
    for b in bs:
        ix = [i for i, s in enumerate(b["shots"]) if s["n"] in shots]
        if not ix:
            continue
        part = ""
        if len(ix) < len(b["shots"]):
            run = ix[-1] - ix[0] == len(ix) - 1
            part = letter(ix[0]) + (f"-{letter(ix[-1])}" if len(ix) > 1 else "") if run else ",".join(letter(i) for i in ix)
        out.append(b["name"] + part)
    return " + ".join(out)


def shots_in(text: str, order: list[str]) -> list[str]:
    """The shot numbers in a file or folder name: "2A-2C_take" -> 2A 2B 2C."""
    low = {n.lower(): i for i, n in enumerate(order)}
    hit: set = set()
    for m in re.finditer(r"(?<![a-z0-9])(\d+[a-z]?)(?:\s*-\s*(\d+[a-z]?))?(?![a-z0-9])", text.lower()):
        a, b = low.get(m[1]), low.get(m[2] or m[1])
        if a is not None and b is not None and a <= b:
            hit.update(range(a, b + 1))
        else:
            hit.update(i for i in (a, b) if i is not None)
    return [order[i] for i in sorted(hit)]


# ---------- the project ----------

class Project:
    def __init__(self, proj: Path):
        self.proj = proj
        self.path = proj / "08-edit" / "project.json"

    # ----- the file -----
    def load(self) -> dict:
        d = {}
        for _ in range(20):
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                break
            except FileNotFoundError:
                break
            except PermissionError:  # being replaced right now
                time.sleep(0.02)
        else:
            raise EC.EditError("the project file is busy")
        for k, v in (("sequences", []), ("active", "main"), ("bins", []), ("items", {}), ("versions", {}), ("marks", {})):
            d.setdefault(k, v)
        if not any(q["id"] == "main" for q in d["sequences"]):
            d["sequences"].insert(0, {"id": "main", "name": "Main", "v": 1})
        return d

    def change(self, fn):
        """Run fn(data) on the newest data and save it. The only way the project file changes."""
        c = EC.Cut(self.proj)
        c.path = self.path  # its lock and its safe write, on this file
        with c.lock():
            d = self.load()
            old = json.dumps(d, sort_keys=True)
            r = fn(d)
            if json.dumps(d, sort_keys=True) != old:
                c._write(self.path, d)
        return r

    # ----- sequences -----
    def sequences(self, d: dict | None = None) -> list[dict]:
        return [{**q, "label": f"{q['name']} V{q['v']}"} for q in (d or self.load())["sequences"]]

    def seq(self, ref: str) -> dict:
        qs, r = self.sequences(), ref.strip().lower()
        hit = [q for q in qs if r in (q["id"].lower(), q["label"].lower())] or [q for q in qs if q["name"].lower() == r][-1:]
        if not hit:
            raise EC.EditError(f"no sequence '{ref}' (there are: {', '.join(q['label'] for q in qs)})")
        return hit[0]

    def active(self) -> str:
        d = self.load()
        return d["active"] if any(q["id"] == d["active"] for q in d["sequences"]) else "main"

    def cut(self, ref: str = "") -> EC.Cut:
        return EC.Cut(self.proj, self.seq(ref)["id"] if ref else self.active())

    def open_seq(self, ref: str) -> dict:
        q = self.seq(ref)
        self.change(lambda d: d.update(active=q["id"]))
        return q

    def _add_seq(self, name: str, e: dict) -> dict:
        def go(d):
            i = 1 + max([int(q["id"][1:]) for q in d["sequences"] if re.fullmatch(r"s\d+", q["id"])], default=0)
            while EC.Cut(self.proj, f"s{i}").path.exists():
                i += 1
            q = {"id": f"s{i}", "name": name, "v": 1 + max([q["v"] for q in d["sequences"] if q["name"].lower() == name.lower()], default=0)}
            c = EC.Cut(self.proj, q["id"])
            c._write(c.path, {**e, "rev": 1, "undo": 0, "locked": False})
            d["sequences"].append(q)
            d["active"] = q["id"]
            return q
        return self.seq(self.change(go)["id"])

    def new_seq(self, name: str) -> dict:
        name = self._clean(name)
        main = EC.Cut(self.proj).load()
        tracks = [{"id": t, "kind": "video" if t[0] == "V" else "audio", "brief": "", "locked": False, "hidden": False, "gain": 0.0,
                   "clips": [], **({"free": True} if t == "A1" else {})} for t in ("V1", "V2", "V3", "A1", "A2", "A3")]
        return self._add_seq(name, {"version": 2, "by": "new", "fps": main["fps"], "width": main["width"], "height": main["height"],
                                    "tracks": tracks, "captions": [], "style": main["style"]})

    def dup_seq(self, ref: str = "") -> dict:
        """The next version of a sequence, open for editing. The one it came from stays as it is."""
        q = self.seq(ref or self.active())
        return self._add_seq(q["name"], EC.Cut(self.proj, q["id"]).load())

    def rename_seq(self, ref: str, name: str) -> dict:
        q, name = self.seq(ref), self._clean(name)

        def go(d):
            me = next(x for x in d["sequences"] if x["id"] == q["id"])
            if name.lower() != me["name"].lower():
                me["v"] = 1 + max([x["v"] for x in d["sequences"] if x["name"].lower() == name.lower()], default=0)
            me["name"] = name
        self.change(go)
        return self.seq(q["id"])

    def del_seq(self, ref: str) -> dict:
        """Out of the project; its file stays in 08-edit/sequences."""
        q = self.seq(ref)
        if q["id"] == "main":
            raise EC.EditError("the first sequence cannot be deleted")

        def go(d):
            d["sequences"] = [x for x in d["sequences"] if x["id"] != q["id"]]
            if d["active"] == q["id"]:
                d["active"] = "main"
        self.change(go)
        return q

    def lock_seq(self, ref: str, on: bool = True) -> dict:
        q = self.seq(ref or self.active())
        EC.Cut(self.proj, q["id"]).set_locked(on)
        return q

    def export_file(self, seq: str) -> Path:
        name = re.sub(r"[^\w-]+", "-", self.seq(seq)["label"])
        return self.proj / "08-edit" / "exports" / f"{self.proj.name}_{name}_{time.strftime('%Y%m%d-%H%M%S')}.mp4"

    @staticmethod
    def _clean(name: str) -> str:
        name = " ".join(name.split())
        if not name:
            raise EC.EditError("give it a name")
        return name

    # ----- what is in the project -----
    def rel(self, p: Path | str) -> str:
        p = Path(p)
        try:
            return p.resolve().relative_to(self.proj.resolve()).as_posix()
        except ValueError:
            return str(p)

    def _found(self) -> list[dict]:
        """Every file that belongs to the ad: {key, kind, bin, path, base, name, shots, at}. base: what it is a version of."""
        import previs_scenes as PS
        P, bs = self.proj, beats(self.proj)
        order, names, out = [s["n"] for b in bs for s in b["shots"]], None, []
        names = shot_names(bs)

        def files(folder: str, kinds: str, deep: int = 4):
            root = P / folder
            for f in root.rglob("*") if root.is_dir() else ():
                up = f.relative_to(root).parts[:-1]
                if len(up) < deep and kind_of(f) in kinds.split() and not SIDE.search(f.stem) and not any(x.lower() in WORK or x[0] in "_." or re.match(r"shots-v\d", x, re.I) for x in up):
                    yield f, up

        def add(f: Path, bin_: str, base: str = "", shots: list = (), **k):
            with_time = f.stat().st_mtime if f.exists() else 0.0
            out.append({"key": self.rel(f), "kind": kind_of(f), "bin": bin_, "path": str(f), "base": base, "name": f.stem, "shots": list(shots),
                        "at": with_time, **k})

        for f, up in files("07-animate", "video audio"):
            if kind_of(f) == "audio":
                add(f, "audio")
                continue
            shots, base = [], ""
            for part in (f.stem, *reversed(up)):
                if shots := shots_in(part, order):
                    base = cover_name(bs, shots)
                elif m := HOOK.search(part):
                    base = f"Hook {m[1]}"
                if base:
                    break
            add(f, "clips", base, shots)
        for s in PS.scenes(P):
            m = HOOK.search(s["name"])
            base = f"{f'Hook {m[1]}' if m else cover_name(bs, s['shots']) or s['name']} 3D"
            old = [v for v in PS.versions(s["dir"]) if not (s["job"].get("state") == "running" and v.name == s["job"].get("kept"))]
            for v in old:
                add(v / "previs.mp4", "3d", base, s["shots"], scene=s["name"], ver=v.name)
                out[-1]["key"] = f"3d/{s['name']}#{v.name[1:]}"
            if s["video"]:
                add(Path(s["video"]), "3d", base, s["shots"], scene=s["name"], ver="")
                out[-1]["key"] = f"3d/{s['name']}#{int(old[-1].name[1:]) + 1 if old else 1}"
        for f, _ in files("05-storyboard/stills", "image", 1):
            shots = shots_in(f.stem, order)
            add(f, "stills", " + ".join(names[n] for n in shots[:1]) if len(shots) == 1 else cover_name(bs, shots), shots)
        for d in ("00-inputs/assets", "03-assets"):
            for f, _ in files(d, "video image audio"):
                add(f, "audio" if kind_of(f) == "audio" else "assets")
        for f, _ in files("08-edit/media", "video image audio"):
            add(f, "audio" if kind_of(f) == "audio" else "footage")
        have = {i["path"].lower() for i in out}
        for q in self.sequences():
            c = EC.Cut(P, q["id"])
            if c.path.exists():
                for t in c.load()["tracks"]:
                    for x in t["clips"]:
                        f = Path(x.get("src") or "-")
                        if kind_of(f) and str(f).lower() not in have:
                            have.add(str(f).lower())
                            add(f, "audio" if kind_of(f) == "audio" else "footage")
        return out

    def items(self, all_: bool = False) -> list[dict]:
        """The files of the project, with the user's names, bins, approvals and notes on them. all_: hidden ones too."""
        found, d = self._found(), self.load()
        fresh: dict = {}
        for i in sorted(found, key=lambda i: (i["at"], i["key"])):
            if i["base"] and i["key"] not in d["versions"].get(i["base"], {}):
                fresh.setdefault(i["base"], []).append(i["key"])
        for i in found:
            if i["bin"] == "3d" and i["base"] in fresh:  # a scene's versions in their own order, whatever their file dates say
                fresh[i["base"]].sort(key=lambda k: (k.split("#")[0], int(k.split("#")[1])))
        if fresh:
            def give(d):
                for base, keys in fresh.items():
                    had = d["versions"].setdefault(base, {})
                    for k in keys:
                        had.setdefault(k, 1 + max(had.values(), default=0))
                return d["versions"]
            d["versions"] = self.change(give)
        have = {i["key"] for i in found}
        for key, own in d["items"].items():
            if own.get("added") and key not in have:
                f = Path(key) if Path(key).is_absolute() else self.proj / key
                found.append({"key": key, "kind": kind_of(f), "bin": "assets", "path": str(f), "base": "", "name": f.stem, "shots": [], "at": 0.0})
        bins, last, old = {b["id"] for b in self.bins(d)}, {}, EC.shot_marks(self.proj)
        for i in found:
            own, m = d["items"].get(i["key"], {}), d["marks"].get(i["key"], {})
            if not m and i["bin"] == "3d" and not i["ver"]:
                m = old.get(EC.PREVIS + i["scene"], {})  # judged before versions had their own marks
            i["v"] = d["versions"].get(i["base"], {}).get(i["key"], 0) if i["base"] else 0
            i["label"] = own.get("name") or (f"{i['base']} V{i['v']}" if i["base"] else i["name"])
            i["auto"], i["hidden"] = i["bin"], bool(own.get("hidden"))
            i["bin"] = own["bin"] if own.get("bin") in bins else i["bin"]
            i["status"], i["note"] = m.get("status", ""), m.get("note", "")
            i["missing"] = not Path(i["path"]).is_file()
            if i["base"]:
                last[i["base"]] = max(last.get(i["base"], 0), i["v"])
        for i in found:
            i["last"] = not i["base"] or i["v"] == last[i["base"]]
        spot = {n: k for k, n in enumerate(s["n"] for b in beats(self.proj) for s in b["shots"])}
        found.sort(key=lambda i: (list(BINS).index(i["auto"]), spot.get(i["shots"][0], 999) if i["shots"] else 999, i["base"], i["v"], i["label"].lower()))
        return [i for i in found if all_ or not i["hidden"]]

    def item(self, ref: str) -> dict:
        r, all_ = ref.strip().lower(), self.items(True)
        hit = [i for i in all_ if r in (i["key"].lower(), i["label"].lower(), i["path"].lower())] or [i for i in all_ if Path(i["path"]).name.lower() == r]
        if len(hit) != 1:
            raise EC.EditError(f"no item '{ref}'" if not hit else f"'{ref}' is more than one item: {', '.join(i['key'] for i in hit[:6])}")
        return hit[0]

    # ----- bins -----
    def bins(self, d: dict | None = None) -> list[dict]:
        """{id, name, parent}: the ones that fill themselves, then the user's own."""
        own = {b["id"]: b for b in (d or self.load())["bins"]}
        return [{"id": k, "name": n, "parent": "", "auto": True, **own.pop(k, {})} for k, n in BINS.items()] + \
               [{"parent": "", "auto": False, **b} for b in own.values()]

    def bin(self, ref: str) -> dict:
        r = ref.strip().lower()
        b = next((b for b in self.bins() if r in (b["id"], b["name"].lower())), None)
        if not b:
            raise EC.EditError(f"no bin '{ref}'")
        return b

    def new_bin(self, name: str, parent: str = "") -> str:
        name = self._clean(name)

        def go(d):
            i = 1 + max([int(b["id"][1:]) for b in d["bins"] if re.fullmatch(r"b\d+", b["id"])], default=0)
            d["bins"].append({"id": f"b{i}", "name": name, "parent": parent})
            return f"b{i}"
        return self.change(go)

    def set_bin(self, bid: str, **kw) -> None:
        """name= or parent= of a bin."""
        up, p = {b["id"]: b["parent"] for b in self.bins()}, kw.get("parent", "")
        while p:
            if p == bid:
                raise EC.EditError("a bin cannot go inside itself")
            p = up.get(p, "")

        def go(d):
            b = next((b for b in d["bins"] if b["id"] == bid), None)
            if not b:
                b = {"id": bid}
                d["bins"].append(b)
            b.update(kw)
        self.change(go)

    def del_bin(self, bid: str) -> None:
        """What was in it goes to the bin around it, or back to where it came from."""
        b = self.bin(bid)
        if b["auto"]:
            raise EC.EditError(f"{b['name']} fills itself and stays")

        def go(d):
            d["bins"] = [x for x in d["bins"] if x["id"] != b["id"]]
            for x in d["bins"]:
                if x.get("parent") == b["id"]:
                    x["parent"] = b["parent"]
            for x in [*d["items"].values(), *d["sequences"]]:
                if x.get("bin") == b["id"]:
                    x["bin"] = b["parent"]
        self.change(go)

    def set_items(self, keys: list[str], **kw) -> None:
        """name=, bin= or hidden= of files (their key) or sequences (seq:<id>)."""
        def go(d):
            for k in keys:
                if k.startswith("seq:"):
                    next(q for q in d["sequences"] if q["id"] == k[4:]).update(kw)
                else:
                    d["items"].setdefault(k, {}).update(kw)
        self.change(go)

    def add_files(self, paths: list[Path], bin_: str = "") -> list[str]:
        """Import files where they are, without copying. A folder becomes a bin."""
        keys, into = [], []
        for p in paths:
            p = Path(p).resolve()
            if p.is_dir():
                fs = [f for f in sorted(p.iterdir()) if f.is_file() and kind_of(f)]
                if fs:
                    keys += self.add_files(fs, self.new_bin(p.name, bin_))
            elif p.is_file() and kind_of(p):
                into.append((self.rel(p), bin_ or ("audio" if kind_of(p) == "audio" else "assets")))
        have = {i["path"].lower(): i["key"] for i in self._found()} if into else {}

        def go(d):
            for k, b in into:
                k = have.get(str(Path(k) if Path(k).is_absolute() else (self.proj / k).resolve()).lower(), k)
                d["items"][k] = {**d["items"].get(k, {}), "added": True, "hidden": False, "bin": b}
                keys.append(k)
        self.change(go)
        return keys

    # ----- judging a version -----
    def mark(self, key: str, **kw) -> None:
        """status= ok (approved, locked) | redo | "" and note= of one version."""
        i = next((i for i in self.items(True) if i["key"] == key), None)
        if not i:
            raise EC.EditError(f"no item {key}")

        def go(d):
            d["marks"][key] = {"status": i["status"], "note": i["note"], **kw}
            if not any(d["marks"][key].values()) and not (i["bin"] == "3d" or i["auto"] == "3d"):
                del d["marks"][key]
        self.change(go)

    def marks(self) -> dict[str, dict]:
        """{name: {status, note}}. A redo or note on an older version is done: a newer one was made for it."""
        return {i["label"]: {"status": i["status"], "note": i["note"]} for i in self.items(True)
                if (i["status"] or i["note"]) and (i["last"] or i["status"] == "ok")}

    def names(self, items: list[dict] | None = None) -> dict[str, str]:
        """{path: name} for the clips on a timeline."""
        return {i["path"].lower(): i["label"] for i in (self.items(True) if items is None else items) if i["label"] != i["name"]}


# ---------- command line (through edit_core.py) ----------

def need(args: list, n: int, use: str) -> None:
    if len(args) < n:
        raise EC.EditError(f"use: {use}")


def cmd_seq(pr: Project, args: list[str]) -> str:
    do, *a = args or ["list"]
    if do == "new":
        need(a, 1, 'seq new "Hook 1"')
        pr.new_seq(a[0])
    elif do == "dup":
        pr.dup_seq(a[0] if a else "")
    elif do == "open":
        need(a, 1, "seq open <name>")
        pr.open_seq(a[0])
    elif do in ("lock", "unlock"):
        pr.lock_seq(a[0] if a else "", do == "lock")
    elif do == "rename":
        need(a, 2, "seq rename <name> <new name>")
        pr.rename_seq(a[0], a[1])
    elif do == "del":
        need(a, 1, "seq del <name>")
        pr.del_seq(a[0])
    elif do != "list":
        raise EC.EditError("seq can: list, new, dup, open, lock, unlock, rename, del")
    out, on = [], pr.active()
    for q in pr.sequences():
        c = EC.Cut(pr.proj, q["id"])
        e = c.load() if q["id"] == "main" or c.path.exists() else None
        out.append(f"{'*' if q['id'] == on else ' '} {q['label']}" + (f"  {EC.duration(e):.2f}s{'  LOCKED' if e.get('locked') else ''}" if e else "  file missing"))
    return "\n".join(out)


def cmd_bin(pr: Project, args: list[str]) -> str:
    do, *a = args or ["list"]
    if do == "new":
        need(a, 1, "bin new <name> [in bin]")
        pr.new_bin(a[0], pr.bin(a[1])["id"] if len(a) > 1 else "")
    elif do == "move":
        need(a, 2, "bin move <item> <bin>")
        pr.set_items([pr.item(a[0])["key"]], bin=pr.bin(a[1])["id"])
    elif do == "import":
        need(a, 1, "bin import <file or folder> [bin]")
        if not pr.add_files([Path(a[0])], pr.bin(a[1])["id"] if len(a) > 1 else ""):
            raise EC.EditError(f"nothing to import at {a[0]}")
    elif do in ("hide", "show"):
        need(a, 1, f"bin {do} <item>")
        pr.set_items([pr.item(a[0])["key"]], hidden=do == "hide")
    elif do == "del":
        need(a, 1, "bin del <bin>")
        pr.del_bin(pr.bin(a[0])["id"])
    elif do != "list":
        raise EC.EditError("bin can: list, new, move, import, hide, show, del")
    out, items, bs = [], pr.items(), pr.bins()

    def tree(up: str, deep: int):
        for b in bs:
            mine = [i for i in items if i["bin"] == b["id"]]
            if b["parent"] == up and b["id"] != "seqs" and (mine or not b["auto"]):
                out.append("  " * deep + b["name"])
                out.extend("  " * (deep + 1) + i["label"] + {"ok": "  [approved]", "redo": "  [redo]"}.get(i["status"], "") + f"  {i['key']}" for i in mine[:60])
                if len(mine) > 60:
                    out.append("  " * (deep + 1) + f"and {len(mine) - 60} more")
                tree(b["id"], deep + 1)
    tree("", 0)
    return "\n".join(out) or "nothing yet"


def cmd_approve(pr: Project, args: list[str]) -> str:
    need(args, 1, 'approve "Beat 1 V1" [ok|redo|clear] ["note"]')
    st = args[1] if len(args) > 1 else "ok"
    if st not in ("ok", "redo", "clear"):
        raise EC.EditError("approve can: ok, redo, clear")
    i = pr.item(args[0])
    pr.mark(i["key"], status="" if st == "clear" else st, **({"note": args[2]} if len(args) > 2 else {}))
    return f"{i['label']}: " + {"ok": "approved and locked", "redo": "needs another try", "clear": "not judged"}[st]
