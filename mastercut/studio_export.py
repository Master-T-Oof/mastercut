"""The export window: which sequences, shapes, name, size, which part, where. The export runs on by itself when the window is closed."""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QProgressBar, QVBoxLayout

import briefs as B
import edit_core as EC
from studio_look import button, label
from studio_timeline import clock


def free_name(f: Path) -> Path:
    """Never over an earlier export: 'x.mp4', then 'x (2).mp4'."""
    n, out = 1, f
    while out.exists():
        n += 1
        out = f.with_name(f"{f.stem} ({n}){f.suffix}")
    return out


def tag(title: str) -> str:
    return re.sub(r"[^0-9A-Za-z-]+", "-", title).strip("-")


def plan(front: str, seqs: list[dict], shapes: list[str]) -> list[tuple[dict, str, str]]:
    """(sequence, shape, file name without .mp4) for every file. front: the name's start, or all of it but the shape for one sequence."""
    return [(q, s, "_".join([front, *([tag(q["label"])] if len(seqs) > 1 else []), s.replace(":", "x")])) for q in seqs for s in shapes]


class Export(QDialog):
    state = Signal(int)          # percent while it runs, -1 when it is over
    done = Signal(object)        # {took, file, files, failed} or the error; file is the folder when there are several
    _step = Signal(int, int, str)
    _over = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Export")
        self.setMinimumWidth(460)
        self.running, self.cut, self.last, self.pr = False, None, None, None
        self.what = label("", "head")
        self.seqs = QListWidget()
        self.seqs.itemChanged.connect(lambda *_: self._picked())
        self.shapes = {}
        shapes = QHBoxLayout()
        shapes.setSpacing(18)
        for s in ("", *EC.SHAPES):  # "" is an edit in a shape of its own, such as 16:9
            c = self.shapes[s] = QCheckBox(s)
            c.toggled.connect(lambda *_: self._picked())
            shapes.addWidget(c)
        shapes.addStretch(1)
        self.name = QLineEdit()
        self.size, self.part = QComboBox(), QComboBox()
        self.part.currentIndexChanged.connect(lambda *_: self._length())
        self.folder = label("", "muted", True)
        self.long = label("", "faint")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.hide()
        self.note = label("", "muted", True)
        where = QHBoxLayout()
        where.addWidget(self.folder, 1)
        where.addWidget(button("Choose…", kind="line", click=self._choose))
        f = QFormLayout()
        f.setHorizontalSpacing(18)
        f.setVerticalSpacing(12)
        for text, w in (("Sequences", self.seqs), ("Shapes", shapes), ("Name", self.name), ("Size", self.size), ("Part", self.part), ("Length", self.long), ("Folder", where)):
            f.addRow(label(text, "muted"), w)
            if hasattr(w, "setAccessibleName"):
                w.setAccessibleName(text)
        self.b_go = button("Export", kind="main", click=self.start)
        self.b_go.setDefault(True)
        self.b_all = button("Export everything", kind="line", click=self.everything)
        self.b_all.setToolTip("The newest version of every sequence, in 9:16, 4:5 and 1:1")
        self.b_show = button("Show file", kind="line", click=self._show)
        self.b_close = button("Close", kind="line", click=self.close)
        low = QHBoxLayout()
        low.addWidget(self.b_show)
        low.addStretch(1)
        low.addWidget(self.b_close)
        low.addWidget(self.b_all)
        low.addWidget(self.b_go)
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 18)
        v.setSpacing(16)
        v.addWidget(self.what)
        v.addLayout(f)
        v.addWidget(self.bar)
        v.addWidget(self.note)
        v.addLayout(low)
        self._step.connect(self._moved)
        self._over.connect(self._finished)

    def ask(self, pr, ref: str):
        """Open the window with this sequence ticked. While an export runs it only shows how far that one is."""
        if not self.running:
            try:
                q, all_ = pr.seq(ref), pr.sequences()
                cut = pr.cut(q["id"])
                e = cut.load()
            except (EC.EditError, OSError, ValueError) as x:
                return self.done.emit(x)
            self.pr, self.cut, self.e, self.last, self.title = pr, cut, e, None, q["label"]
            self.what.setText(f"Export {cut.proj.name}")
            self.seqs.blockSignals(True)
            self.seqs.clear()
            for s in all_:
                it = QListWidgetItem(s["label"])
                it.setData(Qt.ItemDataRole.UserRole, s)
                it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked if s["id"] == q["id"] else Qt.CheckState.Unchecked)
                self.seqs.addItem(it)
            self.seqs.blockSignals(False)
            self.seqs.setFixedHeight(min(5, len(all_)) * max(30, self.seqs.sizeHintForRow(0)) + 10)
            own = EC.shape_of(e)
            try:
                want = B.aspects(B.of(cut.proj.name) or {})
            except (B.BriefError, OSError, ValueError):
                want = []
            for s, c in self.shapes.items():
                c.blockSignals(True)
                c.setChecked(s == own or s in want or not s and own not in EC.SHAPES)
                c.blockSignals(False)
            self.shapes[""].setText(own)
            self.shapes[""].setVisible(own not in EC.SHAPES)
            self.dir = cut.proj / "08-edit" / "exports"
            self._folder()
            keep, side = self.size.currentIndex(), min(e["width"], e["height"])
            self.size.clear()
            self.size.addItems([f"Full quality, {side}p", f"Small, {side // 2}p (to send around)"])
            self.size.setCurrentIndex(max(0, keep))
            a, b = e.get("inout") or (None, None)
            total = EC.duration(e)
            self.ranges = [None]
            self.part.clear()
            self.part.addItem("Whole sequence")
            if a is not None or b is not None:
                self.ranges.append((a or 0.0, total if b is None else min(b, total)))
                self.part.addItem("In to Out")
                self.part.setCurrentIndex(1)
            self.names, self.many = {False: f"{cut.proj.name}_{tag(self.title)}", True: cut.proj.name}, False
            self.name.setText(self.names[False])
            self.note.setText("" if total else "This sequence is empty")
            self.bar.hide()
            self._picked()
        self.b_show.setVisible(bool(self.last))
        self.show()
        self.raise_()
        self.activateWindow()
        self.name.selectAll()
        self.name.setFocus()

    def ticked(self) -> tuple[list[dict], list[str]]:
        rows = [self.seqs.item(i) for i in range(self.seqs.count())]
        own = EC.shape_of(self.e)
        return ([it.data(Qt.ItemDataRole.UserRole) for it in rows if it.checkState() == Qt.CheckState.Checked],
                [s or own for s, c in self.shapes.items() if c.isChecked() and (s or own not in EC.SHAPES)])

    def _picked(self):
        """What is ticked decides the name, the part and what the button says."""
        if not self.cut or self.running:
            return
        seqs, shapes = self.ticked()
        many = len(seqs) > 1
        if many != self.many:  # the sequence's own name goes into each file name, so the field keeps only the start
            self.names[self.many], self.many = self.name.text(), many
            self.name.setText(self.names[many])
        alone = [q["id"] for q in seqs] == [self.cut.seq]  # In to Out belongs to the sequence the window was opened for
        if not alone:
            self.part.setCurrentIndex(0)
        self.part.setEnabled(alone)
        n = len(seqs) * len(shapes)
        self.b_go.setText(f"Export {n} files" if n > 1 else "Export")
        self.b_go.setEnabled(n > 0 and (not alone or EC.duration(self.e) > 0))
        names = [f"{x[2]}.mp4" for x in plan(self._front(), seqs, shapes)]
        self.b_go.setToolTip("\n".join(names))
        self._length()

    def _front(self) -> str:
        return re.sub(r'[<>:"/\\|?*]+', "-", self.name.text().strip()).removesuffix(".mp4") or self.cut.proj.name

    def everything(self):
        """Every sequence, the newest version of each, in every feed shape."""
        if self.running or not self.cut:
            return
        rows = [self.seqs.item(i) for i in range(self.seqs.count())]
        new = {q["name"]: q for q in sorted((it.data(Qt.ItemDataRole.UserRole) for it in rows), key=lambda q: q["v"])}
        for it in rows:
            q = it.data(Qt.ItemDataRole.UserRole)
            it.setCheckState(Qt.CheckState.Checked if new[q["name"]]["id"] == q["id"] else Qt.CheckState.Unchecked)
        for s, c in self.shapes.items():
            c.setChecked(bool(s))
        self.start()

    def _length(self):
        if self.cut and 0 <= self.part.currentIndex() < len(self.ranges):
            a, b = self.ranges[self.part.currentIndex()] or (0.0, EC.duration(self.e))
            self.long.setText("Each sequence in full" if not self.part.isEnabled() else clock(b - a, self.e["fps"]))

    def _folder(self):
        try:
            text = str(self.dir.relative_to(self.cut.proj.parent))
        except ValueError:
            text = str(self.dir)
        self.folder.setText(text.replace("\\", "\\\u200b"))
        self.folder.setToolTip(str(self.dir))

    def _choose(self):
        d = QFileDialog.getExistingDirectory(self, "Export to", str(self.dir if self.dir.is_dir() else self.cut.proj))
        if d:
            self.dir = Path(d)
            self._folder()

    def _lock(self, on: bool):
        for w in (self.seqs, *self.shapes.values(), self.name, self.size, self.part, self.b_go, self.b_all):
            w.setEnabled(not on)
        if not on:
            self._picked()

    def start(self):
        seqs, shapes = self.ticked() if self.cut else ([], [])
        if self.running or not seqs or not shapes:
            return
        jobs, pr, folder = plan(self._front(), seqs, shapes), self.pr, self.dir
        part, small = self.ranges[self.part.currentIndex()], self.size.currentIndex() == 1
        self.running = True
        self._lock(True)
        self.b_show.hide()
        self.bar.setValue(0)
        self.bar.show()
        self.note.setText("You can close this window, it goes on by itself")
        self.state.emit(0)

        def go():
            t0, files, failed = time.time(), [], []
            for i, (q, shape, name) in enumerate(jobs):
                try:
                    r = EC.export(pr.cut(q["id"]), free_name(folder / f"{name}.mp4"),
                                  lambda a, b: self._step.emit(1000 * i + 1000 * a // max(1, b), 1000 * len(jobs), name), part, small,
                                  "" if shape not in EC.SHAPES else shape)
                    files.append(Path(r["file"]))
                except Exception as x:
                    failed.append((f"{q['label']} {shape}: {x}" if len(jobs) > 1 else str(x)))
            self._over.emit({"took": time.time() - t0, "files": files, "failed": failed, "file": str(files[0] if len(files) == 1 else folder)}
                            if files else EC.EditError("; ".join(dict.fromkeys(failed))))
        threading.Thread(target=go, daemon=True).start()

    def _moved(self, a: int, b: int, name: str):
        self.bar.setValue(100 * a // b)
        self.state.emit(100 * a // b)
        if b > 1000:
            self.note.setText(f"{a // 1000 + (a < b)} of {b // 1000}: {name}\nYou can close this window, it goes on by itself")

    def _finished(self, r):
        self.running = False
        self._lock(False)
        self.state.emit(-1)
        if isinstance(r, Exception):
            self.bar.hide()
            self.note.setText(f"Export stopped: {r}")
        else:
            self.last, n = Path(r["file"]), len(r["files"])
            self.bar.setValue(100)
            text = f"Done in {r['took']:.0f} s: {self.last.name if n == 1 else f'{n} files'}"
            self.note.setText("\n".join([text, *(f"Not exported, {x}" for x in r["failed"])]))
            self.b_show.setText("Show file" if n == 1 else "Show folder")
            self.b_show.show()
        self.done.emit(r)

    def _show(self):
        from studio_editor import reveal
        reveal(self.last)
