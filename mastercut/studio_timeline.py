"""The studio timeline: one painted widget with captions, video and sound tracks.

The ruler steps, source filmstrip and edge handles follow the approach of lossless-studio's timeline
(github.com/purmarili/lossless-studio, MIT, (c) 2026 Jemali Vashakmadze).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

import edit_core as EC
from studio_look import C, font, icon_font, ICON

HEAD, RULER, GAP, EDGE, SNAP = 116, 30, 4, 8, 8
STEPS = [1 / 30, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600]
CAPS = "captions"
CURSOR = {"razor": Qt.CursorShape.CrossCursor, "hand": Qt.CursorShape.OpenHandCursor, "zoom": Qt.CursorShape.CrossCursor,
          "slip": Qt.CursorShape.SizeHorCursor, "slide": Qt.CursorShape.SizeHorCursor, "forward": Qt.CursorShape.SizeHorCursor}


def clock(t: float, fps: int | None = None) -> str:
    m, s = divmod(max(0.0, t), 60)
    return f"{int(m)}:{int(s):02d}" + (f":{int(round((s % 1) * fps, 3)):02d}" if fps else "")


class Timeline(QWidget):
    seek = Signal(int, bool)            # frame, still dragging
    selected = Signal(list)             # clip or caption ids
    ops = Signal(list)                  # edits for Cut.apply
    menu = Signal(object, str, float)   # global position, clip id, second
    dropped = Signal(list, str, float, bool)  # clips to add, track, second, make room for them (Ctrl)
    used = Signal()                     # clicked: the keys work on this panel now

    def __init__(self, media, parent=None):
        super().__init__(parent)
        self.media, self.e = media, None
        self.names: dict[str, str] = {}     # {path: name}, from the project
        self.pps, self.x0, self.y0, self.pos = 40.0, 0.0, 0.0, 0
        self.sel: list[str] = []
        self.tied: set = set()              # the linked sound or picture of what is selected
        self.drag: dict | None = None
        self.ghost: dict | None = None      # the cut as the drag would leave it
        self.tool, self.magnet = "select", True
        self.blade: tuple | None = None     # where the razor would cut
        self.hover = ("", "")
        self.flash: dict[str, int] = {}
        self.drop: tuple | None = None
        self.fitted = False
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMinimumHeight(150)
        media.ready.connect(self.update)
        self.fade = QTimer(self, interval=40, timeout=self._fade)

    # ---------- data ----------
    def set_cut(self, e: dict | None, fresh: bool = False):
        self.e, self.drag, self.ghost, self.blade = e, None, None, None
        if fresh:
            self.sel, self.fitted, self.y0, self.pos = [], False, 0.0, 0
        ids = {c["id"] for _, c in self.items()}
        self.sel = [s for s in self.sel if s in ids]
        if e and not self.fitted and self.width() > 300:
            self.fit()
        self.update()

    def items(self):
        if self.e:
            for t in self.e["tracks"]:
                for c in t["clips"]:
                    yield t["id"], c
            for c in self.e["captions"]:
                yield CAPS, c

    def name(self, c: dict) -> str:
        """What the project calls this clip. A label Claude or the user gave it wins over a plain file name."""
        src = c.get("src") or ""
        return self.names.get(src.lower()) or c.get("label") or Path(src).stem

    def get(self, cid: str):
        return next(((t, c) for t, c in self.items() if c["id"] == cid), (None, None))

    def set_pos(self, f: int, follow: bool = False):
        self.pos = f
        if follow:
            x = self.X(f / self.e["fps"])
            if x > self.width() - 60 or x < HEAD:
                self.x0 = max(0.0, f / self.e["fps"] - (self.width() - HEAD) * 0.1 / self.pps)
        self.update()

    def reveal(self, ids: list[str]):
        """Light up clips somebody else just changed, and bring the first into view."""
        self.flash = {i: 40 for i in ids}
        got = [c for _, c in self.items() if c["id"] in ids]
        if got:
            c = min(got, key=lambda c: c["start"])
            if not HEAD <= self.X(c["start"]) <= self.width() - 40:
                self.x0 = max(0.0, c["start"] - 80 / self.pps)
            self.fade.start()
        self.update()

    def _fade(self):
        self.flash = {k: v - 1 for k, v in self.flash.items() if v > 1}
        if not self.flash:
            self.fade.stop()
        self.update()

    # ---------- geometry ----------
    def X(self, t: float) -> float:
        return HEAD + (t - self.x0) * self.pps

    def T(self, x: float) -> float:
        return max(0.0, self.x0 + (x - HEAD) / self.pps)

    def rows(self) -> list[tuple[str, float, float, dict | None]]:
        if not self.e:
            return []
        want = [(CAPS, 30, None)]
        vids = [t for t in self.e["tracks"] if t["kind"] == "video"]
        for t in list(reversed(vids)) + [t for t in self.e["tracks"] if t["kind"] == "audio"]:
            base = 26 if not t["clips"] else 66 if t["id"] == "V1" else 48 if t["kind"] == "video" else 44
            want.append((t["id"], base, t))
        spare = self.height() - RULER - 10 - sum(h + GAP for _, h, _ in want)
        grow = [i for i, (_, h, _) in enumerate(want) if h > 40]
        add = min(44, max(-14, spare / max(1, len(grow))))  # tall panel: taller rows; short panel: slimmer, then scroll
        y, out = RULER + 8 - self.y0, []
        for i, (tid, h, t) in enumerate(want):
            h += add if i in grow else 0
            out.append((tid, y, h, t))
            y += h + GAP
        self.over = max(0.0, y + self.y0 - self.height() + 12)
        return out

    def rect(self_, c: dict, y: float, h: float) -> QRectF:  # noqa: N805  (QWidget.rect stays usable through super)
        return QRectF(self_.X(c["start"]), y, max(3.0, (c["end"] - c["start"]) * self_.pps), h)

    def fit(self):
        if self.e:
            self.pps = max(2.0, (self.width() - HEAD - 40) / max(4.0, EC.duration(self.e) or 30))
            self.x0, self.fitted = 0.0, True
            self.update()

    def zoom(self, k: float, at: float | None = None):
        at = self.pos / self.e["fps"] if at is None else at
        x = self.X(at)
        self.pps = max(1.0, min(900.0, self.pps * k))
        self.x0 = max(0.0, at - (x - HEAD) / self.pps)
        self.update()

    def resizeEvent(self, _):
        if self.e and not self.fitted:
            self.fit()

    # ---------- painting ----------
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        W, H = self.width(), self.height()
        p.fillRect(0, 0, W, H, QColor(C.panel))
        if not self.e:
            return
        rows = self.rows()
        self.tied = {EC.partner(self.e, i) for i in self.sel}
        p.save()
        p.setClipRect(QRectF(HEAD, RULER, W - HEAD, H - RULER))
        for tid, y, h, t in rows:
            path = QPainterPath()
            path.addRoundedRect(QRectF(HEAD, y, W, h), 6, 6)
            p.fillPath(path, QColor(C.lane))
        e, d = self.ghost or self.e, self.drag or {}
        for tid, y, h, t in rows:
            t = t and EC.track(e, tid)
            for c in t["clips"] if t else e["captions"]:
                self._clip(p, tid, t, c, y, h)
            for c in (t["clips"] if t else []) if self.blade else []:
                if c["id"] in self.blade[1]:
                    x = self.X(self.blade[0])
                    p.setPen(QPen(QColor(C.white), 1.5))
                    p.drawLine(QPointF(x, y), QPointF(x, y + h))
        if d.get("snap") is not None:
            x = self.X(d["snap"])
            p.setPen(QPen(QColor(C.amber), 1))
            p.drawLine(QPointF(x, RULER), QPointF(x, H))
        if d.get("box"):
            p.fillRect(d["box"], QColor(59, 130, 246, 40))
            p.setPen(QPen(QColor(C.blue), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(d["box"])
        if self.drop:
            t, tid = self.drop
            for rid, y, h, _ in rows:
                if rid == tid:
                    r = QRectF(self.X(t), y, max(40.0, 3 * self.pps), h)
                    path = QPainterPath()
                    path.addRoundedRect(r, 6, 6)
                    p.fillPath(path, QColor(59, 130, 246, 90))
                    p.setPen(QPen(QColor(C.blue), 1.5))
                    p.drawPath(path)
        p.restore()
        self._heads(p, rows)
        self._ruler(p, W)
        x = self.X(self.pos / self.e["fps"])
        if x >= HEAD - 1:
            p.setPen(QPen(QColor(C.play), 1.5))
            p.drawLine(QPointF(x, 14), QPointF(x, H))
            tag = QPainterPath()
            tag.addRoundedRect(QRectF(x - 5.5, 7, 11, 13), 3, 3)
            p.fillPath(tag, QColor(C.play))
        if d.get("tip"):
            p.setFont(font(8.5, 600))
            w = p.fontMetrics().horizontalAdvance(d["tip"]) + 16
            box = QRectF(min(max(HEAD, d["at"].x() - w / 2), W - w - 4), max(RULER, d["at"].y() - 34), w, 22)
            path = QPainterPath()
            path.addRoundedRect(box, 6, 6)
            p.fillPath(path, QColor(C.bg))
            p.setPen(QPen(QColor(C.line2), 1))
            p.drawPath(path)
            p.setPen(QColor(C.text))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, d["tip"])

    def _ruler(self, p, W):
        p.fillRect(QRectF(0, 0, W, RULER), QColor(C.panel))
        p.setFont(font(8.5))
        fps = self.e["fps"]
        a, b = self.e.get("inout") or (None, None)
        if a is not None or b is not None:
            x, y = self.X(a or 0.0), self.X(EC.duration(self.e) if b is None else b)
            x = max(x, HEAD)
            if y > x:
                p.fillRect(QRectF(x, 0, y - x, RULER), QColor(59, 130, 246, 55))
                p.setPen(QPen(QColor(C.blue), 1.5))
                for at, v in ((x, a), (y, b)):
                    if v is not None and at >= HEAD:
                        p.drawLine(QPointF(at, 0), QPointF(at, RULER))
        major = next((s for s in STEPS if s * self.pps >= 76), 600)
        minor = next((s for s in STEPS if s * self.pps >= 11 and abs(major / s - round(major / s)) < 1e-6), major)
        i = int(self.x0 / minor)
        while True:
            x = self.X(i * minor)
            if x > W:
                break
            if x >= HEAD:
                big = abs(i * minor / major - round(i * minor / major)) < 1e-6
                p.setPen(QPen(QColor(C.line2 if big else C.line), 1))
                p.drawLine(QPointF(x, RULER - (8 if big else 4)), QPointF(x, RULER))
                if big:
                    p.setPen(QColor(C.faint))
                    p.drawText(QPointF(x + 5, RULER - 9), clock(i * minor, fps if major < 1 else None))
            i += 1
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C.green))
        for m in self.e.get("markers", []):
            x = self.X(m["at"])
            if HEAD - 4 <= x <= W:
                p.drawPolygon([QPointF(x - 4, 1), QPointF(x + 4, 1), QPointF(x + 4, 7), QPointF(x, 12), QPointF(x - 4, 7)])

    def marker(self, x: float) -> dict | None:
        """The marker under this point of the ruler."""
        near = min(self.e.get("markers", []), key=lambda m: abs(self.X(m["at"]) - x), default=None)
        return near if near and abs(self.X(near["at"]) - x) < 6 else None

    def _heads(self, p, rows):
        p.fillRect(QRectF(0, RULER, HEAD - 4, self.height()), QColor(C.panel))
        self.buttons = []
        for tid, y, h, t in rows:
            if y + h < RULER:
                continue
            off = t is not None and t["hidden"] or t is None and not self.e["style"]["show"]
            p.setFont(font(9.5, 600))
            p.setPen(QColor(C.faint if off else C.text))
            name = "Captions" if t is None else "Voice" if EC.is_vo(t) else tid
            p.drawText(QRectF(14, y, 70, h), Qt.AlignmentFlag.AlignVCenter, name)
            x = HEAD - 30
            on_off = ("sound", "mute") if t and t["kind"] == "audio" else ("eye", "hide")
            for what, glyph, on in (("hidden", ICON[on_off[off]], off),
                                    ("locked", ICON["lock"] if t and t["locked"] else ICON["unlock"], bool(t and t["locked"]))):
                if what == "locked" and t is None:
                    continue
                r = QRectF(x, y + h / 2 - 11, 22, 22)
                hov = self.hover == (tid, what)
                if hov:
                    path = QPainterPath()
                    path.addRoundedRect(r, 5, 5)
                    p.fillPath(path, QColor(C.hover))
                p.setFont(icon_font(9.5))
                p.setPen(QColor(C.text if hov else C.muted if on else C.dim))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, glyph)
                self.buttons.append((r, tid, what))
                x -= 23

    def _clip(self, p, tid, t, c, y, h):
        r = self.rect(c, y, h)
        if r.right() < HEAD or r.left() > self.width():
            return
        r = r.adjusted(0.75, 0, -0.75, 0)
        cap, audio = t is None, t is not None and t["kind"] == "audio"
        on = c.get("enabled", True) and not (t and t["hidden"]) and (not cap or self.e["style"]["show"])
        color = QColor(C.cap if cap else C.voice if audio and EC.is_vo(t) else C.music if audio else C.video)
        rad = min(5.0, r.width() / 2)
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        p.save()
        p.setOpacity(1.0 if on else 0.32)
        fill = QColor(color)
        fill.setAlpha(60 if not cap else 70)
        p.fillPath(path, QColor(C.lane))
        p.fillPath(path, fill)
        p.setClipPath(path, Qt.ClipOperation.IntersectClip)
        view = QRectF(HEAD, 0, self.width() - HEAD, self.height())
        label_h = 0.0
        if audio:
            self._wave(p, c, r.intersected(view), y, h, color, t)
        elif not cap:
            label_h = 17.0 if h >= 32 else 0.0
            self._film(p, c, QRectF(r.left(), y + label_h, r.width(), h - label_h), view)
            if label_h:
                p.fillRect(QRectF(r.left(), y, r.width(), label_h), QColor(C.video_bar))
        text = c.get("text") if cap else self.name(c)
        if EC.speed(c) != 1:
            text = f"{EC.speed(c):.0%}  {text}"
        left = max(r.left(), HEAD) + 7
        room = r.right() - left - 5
        if room > 16 and (cap or label_h or audio):
            f = font(8.5, 500)
            p.setFont(f)
            p.setPen(QColor(C.text))
            box = QRectF(left, y, room, label_h or (16 if audio else h))
            p.drawText(box, Qt.AlignmentFlag.AlignVCenter, QFontMetricsF(f).elidedText(text.replace("\n", " "), Qt.TextElideMode.ElideRight, room))
        p.restore()
        glow = self.flash.get(c["id"], 0)
        if c["id"] in self.sel or glow or c["id"] in self.tied:
            edge = QColor(C.white if not glow else C.amber)
            if glow:
                edge.setAlpha(min(255, glow * 12))
            p.setPen(QPen(edge, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            if c["id"] in self.tied and c.get("link"):
                p.setFont(icon_font(8))
                p.drawText(QRectF(r.right() - 20, y, 16, 16), Qt.AlignmentFlag.AlignCenter, ICON["link"])
            if not glow and r.width() > 26 and len(self.sel) == 1 and not self.fixed(tid):
                for x in (r.left() + 3, r.right() - 6):
                    grip = QPainterPath()
                    grip.addRoundedRect(QRectF(x, y + h / 2 - 8, 3, 16), 1.5, 1.5)
                    p.fillPath(grip, QColor(C.white))

    def _film(self, p, c, r, view):
        if not c.get("src") or r.height() < 14:
            return
        th = self.media.thumb(c["src"], math.floor(c["in"]) if c.get("mdur") else 0.0)
        ratio = th.width() / th.height() if th and not th.isNull() else self.e["width"] / self.e["height"]
        w = max(8.0, r.height() * ratio)
        vis = r.intersected(view)
        if vis.isEmpty():
            return
        pps = self.pps / EC.speed(c)  # pixels per second of the file
        # frames sit on a fixed grid of source time, so they do not swim while the clip is trimmed or scrolled
        step = 2.0 ** math.ceil(math.log2(max(1 / 32, w / pps)))
        base = self.X(c["start"]) - c["in"] * pps
        i = math.floor((vis.left() - base) / (step * pps))
        while True:
            x = base + i * step * pps
            if x > vis.right():
                break
            t = max(0.0, i * step) if c.get("mdur") else 0.0
            pm = self.media.thumb(c["src"], min(t, max(0.0, (c.get("mdur") or 0) - 0.1)))
            if pm and not pm.isNull():
                cell = QRectF(x, r.top(), step * pps, r.height())
                k = max(cell.width() / pm.width(), cell.height() / pm.height())
                sw, sh = cell.width() / k, cell.height() / k
                p.drawPixmap(cell, pm, QRectF((pm.width() - sw) / 2, (pm.height() - sh) / 2, sw, sh))
            i += 1

    def _wave(self, p, c, vis, y, h, color, t):
        a = self.media.wave(c["src"]) if c.get("src") else None
        if a is None or not len(a) or vis.isEmpty():
            return
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        mid, amp = y + 16 + (h - 18) / 2, (h - 22) / 2
        x = HEAD + math.floor((vis.left() - HEAD) / 3) * 3
        while x < vis.right():
            i = int(EC.src_at(c, self.T(x)) * 50)
            j = max(i + 1, int(i + 150 * EC.speed(c) / self.pps))
            if 0 <= i < len(a):
                v = max(0.6, float(a[i:j].max()) * amp)
                p.drawRoundedRect(QRectF(x, mid - v, 2, 2 * v), 1, 1)
            x += 3

    # ---------- mouse ----------
    def hit(self, pt) -> tuple[str | None, dict | None, str]:
        """(row id, clip, part) under the mouse."""
        for tid, y, h, t in self.rows():
            if y <= pt.y() <= y + h:
                for c in reversed(self.e["captions"] if t is None else t["clips"]):
                    r = self.rect(c, y, h)
                    if r.left() <= pt.x() <= r.right():
                        e = min(EDGE, r.width() / 4)
                        return tid, c, "l" if pt.x() < r.left() + e else "r" if pt.x() > r.right() - e else "body"
                return tid, None, ""
        return None, None, ""

    def fixed(self, tid) -> bool:
        return tid != CAPS and (EC.is_vo(t := EC.track(self.e, tid)) or t["locked"])

    def use(self, tool: str):
        self.tool, self.blade = tool, None
        self.setCursor(CURSOR.get(tool, Qt.CursorShape.ArrowCursor))
        self.update()

    def snapped(self, dt: float, edges: list[float], skip=()) -> tuple[float, float | None]:
        """Pull a move so that one of these edges meets a cut, the start or the playhead."""
        if not self.magnet:
            return dt, None
        marks = [0.0, self.pos / self.e["fps"]] + [v for _, o in self.items() if o["id"] not in skip for v in (o["start"], o["end"])]
        best = min(((abs(m - x - dt), m - x, m) for x in edges for m in marks), default=None)
        return best[1:] if best and best[0] * self.pps < SNAP else (dt, None)

    def cuttable(self, t: float) -> list[str]:
        """Every unlocked clip that the second `t` runs through."""
        return EC.leads(self.e, [c["id"] for tid, c in self.items() if tid != CAPS and not self.fixed(tid) and c["start"] < t < c["end"]])

    def mousePressEvent(self, ev):
        self.used.emit()
        if not self.e:
            return
        pt, mods = ev.position(), ev.modifiers()
        if pt.x() < HEAD:
            for r, tid, what in self.buttons:
                if r.contains(pt):
                    if tid == CAPS:
                        self.ops.emit([("style", "", {"show": not self.e["style"]["show"]})])
                    elif what == "hidden" or not EC.is_vo(EC.track(self.e, tid)):
                        self.ops.emit([("track", tid, {what: not EC.track(self.e, tid)[what]})])
            return
        ruler, t = pt.y() < RULER, self.T(pt.x())
        tid, c, part = (None, None, "") if ruler else self.hit(pt)
        if ev.button() == Qt.MouseButton.RightButton:
            if c and c["id"] not in self.sel:
                self.pick([c["id"]])
            self.menu.emit(ev.globalPosition().toPoint(), c["id"] if c else "", t)
            return
        if ev.button() == Qt.MouseButton.MiddleButton or self.tool == "hand" and not ruler:
            self.drag = {"kind": "hand", "x": pt.x(), "y": pt.y(), "x0": self.x0, "y0": self.y0}
            return self.setCursor(Qt.CursorShape.ClosedHandCursor)
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        if ruler:
            self.drag = {"kind": "seek"}
            return self.seek.emit(round(t * self.e["fps"]), True)
        shift, alt = bool(mods & Qt.KeyboardModifier.ShiftModifier), bool(mods & Qt.KeyboardModifier.AltModifier)
        if self.tool == "zoom":
            return self.zoom(1 / 1.6 if alt else 1.6, t)
        if self.tool == "razor":
            at = EC.snap(self.e, t + self.snapped(0.0, [t])[0])
            ids = self.cuttable(at) if shift else [c["id"]] if c and tid != CAPS and c["start"] < at < c["end"] else []
            return self.ops.emit([("split", i, {"at": at}) for i in ids])
        if self.tool == "forward":
            ids = [o["id"] for row, o in self.items() if o["end"] > t and not self.fixed(row) and (not shift or row == tid)]
            self.pick(ids)
            ids = self.sel
            if ids:
                tid, c = self.get(ids[0])
                self._grab(pt, "forward", tid, c, "body", ids)
            return
        if c is None:
            self.drag = {"kind": "box", "x": pt.x(), "y": pt.y(), "live": False, "keep": self.sel if shift else []}
            return
        if shift or mods & Qt.KeyboardModifier.ControlModifier:
            return self.pick([s for s in self.sel if s != c["id"]] if c["id"] in self.sel else [*self.sel, c["id"]])
        tool = "select" if tid == CAPS or self.tool in ("slip", "stretch") and not c.get("mdur") else self.tool
        many = tool == "select" and part == "body" and c["id"] in self.sel
        if not many:
            self.pick([c["id"]])
        if tool in ("ripple", "roll", "stretch") and part == "body":
            part = "l" if t - c["start"] < c["end"] - t else "r"
        if not self.fixed(tid):
            self._grab(pt, tool, tid, c, part, [i for i in self.sel if not self.fixed(self.get(i)[0])] if many else [c["id"]], alt)

    def pick(self, ids):
        ids = EC.leads(self.e, ids)
        if ids != self.sel:
            self.sel = ids
            self.selected.emit(ids)
            self.update()

    def _grab(self, pt, tool, tid, c, part, ids, alt=False):
        """Start an edit by dragging, and work out how far it can go: (lo, hi) seconds, the edges that snap, who is left out."""
        if (tool, part) != ("select", "body") and EC.lead(self.e, c["id"]) != c["id"]:  # the edges of a linked sound are its picture's
            tid, c = self.get(EC.lead(self.e, c["id"]))
            if self.fixed(tid):
                return
            ids = [c["id"]]
        fr, far, v, size = 1 / self.e["fps"], 9e9, EC.speed(c), c["end"] - c["start"]
        head = lambda o: o["in"] / EC.speed(o) if o.get("mdur") else far
        tail = lambda o: (o["mdur"] - EC.src_at(o, o["end"])) / EC.speed(o) if o.get("mdur") else far
        short = lambda o: o["end"] - o["start"] - fr
        a, b = (None, None) if tid == CAPS else EC.beside(EC.track(self.e, tid), c)
        edges, skip = [c["start"] if part == "l" else c["end"]], {c["id"]}
        if tool == "roll":
            a, b = (a, c) if part == "l" else (c, b)
            if not a or not b:
                return
            lo, hi, skip = max(-short(a), -head(b)), min(short(b), tail(a)), {a["id"], b["id"]}
        elif tool == "slide":
            lo = max(-c["start"], -short(a) if a else -far, -head(b) if b else -far)
            hi, edges = min(tail(a) if a else far, short(b) if b else far), [c["start"], c["end"]]
            skip |= {o["id"] for o in (a, b) if o}
        elif tool == "slip":
            lo, hi, edges = -tail(c), head(c), []
        elif tool == "stretch":
            lo, hi = max(fr, size * v / 10) - size, size * v / 0.1 - size
            if part == "l":
                lo, hi = max(-hi, -c["start"]), -lo
        elif part == "l":
            lo, hi = -head(c), short(c)
            if tool == "ripple":
                edges = []
            else:
                lo = max(lo, -c["start"])
        elif part == "r":
            lo, hi = -short(c), tail(c)
        else:
            got = [o for _, o in self.items() if o["id"] in ids]
            lo, hi = -min(o["start"] for o in got), far
            edges, skip = [x for o in got for x in (o["start"], o["end"])], set() if alt else set(ids)
        if skip:
            skip = skip | {EC.partner(self.e, i) for i in skip}
        self.drag = {"kind": "clip", "tool": tool, "part": part, "tid": tid, "row": tid, "c": c, "ids": ids, "alt": alt, "x": pt.x(),
                     "live": False, "lim": (lo, hi), "edges": edges, "skip": skip, "ops": []}

    def _edit(self, d, dt: float) -> tuple[list, str]:
        """The edit that this drag stands for, and the words shown beside the mouse."""
        c, i, part, tool = d["c"], d["c"]["id"], d["part"], d["tool"]
        side = {"l": ("start", c["start"] + dt), "r": ("end", c["end"] + dt)}.get(part)
        words = f"{dt:+.2f} s"
        if tool == "slip":
            inn = max(0.0, c["in"] - dt * EC.speed(c))
            return [("slip", i, {"in": inn})], f"from {clock(inn, self.e['fps'])}"
        if tool == "slide":
            return [("slide", i, {"start": c["start"] + dt})], words
        if tool == "stretch":
            new = c["end"] - c["start"] + (dt if part == "r" else -dt)
            return [("stretch", i, dict([side]))], f"{(c['end'] - c['start']) * EC.speed(c) / new:.0%}"
        if side:
            verb = "cap" if d["tid"] == CAPS else tool if tool in ("ripple", "roll") else "trim"
            return [(verb, i, dict([side]))], words
        if d["alt"]:
            ops = []
            for x in d["ids"]:
                tid, o = self.get(x)
                s = o["start"] + dt
                ops.append(("capadd", "", {"start": s, "end": s + o["end"] - o["start"], "text": o["text"]}) if tid == CAPS else
                           ("copy", x, {"start": s, "track": d["row"] if len(d["ids"]) == 1 else tid}))
            return ops, words
        if len(d["ids"]) == 1 and d["tid"] != CAPS:
            return [("move", i, {"start": c["start"] + dt, "track": d["row"]})], words
        return [("shift", " ".join(d["ids"]), {"by": dt})], words

    def mouseMoveEvent(self, ev):
        if not self.e:
            return
        pt, d = ev.position(), self.drag
        if not d:
            return self._hover(pt, bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier))
        if d["kind"] == "seek":
            return self.seek.emit(round(self.T(pt.x()) * self.e["fps"]), True)
        if d["kind"] == "hand":
            self.x0 = max(0.0, d["x0"] - (pt.x() - d["x"]) / self.pps)
            self.y0 = max(0.0, min(self.over, d["y0"] - pt.y() + d["y"]))
            return self.update()
        if d["kind"] == "box":
            if d["live"] or abs(pt.x() - d["x"]) + abs(pt.y() - d["y"]) > 5:
                d["live"], d["box"] = True, QRectF(QPointF(d["x"], d["y"]), pt).normalized()
                got = [c["id"] for tid, y, h, t in self.rows() for c in (self.e["captions"] if t is None else t["clips"])
                       if self.rect(c, y, h).intersects(d["box"])]
                self.sel = EC.leads(self.e, [*d["keep"], *(i for i in got if i not in d["keep"])])
                self.update()
            return
        row = self.hit(pt)[0]
        if not d["live"] and abs(pt.x() - d["x"]) < 4 and row in (d["tid"], None):
            return
        d["live"] = True
        dt, snap = self.snapped((pt.x() - d["x"]) / self.pps, d["edges"], d["skip"])
        lo, hi = d["lim"]
        if d["tool"] == "select" and d["part"] == "body" and row and row != CAPS != d["tid"] and not self.fixed(row) and row[0] == d["tid"][0]:
            d["row"] = row
        dt = min(max(dt, lo), hi)
        ops, d["tip"] = self._edit(d, dt)
        d["snap"], d["at"] = snap if snap is not None and lo <= dt <= hi else None, pt
        try:
            self.ghost, d["ops"] = EC.trial(self.e, ops), ops
            if d["tool"] == "stretch":
                d["tip"] = f"{EC.speed(EC.find(self.ghost, d['c']['id'], write=False)[1]):.0%}"
        except EC.EditError:
            pass  # not possible there: keep showing the last place that was
        self.update()

    def _hover(self, pt, shift):
        hov = next(((tid, what) for r, tid, what in getattr(self, "buttons", []) if r.contains(pt)), ("", ""))
        if hov != self.hover:
            self.hover = hov
            self.update()
        over = pt.x() > HEAD and pt.y() > RULER
        tid, c, part = self.hit(pt) if over else (None, None, "")
        if self.tool == "razor":
            t = self.T(pt.x())
            t = EC.snap(self.e, t + self.snapped(0.0, [t])[0])
            ids = self.cuttable(t) if shift else [c["id"]] if c and tid != CAPS and not self.fixed(tid) and c["start"] < t < c["end"] else []
            blade = (t, ids) if over and ids else None
            if blade != self.blade:
                self.blade = blade
                self.update()
        edge = c and part != "body" and not self.fixed(tid) and self.tool in ("select", "ripple", "roll", "stretch")
        self.setCursor(Qt.CursorShape.PointingHandCursor if hov[0] else Qt.CursorShape.ArrowCursor if not over else
                       Qt.CursorShape.SplitHCursor if edge and self.tool == "roll" else Qt.CursorShape.SizeHorCursor if edge else
                       CURSOR.get(self.tool, Qt.CursorShape.ArrowCursor))
        self.setToolTip(({"hidden": "Mute or unmute" if hov[0][0] == "A" else "Show or hide", "locked": "The voiceover stays locked" if hov[0] != CAPS and EC.is_vo(EC.track(self.e, hov[0])) else "Lock or unlock"}[hov[1]])
                        if hov[0] else (c.get("text") or self.name(c)) if c else "")

    def mouseReleaseEvent(self, ev):
        d, self.drag, self.ghost = self.drag, None, None
        if not d:
            return
        if d["kind"] == "seek":
            self.seek.emit(-1, False)
        elif d["kind"] == "hand":
            self.setCursor(CURSOR.get(self.tool, Qt.CursorShape.ArrowCursor))
        elif d["kind"] == "box":
            if d["live"]:
                self.selected.emit(self.sel)
            else:
                if not d["keep"]:
                    self.pick([])
                self.seek.emit(round(self.T(d["x"]) * self.e["fps"]), True)
                self.seek.emit(-1, False)
        elif not d["live"]:
            if d["tool"] == "select":
                self.pick([d["c"]["id"]])
        elif d["ops"] and self._differs(d["ops"]):
            self.ops.emit(d["ops"])
        self.update()

    def _differs(self, ops) -> bool:
        new = EC.trial(self.e, ops)
        return any(new[k] != self.e[k] for k in ("tracks", "captions"))

    def leaveEvent(self, _):
        self.hover, self.blade = ("", ""), None
        self.update()

    def wheelEvent(self, ev):
        if not self.e:
            return
        d = ev.angleDelta()
        if ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.0015 ** d.y(), self.T(max(HEAD, ev.position().x())))
        elif d.x() or ev.modifiers() & Qt.KeyboardModifier.ShiftModifier or not getattr(self, "over", 0):
            far = max(0.0, EC.duration(self.e) - 60 / self.pps)
            self.x0 = max(0.0, min(far, self.x0 - (d.x() or d.y()) / self.pps))
            self.update()
        else:
            self.y0 = max(0.0, min(self.over, self.y0 - d.y() / 3))
            self.update()

    # ---------- files dropped in ----------
    def _clips(self, ev) -> list[dict]:
        """What is being dragged in: items of the project, or files from Windows."""
        own = bytes(ev.mimeData().data("application/x-studio-clip"))
        return json.loads(own) if own else [{"src": str(Path(u.toLocalFile()))} for u in ev.mimeData().urls() if u.isLocalFile()]

    def _spot(self, ev):
        clips = self._clips(ev)
        kind = "A" if clips and Path(clips[0]["src"]).suffix.lower() in EC_AUDIO else "V"
        row = self.hit(ev.position())[0]
        if not row or row == CAPS or row[0] != kind or self.fixed(row):
            free = [t["id"] for t in self.e["tracks"] if t["id"][0] == kind and not self.fixed(t["id"]) and not t["hidden"]]
            row = free[0] if free else None
        t = self.T(ev.position().x())
        if self.magnet:  # to the end or start of a clip, or to the playhead
            near = min((x for x in [0.0, self.pos / self.e["fps"], *(v for _, c in self.items() for v in (c["start"], c["end"]))]), key=lambda v: abs(v - t))
            t = near if abs(near - t) * self.pps < 9 else t
        return clips, row, EC.snap(self.e, t)

    def dragEnterEvent(self, ev):
        if self.e and (ev.mimeData().hasUrls() or ev.mimeData().hasFormat("application/x-studio-clip")):
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev):
        _, row, t = self._spot(ev)
        self.drop = (t, row) if row else None
        ev.acceptProposedAction()
        self.update()

    def dragLeaveEvent(self, _):
        self.drop = None
        self.update()

    def dropEvent(self, ev):
        self.drop = None
        clips, row, t = self._spot(ev)
        if clips and row:
            self.dropped.emit(clips, row, t, bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier))
        self.update()


EC_AUDIO = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg"}
