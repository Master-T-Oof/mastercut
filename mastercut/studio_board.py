"""MasterCut's Storyboard page: every beat of an ad with its shots, 3D versions and clips in one place. Play, approve,
ask for changes, make new 3D scenes, and send anything to the timeline."""
from __future__ import annotations

import threading
from pathlib import Path

import av
from PySide6.QtCore import QByteArray, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QImage, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

import edit_core as EC
import previs_scenes as PS
import studio_project as SP
from studio_editor import Note, Screen, reveal
from studio_look import C, button, cover, font, icon, label
from studio_player import Player
from studio_previs import RED, NewPrevis, Strip, ago, chips

OTHER = "Other"  # 3D scenes that no shot of the board uses
KINDS = {"3d": "3D", "clips": "Clip"}


def sketch(shot: dict, h: int) -> QPixmap:
    import sketch as SK
    svg = SK.svg(shot, label=False).replace("var(--", "(--")
    pm = QPixmap(round(h * 90 / 160), h)
    pm.fill(QColor(C.lane))
    p = QPainter(pm)
    QSvgRenderer(QByteArray(svg.encode())).render(p)
    p.end()
    return pm


def read_ad(proj: Path) -> dict:
    """Everything the page shows, in one go (30 to 150 ms, so the poll does it off the screen's thread)."""
    pr = SP.Project(proj)
    return {"beats": SP.beats(proj), "items": pr.items(), "scenes": PS.scenes(proj), "marks": EC.shot_marks(proj)}


class Wide(QScrollArea):
    """One row that scrolls sideways, with the mouse wheel too."""

    def __init__(self, h: int):
        super().__init__()
        self.setFixedHeight(h)
        self.setWidgetResizable(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def wheelEvent(self, ev):
        b = self.horizontalScrollBar()
        b.setValue(b.value() - (ev.angleDelta().y() or ev.angleDelta().x()))


def tall() -> QScrollArea:
    a = QScrollArea()
    a.setWidgetResizable(True)
    a.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return a


class BeatRow(QWidget):
    """One beat in the list on the left."""
    picked = Signal(str)

    def __init__(self, name: str, media):
        super().__init__()
        self.name, self.media, self.on, self.src, self.pm, self.text, self.color = name, media, False, "", None, "", C.faint
        self.setFixedHeight(68)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(name)
        media.ready.connect(self.update)

    def mouseReleaseEvent(self, _):
        self.picked.emit(self.name)

    def enterEvent(self, _):
        self.update()

    leaveEvent = enterEvent

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.setPen(Qt.PenStyle.NoPen)
        if self.on or self.underMouse():
            p.setBrush(QColor(C.hover if self.on else C.lane))
            p.drawRoundedRect(QRectF(self.rect()), 8, 8)
        r = QRectF(8, 7, 30, 54)
        p.setBrush(QColor(C.line))
        p.drawRoundedRect(r, 5, 5)
        pm = self.media.thumb(self.src, 0.4, 300) if self.src else self.pm
        if pm and not pm.isNull():
            cover(p, r, pm, 5)
        w = self.width() - 58
        for y, line, size, weight, col in ((15, self.name, 10, 600, C.text), (34, self.text, 9, 400, self.color)):
            f = font(size, weight)
            p.setFont(f)
            p.setPen(QColor(col))
            p.drawText(QRectF(48, y, w, 18), Qt.AlignmentFlag.AlignVCenter, QFontMetricsF(f).elidedText(line, Qt.TextElideMode.ElideRight, w))


class ShotCard(QWidget):
    """One shot of the beat: its picture or sketch, its name and length, and the line said over it."""
    picked = Signal(str)

    def __init__(self, s: dict, name: str, src: str, media, on: bool, state: str):
        super().__init__()
        self.s, self.name, self.src, self.media, self.on, self.state = s, name, src, media, on, state
        self.pm = None if src else sketch(s, 200)
        self.setFixedSize(212, 104)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"Shot {name}")
        self.setToolTip(str(s.get("action") or ""))
        media.ready.connect(self.update)

    def mouseReleaseEvent(self, _):
        self.picked.emit(self.s["n"])

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.setBrush(QColor(C.hover if self.on else C.lane))
        p.setPen(QPen(QColor(C.blue), 1.5) if self.on else Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        r = QRectF(8, 8, 49.5, 88)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C.line))
        p.drawRoundedRect(r, 5, 5)
        pm = self.media.thumb(self.src, 0.4, 300) if self.src else self.pm
        if pm and not pm.isNull():
            cover(p, r, pm, 5)
        x, w = 67, self.width() - 77
        p.setFont(font(9.5, 600))
        p.setPen(QColor(C.text))
        p.drawText(QRectF(x, 9, w, 17), Qt.AlignmentFlag.AlignVCenter, self.name)
        p.setFont(font(8.5))
        p.setPen(QColor(C.faint))
        p.drawText(QRectF(x, 9, w, 17), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, f"{float(self.s.get('dur') or 2):g} s")
        if self.state:
            p.setPen(QColor({"ok": C.green, "redo": RED}[self.state]))
            p.drawText(QRectF(x, 79, w, 17), Qt.AlignmentFlag.AlignVCenter, {"ok": "Locked", "redo": "Redo"}[self.state])
        p.setPen(QColor(C.muted))
        p.drawText(QRectF(x, 29, w, 48 if self.state else 66), Qt.TextFlag.TextWordWrap, str(self.s.get("vo") or self.s.get("action") or ""))


class Board(QWidget):
    toast = Signal(str, object)
    placed = Signal(object, str)     # project, clip id
    _placing = Signal(object, object)
    _read = Signal(int, object)

    def __init__(self, media):
        super().__init__(objectName="page")
        self.media, self.proj, self.d = media, None, {"beats": [], "items": [], "scenes": [], "marks": {}}
        self.beat, self.sel, self.sig, self.side_sig, self.side_key, self.rows = "", "", None, None, "", {}
        self.playing_file, self.loop, self.turn, self.reading = None, True, 0, False
        self.player = Player(self)
        self.player.shown.connect(self._frame)
        self.player.playing.connect(self._played)
        self.player.problem.connect(lambda t: t.startswith("Cannot") and self.toast.emit(t, None))
        self._placing.connect(self._placed)
        self._read.connect(self._got)
        self.poll = QTimer(self, interval=1000, timeout=self._poll)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(1)
        left = QWidget(objectName="panel")
        left.setFixedWidth(230)
        v = QVBoxLayout(left)
        v.setContentsMargins(10, 12, 10, 0)
        v.setSpacing(10)
        self.b_new = button("New 3D scene", "plus", "Make a 3D scene for the shots of this beat", "line", self.new)
        self.b_new.setVisible(bool(PS.maker()))
        v.addWidget(self.b_new)
        self.area = tall()
        v.addWidget(self.area, 1)
        h.addWidget(left)
        self.stack = QStackedWidget()
        h.addWidget(self.stack, 1)
        self.make = NewPrevis()
        self.make.toast.connect(self.toast)
        self.make.made.connect(self._made)
        view = QWidget()
        row = QHBoxLayout(view)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        mid = QVBoxLayout()
        mid.setContentsMargins(20, 10, 20, 14)
        mid.setSpacing(8)
        self.vers = Wide(36)
        mid.addWidget(self.vers)
        self.screen = Screen()
        self.screen.mousePressEvent = lambda ev: self.toggle()
        self.empty = label("", "muted", True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.show_area = QStackedWidget()
        self.show_area.addWidget(self.screen)
        self.show_area.addWidget(self.empty)
        mid.addWidget(self.show_area, 1)
        self.bar = QWidget()
        self.bar.setFixedHeight(34)
        bar = QHBoxLayout(self.bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(10)
        self.b_play = button(ic="play", tip="Play or pause (Space)", click=self.toggle)
        bar.addWidget(self.b_play)
        self.strip = Strip()
        self.strip.seek.connect(lambda t: self.player.seek(round(t * self.player.fps)))
        bar.addWidget(self.strip, 1)
        self.clock = label("", "time")
        bar.addWidget(self.clock)
        keep = self.bar.sizePolicy()
        keep.setRetainSizeWhenHidden(True)  # the picture must not jump between a clip and a still
        self.bar.setSizePolicy(keep)
        mid.addWidget(self.bar)
        self.what = label("", "muted")
        self.what.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.what.setMinimumWidth(10)
        mid.addWidget(self.what)
        self.cards = Wide(118)
        mid.addWidget(self.cards)
        row.addLayout(mid, 1)
        side = QWidget(objectName="panel")
        side.setFixedWidth(310)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        self.side = tall()
        sv.addWidget(self.side)
        row.addWidget(side)
        self.stack.addWidget(view)
        self.stack.addWidget(self.make)
        self.b_send = button("Copy for Claude", "copy", "Copies one line to paste in the chat; Claude reads your notes from the project", "main", self.send)

    # ---------- which ad, which beat, which version ----------
    def show_ad(self, proj: Path):
        fresh = proj != self.proj
        if fresh:
            self.leave()
            self.proj, self.beat, self.sel, self.sig, self.side_sig, self.playing_file = proj, "", "", None, None, None
            self.d = {"beats": [], "items": [], "scenes": [], "marks": {}}
            self.stack.setCurrentIndex(0)
        self.make.set_ad(proj)
        self.refresh()
        self.poll.start()
        self._auto()

    def leave(self):
        self.commit()
        self.loop = False
        self.player.pause()

    def commit(self):
        for n in self.side.findChildren(Note):
            n.commit()

    def close(self):
        self.poll.stop()
        self.player.close()

    def beat_of(self, shots: list[str], base: str = "") -> str:
        for b in self.d["beats"]:
            if any(s["n"] in shots for s in b["shots"]):
                return b["name"]
        return next((b["name"] for b in self.d["beats"] if f"{base} ".startswith(b["name"] + " ")), OTHER)

    def of(self, beat: str, auto: str) -> list[dict]:
        """The beat's files of one kind, oldest version first."""
        return [i for i in self.d["items"] if i["auto"] == auto and i["base"] and self.beat_of(i["shots"], i["base"]) == beat]

    def shots(self, beat: str = "") -> list[dict]:
        return next((b["shots"] for b in self.d["beats"] if b["name"] == (beat or self.beat)), [])

    def jobs(self, beat: str) -> list[dict]:
        return [s for s in self.d["scenes"] if s["job"].get("state") in ("running", "failed") and self.beat_of(s["shots"]) == beat]

    def still(self, n: str) -> dict | None:
        """The newest picture of one shot."""
        return next((i for i in reversed(self.d["items"]) if i["auto"] == "stills" and i["shots"] == [n]), None)

    def item(self, key: str = "") -> dict | None:
        return next((i for i in self.d["items"] if i["key"] == (key or self.sel)), None)

    def scene(self) -> dict | None:
        """The 3D scene of the selected version or job."""
        i = self.item()
        name = i.get("scene") if i else self.sel[4:] if self.sel.startswith("job/") else ""
        return next((s for s in self.d["scenes"] if s["name"] == name), None) if name else None

    def first(self, beat: str) -> str:
        """What a beat opens on: its newest clip, else its newest 3D, else its first shot."""
        for auto in KINDS if beat == OTHER else ("clips", "3d"):
            if got := self.of(beat, auto):
                return max(got, key=lambda i: (i["at"], i["v"]))["key"]
        if j := self.jobs(beat):
            return f"job/{j[0]['name']}"
        s = self.shots(beat)
        return self.shot_key(s[0]["n"]) if s else ""

    def shot_key(self, n: str) -> str:
        i = self.still(n)
        return i["key"] if i else f"shot/{n}"

    def pick_beat(self, name: str):
        self.pick(self.first(name), name)

    def pick(self, key: str, beat: str = ""):
        self.commit()
        self.beat, self.sel = beat or self.beat, key
        self.stack.setCurrentIndex(0)
        QTimer.singleShot(0, self._picked)  # not inside the click of a button it replaces

    def _picked(self):
        self._draw()
        if self.isVisible():
            self._auto()  # what you pick plays

    def new(self):
        self.leave()
        if self.make.chips:
            mine = [s["n"] for s in self.shots()]
            for n, b in self.make.chips.all.items():
                b.setChecked(n in mine)
            self.make._say()
        self.stack.setCurrentIndex(1)
        self._light()

    def _made(self, name: str):
        self.refresh()
        s = next((s for s in self.d["scenes"] if s["name"] == name), None)
        self.pick(f"job/{name}", self.beat_of(s["shots"]) if s else self.beat)
        self.toast.emit("Making the 3D scene. It shows here when it is done", None)

    # ---------- reading the project ----------
    def _poll(self):
        if self.reading or not self.proj or not (self.isVisible() or any(s["job"].get("state") == "running" for s in self.d["scenes"])):
            return
        self.reading, turn, proj = True, self.turn, self.proj

        def go():
            try:
                got = read_ad(proj)
            except (OSError, ValueError, KeyError, EC.EditError, PS.ScenesError):  # caught halfway through a write: the next look gets it
                got = None
            self._read.emit(turn, got)
        threading.Thread(target=go, daemon=True).start()

    def _got(self, turn: int, d):
        self.reading = False
        if d and turn == self.turn:
            self._take(d)

    def refresh(self):
        self.turn += 1  # what the poll is reading right now is older than this
        self._take(read_ad(self.proj))

    def _take(self, d: dict):
        """Redraw only what changed."""
        sig = str([d["beats"], [[i[k] for k in ("key", "label", "status", "note", "at", "shots")] for i in d["items"]], d["marks"],
                   [(s["name"], s["stamp"], s["shots"], s["job"]) for s in d["scenes"]]])
        if sig == self.sig and self.side_sig:
            if any(s["job"].get("state") == "running" for s in d["scenes"]):
                self._light()
                self._side()
            return
        old, was, self.d, self.sig = {s["name"]: s for s in self.d["scenes"]}, self.sig, d, sig
        for s in d["scenes"]:
            o = old.get(s["name"])
            if o and o["stamp"] != s["stamp"]:
                self.media.forget(s["video"])
            if o and o["job"].get("state") == "running" and s["job"].get("state") != "running":
                mine = [i for i in d["items"] if i.get("scene") == s["name"]]
                done = s["job"].get("state") == "done" and mine
                if done and (self.sel == f"job/{s['name']}" or self.sel in [i["key"] for i in mine]):
                    self.sel, self.beat = mine[-1]["key"], self.beat_of(s["shots"])
                self.toast.emit(f"{mine[-1]['label']} is ready" if done else s["job"].get("message") or "The 3D scene stopped", None)
        names = [b["name"] for b in d["beats"]] + [OTHER] * bool(self.of(OTHER, "3d") or self.jobs(OTHER))
        if self.beat not in names:
            self.beat, self.sel = names[0] if names else "", ""
        if not self._there():
            self.sel = self.first(self.beat) if self.beat else ""
        self._list(names, was is None)
        self._draw()

    def _there(self) -> bool:
        kind, _, n = self.sel.partition("/")
        if kind == "job" and any(s["name"] == n for s in self.jobs(self.beat)):
            return True
        if kind == "shot" and n in [s["n"] for s in self.shots()] and not self.still(n):
            return True
        i = self.item()
        return bool(i) and self.beat_of(i["shots"], i["base"]) == self.beat

    # ---------- the list, the versions, the shots ----------
    def _list(self, names: list[str], top: bool):
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 0, 10)
        v.setSpacing(2)
        self.rows = {}
        for n in names:
            r = self.rows[n] = BeatRow(n, self.media)
            r.picked.connect(self.pick_beat)
            s = self.shots(n)
            got = self.of(n, "clips") or self.of(n, "3d")
            pic = self.still(s[0]["n"]) if s else None
            r.src = pic["path"] if pic else got[-1]["path"] if got else ""
            r.pm = sketch(s[0], 160) if s and not r.src else None
            v.addWidget(r)
        v.addStretch(1)
        at = 0 if top else self.area.verticalScrollBar().value()
        self.area.setWidget(body)
        QTimer.singleShot(0, lambda: self.area.verticalScrollBar().setValue(at))

    def _state(self, beat: str) -> tuple[str, str]:
        jobs = self.jobs(beat)
        for s in jobs:
            if s["job"]["state"] == "running":
                return f"Making 3D, {ago(s['job']['started'])}", C.blue
        last = {w: got[-1] for a, w in KINDS.items() if (got := self.of(beat, a))}
        if jobs and not last:
            return "Did not work", RED
        if not last:
            n = len(self.shots(beat))
            return f"{n} shot{'s' * (n != 1)}", C.faint
        text = "  ·  ".join(f"{w} V{i['v']}{' locked' if i['status'] == 'ok' else ''}" for w, i in last.items())
        end = list(last.values())[-1]
        return text, C.green if end["status"] == "ok" else C.amber if end["status"] == "redo" or end["note"] else C.faint

    def _light(self):
        for n, r in self.rows.items():
            r.on = n == self.beat and self.stack.currentIndex() == 0
            r.text, r.color = self._state(n)
            r.update()

    def _draw(self):
        self._light()
        self._versions()
        self._cards()
        self._side()
        self._load()

    def _row_of(self, area: Wide, things: list, gap: int):
        body = QWidget()
        h = QHBoxLayout(body)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(gap)
        on = None
        for w, chosen in things:
            h.addWidget(w)
            on = w if chosen else on
        h.addStretch(1)
        at = area.horizontalScrollBar().value()
        area.setWidget(body)

        def there():
            area.horizontalScrollBar().setValue(at)
            if on and area.widget() is body:
                area.ensureWidgetVisible(on, 20, 0)
        QTimer.singleShot(0, there)

    def _versions(self):
        out, i = [], self.item()

        def group(title: str, its: list[dict], jobs: list[dict] = ()):
            if not its and not jobs:
                return
            if out:
                out.append((label("   "), False))
            out.append((label(title, "faint"), False))
            for x in its:
                own = x["label"] if x["label"] != f"{x['base']} V{x['v']}" else (
                    x["label"].removeprefix(self.beat).replace(" 3D ", " ").strip() if title in KINDS.values() else f"V{x['v']}")
                b = button(own, "lock" if x["status"] == "ok" else "", x["label"] + (", locked" if x["status"] == "ok" else ""), "chip",
                           lambda k=x["key"]: self.pick(k))
                b.setMinimumWidth(44)
                b.setCheckable(True)
                b.setChecked(x["key"] == self.sel)
                out.append((b, x["key"] == self.sel))
            for s in jobs:
                k = f"job/{s['name']}"
                b = button("Making..." if s["job"]["state"] == "running" else "Did not work", kind="chip", click=lambda k=k: self.pick(k))
                b.setMinimumWidth(88)
                b.setCheckable(True)
                b.setChecked(k == self.sel)
                out.append((b, k == self.sel))
        group("3D", self.of(self.beat, "3d"), self.jobs(self.beat))
        group("Clip", self.of(self.beat, "clips"))
        if i and i["auto"] == "stills":
            group("Picture", [x for x in self.d["items"] if x["base"] == i["base"] and x["auto"] == "stills"])
        if not self.of(self.beat, "3d") and not self.jobs(self.beat) and self.beat:
            out.append((label("   " * bool(out) + "No 3D yet", "faint"), False))
        self._row_of(self.vers, out, 6)

    def _cards(self):
        names, out, i = SP.shot_names(self.d["beats"]), [], self.item()
        for s in self.shots():
            pic = self.still(s["n"])
            on = self.sel == f"shot/{s['n']}" or bool(i and i["auto"] == "stills" and i["shots"] == [s["n"]])
            state = pic["status"] if pic else self.d["marks"].get(s["n"], {}).get("status", "")
            c = ShotCard(s, names[s["n"]], pic["path"] if pic else "", self.media, on, state)
            c.picked.connect(lambda n: self.pick(self.shot_key(n)))
            out.append((c, on))
        self.cards.setVisible(bool(out))
        self._row_of(self.cards, out, 8)

    # ---------- the picture ----------
    def _nothing(self, text: str):
        self.playing_file = None
        self.player.set_cut(None, None)
        self.screen.e, self.strip.dur = None, 0.0
        self.empty.setText(text)
        self.show_area.setCurrentIndex(1)
        self.bar.hide()
        self.what.setText("")

    def _picture(self, img: QImage, text: str):
        self.playing_file = None
        self.player.set_cut(None, None)
        self.screen.e = {"fps": 30, "width": img.width(), "height": img.height(), "captions": [], "style": {**EC.STYLE, "show": False}, "tracks": []}
        self.screen.img = img
        self.screen.update()
        self.show_area.setCurrentIndex(0)
        self.bar.hide()
        self._what(text)

    def _what(self, text: str):
        self.what.setText(self.what.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(200, self.what.width())))
        self.what.setToolTip(text)

    def _shot(self) -> dict | None:
        """The one shot the selected still or sketch is of."""
        i = self.item()
        n = self.sel[5:] if self.sel.startswith("shot/") else i["shots"][0] if i and i["auto"] == "stills" and len(i["shots"]) == 1 else ""
        return next((s for s in self.shots() if s["n"] == n), None)

    def _load(self):
        i, s, shot = self.item(), self.scene(), self._shot()
        if self.sel.startswith("job/") and s:
            j = s["job"]
            return self._nothing(f"{j.get('step') or 'Working'}...\nIt shows here when it is done." if j["state"] == "running" else "This one did not work.")
        if not i and shot:
            return self._picture(sketch(shot, 1280).toImage(), str(shot.get("action") or ""))
        if not i:
            return self._nothing("" if self.beat else "This ad has no storyboard yet.")
        f = Path(i["path"])
        if not f.is_file():
            return self._nothing("The file is missing.")
        if i["kind"] == "image":
            return self._picture(QImage(str(f)), str((shot or {}).get("action") or ""))
        key = (str(f), f.stat().st_mtime_ns)
        if key == self.playing_file:
            return
        try:
            with av.open(str(f)) as c:
                v = c.streams.video[0]
                w, h, fps, dur = v.width, v.height, float(v.average_rate or 24), float((c.duration or 0) / av.time_base)
                sound = bool(c.streams.audio)
        except (av.error.FFmpegError, IndexError, OSError) as x:
            self._nothing("This file does not open.")
            return self.toast.emit(f"Cannot open {f.name}: {x}", None)
        self.playing_file = key
        clip = {"id": "p1", "start": 0, "end": dur, "src": str(f), "in": 0, "mdur": dur, "enabled": True, "label": "", "note": "", "gain": 0, "audio": sound}
        e = {"fps": round(fps), "width": w, "height": h, "captions": [], "style": {**EC.STYLE, "show": False},
             "tracks": [{"id": "V1", "kind": "video", "hidden": False, "locked": False, "gain": 0, "brief": "", "clips": [clip]}]}
        self.screen.e, self.screen.img = e, QImage()
        names = SP.shot_names(self.d["beats"])
        self.strip.shots = [{**x, "id": names.get(str(x["id"]), x["id"])} for x in PS.times(f.parent)] if i["auto"] == "3d" else []
        self.strip.dur, self.strip.t = dur, 0.0
        self._what("")
        self.show_area.setCurrentIndex(0)
        self.bar.show()
        self.player.set_cut(None, None)  # the same path can hold a new video
        self.player.set_cut(None, e)
        if self.loop and self.isVisible():
            self.player.play()

    def _auto(self):
        self.loop = True
        if self.playing_file and self.stack.currentIndex() == 0:
            self.player.play()

    def toggle(self):
        if self.playing_file:
            self.loop = not self.player.is_playing
            self.player.toggle()

    def _played(self, on: bool):
        self.b_play.setIcon(icon("pause" if on else "play", C.text))
        if not on and self.loop and self.player.total and self.player.pos >= self.player.total - 1:
            QTimer.singleShot(0, lambda: self.loop and self.isVisible() and self.player.play())

    def _frame(self, img, f: int):
        if not self.playing_file:  # the last frame of a video that a still has replaced
            return
        self.screen.show_frame(img, f)
        t = f / self.player.fps
        self.strip.t = t
        self.strip.update()
        self.clock.setText(f"{t:.1f} / {self.strip.dur:.1f} s")
        if self.strip.shots:
            self._what(next((str(s.get("action") or "") for s in self.strip.shots if s["start"] <= t < s["end"]), ""))

    # ---------- the right side ----------
    def _side(self):
        i, s, shot = self.item(), self.scene(), self._shot()
        mark = self.d["marks"].get(shot["n"], {}) if shot else {}
        sig = str([self.sel, i and [i[k] for k in ("label", "status", "note", "shots")], s and [s["job"], ago(s["job"].get("started") or 0), s["shots"], s["video"]], shot, mark])
        if sig == self.side_sig:
            return
        if any(n.hasFocus() for n in self.side.findChildren(Note)) and self.side_key == self.sel:
            self.side_sig = None  # they are typing: look again next second
            return
        self.commit()
        self.side_sig, self.side_key = sig, self.sel
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(18, 16, 18, 18)
        v.setSpacing(8)
        self.side.setWidget(body)
        if not i and not s and not shot:
            return
        proj, key = self.proj, self.sel
        job = s["job"] if s else {}
        busy, on_job = job.get("state") == "running", key.startswith("job/")

        def part(text):
            v.addSpacing(10)
            v.addWidget(label(text, "head"))
        top = QHBoxLayout()
        top.addWidget(label(i["label"] if i else SP.shot_names(self.d["beats"])[shot["n"]] if shot else f"{self.beat} 3D", "head"))
        top.addStretch(1)
        if i or s:
            top.addWidget(button("", "folder", "Show the file", click=lambda: reveal(Path(i["path"]) if i else s["dir"])))
        if s:
            top.addWidget(button("", "hide", "Hide this 3D scene and all its versions", click=self._hide))
        v.addLayout(top)
        if shot:
            bits = [str(shot.get(k)) for k in ("size", "angle", "move") if shot.get(k)]
            if bits:
                v.addWidget(label(", ".join(bits), "faint", True))
            if shot.get("vo") and not str(shot["vo"]).startswith("["):  # "[No dialogue]" is not a line
                v.addWidget(label(f"“{shot['vo']}”", "muted", True))
        if on_job and busy:
            v.addWidget(label(f"{job.get('step')}, {ago(job['started'])}. You can keep working.", "muted", True))
            v.addWidget(button("Stop", kind="line", click=lambda: self._try(PS.stop, proj, s["name"])))
        elif on_job:
            x = label(job.get("message") or "It did not work.", "", True)
            x.setStyleSheet(f"color: {RED};")
            v.addWidget(x)
            v.addWidget(button("Try again", "refresh", kind="line", click=lambda: self._try(PS.again, proj, s["name"])))
        now = i or {"status": mark.get("status", ""), "note": mark.get("note", "")}

        def save(**kw):
            return SP.Project(proj).mark(key, **kw) if i else EC.mark_shot(proj, shot["n"], **kw)
        nxt = max((x["v"] for x in self.d["items"] if i and x["base"] == i["base"]), default=0) + 1
        if not on_job:
            if now["status"] == "ok":
                x = label(f"V{i['v']} is locked. The next one will be V{nxt}." if i else "Approved.", "", True)
                x.setStyleSheet(f"color: {C.green};")
                v.addWidget(x)
                v.addWidget(button("Unlock" if i else "Undo approve", kind="line", click=lambda: self._try(lambda: save(status=""))))
            else:
                two = QHBoxLayout()
                two.setSpacing(6)
                two.addWidget(button("Approve", "check", "Locks this version" if i else "", "ok", lambda: self._try(lambda: save(status="ok"))), 1)
                if not s:
                    redo = button("Redo", "refresh", "Claude makes a new version when you send your notes", "no",
                                  lambda: self._try(lambda: save(status="" if now["status"] == "redo" else "redo")))
                    redo.setCheckable(True)
                    redo.setChecked(now["status"] == "redo")
                    two.addWidget(redo, 1)
                v.addLayout(two)
            if i:
                v.addWidget(button("Put on timeline", "export", "At the time of its first shot, on a free track", "line", self._place))
        if s and busy and not on_job:
            v.addWidget(label("A new version is being made.", "muted", True))
        elif s and not on_job and PS.maker() and (s["dir"] / "scene.cpp").exists():
            part(f"Make V{nxt}")
            n = Note(now["note"], "Say what to change in plain words: slower push in, she looks at him, closer on the jar", 104)
            n.save.connect(lambda x: self._note(save, x))
            v.addWidget(n)
            v.addWidget(button("Change it", "refresh", "The 3D scene is changed in the background. This version is kept", "main",
                               lambda: self._change(s["name"], i["ver"], n)))
        elif not s:
            part("Note for Claude")
            n = Note(now["note"], "What should be different?", 104)
            n.save.connect(lambda x: self._note(save, x))
            v.addWidget(n)
            if i and shot and (mark.get("status") or mark.get("note")):  # left on the shot before it had a picture
                said = {"ok": "approved", "redo": "redo"}.get(mark.get("status"), "")
                v.addWidget(label("Older note on this shot: " + " ".join(x for x in (said, mark.get("note", "")) if x), "faint", True))
                v.addWidget(button("Clear it", kind="line", click=lambda: self._try(lambda: EC.mark_shot(proj, shot["n"], status="", note=""))))
        if s:
            part("Covers these shots")
            c = chips(PS.board(proj), s["shots"], 4, lambda: self._try(PS.link, proj, s["name"], c.chosen()), SP.shot_names(self.d["beats"]))
            v.addWidget(c)
        v.addStretch(1)

    def _note(self, save, text: str):
        try:
            save(note=text)
        except (EC.EditError, OSError) as x:
            self.toast.emit(str(x), None)

    def _try(self, f, *args) -> bool:
        self.commit()
        for n in self.side.findChildren(Note):
            n.clearFocus()  # the buttons take no focus, and a note being typed in holds the redraw back
        try:
            f(*args)
        except (PS.ScenesError, EC.EditError, OSError) as x:
            self.toast.emit(str(x), None)
            return False
        QTimer.singleShot(0, self.refresh)  # not inside the click of a button it replaces
        return True

    def _change(self, name: str, ver: str, n: Note):
        n.commit()
        if self._try(PS.change, self.proj, name, n.toPlainText(), ver):
            self.sel = f"job/{name}"

    def _hide(self):
        s = self.scene()
        if s["job"].get("state") == "running":
            return self.toast.emit("It is still being made. Stop it first", None)
        if self._try(lambda: PS.set_meta(self.proj, s["name"], hidden=True)):
            self.toast.emit("Hidden. Its files are kept", None)

    def _place(self):
        proj, i = self.proj, self.item()
        dur = sum(float(s.get("dur") or 2) for s in self.shots() if s["n"] in i["shots"]) if i["kind"] == "image" else 0

        def go():
            try:
                self._placing.emit(proj, PS.place_file(proj, i["path"], i["shots"], i["label"], "you", dur))  # the first time, this measures every clip
            except Exception as x:
                self._placing.emit(proj, x)
        threading.Thread(target=go, daemon=True).start()

    def _placed(self, proj, got):
        if isinstance(got, Exception):
            return self.toast.emit(str(got), None)
        self.toast.emit("It was on the timeline already" if got[1] else "On the timeline", None)
        self.placed.emit(proj, got[0])

    # ---------- keys, and the hand-over ----------
    def key(self, ev) -> bool:
        if ev.key() == Qt.Key.Key_Space and self.stack.currentIndex() == 0:
            self.toggle()
            return True
        return False

    def send(self):
        import ticket as TK
        from PySide6.QtGui import QGuiApplication
        self.commit()
        t = self.window().t
        if EC.notes(TK.proj_of(t)) == "no notes":
            return self.toast.emit("No notes yet. Approve, redo or write a note first", None)
        QGuiApplication.clipboard().setText(f"Do my studio notes on #{t['tag']} (mastercut/edit_core.py {t['tag']} notes)")
        self.toast.emit("Copied. Paste it to Claude", None)
