"""MasterCut playback: decodes the cut live (no rendering first), keeps picture locked to sound, loads thumbnails and waves.

The sound is the same mixed WAV the export uses and is the clock; pictures are decoded ahead of it on a worker thread.
"""
from __future__ import annotations

import collections
import hashlib
import os
import subprocess
import threading
import time
from pathlib import Path

import av
import numpy as np
import sounddevice as sd
import soundfile as sf
from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainterPath, QPen, QPixmap

import edit_core as EC

# PyAV is silent by default. Never call av.logging.set_level here: its handler takes Python's lock for every message,
# and closing a video holds that lock while waiting for the decoder, so the window can freeze for good.
THUMBS = Path(__file__).resolve().parent / "studio" / "thumbs"  # small previews, kept so a cut opens with its pictures
AHEAD = 40  # frames decoded ahead while playing


def qimage(a: np.ndarray) -> QImage:
    a = np.ascontiguousarray(a)
    h, w = a.shape[:2]
    return QImage(a.data, w, h, w * 3, QImage.Format.Format_RGB888).copy()


class Decoder:
    """One open video file; get(t) is exact, and cheap when t moves forward."""

    def __init__(self, src: str, threads: int):
        self.c = av.open(src)
        self.s = self.c.streams.video[0]
        self.s.thread_type = "AUTO"
        self.s.codec_context.thread_count = threads  # each one holds full-size frames: "all cores" per file ate 5 GB
        self.t0 = float((self.s.start_time or 0) * self.s.time_base)
        self.it = self.cur = self.nxt = None

    def close(self):
        self.c.close()

    def _time(self, f) -> float:
        return f.time - self.t0 if f.time is not None else 0.0

    def _step(self) -> bool:
        self.cur, self.nxt = self.nxt or self.cur, next(self.it, None)
        return self.nxt is not None

    def seek(self, t: float):
        self.c.seek(max(0, int((t + self.t0) / self.s.time_base)), stream=self.s)
        self.it = self.c.decode(self.s)
        self.cur = self.nxt = None
        self._step()
        self.cur = self.nxt
        self._step()

    def get(self, t: float, stop=lambda: False, exact: bool = True):
        """The frame on screen at source second t; None when `stop` cut the search short."""
        if self.cur is None or t < self._time(self.cur) or t > self._time(self.cur) + 1.5:
            self.seek(t)
        while exact and self.nxt is not None and self._time(self.nxt) <= t:
            if stop():
                return None
            self._step()
        return self.cur


def picture(frame, W: int, H: int, at: tuple[float, float] = (.5, .5)) -> np.ndarray:
    """A decoded frame, or an RGB array, scaled to cover W x H like the export does. at: which part stays (EC.place)."""
    if isinstance(frame, np.ndarray):
        frame = av.VideoFrame.from_ndarray(frame, "rgb24")
        rot, cs = 0, None
    else:
        rot, cs = int(getattr(frame, "rotation", 0) or 0) % 360, "ITU709"
    w, h = (frame.height, frame.width) if rot in (90, 270) else (frame.width, frame.height)
    k = max(W / w, H / h)
    w, h = max(W, round(w * k)), max(H, round(h * k))
    a = frame.reformat(*((h, w) if rot in (90, 270) else (w, h)), "rgb24", src_colorspace=cs).to_ndarray()
    if rot:
        a = np.rot90(a, rot // 90)
    y, x = int((h - H) * at[1]), int((w - W) * at[0])
    return a[y:y + H, x:x + W]


def still(src: str) -> np.ndarray:
    from PIL import Image, ImageOps
    with Image.open(src) as im:
        return np.asarray(ImageOps.exif_transpose(im).convert("RGB"))


class Pool:
    """A few open files, the least recently used one closed first."""

    def __init__(self, size: int, threads: int):
        self.size, self.threads, self.d = size, threads, collections.OrderedDict()
        self.stamps: dict[str, int] = {}

    def get(self, src: str):
        st = os.stat(src).st_mtime_ns
        if self.stamps.get(src) != st:  # drawn again since it was opened, like a previs after a change
            self.drop(src)
            self.stamps[src] = st
        if src not in self.d:
            self.d[src] = still(src) if Path(src).suffix.lower() in EC.IMAGES else Decoder(src, self.threads)
            while len(self.d) > self.size:
                self._close(self.d.popitem(last=False)[1])
        self.d.move_to_end(src)
        return self.d[src]

    def drop(self, src: str):
        if src in self.d:
            self._close(self.d.pop(src))

    @staticmethod
    def _close(x):
        if isinstance(x, Decoder):
            x.close()


def outputs() -> list[str]:
    """The speakers and headsets Windows can play to now, by full name."""
    if not Player.live:  # PortAudio only knows what it saw at start: look again, for a headset plugged in later
        sd._terminate()
        sd._initialize()
    return [d["name"] for d in _outs()]


def _outs() -> list[dict]:
    apis = {a["name"]: i for i, a in enumerate(sd.query_hostapis())}
    api = apis.get("Windows WASAPI", sd.default.hostapi)
    return [d for d in sd.query_devices() if d["hostapi"] == api and d["max_output_channels"] > 0]


class Player(QObject):
    shown = Signal(QImage, int)      # picture, frame number
    playing = Signal(bool)
    sound = Signal(bool)             # False while a new mix is being made
    problem = Signal(str)
    live: set = set()                # players with an open sound stream
    out: str | None = None           # chosen speaker, by name; None follows Windows

    def __init__(self, parent=None):
        super().__init__(parent)
        self.e, self.cut, self.segs, self.total, self.fps = None, None, [], 0, 30
        self.size, self.places = (540, 960), {}  # places: which part of each clip's picture is kept
        self.pos, self.is_playing, self.scrub = 0, False, False
        self.cv = threading.Condition()
        self.want: int | None = None
        self.buf: collections.OrderedDict[int, QImage] = collections.OrderedDict()
        self.gen, self.next_f, self.quit = 0, 0, False
        self.pcm: np.ndarray | None = None
        self.pcm_key, self.mix_gen, self.mix_lock = None, 0, threading.Lock()
        self.stream, self.apos, self.at, self.began = None, 0, 0.0, 0
        self.waiting, self.level, self.warned, self.testing = False, 0.0, None, None
        self.tick = QTimer(self, interval=8, timerType=Qt.TimerType.PreciseTimer, timeout=self._tick)
        self.mix_timer = QTimer(self, interval=200, singleShot=True, timeout=self._mix)
        self._mixed.connect(self._set_mix)
        self._still.connect(self._show_still)
        self.th = threading.Thread(target=self._work, daemon=True)
        self.th.start()

    _mixed = Signal(object, object, int)
    _still = Signal(QImage, int, int)

    # ---------- the cut ----------
    def set_cut(self, cut: EC.Cut | None, e: dict | None):
        same = cut is not None and self.cut is not None and cut.path == self.cut.path
        if not same:
            self.pause()
            self.pcm, self.pcm_key, self.pos = None, None, 0
        self.cut, self.e = cut, e
        segs = EC.segments(e) if e else []
        looks = [(a, b, c and (c["src"], c["in"], c["start"], EC.speed(c), EC.place(e, c))) for a, b, c in segs]
        looks.append(e and (e["width"], e["height"]))
        changed = not same or looks != getattr(self, "_looks", None)
        self._looks = looks
        with self.cv:
            self.places = {c["id"]: EC.place(e, c) for _, _, c in segs if c}
            self.segs, self.total = segs, segs[-1][1] if segs else 0
            self.fps = e["fps"] if e else 30
            if e:
                h = min(960, e["height"])
                self.size = (max(2, round(h * e["width"] / e["height"])), h)
                if self.size[0] > 1280:
                    self.size = (1280, round(1280 * e["height"] / e["width"]))
            if changed:
                self.gen += 1
                self.buf.clear()
                self.next_f = self.pos
        if changed and not self.is_playing:
            self.seek(min(self.pos, max(0, self.total - 1)))
        if e:
            self.mix_timer.start()

    def _mix(self):
        self.mix_gen += 1
        gen, cut, e = self.mix_gen, self.cut, self.e
        if not cut:
            return
        if self.pcm is None:
            self.sound.emit(False)

        def go():
            try:
                with self.mix_lock:  # one at a time; a mix that is already out of date is never made
                    if gen != self.mix_gen:
                        return
                    f = EC.mix(cut, e)
                pcm = None if str(f) == self.pcm_key else sf.read(f, dtype="int16", always_2d=True)[0]
                self._mixed.emit(pcm, str(f), gen)
            except Exception as x:  # shown to the user; the picture keeps working
                self._mixed.emit(x, None, gen)
        threading.Thread(target=go, daemon=True).start()

    def _set_mix(self, pcm, key, gen):
        if gen != self.mix_gen:
            return
        if isinstance(pcm, Exception):
            return self.problem.emit(f"Sound: {pcm}")
        if pcm is not None:
            self.pcm, self.pcm_key = pcm, key
        self.sound.emit(True)

    # ---------- transport ----------
    def seek(self, f: int, scrub: bool = False):
        f = max(0, min(f, max(0, self.total - 1)))
        was = self.is_playing
        if was:
            self._stop_audio()
        self.pos, self.scrub = f, scrub
        with self.cv:
            self.gen += 1
            self.buf.clear()
            self.next_f = f
            self.want = None if was else f
            self.cv.notify()
        if was:
            self._start_audio()

    def toggle(self):
        self.pause() if self.is_playing else self.play()

    def play(self):
        if self.is_playing or not self.total:
            return
        if self.pos >= self.total - 1:
            self.pos = 0
        with self.cv:
            self.gen += 1
            self.buf.clear()
            self.next_f, self.want, self.is_playing = self.pos, None, True
            self.cv.notify()
        self._start_audio()
        self.playing.emit(True)
        if self.pcm is not None and self.warned != self.pcm_key and not self.pcm.any():  # said once per mix
            self.warned = self.pcm_key
            self.problem.emit("Nothing on this timeline makes sound yet. Add a voice or music clip, or tick "
                              "“Play its own sound” on a video clip.")

    def pause(self):
        if not self.is_playing:
            return
        self._stop_audio()
        with self.cv:
            self.is_playing = False
        self.playing.emit(False)
        self.seek(self.pos)

    def _start_audio(self):
        """Sound starts once a few pictures are ready, so both begin together."""
        self.waiting, self.at, self.began = True, time.perf_counter(), self.pos
        self.tick.start()

    def _go(self):
        self.waiting = False
        self.apos = round(self.pos / self.fps * 48000)
        self.at, self.lat, self.base = time.perf_counter(), 0.0, self.apos
        try:
            self.stream = self._speaker(self._fill)
            self.lat = self.stream.latency
            Player.live.add(self)
            self.stream.start()
        except Exception as x:  # no speakers: play silently on the system clock
            self._stop_stream()
            self.problem.emit(f"No sound device: {x}")

    def _speaker(self, callback, **k):
        """A stream on the chosen speaker, or on the Windows default if that one is gone or refuses."""
        names, how = outputs(), {}
        if Player.out in names:
            d = _outs()[names.index(Player.out)]
            how["device"] = d["index"]
            if "WASAPI" in sd.query_hostapis(d["hostapi"])["name"]:
                how["extra_settings"] = sd.WasapiSettings(auto_convert=True)
        k = {"samplerate": 48000, "channels": 2, "dtype": "int16", "latency": "low", "callback": callback, **k}
        if how:
            try:
                return sd.OutputStream(**k, **how)
            except sd.PortAudioError:
                pass
        if Player.out:
            self.problem.emit(f"{Player.out} is not available, so sound plays on the Windows default.")
        return sd.OutputStream(**k)

    def test_sound(self):
        """Two soft notes on the chosen speaker."""
        self.pause()
        self._stop_test()
        t = np.arange(48000) / 48000
        tone = sum(np.where(t > s, np.sin(2 * np.pi * f * (t - s)) * np.exp(-6 * (t - s).clip(0)), 0) for s, f in ((0, 523.25), (0.22, 783.99)))
        tone = np.repeat((np.clip(tone * 0.3, -1, 1) * 32767 * np.minimum(1, t * 200)).astype(np.int16)[:, None], 2, 1)
        at = 0

        def fill(out, n, _t, _status):
            nonlocal at
            part = tone[at:at + n]
            out[:len(part)], out[len(part):] = part, 0
            at += n
        try:
            self.testing = self._speaker(fill)
            Player.live.add("test")
            self.testing.start()
            QTimer.singleShot(1500, self._stop_test)
        except Exception as x:
            self._stop_test()
            self.problem.emit(f"No sound device: {x}")

    def _stop_test(self):
        if self.testing:
            self.testing.abort()
            self.testing.close()
            self.testing = None
        Player.live.discard("test")

    def _fill(self, out, n, _t, _status):
        pcm, a = self.pcm, self.apos
        k = 0
        if pcm is not None and a < len(pcm):
            k = min(n, len(pcm) - a)
            out[:k] = pcm[a:a + k]
        out[k:] = 0
        self.level = float(np.abs(out[::4].astype(np.int32)).max()) / 32768
        self.apos, self.at, self.base = a + n, time.perf_counter(), a

    def set_output(self, name: str | None):
        """Play on this speaker from now on; switches at once if something is playing."""
        Player.out = name
        if self.is_playing:
            self.seek(self.pos)

    def _stop_audio(self):
        self.tick.stop()
        self._stop_stream()

    def _stop_stream(self):
        if self.stream:
            self.stream.abort()
            self.stream.close()
            self.stream = None
        self.level = 0.0
        Player.live.discard(self)

    def clock(self) -> int:
        """The frame being heard right now."""
        if self.waiting:
            return self.pos
        t = self.base / 48000 + time.perf_counter() - self.at - self.lat
        return max(self.began, int(t * self.fps + 1e-6))

    def _tick(self):
        if self.waiting:
            with self.cv:
                ready = len(self.buf) >= min(8, self.total - self.pos)
            if not ready and time.perf_counter() - self.at < 2.5:
                return
            self._go()
        f = self.clock()
        if f >= self.total:
            self.pos = self.total - 1
            return self.pause()
        img = None
        with self.cv:
            while self.buf and next(iter(self.buf)) <= f:
                img = self.buf.popitem(last=False)[1]
            if self.next_f < f:  # decoding fell behind: jump ahead instead of drifting
                self.next_f = f + 4
            self.cv.notify()
        if img is not None or f != self.pos:
            self.pos = f
            self.shown.emit(img or QImage(), f)

    def _show_still(self, img, f, gen):
        if gen == self.gen and not self.is_playing:
            self.shown.emit(img, f)

    # ---------- decoding thread ----------
    def _work(self):
        pool, bad = Pool(3, 4), set()
        while True:
            with self.cv:
                while not self.quit and self.want is None and not (
                        self.is_playing and len(self.buf) < AHEAD and self.next_f < self.total):
                    self.cv.wait()
                if self.quit:
                    return
                live = self.want is None
                f = self.next_f if live else self.want
                self.want = None
                gen, segs, places, (W, H), fps, scrub = self.gen, self.segs, self.places, self.size, self.fps, self.scrub
            stop = lambda: self.gen != gen or self.quit
            clip = next((c for a, b, c in segs if a <= f < b), None)
            img = None
            if clip:
                try:
                    d = pool.get(clip["src"])
                    if isinstance(d, Decoder):
                        t = EC.src_at(clip, (f + 0.49) / fps)
                        if scrub and not live and (d.cur is None or not 0 <= t - d._time(d.cur) < 1.5):
                            fr = d.get(t, exact=False)  # the nearest key frame at once, the exact one right after
                            if fr is not None and not stop():
                                self._still.emit(qimage(picture(fr, W, H, places[clip["id"]])), f, gen)
                        d = d.get(t, stop)
                    if stop():
                        continue
                    if d is not None:
                        img = qimage(picture(d, W, H, places[clip["id"]]))
                except Exception as x:
                    pool.drop(clip["src"])
                    if clip["src"] not in bad:
                        bad.add(clip["src"])
                        self.problem.emit(f"Cannot show {Path(clip['src']).name}: {x}")
            if img is None:
                img = QImage(W, H, QImage.Format.Format_RGB888)
                img.fill(Qt.GlobalColor.black)
            with self.cv:
                if stop():
                    continue
                if live:
                    self.buf[f] = img
                    if self.next_f == f:
                        self.next_f = f + 1
            if not live:
                self._still.emit(img, f, gen)

    def close(self):
        self.pause()
        with self.cv:
            self.quit = True
            self.cv.notify()
        self.th.join(2)


class Media(QObject):
    """Thumbnails and sound waves, loaded in the background; a miss returns None and `ready` fires when it is there."""
    ready = Signal()
    _img = Signal(object, QImage)
    _peaks = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pix: collections.OrderedDict = collections.OrderedDict()
        self.waves: dict[str, np.ndarray | None] = {}
        self.todo: collections.OrderedDict = collections.OrderedDict()
        self.cv = threading.Condition()
        self._img.connect(self._got)
        self._peaks.connect(self._got_wave)
        self.note = QTimer(self, interval=60, singleShot=True, timeout=self.ready.emit)
        for _ in range(2):
            threading.Thread(target=self._work, daemon=True).start()

    def thumb(self, src: str, t: float, h: int = 120) -> QPixmap | None:
        k = (src, round(t, 2), h)
        if k in self.pix:
            self.pix.move_to_end(k)
            return self.pix[k]
        with self.cv:
            self.todo[k] = None
            self.todo.move_to_end(k)
            while len(self.todo) > 160:  # scrolled past: forget the oldest wishes
                self.todo.popitem(last=False)
            self.cv.notify()
        return None

    def forget(self, src: str):
        """The file changed: ask for its pictures again."""
        for k in [k for k in self.pix if k[0] == src]:
            del self.pix[k]

    def wave(self, src: str) -> np.ndarray | None:
        """Loudness peaks, 50 a second, 0..1."""
        if src not in self.waves:
            self.waves[src] = None

            def go():
                r = subprocess.run(["ffmpeg", "-v", "error", "-i", src, "-map", "0:a:0", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                                   capture_output=True, creationflags=EC.NO_WINDOW)
                a = np.abs(np.frombuffer(r.stdout[:len(r.stdout) // 320 * 320], "<i2").astype("f4")).reshape(-1, 160).max(1)
                self._peaks.emit(src, a / max(1.0, float(a.max(initial=1))))
            threading.Thread(target=go, daemon=True).start()
        return self.waves[src]

    def _got(self, k, img):
        self.pix[k] = QPixmap.fromImage(img) if not img.isNull() else QPixmap()
        while len(self.pix) > 1500:
            self.pix.popitem(last=False)
        if not self.note.isActive():
            self.note.start()

    def _got_wave(self, src, a):
        self.waves[src] = a
        self.ready.emit()

    def _work(self):
        pool, src, t = Pool(1, 1), "", 0.0
        while True:
            with self.cv:
                while not self.todo:
                    self.cv.wait()
                # stay in the open file and move forward through it: going back means decoding from a key frame again
                k = min((k for k in self.todo if k[0] == src and k[1] >= t), key=lambda k: k[1], default=None)
                k = k or next(reversed(self.todo))
                del self.todo[k]
            src, t, h = k
            try:
                st = os.stat(src)
                kept = THUMBS / (hashlib.md5(f"{src}|{st.st_mtime_ns}|{st.st_size}|{t}|{h}".encode()).hexdigest() + ".jpg")
                img = QImage(str(kept))
                if not img.isNull():
                    self._show(k, img)
                    continue
                d = pool.get(src)
                fr = d
                if isinstance(d, Decoder):
                    late = time.time() + 3  # a slow file: the nearest picture will do
                    fr = d.get(t, stop=lambda: time.time() > late) or d.cur
                fh, fw = fr.shape[:2] if isinstance(fr, np.ndarray) else (fr.height, fr.width)
                if int(getattr(fr, "rotation", 0) or 0) % 180:
                    fh, fw = fw, fh
                img = qimage(picture(fr, max(2, round(h * fw / fh)), h))
                THUMBS.mkdir(parents=True, exist_ok=True)
                part = kept.with_suffix(f".{threading.get_ident()}")
                if img.save(str(part), "JPG", 85):
                    os.replace(part, kept)
            except Exception:  # unreadable file: an empty picture, asked for once
                pool.drop(src)
                img = QImage()
            self._show(k, img)

    def _show(self, k, img):
        try:
            self._img.emit(k, img)
        except RuntimeError:  # the window closed while this picture was loading
            pass


def draw_caption(p, r: QRectF, e: dict, t: float) -> None:
    """The caption at second t, drawn into picture rect r at the size and place libass gives it in the export."""
    st = e["style"]
    c = next((c for c in e["captions"] if c["start"] <= t + 1e-4 < c["end"]), None)
    if not c or not st["show"]:
        return
    k = r.width() / 1080
    f = QFont(st["font"])
    f.setPixelSize(100)
    m = QFontMetricsF(f)
    f.setPixelSize(max(1, round(100 * st["size"] * k * 4 / (m.ascent() + m.descent()))))  # ASS sizes are line heights
    m = QFontMetricsF(f)  # laid out at 4x, so small previews keep their exact size
    room, lines = (r.width() - 80 * k) * 4, []
    for part in c["text"].split("\n"):
        words, line = part.split(), ""
        n = max(1, int(np.ceil(m.horizontalAdvance(part) / room)))
        goal = m.horizontalAdvance(part) / n
        for w in words:
            tryout = f"{line} {w}".strip()
            if line and (m.horizontalAdvance(tryout) > room or m.horizontalAdvance(line) >= goal):
                lines.append(line)
                line = w
            else:
                line = tryout
        lines.append(line)
    lh = m.ascent() + m.descent()
    path = QPainterPath()
    for i, s in enumerate(lines):
        path.addText(-m.horizontalAdvance(s) / 2, (i - len(lines) / 2) * lh + m.ascent(), f, s)
    p.save()
    p.setRenderHint(p.RenderHint.Antialiasing)
    p.translate(r.center().x(), r.top() + st["y"] * r.height())
    p.scale(0.25, 0.25)
    if st["outline"]:
        p.strokePath(path, QPen(QColor("black"), st["outline"] * 2 * k * 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                                Qt.PenJoinStyle.RoundJoin))
    p.fillPath(path, QColor(st["color"]))
    p.restore()
