#!/usr/bin/env python3
"""Checks one sequence before it is exported: python mastercut/edit_core.py <ticket or project> check [--seq "Hook 2"]

What it looks at: files that are gone, gaps and black frames in the picture, takes that are not approved, caption spelling and
overlaps, captions behind the phone apps' own buttons, how loud the ad is, long silences, and the voice against the brief's
script, word for word. It only reads: nothing on the timeline or in the brief changes.

check() returns {"findings": [{level: "bad" | "warn", at: seconds, text, id: clip or caption id or ""}], "notes": [text]}.
MasterCut's "Check my ad" window shows the same list.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edit_core as EC  # noqa: E402

# What the phone apps draw over a 1080x1920 ad: (what it is, x, y, w, h). TikTok gives no fixed pixels, and Meta's bottom
# area differs per ad, so these are the careful figures published by ad guides (December 2026).
_META = [("top bar", 0, 0, 1080, 269), ("text and button at the bottom", 0, 1248, 1080, 672), ("left edge", 0, 0, 65, 1920), ("right edge", 1015, 0, 65, 1920)]
PHONE = {
    "TikTok": [("top bar", 0, 0, 1080, 240), ("text and button at the bottom", 0, 1260, 1080, 660), ("left edge", 0, 0, 120, 1920),
               ("right edge", 960, 0, 120, 1920), ("buttons on the right", 780, 840, 300, 420)],
    "Reels": _META,
    "Facebook": _META,
}
QUIET, LOUD = -20.0, -9.0  # LUFS over the whole ad; feeds play at about -14
SAME = {"you're": "your", "it's": "its", "they're": "their", "there": "their", "ok": "okay"}
ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
        "eighteen nineteen").split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()


# ---------- words ----------

def _number(m: re.Match) -> str:
    n = int(m[0])
    if n < 20:
        return ONES[n]
    return TENS[n // 10 - 2] + (" " + ONES[n % 10] if n % 10 else "") if n < 100 else m[0]


def words(text: str) -> list[str]:
    """The spoken words of a text, in one spelling: small letters, no punctuation, 1-99 written out."""
    t = text.lower().replace("’", "'").replace("&", " and ").replace("%", " percent ")
    t = re.sub(r"(?<![\d.,])\d{1,2}(?![\d.,]*\d)", _number, t)
    t = re.sub(r"(?<=\w)[-–—/.](?=\w)", " ", t)
    return [w for w in (re.sub(r"[^\w']", "", x).strip("'") for x in t.split()) if w]


def spoken(text: str) -> str:
    """A script line without its directions: [sounds], (how it is said), NAMES: and on-screen text."""
    t = re.sub(r"(?:on[- ]?screen(?: text)?|end card|text overlay)\s*:\s*(?:[\"“][^\"”]*[\"”]|[^.!?\[]*[.!?]?)", " ", text, flags=re.I)
    t = re.sub(r"\[[^\]]*\]", " ", t)
    t = re.sub(r"\bSFX\s*:[^.!?]*[.!?]?", " ", t)
    t = re.sub(r"\b[A-Z][A-Z0-9 .'’&/-]*(?:\s*\([^)]*\))?\s*:(?!\d)", " ", t)
    return " ".join(re.sub(r"\([^)]*\)", " ", t).split())


def same(a: list[str], b: list[str]) -> bool:
    join = ["".join(SAME.get(w, w) for w in x).replace("'", "") for x in (a, b)]
    return join[0] == join[1]


def match(a: list[str], b: list[str]) -> difflib.SequenceMatcher:
    return difflib.SequenceMatcher(None, [SAME.get(w, w) for w in a], [SAME.get(w, w) for w in b], autojunk=False)


def quote(ws: list[str]) -> str:
    return "“" + " ".join(ws if len(ws) <= 12 else [*ws[:10], "…"]) + "”"


def script(proj: Path, seq_name: str, heard: list[str]) -> tuple[list[dict], str]:
    """The brief's lines for this sequence, [{beat, words}], and a note when there are none. The brief is only read."""
    import briefs as B
    try:
        b = B.of(proj.name)
    except (B.BriefError, OSError, ValueError) as x:
        return [], f"The brief could not be read, so the words were not checked against the script ({x})."
    if not b:
        return [], "No brief is linked to this project, so the words were not checked against a script."
    hooks = B.hooks(b)
    m = re.search(r"hook[ _-]?(\d+)", seq_name, re.I)
    if m and int(m[1]) <= len(hooks):
        hooks = [hooks[int(m[1]) - 1]] if int(m[1]) else hooks[:1]
    elif len(hooks) > 1:  # the name does not say which one: the hook that sounds most like the opening
        hooks = [max(hooks, key=lambda h: hits(words(spoken(h["text"])), heard))]
    lines = [{"beat": x["beat"], "words": words(spoken(x["text"])), "raw": f"{x['text']} {x['broll']}"} for x in hooks + B.body(b)]
    if not any(x["words"] for x in lines):
        return lines, "The brief has no spoken words, so the voice was not checked against it."
    return lines, ""


def hits(want: list[str], heard: list[str]) -> float:
    return sum(m.size for m in match(want, heard).get_matching_blocks()) / max(1, len(want))


def voice(lines: list[dict], heard: list[dict]) -> list[dict]:
    """The heard words, [{word, start, end}], against the script's lines."""
    lines, out = [x for x in lines if x["words"]], []
    got = [(w, h) for h in heard for w in words(h["word"])]
    said = [w for w, _ in got]

    def flat(ls):
        return [(w, x["beat"]) for x in ls for w in x["words"]]

    all_ = flat(lines)
    found = dict.fromkeys((x["beat"] for x in lines), 0)
    for m in match([w for w, _ in all_], said).get_matching_blocks():
        for _, beat in all_[m.a:m.a + m.size]:
            found[beat] += 1
    gone = [x["beat"] for x in lines if found[x["beat"]] < max(1, .3 * len(x["words"]))]
    if len(gone) == len(lines):
        return [{"level": "bad", "at": got[0][1]["start"] if got else 0.0, "id": "", "text": "The voice does not match this brief's script."}]
    if gone:
        out.append({"level": "bad", "at": 0.0, "id": "", "text": f"Not in the voice: {', '.join(gone)}."})
    want = [w for w, _ in flat([x for x in lines if x["beat"] not in gone])]
    for op, a, b, c, d in match(want, said).get_opcodes():
        w, h = want[a:b], said[c:d]
        if op == "equal" or same(w, h):
            continue
        at = got[min(c, len(got) - 1)][1]["start"]
        close = w and h and difflib.SequenceMatcher(None, "".join(w), "".join(h)).ratio() >= .7
        if not w:
            text = f"Said but not in the script: {quote(h)}."
        elif not h:
            text = f"Missing from the voice: {quote(w)}."
        elif close:
            text = f"Listen here: the script says {quote(w)}, it sounds like {quote(h)}."
        else:
            text = f"The script says {quote(w)}, the voice says {quote(h)}."
        out.append({"level": "warn" if close else "bad", "at": at, "id": "", "text": text})
    return out


def listen(wav: Path) -> list[dict]:
    """The words in the finished sound. In its own process, so the speech model does not stay in MasterCut's memory."""
    f = Path(f"{wav}.json")
    for _ in range(2):
        try:
            return [w for s in json.loads(f.read_text(encoding="utf-8"))["segments"] for w in s.get("words") or []]
        except (OSError, ValueError, KeyError):
            r = EC.run([sys.executable, Path(__file__).with_name("transcribe.py"), wav, "--json"], env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            if r.returncode:
                raise EC.EditError((r.stderr.strip().splitlines() or ["no reason given"])[-1])
    raise EC.EditError("the speech reader wrote nothing")


# ---------- the parts of the check ----------

def bad(at: float, text: str, id_: str = "") -> dict:
    return {"level": "bad", "at": at, "text": text, "id": id_}


def warn(at: float, text: str, id_: str = "") -> dict:
    return {"level": "warn", "at": at, "text": text, "id": id_}


def label(c: dict) -> str:
    return c.get("label") or Path(c["src"]).stem


def shown(e: dict) -> list[dict]:
    """Every clip that ends up in the picture, once, in order."""
    out: dict = {}
    for _, _, c in EC.segments(e):
        if c:
            out.setdefault(c["id"], c)
    return list(out.values())


def media(e: dict) -> list[dict]:
    return [bad(c["start"], f"The file of “{label(c)}” is gone.", c["id"]) for t in e["tracks"] if not t["hidden"] for c in t["clips"]
            if c["enabled"] and c.get("src") and not Path(c["src"]).is_file()]


def gaps(e: dict) -> list[dict]:
    return [bad(a / e["fps"], f"There is no picture for {(b - a) / e['fps']:.2f} s.") for a, b, c in EC.segments(e) if not c]


def takes(e: dict, items: list[dict]) -> list[dict]:
    by = {os.path.normcase(os.path.abspath(i["path"])): i for i in items}
    out = []
    for c in shown(e):
        i = by.get(os.path.normcase(os.path.abspath(c["src"])))
        if not i:
            continue
        kind = i.get("auto") or i["bin"]
        if i["status"] == "redo":
            out.append(bad(c["start"], f"“{i['label']}” is marked to be redone.", c["id"]))
        elif kind == "3d":
            out.append(bad(c["start"], f"“{i['label']}” is still a 3D sketch.", c["id"]))
        elif kind == "clips" and i["status"] != "ok":
            out.append(warn(c["start"], f"“{i['label']}” is not approved yet.", c["id"]))
    return out


def black(e: dict) -> list[dict]:
    """Black frames inside the clips, looked for only in the part of each that is seen."""
    def look(seg):
        a, b, c = seg
        at, d, v = a / e["fps"], (b - a) / e["fps"], EC.speed(c)
        r = EC.run(["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{EC.src_at(c, at):.4f}", "-t", f"{d * v:.4f}", "-i", c["src"], "-an",
                    "-vf", "scale=160:-2,blackdetect=d=0.03:pix_th=0.1", "-f", "null", "-"])
        return [(at + float(m[1]) / v, float(m[2]) / v, c) for m in re.finditer(r"black_start:([\d.]+).*?black_duration:([\d.]+)", r.stderr)]
    segs = [s for s in EC.segments(e) if s[2] and Path(s[2]["src"]).suffix.lower() not in EC.IMAGES]
    with ThreadPoolExecutor(3) as ex:
        found = [x for xs in ex.map(look, segs) for x in xs]
    end = EC.duration(e)
    return [(warn if at + d > end - .1 else bad)(at, f"“{label(c)}” is black for {d:.2f} s" + (" at the very end." if at + d > end - .1 else "."), c["id"])
            for at, d, c in found]


def captions(e: dict, known: set[str]) -> list[dict]:
    """Empty and overlapping captions, and words that look misspelled next to the script's and the voice's words."""
    out, caps = [], sorted(e["captions"], key=lambda c: c["start"])
    for c, after in zip(caps, [*caps[1:], None]):
        if not c["text"].strip():
            out.append(bad(c["start"], "This caption is empty.", c["id"]))
        if after and after["start"] < c["end"] - 1e-3:
            out.append(bad(after["start"], f"Two captions are on screen at once: {quote(c['text'].split())} and {quote(after['text'].split())}.", after["id"]))
        if not known:
            continue
        for w in dict.fromkeys(words(c["text"])):
            if w in known or not re.search(r"[a-z]", w) or w.replace("'", "") in known:
                continue
            near = difflib.get_close_matches(w, known, 1, .75) if len(w) > 2 else []
            out.append(warn(c["start"], f"Check the spelling of “{w}”" + (f": the script or voice has “{near[0]}”." if near else ": it is not in the script or the voice."), c["id"]))
    return out


def box(e: dict, c: dict, y: float | None = None) -> tuple[float, float, float, float]:
    """About where a caption sits on a 1080x1920 screen: left, top, right, bottom."""
    st, width, rows = e["style"], 0.0, 0
    for part in c["text"].split("\n"):
        w = len(part) * st["size"] * .48
        n = max(1, -(-w // 1000))
        rows, width = rows + n, max(width, min(1000, w / n))
    mid, h = (st["y"] if y is None else y) * 1920, rows * st["size"]
    return 540 - width / 2, mid - h / 2, 540 + width / 2, mid + h / 2


def behind(app: str, b: tuple) -> list[str]:
    return [n for n, x, y, w, h in PHONE[app] if b[0] < x + w and b[2] > x and b[1] < y + h and b[3] > y]


def phone(e: dict) -> list[dict]:
    caps = [c for c in sorted(e["captions"], key=lambda c: c["start"]) if c["text"].strip()]
    if EC.shape_of(e) != "9:16" or not e["style"]["show"]:
        return []
    out = []
    for app, name in (("TikTok", "TikTok's"), ("Reels", "the Reels and Facebook")):
        hit = [(c, parts) for c in caps if (parts := behind(app, box(e, c)))]
        if not hit:
            continue
        parts = list(dict.fromkeys(p for _, ps in hit for p in ps))
        free = next((y for y in sorted(range(5, 96), key=lambda y: abs(y / 100 - e["style"]["y"])) if not any(behind(app, box(e, c, y / 100)) for c in caps)), None)
        many = "1 caption sits" if len(hit) == 1 else f"{len(hit)} captions sit"
        tip = f" Caption height {free}% is clear." if free else " Smaller or shorter captions would fit."
        out.append(warn(hit[0][0]["start"], f"{many} behind {name} {', '.join(parts)}.{tip}", hit[0][0]["id"]))
    return out


def sound(e: dict, wav: Path) -> tuple[list[dict], bool]:
    """(findings, is there any sound at all)"""
    r = EC.run(["ffmpeg", "-hide_banner", "-nostats", "-i", wav, "-af", "silencedetect=noise=-45dB:d=1.5,ebur128", "-f", "null", "-"])
    level = re.findall(r"\bI:\s+(-?[\d.]+|-inf|nan) LUFS", r.stderr)
    if r.returncode or not level:
        raise EC.EditError("the sound could not be measured")
    lufs = float(level[-1])
    if not lufs > -60:
        return [bad(0.0, "The ad has no sound.")], False
    out = []
    if lufs < QUIET:
        out.append(warn(0.0, f"The ad is quiet: {lufs:.0f} LUFS, most ads sit near -14."))
    elif lufs > LOUD:
        out.append(warn(0.0, f"The ad is very loud: {lufs:.0f} LUFS, most ads sit near -14."))
    end = EC.duration(e)
    starts = [max(0.0, float(x)) for x in re.findall(r"silence_start: (-?[\d.]+)", r.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    for a, b in zip(starts, [*ends, end]):
        out.append(warn(a, f"There is no sound for {min(b, end) - a:.1f} s."))
    return out, True


def check(pr, cut: EC.Cut, say=lambda text: None) -> dict:
    """Everything above for one sequence. pr: the studio_project.Project it belongs to."""
    e = cut.load()
    if not EC.segments(e):
        raise EC.EditError("the timeline is empty")
    say("Looking at the picture")
    out, notes, heard, lines = [*(gone := media(e)), *gaps(e), *takes(e, pr.items(True))], [], [], []
    if gone:
        notes.append("Black frames, sound and voice were not checked, because files are missing.")
    else:
        out += black(e)
        say("Measuring the sound")
        wav = EC.mix(cut, e)
        found, any_ = sound(e, wav)
        out += found
        if any_:
            say("Listening to the voice")
            try:
                heard = listen(wav)
            except EC.EditError as x:
                notes.append(f"The voice could not be read, so the words were not checked ({x}).")
            else:
                if not heard:
                    notes.append("No one speaks in this ad, so there was no voice to check.")
    said = [w for h in heard for w in words(h["word"])]
    lines, why = script(cut.proj, pr.seq(cut.seq)["name"], said)
    if why:
        notes.append(why)
    elif heard:
        out += voice(lines, heard)
    if e["captions"] and not e["style"]["show"]:
        notes.append("Captions are turned off, so they will not be in the export.")
    out += captions(e, {*said, *(w for x in lines for w in words(x["raw"]))}) + phone(e)
    return {"findings": sorted(out, key=lambda f: (f["at"], f["level"])), "notes": notes, "rev": e["rev"]}


def report(r: dict) -> str:
    rows = [f"{'PROBLEM' if f['level'] == 'bad' else 'look at'}  {f['at']:7.2f}s  {f['text']}{f' [{f['id']}]' if f['id'] else ''}" for f in r["findings"]]
    return "\n".join([*(rows or ["No problems found."]), *(f"note: {n}" for n in r["notes"])])
