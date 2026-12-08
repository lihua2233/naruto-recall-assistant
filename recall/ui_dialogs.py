"""Option A Fluent Dark dialogs for settings, auth selection, login start, and sponsor QR."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)

from .auth import AUTH_OPTIONS
from .device import EMULATORS
from .display import (
    available_client_size,
    compute_dialog_geometry,
    desktop_metrics,
    resolve_work_area,
)
from .engine import SPEED_MODES
from .ui_theme import (
    STYLESHEET,
    FluentComboBox,
    SegmentedSwitch,
    apply_dark_titlebar,
    set_compact,
    show_error,
)

SPEED_SWITCH_ITEMS = (('fast', '极速'), ('steady', '稳健'))
SPEED_MODE_HINT = '极速：智能检测画面变化，单次约 0.4–0.7 秒；稳健：保留完整固定等待，适合低配或卡顿环境'
SPEED_MODE_TOOLTIPS = {
    'fast': '极速：智能检测画面变化，单次约 0.4–0.7 秒',
    'steady': '稳健：保留完整固定等待，适合低配或卡顿环境',
}


def normalize_speed_mode(value):
    """Return a valid speed_mode key ('fast' or 'steady'), defaulting to 'fast'."""
    return value if isinstance(value, str) and value in SPEED_MODES else 'fast'


def _reset_grid(grid, *, max_cols, max_rows=0):
    """Clear all items from a QGridLayout and reset stretch/min constraints."""
    while grid.count():
        grid.takeAt(0)
    for col in range(max_cols):
        grid.setColumnStretch(col, 0)
        grid.setColumnMinimumWidth(col, 0)
    for row in range(max_rows):
        grid.setRowStretch(row, 0)
        grid.setRowMinimumHeight(row, 0)


class _DarkDialog(QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setStyleSheet(STYLESHEET)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        apply_dark_titlebar(self)

    def _work_area(self):
        return resolve_work_area(self.parentWidget(), metrics_fn=desktop_metrics)

    def _available_size(self):
        return available_client_size(
            self._work_area(),
            margin_x=28,
            margin_y=44,
            floor_w=180,
            floor_h=140,
        )

    def _make_scroll_area(self):
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.viewport().setObjectName('TransparentHost')
        scroll.viewport().setAutoFillBackground(False)
        scroll.setMinimumSize(0, 0)
        scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        return scroll

    def _make_action_grid(self):
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        return grid

    def _reflow_action_grid(
        self,
        grid,
        cancel_btn,
        confirm_btn,
        width,
        outer_layout,
        prev_stacked,
        *,
        min_breakpoint=270,
        force=False,
    ):
        margins = outer_layout.contentsMargins()
        # Keep generous headroom above the combined horizontal sizeHint so Qt's
        # layout minimumWidth drops to single-button width well before drag limits hit.
        needed_w = (
            cancel_btn.sizeHint().width()
            + confirm_btn.sizeHint().width()
            + grid.horizontalSpacing()
            + margins.left()
            + margins.right()
            + 38
        )
        stacked = width < max(min_breakpoint, needed_w)
        if not force and stacked == prev_stacked:
            return prev_stacked

        _reset_grid(grid, max_cols=3, max_rows=2)
        if stacked:
            cancel_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            confirm_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            grid.setColumnStretch(0, 1)
            grid.addWidget(confirm_btn, 0, 0, 1, 3)
            grid.addWidget(cancel_btn, 1, 0, 1, 3)
        else:
            cancel_btn.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            confirm_btn.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            grid.setColumnStretch(1, 1)
            grid.addWidget(cancel_btn, 0, 0)
            grid.addItem(
                QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum),
                0,
                1,
            )
            grid.addWidget(confirm_btn, 0, 2)
        grid.invalidate()
        grid.activate()
        outer_layout.invalidate()
        outer_layout.activate()
        return stacked

    def _measure_scroll_dialog_height(self, target_w, container, outer_layout, actions_layout):
        self.ensurePolished()
        container.ensurePolished()
        margins = outer_layout.contentsMargins()
        inner_w = max(140, target_w - margins.left() - margins.right())
        c_layout = container.layout()
        c_layout.activate()
        if c_layout.hasHeightForWidth():
            content_h = c_layout.heightForWidth(inner_w)
        else:
            content_h = c_layout.sizeHint().height()
        container.resize(inner_w, max(1, content_h))
        c_layout.activate()
        if c_layout.hasHeightForWidth():
            content_h = max(content_h, c_layout.heightForWidth(inner_w))
        else:
            content_h = max(content_h, c_layout.sizeHint().height())
        content_h = max(content_h, c_layout.minimumSize().height())
        actions_layout.activate()
        actions_h = max(36, actions_layout.sizeHint().height())
        return (
            margins.top()
            + margins.bottom()
            + outer_layout.spacing()
            + content_h
            + actions_h
            + 8
        )

    def _fit_to_screen(self, ideal_w, ideal_h, min_w, min_h):
        geo = compute_dialog_geometry(
            self.parentWidget(),
            ideal_width=ideal_w,
            ideal_height=ideal_h,
            min_width=min_w,
            min_height=min_h,
            metrics_fn=desktop_metrics,
        )
        self.setMinimumSize(geo.min_width, geo.min_height)
        self.resize(geo.width, geo.height)
        self.move(geo.x, geo.y)
        return geo.width, geo.height

    def showEvent(self, event):
        super().showEvent(event)
        apply_dark_titlebar(self)


class SettingsDialog(_DarkDialog):
    """Connection directory, inactivity timeout, and speed mode dialog (cancel never mutates live settings)."""

    _COMPACT_BREAKPOINT = 450
    _ULTRA_NARROW_BREAKPOINT = 320

    def __init__(self, parent, emulator_key, current_path, current_timeout, current_speed_mode='fast'):
        super().__init__(parent, '连接设置')
        self.emulator_key = emulator_key
        self.result_path = current_path
        self.result_timeout = current_timeout
        speed_mode = normalize_speed_mode(current_speed_mode)
        self.result_speed_mode = speed_mode
        self._layout_tier = None
        self._stacked_actions = None
        self.setModal(True)

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(16, 16, 16, 16)
        self._root.setSpacing(12)

        self._scroll = self._make_scroll_area()
        container = QWidget(self._scroll)
        container.setObjectName('TransparentHost')
        body = QVBoxLayout(container)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self._card = QFrame(container)
        self._card.setObjectName('Card')
        self._form = QVBoxLayout(self._card)
        self._form.setContentsMargins(18, 16, 18, 16)
        self._form.setSpacing(12)

        self._dir_label = QLabel(f'{EMULATORS[emulator_key]}安装目录（留空时自动寻找）', self._card)
        self._dir_label.setObjectName('FieldLabel')
        self._dir_label.setWordWrap(True)
        self._dir_label.setMinimumWidth(0)
        self._form.addWidget(self._dir_label)

        self._dir_grid = QGridLayout()
        self._dir_grid.setContentsMargins(0, 0, 0, 0)
        self._dir_grid.setHorizontalSpacing(10)
        self._dir_grid.setVerticalSpacing(8)
        self.path_edit = QLineEdit(current_path, self._card)
        self.path_edit.setPlaceholderText('留空则自动探测本机模拟器安装路径')
        self.path_edit.setMinimumWidth(0)
        self.path_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._browse_button = QPushButton('选择目录', self._card)
        self._browse_button.setObjectName('GhostButton')
        self._browse_button.setMinimumWidth(0)
        self._browse_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._browse_button.clicked.connect(self._browse)
        self._form.addLayout(self._dir_grid)

        divider = QFrame(self._card)
        divider.setObjectName('CardDivider')
        self._form.addWidget(divider)

        self._timeout_grid = QGridLayout()
        self._timeout_grid.setContentsMargins(0, 0, 0, 0)
        self._timeout_grid.setHorizontalSpacing(12)
        self._timeout_grid.setVerticalSpacing(8)
        self._timeout_label = QLabel('页面无进展时暂停（秒）', self._card)
        self._timeout_label.setObjectName('FieldLabel')
        self._timeout_label.setWordWrap(True)
        self._timeout_label.setMinimumWidth(0)
        self.timeout_edit = QLineEdit(str(current_timeout), self._card)
        self.timeout_edit.setMinimumWidth(72)
        self.timeout_edit.setMaximumWidth(108)
        self.timeout_edit.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._timeout_hint = QLabel('范围 30～600 秒', self._card)
        self._timeout_hint.setObjectName('MutedLabel')
        self._timeout_hint.setWordWrap(True)
        self._timeout_hint.setMinimumWidth(0)
        self._form.addLayout(self._timeout_grid)

        divider_speed = QFrame(self._card)
        divider_speed.setObjectName('CardDivider')
        self._form.addWidget(divider_speed)

        self._speed_grid = QGridLayout()
        self._speed_grid.setContentsMargins(0, 0, 0, 0)
        self._speed_grid.setHorizontalSpacing(12)
        self._speed_grid.setVerticalSpacing(6)
        self._speed_label = QLabel('运行速度', self._card)
        self._speed_label.setObjectName('FieldLabel')
        self._speed_label.setWordWrap(True)
        self._speed_label.setMinimumWidth(0)
        self._speed_label.setToolTip(SPEED_MODE_HINT)
        self.speed_switch = SegmentedSwitch(
            list(SPEED_SWITCH_ITEMS),
            variant='account',
            parent=self._card,
        )
        self.speed_switch.set_value(speed_mode, emit=False)
        self.speed_switch.setToolTip(SPEED_MODE_HINT)
        for key, tip in SPEED_MODE_TOOLTIPS.items():
            self.speed_switch.button(key).setToolTip(tip)
        self._speed_hint = QLabel(
            f"{SPEED_MODE_TOOLTIPS['fast']}\n{SPEED_MODE_TOOLTIPS['steady']}",
            self._card,
        )
        self._speed_hint.setObjectName('MutedLabel')
        self._speed_hint.setWordWrap(True)
        self._speed_hint.setMinimumWidth(0)
        self._form.addLayout(self._speed_grid)

        body.addWidget(self._card)
        body.addStretch(1)
        self._scroll.setWidget(container)
        self._root.addWidget(self._scroll, 1)

        self._actions_grid = self._make_action_grid()
        self.cancel_button = QPushButton('取消', self)
        self.cancel_button.setObjectName('GhostButton')
        self.cancel_button.setMinimumWidth(0)
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self.reject)
        self.save_button = QPushButton('保存设置', self)
        self.save_button.setObjectName('PrimaryButton')
        self.save_button.setMinimumWidth(0)
        self.save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_button.clicked.connect(self._save)
        self._root.addLayout(self._actions_grid)

        self._compact_targets = (
            self._card,
            self._dir_label,
            self.path_edit,
            self._browse_button,
            self._timeout_label,
            self.timeout_edit,
            self._speed_label,
            self.speed_switch,
            self.cancel_button,
            self.save_button,
        )

        avail_w, _ = self._available_size()
        initial_w = min(540, avail_w)
        self._reflow(initial_w)
        ideal_h = max(
            320,
            self._measure_scroll_dialog_height(initial_w, container, self._root, self._actions_grid),
        )
        target_w, _ = self._fit_to_screen(540, ideal_h, 240, 180)
        self._reflow(target_w)

    def _reflow(self, width):
        if width < self._ULTRA_NARROW_BREAKPOINT:
            tier = 'ultra'
        elif width < self._COMPACT_BREAKPOINT:
            tier = 'compact'
        else:
            tier = 'standard'

        compact = tier != 'standard'
        tier_changed = tier != self._layout_tier
        if tier_changed:
            self._layout_tier = tier
            for widget in self._compact_targets:
                set_compact(widget, compact)

            if tier == 'ultra':
                self._root.setContentsMargins(10, 10, 10, 10)
                self._root.setSpacing(8)
                self._form.setContentsMargins(12, 12, 12, 12)
                self._form.setSpacing(10)
                self._timeout_grid.setHorizontalSpacing(8)
                self._timeout_grid.setVerticalSpacing(6)
                self._speed_grid.setHorizontalSpacing(8)
                self._speed_grid.setVerticalSpacing(6)
            elif tier == 'compact':
                self._root.setContentsMargins(12, 12, 12, 12)
                self._root.setSpacing(10)
                self._form.setContentsMargins(14, 12, 14, 12)
                self._form.setSpacing(10)
                self._timeout_grid.setHorizontalSpacing(10)
                self._timeout_grid.setVerticalSpacing(8)
                self._speed_grid.setHorizontalSpacing(10)
                self._speed_grid.setVerticalSpacing(6)
            else:
                self._root.setContentsMargins(16, 16, 16, 16)
                self._root.setSpacing(12)
                self._form.setContentsMargins(18, 16, 18, 16)
                self._form.setSpacing(12)
                self._timeout_grid.setHorizontalSpacing(12)
                self._timeout_grid.setVerticalSpacing(8)
                self._speed_grid.setHorizontalSpacing(12)
                self._speed_grid.setVerticalSpacing(6)

            _reset_grid(self._dir_grid, max_cols=2, max_rows=2)
            self._dir_grid.setColumnStretch(0, 1)
            if tier == 'ultra':
                self._browse_button.setSizePolicy(
                    QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
                )
                self._dir_grid.addWidget(self.path_edit, 0, 0)
                self._dir_grid.addWidget(self._browse_button, 1, 0)
            elif tier == 'compact':
                self._browse_button.setSizePolicy(
                    QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
                )
                self._dir_grid.addWidget(self.path_edit, 0, 0)
                self._dir_grid.addWidget(self._browse_button, 1, 0, Qt.AlignmentFlag.AlignRight)
            else:
                self._browse_button.setSizePolicy(
                    QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
                )
                self._dir_grid.addWidget(self.path_edit, 0, 0)
                self._dir_grid.addWidget(self._browse_button, 0, 1)

            _reset_grid(self._timeout_grid, max_cols=3, max_rows=3)
            self._timeout_label.setWordWrap(tier != 'standard')
            self._timeout_hint.setWordWrap(tier != 'standard')
            if tier == 'ultra':
                self._timeout_grid.setColumnStretch(0, 1)
                self._timeout_grid.addWidget(self._timeout_label, 0, 0)
                self._timeout_grid.addWidget(
                    self.timeout_edit, 1, 0, Qt.AlignmentFlag.AlignLeft
                )
                self._timeout_grid.addWidget(self._timeout_hint, 2, 0)
            elif tier == 'compact':
                self._timeout_grid.setColumnStretch(1, 1)
                self._timeout_grid.addWidget(self._timeout_label, 0, 0, 1, 3)
                self._timeout_grid.addWidget(self.timeout_edit, 1, 0)
                self._timeout_grid.addWidget(
                    self._timeout_hint,
                    1,
                    1,
                    1,
                    2,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                )
            else:
                self._timeout_grid.setColumnStretch(2, 1)
                self._timeout_grid.addWidget(
                    self._timeout_label,
                    0,
                    0,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                )
                self._timeout_grid.addWidget(self.timeout_edit, 0, 1)
                self._timeout_grid.addWidget(
                    self._timeout_hint,
                    0,
                    2,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                )

            _reset_grid(self._speed_grid, max_cols=3, max_rows=3)
            self._speed_label.setWordWrap(tier == 'ultra')
            self._speed_hint.setWordWrap(True)
            if tier == 'ultra':
                self._speed_grid.setColumnStretch(0, 1)
                self._speed_grid.addWidget(self._speed_label, 0, 0)
                self._speed_grid.addWidget(
                    self.speed_switch, 1, 0, Qt.AlignmentFlag.AlignLeft
                )
                self._speed_grid.addWidget(self._speed_hint, 2, 0)
            else:
                self._speed_grid.setColumnStretch(2, 1)
                self._speed_grid.addWidget(
                    self._speed_label,
                    0,
                    0,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                )
                self._speed_grid.addWidget(
                    self.speed_switch,
                    0,
                    1,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                )
                self._speed_grid.addWidget(self._speed_hint, 1, 0, 1, 3)

            self._dir_grid.invalidate()
            self._dir_grid.activate()
            self._timeout_grid.invalidate()
            self._timeout_grid.activate()
            self._speed_grid.invalidate()
            self._speed_grid.activate()
            self._form.invalidate()
            self._form.activate()

        self._stacked_actions = self._reflow_action_grid(
            self._actions_grid,
            self.cancel_button,
            self.save_button,
            width,
            self._root,
            self._stacked_actions,
            min_breakpoint=250,
            force=tier_changed,
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow(event.size().width())

    def showEvent(self, event):
        super().showEvent(event)
        self._reflow(self.width())

    def _browse(self):
        chosen = QFileDialog.getExistingDirectory(
            self,
            f'选择{EMULATORS[self.emulator_key]}安装目录',
            self.path_edit.text() or '',
        )
        if chosen:
            self.path_edit.setText(chosen)

    def _save(self):
        try:
            value = int(self.timeout_edit.text().strip())
            if not 30 <= value <= 600:
                raise ValueError()
        except ValueError:
            show_error(self, '设置无效', '等待时限应为 30～600 秒的整数。')
            return
        self.result_path = self.path_edit.text().strip()
        self.result_timeout = str(value)
        self.result_speed_mode = normalize_speed_mode(self.speed_switch.value())
        self.accept()


class AuthDialog(_DarkDialog):
    """Non-modal entrance selector requiring an explicit user choice."""

    _WIDE_GRID_BREAKPOINT = 660
    _TWO_COL_BREAKPOINT = 360

    def __init__(self, parent, on_confirm, on_cancel):
        super().__init__(parent, '选择登录区服')
        self._on_confirm = on_confirm
        self._on_cancel = on_cancel
        self._handled = False
        self._selected_key = ''
        self._grid_cols = None
        self._compact = None
        self._stacked_actions = None
        self.setModal(False)

        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(16, 16, 16, 16)
        self._outer.setSpacing(12)

        self._scroll = self._make_scroll_area()
        container = QWidget(self._scroll)
        container.setObjectName('TransparentHost')
        self._body = QVBoxLayout(container)
        self._body.setContentsMargins(2, 2, 2, 2)
        self._body.setSpacing(12)

        self._heading = QLabel('请选择登录入口', container)
        self._heading.setObjectName('BrandTitle')
        self._heading.setWordWrap(True)
        self._heading.setMinimumWidth(0)
        self._body.addWidget(self._heading)

        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(10)
        self.option_group = QButtonGroup(self)
        self.option_group.setExclusive(True)
        self.option_buttons = []
        for key, (label, _, _) in AUTH_OPTIONS.items():
            btn = QPushButton(label, container)
            btn.setObjectName('AuthChoiceCard')
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty('auth_key', key)
            btn.setMinimumWidth(0)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.option_group.addButton(btn)
            btn.clicked.connect(lambda _checked=False, k=key: self._select(k))
            self.option_buttons.append(btn)
        self._body.addLayout(self._grid)

        self._note = QLabel(
            '确认后将勾选游戏左下角的协议方框并点击所选入口；本次任务后续再次出现此页将自动沿用所选入口。\n'
            '恢复任务请选择原来的平台与同一账号；需要其他账号授权时请手动完成。',
            container,
        )
        self._note.setObjectName('MutedLabel')
        self._note.setWordWrap(True)
        self._note.setMinimumWidth(0)
        self._body.addWidget(self._note)
        self._body.addStretch(1)

        self._scroll.setWidget(container)
        self._outer.addWidget(self._scroll, 1)

        self._actions_grid = self._make_action_grid()
        self.cancel_button = QPushButton('取消', self)
        self.cancel_button.setObjectName('GhostButton')
        self.cancel_button.setMinimumWidth(0)
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self._cancel)
        self.confirm_button = QPushButton('同意协议并登录', self)
        self.confirm_button.setObjectName('PrimaryButton')
        self.confirm_button.setMinimumWidth(0)
        self.confirm_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.confirm_button.setEnabled(False)
        self.confirm_button.clicked.connect(self._confirm)
        self._outer.addLayout(self._actions_grid)

        self._compact_targets = (
            self._heading,
            *self.option_buttons,
            self.cancel_button,
            self.confirm_button,
        )

        avail_w, _ = self._available_size()
        initial_w = min(480, avail_w)
        self._reflow(initial_w)
        ideal_h = max(
            316,
            self._measure_scroll_dialog_height(initial_w, container, self._outer, self._actions_grid),
        )
        target_w, _ = self._fit_to_screen(480, ideal_h, 240, 180)
        self._reflow(target_w)

    def _reflow(self, width):
        compact = width < self._TWO_COL_BREAKPOINT
        compact_changed = compact != self._compact
        if compact_changed:
            self._compact = compact
            for widget in self._compact_targets:
                set_compact(widget, compact)
            if compact:
                self._outer.setContentsMargins(12, 12, 12, 12)
                self._outer.setSpacing(10)
                self._body.setSpacing(10)
                self._grid.setSpacing(8)
            else:
                self._outer.setContentsMargins(16, 16, 16, 16)
                self._outer.setSpacing(12)
                self._body.setSpacing(12)
                self._grid.setSpacing(10)

        if width >= self._WIDE_GRID_BREAKPOINT:
            cols = 4
        elif width >= self._TWO_COL_BREAKPOINT:
            cols = 2
        else:
            cols = 1

        if cols != self._grid_cols:
            self._grid_cols = cols
            _reset_grid(self._grid, max_cols=4, max_rows=4)
            for col in range(cols):
                self._grid.setColumnStretch(col, 1)
            for idx, btn in enumerate(self.option_buttons):
                self._grid.addWidget(btn, idx // cols, idx % cols)
            self._grid.invalidate()
            self._grid.activate()
            self._body.invalidate()
            self._body.activate()

        self._stacked_actions = self._reflow_action_grid(
            self._actions_grid,
            self.cancel_button,
            self.confirm_button,
            width,
            self._outer,
            self._stacked_actions,
            min_breakpoint=275,
            force=compact_changed,
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow(event.size().width())

    def showEvent(self, event):
        super().showEvent(event)
        self._reflow(self.width())

    def _select(self, key):
        self._selected_key = key
        self.confirm_button.setEnabled(key in AUTH_OPTIONS)

    def _confirm(self):
        if self._selected_key in AUTH_OPTIONS:
            if self._on_confirm(self._selected_key):
                self._handled = True
                self.close()

    def _cancel(self):
        if not self._handled:
            self._handled = True
            self._on_cancel()
        self.close()

    def dismiss_silently(self):
        self._handled = True
        self.close()

    def closeEvent(self, event):
        if not self._handled:
            self._handled = True
            self._on_cancel()
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
            return
        super().keyPressEvent(event)


class LoginStartDialog(_DarkDialog):
    """Non-modal starting server picker shown after full owned-role scan."""

    _COMPACT_BREAKPOINT = 380

    def __init__(self, parent, servers, on_confirm, on_cancel):
        super().__init__(parent, '扫描完成 · 选择起始区服')
        self._servers = tuple(servers)
        self._on_confirm = on_confirm
        self._on_cancel = on_cancel
        self._handled = False
        self._compact = None
        self._stacked_actions = None
        self.setModal(False)

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(16, 16, 16, 16)
        self._root.setSpacing(12)

        self._scroll = self._make_scroll_area()
        container = QWidget(self._scroll)
        container.setObjectName('TransparentHost')
        scroll_body = QVBoxLayout(container)
        scroll_body.setContentsMargins(0, 0, 0, 0)
        scroll_body.setSpacing(0)

        self._card = QFrame(container)
        self._card.setObjectName('Card')
        self._card_body = QVBoxLayout(self._card)
        self._card_body.setContentsMargins(18, 16, 18, 16)
        self._card_body.setSpacing(12)

        self._intro = QLabel(f'共扫描到 {len(self._servers)} 个区服，请选择从哪里开始。', self._card)
        self._intro.setObjectName('CardTitle')
        self._intro.setWordWrap(True)
        self._intro.setMinimumWidth(0)
        self._card_body.addWidget(self._intro)

        self.choice_combo = FluentComboBox(self._card)
        self.choice_combo.setMinimumWidth(0)
        self.choice_combo.setSizeAdjustPolicy(
            FluentComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.choice_combo.setMinimumContentsLength(4)
        self.choice_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.choice_combo.addItems([f'第 {i + 1} 个 · {n} 区' for i, n in enumerate(self._servers)])
        self.choice_combo.currentIndexChanged.connect(self._update_summary)
        self._card_body.addWidget(self.choice_combo)

        self.summary_label = QLabel('', self._card)
        self.summary_label.setObjectName('MutedLabel')
        self.summary_label.setWordWrap(True)
        self.summary_label.setMinimumWidth(0)
        self._card_body.addWidget(self.summary_label)
        self._update_summary(0)

        scroll_body.addWidget(self._card)
        scroll_body.addStretch(1)
        self._scroll.setWidget(container)
        self._root.addWidget(self._scroll, 1)

        self._actions_grid = self._make_action_grid()
        self.cancel_button = QPushButton('取消任务', self)
        self.cancel_button.setObjectName('GhostButton')
        self.cancel_button.setMinimumWidth(0)
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self._cancel)
        self.confirm_button = QPushButton('从所选区服开始', self)
        self.confirm_button.setObjectName('PrimaryButton')
        self.confirm_button.setMinimumWidth(0)
        self.confirm_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.confirm_button.clicked.connect(self._confirm)
        self._root.addLayout(self._actions_grid)

        self._compact_targets = (
            self._card,
            self._intro,
            self.choice_combo,
            self.cancel_button,
            self.confirm_button,
        )

        avail_w, _ = self._available_size()
        initial_w = min(480, avail_w)
        self._reflow(initial_w)
        ideal_h = max(
            260,
            self._measure_scroll_dialog_height(initial_w, container, self._root, self._actions_grid),
        )
        target_w, _ = self._fit_to_screen(480, ideal_h, 240, 180)
        self._reflow(target_w)
        self.choice_combo.setFocus()

    def _reflow(self, width):
        compact = width < self._COMPACT_BREAKPOINT
        compact_changed = compact != self._compact
        if compact_changed:
            self._compact = compact
            for widget in self._compact_targets:
                set_compact(widget, compact)
            if compact:
                self._root.setContentsMargins(12, 12, 12, 12)
                self._root.setSpacing(10)
                self._card_body.setContentsMargins(14, 12, 14, 12)
                self._card_body.setSpacing(10)
            else:
                self._root.setContentsMargins(16, 16, 16, 16)
                self._root.setSpacing(12)
                self._card_body.setContentsMargins(18, 16, 18, 16)
                self._card_body.setSpacing(12)
            self._card_body.invalidate()
            self._card_body.activate()

        self._stacked_actions = self._reflow_action_grid(
            self._actions_grid,
            self.cancel_button,
            self.confirm_button,
            width,
            self._root,
            self._stacked_actions,
            min_breakpoint=290,
            force=compact_changed,
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow(event.size().width())

    def showEvent(self, event):
        super().showEvent(event)
        self._reflow(self.width())

    def _update_summary(self, index):
        if 0 <= index < len(self._servers):
            self.summary_label.setText(
                f'从 {self._servers[index]} 区开始，共登录 {len(self._servers) - index} 个区服。\n'
                '顺序以扫描列表为准，到末尾结束，不返回前面的区服。'
            )
            self.summary_label.updateGeometry()

    def _confirm(self):
        idx = self.choice_combo.currentIndex()
        if self._on_confirm(idx):
            self._handled = True
            self.close()

    def _cancel(self):
        if not self._handled:
            self._handled = True
            self._on_cancel()
        self.close()

    def dismiss_silently(self):
        self._handled = True
        self.close()

    def closeEvent(self, event):
        if not self._handled:
            self._handled = True
            self._on_cancel()
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
            return
        super().keyPressEvent(event)


class _SponsorCanvas(QWidget):
    """Paints the sponsor QR with smooth aspect-ratio HiDPI scaling and rounded corners."""

    def __init__(self, pixmap, parent=None):
        super().__init__(parent)
        self._source = pixmap
        self._cached_key = None
        self._cached_pixmap = None
        self.setMinimumSize(110, 110)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def _fitted_size(self, avail_w, avail_h):
        src_w = max(1, self._source.width())
        src_h = max(1, self._source.height())
        scale = min(avail_w / src_w, avail_h / src_h)
        return max(1.0, src_w * scale), max(1.0, src_h * scale)

    def _scaled_pixmap(self, target_w_px, target_h_px, dpr):
        key = (target_w_px, target_h_px, round(dpr, 3))
        if self._cached_key == key and self._cached_pixmap is not None:
            return self._cached_pixmap
        scaled = self._source.scaled(
            target_w_px,
            target_h_px,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(dpr)
        self._cached_key = key
        self._cached_pixmap = scaled
        return scaled

    def paintEvent(self, event):
        avail_w = self.width()
        avail_h = self.height()
        if avail_w <= 0 or avail_h <= 0 or self._source.isNull():
            return
        draw_w, draw_h = self._fitted_size(avail_w, avail_h)
        x = (avail_w - draw_w) / 2.0
        y = (avail_h - draw_h) / 2.0
        rect = QRectF(x, y, draw_w, draw_h)
        radius = min(12.0, min(draw_w, draw_h) * 0.06)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip)
        painter.fillRect(rect, QColor('#FFFFFF'))

        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        target_w_px = max(1, round(draw_w * dpr))
        target_h_px = max(1, round(draw_h * dpr))
        scaled = self._scaled_pixmap(target_w_px, target_h_px, dpr)
        draw_x = x + (draw_w - scaled.width() / dpr) / 2.0
        draw_y = y + (draw_h - scaled.height() / dpr) / 2.0
        painter.drawPixmap(QPointF(draw_x, draw_y), scaled)
        painter.end()


class SponsorDialog(_DarkDialog):
    """Responsive dark-framed sponsor QR viewer."""

    def __init__(self, parent, image_path):
        super().__init__(parent, '打赏作者')
        source = QPixmap(str(image_path))
        if source.isNull():
            raise OSError(f'无法解码图片：{image_path}')
        self.setModal(False)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self._compact = None

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(14, 12, 14, 14)
        self._root.setSpacing(10)

        self._subtitle = QLabel('公益软件 · 感谢支持作者持续维护', self)
        self._subtitle.setObjectName('SponsorSubtitle')
        self._subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._subtitle.setWordWrap(True)
        self._subtitle.setMinimumWidth(0)
        self._subtitle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._root.addWidget(self._subtitle)

        self.canvas = _SponsorCanvas(source, self)
        self._root.addWidget(self.canvas, 1)

        avail_w, avail_h = self._available_size()
        ratio = source.width() / max(1, source.height())
        ideal_h = min(560, avail_h)
        canvas_h = max(110, ideal_h - 54)
        ideal_w = min(560, max(220, round(canvas_h * ratio) + 28))
        if avail_h >= 560 and abs(ratio - 1.0) < 0.05:
            ideal_w = 520

        if avail_h < 220:
            compact_side = max(84, avail_h - 68)
            self.canvas.setMinimumSize(compact_side, compact_side)

        target_w, target_h = self._fit_to_screen(ideal_w, ideal_h, 200, 196)
        self._apply_density(target_w, target_h)

    def _apply_density(self, width, height):
        compact = width < 300 or height < 280
        if compact == self._compact:
            return
        self._compact = compact
        set_compact(self._subtitle, compact)
        if compact:
            self._root.setContentsMargins(10, 8, 10, 10)
            self._root.setSpacing(6)
        else:
            self._root.setContentsMargins(14, 12, 14, 14)
            self._root.setSpacing(10)
        self._root.invalidate()
        self._root.activate()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        size = event.size()
        self._apply_density(size.width(), size.height())

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_density(self.width(), self.height())
