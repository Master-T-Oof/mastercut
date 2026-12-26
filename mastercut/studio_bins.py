"""The Project panel: every sequence, clip, 3D scene, still and sound of the ad in bins, and the sequence tabs above the timeline."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QMimeData, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QInputDialog, QLineEdit, QMenu, QMessageBox, QStyle,
                               QStyledItemDelegate, QTabBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import edit_core as EC
import studio_project as SP
from studio_look import C, ICON, button, cover, font, icon_font

ROOT = Path(__file__).resolve().parent.parent
CLIP, KEYS = "application/x-studio-clip", "application/x-studio-keys"
FILES = "Media (*.mp4 *.mov *.webm *.mkv *.m4v *.png *.jpg *.jpeg *.webp *.wav *.mp3 *.m4a)"
DATA = Qt.ItemDataRole.UserRole
GLYPH = {"bin": "\ue8b7", "seq": "\ue8b2", "audio": "\ue8d6"}


def ask(parent, title: str, text: str = "", name: str = "Name") -> str:
    s, ok = QInputDialog.getText(parent, title, name, QLineEdit.EchoMode.Normal, text)
    return " ".join(s.split()) if ok else ""


class Row(QStyledItemDelegate):
    """A picture or a glyph, the name, and what the user decided about it."""

    def __init__(self, tree, media):
        super().__init__(tree)
        self.media = media

    def sizeHint(self, o, ix):
        return QSize(100, 44 if (ix.data(DATA) or {}).get("t") in ("item", "shot") else 30)

    def updateEditorGeometry(self, ed, o, ix):
        ed.setGeometry(o.rect.adjusted(24, 3, -6, -3))

    def paint(self, p, o, ix):
        d = ix.data(DATA) or {}
        p.save()
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        r, S = QRectF(o.rect).adjusted(0, 1, -4, -1), QStyle.StateFlag
        if o.state & (S.State_Selected | S.State_MouseOver):
            path = QPainterPath()
            path.addRoundedRect(r, 6, 6)
            p.fillPath(path, QColor(C.hover if o.state & S.State_Selected else C.lane))
        x, dim = r.left() + 6, d.get("hidden") or d.get("missing") or d.get("t") == "item" and not d["last"]
        if d.get("t") in ("item", "shot") and d.get("kind") != "audio":
            box = QRectF(x, r.top() + 3, 34, r.height() - 6)
            path = QPainterPath()
            path.addRoundedRect(box, 4, 4)
            p.fillPath(path, QColor(C.card))
            pm = None if d.get("missing") else self.media.thumb(d["path"], d.get("in", 0) + 0.3)
            if pm and not pm.isNull():
                p.setOpacity(0.5 if dim else 1)
                cover(p, box, pm, 4)
                p.setOpacity(1)
            x += 44
        else:
            p.setFont(icon_font(10.5))
            p.setPen(QColor(C.blue if d.get("on") else C.music if d.get("kind") == "audio" else C.muted))
            p.drawText(QRectF(x, r.top(), 18, r.height()), Qt.AlignmentFlag.AlignCenter, GLYPH["audio" if d.get("kind") == "audio" else d.get("t", "bin")])
            x += 26
        end = r.right() - 8
        tag, col = {"ok": (ICON["lock"], C.green), "redo": (ICON["refresh"], C.amber)}.get(d.get("status"), ("", ""))
        if tag:
            p.setFont(icon_font(10))
            p.setPen(QColor(col))
            p.drawText(QRectF(end - 16, r.top(), 16, r.height()), Qt.AlignmentFlag.AlignCenter, tag)
            end -= 22
        if d.get("count"):
            p.setFont(font(8.5))
            p.setPen(QColor(C.faint))
            p.drawText(QRectF(end - 40, r.top(), 40, r.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, str(d["count"]))
            end -= 30
        f = font(9.5, 600 if d.get("on") or d.get("t") == "bin" else 400)
        p.setFont(f)
        p.setPen(QColor(C.faint if dim else C.text))
        p.drawText(QRectF(x, r.top(), end - x, r.height()), Qt.AlignmentFlag.AlignVCenter,
                   QFontMetricsF(f).elidedText(d.get("label", ""), Qt.TextElideMode.ElideMiddle, end - x))
        p.restore()


class Tree(QTreeWidget):
    moved = Signal(list, str)      # keys, bin
    files = Signal(list, str)      # paths from Windows, bin
    remove = Signal()

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setIndentation(14)
        self.setMouseTracking(True)
        self.setAccessibleName("Project")
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed)
        self.setExpandsOnDoubleClick(False)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    def event(self, ev):
        # while this panel has the keys, these mean something here and not on the timeline
        if ev.type() == ev.Type.ShortcutOverride and (ev.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Delete,
                                                                  Qt.Key.Key_Backspace, Qt.Key.Key_F2) and not ev.modifiers() & ~Qt.KeyboardModifier.KeypadModifier):
            ev.accept()
            return True
        return super().event(ev)

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            return self.remove.emit()
        super().keyPressEvent(ev)

    def picked(self) -> list[dict]:
        return [i.data(0, DATA) for i in self.selectedItems()]

    def mimeTypes(self):
        return [KEYS, "text/uri-list"]

    def mimeData(self, items):
        m, ds = QMimeData(), [i.data(0, DATA) for i in items]
        clips = [clip_of(d) for d in ds if d["t"] in ("item", "shot") and not d.get("missing")]
        if clips:
            m.setData(CLIP, json.dumps(clips).encode())
            m.setUrls([QUrl.fromLocalFile(c["src"]) for c in clips])
        m.setData(KEYS, json.dumps([d["key"] for d in ds if d["t"] in ("item", "seq") or d["t"] == "bin" and not d["auto"]]).encode())
        return m

    def _bin(self, ev) -> str | None:
        it = self.itemAt(ev.position().toPoint())
        while it and it.data(0, DATA)["t"] != "bin":
            it = it.parent()
        return it.data(0, DATA)["id"] if it else None

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasFormat(KEYS) or ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev):
        self.setDropIndicatorShown(False)
        self.dragEnterEvent(ev)

    def dropEvent(self, ev):
        b, m = self._bin(ev), ev.mimeData()
        ev.setDropAction(Qt.DropAction.CopyAction)
        ev.accept()
        if m.hasFormat(KEYS):
            if ev.source() is self:
                self.moved.emit(json.loads(bytes(m.data(KEYS))), b or "")
        else:
            self.files.emit([u.toLocalFile() for u in m.urls() if u.isLocalFile()], b or "")


def clip_of(d: dict) -> dict:
    """What the timeline needs to add this."""
    return {"src": d["path"], **{k: d[k] for k in ("in", "dur") if k in d}}


class Bins(QWidget):
    toast = Signal(str, object)
    names = Signal(dict)              # {path: name} for the timeline
    use = Signal(list, bool)          # clips to the playhead, make room for them
    open_seq = Signal(str)
    export_seq = Signal(str)
    changed = Signal(list, str)       # sequences, the open one
    judged = Signal()                 # something was approved, sent back or renamed
    _got = Signal(int, object)

    def __init__(self, media):
        super().__init__(objectName="panel")
        self.pr: SP.Project | None = None
        self.no, self.shape, self.items = 0, None, []
        self.shut = {"3d", "stills", "assets", "audio", "footage"}
        self.all = False
        self.find = QLineEdit(placeholderText="Search")
        self.find.setClearButtonEnabled(True)
        self.find.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # the keys belong to the timeline when a cut opens
        self.find.setAccessibleName("Search the project and your footage")
        self.find.setToolTip("Search this project and your footage library")
        self.typed = QTimer(self, singleShot=True, interval=250, timeout=lambda: self.refresh(True))
        self.find.textChanged.connect(lambda *_: self.typed.start())
        self.tree = Tree()
        self.tree.setItemDelegate(Row(self.tree, media))
        media.ready.connect(self.tree.viewport().update)
        self.tree.itemDoubleClicked.connect(self._open)
        self.tree.itemExpanded.connect(lambda i: self.shut.discard(i.data(0, DATA)["id"]))
        self.tree.itemCollapsed.connect(lambda i: self.shut.add(i.data(0, DATA)["id"]) if not self.find.text().strip() else None)
        self.tree.itemClicked.connect(self._click)
        self.tree.itemChanged.connect(self._renamed)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.moved.connect(self._move)
        self.tree.files.connect(self.add_files)
        self.tree.remove.connect(self.remove)
        self._got.connect(self._fill)
        h = QHBoxLayout()
        h.setSpacing(2)
        h.addWidget(self.find, 1)
        for b in (button("\ue8b2", tip="New sequence (Ctrl+N)", kind="glyph", click=self.new_seq), button("\ue8f4", tip="New bin (Ctrl+B)", kind="glyph", click=self.new_bin),
                  button("\ue8b5", tip="Import files (Ctrl+I)", kind="glyph", click=self.import_)):
            h.addWidget(b)
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 8, 6, 6)
        v.setSpacing(6)
        v.addLayout(h)
        v.addWidget(self.tree)
        self.poll = QTimer(self, interval=2500, timeout=self.refresh)  # takes a thread some 30 ms; new takes show by themselves

    # ---------- filling ----------
    def set_project(self, proj: Path | None):
        self.no += 1
        self.pr, self.shape, self.items = SP.Project(proj) if proj else None, None, []
        self.tree.clear()
        self.find.clear()
        self.refresh() if proj else self.poll.stop()

    def refresh(self, force: bool = False):
        if not self.pr:
            return
        self.no += 1
        if force:
            self.shape = None
        self.poll.start()
        no, pr, q = self.no, self.pr, self.find.text().strip().lower()

        def go():
            try:
                items, seqs, on = pr.items(True), pr.sequences(), pr.active()
                for s in seqs:
                    c = EC.Cut(pr.proj, s["id"])
                    s["locked"] = bool(c.path.exists() and json.loads(c.path.read_text(encoding="utf-8")).get("locked"))
                self._got.emit(no, {"items": items, "seqs": seqs, "on": on, "bins": pr.bins(), "q": q, "found": footage(q) if len(q) > 2 else []})
            except (EC.EditError, OSError, ValueError):
                pass  # a file is being written; the next round has it
        threading.Thread(target=go, daemon=True).start()

    def _fill(self, no: int, d: dict):
        if no != self.no or self.tree.state() in (QAbstractItemView.State.EditingState, QAbstractItemView.State.DraggingState):
            return
        self.items = d["items"]
        shape = json.dumps([d, self.all], sort_keys=True, default=str)
        if shape == self.shape:
            return
        self.shape = shape
        self.names.emit(self.pr.names(d["items"]))
        self.changed.emit(d["seqs"], d["on"])
        q, t = d["q"], self.tree
        keep, at = {x["key"] for x in t.picked()}, t.verticalScrollBar().value()
        t.blockSignals(True)
        t.clear()
        nodes, F = {}, Qt.ItemFlag
        base = F.ItemIsEnabled | F.ItemIsSelectable | F.ItemIsDragEnabled

        def node(up, x: dict, flags):
            it = QTreeWidgetItem(up)
            it.setText(0, x["label"])
            it.setData(0, DATA, x)
            it.setFlags(flags)
            it.setToolTip(0, x.get("tip", ""))
            it.setSelected(x["key"] in keep)
            return it
        left = list(d["bins"])
        while left:  # a bin goes in after the bin around it
            ready = [b for b in left if not b["parent"] or b["parent"] in nodes] or left
            for b in ready:
                left.remove(b)
                nodes[b["id"]] = node(nodes.get(b["parent"]) or t.invisibleRootItem(), {"t": "bin", "key": f"bin:{b['id']}", "label": b["name"], **b}, base | F.ItemIsEditable | F.ItemIsDropEnabled)
        for s in d["seqs"]:
            if q in s["label"].lower():
                node(nodes.get(s.get("bin")) or nodes["seqs"], {"t": "seq", "key": f"seq:{s['id']}", "on": s["id"] == d["on"], "status": "ok" if s["locked"] else "", **s}, base | F.ItemIsEditable)
        for i in d["items"]:
            if (self.all or not i["hidden"]) and (q in i["label"].lower() or q in Path(i["path"]).name.lower()):
                tip = "\n".join(x for x in (i["key"], "The file is missing" if i["missing"] else "", i["note"]) if x)
                node(nodes.get(i["bin"]) or nodes[i["auto"]], {"t": "item", "tip": tip, **i}, base | F.ItemIsEditable)
        for bid, it in nodes.items():
            b, n = it.data(0, DATA), it.childCount()
            it.setData(0, DATA, {**b, "count": n})
            it.setExpanded(bool(q) or bid not in self.shut)

        def bare(it) -> bool:  # an empty automatic bin says nothing; while searching no empty bin does
            kids = [bare(it.child(k)) for k in range(it.childCount())]
            gone = it.data(0, DATA)["t"] == "bin" and all(kids) and (bool(q) or it.data(0, DATA)["auto"])
            it.setHidden(gone)
            return gone
        for k in range(t.topLevelItemCount()):
            bare(t.topLevelItem(k))
        if d["found"]:
            lib = node(t.invisibleRootItem(), {"t": "bin", "id": "lib", "key": "lib", "label": "Footage library", "auto": True, "count": len(d["found"])}, F.ItemIsEnabled)
            for k, s in enumerate(d["found"]):
                node(lib, {"t": "shot", "key": f"lib:{k}", "kind": "video", **s}, base)
            lib.setExpanded(True)
        t.blockSignals(False)
        t.verticalScrollBar().setValue(at)

    # ---------- doing ----------
    def _try(self, fn, *a, **k):
        try:
            r = fn(*a, **k)
        except (EC.EditError, OSError) as x:
            self.toast.emit(str(x)[:1].upper() + str(x)[1:], None)
            r = None
        self.refresh(True)
        return r

    def _click(self, it):
        if it.data(0, DATA)["t"] == "bin":
            it.setExpanded(not it.isExpanded())

    def _open(self, it):
        d = it.data(0, DATA)
        if d["t"] == "seq":
            self.open_seq.emit(d["id"])
        elif d["t"] in ("item", "shot"):
            self.use.emit([clip_of(d)], False)

    def _renamed(self, it):
        d, name = it.data(0, DATA), it.text(0).strip()
        if name == d["label"] or not name:
            return
        if d["t"] == "bin":
            self._try(self.pr.set_bin, d["id"], name=name)
        elif d["t"] == "seq":
            self._try(self.pr.rename_seq, d["id"], name)
        else:
            self._try(self.pr.set_items, [d["key"]], name=name)
            self.judged.emit()

    def rename(self):
        it = self.tree.currentItem()
        if it and it.flags() & Qt.ItemFlag.ItemIsEditable:
            if it.data(0, DATA)["t"] == "seq":  # the version number stays out of the box
                n = ask(self, "Rename sequence", it.data(0, DATA)["name"])
                return n and self._try(self.pr.rename_seq, it.data(0, DATA)["id"], n)
            self.tree.editItem(it)

    def _move(self, keys: list, b: str):
        bins = [k[4:] for k in keys if k.startswith("bin:")]
        rest = [k for k in keys if not k.startswith("bin:")]
        for x in bins:
            if x != b:
                self._try(self.pr.set_bin, x, parent="" if b in SP.BINS else b)
        if rest and b:
            self._try(self.pr.set_items, rest, bin=b)

    def add_files(self, paths: list, b: str = ""):
        if self.pr and paths:
            got = self._try(self.pr.add_files, [Path(p) for p in paths], "" if b == "seqs" else b)
            self.toast.emit(f"Imported {len(got)}" if got else "Nothing here MasterCut can use", None)
            for k in got or []:
                self.shut.discard(b or "assets")

    def _here(self) -> str:
        """The user's own bin that is selected, or the one around what is selected."""
        it = self.tree.currentItem()
        while it and it.data(0, DATA)["t"] != "bin":
            it = it.parent()
        d = it.data(0, DATA) if it else {}
        return "" if d.get("auto", True) else d["id"]

    def import_(self, b: str | None = None):
        if self.pr:
            fs, _ = QFileDialog.getOpenFileNames(self, "Import", str(self.pr.proj), FILES)
            self.add_files(fs, self._here() if b is None else b)

    def new_bin(self, up: str | None = None):
        if self.pr and (n := ask(self, "New bin")):
            self._try(self.pr.new_bin, n, self._here() if up is None else up)

    def new_seq(self):
        if self.pr and (n := ask(self, "New sequence", "Hook 1")) and (q := self._try(self.pr.new_seq, n)):
            self.open_seq.emit(q["id"])

    def dup_seq(self, ref: str = ""):
        if self.pr and (q := self._try(self.pr.dup_seq, ref)):
            self.open_seq.emit(q["id"])
            self.toast.emit(f"{q['label']} is a copy to work on. The one before it stays as it was", None)

    def lock_seq(self, ref: str, on: bool):
        self._try(self.pr.lock_seq, ref, on)

    def del_seq(self, q: dict):
        if QMessageBox.question(self, "Delete sequence", f"Take {q['label']} out of the project? Its file stays in 08-edit/sequences.") == QMessageBox.StandardButton.Yes:
            if self._try(self.pr.del_seq, q["id"]):
                self.open_seq.emit(self.pr.active())

    def remove(self):
        """Out of the panel. Nothing is deleted from the disk."""
        ds = self.tree.picked()
        keys = [d["key"] for d in ds if d["t"] == "item"]
        if keys:
            self._try(self.pr.set_items, keys, hidden=True)
            self.toast.emit(f"{len(keys)} taken out of the panel. The files are still there", None)
        for d in ds:
            if d["t"] == "bin" and not d["auto"]:
                self._try(self.pr.del_bin, d["id"])
            elif d["t"] == "seq":
                self.del_seq(d)

    def clips(self) -> list[dict]:
        """What is picked, ready for the timeline."""
        return [clip_of(d) for d in self.tree.picked() if d["t"] in ("item", "shot") and not d.get("missing")]

    def show_file(self, path: str) -> bool:
        """Open the bin this file is in and select it."""
        from PySide6.QtWidgets import QTreeWidgetItemIterator
        want, it = Path(path), QTreeWidgetItemIterator(self.tree)
        while it.value():
            n = it.value()
            d = n.data(0, DATA)
            if d["t"] == "item" and Path(d["path"]) == want:
                up = n.parent()
                while up:
                    up.setExpanded(True)
                    up = up.parent()
                self.tree.setCurrentItem(n)
                self.tree.scrollToItem(n)
                return True
            it += 1
        return False

    def judge(self, keys: list, status: str):
        for k in keys:
            self._try(self.pr.mark, k, status=status)
        self.judged.emit()

    def _menu(self, at):
        if not self.pr:
            return
        it, m = self.tree.itemAt(at), QMenu(self)
        ds = self.tree.picked()
        d = it.data(0, DATA) if it else None
        if d and d["t"] == "seq":
            m.addAction("Open", lambda: self.open_seq.emit(d["id"]))
            m.addAction(f"Copy as V{1 + max(int(q['v']) for q in self.pr.sequences() if q['name'].lower() == d['name'].lower())}", lambda: self.dup_seq(d["id"]))
            m.addAction("Unlock" if d["locked"] else "Approve and lock", lambda: self.lock_seq(d["id"], not d["locked"]))
            m.addAction("Export…", lambda: self.export_seq.emit(d["id"]))
            m.addSeparator()
            m.addAction("Rename", self.rename)
            m.addAction("Delete", lambda: self.del_seq(d)).setEnabled(d["id"] != "main")
        elif d and d["t"] == "bin" and d["id"] != "lib":
            own = "" if d["auto"] else d["id"]
            m.addAction("New bin inside" if own else "New bin", lambda: self.new_bin(own))
            m.addAction("Import here…", lambda: self.import_("" if d["id"] == "seqs" else d["id"]))
            m.addSeparator()
            m.addAction("Rename", self.rename)
            m.addAction("Delete bin", self.remove).setEnabled(not d["auto"])
        elif d and d["t"] in ("item", "shot"):
            clips = [clip_of(x) for x in ds if x["t"] in ("item", "shot") and not x.get("missing")]
            m.addAction("Insert at the playhead", lambda: self.use.emit(clips, True)).setEnabled(bool(clips))
            m.addAction("Put on a free track at the playhead", lambda: self.use.emit(clips, False)).setEnabled(bool(clips))
            if d["t"] == "item":
                keys = [x["key"] for x in ds if x["t"] == "item"]
                m.addSeparator()
                for text, st in (("Approve and lock", "ok"), ("Needs a redo", "redo"), ("Not decided", "")):
                    if st != d["status"]:
                        m.addAction(text, lambda st=st: self.judge(keys, st))
                m.addSeparator()
                m.addAction("Rename", self.rename)
                m.addAction("Bring back" if d["hidden"] else "Take out of the panel", lambda: self._try(self.pr.set_items, keys, hidden=not d["hidden"]))
            m.addAction("Show the file", lambda: subprocess.Popen(f'explorer /select,"{Path(d["path"])}"')).setEnabled(not d.get("missing"))
        else:
            m.addAction("New sequence…", self.new_seq)
            m.addAction("New bin…", lambda: self.new_bin(""))
            m.addAction("Import…", lambda: self.import_(""))
            m.addSeparator()
            a = m.addAction("Show what was taken out", self._show_all)
            a.setCheckable(True)
            a.setChecked(self.all)
        m.exec(self.tree.viewport().mapToGlobal(at))

    def _show_all(self):
        self.all = not self.all
        self.refresh(True)


def footage(q: str) -> list[dict]:
    """Shots of the indexed library that fit these words."""
    lib = str(ROOT / "library" / "footage")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    try:
        import footage_db as FDB
        rows = FDB.search_shots(q, limit=60)
    except Exception:
        return []  # no index on this computer
    return [{"path": r["path"], "in": float(r["start"]), "dur": round(float(r["dur"]), 3), "label": Path(r["path"]).stem,
             "tip": f"{Path(r['path']).name}\n{float(r['start']):.1f} s to {float(r['start']) + float(r['dur']):.1f} s"} for r in rows if Path(r["path"]).is_file()]


def _hook_no(q: dict) -> int:
    m = re.fullmatch(r"hook (\d+)", q["name"].strip(), re.I)
    return int(m[1]) if m else 0


class SeqTabs(QWidget):
    """The open sequences, as tabs above the timeline."""
    pick = Signal(str)

    def __init__(self, bins: Bins):
        super().__init__(objectName="bar")
        self.bins, self.open, self.seqs = bins, [], []
        self.bar = QTabBar()
        self.bar.setProperty("seq", True)
        self.bar.setDrawBase(False)
        self.bar.setExpanding(False)
        self.bar.setMovable(True)
        self.bar.setTabsClosable(False)
        self.bar.setUsesScrollButtons(True)
        self.bar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.bar.setAccessibleName("Open sequences")
        self.bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.bar.customContextMenuRequested.connect(self._menu)
        self.bar.tabBarClicked.connect(lambda i: i >= 0 and self.pick.emit(self.bar.tabData(i)))
        self.bar.tabMoved.connect(lambda *_: setattr(self, "open", [self.bar.tabData(i) for i in range(self.bar.count())]))
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 4, 8, 0)
        h.setSpacing(4)
        h.addWidget(self.bar)
        h.addWidget(button(ic="plus", tip="New sequence (Ctrl+N)", click=bins.new_seq))
        h.addStretch(1)
        self.locked = button("Locked", "lock", "This version is approved. Make the next one to keep working", click=lambda: bins.dup_seq())
        self.locked.hide()
        h.addWidget(self.locked)

    def reset(self):
        self.open, self.seqs = [], []
        self.locked.hide()

    def fill(self, seqs: list, on: str):
        self.seqs = seqs
        by = {q["id"]: q for q in seqs}
        if not self.open:  # just opened the ad: every hook's newest version gets a tab
            self.open = list({q["name"].lower(): q["id"] for q in sorted(seqs, key=lambda q: (_hook_no(q), q["v"])) if _hook_no(q)}.values())
        self.open = [i for i in self.open if i in by]
        if on in by and on not in self.open:
            self.open.append(on)
        b = self.bar
        b.blockSignals(True)
        while b.count() > len(self.open):
            b.removeTab(b.count() - 1)
        for k, i in enumerate(self.open):
            if k >= b.count():
                b.addTab("")
            b.setTabText(k, by[i]["label"].replace("&", "&&"))
            b.setTabData(k, i)
            b.setTabToolTip(k, "Approved and locked" if by[i]["locked"] else "")
        if on in self.open:
            b.setCurrentIndex(self.open.index(on))
        b.blockSignals(False)
        q = by.get(on)
        self.locked.setVisible(bool(q and q["locked"]))
        if q and q["locked"]:
            self.locked.setText(f" Locked. Make V{1 + max(x['v'] for x in seqs if x['name'].lower() == q['name'].lower())}")

    def _menu(self, at):
        i = self.bar.tabAt(at)
        q = next((q for q in self.seqs if i >= 0 and q["id"] == self.bar.tabData(i)), None)
        if not q:
            return
        m = QMenu(self)
        m.addAction("Copy as the next version", lambda: self.bins.dup_seq(q["id"]))
        m.addAction("Unlock" if q["locked"] else "Approve and lock", lambda: self.bins.lock_seq(q["id"], not q["locked"]))
        m.addAction("Export…", lambda: self.bins.export_seq.emit(q["id"]))
        a = m.addAction("Close tab", lambda: self._close(q["id"]))
        a.setEnabled(len(self.open) > 1)
        m.exec(self.bar.mapToGlobal(at))

    def _close(self, sid: str):
        was = self.bar.tabData(self.bar.currentIndex())
        self.open.remove(sid)
        self.fill(self.seqs, was if was != sid else self.open[-1])
        if was == sid:
            self.pick.emit(self.open[-1])
