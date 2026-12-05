"""The wheel scrolls the Setup panel instead of editing the field under it (VM-171)."""
from __future__ import annotations

import pytest

pytest.importorskip('PySide6')
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from voxelmill.gui.wheelguard import guard_wheel  # noqa: E402


def _wheel(widget, steps=-1):
    centre = QtCore.QPointF(widget.width() / 2, widget.height() / 2)
    event = QtGui.QWheelEvent(centre, widget.mapToGlobal(centre), QtCore.QPoint(0, 0),
                              QtCore.QPoint(0, 120 * steps), QtCore.Qt.NoButton,
                              QtCore.Qt.NoModifier, QtCore.Qt.NoScrollPhase, False)
    QtWidgets.QApplication.sendEvent(widget, event)


@pytest.fixture
def panel(application):
    page = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(page)
    spins = []
    for _ in range(40):
        spin = QtWidgets.QDoubleSpinBox()
        spin.setRange(0, 100)
        spin.setValue(50)
        layout.addWidget(spin)
        spins.append(spin)
    combo = QtWidgets.QComboBox()
    combo.addItems(['a', 'b', 'c'])
    layout.addWidget(combo)
    scroll = QtWidgets.QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setWidget(page)
    scroll.resize(200, 150)
    guard_wheel(scroll)
    scroll.show()
    application.processEvents()
    yield scroll, spins, combo
    scroll.close()


def test_the_wheel_over_an_unfocused_field_scrolls_the_panel(panel, application):
    scroll, spins, combo = panel
    bar = scroll.verticalScrollBar()
    assert bar.maximum() > 0
    # The first field may hold focus from the window being shown; use another.
    target = spins[3]
    assert not target.hasFocus()
    before = bar.value()
    _wheel(target)
    application.processEvents()
    assert target.value() == 50
    assert not target.hasFocus()
    assert bar.value() > before
    _wheel(combo)
    assert combo.currentIndex() == 0
    assert target.focusPolicy() == QtCore.Qt.StrongFocus


def test_a_field_the_person_clicked_into_still_takes_the_wheel(panel, application):
    _scroll, spins, _combo = panel
    spins[1].setFocus()
    application.processEvents()
    if not spins[1].hasFocus():
        pytest.skip('this platform does not give focus to an offscreen window')
    _wheel(spins[1], steps=1)
    assert spins[1].value() != 50


def test_fields_outside_a_guarded_area_keep_the_wheel(application):
    spin = QtWidgets.QSpinBox()
    spin.setRange(0, 10)
    spin.setValue(5)
    spin.show()
    application.processEvents()
    _wheel(spin, steps=1)
    assert spin.value() == 6
    spin.close()


def test_the_panels_own_scroll_bar_keeps_the_wheel_without_recursion(panel, application, capfd):
    scroll, spins, _combo = panel
    bar = scroll.verticalScrollBar()
    before = bar.value()
    _wheel(bar)
    _wheel(spins[5])
    application.processEvents()
    assert bar.value() > before
    assert spins[5].value() == 50
    err = capfd.readouterr().err
    assert 'eventFilter' not in err and 'RecursionError' not in err
