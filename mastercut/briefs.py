#!/usr/bin/env python
"""The video briefs database (one JSON file with every brand's briefs), and new ads made from it.

    python mastercut/ticket.py briefs                 # every brief with the ads made from it
    python mastercut/ticket.py ad <brief id>          # the next ad from a brief: ticket, folder, script, board, hook sequences
    python mastercut/ticket.py link <ref> <brief id>  # connect an ad that already exists

One brief can have many ads (ad 1, ad 2 ...). Each ad is a ticket, and each hook gets its own sequence in MasterCut.
The file is only ever read. It is briefs.json next to the README, or the file named in the VIDEO_BRIEFS environment variable
(examples/briefs.example.json shows its shape). The script is copied
word for word (only line breaks become spaces, because the script file keeps one line per beat).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ticket as TK  # noqa: E402

DEFAULT = HERE.parent / "briefs.json"
NEXT_STEP = "User: check the script, then plan the shots on the Storyboard page"


class BriefError(Exception):
    """A plain sentence for the user."""


def path() -> Path:
    return Path(os.environ.get("VIDEO_BRIEFS") or DEFAULT)


def load() -> list[dict]:
    """Every brief, in file order, each with its brand's name, product and offer filled in."""
    p = path()
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except OSError:
        raise BriefError(f"No briefs file yet. To make ads from written briefs, put them in {p} (the README shows how)") from None
    except ValueError:
        raise BriefError(f"The briefs file is damaged or half saved: {p}") from None
    return [{**b, "brand": br.get("brand", ""), "product": br.get("product", ""), "offer": br.get("offer", "")}
            for br in data.get("brands", []) for b in br.get("briefs", [])]


def find(brief_id: str, rows: list[dict] | None = None) -> dict:
    rows = load() if rows is None else rows
    for b in rows:
        if b["brief_id"].lower() == brief_id.strip().lower():
            return b
    raise BriefError(f"No brief {brief_id} in the file (it has {', '.join(b['brief_id'] for b in rows)})")


def flat(s) -> str:
    return " ".join(str(s or "").split())


def _rows(b: dict, section: str) -> list[dict]:
    lines = sorted(b.get("script_lines") or [], key=lambda x: x.get("order") or 0)
    return [x for x in lines if flat(x.get("section")).lower() == section]


def _beat(x: dict, name: str) -> dict:
    pic = flat(x.get("visuals"))
    if card := flat(x.get("on_screen")):
        pic = f"{pic} On screen: {card}".strip()
    return {"beat": name, "text": flat(x.get("script_voiceover")), "broll": pic}


def hooks(b: dict) -> list[dict]:
    """The hooks as beats named "Hook 1", "Hook 2" ... ("H1" in some briefs)."""
    return [_beat(x, f"Hook {i}") for i, x in enumerate(_rows(b, "hook"), 1)]


def body(b: dict) -> list[dict]:
    return [_beat(x, flat(x.get("line")) or s.upper()) for s in ("body", "cta") for x in _rows(b, s)]


def has_script(b: dict) -> bool:
    return any(x["text"] for x in hooks(b) + body(b))


def aspects(b: dict) -> list[str]:
    """["9:16", "4:5"] from "1080x1920 (9x16)"."""
    return [f"{m[1]}:{m[2]}" for s in b.get("sizes") or [] if (m := re.search(r"\((\d+)\s*x\s*(\d+)\)", str(s)))]


def of(slug: str) -> dict | None:
    """The brief a project's ticket is linked to, None when there is none."""
    t = next((t for t in TK.load()["tickets"] if t.get("slug") == slug), None)
    return find(t["brief"]) if t and t.get("brief") else None


def ads(brief_id: str, reg: dict | None = None) -> list[dict]:
    """The tickets made from a brief, in ad order."""
    reg = TK.load() if reg is None else reg
    return sorted((t for t in reg["tickets"] if t.get("brief") == brief_id), key=lambda t: t.get("ad") or 0)


def label(t: dict, rows: list[dict] | None = None) -> str:
    """"Ad 2 of Morning Routine", or "" for an ad with no brief."""
    if not t.get("brief"):
        return ""
    name = next((b["brief_name"] for b in rows or [] if b["brief_id"] == t["brief"]), t["brief"])
    return f"Ad {t.get('ad') or 1} of {name}"


def brief_md(b: dict) -> str:
    out = [f"# {b['brief_id']}: {b['brief_name']}", "", f"- **Client:** {b['brand']}"]
    for k in ("product", "offer", "status", "format"):
        if flat(b.get(k)):
            out.append(f"- **{k.title()}:** {flat(b[k])}")
    out += [f"- **Sizes:** {', '.join(b.get('sizes') or []) or 'not set'}", ""]
    for k, title in (("concept", "Concept"), ("brief_details", "Brief"), ("inspiration_link", "Inspiration"),
                     ("production_notes", "Production notes"), ("check_before_client", "Check before the client sees it"),
                     ("research_and_sources", "Research and sources")):
        v = b.get(k)
        if v := ("\n".join(map(str, v)) if isinstance(v, list) else str(v or "")).strip():
            out += [f"## {title}", "", v, ""]
    out += ["## Script lines", ""]
    for x in sorted(b.get("script_lines") or [], key=lambda x: x.get("order") or 0):
        out += [f"**{flat(x.get('section'))} · {flat(x.get('line'))}**", f"> {flat(x.get('script_voiceover'))}"]
        out += [f"- {n}: {flat(x[k])}" for k, n in (("on_screen", "On screen"), ("visuals", "Visuals")) if flat(x.get(k))]
        out.append("")
    return "\n".join(out)


def _free(want: str, taken) -> str:
    out, k = want, 2
    while taken(out):
        out, k = f"{want}-{k}", k + 1
    return out


def short_tag(name: str) -> str:
    """"Morning Routine" → "morningroutine"; a long name keeps its first whole words."""
    words = TK.clean_tag(name).split("-")
    while len(words) > 1 and len("".join(words)) > 18:
        words.pop()
    return "".join(words)


def connect(reg: dict, t: dict, b: dict) -> None:
    """Marks a ticket as the brief's next ad (keeps its number if it already is one). The caller saves."""
    if t.get("brief") != b["brief_id"]:
        t["ad"] = max((x.get("ad") or 0 for x in ads(b["brief_id"], reg)), default=0) + 1
        t["brief"] = b["brief_id"]


def make_ad(brief_id: str) -> dict:
    """The brief's next ad: folder, brief, script, board with every hook, one sequence per hook, and its ticket."""
    b = find(brief_id)
    if not has_script(b):
        raise BriefError(f"{b['brief_id']} has no script in the briefs file yet, so there is nothing to make an ad from")
    import starter as V  # noqa: E402
    hk, rest = hooks(b), body(b)
    reg = TK.load()
    n = max((x.get("ad") or 0 for x in ads(b["brief_id"], reg)), default=0) + 1
    slugs = {t["slug"] for t in reg["tickets"]}
    slug = _free(TK.slugify(f"{b['brand']} {b['brief_name']}")[:50].strip("-") + f"-ad{n}",
                 lambda s: s in slugs or (TK.PROJECTS / s).exists())
    title, proj = f"{b['brief_name']}, ad {n}", TK.PROJECTS / slug
    proj.mkdir(parents=True)
    try:
        for d in V.STD_DIRS:
            (proj / d).mkdir(parents=True, exist_ok=True)
        (proj / "00-inputs/brief/brief.md").write_text(brief_md(b), encoding="utf-8")
        (proj / "README.md").write_text(f"# {title}\n\n- **Client:** {b['brand']}\n- **Brief:** {b['brief_id']} "
                                        f"{b['brief_name']}\n- **Slug:** {slug}\n- **Started:** {TK.now()[:10]}\n"
                                        "- **Status:** script and board made from the brief\n", encoding="utf-8")
        V.write_verbatim_script_md(proj, title, hk[:1] + rest, f"{b['brief_id']} in {path().name}", hooks=hk[1:])
        V.build_initial_storyboard(proj, title, b["brand"], (aspects(b) or ["9:16"])[0], hk[:1] + rest, [], hooks=hk[1:])
        hook_sequences(proj, len(hk))
        reg = TK.load()  # building took a moment: take the list as it is now
        tag = _free(short_tag(b["brief_name"]) + (f"-ad{n}" if n > 1 else ""),
                    lambda s: any(t["tag"] == s for t in reg["tickets"]))
        t = TK.make_ticket(reg, title, tag, slug)
        connect(reg, t, b)
        t["stage"], t["next"] = "board", NEXT_STEP
        TK.log(t, f"made from brief {b['brief_id']} with {len(hk)} hook{'s' * (len(hk) != 1)}")
        TK.commit(reg, t)
    except BaseException:
        shutil.rmtree(proj, ignore_errors=True)  # only the folder made a moment ago
        raise
    return t


def hook_sequences(proj: Path, n: int) -> None:
    """One sequence per hook: the main one becomes Hook 1, and it is the one left open."""
    if not n:
        return
    import studio_project as SP  # noqa: E402
    pr = SP.Project(proj)
    pr.rename_seq("main", "Hook 1")
    for i in range(2, n + 1):
        pr.new_seq(f"Hook {i}")
    pr.open_seq("main")
