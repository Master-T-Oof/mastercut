#!/usr/bin/env python
"""Tickets: one numbered, hashtagged ticket per ad, with versions and a dated log.

    python mastercut/ticket.py new "<name>" --tag <tag> [--slug s]                          # #N + projects/<slug>/
    python mastercut/ticket.py register <slug> --tag <tag> [--name "..."]                # an existing project folder
    python mastercut/ticket.py briefs                                                     # the briefs file: each brief and its ads
    python mastercut/ticket.py ad <brief id>                                              # the next ad from a brief (script, board, a sequence per hook)
    python mastercut/ticket.py link <ref> <brief id>                                      # connect an existing ad to its brief
    python mastercut/ticket.py list                                                       # every ticket: stage, vN, next step
    python mastercut/ticket.py show <ref>                                                 # the card (TICKET.md) in full
    python mastercut/ticket.py path <ref>                                                 # projects/<slug> (for other tools)
    python mastercut/ticket.py revise <ref> "<what changes>"                              # freeze vN, work on vN+1
    python mastercut/ticket.py snapshot <ref> ["note"]                                    # re-freeze vN without bumping
    python mastercut/ticket.py restore <ref> <vN>                                         # bring an old version back as working
    python mastercut/ticket.py versions <ref>
    python mastercut/ticket.py stage <ref> <brief|script|board|timeline|edit|delivered>
    python mastercut/ticket.py next <ref> "<next step>"
    python mastercut/ticket.py done <ref> "<what was done>"                               # last-done line + log entry
    python mastercut/ticket.py note <ref> "<open note>"   |   close <ref> <note#>
    python mastercut/ticket.py log <ref> "<entry>"

<ref> is any of: 2, #2, "video 2", v2-style is NOT a ref (versions are vN), #tag, tag, or the slug.

Registry: projects/tickets.json. Card: projects/<slug>/TICKET.md (generated on every change; edit through this
tool). A version is a frozen copy of the plan files (brief, script, board, timeline plan/edit, EDL, XML, prompt)
in projects/<slug>/versions/vN/. Working files stay at their usual paths, so every other tool keeps working; the
current version is whatever is in the working paths. `revise` freezes the working files as vN (v1 stays intact)
and bumps the ticket to vN+1. Media is never copied.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PROJECTS = ROOT / "projects"
REG = PROJECTS / "tickets.json"
STAGES = ("brief", "script", "board", "timeline", "edit", "delivered")
# plan files a version freezes (small text/JSON only; media never)
VERSION_FILES = ("02-brief.md", "02-script*.md", "08-voiceover.txt", "04-shotlist.md", "04-continuity.md",
                 "05-storyboard/storyboard.json", "05-storyboard/clip-plan.json",
                 "05-storyboard/timeline/plan.json", "05-storyboard/timeline/plan.md",
                 "05-storyboard/timeline/edit.json", "05-storyboard/timeline/edit.md",
                 "06-seedance-prompt.md", "08-edit/edl.json", "08-edit/*.xml", "08-edit/*.srt")
MAX_VERSION_FILE = 5 * 1024 * 1024
NEXT_DEFAULT = {"brief": "write the director brief", "script": "lock the verbatim script, then build the board",
                "board": "plan shots on the timeline", "timeline": "find footage per slot and cut the first draft",
                "edit": "review the cut, then export it", "delivered": "nothing; delivered"}


def now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def slugify(s: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", s.lower())).strip("-")[:60] or "ticket"


def clean_tag(t: str) -> str:
    return slugify(t.lstrip("#"))


# ---------- registry ----------

def load() -> dict:
    if REG.exists():
        return json.loads(REG.read_text(encoding="utf-8"))
    return {"next": 1, "tickets": []}


def save(reg: dict) -> None:
    REG.parent.mkdir(parents=True, exist_ok=True)
    tmp = REG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(reg, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(REG)


def resolve(reg: dict, ref: str) -> dict:
    r = ref.strip().lower()
    r = re.sub(r"^(video|ad|ticket)\s*", "", r).strip()
    num = r.lstrip("#")
    for t in reg["tickets"]:
        if num.isdigit() and t["n"] == int(num):
            return t
    for t in reg["tickets"]:
        if clean_tag(r) in (t["tag"], t["slug"]) or r == t["slug"] or r == t["name"].lower():
            return t
    hits = [t for t in reg["tickets"] if clean_tag(r) and (clean_tag(r) in t["tag"] or clean_tag(r) in t["slug"])]
    if len(hits) == 1:
        return hits[0]
    known = ", ".join(f"#{t['n']} #{t['tag']}" for t in reg["tickets"]) or "none yet"
    sys.exit(f"no ticket matches '{ref}' (tickets: {known})")


def proj_of(t: dict) -> Path:
    return PROJECTS / t["slug"]


def infer_stage(p: Path) -> str:
    if (p / "09-deliver").is_dir() and any((p / "09-deliver").iterdir()):
        return "delivered"
    if (p / "08-edit/edl.json").exists() or (p / "05-storyboard/timeline/edit.json").exists():
        return "edit"
    if (p / "05-storyboard/timeline/plan.json").exists():
        return "timeline"
    if (p / "05-storyboard/storyboard.json").exists():
        return "board"
    if list(p.glob("02-script*.md")) or (p / "08-voiceover.txt").exists():
        return "script"
    return "brief"


def log(t: dict, text: str) -> None:
    t.setdefault("log", []).append({"at": now(), "v": t["version"], "text": text})


# ---------- versions ----------

def plan_files(p: Path) -> list[Path]:
    out = []
    for pat in VERSION_FILES:
        for f in sorted(p.glob(pat)):
            if f.is_file() and f.stat().st_size <= MAX_VERSION_FILE:
                out.append(f)
    return out


def freeze(t: dict, note: str = "") -> Path:
    """Copies the working plan files into versions/v<current>/ (replacing an older freeze of the same version)."""
    p = proj_of(t)
    dst = p / "versions" / f"v{t['version']}"
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    files = plan_files(p)
    for f in files:
        rel = f.relative_to(p)
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst / rel)
    (dst / "VERSION.json").write_text(json.dumps({"ticket": t["n"], "tag": t["tag"], "version": t["version"],
                                                  "frozen": now(), "note": note,
                                                  "files": [str(f.relative_to(p)).replace("\\", "/") for f in files]},
                                                 indent=1, ensure_ascii=False), encoding="utf-8")
    return dst


def version_dirs(t: dict) -> list[Path]:
    vd = proj_of(t) / "versions"
    return sorted((d for d in vd.glob("v*") if d.is_dir() and d.name[1:].isdigit()), key=lambda d: int(d.name[1:])) \
        if vd.is_dir() else []


# ---------- card ----------

def card(t: dict) -> str:
    p = proj_of(t)
    vers = version_dirs(t)
    frozen = ", ".join(d.name for d in vers) or "none yet"
    notes = [n for n in t.get("notes", []) if not n.get("closed")]
    out = [f"# #{t['n']} {t['name']}  `#{t['tag']}`", "",
           "<!-- generated by mastercut/ticket.py; change it with the tool, not by hand -->", "",
           f"- **Stage:** {t['stage']}",
           f"- **Version:** v{t['version']} (working files)  ·  frozen: {frozen}",
           f"- **Last done:** {t.get('last_done') or '—'}",
           f"- **Next step:** {t.get('next') or NEXT_DEFAULT[t['stage']]}",
           *([f"- **Brief:** {t['brief']}, ad {t.get('ad') or 1}"] if t.get("brief") else []),
           f"- **Folder:** projects/{t['slug']}/",
           f"- **Opened:** {t['created']}", "",
           "## Open notes", ""]
    out += [f"{i}. {n['text']}  _({n['at']})_" for i, n in enumerate(t.get("notes", []), 1) if not n.get("closed")] \
        if notes else ["_none_"]
    out += ["", "## Versions", ""]
    for d in vers:
        try:
            meta = json.loads((d / "VERSION.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
        out.append(f"- **{d.name}** frozen {meta.get('frozen', '?')}: {meta.get('note') or '—'} "
                   f"({len(meta.get('files', []))} files)")
    out.append(f"- **v{t['version']}** working" + (f": {t['revising']}" if t.get("revising") else ""))
    out += ["", "## Log", ""]
    out += [f"- {e['at']} · v{e['v']} · {e['text']}" for e in reversed(t.get("log", []))]
    if (p / "README.md").exists():
        out += ["", "See README.md for the project card."]
    return "\n".join(out) + "\n"


def write_card(t: dict) -> None:
    p = proj_of(t)
    if p.is_dir():
        (p / "TICKET.md").write_text(card(t), encoding="utf-8")


def commit(reg: dict, t: dict, msg: str | None = None) -> None:
    save(reg)
    write_card(t)
    if msg:
        print(msg)


# ---------- commands ----------

def make_ticket(reg: dict, name: str, tag: str, slug: str) -> dict:
    tag = clean_tag(tag or name)
    if any(x["tag"] == tag for x in reg["tickets"]):
        sys.exit(f"tag #{tag} is taken")
    if any(x["slug"] == slug for x in reg["tickets"]):
        sys.exit(f"projects/{slug} already has a ticket")
    t = {"n": reg["next"], "name": name, "tag": tag, "slug": slug, "created": now(), "stage": "brief",
         "version": 1, "last_done": "", "next": "", "notes": [], "log": []}
    reg["next"] += 1
    reg["tickets"].append(t)
    return t


def make_folders(slug: str) -> Path:
    from starter import STD_DIRS
    for d in STD_DIRS:
        (PROJECTS / slug / d).mkdir(parents=True, exist_ok=True)
    return PROJECTS / slug


def new_ad(name: str) -> dict:
    """An empty ad made by name in MasterCut: folder and ticket, ready for the Edit page."""
    reg = load()
    base = slugify(name)
    slug, tag, k = base, clean_tag(name), 2
    while (PROJECTS / slug).exists() or any(x["slug"] == slug or x["tag"] == tag for x in reg["tickets"]):
        slug, tag, k = f"{base}-{k}", f"{clean_tag(name)}-{k}", k + 1
    t = make_ticket(reg, name, tag, slug)
    make_folders(slug)
    t["stage"] = "edit"
    log(t, "made in MasterCut")
    commit(reg, t)
    return t


def folder(ref: str) -> Path:
    """The project folder of a ticket reference, or of a folder path."""
    if Path(ref).is_dir():
        return Path(ref).resolve()
    p = proj_of(resolve(load(), ref))
    if not p.is_dir():
        sys.exit(f"that ad's folder is missing: {p}")
    return p


def cmd_new(a, reg):
    slug = slugify(a.slug or a.name)
    if (PROJECTS / slug).exists():
        sys.exit(f"projects/{slug} exists; use `register {slug} --tag ...` instead")
    t = make_ticket(reg, a.name, a.tag, slug)
    make_folders(slug)
    t["stage"] = infer_stage(PROJECTS / slug)
    log(t, "ticket opened")
    commit(reg, t, f"#{t['n']} {t['name']}  #{t['tag']}  → projects/{slug}/  (stage {t['stage']}, v1)")


def cmd_register(a, reg):
    p = PROJECTS / a.slug
    if not p.is_dir():
        sys.exit(f"not a project folder: {p}")
    name = a.name or a.slug.replace("-", " ").strip("_ ").title()
    t = make_ticket(reg, name, a.tag, a.slug)
    t["stage"] = infer_stage(p)
    log(t, f"registered existing project (stage {t['stage']})")
    commit(reg, t, f"#{t['n']} {name}  #{t['tag']}  → projects/{a.slug}/  (stage {t['stage']}, v1)")


def cmd_briefs(a, reg):
    import briefs as BR
    for b in BR.load():
        n, made = len(BR.hooks(b)), BR.ads(b["brief_id"], reg)
        print(f"{b['brief_id']:<8} {b['brief_name'][:34]:<34} {b.get('status', ''):<20} "
              + (f"{n} hook{'s' * (n != 1)}" if BR.has_script(b) else "no script yet")
              + "  " + (", ".join(f"ad {t.get('ad') or 1}: #{t['n']} #{t['tag']}" for t in made) or "no ads yet"))


def cmd_ad(a, reg):
    import briefs as BR
    t = BR.make_ad(a.brief)
    print(f"#{t['n']} {t['name']}  #{t['tag']}  → projects/{t['slug']}/")


def cmd_link(a, reg):
    import briefs as BR
    t, b = resolve(reg, a.ref), BR.find(a.brief)
    BR.connect(reg, t, b)
    log(t, f"connected to brief {b['brief_id']} as ad {t['ad']}")
    commit(reg, t, f"#{t['n']} is ad {t['ad']} of {b['brief_id']} {b['brief_name']}")


def cmd_list(a, reg):
    if not reg["tickets"]:
        print("no tickets yet: python mastercut/ticket.py new \"<name>\" --tag <tag>")
        return
    for t in reg["tickets"]:
        nxt = t.get("next") or NEXT_DEFAULT[t["stage"]]
        notes = sum(1 for n in t.get("notes", []) if not n.get("closed"))
        print(f"#{t['n']:<3} {('#' + t['tag']):<22} {t['name'][:34]:<34} {t['stage']:<9} v{t['version']:<3}"
              f" next: {nxt}" + (f"  ({t['brief']} ad {t.get('ad') or 1})" if t.get("brief") else "") + (f"  [{notes} open note{'s' * (notes != 1)}]" if notes else ""))


def cmd_show(a, reg):
    t = resolve(reg, a.ref)
    write_card(t)
    print(card(t))


def cmd_path(a, reg):
    print(f"projects/{resolve(reg, a.ref)['slug']}")


def cmd_revise(a, reg):
    t = resolve(reg, a.ref)
    d = freeze(t, t.get("revising") or t.get("last_done") or "")
    old = t["version"]
    t["version"] = old + 1
    t["revising"] = a.note
    t["next"] = f"revise: {a.note}"
    t["notes"].append({"at": now(), "text": f"v{t['version']}: {a.note}"})
    log(t, f"v{old} frozen ({sum(1 for f in d.rglob('*') if f.is_file()) - 1} files); revising as v{t['version']}: {a.note}")
    commit(reg, t, f"#{t['n']} v{old} frozen in {d.relative_to(ROOT)}; now working on v{t['version']}: {a.note}")


def cmd_snapshot(a, reg):
    t = resolve(reg, a.ref)
    d = freeze(t, a.note or t.get("revising") or "")
    log(t, f"v{t['version']} snapshot" + (f": {a.note}" if a.note else ""))
    commit(reg, t, f"#{t['n']} v{t['version']} frozen in {d.relative_to(ROOT)}")


def cmd_restore(a, reg):
    t = resolve(reg, a.ref)
    v = int(a.version.lstrip("vV"))
    src = proj_of(t) / "versions" / f"v{v}"
    if not src.is_dir():
        sys.exit(f"no frozen v{v} for #{t['n']} (have: {', '.join(d.name for d in version_dirs(t)) or 'none'})")
    if v != t["version"]:
        freeze(t, (t.get("revising") or "") + " (auto-frozen before restoring v%d)" % v)
    p = proj_of(t)
    meta = json.loads((src / "VERSION.json").read_text(encoding="utf-8"))
    for rel in meta.get("files", []):
        (p / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, p / rel)
    log(t, f"restored v{v}'s plan files into the working paths (working version stays v{t['version']})")
    commit(reg, t, f"#{t['n']} restored {len(meta.get('files', []))} files from v{v}; working version is v{t['version']}")


def cmd_versions(a, reg):
    t = resolve(reg, a.ref)
    for d in version_dirs(t):
        meta = json.loads((d / "VERSION.json").read_text(encoding="utf-8"))
        print(f"{d.name:<5} frozen {meta['frozen']}  {len(meta['files'])} files  {meta.get('note') or ''}")
    print(f"v{t['version']:<4} working  {t.get('revising') or ''}")


def cmd_stage(a, reg):
    t = resolve(reg, a.ref)
    t["stage"] = a.stage
    log(t, f"stage → {a.stage}")
    commit(reg, t, f"#{t['n']} stage {a.stage}")


def cmd_next(a, reg):
    t = resolve(reg, a.ref)
    t["next"] = a.text
    log(t, f"next: {a.text}")
    commit(reg, t, f"#{t['n']} next: {a.text}")


def cmd_done(a, reg):
    t = resolve(reg, a.ref)
    t["last_done"] = f"{a.text} ({now()})"
    log(t, f"done: {a.text}")
    commit(reg, t, f"#{t['n']} done: {a.text}")


def cmd_note(a, reg):
    t = resolve(reg, a.ref)
    t["notes"].append({"at": now(), "text": a.text})
    log(t, f"note: {a.text}")
    commit(reg, t, f"#{t['n']} note added ({sum(1 for n in t['notes'] if not n.get('closed'))} open)")


def cmd_close(a, reg):
    t = resolve(reg, a.ref)
    open_notes = [n for n in t["notes"] if not n.get("closed")]
    i = int(a.num) - 1
    if not 0 <= i < len(open_notes):
        sys.exit(f"#{t['n']} has {len(open_notes)} open note(s)")
    open_notes[i]["closed"] = now()
    log(t, f"closed note: {open_notes[i]['text']}")
    commit(reg, t, f"#{t['n']} closed: {open_notes[i]['text']}")


def cmd_log(a, reg):
    t = resolve(reg, a.ref)
    log(t, a.text)
    commit(reg, t, f"#{t['n']} logged")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("new"); s.add_argument("name"); s.add_argument("--tag", required=True)
    s.add_argument("--slug")
    s = sp.add_parser("register"); s.add_argument("slug"); s.add_argument("--tag", required=True); s.add_argument("--name")
    sp.add_parser("list")
    sp.add_parser("briefs")
    sp.add_parser("ad").add_argument("brief")
    s = sp.add_parser("link"); s.add_argument("ref"); s.add_argument("brief")
    for c in ("show", "path", "versions"):
        sp.add_parser(c).add_argument("ref")
    s = sp.add_parser("revise"); s.add_argument("ref"); s.add_argument("note")
    s = sp.add_parser("snapshot"); s.add_argument("ref"); s.add_argument("note", nargs="?", default="")
    s = sp.add_parser("restore"); s.add_argument("ref"); s.add_argument("version")
    s = sp.add_parser("stage"); s.add_argument("ref"); s.add_argument("stage", choices=STAGES)
    for c in ("next", "done", "note", "log"):
        s = sp.add_parser(c); s.add_argument("ref"); s.add_argument("text")
    s = sp.add_parser("close"); s.add_argument("ref"); s.add_argument("num")
    a = ap.parse_args(argv)
    reg = load()
    sys.path.insert(0, str(HERE))
    try:
        globals()[f"cmd_{a.cmd}"](a, reg)
    except Exception as e:
        if type(e).__name__ == "BriefError":
            sys.exit(str(e))
        raise


if __name__ == "__main__":
    main()
