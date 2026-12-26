"""Panels that move like Premiere's: drag a name to dock it at an edge, drop it on another panel to make tabs, pull it out to float."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QEvent, Qt, QTimer
from PySide6.QtWidgets import QApplication, QDockWidget, QHBoxLayout, QMainWindow, QTabBar, QTabWidget, QWidget

from studio_look import button, label


class Name(QWidget):
    """The strip with a panel's name. Dragging it drags the panel (the dock does that itself)."""

    def __init__(self, dock: QDockWidget):
        super().__init__(objectName="dockname")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 3, 4, 3)
        self.text = label(dock.windowTitle(), "dock")
        h.addWidget(self.text, 1)
        self.close = button("✕", tip="Close this panel (get it back from Panels)", kind="mini", click=dock.close)
        h.addWidget(self.close)

    def light(self, on: bool):
        if self.property("on") != on:
            for w in (self, self.text):
                w.setProperty("on", on)
                w.style().unpolish(w)
                w.style().polish(w)


class Panels(QMainWindow):
    VERSION = 1  # raise it when the set of panels changes, so an old saved layout is not forced on them

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("panels")
        O = QMainWindow.DockOption
        self.setDockOptions(O.AllowTabbedDocks | O.AllowNestedDocks | O.GroupedDragging | O.AnimatedDocks)
        self.setTabPosition(Qt.DockWidgetArea.AllDockWidgetAreas, QTabWidget.TabPosition.North)
        self.docks: dict[str, QDockWidget] = {}
        self.names: dict[str, Name] = {}
        self.first, self.big = QByteArray(), None  # the layout it came with; the layout to go back to from one big panel
        self.active = ""
        self.tidy = QTimer(self, singleShot=True, interval=60, timeout=self._tidy)

    def add(self, key: str, title: str, w: QWidget) -> QDockWidget:
        d = QDockWidget(title, self, objectName=key)
        d.setAllowedAreas(Qt.DockWidgetArea.AllDockWidgetAreas)
        d.setWidget(w)
        self.docks[key], self.names[key] = d, Name(d)
        d.setTitleBarWidget(self.names[key])
        for s in (d.dockLocationChanged, d.topLevelChanged, d.visibilityChanged):
            s.connect(lambda *_: self.tidy.start())
        w.installEventFilter(self)
        return d

    def settle(self):
        """The layout as built is the one Reset goes back to."""
        self.first = self.saveState(self.VERSION)
        self.tidy.start()

    def _tidy(self):
        """A panel in a tab group is named by its tab, so its own name strip goes away."""
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:  # still being dragged
            return self.tidy.start()
        for key, d in self.docks.items():
            tabbed = any(o.isVisible() or not o.isHidden() for o in self.tabifiedDockWidgets(d))
            bar = d.titleBarWidget()
            if tabbed and bar is self.names[key]:
                d.setTitleBarWidget(QWidget(d))
                self.names[key].hide()
            elif not tabbed and bar is not self.names[key]:
                d.setTitleBarWidget(self.names[key])
                self.names[key].show()
                bar.deleteLater()
        for t in self.findChildren(QTabBar):
            if t.parent() is self or t.property("seq") is None:
                t.setDrawBase(False)
                t.setExpanding(False)
                t.setElideMode(Qt.TextElideMode.ElideNone)
                t.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def show_panel(self, key: str):
        """Bring it to the front and give it the keys."""
        if self.big is not None:
            self.maximise()
        d = self.docks[key]
        d.show()
        d.raise_()
        self.set_active(key)
        d.widget().setFocus(Qt.FocusReason.ShortcutFocusReason)

    def set_active(self, key: str):
        self.active = key
        for k, n in self.names.items():
            n.light(k == key)

    def under_mouse(self) -> str:
        return next((k for k, d in self.docks.items() if d.isVisible() and d.underMouse()), "")

    def maximise(self):
        """The panel under the mouse fills the page; again puts everything back."""
        if self.big is not None:
            state, self.big = self.big, None
            self._put(state)
            return self.tidy.start()
        key = self.under_mouse() or self.active
        if key:
            self.big = self.saveState(self.VERSION)
            for k, d in self.docks.items():
                d.setVisible(k == key)

    def _put(self, state) -> bool:
        """Qt leaves the tab strips of the old layout on screen: hide them all, it shows the ones the new layout uses."""
        for b in self.findChildren(QTabBar, options=Qt.FindChildOption.FindDirectChildrenOnly):
            b.hide()
        return self.restoreState(state, self.VERSION)

    def reset(self):
        self.big = None
        self._put(self.first)
        for d in self.docks.values():
            d.show()
        self.tidy.start()

    def save(self) -> QByteArray:
        return self.big if self.big is not None else self.saveState(self.VERSION)

    def load(self, state) -> bool:
        ok = bool(state) and self._put(state)
        if ok and all(d.isHidden() for d in self.docks.values()):
            self.reset()
        self.tidy.start()
        return ok

    def fill(self, menu):
        """The Panels menu."""
        for i, (k, d) in enumerate(self.docks.items(), 1):
            a = menu.addAction(d.windowTitle(), lambda k=k, d=d: d.close() if not d.isHidden() else self.show_panel(k))
            a.setCheckable(True)
            a.setChecked(not d.isHidden())
        menu.addSeparator()
        menu.addAction("Put the panels back", self.reset)

    def eventFilter(self, w, ev):
        if ev.type() == QEvent.Type.MouseButtonPress:
            for k, d in self.docks.items():
                if d.widget() is w:
                    self.set_active(k)
        return False
