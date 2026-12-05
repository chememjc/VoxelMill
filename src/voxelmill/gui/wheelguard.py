"""Keep the mouse wheel from editing fields while it scrolls a panel.

A spin box, combo box or slider takes wheel events by default, and with
``Qt.WheelFocus`` it even takes focus from the wheel. In a long scrolling
panel that means scrolling past a field changes it: the UI battery of 0.7.1
scrolled the Setup panel and set the part's scale to 0.40x (VM-171).

:func:`guard_wheel` registers a scroll area. Inside it those fields lose
``WheelFocus`` (they keep click and tab focus), and a wheel event over a field
that does not have focus is passed on to the scroll area, which scrolls. A
field the person clicked into still takes the wheel.
"""
from __future__ import annotations

import weakref

from PySide6 import QtCore, QtGui, QtWidgets

_FIELDS = (QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox, QtWidgets.QAbstractSlider)


class _WheelGuard(QtCore.QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._areas: weakref.WeakSet = weakref.WeakSet()
        self._forwarding = False

    def add(self, area):
        self._areas.add(area)
        content = area.widget()
        for field in (content.findChildren(QtWidgets.QWidget) if content is not None else ()):
            self._calm(field)

    def _area_of(self, widget):
        """The guarded scroll area whose *content* holds ``widget``.

        Only the content (``area.widget()``) counts: the area's own scroll bars
        are sliders too, and must keep the wheel (the forwarded event goes to
        them).
        """
        for area in list(self._areas):
            content = area.widget()
            if content is not None and (content is widget or content.isAncestorOf(widget)):
                return area
        return None

    def _inside(self, widget):
        return self._area_of(widget) is not None

    @staticmethod
    def _calm(widget):
        if isinstance(widget, _FIELDS) and widget.focusPolicy() == QtCore.Qt.WheelFocus:
            widget.setFocusPolicy(QtCore.Qt.StrongFocus)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt override
        kind = event.type()
        if kind == QtCore.QEvent.Polish and isinstance(obj, _FIELDS) and self._inside(obj):
            self._calm(obj)
        elif (kind == QtCore.QEvent.Wheel and not self._forwarding and isinstance(obj, _FIELDS)
              and not obj.hasFocus()):
            area = self._area_of(obj)
            if area is not None:
                # The field must not see it. Hand the same wheel to the
                # panel's scroll bar, so the panel scrolls as it would over
                # empty space (Qt 6 does not reliably pass a consumed wheel
                # event on to the parents).
                bar = (area.horizontalScrollBar() if event.angleDelta().y() == 0
                       and event.angleDelta().x() != 0 else area.verticalScrollBar())
                forwarded = QtGui.QWheelEvent(
                    QtCore.QPointF(0, 0), event.globalPosition(), event.pixelDelta(),
                    event.angleDelta(), event.buttons(), event.modifiers(), event.phase(),
                    event.inverted())
                self._forwarding = True
                try:
                    QtWidgets.QApplication.sendEvent(bar, forwarded)
                finally:
                    self._forwarding = False
                event.accept()
                return True
        return False


_guard: list = []


def guard_wheel(area):
    """Make ``area`` (a QScrollArea) scroll, not edit, under the wheel."""
    application = QtWidgets.QApplication.instance()
    if application is None:
        return
    if not _guard:
        guard = _WheelGuard(application)
        application.installEventFilter(guard)
        _guard.append(guard)
    _guard[0].add(area)
