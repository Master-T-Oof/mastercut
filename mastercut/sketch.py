"""Code-drawn storyboard sketches: a 9:16 stickman panel per shot, no image generation.

The user asked (2026-11-17) that storyboarding stop generating images: draw stickman sketches in code instead.
`svg(shot)` turns a storyboard.json shot into an inline SVG. It reads the shot's size, angle, action and location,
or an explicit `sketch` spec on the shot, which wins over anything read from the text:

    "sketch": {"frame": "ews|ws|mws|ms|mcu|cu|ecu",
               "pose": "stand|sit|stretch|lie|sleep|reach|none",
               "props": ["bed","fan","box_fan","window","moon","sun","lamp","ribbons","phone","text:Night 1"],
               "focus": "head|fan|hand", "split": true, "topdown": true, "smile": true, "hot": true}

How it works: one small world (a bedroom-scale stage, 90x160 units) is drawn once, then a camera zooms on the
subject by shot size (WS = whole room, CU = the face, ECU = the hand or the fan disc). Strokes don't scale, so
every panel reads as the same pen.

    python mastercut/sketch.py projects/<slug> [--out sketches.html]   # contact sheet of every shot's sketch
"""
from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path

INK, CYAN, WARM, BG, MUT = "#e8e8e8", "#4fd6e6", "#f5b700", "#161616", "#7a7a7a"
ZOOM = {"ews": 0.72, "ws": 1.0, "mws": 1.35, "ms": 1.9, "mcu": 2.6, "cu": 3.6, "ecu": 5.6}
FLOOR = 128
FAN = (80.0, 90.0)          # fan disc centre
HEADS = {"lie": (62, 103), "sleep": (62, 103), "sit": (52, 89), "stretch": (52, 89),
         "stand": (45, 86), "reach": (62, 103), "smile": (45, 86)}


def _f(v: float) -> str:
    return f"{v:.1f}".rstrip("0").rstrip(".")


def line(x1, y1, x2, y2, c=INK, w=1.6):
    return f'<line x1="{_f(x1)}" y1="{_f(y1)}" x2="{_f(x2)}" y2="{_f(y2)}" stroke="{c}" stroke-width="{w}"/>'


def path(d, c=INK, w=1.6, fill="none"):
    return f'<path d="{d}" stroke="{c}" stroke-width="{w}" fill="{fill}"/>'


def circ(x, y, r, c=INK, w=1.6, fill="none"):
    return f'<circle cx="{_f(x)}" cy="{_f(y)}" r="{_f(r)}" stroke="{c}" stroke-width="{w}" fill="{fill}"/>'


def rect(x, y, w_, h, c=INK, w=1.6, rx=0, fill="none"):
    return (f'<rect x="{_f(x)}" y="{_f(y)}" width="{_f(w_)}" height="{_f(h)}" rx="{_f(rx)}" '
            f'stroke="{c}" stroke-width="{w}" fill="{fill}"/>')


# ---------- reading a shot ----------

def _frame(size: str) -> str:
    s = (size or "").upper()
    for k in ("EWS", "ECU", "MCU", "MWS", "CU", "MS", "WS"):
        if re.search(rf"\b{k}\b", s):
            return k.lower()
    return "ms"


def spec_of(shot: dict) -> dict:
    """Read a sketch spec from the shot's text; an explicit shot['sketch'] overrides each key."""
    act = (shot.get("action") or "").lower()
    where = (shot.get("location") or "").lower()
    size = (shot.get("size") or "")
    ang = (shot.get("angle") or "").lower()
    txt = f"{act} {where}"
    person = re.search(r"\b(she|he|her|his|woman|man|girl|boy|person|they|mum|mom|dad|hand|finger)", act)
    if re.search(r"\bsleep|asleep|dozes|dozing", act):
        pose = "sleep"
    elif re.search(r"fingertip|finger|touch|taps?\b|press|hand on|reaches", act):
        pose = "reach"
    elif "stretch" in act:
        pose = "stretch"
    elif re.search(r"sits? up|sitting|\bsits\b", act):
        pose = "sit"
    elif re.search(r"\blies\b|lying|tossing|turning|in bed|stares at the ceiling", act):
        pose = "lie"
    elif person:
        pose = "lie" if "bed" in txt else "stand"
    elif re.search(r"duvet|pillow|sheets", act):
        pose = "lie"  # the bed is occupied even when the line names only the bedding
    else:
        pose = "none"
    props = []
    if re.search(r"\bbed|duvet|pillow", txt) or pose in ("lie", "sleep", "sit", "stretch"):
        props.append("bed")
    if "box fan" in txt:
        props.append("box_fan")
    if re.search(r"\bfan\b|product|disc", txt):
        props.append("fan")
    if re.search(r"night|moon", txt):
        props += ["window", "moon"]
    if re.search(r"sunrise|morning|sunlight|\bsun\b|dawn", txt):
        props += ["window", "sun"]
    if "lamp" in txt:
        props.append("lamp")
    if re.search(r"ribbon|\bair\b|airflow|breeze|cyan|\bcool|whoosh", act):
        props.append("ribbons")
    if re.search(r"\brings?\b|circl|loop", act):
        props.append("rings")
    if "phone" in txt:
        props.append("phone")
    fr = _frame(size)
    if re.search(r"hero|product", f"{size} {act}".lower()) and pose == "none":
        focus = "fan"
    elif pose == "reach" and fr in ("cu", "ecu", "mcu"):
        focus = "hand"
    elif pose == "none" and "fan" in props:
        focus = "fan"
    else:
        focus = "head"
    sp = {"frame": fr, "pose": pose, "props": list(dict.fromkeys(props)), "focus": focus,
          "split": "split" in f"{size} {act}".lower(), "topdown": bool(re.search(r"top-down|overhead|bird", f"{size} {ang}".lower())),
          "smile": bool(re.search(r"smil|grin|laugh", act)), "hot": bool(re.search(r"sweat|hot\b|kicks off|throws off", act))}
    sp.update({k: v for k, v in (shot.get("sketch") or {}).items()})
    return sp


# ---------- the world ----------

def room(props: list[str]) -> list[str]:
    out = [line(-300, FLOOR, 400, FLOOR, MUT, 1.2)]
    if "window" in props:
        out += [rect(22, 38, 24, 28, INK, 1.4), line(34, 38, 34, 66, INK, 1), line(22, 52, 46, 52, INK, 1)]
        if "moon" in props:
            out.append(path("M28 42 a5 5 0 1 0 6 7 a4 4 0 1 1 -6 -7z", WARM, 1.2, "none"))
        if "sun" in props:
            out += [circ(40, 59, 3.4, WARM, 1.3)] + [line(40 + 5 * dx, 59 + 5 * dy, 40 + 7 * dx, 59 + 7 * dy, WARM, 1)
                                                    for dx, dy in ((1, 0), (-1, 0), (0, -1), (.7, -.7), (-.7, -.7))]
    if "lamp" in props:
        out += [rect(4, 114, 12, 14, INK, 1.3), line(10, 114, 10, 104, INK, 1.3),
                path("M5 104 L15 104 L12.5 97 L7.5 97 Z", WARM, 1.3), circ(10, 106, 9, WARM, .5)]
    if "bed" in props:
        out += [rect(18, 112, 52, 10, INK, 1.6, 2), line(70, 96, 70, FLOOR), line(18, 114, 18, FLOOR),
                line(22, 122, 22, FLOOR), line(66, 122, 66, FLOOR), rect(58, 106, 10, 6, INK, 1.3, 3)]
    if "fan" in props:
        x, y = FAN
        out += [rect(x - 3.5, y + 5, 7, FLOOR - y - 7, INK, 1.6, 3), line(x - 6, FLOOR, x + 6, FLOOR, INK, 1.8),
                circ(x, y, 5.2, INK, 1.6), circ(x, y, 2.4, CYAN, 1.2), circ(x, y, .6, CYAN, 1, CYAN)]
    if "box_fan" in props:
        out += [rect(70, 106, 18, 18, INK, 1.6, 2), circ(79, 115, 7, INK, 1.2),
                line(74, 110, 84, 120, INK, 1), line(84, 110, 74, 120, INK, 1), line(79, 124, 79, FLOOR)]
    return out


def ribbons(to: tuple[float, float]) -> list[str]:
    x0, y0 = FAN
    tx, ty = to
    out = []
    for k, off in enumerate((-4, 0, 4)):
        mx = (x0 + tx) / 2
        d = (f"M{_f(x0 - 5)} {_f(y0 + off * .6)} C{_f(mx + 4)} {_f(y0 + off - 6)} {_f(mx - 2)} {_f(ty + off + 6)} "
             f"{_f(tx + 6)} {_f(ty + off * .7)}")
        out.append(path(d, CYAN, 1.3 if k != 1 else 1.6))
    return out


def air(props: list[str]) -> list[str]:
    """Air with no fan in shot: a room-wide loop for 'loop/circle/ring' wording, else waves over the bed."""
    if "rings" in props:
        return [path("M45 34 C88 36 88 126 45 126 C4 126 4 36 41 34", CYAN, 1.5),
                path("M38 31 L43 34 L38 37", CYAN, 1.5)]
    return [path(f"M8 {y} q8 -5 16 0 t16 0 t16 0 t16 0 t16 0", CYAN, 1.4 if k != 1 else 1.7)
            for k, y in enumerate((92, 99, 106))]


def face(hx, hy, r, closed: bool, smile: bool) -> list[str]:
    e = r * .38
    if closed:
        eyes = [path(f"M{_f(hx - e - 1.2)} {_f(hy - .6)} q1.2 1 2.4 0", INK, .9),
                path(f"M{_f(hx + e - 1.2)} {_f(hy - .6)} q1.2 1 2.4 0", INK, .9)]
    else:
        eyes = [circ(hx - e, hy - .8, .55, INK, .8, INK), circ(hx + e, hy - .8, .55, INK, .8, INK)]
    mouth = (path(f"M{_f(hx - 1.8)} {_f(hy + 1.8)} q1.8 1.6 3.6 0", INK, .9) if smile
             else line(hx - 1.2, hy + 2.2, hx + 1.2, hy + 2.2, INK, .8))
    return eyes + [mouth]


def figure(pose: str, smile=False, hot=False, detail=False) -> list[str]:
    if pose == "none":
        return []
    hx, hy = HEADS.get(pose, HEADS["stand"])
    r = 4.6
    out = []
    if pose in ("lie", "sleep", "reach"):
        out += [circ(hx, hy, r), line(hx - r, hy + 2, 32, hy + 4), line(32, hy + 4, 22, hy + 6), line(32, hy + 4, 22, hy + 3),
                path(f"M{_f(hx - 8)} {_f(hy + 1)} L26 {_f(hy + 1)} L22 {_f(hy + 8)} L{_f(hx - 6)} {_f(hy + 8)}", MUT, 1.1)]
        if pose == "reach":
            out += [line(hx - 6, hy + 3, FAN[0] - 4.6, FAN[1] + 2.2), circ(FAN[0] - 4.2, FAN[1] + 2, 1.1, INK, 1.2, BG)]
        else:
            out.append(line(hx - 6, hy + 3, hx - 14, hy + 6))
        if pose == "sleep":
            out.append(f'<text x="{_f(hx - 2)}" y="{_f(hy - 8)}" fill="{MUT}" font-size="5" font-family="DM Mono,monospace">z z</text>')
    elif pose in ("sit", "stretch"):
        hip = (hx, 110)
        out += [circ(hx, hy, r), line(hx, hy + r, *hip), line(*hip, 28, 110), path("M18 108 L44 108", MUT, 1.1)]
        if pose == "stretch":
            out += [line(hx, hy + 9, hx - 8, hy - 8), line(hx, hy + 9, hx + 8, hy - 8)]
        else:
            out += [line(hx, hy + 9, hx - 8, hy + 16), line(hx, hy + 9, hx + 6, hy + 17)]
    else:  # stand / smile
        neck, hip = hy + r, hy + 24
        out += [circ(hx, hy, r), line(hx, neck, hx, hip), line(hx, hip, hx - 6, FLOOR), line(hx, hip, hx + 6, FLOOR),
                line(hx, neck + 5, hx - 8, neck + 15), line(hx, neck + 5, hx + 8, neck + 15)]
    if detail:
        out += face(hx, hy, r, pose == "sleep", smile)
    if hot:
        out += [path(f"M{_f(hx + 6)} {_f(hy - 4)} q1 2 0 3 q-1 -1 0 -3z", CYAN, .9, CYAN),
                path(f"M{_f(hx - 7)} {_f(hy - 2)} q1 2 0 3 q-1 -1 0 -3z", CYAN, .9, CYAN)]
    return out


def topdown(sp: dict) -> list[str]:
    out = []
    if "moon" in sp["props"]:  # moonlight patch on the floor beside the bed
        out.append(path("M70 92 L86 88 L88 116 L72 120 Z", WARM, 1.1, "none").replace("/>", ' stroke-dasharray="2 2"/>'))
    out += [rect(22, 26, 46, 108, INK, 1.6, 3), rect(30, 30, 30, 12, INK, 1.3, 4), line(22, 78, 68, 78, MUT, 1.1)]
    if "rings" in sp["props"] or "ribbons" in sp["props"]:
        out += [f'<ellipse cx="45" cy="80" rx="{rx}" ry="{ry}" fill="none" stroke="{CYAN}" stroke-width="1.3"/>'
                for rx, ry in ((33, 62), (39, 70))]
    if sp["pose"] != "none" or "bed" in sp["props"]:
        out += [circ(45, 48, 6), line(45, 54, 45, 92), line(45, 92, 39, 118), line(45, 92, 51, 118)]
        if sp["pose"] in ("stretch",):
            out += [line(45, 60, 33, 40), line(45, 60, 57, 40)]
        else:
            out += [line(45, 60, 36, 78), line(45, 60, 54, 78)]
    if "fan" in sp["props"]:
        out += [circ(78, 44, 6, INK, 1.6), circ(78, 44, 2.6, CYAN, 1.2)]
        if "ribbons" in sp["props"]:
            out += [path(f"M72 {44 + o} C64 {40 + o} 58 {52 + o} 52 {48 + o}", CYAN, 1.3) for o in (-3, 0, 3)]
    return out


def scene(sp: dict, w: float = 90) -> str:
    """One camera on the world. Returns an <svg> fragment sized 90x160 (the caller may nest it narrower)."""
    if sp.get("topdown"):
        body = topdown(sp)
        return f'<g>{"".join(body)}</g>'
    z = ZOOM.get(sp["frame"], 1.9)
    pose = sp["pose"]
    head = HEADS.get(pose, HEADS["stand"])
    focus = {"fan": FAN, "hand": (FAN[0] - 5, FAN[1] + 2)}.get(sp["focus"], head if pose != "none" else FAN)
    if z <= 1.0:
        focus = (48, 84)
    elif z < 1.5:
        focus = ((focus[0] + 48) / 2, (focus[1] + 90) / 2)
    parts = room(sp["props"])
    if "ribbons" in sp["props"] and "fan" in sp["props"]:
        parts += ribbons(head if pose != "none" else (40, 96))
    elif "ribbons" in sp["props"] or "rings" in sp["props"]:
        parts += air(sp["props"])
    parts += figure(pose, sp.get("smile"), sp.get("hot"), detail=z >= 2.0)
    if "phone" in sp["props"] and pose != "none":
        parts.append(rect(head[0] - 9, head[1] + 9, 3, 5, INK, 1, .6))
    tf = f"translate({_f(w / 2)} 74) scale({_f(z)}) translate({_f(-focus[0])} {_f(-focus[1])})"
    ink = "".join(parts).replace(' stroke-width="', ' vector-effect="non-scaling-stroke" stroke-width="')
    return f'<g transform="{tf}">{ink}</g>'


def svg(shot: dict, label: bool = True) -> str:
    sp = spec_of(shot)
    n = html.escape(str(shot.get("n") or shot.get("id") or ""))
    fr = "TOP" if sp.get("topdown") else sp["frame"].upper()
    if sp.get("split"):
        left = dict(sp, props=[p for p in sp["props"] if p != "fan"] + (["box_fan"] if "box_fan" not in sp["props"] else []),
                    pose="sit" if sp["pose"] != "none" else "none", hot=True, smile=False, focus="head")
        right = dict(sp, props=[p for p in sp["props"] if p != "box_fan"] + (["fan"] if "fan" not in sp["props"] else []),
                     pose="sleep" if sp["pose"] != "none" else "none", hot=False)
        if "ribbons" not in right["props"]:
            right["props"].append("ribbons")
        body = (f'<svg x="0" y="0" width="45" height="160" viewBox="22.5 0 45 160" overflow="hidden">{scene(left)}</svg>'
                f'<svg x="45" y="0" width="45" height="160" viewBox="22.5 0 45 160" overflow="hidden">{scene(right)}</svg>'
                + line(45, 0, 45, 160, MUT, 1))
    else:
        body = scene(sp)
    extra = ""
    texts = [p[5:] for p in sp["props"] if p.startswith("text:")]
    if texts:
        extra += (f'<rect x="10" y="22" width="70" height="12" rx="2" fill="#000" fill-opacity=".55"/>'
                  f'<text x="45" y="30.5" fill="#fff" font-size="5.5" text-anchor="middle" font-family="Instrument Sans,sans-serif">'
                  f'{html.escape(texts[0][:34])}</text>')
    if label:
        extra += (f'<rect x="4" y="4" width="{_f(8 + 3.3 * len(fr + n))}" height="9" rx="2" fill="#000" fill-opacity=".6"/>'
                  f'<text x="7" y="10.6" fill="#fff" font-size="5.2" font-family="DM Mono,monospace">{n} {fr}</text>')
    return (f'<svg class="sk" viewBox="0 0 90 160" xmlns="http://www.w3.org/2000/svg" preserveAspectRatio="xMidYMid meet" '
            f'stroke-linecap="round" stroke-linejoin="round"><rect width="90" height="160" fill="{BG}"/>'
            f'<g>{body}</g>{extra}</svg>')


# ---------- contact sheet ----------

def _shots(proj: Path) -> list[dict]:
    j = json.loads((proj / "05-storyboard/storyboard.json").read_text(encoding="utf-8"))
    return j.get("shots") or [s for sc in j.get("scenes", []) for s in sc.get("shots", [])]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("project")
    ap.add_argument("--out", default=None, help="default: <project>/05-storyboard/sketches.html")
    a = ap.parse_args()
    proj = Path(a.project)
    out = Path(a.out) if a.out else proj / "05-storyboard/sketches.html"
    cells = "".join(f'<figure>{svg(s)}<figcaption><b>{html.escape(str(s.get("n", "")))}</b> '
                    f'{html.escape((s.get("size") or "") + " · " + (s.get("action") or ""))[:180]}</figcaption></figure>'
                    for s in _shots(proj))
    out.write_text("<!doctype html><meta charset=utf-8><title>Sketches</title><style>body{background:#0a0a0a;color:#ddd;"
                   "font:13px system-ui;margin:16px}main{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:14px}"
                   "figure{margin:0}svg{width:100%;border-radius:8px;border:1px solid #2a2a2a;display:block}"
                   "figcaption{margin-top:6px;color:#999;font-size:12px;line-height:1.35}</style><main>"
                   f"{cells}</main>", encoding="utf-8")
    print(f"sketches: {out}")


if __name__ == "__main__":
    main()
