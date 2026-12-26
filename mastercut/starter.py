"""Starting an ad: its folders, script file and first board, word timings, automatic captions, and the voice-over track."""
from __future__ import annotations

import difflib
import json
import re
import shutil
import subprocess
from pathlib import Path

STD_DIRS = ["00-inputs/brief", "00-inputs/refs", "00-inputs/assets", "01-analysis/vo", "03-assets/vo",
            "05-storyboard/stills", "05-storyboard/timeline", "08-edit"]
AUDIO_EXT = (".wav", ".mp3", ".m4a", ".aac")
CAPTION_MAX_CHARS = 18      # one line, ~18 chars; hard cap 20 (a single long word may exceed it)
CAPTION_HARD_CHARS = 20
CAPTION_MAX_SEC = 1.6
CAPTION_PAUSE = 0.25        # a gap this long between words is a natural break
CAPTION_MIN_SEC = 0.3       # shorter cues flash: merged into a neighbour
CAPTION_LEAD = 2 / 30       # cue starts 2 frames before the word
EST_WPS = 2.5               # speaking speed when there is no voice-over yet
CARD_BASE, CARD_PER_WORD, CARD_MIN, CARD_MAX = 1.0, 0.22, 1.5, 6.0  # seconds an on-screen text card stays


def norm(t: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", t.lower().replace("-", " ").replace("&", " and "))


def new_track(tid: str, kind: str, locked: bool = False) -> dict:
    return {"id": tid, "kind": kind, "brief": "", "locked": locked, "hidden": False, "clips": []}


def seed_from_edl(proj: Path) -> dict:
    tracks = [new_track("V1", "video"), new_track("V2", "video"), new_track("V3", "video")]
    edl_p = proj / "08-edit" / "edl.json"
    fps, W, H = 30, 1080, 1920
    if edl_p.exists():
        edl = json.loads(edl_p.read_text(encoding="utf-8"))
        fps, W, H = edl.get("fps", 30), edl.get("width", 1080), edl.get("height", 1920)
        n = 0
        for v in edl.get("video", []):
            mp = resolve_media_path(proj, v.get("media"))
            n += 1
            tracks[0]["clips"].append({
                "id": f"c{n}", "start": v["start"], "end": v["end"], "src": str(mp or v.get("media") or ""),
                "in": float(v.get("in") or 0), "clip_id": v.get("clip_id", ""),
                "label": f"{v.get('shot', '')} {Path(str(v.get('media') or '')).stem}".strip()[:80],
                "enabled": True, "note": "", "thumb": ""})
            for k, alt in enumerate((v.get("alts") or [])[:2]):
                amp = resolve_media_path(proj, alt.get("media"))
                n += 1
                tracks[1 + k]["clips"].append({
                    "id": f"c{n}", "start": v["start"], "end": v["end"], "src": str(amp or alt.get("media") or ""),
                    "in": float(alt.get("in") or 0), "clip_id": alt.get("clip_id", ""),
                    "label": f"ALT {v.get('shot', '')} {alt.get('label') or Path(str(alt.get('media') or '')).stem}"[:80],
                    "enabled": False, "note": "", "thumb": ""})
    return {"fps": fps, "width": W, "height": H, "tracks": tracks, "directions": []}


def resolve_media_path(project: Path, media_str: str | None) -> Path | None:
    if not media_str:
        return None
    p = Path(media_str)
    if p.is_absolute():
        return p
    return project / media_str


def r3(x: float) -> float:
    return float(round(float(x), 3))


def _cap_word(t: str) -> str:
    """Caption text drops punctuation (keeps in-word apostrophes, hyphens, %, $ and decimals)."""
    t = re.sub(r"[.,](?!(?<=\d[.,])\d)|[!?;:\"“”…()\[\]]|[–—]", "", t)
    return t.strip("'‘’ ")


def chunk_captions(words: list, spans: list[tuple[int, int]], blocked: list[tuple[float, float]] | None = None
                   ) -> list[dict]:
    """One line per cue (~18 chars, max 20), no punctuation, broken at pauses and clause ends, flash cues merged,
    each cue led in 2 frames early. Cues are dropped where hook text or the end card is on screen (`blocked`)."""
    groups: list[list] = []
    for a, b in spans:
        cur: list = []
        for w in words[a:b + 1]:
            txt = _cap_word(w[0])
            if not txt:
                continue
            if cur:
                line = " ".join(x[3] for x in cur) + " " + txt
                pause = w[1] - cur[-1][2] >= CAPTION_PAUSE
                clause = bool(re.search(r"[.,!?;:–—]$", cur[-1][0]))
                if len(line) > CAPTION_MAX_CHARS or pause or clause or w[2] - cur[0][1] > CAPTION_MAX_SEC:
                    groups.append(cur)
                    cur = []
            cur.append((w[0], w[1], w[2], txt))
        if cur:
            groups.append(cur)

    def fits(g1: list, g2: list) -> bool:
        return len(" ".join(x[3] for x in g1 + g2)) <= CAPTION_HARD_CHARS

    merged: list[list] = []
    for g in groups:  # merge flash cues into the previous cue when the line still fits
        if merged and (g[-1][2] - g[0][1] < CAPTION_MIN_SEC or merged[-1][-1][2] - merged[-1][0][1] < CAPTION_MIN_SEC) \
                and fits(merged[-1], g) and g[0][1] - merged[-1][-1][2] < CAPTION_PAUSE * 2:
            merged[-1] = merged[-1] + g
        else:
            merged.append(g)

    caps, prev_end = [], 0.0
    for g in merged:
        start, end = g[0][1], g[-1][2]
        if end - start < CAPTION_MIN_SEC:  # still a flash (could not merge): hold it to the minimum
            end = start + CAPTION_MIN_SEC
        start = max(start - CAPTION_LEAD, prev_end, 0.0)
        if blocked and any(start < be and end > bs for bs, be in blocked):
            continue
        caps.append({"start": r3(start), "end": r3(end), "text": " ".join(x[3] for x in g)})
        prev_end = end
    for c, n in zip(caps, caps[1:]):  # a held flash cue never overlaps the next one
        c["end"] = min(c["end"], n["start"])
    return caps


def edit_dir(project: Path) -> Path:
    d = project / "08-edit"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_vo_audio(project: Path) -> Path | None:
    """Find the project's full VO audio across all standard locations, or join numbered VO segments."""
    for pat in (
        "08-edit/vo.*",
        "01-analysis/vo/vo.*",
        "03-assets/vo/vo_full*",
        "00-inputs/assets/vo.*",
    ):
        matches = sorted(
            f for f in project.glob(pat)
            if f.is_file() and f.suffix.lower() in AUDIO_EXT and f.stem != "vo_norm"
        )
        if matches:
            return matches[-1]
    parts = sorted(project.glob("03-assets/vo/[0-9][0-9]_*.wav"))
    if parts:
        out_vo = edit_dir(project) / "vo_joined.wav"
        if out_vo.is_file() and all(out_vo.stat().st_mtime >= p.stat().st_mtime for p in parts):
            return out_vo
        lst = edit_dir(project) / "_vo_concat.txt"
        lst.write_text("".join("file '" + str(p.resolve()).replace("'", "'\\''") + "'\n" for p in parts), encoding="utf-8")
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                            "-i", str(lst), "-c:a", "pcm_s16le", str(out_vo)], capture_output=True, text=True)
        lst.unlink(missing_ok=True)
        if r.returncode == 0 and out_vo.is_file():
            return out_vo
    return None


def ensure_normalized_vo(project: Path, vo_src: Path, target_lufs: float = -14.0) -> Path:
    """Normalize VO audio to target_lufs (-14.0 LUFS, -1.5 dBFS TP) cached at 08-edit/vo_norm.wav."""
    norm_out = edit_dir(project) / "vo_norm.wav"
    if norm_out.is_file() and norm_out.stat().st_mtime >= vo_src.stat().st_mtime:
        return norm_out
    if not shutil.which("ffmpeg"):
        return vo_src
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(vo_src),
         "-af", f"loudnorm=I={target_lufs}:TP=-1.5:LRA=7",
         "-ar", "48000", "-c:a", "pcm_s16le", str(norm_out)],
        capture_output=True, text=True,
    )
    return norm_out if (r.returncode == 0 and norm_out.is_file()) else vo_src


def align(line: str, ws: list[dict]) -> list[dict]:
    """The words of `line`, each with the time it was heard (s, e) or None when it wasn't matched."""
    script = norm(line)
    heard = [w["w"] for w in ws]
    sm = difflib.SequenceMatcher(a=script, b=heard, autojunk=False)
    pos = {blk.a + k: blk.b + k for blk in sm.get_matching_blocks() for k in range(blk.size)}
    return [{"w": w, "s": ws[pos[i]]["s"] if i in pos else None, "e": ws[pos[i]]["e"] if i in pos else None}
            for i, w in enumerate(script)]


def fill_words(line: str, ws: list[dict]) -> list[dict]:
    """Aligned words; an unmatched word takes an even share of the gap between its matched neighbours (`guess`)."""
    al = align(line, ws)
    n = len(al)
    i = 0
    while i < n:
        if al[i]["s"] is not None:
            i += 1
            continue
        j = i
        while j < n and al[j]["s"] is None:
            j += 1
        a = al[i - 1]["e"] if i > 0 and al[i - 1]["e"] is not None else 0.0
        b = al[j]["s"] if j < n else (ws[-1]["e"] if ws else a + 0.4 * (j - i))
        step = max(0.0, (b - a)) / (j - i) if b > a else 0.3
        for k in range(i, j):
            al[k]["s"], al[k]["e"], al[k]["guess"] = round(a + (k - i) * step, 3), round(a + (k - i + 1) * step, 3), True
        i = j
    return al


def parse_words(data) -> list[dict]:
    """vo-words.json in either shape (segments with [w, s, e] / {word, start, end}, or a bare list) → [{w, s, e}]."""
    segs = data.get("segments", data.get("words", [])) if isinstance(data, dict) else data
    out = []
    for seg in segs or []:
        items = seg["words"] if isinstance(seg, dict) and isinstance(seg.get("words"), list) else [seg]
        for x in items:
            if isinstance(x, (list, tuple)) and len(x) >= 3:
                w, s, e = x[0], x[1], x[2]
            elif isinstance(x, dict):
                w = x.get("w", x.get("word", x.get("text", "")))
                s, e = x.get("s", x.get("start")), x.get("e", x.get("end"))
            else:
                continue
            if s is None or e is None:
                continue
            toks = norm(str(w))
            step = (float(e) - float(s)) / max(1, len(toks))
            for i, t in enumerate(toks):
                out.append({"w": t, "s": round(float(s) + i * step, 3), "e": round(float(s) + (i + 1) * step, 3)})
    return out


def estimate_words(text_tokens: list[str]) -> list[dict]:
    t, out = 0.3, []
    for tok in text_tokens:
        out.append({"w": tok, "s": round(t, 3), "e": round(t + 1 / EST_WPS * 0.9, 3)})
        t += 1 / EST_WPS
    return out


def script_mode(proj: Path) -> str:
    """`**Mode:** text-overlay` in 02-script*.md switches timing to text cards; anything else is VO."""
    for f in sorted(proj.glob("02-script*.md")):
        m = re.search(r"^\*\*Mode:\*\*\s*([\w-]+)", f.read_text(encoding="utf-8", errors="replace"), re.M | re.I)
        if m:
            return m.group(1).lower()
    return "vo"


def card_secs(card: str) -> float:
    return round(min(CARD_MAX, max(CARD_MIN, CARD_BASE + CARD_PER_WORD * len(card.split()))), 2)


def estimate_cards(lines: list[dict]) -> list[dict]:
    """Word timings for on-screen text cards: each line splits into cards on ' / ', each card held card_secs()."""
    t, out = 0.3, []
    for ln in lines:
        for card in re.split(r"\s+/\s+", ln["text"]):
            toks = [tk for dw in card.split() for tk in norm(dw)]
            if not toks:
                continue
            d = card_secs(card)
            step = d / len(toks)
            for i, tk in enumerate(toks):
                out.append({"w": tk, "s": round(t + i * step, 3), "e": round(t + (i + 1) * step - 0.02, 3)})
            t += d
    return out


def estimate_timing(proj: Path, lines: list[dict]) -> tuple[list[dict], str]:
    """No VO: time the script by reading speed (text-overlay mode) or by an assumed speaking rate."""
    if script_mode(proj) == "text-overlay":
        return estimate_cards(lines), (f"text cards: {CARD_BASE:g} s + {CARD_PER_WORD:g} s a word, "
                                       f"{CARD_MIN:g}-{CARD_MAX:g} s per card (trial)")
    return estimate_words([t for ln in lines for t in norm(ln["text"])]), f"estimated at {EST_WPS} words/s"


def align_lines(lines: list[dict], ws: list[dict]) -> None:
    """Times every display word of the script (in place): line['words'] = [{t, s, e, g}], line['s'], line['e']."""
    tokens, owner, disp = [], [], []
    for li, ln in enumerate(lines):
        dl = []
        for dw in ln["text"].split():
            toks = norm(dw)
            if not toks:  # a dash or a lone symbol rides on its neighbour
                if dl:
                    dl[-1]["t"] += " " + dw
                    continue
                dl.append({"t": dw, "n": 0, "pre": True})
                continue
            if dl and dl[-1].get("pre"):
                dl[-1].update(t=dl[-1]["t"] + " " + dw, pre=False)
            else:
                dl.append({"t": dw, "n": 0})
            for tok in toks:
                tokens.append(tok)
                owner.append((li, len(dl) - 1))
                dl[-1]["n"] += 1
        disp.append(dl)
    al = fill_words(" ".join(tokens), ws) if ws else []
    if len(al) != len(tokens):
        al = [{"w": t, "s": None, "e": None} for t in tokens]
    for (li, wi), a in zip(owner, al):
        d = disp[li][wi]
        if a["s"] is None:
            continue
        d["s"] = min(d.get("s", a["s"]), a["s"])
        d["e"] = max(d.get("e", a["e"]), a["e"])
        d["g"] = d.get("g", False) or bool(a.get("guess"))
    last = 0.0
    for li, ln in enumerate(lines):
        words = []
        for d in disp[li]:
            s = d.get("s", last)
            e = d.get("e", s + 0.2)
            words.append({"t": d["t"], "s": round(s, 3), "e": round(max(e, s + 0.05), 3), "g": d.get("g", "s" not in d)})
            last = e
        ln["words"] = words
        ln["s"] = words[0]["s"] if words else last
        ln["e"] = words[-1]["e"] if words else last


def write_verbatim_script_md(proj: Path, title: str, beats: list[dict], source_label: str,
                             hooks: list[dict] | None = None, mode: str = "vo") -> Path:
    """Machine-copied script: status stays pending until the user confirms it matches the brief (the gate)."""
    out = proj / "02-script.md"
    lines = [
        f"# Script: {title} (verbatim from brief)",
        "",
        f"**Source:** `{source_label}` — copied word-for-word (never rewritten).",
        "**Status:** pending — user to confirm it matches the brief",
    ]
    if mode == "text-overlay":
        lines.append("**Mode:** text-overlay — no VO; each line is on-screen text over B-roll and music "
                     "(` / ` splits a line into cards)")
    lines += ["", "## Script", ""]

    def block(rows: list[dict]) -> None:
        for b in rows:
            note = f" ({b['broll']})" if b.get("broll") else ""
            lines.append(f"**{b['beat'] or 'BEAT'}**{note}")
            lines.append(f"> {b['text']}")
            lines.append("")

    block(beats)
    if hooks:
        lines += ["## Hook variants", "", "Each replaces the first beat above in its own cut (A/B).", ""]
        block(hooks)
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def build_initial_storyboard(proj: Path, title: str, client: str, aspect: str, beats: list[dict], ws: list[dict],
                             hooks: list[dict] | None = None) -> Path:
    """Create an initial beat-aligned 05-storyboard/storyboard.json if one does not exist yet.

    `hooks` are the other hooks: scenes of their own right after the first beat, each timed from 0 because each one
    replaces that beat in its own cut."""
    sb_path = proj / "05-storyboard" / "storyboard.json"
    if sb_path.exists():
        return sb_path
    overlay = script_mode(proj) == "text-overlay"
    scenes = []
    beat_list = []

    def timed(rows: list[dict], ws: list[dict]) -> list[dict]:
        lines = [{"beat": b["beat"], "note": b.get("broll", ""), "text": b["text"]} for b in rows]
        align_lines(lines, ws or estimate_timing(proj, lines)[0])
        return lines

    lines = timed(beats, ws)
    lines[1:1] = [dict(ln, variant=True) for h in hooks or [] for ln in timed([h], [])]
    for idx, ln in enumerate(lines, 1):
        bname = ln["beat"] or f"BEAT {idx}"
        s0 = round(float(ln["s"]), 2)
        s1 = round(float(ln["e"]), 2)
        dur = round(max(1.5, s1 - s0), 2)
        if not ln.get("variant"):
            beat_list.append({"name": bname, "start": s0, "end": s1})

        # Split beats longer than 6.5s into 2 shots (~3-4s each) at sentence/clause boundaries
        words = ln.get("words") or []
        shots = []
        cards = [[]]
        for w in words:  # align_lines hangs a lone " /" on the word before it: that word ends a card
            if w["t"] == "/":
                cards.append([])
            elif w["t"].endswith(" /"):
                cards[-1].append(dict(w, t=w["t"][:-2]))
                cards.append([])
            else:
                cards[-1].append(w)
        cards = [c for c in cards if c]
        if overlay and len(cards) > 1:  # text-overlay: one shot per card
            for ci, c in enumerate(cards):
                c0 = round(float(c[0]["s"]), 2)
                c1 = round(float(cards[ci + 1][0]["s"]), 2) if ci + 1 < len(cards) else s1
                shots.append({"n": f"{idx}{chr(65 + ci)}", "beat": bname, "start": c0, "dur": round(max(1.0, c1 - c0), 2),
                              "size": "MS", "angle": "eye level", "move": "static",
                              "action": ln["note"] or f"{bname} — card {ci + 1}",
                              "vo": " ".join(w["t"] for w in c), "transition": "cut"})
        elif dur > 6.5 and len(words) >= 6:
            mid = len(words) // 2
            w_first, w_second = words[:mid], words[mid:]
            t_mid = round(float(w_second[0]["s"]), 2)
            shots.append({
                "n": f"{idx}A",
                "beat": bname,
                "start": s0,
                "dur": round(max(1.0, t_mid - s0), 2),
                "size": "MS",
                "angle": "eye level",
                "move": "static",
                "action": ln["note"] or f"{bname} — part 1",
                "vo": " ".join(w["t"] for w in w_first),
                "transition": "cut",
            })
            shots.append({
                "n": f"{idx}B",
                "beat": bname,
                "start": t_mid,
                "dur": round(max(1.0, s1 - t_mid), 2),
                "size": "CU",
                "angle": "eye level",
                "move": "static",
                "action": ln["note"] or f"{bname} — part 2",
                "vo": " ".join(w["t"] for w in w_second),
                "transition": "cut",
            })
        else:
            shots.append({
                "n": f"{idx}A",
                "beat": bname,
                "start": s0,
                "dur": dur,
                "size": "MS",
                "angle": "eye level",
                "move": "static",
                "action": ln["note"] or f"{bname} visual",
                "vo": ln["text"],
                "transition": "cut",
            })
        if overlay:
            for sh in shots:
                sh["text"] = sh.pop("vo")
        scenes.append({"name": f"{bname} ({s0:.1f}s-{s1:.1f}s)",
                       "note": f"{'TEXT' if overlay else 'VO'}: {ln['text']}", "shots": shots})

    sb = {
        "title": title,
        "client": client,
        "format": "Text-overlay B-roll (music only)" if overlay else "VO-led B-roll montage",
        "aspect": aspect,
        "logline": f"Initial beat-aligned board for {title}.",
        "concept": "Verbatim text cards timed by reading speed (trial)." if overlay
                   else "Verbatim script aligned to VO timings.",
        "beats": beat_list,
        "scenes": scenes,
    }
    sb_path.parent.mkdir(parents=True, exist_ok=True)
    sb_path.write_text(json.dumps(sb, indent=2, ensure_ascii=False), encoding="utf-8")
    return sb_path
