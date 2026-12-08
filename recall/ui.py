"""Option A: Fluent Dark Workbench PySide6 frontend for 好友召回助手."""
import json
import logging
import os
from pathlib import Path
import queue
import sys
import threading
import time

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QBoxLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .auth import AUTH_OPTIONS, AuthSession
from .device import EMULATORS, Device
from .display import (
    compute_window_geometry,
    configure_high_dpi,
    desktop_metrics,
)
from .engine import Controller, Engine, RunConfig, Stopped
from .login import LoginEngine
from .paths import ASSETS, atomic_text, ensure_data
from .ui_dialogs import (
    SPEED_MODES,
    SPEED_MODE_HINT,
    SPEED_MODE_TOOLTIPS,
    SPEED_SWITCH_ITEMS,
    AuthDialog,
    LoginStartDialog,
    SettingsDialog,
    SponsorDialog,
    normalize_speed_mode,
)
from .ui_theme import (
    ACCENT,
    ACCENT_TEXT,
    DANGER,
    MUTED,
    STYLESHEET,
    TEXT,
    TEXT_SOFT,
    WARN,
    ElidedLabel,
    FluentComboBox,
    MetricCard,
    PreviewWidget,
    SegmentedSwitch,
    StatusDot,
    apply_dark_titlebar,
    ask_yes_no,
    repolish,
    set_compact,
    show_error,
    show_info,
    show_warning,
    svg_icon,
    svg_pixmap,
)
from .vision import ACCOUNTS, LABELS, Vision, account_channel

LOGIN_START_OPTIONS = ('从头开始登录', '扫描后选择起始区服')

# Responsive layout breakpoints (logical pixels, paired with hysteresis bands to prevent flicker)
WIDE_BREAKPOINT = 860
STACK_ENTER_WIDTH = 840
STACK_EXIT_WIDTH = 880
STACK_ENTER_HEIGHT = 470
STACK_EXIT_HEIGHT = 500
COMPACT_ENTER_WIDTH = 1040
COMPACT_EXIT_WIDTH = 1080
COMPACT_ENTER_HEIGHT = 645
COMPACT_EXIT_HEIGHT = 675
NARROW_BREAKPOINT = 600
TIGHT_TABS_BREAKPOINT = 460
STACK_CONN_BTNS_BREAKPOINT = 430

_QWIDGETSIZE_MAX = 16777215
_repolish = repolish
_set_compact = set_compact


def _clear_layout(layout):
    while layout.count():
        layout.takeAt(0)


def _safe_close(resource):
    """Best-effort close for Device / Vision instances without raising."""
    if resource is None:
        return
    close = getattr(resource, 'close', None)
    if callable(close):
        try:
            close()
        except Exception:
            logging.debug('关闭资源时忽略异常: %s', type(resource).__name__, exc_info=True)


def _can_reuse_device(device, emulator, hint):
    """Return True when an existing Device matches emulator/hint and is still alive."""
    if device is None:
        return False
    if getattr(device, 'emulator', None) != emulator:
        return False
    if getattr(device, 'hint', None) != hint:
        return False
    is_alive = getattr(device, 'is_alive', None)
    if not callable(is_alive):
        return False
    try:
        return bool(is_alive())
    except Exception:
        return False


def _format_connection_status(device):
    """Format connection telemetry string, appending active fast capture transport label."""
    base = f'{device.name} · 已连接 · {device.width}×{device.height}'
    label = getattr(device, 'transport_label', '')
    if isinstance(label, str) and label.strip():
        return f'{base} · {label.strip()}'
    return base


class _FlexibleWidget(QWidget):
    """Container whose minimum width is 0 so layout transitions never lock WM_GETMINMAXINFO."""

    def __init__(self, parent=None, *, zero_min_height=False):
        super().__init__(parent)
        self._zero_min_height = bool(zero_min_height)
        self.setMinimumWidth(0)
        if self._zero_min_height:
            self.setMinimumHeight(0)

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        return QSize(0, 0 if self._zero_min_height else max(0, hint.height()))


class _ZeroMinStack(QStackedWidget):
    """Top-level body stack that never inflates QMainWindow's minimumSizeHint."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(0, 0)

    def minimumSizeHint(self):
        return QSize(0, 0)


class _AdaptiveStack(QStackedWidget):
    """Stage stack that never blocks shrinking and delegates heightForWidth in stacked scroll mode."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._delegate_active = False
        self.setMinimumSize(0, 0)

    def set_delegate_active(self, enabled):
        enabled = bool(enabled)
        if enabled == self._delegate_active:
            return
        self._delegate_active = enabled
        policy = QSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred if enabled else QSizePolicy.Policy.Expanding,
        )
        policy.setHeightForWidth(enabled)
        self.setSizePolicy(policy)
        self.updateGeometry()

    def hasHeightForWidth(self):
        if self._delegate_active:
            cur = self.currentWidget()
            return bool(cur is not None and cur.hasHeightForWidth())
        return False

    def heightForWidth(self, width):
        cur = self.currentWidget()
        if self._delegate_active and cur is not None:
            if cur.hasHeightForWidth():
                return cur.heightForWidth(width)
            return cur.sizeHint().height()
        return super().heightForWidth(width)

    def sizeHint(self):
        if self._delegate_active:
            cur = self.currentWidget()
            if cur is not None:
                return cur.sizeHint()
        return super().sizeHint()

    def minimumSizeHint(self):
        if self._delegate_active:
            cur = self.currentWidget()
            if cur is not None:
                return QSize(0, max(0, cur.minimumSizeHint().height()))
        return QSize(0, 0)


class _ResponsiveScrollArea(QScrollArea):
    """Borderless scroll column with proportional target width and zero min-width lock."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._target_width = 368
        self.setMinimumSize(0, 0)
        self.setMaximumWidth(self._target_width)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_target_width(self, width):
        width = max(240, int(width))
        if width == self._target_width and self.maximumWidth() == width:
            return
        self._target_width = width
        self.setMaximumWidth(width)
        self.updateGeometry()

    def sizeHint(self):
        return QSize(self._target_width, 420)

    def minimumSizeHint(self):
        return QSize(0, 0)


class App(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('好友召回助手 · 创建与换区登录')
        ico = ASSETS / 'recall.ico'
        self.setWindowIcon(QIcon(str(ico)) if ico.is_file() else svg_icon('logo', ACCENT, 24))
        self.setStyleSheet(STYLESHEET)

        self.events = queue.Queue()
        self.device = self.vision = self.engine = None
        self.worker = self.worker_control = None
        self.run_id = 0
        self.busy = self.active = False
        self.closing = False
        self._force_close = False
        self.close_deadline = 0.0

        self.selection_window = None
        self.auth_window = self.auth_session = None
        self.sponsor_window = None

        self.last_directory = ensure_data()
        self.config_path = self.last_directory.parent / '设置.json'

        self.selected_account = 'qq'
        self.selected_emulator = 'mumu'
        self.selected_speed_mode = 'fast'
        self.emulator_paths = {'mumu': '', 'ldplayer': ''}
        self.current_path = ''
        self.timeout_value = '90'
        self._initial_start = ''
        self._initial_count = '1'
        self._initial_login_start = LOGIN_START_OPTIONS[0]

        # Responsive layout state (cached to keep resizeEvent idempotent and flicker-free)
        self._in_responsive_update = False
        self._screen_hooked = False
        self._layout_mode = None
        self._compact_mode = None
        self._short_viewport = None
        self._header_wrapped = None
        self._metrics_stacked = None
        self._status_stacked = None
        self._tabs_wrapped = None
        self._conn_btns_stacked = None
        self._dev_head_wrapped = None
        self._forms_stacked = None
        self._density_tier = None

        self._load_settings()
        self._build()
        self._apply_initial_geometry()
        apply_dark_titlebar(self)

        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(100)
        self.poll_timer.timeout.connect(self.poll)
        self.poll_timer.start()

        self._close_timer = QTimer(self)
        self._close_timer.setInterval(100)
        self._close_timer.timeout.connect(self._wait_close)

    @property
    def layout_mode(self):
        return self._layout_mode or 'two_col'

    @property
    def is_compact(self):
        return bool(self._compact_mode)

    def _apply_initial_geometry(self):
        geo = compute_window_geometry(
            self,
            ideal_width=1160,
            ideal_height=710,
            max_width=1360,
            max_height=840,
            min_width=380,
            min_height=340,
            metrics_fn=desktop_metrics,
        )
        self.setMinimumSize(geo.min_width, geo.min_height)
        self.resize(geo.width, geo.height)
        self.move(geo.x, geo.y)
        self._apply_responsive_layout(geo.width, geo.height)

    def _on_screen_changed(self, _screen=None):
        geo = compute_window_geometry(
            self,
            ideal_width=1160,
            ideal_height=710,
            max_width=1360,
            max_height=840,
            min_width=380,
            min_height=340,
            metrics_fn=desktop_metrics,
        )
        cur_min = self.minimumSize()
        if cur_min.width() > geo.min_width or cur_min.height() > geo.min_height:
            self.setMinimumSize(
                min(cur_min.width(), geo.min_width),
                min(cur_min.height(), geo.min_height),
            )
        self._apply_responsive_layout(self.width(), self.height())

    def showEvent(self, event):
        super().showEvent(event)
        apply_dark_titlebar(self)
        if not self._screen_hooked:
            handle = self.windowHandle()
            if handle is not None:
                handle.screenChanged.connect(self._on_screen_changed)
                self._screen_hooked = True
        self._apply_responsive_layout(self.width(), self.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        size = event.size()
        self._apply_responsive_layout(size.width(), size.height())

    def _sync_responsive_widths(self):
        self._apply_responsive_layout(self.width(), self.height())

    @staticmethod
    def _hysteresis(current, value, enter_below, exit_at_or_above, initial_below):
        if current is None:
            return value < initial_below
        if current:
            return not (value >= exit_at_or_above)
        return value < enter_below

    def _compute_left_panel_width(self, window_width):
        return max(310, min(430, round(368 + (window_width - 1160) * 0.16)))

    def _apply_responsive_layout(self, width=None, height=None):
        if self._in_responsive_update or not hasattr(self, 'body_stack'):
            return
        w = max(220, int(self.width() if width is None else width))
        h = max(180, int(self.height() if height is None else height))

        self._in_responsive_update = True
        try:
            # 1. Decide primary layout mode (two-column workbench vs stacked single-column) with hysteresis
            if self._layout_mode is None:
                stacked = (w < WIDE_BREAKPOINT) or (h < 485)
            elif self._layout_mode == 'stacked':
                stacked = not (w >= STACK_EXIT_WIDTH and h >= STACK_EXIT_HEIGHT)
            else:
                stacked = (w < STACK_ENTER_WIDTH) or (h < STACK_ENTER_HEIGHT)
            new_mode = 'stacked' if stacked else 'two_col'

            # 2. Decide compact typography/padding density with hysteresis
            if self._compact_mode is None:
                compact = (w < 1060) or (h < 660) or stacked
            elif self._compact_mode:
                compact = not (w >= COMPACT_EXIT_WIDTH and h >= COMPACT_EXIT_HEIGHT and not stacked)
            else:
                compact = (w < COMPACT_ENTER_WIDTH) or (h < COMPACT_ENTER_HEIGHT) or stacked

            # 3. Outer chrome spacing tier (normal / compact / ultra-short)
            short_vp = h < 440
            density_tier = 'tiny' if (short_vp or w < 460) else ('compact' if compact else 'normal')
            if density_tier != self._density_tier:
                self._density_tier = density_tier
                self._apply_spacing_tier(density_tier)

            # 4. Switch compact styling on widgets
            if compact != self._compact_mode:
                self._compact_mode = compact
                self._apply_compact_styles(compact)

            # 5. Header 1-row vs 2-row reflow
            header_wrapped = self._hysteresis(
                self._header_wrapped, w, STACK_ENTER_WIDTH, STACK_EXIT_WIDTH, WIDE_BREAKPOINT
            )
            if header_wrapped != self._header_wrapped:
                self._header_wrapped = header_wrapped
                self._reflow_header(header_wrapped)

            # 6. Two-column vs stacked single-column workbench switch
            mode_changed = new_mode != self._layout_mode
            short_changed = short_vp != self._short_viewport
            if mode_changed:
                self._layout_mode = new_mode
                self._switch_body_mode(new_mode, short_vp)
            elif short_changed and new_mode == 'stacked':
                self._apply_stacked_stage_heights(short_vp)
            self._short_viewport = short_vp

            # 7. Compute effective column widths for sub-reflows
            margins = self.outer_layout.contentsMargins()
            outer_inner_w = max(180, w - margins.left() - margins.right())
            card_pad_x = (10 if density_tier == 'tiny' else (12 if compact else 16)) * 2
            if new_mode == 'two_col':
                panel_w = self._compute_left_panel_width(w)
                self.left_scroll.set_target_width(panel_w)
                left_inner_w = max(180, panel_w - card_pad_x - 4)
                right_w = max(200, outer_inner_w - self.two_col_layout.spacing() - panel_w)
            else:
                scroll_pad = 12
                col_w = max(180, outer_inner_w - scroll_pad)
                left_inner_w = max(160, col_w - card_pad_x)
                right_w = col_w

            # 8. Combo preferred/max width alignment inside left cards
            combo_max = 260 if new_mode == 'stacked' else max(156, min(220, round(left_inner_w * 0.59)))
            if self.emulator_combo.maximumWidth() != combo_max:
                self.emulator_combo.setMaximumWidth(combo_max)
            if self.login_scope.maximumWidth() != combo_max:
                self.login_scope.setMaximumWidth(combo_max)

            # 9. Left-card sub-reflows: device header status line, connection buttons & ultra-narrow form rows
            self._update_dev_head_wrap(left_inner_w)

            needed_conn = (
                self.check_button.sizeHint().width()
                + self.settings_button.sizeHint().width()
                + max(6, self.conn_btns.spacing())
                + 6
            )
            if self._conn_btns_stacked is None:
                stack_conn = left_inner_w < needed_conn
            elif self._conn_btns_stacked:
                stack_conn = left_inner_w < (needed_conn + 16)
            else:
                stack_conn = left_inner_w < needed_conn
            if stack_conn != self._conn_btns_stacked:
                self._conn_btns_stacked = stack_conn
                self._reflow_conn_buttons(stack_conn)

            stack_forms = self._hysteresis(self._forms_stacked, left_inner_w, 245, 265, 250)
            if stack_forms != self._forms_stacked:
                self._forms_stacked = stack_forms
                self._reflow_form_rows(stack_forms)

            # 10. Right-stage sub-reflows: KPI grid, status strip, workspace tab bar
            metrics_stacked = self._hysteresis(self._metrics_stacked, right_w, 330, 355, 340)
            if metrics_stacked != self._metrics_stacked:
                self._metrics_stacked = metrics_stacked
                self._reflow_metrics(metrics_stacked)

            status_stacked = self._hysteresis(self._status_stacked, right_w, 500, 530, 515)
            if status_stacked != self._status_stacked:
                self._status_stacked = status_stacked
                self._reflow_status_strip(status_stacked)

            tabs_needed = (
                sum(t.sizeHint().width() for t in self.stage_tabs)
                + self.open_dir_button.sizeHint().width()
                + 48
            )
            tabs_enter = max(TIGHT_TABS_BREAKPOINT - 20, tabs_needed)
            tabs_wrapped = self._hysteresis(
                self._tabs_wrapped, right_w, tabs_enter, tabs_enter + 24, tabs_enter
            )
            if tabs_wrapped != self._tabs_wrapped:
                self._tabs_wrapped = tabs_wrapped
                self._reflow_tab_bar(tabs_wrapped)
        finally:
            self._in_responsive_update = False

    def _apply_spacing_tier(self, tier):
        if tier == 'tiny':
            self.outer_layout.setContentsMargins(10, 6, 10, 6)
            self.outer_layout.setSpacing(6)
            self.two_col_layout.setSpacing(10)
            self.stacked_layout.setSpacing(8)
            self.left_col.setSpacing(8)
            self.right_col.setSpacing(8)
            self.dev_layout.setContentsMargins(10, 9, 10, 10)
            self.dev_layout.setSpacing(7)
            self.task_layout.setContentsMargins(10, 9, 10, 10)
            self.task_layout.setSpacing(7)
            self.speed_group.setSpacing(2)
            self.info_row.setContentsMargins(9, 7, 9, 7)
            self.info_row.setSpacing(7)
            self.metrics_layout.setSpacing(8)
            self.status_outer.setContentsMargins(10, 7, 10, 7)
            self.pv_layout.setContentsMargins(10, 10, 10, 8)
            self.pv_layout.setSpacing(6)
            self.rec_layout.setContentsMargins(10, 10, 10, 10)
            self.log_layout.setContentsMargins(10, 10, 10, 10)
            self.brand_layout.setSpacing(7)
            self.logo_label.setPixmap(svg_pixmap('logo', ACCENT, 24))
            self.logo_label.setFixedSize(26, 26)
        elif tier == 'compact':
            self.outer_layout.setContentsMargins(14, 10, 14, 10)
            self.outer_layout.setSpacing(10)
            self.two_col_layout.setSpacing(12)
            self.stacked_layout.setSpacing(10)
            self.left_col.setSpacing(10)
            self.right_col.setSpacing(10)
            self.dev_layout.setContentsMargins(12, 10, 12, 11)
            self.dev_layout.setSpacing(8)
            self.task_layout.setContentsMargins(12, 10, 12, 11)
            self.task_layout.setSpacing(8)
            self.speed_group.setSpacing(3)
            self.info_row.setContentsMargins(10, 8, 10, 8)
            self.info_row.setSpacing(8)
            self.metrics_layout.setSpacing(10)
            self.status_outer.setContentsMargins(12, 8, 12, 8)
            self.pv_layout.setContentsMargins(12, 11, 12, 8)
            self.pv_layout.setSpacing(6)
            self.rec_layout.setContentsMargins(12, 11, 12, 11)
            self.log_layout.setContentsMargins(12, 11, 12, 11)
            self.brand_layout.setSpacing(8)
            self.logo_label.setPixmap(svg_pixmap('logo', ACCENT, 26))
            self.logo_label.setFixedSize(28, 28)
        else:
            self.outer_layout.setContentsMargins(20, 14, 20, 12)
            self.outer_layout.setSpacing(14)
            self.two_col_layout.setSpacing(16)
            self.stacked_layout.setSpacing(12)
            self.left_col.setSpacing(10)
            self.right_col.setSpacing(12)
            self.dev_layout.setContentsMargins(16, 11, 16, 11)
            self.dev_layout.setSpacing(8)
            self.task_layout.setContentsMargins(16, 11, 16, 11)
            self.task_layout.setSpacing(7)
            self.speed_group.setSpacing(2)
            self.info_row.setContentsMargins(11, 7, 11, 7)
            self.info_row.setSpacing(8)
            self.metrics_layout.setSpacing(12)
            self.status_outer.setContentsMargins(14, 10, 16, 10)
            self.pv_layout.setContentsMargins(14, 14, 14, 10)
            self.pv_layout.setSpacing(8)
            self.rec_layout.setContentsMargins(14, 14, 14, 14)
            self.log_layout.setContentsMargins(14, 14, 14, 14)
            self.brand_layout.setSpacing(10)
            self.logo_label.setPixmap(svg_pixmap('logo', ACCENT, 30))
            self.logo_label.setFixedSize(32, 32)

    def _apply_compact_styles(self, compact):
        for widget in (
            self.title_label,
            self.device_card,
            self.task_card,
            self.workspace,
            self.dev_title,
            self.task_title,
            self.emu_lbl,
            self.acc_lbl,
            self.scope_lbl,
            self.order_lbl,
            self.start_lbl,
            self.count_lbl,
            self.speed_lbl,
            self.login_order,
            self.emulator_combo,
            self.login_scope,
            self.start_entry,
            self.count_entry,
            self.mode_switch,
            self.account_switch,
            self.speed_switch,
            self.check_button,
            self.settings_button,
            self.start_button,
            self.pause_button,
            self.stop_button,
            self.open_dir_button,
            self.sponsor_button,
            self.server_card,
            self.completed_card,
            self.skipped_card,
            self.preview,
            *self.stage_tabs,
        ):
            set_compact(widget, compact)
        self.start_button.setMinimumHeight(36 if compact else 40)
        self.pause_button.setMinimumHeight(33 if compact else 35)
        self.stop_button.setMinimumHeight(33 if compact else 35)
        self.conn_btns.setSpacing(8 if compact else 10)
        self.sec_row.setSpacing(8 if compact else 10)
        self.login_form.setSpacing(6 if compact else 7)
        if self._layout_mode == 'two_col':
            self.left_col.setContentsMargins(0, 0, 3 if compact else 0, 0)

    def _reflow_header(self, wrapped):
        _clear_layout(self.header_layout)
        self.header_layout.setHorizontalSpacing(10 if wrapped else 12)
        self.header_layout.setVerticalSpacing(6 if wrapped else 0)
        for col in range(3):
            self.header_layout.setColumnStretch(col, 0)
            self.header_layout.setColumnMinimumWidth(col, 0)
        if wrapped:
            self.mode_switch.set_expanding(True)
            self.header_layout.setColumnStretch(0, 0)
            self.header_layout.setColumnStretch(1, 1)
            self.header_layout.addWidget(
                self.brand_widget, 0, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            self.header_layout.addWidget(
                self.version_label, 0, 1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self.header_layout.addWidget(self.mode_switch, 1, 0, 1, 2)
        else:
            self.mode_switch.set_expanding(False)
            self.header_layout.setColumnStretch(0, 1)
            self.header_layout.setColumnStretch(1, 0)
            self.header_layout.setColumnStretch(2, 1)
            self.header_layout.addWidget(
                self.brand_widget, 0, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            self.header_layout.addWidget(
                self.mode_switch, 0, 1, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
            )
            self.header_layout.addWidget(
                self.version_label, 0, 2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
        self.header_layout.invalidate()

    def _apply_stacked_stage_heights(self, short_vp):
        self.preview.set_aspect_height(
            True,
            min_height=130 if short_vp else 185,
            max_height=240 if short_vp else 340,
        )
        min_tab_h = 140 if short_vp else 210
        self.records.setMinimumHeight(min_tab_h)
        self.logbox.setMinimumHeight(min_tab_h)
        self.stage_stack.updateGeometry()

    def _switch_body_mode(self, mode, short_vp):
        if mode == 'two_col':
            self.stacked_layout.removeWidget(self.left_host)
            self.stacked_layout.removeWidget(self.right_panel)
            self._left_bottom_spacer.changeSize(
                0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding
            )
            self.left_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.left_col.setContentsMargins(0, 0, 3 if self._compact_mode else 0, 0)
            self.left_scroll.setWidget(self.left_host)
            self.left_host.show()

            self.right_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.workspace.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.stage_stack.set_delegate_active(False)
            self.preview.set_aspect_height(False)
            self.records.setMinimumHeight(0)
            self.logbox.setMinimumHeight(0)
            if self.two_col_layout.indexOf(self.right_panel) == -1:
                self.two_col_layout.addWidget(self.right_panel, 1)
            self.right_panel.show()
            self.body_stack.setCurrentIndex(0)
        else:
            if self.left_scroll.widget() is self.left_host:
                self.left_scroll.takeWidget()
            self.two_col_layout.removeWidget(self.right_panel)
            self._left_bottom_spacer.changeSize(
                0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
            )
            self.left_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self.left_col.setContentsMargins(0, 0, 0, 0)

            self.right_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self.workspace.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self.stage_stack.set_delegate_active(True)
            self._apply_stacked_stage_heights(short_vp)

            self.stacked_layout.insertWidget(0, self.left_host)
            self.stacked_layout.insertWidget(1, self.right_panel)
            self.left_host.show()
            self.right_panel.show()
            self.body_stack.setCurrentIndex(1)
            self.stacked_layout.invalidate()
            self.stacked_host.updateGeometry()
        self.left_col.invalidate()
        self.right_col.invalidate()

    def _update_dev_head_wrap(self, left_inner_w=None):
        if left_inner_w is None:
            margins = self.dev_layout.contentsMargins()
            left_inner_w = max(160, self.device_card.width() - margins.left() - margins.right() - 2)
        title_w = self.dev_title.sizeHint().width()
        dot_w = self.conn_dot.width()
        text_w = self.connection_label.fontMetrics().horizontalAdvance(self.connection_label.text())
        needed = title_w + dot_w + text_w + 18
        wrapped = self._hysteresis(self._dev_head_wrapped, left_inner_w, needed, needed + 16, needed)
        if wrapped != self._dev_head_wrapped:
            self._dev_head_wrapped = wrapped
            self._reflow_dev_head(wrapped)

    def _reflow_dev_head(self, wrapped):
        self.dev_head.setDirection(
            QBoxLayout.Direction.TopToBottom if wrapped else QBoxLayout.Direction.LeftToRight
        )
        self.dev_head.setSpacing(3 if wrapped else 6)
        self._dev_head_spacer.changeSize(
            0,
            0,
            QSizePolicy.Policy.Fixed if wrapped else QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self.dev_head.setStretch(1, 0 if wrapped else 1)
        self.connection_label.setAlignment(
            (Qt.AlignmentFlag.AlignLeft if wrapped else Qt.AlignmentFlag.AlignRight)
            | Qt.AlignmentFlag.AlignVCenter
        )
        self.conn_status_row.setStretch(1, 1 if wrapped else 0)
        self.conn_status_row.invalidate()
        self.dev_head.invalidate()

    def _reflow_conn_buttons(self, stacked):
        self.conn_btns.setDirection(
            QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        )
        self.conn_btns.setStretch(0, 0 if stacked else 3)
        self.conn_btns.setStretch(1, 0 if stacked else 2)
        self.conn_btns.invalidate()

    def _reflow_form_rows(self, stacked):
        direction = QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        for row_layout, spacer_item, ctrl_stretch in (
            (self.emu_row, self._emu_spacer, 4),
            (self.acc_row, self._acc_spacer, 0),
            (self.scope_row, self._scope_spacer, 4),
            (self.order_row, self._order_spacer, 0),
            (self.speed_row, self._speed_spacer, 0),
        ):
            row_layout.setDirection(direction)
            row_layout.setSpacing(5 if stacked else 10)
            spacer_item.changeSize(
                0,
                0,
                QSizePolicy.Policy.Fixed if stacked else QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Fixed,
            )
            row_layout.setStretch(1, 0 if stacked else 1)
            row_layout.setStretch(2, 0 if stacked else ctrl_stretch)
            row_layout.invalidate()
        self.create_form.setDirection(direction)
        self.create_form.setSpacing(8 if stacked else 12)
        self.create_form.setStretch(0, 0 if stacked else 3)
        self.create_form.setStretch(1, 0 if stacked else 2)
        self.create_form.invalidate()

    def _reflow_metrics(self, stacked_grid):
        _clear_layout(self.metrics_layout)
        for col in range(3):
            self.metrics_layout.setColumnStretch(col, 0)
        if stacked_grid:
            self.metrics_layout.setColumnStretch(0, 1)
            self.metrics_layout.setColumnStretch(1, 1)
            self.metrics_layout.addWidget(self.server_card, 0, 0)
            self.metrics_layout.addWidget(self.skipped_card, 0, 1)
            self.metrics_layout.addWidget(self.completed_card, 1, 0, 1, 2)
        else:
            self.metrics_layout.setColumnStretch(0, 1)
            self.metrics_layout.setColumnStretch(1, 1)
            self.metrics_layout.setColumnStretch(2, 1)
            self.metrics_layout.addWidget(self.server_card, 0, 0)
            self.metrics_layout.addWidget(self.completed_card, 0, 1)
            self.metrics_layout.addWidget(self.skipped_card, 0, 2)
        self.metrics_layout.invalidate()

    def _reflow_status_strip(self, stacked):
        self.status_outer.setDirection(
            QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        )
        self.status_outer.setSpacing(7 if stacked else 10)
        self.status_outer.setStretch(0, 0)
        self.status_outer.setStretch(1, 0 if stacked else 1)
        self.progressbar.setMinimumWidth(0 if stacked else 84)
        self._status_text_spacer.changeSize(
            0,
            0,
            QSizePolicy.Policy.Expanding if stacked else QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Fixed,
        )
        self.status_text_row.setStretch(4, 1 if stacked else 0)
        self.status_text_row.invalidate()
        self.status_outer.invalidate()

    def _reflow_tab_bar(self, wrapped):
        self.tab_bar_layout.setDirection(
            QBoxLayout.Direction.TopToBottom if wrapped else QBoxLayout.Direction.LeftToRight
        )
        if wrapped:
            self.tab_bar_layout.setContentsMargins(10, 2, 10, 6)
            self.tab_bar_layout.setSpacing(4)
            self.tab_bar_layout.setStretch(0, 0)
            self.tab_bar_layout.setStretch(1, 0)
            self.tab_bar_layout.setAlignment(self.open_dir_button, Qt.AlignmentFlag.AlignRight)
        else:
            self.tab_bar_layout.setContentsMargins(14, 2, 14, 0)
            self.tab_bar_layout.setSpacing(8)
            self.tab_bar_layout.setStretch(0, 1)
            self.tab_bar_layout.setStretch(1, 0)
            self.tab_bar_layout.setAlignment(self.open_dir_button, Qt.AlignmentFlag.AlignVCenter)
        self.tab_bar_layout.invalidate()

    def _build(self):
        central = QWidget(self)
        self.setCentralWidget(central)
        self.outer_layout = outer = QVBoxLayout(central)
        outer.setContentsMargins(20, 14, 20, 12)
        outer.setSpacing(14)

        # ── Top Header Bar ────────────────────────────────────────────
        self.header_widget = _FlexibleWidget(central)
        self.header_widget.setObjectName('TransparentHost')
        self.header_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.header_layout = QGridLayout(self.header_widget)
        self.header_layout.setContentsMargins(2, 0, 2, 0)
        self.header_layout.setHorizontalSpacing(12)
        self.header_layout.setVerticalSpacing(0)

        self.brand_widget = QWidget(self.header_widget)
        self.brand_widget.setObjectName('TransparentHost')
        self.brand_layout = QHBoxLayout(self.brand_widget)
        self.brand_layout.setContentsMargins(0, 0, 0, 0)
        self.brand_layout.setSpacing(10)
        self.logo_label = QLabel(self.brand_widget)
        self.logo_label.setPixmap(svg_pixmap('logo', ACCENT, 30))
        self.logo_label.setFixedSize(32, 32)
        self.title_label = QLabel('好友召回助手', self.brand_widget)
        self.title_label.setObjectName('BrandTitle')
        self.title_label.setMinimumWidth(0)
        self.version_pill = QLabel(f'v{__version__}', self.brand_widget)
        self.version_pill.setObjectName('VersionPill')
        self.brand_layout.addWidget(self.logo_label)
        self.brand_layout.addWidget(self.title_label)
        self.brand_layout.addWidget(self.version_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        self.mode_switch = SegmentedSwitch(
            [('login', '自动换区登录'), ('create', '自动创建新区账号')],
            variant='mode',
            parent=self.header_widget,
        )
        self.mode_switch.changed.connect(self._mode_changed)

        self.version_label = ElidedLabel('@MinDna · MuMu / 雷电', self.header_widget, min_width=0)
        self.version_label.setObjectName('MetaText')
        self.version_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        outer.addWidget(self.header_widget)

        # ── Main Responsive Workbench (2-Col Desktop ↔ Stacked Single-Col) ─
        self.body_stack = _ZeroMinStack(central)
        self.body_stack.setObjectName('TransparentHost')

        # Page 0: Classic Two-Column Desktop Workbench
        self.two_col_page = _FlexibleWidget(self.body_stack, zero_min_height=True)
        self.two_col_page.setObjectName('TransparentHost')
        self.two_col_layout = QHBoxLayout(self.two_col_page)
        self.two_col_layout.setContentsMargins(0, 0, 0, 0)
        self.two_col_layout.setSpacing(16)

        # Left control column inside borderless scroll area (invisible on normal screens)
        self.left_scroll = _ResponsiveScrollArea(self.two_col_page)
        self.left_scroll.setWidgetResizable(True)
        self.left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.left_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.left_scroll.viewport().setObjectName('TransparentHost')
        self.left_scroll.viewport().setAutoFillBackground(False)
        self.two_col_layout.addWidget(self.left_scroll, 10)

        # Page 1: Single-Column Stacked Scrollable Workbench (narrow / portrait / short screens)
        self.page_scroll = QScrollArea(self.body_stack)
        self.page_scroll.setObjectName('PageScroll')
        self.page_scroll.setWidgetResizable(True)
        self.page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.page_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.page_scroll.viewport().setObjectName('TransparentHost')
        self.page_scroll.viewport().setAutoFillBackground(False)
        self.page_scroll.setMinimumSize(0, 0)

        self.stacked_host = QWidget(self.page_scroll)
        self.stacked_host.setObjectName('TransparentHost')
        self.stacked_layout = QVBoxLayout(self.stacked_host)
        self.stacked_layout.setContentsMargins(0, 0, 2, 0)
        self.stacked_layout.setSpacing(12)
        self.stacked_layout.addStretch(1)
        self.page_scroll.setWidget(self.stacked_host)

        self.body_stack.addWidget(self.two_col_page)
        self.body_stack.addWidget(self.page_scroll)

        # ── Shared Left Control Column Widget ─────────────────────────
        self.left_host = QWidget()
        self.left_host.setObjectName('TransparentHost')
        self.left_host.setMinimumWidth(0)
        self.left_col = left_col = QVBoxLayout(self.left_host)
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(12)

        # Card 1: 设备与账号
        self.device_card = device_card = QFrame(self.left_host)
        device_card.setObjectName('Card')
        device_card.setMinimumWidth(0)
        self.dev_layout = dev_layout = QVBoxLayout(device_card)
        dev_layout.setContentsMargins(16, 13, 16, 14)
        dev_layout.setSpacing(10)

        self.dev_head = dev_head = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        dev_head.setSpacing(6)
        self.dev_title = dev_title = QLabel('设备与账号', device_card)
        dev_title.setObjectName('CardTitle')
        self._dev_head_spacer = QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.conn_status_row = conn_status_row = QHBoxLayout()
        conn_status_row.setContentsMargins(0, 0, 0, 0)
        conn_status_row.setSpacing(5)
        self.conn_dot = StatusDot(MUTED, size=8, parent=device_card)
        self.connection_label = ElidedLabel('尚未检测 · 请打开游戏', device_card, min_width=0)
        self.connection_label.setObjectName('MutedLabel')
        self.connection_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        conn_status_row.addWidget(self.conn_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        conn_status_row.addWidget(self.connection_label, 0)
        dev_head.addWidget(dev_title, 0)
        dev_head.addSpacerItem(self._dev_head_spacer)
        dev_head.addLayout(conn_status_row, 0)
        dev_head.setStretch(1, 1)
        dev_layout.addLayout(dev_head)

        dev_div = QFrame(device_card)
        dev_div.setObjectName('CardDivider')
        dev_layout.addWidget(dev_div)

        self.emu_row = emu_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        emu_row.setSpacing(10)
        self.emu_lbl = emu_lbl = QLabel('使用模拟器', device_card)
        emu_lbl.setObjectName('FieldLabel')
        self.emulator_combo = FluentComboBox(device_card)
        self.emulator_combo.addItems(list(EMULATORS.values()))
        self.emulator_combo.setCurrentText(EMULATORS[self.selected_emulator])
        self.emulator_combo.setMaximumWidth(200)
        self.emulator_combo.currentTextChanged.connect(self._emulator_changed)
        self._emu_spacer = QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        emu_row.addWidget(emu_lbl, 0)
        emu_row.addSpacerItem(self._emu_spacer)
        emu_row.addWidget(self.emulator_combo, 4)
        emu_row.setStretch(1, 1)
        dev_layout.addLayout(emu_row)

        self.acc_row = acc_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        acc_row.setSpacing(10)
        self.acc_lbl = acc_lbl = QLabel('游戏账号', device_card)
        acc_lbl.setObjectName('FieldLabel')
        self.account_switch = SegmentedSwitch(
            [(k, v) for k, v in ACCOUNTS.items()],
            variant='account',
            parent=device_card,
        )
        self.account_switch.set_value(self.selected_account, emit=False)
        self.account_switch.changed.connect(self._account_changed)
        self._acc_spacer = QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        acc_row.addWidget(acc_lbl, 0)
        acc_row.addSpacerItem(self._acc_spacer)
        acc_row.addWidget(self.account_switch, 0)
        acc_row.setStretch(1, 1)
        dev_layout.addLayout(acc_row)

        self.conn_btns = conn_btns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        conn_btns.setSpacing(10)
        self.check_button = QPushButton('检测连接 / 识别画面', device_card)
        self.check_button.setObjectName('DetectButton')
        self.check_button.setIcon(svg_icon('monitor_scan', TEXT, 16))
        self.check_button.setIconSize(QSize(16, 16))
        self.check_button.setMinimumWidth(0)
        self.check_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_button.clicked.connect(self.detect)

        self.settings_button = QPushButton('连接设置', device_card)
        self.settings_button.setObjectName('GhostButton')
        self.settings_button.setIcon(svg_icon('settings', TEXT_SOFT, 15))
        self.settings_button.setIconSize(QSize(15, 15))
        self.settings_button.setMinimumWidth(0)
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.clicked.connect(self.settings)

        conn_btns.addWidget(self.check_button, 3)
        conn_btns.addWidget(self.settings_button, 2)
        dev_layout.addLayout(conn_btns)
        left_col.addWidget(device_card)

        # Card 2: 任务配置 + Primary Actions
        self.task_card = task_card = QFrame(self.left_host)
        task_card.setObjectName('Card')
        task_card.setMinimumWidth(0)
        self.task_layout = task_layout = QVBoxLayout(task_card)
        task_layout.setContentsMargins(16, 13, 16, 14)
        task_layout.setSpacing(10)

        self.task_title = task_title = QLabel('任务配置', task_card)
        task_title.setObjectName('CardTitle')
        task_layout.addWidget(task_title)

        task_div = QFrame(task_card)
        task_div.setObjectName('CardDivider')
        task_layout.addWidget(task_div)

        self.mode_inputs = QStackedWidget(task_card)
        self.mode_inputs.setObjectName('TransparentHost')
        self.mode_inputs.setMinimumWidth(0)

        # Mode 0: 自动换区登录 inputs
        login_page = QWidget(self.mode_inputs)
        login_page.setObjectName('TransparentHost')
        self.login_form = login_form = QVBoxLayout(login_page)
        login_form.setContentsMargins(0, 0, 0, 0)
        login_form.setSpacing(9)

        self.scope_row = scope_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        scope_row.setSpacing(10)
        self.scope_lbl = scope_lbl = QLabel('起始方式', login_page)
        scope_lbl.setObjectName('FieldLabel')
        self.login_scope = FluentComboBox(login_page)
        self.login_scope.addItems(list(LOGIN_START_OPTIONS))
        self.login_scope.setCurrentText(self._initial_login_start)
        self.login_scope.setMaximumWidth(200)
        self._scope_spacer = QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        scope_row.addWidget(scope_lbl, 0)
        scope_row.addSpacerItem(self._scope_spacer)
        scope_row.addWidget(self.login_scope, 4)
        scope_row.setStretch(1, 1)
        login_form.addLayout(scope_row)

        self.order_row = order_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        order_row.setSpacing(10)
        self.order_lbl = order_lbl = QLabel('执行顺序', login_page)
        order_lbl.setObjectName('FieldLabel')
        self.login_order = QLabel('从左到右', login_page)
        self.login_order.setObjectName('OrderPill')
        self._order_spacer = QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        order_row.addWidget(order_lbl, 0)
        order_row.addSpacerItem(self._order_spacer)
        order_row.addWidget(self.login_order, 0)
        order_row.setStretch(1, 1)
        login_form.addLayout(order_row)

        # Mode 1: 自动创建新区账号 inputs
        create_page = QWidget(self.mode_inputs)
        create_page.setObjectName('TransparentHost')
        self.create_form = create_form = QBoxLayout(QBoxLayout.Direction.LeftToRight, create_page)
        create_form.setContentsMargins(0, 0, 0, 0)
        create_form.setSpacing(12)

        start_col = QVBoxLayout()
        start_col.setSpacing(6)
        self.start_lbl = start_lbl = QLabel('起始区号', create_page)
        start_lbl.setObjectName('FieldLabel')
        self.start_entry = QLineEdit(self._initial_start, create_page)
        self.start_entry.setPlaceholderText('如 4751')
        self.start_entry.setMinimumWidth(0)
        start_col.addWidget(start_lbl)
        start_col.addWidget(self.start_entry)

        count_col = QVBoxLayout()
        count_col.setSpacing(6)
        self.count_lbl = count_lbl = QLabel('创建数量', create_page)
        count_lbl.setObjectName('FieldLabel')
        self.count_entry = QLineEdit(self._initial_count, create_page)
        self.count_entry.setPlaceholderText('1～9999')
        self.count_entry.setMinimumWidth(0)
        count_col.addWidget(count_lbl)
        count_col.addWidget(self.count_entry)

        create_form.addLayout(start_col, 3)
        create_form.addLayout(count_col, 2)

        self.mode_inputs.addWidget(login_page)
        self.mode_inputs.addWidget(create_page)
        task_layout.addWidget(self.mode_inputs)

        # Speed mode selector (shared across login and create modes)
        self.speed_group = speed_group = QVBoxLayout()
        speed_group.setContentsMargins(0, 0, 0, 0)
        speed_group.setSpacing(3)

        self.speed_row = speed_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        speed_row.setSpacing(10)
        self.speed_lbl = speed_lbl = QLabel('运行速度', task_card)
        speed_lbl.setObjectName('FieldLabel')
        speed_lbl.setToolTip(SPEED_MODE_HINT)
        self.speed_switch = SegmentedSwitch(
            list(SPEED_SWITCH_ITEMS),
            variant='account',
            parent=task_card,
        )
        self.speed_switch.set_value(self.selected_speed_mode, emit=False)
        self.speed_switch.setToolTip(SPEED_MODE_HINT)
        for key, tip in SPEED_MODE_TOOLTIPS.items():
            self.speed_switch.button(key).setToolTip(tip)
        self.speed_switch.changed.connect(self._speed_mode_changed)
        self._speed_spacer = QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        speed_row.addWidget(speed_lbl, 0)
        speed_row.addSpacerItem(self._speed_spacer)
        speed_row.addWidget(self.speed_switch, 0)
        speed_row.setStretch(1, 1)
        speed_group.addLayout(speed_row)

        self.speed_hint = QLabel('', task_card)
        self.speed_hint.setObjectName('HintText')
        self.speed_hint.setWordWrap(True)
        self.speed_hint.setMinimumWidth(0)
        self.speed_hint.setToolTip(SPEED_MODE_HINT)
        speed_group.addWidget(self.speed_hint)
        task_layout.addLayout(speed_group)
        self._update_speed_hint()

        # Info Callout Banner
        self.info_banner = QFrame(task_card)
        self.info_banner.setObjectName('InfoBanner')
        self.info_banner.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.info_row = info_row = QHBoxLayout(self.info_banner)
        info_row.setContentsMargins(12, 10, 12, 10)
        info_row.setSpacing(9)
        info_icon = QLabel(self.info_banner)
        info_icon.setPixmap(svg_pixmap('info', ACCENT, 17))
        info_icon.setFixedSize(18, 18)
        self.note_label = QLabel('', self.info_banner)
        self.note_label.setObjectName('NoteText')
        self.note_label.setWordWrap(True)
        self.note_label.setMinimumWidth(0)
        self.note_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        info_row.addWidget(info_icon, 0, Qt.AlignmentFlag.AlignTop)
        info_row.addWidget(self.note_label, 1)
        task_layout.addWidget(self.info_banner)

        # Primary CTA + Secondary Pause/Stop Deck
        self.start_button = QPushButton('开始换区登录', task_card)
        self.start_button.setObjectName('PrimaryButton')
        self.start_button.setIcon(svg_icon('play', ACCENT_TEXT, 15))
        self.start_button.setIconSize(QSize(15, 15))
        self.start_button.setMinimumWidth(0)
        self.start_button.setMinimumHeight(42)
        self.start_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_button.clicked.connect(self.start)
        task_layout.addWidget(self.start_button)

        self.sec_row = sec_row = QHBoxLayout()
        sec_row.setSpacing(10)
        self.pause_button = QPushButton('暂停', task_card)
        self.pause_button.setObjectName('GhostButton')
        self.pause_button.setIcon(svg_icon('pause', TEXT_SOFT, 14))
        self.pause_button.setIconSize(QSize(14, 14))
        self.pause_button.setMinimumWidth(0)
        self.pause_button.setMinimumHeight(38)
        self.pause_button.setEnabled(False)
        self.pause_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pause_button.clicked.connect(self.pause)

        self.stop_button = QPushButton('停止', task_card)
        self.stop_button.setObjectName('StopButton')
        self.stop_button.setIcon(svg_icon('stop', TEXT_SOFT, 14))
        self.stop_button.setIconSize(QSize(14, 14))
        self.stop_button.setMinimumWidth(0)
        self.stop_button.setMinimumHeight(38)
        self.stop_button.setEnabled(False)
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.clicked.connect(self.stop)

        sec_row.addWidget(self.pause_button, 1)
        sec_row.addWidget(self.stop_button, 1)
        task_layout.addLayout(sec_row)

        self.hint_label = QLabel('', task_card)
        self.hint_label.setObjectName('HintText')
        self.hint_label.setWordWrap(True)
        self.hint_label.setMinimumWidth(0)
        task_layout.addWidget(self.hint_label)

        left_col.addWidget(task_card)
        self._left_bottom_spacer = QSpacerItem(
            0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding
        )
        left_col.addSpacerItem(self._left_bottom_spacer)

        # ── Shared Right Live Monitor Stage Widget ────────────────────
        self.right_panel = _FlexibleWidget(self.two_col_page)
        self.right_panel.setObjectName('TransparentHost')
        self.right_col = right_col = QVBoxLayout(self.right_panel)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(12)

        # Top 3 KPI cards (reflows 3-col ↔ 2+1 grid at ultra-narrow widths)
        self.metrics_layout = QGridLayout()
        self.metrics_layout.setContentsMargins(0, 0, 0, 0)
        self.metrics_layout.setSpacing(12)
        self.server_card = MetricCard('当前区服', '—', parent=self.right_panel)
        self.completed_card = MetricCard('已完成 / 目标', '0 / 0', accent=True, parent=self.right_panel)
        self.skipped_card = MetricCard('已跳过', '0', parent=self.right_panel)
        right_col.addLayout(self.metrics_layout)

        # Status & Progress Strip (reflows horizontal ↔ stacked text+bar)
        status_strip = QFrame(self.right_panel)
        status_strip.setObjectName('StatusStrip')
        status_strip.setMinimumWidth(0)
        self.status_outer = QBoxLayout(QBoxLayout.Direction.LeftToRight, status_strip)
        self.status_outer.setContentsMargins(14, 10, 16, 10)
        self.status_outer.setSpacing(10)

        self.status_text_row = QHBoxLayout()
        self.status_text_row.setContentsMargins(0, 0, 0, 0)
        self.status_text_row.setSpacing(8)
        self.status_dot = StatusDot(ACCENT, size=9, parent=status_strip)
        self.state_label = ElidedLabel('准备就绪', status_strip, min_width=0)
        self.state_label.setObjectName('StatusText')
        sep_dot = QLabel('·', status_strip)
        sep_dot.setObjectName('MutedLabel')
        self.phase_label = ElidedLabel('等待开始', status_strip, min_width=52)
        self.phase_label.setObjectName('MutedLabel')
        self._status_text_spacer = QSpacerItem(0, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.status_text_row.addWidget(self.status_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status_text_row.addWidget(self.state_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status_text_row.addWidget(sep_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status_text_row.addWidget(self.phase_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status_text_row.addSpacerItem(self._status_text_spacer)

        self.progressbar = QProgressBar(status_strip)
        self.progressbar.setRange(0, 1)
        self.progressbar.setValue(0)
        self.progressbar.setTextVisible(False)
        self.progressbar.setMinimumWidth(84)

        self.status_outer.addLayout(self.status_text_row, 0)
        self.status_outer.addWidget(self.progressbar, 1)
        right_col.addWidget(status_strip)

        # Main Workspace Card (游戏画面 | 区服记录 | 运行日志)
        self.workspace = workspace = QFrame(self.right_panel)
        workspace.setObjectName('WorkspaceCard')
        workspace.setMinimumWidth(0)
        ws_layout = QVBoxLayout(workspace)
        ws_layout.setContentsMargins(0, 0, 0, 0)
        ws_layout.setSpacing(0)

        self.tab_bar_host = _FlexibleWidget(workspace)
        self.tab_bar_host.setObjectName('TransparentHost')
        self.tab_bar_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.tab_bar_host)
        self.tab_bar_layout.setContentsMargins(14, 2, 14, 0)
        self.tab_bar_layout.setSpacing(8)

        tabs_row = QHBoxLayout()
        tabs_row.setContentsMargins(0, 0, 0, 0)
        tabs_row.setSpacing(4)
        self.stage_tabs = []
        for idx, title in enumerate(('游戏画面', '区服记录', '运行日志')):
            tab = QPushButton(title, self.tab_bar_host)
            tab.setObjectName('StageTab')
            tab.setCheckable(True)
            tab.setChecked(idx == 0)
            tab.setMinimumWidth(0)
            tab.setCursor(Qt.CursorShape.PointingHandCursor)
            tab.clicked.connect(lambda _checked=False, i=idx: self._select_stage_tab(i))
            tabs_row.addWidget(tab)
            self.stage_tabs.append(tab)
        tabs_row.addStretch(1)

        self.open_dir_button = QPushButton('打开记录文件夹', self.tab_bar_host)
        self.open_dir_button.setObjectName('SponsorButton')
        self.open_dir_button.setIcon(svg_icon('folder', MUTED, 14))
        self.open_dir_button.setIconSize(QSize(14, 14))
        self.open_dir_button.setMinimumWidth(0)
        self.open_dir_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_dir_button.clicked.connect(self._open_directory)

        self.tab_bar_layout.addLayout(tabs_row, 1)
        self.tab_bar_layout.addWidget(self.open_dir_button, 0, Qt.AlignmentFlag.AlignVCenter)
        ws_layout.addWidget(self.tab_bar_host)

        ws_div = QFrame(workspace)
        ws_div.setObjectName('CardDivider')
        ws_layout.addWidget(ws_div)

        self.stage_stack = _AdaptiveStack(workspace)

        # Stage 0: 游戏画面
        preview_page = QWidget(self.stage_stack)
        preview_page.setObjectName('TransparentHost')
        self.pv_layout = pv_layout = QVBoxLayout(preview_page)
        pv_layout.setContentsMargins(14, 14, 14, 10)
        pv_layout.setSpacing(8)
        self.preview = PreviewWidget(preview_page)
        pv_layout.addWidget(self.preview, 1)
        self.page_label = ElidedLabel('当前页面：尚未读取画面', preview_page, min_width=0)
        self.page_label.setObjectName('MutedLabel')
        pv_layout.addWidget(self.page_label)
        self.stage_stack.addWidget(preview_page)

        # Stage 1: 区服记录
        records_page = QWidget(self.stage_stack)
        records_page.setObjectName('TransparentHost')
        self.rec_layout = rec_layout = QVBoxLayout(records_page)
        rec_layout.setContentsMargins(14, 14, 14, 14)
        self.records = QTableWidget(0, 3, records_page)
        self.records.setMinimumSize(0, 0)
        self.records.setHorizontalHeaderLabels(['区服', '结果', '时间'])
        self.records.verticalHeader().setVisible(False)
        self.records.setAlternatingRowColors(True)
        self.records.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.records.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.records.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.records.setShowGrid(False)
        self.records.setWordWrap(False)
        hdr = self.records.horizontalHeader()
        hdr.setMinimumSectionSize(44)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        rec_layout.addWidget(self.records, 1)
        self.stage_stack.addWidget(records_page)

        # Stage 2: 运行日志
        logs_page = QWidget(self.stage_stack)
        logs_page.setObjectName('TransparentHost')
        self.log_layout = log_layout = QVBoxLayout(logs_page)
        log_layout.setContentsMargins(14, 14, 14, 14)
        self.logbox = QPlainTextEdit(logs_page)
        self.logbox.setObjectName('LogBox')
        self.logbox.setMinimumSize(0, 0)
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(800)
        self.logbox.setPlaceholderText('任务启动后，实时运行日志将显示在此处…')
        log_layout.addWidget(self.logbox, 1)
        self.stage_stack.addWidget(logs_page)

        ws_layout.addWidget(self.stage_stack, 1)
        right_col.addWidget(workspace, 1)

        outer.addWidget(self.body_stack, 1)

        # ── Footer Bar ────────────────────────────────────────────────
        self.footer_widget = _FlexibleWidget(central)
        self.footer_widget.setObjectName('TransparentHost')
        self.footer_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        footer = QHBoxLayout(self.footer_widget)
        footer.setContentsMargins(2, 0, 2, 0)
        footer.setSpacing(10)
        self.footer_label = ElidedLabel('公益软件 允许转载 严禁收费', self.footer_widget, min_width=0)
        self.footer_label.setObjectName('FooterText')
        self.sponsor_button = QPushButton('打赏作者', self.footer_widget)
        self.sponsor_button.setObjectName('SponsorButton')
        self.sponsor_button.setIcon(svg_icon('coffee', '#E89D4A', 15))
        self.sponsor_button.setIconSize(QSize(15, 15))
        self.sponsor_button.setMinimumWidth(0)
        self.sponsor_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sponsor_button.clicked.connect(self.show_sponsor)
        footer.addWidget(self.footer_label, 1)
        footer.addWidget(self.sponsor_button, 0)
        outer.addWidget(self.footer_widget)

        self._mode_changed(self.mode_switch.value())

    def _select_stage_tab(self, index):
        for i, tab in enumerate(self.stage_tabs):
            tab.setChecked(i == index)
        self.stage_stack.setCurrentIndex(index)
        self.stage_stack.updateGeometry()

    def _set_pause_button_mode(self, resume=False):
        if resume:
            self.pause_button.setText('继续')
            self.pause_button.setObjectName('ResumeButton')
            self.pause_button.setIcon(svg_icon('play', ACCENT, 14))
        else:
            self.pause_button.setText('暂停')
            self.pause_button.setObjectName('GhostButton')
            self.pause_button.setIcon(svg_icon('pause', TEXT_SOFT, 14))
        repolish(self.pause_button)

    def show_sponsor(self):
        if self.sponsor_window is not None and self.sponsor_window.isVisible():
            self.sponsor_window.showNormal()
            self.sponsor_window.raise_()
            self.sponsor_window.activateWindow()
            return
        try:
            win = SponsorDialog(self, ASSETS / 'sponsor.jpg')
        except OSError as error:
            show_error(self, '无法显示图片', f'打赏图片读取失败：{error}')
            return
        self.sponsor_window = win
        win.finished.connect(lambda _code: setattr(self, 'sponsor_window', None))
        win.show()

    def _open_directory(self):
        try:
            os.startfile(self.last_directory)
        except OSError as error:
            show_error(self, '无法打开记录目录', str(error))

    def _load_settings(self):
        try:
            saved = json.loads(self.config_path.read_text(encoding='utf-8'))
            if not isinstance(saved, dict):
                return
            if 'start' in saved:
                self._initial_start = str(saved['start'])
            if 'count' in saved:
                self._initial_count = str(saved['count'])
            if 'timeout' in saved:
                self.timeout_value = str(saved['timeout'])
            if saved.get('login_start') == 'choose':
                self._initial_login_start = LOGIN_START_OPTIONS[1]
            else:
                self._initial_login_start = LOGIN_START_OPTIONS[0]
            if isinstance(saved.get('account_type'), str) and saved['account_type'] in ACCOUNTS:
                self.selected_account = saved['account_type']
            self.selected_speed_mode = normalize_speed_mode(saved.get('speed_mode'))
            self.emulator_paths['mumu'] = str(saved.get('path', ''))
            paths = saved.get('emulator_paths', {})
            if isinstance(paths, dict):
                for key in EMULATORS:
                    if isinstance(paths.get(key), str):
                        self.emulator_paths[key] = paths[key]
            if isinstance(saved.get('emulator'), str) and saved['emulator'] in EMULATORS:
                self.selected_emulator = saved['emulator']
            self.current_path = self.emulator_paths[self.selected_emulator]
            if hasattr(self, 'start_entry'):
                self.start_entry.setText(self._initial_start)
                self.count_entry.setText(self._initial_count)
                self.login_scope.setCurrentText(self._initial_login_start)
                self.account_switch.set_value(self.selected_account, emit=False)
                self.speed_switch.set_value(self.selected_speed_mode, emit=False)
                self._update_speed_hint()
                self.emulator_combo.blockSignals(True)
                self.emulator_combo.setCurrentText(EMULATORS[self.selected_emulator])
                self.emulator_combo.blockSignals(False)
        except (OSError, ValueError):
            pass

    def _save_settings(self):
        self.emulator_paths[self.selected_emulator] = self.current_path
        data = dict(
            start=self.start_entry.text(),
            count=self.count_entry.text(),
            path=self.emulator_paths['mumu'],
            timeout=self.timeout_value,
            emulator=self.selected_emulator,
            emulator_paths=self.emulator_paths,
            account_type=self.selected_account,
            login_start='choose' if self.login_scope.currentText() == LOGIN_START_OPTIONS[1] else 'first',
            speed_mode=self.selected_speed_mode,
        )
        try:
            with atomic_text(self.config_path) as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
            return True
        except OSError as error:
            self._notice(show_warning, '设置未保存', str(error))
            return False

    def _emulator_changed(self, text=None):
        if text is None:
            text = self.emulator_combo.currentText()
        if self.active or self.busy:
            self.emulator_combo.blockSignals(True)
            self.emulator_combo.setCurrentText(EMULATORS[self.selected_emulator])
            self.emulator_combo.blockSignals(False)
            return
        choice = next((key for key, value in EMULATORS.items() if value == text), None)
        if choice is None or choice == self.selected_emulator:
            return
        self.emulator_paths[self.selected_emulator] = self.current_path
        self.selected_emulator = choice
        self.current_path = self.emulator_paths[choice]
        old_device, self.device = self.device, None
        _safe_close(old_device)
        self.preview.clear()
        self.page_label.setText('当前页面：尚未读取画面')
        self.conn_dot.set_color(MUTED)
        self.connection_label.setText(f'已选择{EMULATORS[choice]} · 请重新检测连接')
        self._update_dev_head_wrap()
        self.status_dot.set_color(ACCENT)
        self.state_label.setText('准备就绪')
        self._save_settings()

    def _account_changed(self, choice=None):
        if choice is None:
            choice = self.account_switch.value()
        if self.active or self.busy:
            self.account_switch.set_value(self.selected_account, emit=False)
            return
        if choice not in ACCOUNTS or choice == self.selected_account:
            return
        self.selected_account = choice
        if self.vision is not None:
            self.vision.account_type = choice
        self.preview.clear()
        self.page_label.setText('当前页面：尚未读取画面')
        self.status_dot.set_color(ACCENT)
        self.state_label.setText(f'已选择{ACCOUNTS[choice]} · 请在游戏内登录对应账号后检测')
        self._save_settings()

    def _update_speed_hint(self):
        if hasattr(self, 'speed_hint'):
            self.speed_hint.setText(
                SPEED_MODE_TOOLTIPS.get(self.selected_speed_mode, SPEED_MODE_TOOLTIPS['fast'])
            )

    def _speed_mode_changed(self, choice=None):
        if choice is None:
            choice = self.speed_switch.value()
        if self.active or self.busy:
            self.speed_switch.set_value(self.selected_speed_mode, emit=False)
            return
        if choice not in SPEED_MODES or choice == self.selected_speed_mode:
            return
        self.selected_speed_mode = choice
        self._update_speed_hint()
        self._save_settings()

    def settings(self):
        dialog = SettingsDialog(
            self,
            self.selected_emulator,
            self.current_path,
            self.timeout_value,
            self.selected_speed_mode,
        )
        if dialog.exec():
            path_changed = dialog.result_path != self.current_path
            self.current_path = dialog.result_path
            self.timeout_value = dialog.result_timeout
            self.selected_speed_mode = normalize_speed_mode(dialog.result_speed_mode)
            self.speed_switch.set_value(self.selected_speed_mode, emit=False)
            self._update_speed_hint()
            self._save_settings()
            if path_changed:
                old_device, self.device = self.device, None
                _safe_close(old_device)

    def _set_controls(self):
        locked = self.active or self.busy
        for widget in (
            self.start_entry,
            self.count_entry,
            self.check_button,
            self.settings_button,
            self.start_button,
            self.login_scope,
            self.emulator_combo,
        ):
            widget.setEnabled(not locked)
        self.account_switch.set_locked(locked)
        self.speed_switch.set_locked(locked)
        self.mode_switch.set_locked(locked)
        can_control = bool(self.active and self.engine)
        self.pause_button.setEnabled(can_control)
        self.stop_button.setEnabled(can_control)

    def _mode_changed(self, mode=None):
        if mode is None:
            mode = self.mode_switch.value()
        login = mode == 'login'
        self.mode_inputs.setCurrentIndex(0 if login else 1)
        self.start_button.setText('开始换区登录' if login else '开始创建')
        self.note_label.setText(
            '注：自动换区登录功能会登录该账号所有区'
            if login else
            '注：使用该功能前登录的账号需已经有一个区达到40-50级\n'
            '注：老区已满无法创建，请手动选择最新四十区'
        )
        self.hint_label.setText(
            '可从头开始，或扫描完整列表后选择起始区服，按列表顺序登录至末尾。领取弹窗奖励、关闭活动后退出；遇到新区引导自动完成创建流程。'
            if login else
            '按区号递增，已有角色自动跳过。开始前停在“开始游戏”页面；异常时暂停，处理后点“继续”。'
        )
        self.note_label.setMinimumHeight(0)
        self.note_label.updateGeometry()
        self.info_banner.updateGeometry()
        self.task_card.updateGeometry()
        self.task_card.layout().activate()
        if hasattr(self, 'left_host'):
            self.left_host.updateGeometry()
        if self._layout_mode == 'stacked' and hasattr(self, 'stacked_host'):
            self.stacked_host.updateGeometry()

    def _worker_busy(self):
        return bool(self.closing or self.active or self.busy or (self.worker and self.worker.is_alive()))

    def _worker_context(self):
        self.run_id += 1
        run_id = self.run_id
        control = self.worker_control = Controller()

        def emit(kind, data):
            self.events.put((kind, data, run_id))

        return control, emit

    def detect(self):
        if self._worker_busy():
            return
        self.busy = True
        self._set_controls()
        self.conn_dot.set_color(WARN)
        self.status_dot.set_color(WARN)
        self.state_label.setText('正在检测连接与加载识别组件…')
        hint = self.current_path
        emulator = self.selected_emulator
        account_type = self.selected_account
        control, emit = self._worker_context()

        def work():
            try:
                old_device, self.device = self.device, None
                _safe_close(old_device)
                new_device = Device.connect(hint, emulator=emulator, check=control.check)
                if self.closing or control.stopped.is_set():
                    _safe_close(new_device)
                    control.check()
                self.device = new_device
                control.check()
                if self.vision is None:
                    self.vision = Vision(account_type=account_type)
                else:
                    self.vision.account_type = account_type
                control.check()
                ob = self.vision.observe(self.device.capture(), detect_hand=False)
                control.check()
                if ob.kind == 'auth':
                    def selected(choice):
                        self.vision.account_type = AUTH_OPTIONS[choice][1]
                        emit('auth_account', self.vision.account_type)
                    ob = AuthSession(self.device, self.vision, control, emit, selected).run(ob)
                emit('preview', ob.image)
                emit('page', LABELS[ob.kind])
                if ob.kind == 'launcher':
                    raise self.device.display_error(
                        '当前截图仍为模拟器安卓桌面，尚未获取游戏画面。',
                        {'recognized_page': ob.kind},
                    )
                emit('connected', _format_connection_status(self.device))
                emit('detected', LABELS[ob.kind])
            except Stopped:
                emit('auth_cancelled', None)
            except Exception as error:
                emit('detect_error', str(error))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def start(self):
        if self._worker_busy():
            return
        try:
            timeout = int(self.timeout_value)
            if not 30 <= timeout <= 600:
                raise ValueError()
        except ValueError:
            show_error(self, '请检查输入', '等待时限应为 30～600 秒的整数。')
            return
        try:
            login = self.mode_switch.value() == 'login'
            speed_mode = self.selected_speed_mode
            cfg = (
                RunConfig(
                    1, 1, timeout,
                    mode='login',
                    login_start='choose' if self.login_scope.currentText() == LOGIN_START_OPTIONS[1] else 'first',
                    account_type=self.selected_account,
                    speed_mode=speed_mode,
                )
                if login else
                RunConfig(
                    int(self.start_entry.text().strip()),
                    int(self.count_entry.text().strip()),
                    timeout,
                    account_type=self.selected_account,
                    speed_mode=speed_mode,
                )
            )
            cfg.validate()
        except ValueError as error:
            msg = str(error)
            show_error(
                self,
                '请检查输入',
                msg if msg and 'invalid literal' not in msg else '请填写有效的起始区号和创建数量。',
            )
            return

        self._save_settings()
        self.active = self.busy = True
        self.engine = None
        self.records.setRowCount(0)
        self.server_card.set_value('—' if login else str(cfg.start))
        self.completed_card.set_value('等待读取列表' if login else f'0 / {cfg.count}')
        self.skipped_card.set_value('0')
        self.progressbar.setRange(0, max(1, cfg.count))
        self.progressbar.setValue(0)
        self.status_dot.set_color(WARN)
        self.state_label.setText('正在连接并检查开始页面…')
        self.phase_label.setText('初始化中')
        self._set_pause_button_mode(resume=False)
        self._set_controls()

        hint = self.current_path
        emulator = self.selected_emulator
        account_type = self.selected_account
        control, emit = self._worker_context()

        def work():
            try:
                if not _can_reuse_device(self.device, emulator, hint):
                    old_device, self.device = self.device, None
                    _safe_close(old_device)
                    new_device = Device.connect(hint, emulator=emulator, check=control.check)
                    if self.closing or control.stopped.is_set():
                        _safe_close(new_device)
                        control.check()
                    self.device = new_device
                control.check()
                if self.vision is None:
                    self.vision = Vision(account_type=account_type)
                else:
                    self.vision.account_type = account_type
                control.check()
                ob = self.vision.observe(self.device.capture(), detect_hand=False)
                control.check()
                emit('preview', ob.image)
                actual = account_channel(ob)
                if actual and actual != account_type:
                    raise RuntimeError(f'当前游戏为{ACCOUNTS[actual]}区，请将“游戏账号”改为{ACCOUNTS[actual]}后开始。')
                allowed = ('login', 'servers', 'main', 'auth') if login else ('login', 'auth')
                if ob.kind not in allowed:
                    raise RuntimeError(
                        f'当前为“{LABELS[ob.kind]}”。请先停在“开始游戏”页面'
                        + ('、我的服务器列表或木叶主界面。' if login else '。')
                    )
                if self.closing:
                    return
                emit('connected', _format_connection_status(self.device))
                self.engine = (LoginEngine if login else Engine)(
                    self.device, self.vision, cfg, emit, control, initial_ob=ob
                )
                control.check()
                emit('running', None)
                self.engine.run()
            except Stopped:
                emit('stopped', {})
            except Exception as error:
                emit('fatal', str(error))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def pause(self):
        if not self.engine or not self.active:
            return
        if self.pause_button.text() == '暂停':
            self.engine.control.pause()
            self.status_dot.set_color(WARN)
            self.state_label.setText('已暂停 · 正在执行的单次动作结束后停止')
            self._set_pause_button_mode(resume=True)
        else:
            self.engine.control.resume()
            self.status_dot.set_color(ACCENT)
            self.state_label.setText('运行中')
            self._set_pause_button_mode(resume=False)

    def stop(self):
        if self.engine:
            self.engine.control.stop()
            self._close_selection()
            self.status_dot.set_color(WARN)
            self.state_label.setText('正在停止…')
            self.pause_button.setEnabled(False)
            self.stop_button.setEnabled(False)

    def _close_selection(self):
        self._close_auth_window()
        if self.selection_window is not None:
            win = self.selection_window
            self.selection_window = None
            win.dismiss_silently()

    def _close_auth_window(self, session=None):
        if session is not None and session is not self.auth_session:
            return
        if self.auth_window is not None:
            win = self.auth_window
            self.auth_window = None
            win.dismiss_silently()
        self.auth_session = None

    def _choose_auth(self, session):
        if self.closing:
            session.control.stop()
            return
        if session.control.stopped.is_set() or not getattr(session, 'waiting', True):
            return
        if session.owner is not None and session.owner is not self.engine:
            return
        self._close_auth_window()
        self.auth_session = session
        generation = getattr(session, 'generation', None)

        def on_confirm(key):
            if not session.control.running.is_set():
                self.status_dot.set_color(WARN)
                self.state_label.setText('已暂停 · 点击“继续”后可确认登录入口')
                return False
            accepted = session.submit(key) if generation is None else session.submit(key, generation)
            if accepted:
                self.auth_window = None
                self.status_dot.set_color(ACCENT)
                self.state_label.setText('正在勾选协议并选择登录入口…')
                return True
            return False

        def on_cancel():
            session.control.stop()
            self._close_auth_window(session)

        win = self.auth_window = AuthDialog(self, on_confirm, on_cancel)
        win.show()
        self.status_dot.set_color(WARN)
        self.state_label.setText('等待选择登录入口 · 尚未操作游戏')

    def _choose_login_start(self, data):
        engine, servers = data['engine'], data['servers']
        if (
            engine is not self.engine
            or not self.active
            or self.closing
            or engine.control.stopped.is_set()
        ):
            return
        self._close_selection()

        def on_confirm(index):
            if engine is self.engine and engine.submit_start(index):
                self.selection_window = None
                running = engine.control.running.is_set()
                self.status_dot.set_color(ACCENT if running else WARN)
                self.state_label.setText('运行中' if running else '已选择起始区服 · 点击“继续”恢复')
                return True
            return False

        def on_cancel():
            self.selection_window = None
            if engine is self.engine:
                self.stop()

        win = self.selection_window = LoginStartDialog(self, servers, on_confirm, on_cancel)
        win.show()
        self.status_dot.set_color(WARN)
        self.state_label.setText('扫描完成 · 等待选择起始区服（关闭选择窗口将停止任务）')

    def _notice(self, show, title, message, fault=False):
        run_id = self.run_id

        def display():
            if self.closing or self.run_id != run_id:
                return
            if fault and (
                not self.worker_control
                or self.worker_control.stopped.is_set()
                or self.worker_control.running.is_set()
            ):
                return
            show(self, title, message)

        QTimer.singleShot(0, display)

    def poll(self):
        if self.closing:
            return
        while True:
            try:
                kind, data, *source = self.events.get_nowait()
            except queue.Empty:
                break
            if self.closing or (source and source[0] != self.run_id):
                if kind == 'choose_auth':
                    data.control.stop()
                continue
            try:
                self._handle_event(kind, data)
            except Exception:
                logging.exception('界面事件处理失败 %s', kind)

    def _handle_event(self, kind, data):
        if kind == 'log':
            self.logbox.appendPlainText(str(data))
            bar = self.logbox.verticalScrollBar()
            bar.setValue(bar.maximum())
        elif kind == 'preview':
            self.preview.set_bgr_frame(data)
        elif kind == 'page':
            self.page_label.setText('当前页面：' + str(data))
        elif kind == 'connected':
            self.conn_dot.set_color(ACCENT)
            self.connection_label.setText(str(data))
            self._update_dev_head_wrap()
        elif kind == 'detected':
            self.busy = False
            self.status_dot.set_color(ACCENT)
            self.state_label.setText('连接正常 · ' + str(data))
            self._set_controls()
        elif kind == 'detect_error':
            self.busy = False
            self.conn_dot.set_color(DANGER)
            self.status_dot.set_color(DANGER)
            self.state_label.setText('连接检测失败')
            self._set_controls()
            self._notice(show_error, '连接检测失败', str(data))
        elif kind == 'running':
            self.busy = False
            self.status_dot.set_color(ACCENT)
            self.state_label.setText('运行中')
            self._set_controls()
        elif kind == 'choose_login_start':
            self._choose_login_start(data)
        elif kind == 'choose_auth':
            self._choose_auth(data)
        elif kind == 'auth_closed':
            self._close_auth_window(data)
        elif kind == 'auth_hidden':
            if data is self.auth_session and self.auth_window is not None:
                win = self.auth_window
                self.auth_window = None
                win.dismiss_silently()
        elif kind == 'auth_status':
            self.state_label.setText(str(data))
        elif kind == 'auth_account':
            self.selected_account = data
            self.account_switch.set_value(data, emit=False)
            self._save_settings()
        elif kind == 'auth_cancelled':
            self._close_auth_window()
            self.busy = False
            self.status_dot.set_color(MUTED)
            self.state_label.setText('已取消登录选择')
            self._set_controls()
        elif kind == 'progress':
            self.server_card.set_value(str(data['server']))
            self.completed_card.set_value(
                f"已扫描 {data['scanned']} 区"
                if data.get('scanned') is not None
                else f"{data['completed']} / {data['target']}"
            )
            self.skipped_card.set_value(str(data['skipped']))
            self.progressbar.setMaximum(max(1, data['target']))
            self.progressbar.setValue(min(data['completed'], max(1, data['target'])))
            self.phase_label.setText(str(data['phase']))
            self.last_directory = Path(data['directory'])
        elif kind == 'record':
            row = self.records.rowCount()
            self.records.insertRow(row)
            done = '完成' in str(data['result'])
            color = QColor(ACCENT if done else MUTED)
            for col, key in enumerate(('server', 'result', 'time')):
                item = QTableWidgetItem(str(data[key]))
                if col == 1:
                    item.setForeground(QBrush(color))
                elif col == 2:
                    item.setForeground(QBrush(QColor(MUTED)))
                self.records.setItem(row, col, item)
            self.records.scrollToBottom()
        elif kind == 'fault':
            if not self.worker_control or self.worker_control.stopped.is_set() or self.worker_control.running.is_set():
                return
            self.status_dot.set_color(WARN)
            self.state_label.setText('异常暂停 · 等待处理')
            self._set_pause_button_mode(resume=True)
            self._notice(
                show_error,
                '任务已暂停',
                f"区服：{data['server']}\n步骤：{data['phase']}\n已完成：{data['completed']} / {data['target']}\n\n"
                f"{data['reason']}\n\n请处理后关闭提示，点击主窗口的“继续”。\n异常画面：{data['screenshot']}",
                fault=True,
            )
        elif kind in ('done', 'stopped', 'fatal', 'reselect_server'):
            self._close_selection()
            self.active = self.busy = False
            self._set_pause_button_mode(resume=False)
            self._set_controls()
            if kind == 'done':
                login = data.get('mode') == 'login'
                self.status_dot.set_color(ACCENT)
                self.state_label.setText(
                    f"换区登录完成 · 共 {data['completed']} 个区服"
                    if login else
                    f"任务完成 · 新建 {data['completed']} 个，跳过 {data['skipped']} 个"
                )
                self.phase_label.setText('已完成')
                summary = (
                    f"已遍历 {data['completed']} 个区服并返回登录页面。"
                    if login else
                    f"已完成 {data['completed']} 个新区角色。\n跳过已有角色 {data['skipped']} 个。"
                )
                self._notice(
                    show_info,
                    '任务完成',
                    summary + '\n' + ('\n'.join(data.get('write_errors', [])) or '结果已保存至运行记录。'),
                )
            elif kind == 'stopped':
                self.status_dot.set_color(MUTED)
                self.state_label.setText(
                    '已停止 · 部分记录未能保存，请查看日志'
                    if data.get('write_errors')
                    else '已停止 · 记录已保存'
                )
            elif kind == 'reselect_server':
                self.status_dot.set_color(WARN)
                self.state_label.setText(
                    f"已停止 · 连续跳过 {data.get('consecutive', 10)} 个已满区服，请重新选择区号"
                )
                self.phase_label.setText('等待重新选区')
                self._notice(
                    show_warning,
                    '请重新选择区号创建',
                    str(data.get('reason', '已连续跳过多个注册已满区服，请重新选择起始区号后再开始创建。')),
                )
                if self.mode_switch.value() == 'create':
                    self.start_entry.setFocus()
                    self.start_entry.selectAll()
            else:
                self.status_dot.set_color(DANGER)
                self.state_label.setText('已停止 · 请查看异常信息')
                self._notice(show_error, '无法继续', str(data))

    def _release_resources(self):
        device, self.device = self.device, None
        vision, self.vision = self.vision, None
        _safe_close(device)
        _safe_close(vision)

    def closeEvent(self, event):
        if self._force_close:
            self.poll_timer.stop()
            self._close_timer.stop()
            self._close_selection()
            if self.sponsor_window is not None:
                self.sponsor_window.close()
                self.sponsor_window = None
            self._release_resources()
            event.accept()
            return
        if self.closing:
            event.ignore()
            return
        if self._worker_busy():
            if not ask_yes_no(self, '关闭助手', '当前任务仍在运行或连接中。停止任务并关闭助手？'):
                event.ignore()
                return
            self.closing = True
            self.close_deadline = time.monotonic() + 8
            self.poll_timer.stop()
            if self.worker_control:
                self.worker_control.stop()
            if self.engine:
                self.engine.control.stop()
            if self.auth_session:
                self.auth_session.control.stop()
            self._close_selection()
            if self.sponsor_window is not None:
                self.sponsor_window.close()
                self.sponsor_window = None
            self.hide()
            self._close_timer.start()
            event.ignore()
            return
        self.closing = True
        self.poll_timer.stop()
        self._close_timer.stop()
        self._close_selection()
        if self.sponsor_window is not None:
            self.sponsor_window.close()
            self.sponsor_window = None
        self._release_resources()
        event.accept()

    def _wait_close(self):
        if self.worker and self.worker.is_alive() and time.monotonic() < self.close_deadline:
            return
        self._close_timer.stop()
        self._force_close = True
        self.close()


def launch():
    configure_high_dpi()
    qt_app = QApplication.instance() or QApplication(sys.argv)
    qt_app.setStyle('Fusion')
    try:
        window = App()
    except OSError as error:
        show_error(None, '无法启动好友召回助手', f'无法打开运行目录或程序文件：{error}')
        return
    window.show()
    qt_app.exec()
