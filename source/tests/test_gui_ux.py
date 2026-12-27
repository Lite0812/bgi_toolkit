"""Headless PyQt6 regression tests for bgi_toolkit GUI UX fixes."""
from __future__ import annotations

import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[1]
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyleOptionComboBox,
)

from bgi_toolkit.asdis.service import AsdisOptions
from bgi_toolkit.gui.dialog_functions import TextFunctionDialog
from bgi_toolkit.gui.modern import MainWindow


@pytest.fixture(scope="module")
def qt_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
        app.setStyle("Fusion")
    return app


@pytest.fixture
def window(qt_app: QApplication):
    win = MainWindow()
    orig_lang = win.language_combo.currentData()
    win.show()
    qt_app.processEvents()
    try:
        yield win
    finally:
        # Restore original language preference if a test switched it.
        idx = win.language_combo.findData(orig_lang)
        if idx >= 0 and win.language_combo.currentIndex() != idx:
            win.language_combo.setCurrentIndex(idx)
            qt_app.processEvents()
        win.close()
        qt_app.processEvents()


def _send_wheel(app: QApplication, widget, delta_y: int = -120) -> QWheelEvent:
    pos = QPointF(widget.rect().center())
    gpos = QPointF(widget.mapToGlobal(widget.rect().center()))
    event = QWheelEvent(
        pos,
        gpos,
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    app.notify(widget, event)
    app.processEvents()
    return event


def _widget_value(widget):
    if isinstance(widget, QComboBox):
        return widget.currentIndex()
    if isinstance(widget, (QSpinBox, QDoubleSpinBox, QSlider)):
        return widget.value()
    raise TypeError(type(widget))


def _ensure_alternate_value(widget) -> None:
    if isinstance(widget, QComboBox) and widget.count() > 1 and widget.currentIndex() == 0:
        widget.blockSignals(True)
        widget.setCurrentIndex(1)
        widget.blockSignals(False)
    elif isinstance(widget, (QSpinBox, QDoubleSpinBox, QSlider)):
        if widget.value() == widget.minimum() and widget.maximum() > widget.minimum():
            widget.blockSignals(True)
            widget.setValue(widget.minimum() + 1)
            widget.blockSignals(False)


def _enclosing_scroll_area(widget) -> QScrollArea | None:
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, QScrollArea):
            return parent
        parent = parent.parentWidget()
    return None


def _in_tool_footer(widget) -> bool:
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, QFrame) and parent.objectName() == "ToolFooter":
            return True
        parent = parent.parentWidget()
    return False


def _iter_all_views(qt_app: QApplication, win: MainWindow):
    for i, tool in enumerate(win.tool_windows):
        win.tool_tabs.setCurrentIndex(i)
        qt_app.processEvents()
        tabs = getattr(tool, "task_tabs", None) or getattr(tool, "content_tabs", None)
        if not tabs:
            yield i, tool, None, 0, tool
            continue
        for t in range(tabs.count()):
            tabs.setCurrentIndex(t)
            qt_app.processEvents()
            page = tabs.widget(t)
            stacks = [s for s in page.findChildren(QStackedWidget) if s.objectName() != "qt_tabwidget_stackedwidget"]
            if stacks:
                st = stacks[0]
                orig = st.currentIndex()
                for si in range(st.count()):
                    st.setCurrentIndex(si)
                    if hasattr(st, "_form_sizer"):
                        st._form_sizer.adjust()
                    qt_app.processEvents()
                    yield i, tool, tabs, t, page
                st.setCurrentIndex(orig)
                qt_app.processEvents()
            else:
                yield i, tool, tabs, t, page


def test_wheel_never_changes_controls_and_scrolls_parent(qt_app: QApplication, window: MainWindow) -> None:
    checked = 0
    forwarded_checks = 0
    seen_ids: set[int] = set()

    for _, tool, _, _, _ in _iter_all_views(qt_app, window):
        controls = [
            *tool.findChildren((QComboBox, QSpinBox, QDoubleSpinBox, QSlider)),
            window.theme_combo,
            window.language_combo,
        ]
        for ctrl in controls:
            if id(ctrl) in seen_ids or not ctrl.isVisible() or not ctrl.isEnabled():
                continue
            seen_ids.add(id(ctrl))
            _ensure_alternate_value(ctrl)
            before = _widget_value(ctrl)
            targets = [ctrl]
            if isinstance(ctrl, (QSpinBox, QDoubleSpinBox)) or (isinstance(ctrl, QComboBox) and ctrl.isEditable()):
                le = ctrl.lineEdit()
                if le is not None:
                    targets.append(le)

            # Unfocused and focused wheel checks
            scroll = _enclosing_scroll_area(ctrl)
            for focused in (False, True):
                if focused:
                    ctrl.setFocus()
                    qt_app.processEvents()
                else:
                    window.setFocus()
                    qt_app.processEvents()
                for target in targets:
                    if scroll is not None and scroll.verticalScrollBar().maximum() > 0:
                        sb = scroll.verticalScrollBar()
                        sb.setValue(0)
                        qt_app.processEvents()
                        _send_wheel(qt_app, target, -120)
                        assert sb.value() > 0, f"Wheel on {type(ctrl).__name__} failed to scroll parent QScrollArea"
                        forwarded_checks += 1
                    else:
                        _send_wheel(qt_app, target, -120)
                    assert _widget_value(ctrl) == before, (
                        f"Wheel mutated {type(ctrl).__name__} (focused={focused}): {before} -> {_widget_value(ctrl)}"
                    )
            checked += 1

    all_controls = window.findChildren((QComboBox, QSpinBox, QDoubleSpinBox, QSlider))
    assert len(all_controls) >= 75
    for ctrl in all_controls:
        assert ctrl.property("_bgi_wheel_guard_installed"), f"Missing wheel guard on {type(ctrl).__name__}"
        assert ctrl.focusPolicy() != Qt.FocusPolicy.WheelFocus, f"Unexpected WheelFocus on {type(ctrl).__name__}"

    assert checked >= 40, f"Expected to verify at least 40 visible controls, got {checked}"
    assert forwarded_checks >= 1, "Expected at least one wheel-forward check inside a scrollable area"


@pytest.mark.parametrize("lang", ["zh_CN", "en"])
def test_combobox_text_not_clipped(qt_app: QApplication, window: MainWindow, lang: str) -> None:
    idx = window.language_combo.findData(lang)
    assert idx >= 0
    window.language_combo.setCurrentIndex(idx)
    qt_app.processEvents()

    clipped: list[str] = []
    # Check shell combos
    for cb in (window.theme_combo, window.language_combo):
        opt = QStyleOptionComboBox()
        cb.initStyleOption(opt)
        er = cb.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt, QStyle.SubControl.SC_ComboBoxEditField, cb)
        max_txt = max((cb.fontMetrics().horizontalAdvance(cb.itemText(j)) for j in range(cb.count())), default=0)
        if er.width() < max_txt + 4:
            clipped.append(f"SHELL({cb.objectName()}): editW={er.width()} < max_txt+4={max_txt + 4} items={[cb.itemText(j) for j in range(cb.count())]}")

    # Check all tool combos across tabs and sub-pages
    for i, tool, tabs, t, page in _iter_all_views(qt_app, window):
        for cb in page.findChildren(QComboBox):
            if not cb.isVisible():
                continue
            opt = QStyleOptionComboBox()
            cb.initStyleOption(opt)
            er = cb.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt, QStyle.SubControl.SC_ComboBoxEditField, cb)
            max_txt = max((cb.fontMetrics().horizontalAdvance(cb.itemText(j)) for j in range(cb.count())), default=0)
            if er.width() < max_txt + 4:
                items = [cb.itemText(j) for j in range(min(3, cb.count()))]
                tab_label = tabs.tabText(t) if tabs else ""
                clipped.append(
                    f"tool={i}({window.tool_tabs.tabText(i)}) tab={tab_label}: "
                    f"w={cb.width()} editW={er.width()} < max_txt+4={max_txt + 4} items={items}"
                )

    assert not clipped, "Clipped QComboBox items:\n" + "\n".join(clipped)
    window.tool_tabs.setCurrentIndex(1)
    window.bsd_window.content_tabs.setCurrentIndex(0)
    qt_app.processEvents()
    assert 88 <= window.bsd_window.format_combo.width() <= 140


def test_primary_buttons_pinned_outside_scroll_and_visible(qt_app: QApplication, window: MainWindow) -> None:
    window.resize(1140, 820)
    qt_app.processEvents()

    for win_size in ((1140, 820), (960, 680)):
        window.resize(*win_size)
        qt_app.processEvents()
        for i, tool, tabs, t, page in _iter_all_views(qt_app, window):
            primary_buttons = [b for b in page.findChildren(QPushButton, "PrimaryButton") if b.isVisible()]
            for btn in primary_buttons:
                assert _enclosing_scroll_area(btn) is None, (
                    f"tool={i} tab={t} btn={btn.text()!r} is still inside QScrollArea"
                )
                assert _in_tool_footer(btn), (
                    f"tool={i} tab={t} btn={btn.text()!r} is not inside ToolFooter"
                )
                top_left = btn.mapTo(window, QPoint(0, 0))
                bottom_right = btn.mapTo(window, QPoint(btn.width(), btn.height()))
                assert 0 <= top_left.y() and bottom_right.y() <= window.height(), (
                    f"size={win_size} tool={i} tab={t} btn={btn.text()!r} vertically clipped: {top_left.y()}..{bottom_right.y()} vs {window.height()}"
                )
                assert 0 <= top_left.x() and bottom_right.x() <= window.width(), (
                    f"size={win_size} tool={i} tab={t} btn={btn.text()!r} horizontally clipped: {top_left.x()}..{bottom_right.x()} vs {window.width()}"
                )

    # Default window size: main task pages fit without vertical scrolling.
    window.resize(1140, 820)
    qt_app.processEvents()
    main_tabs = [
        (0, 0),  # BCS extract
        (0, 1),  # BCS build
        (1, 0),  # BSD decompile
        (2, 0),  # BPD decompile
        (2, 1),  # BPD mapping
        (3, 0),  # GDB decode
        (4, 0),  # Anmdef export
        (5, 0),  # Image export
        (6, 0),  # Archive unpack
        (8, 0),  # BP extract
        (8, 1),  # BP build
        (9, 0),  # DB export
        (10, 0), # Audio convert
        (11, 0), # SDC decompress
        (12, 0), # DSC decompress
        (13, 0), # BSI export
    ]
    overflows: list[str] = []
    for tool_idx, tab_idx in main_tabs:
        window.tool_tabs.setCurrentIndex(tool_idx)
        tool = window.tool_windows[tool_idx]
        tabs = getattr(tool, "task_tabs", None) or getattr(tool, "content_tabs", None)
        tabs.setCurrentIndex(tab_idx)
        qt_app.processEvents()
        page = tabs.widget(tab_idx)
        scrolls = [page] if isinstance(page, QScrollArea) else page.findChildren(QScrollArea)
        if scrolls:
            sb = scrolls[0].verticalScrollBar()
            if sb.maximum() > 0:
                overflows.append(
                    f"tool={tool_idx}({window.tool_tabs.tabText(tool_idx)}) tab={tabs.tabText(tab_idx)} overflow={sb.maximum()}px"
                )
    assert not overflows, "Main task pages require scrolling at 1140x820:\n" + "\n".join(overflows)


def test_text_function_dialog_combos_guarded_against_wheel(qt_app: QApplication) -> None:
    fake_scan = {
        "groups": [
            {
                "function": "f_123",
                "calls": 3,
                "versions": ["v1"],
                "standard": True,
                "arguments": [
                    {
                        "position": 0,
                        "auto_role": "message",
                        "samples": ["sample line"],
                        "uncertain": False,
                    }
                ],
            }
        ],
        "scanned": 1,
        "errors": [],
        "all_functions_scanned": True,
        "selection_sources_scanned": True,
    }
    dialog = TextFunctionDialog(".", AsdisOptions(), "", scan_result=fake_scan)
    dialog.show()
    qt_app.processEvents()
    try:
        combos = dialog.tree.findChildren(QComboBox)
        assert len(combos) == 1
        combo = combos[0]
        combo.setCurrentIndex(1)
        before = combo.currentIndex()
        _send_wheel(qt_app, combo, -120)
        assert combo.currentIndex() == before
        combo.setFocus()
        qt_app.processEvents()
        _send_wheel(qt_app, combo, 120)
        assert combo.currentIndex() == before
    finally:
        dialog.close()
        qt_app.processEvents()
