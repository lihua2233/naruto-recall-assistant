"""Option A: Fluent Dark Workbench theme, SVG icons, and custom PySide6 widgets."""
import ctypes
from ctypes import wintypes
import sys

import cv2
import numpy as np
from PySide6.QtCore import QByteArray, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from .display import resolve_work_area

# Color tokens matching Option A (Fluent Dark Workbench)
BG = '#0B101B'
CARD = '#131C2E'
CARD_ALT = '#162136'
CARD_ACCENT = '#122C2F'
BORDER = '#22304A'
BORDER_STRONG = '#2D4163'
BORDER_ACCENT = '#21544F'
INPUT_BG = '#1A253B'
PREVIEW_BG = '#080D17'
TEXT = '#EDF3FA'
TEXT_SOFT = '#C5D3E6'
MUTED = '#8598B3'
ACCENT = '#2EE5B5'
ACCENT_LIGHT = '#72F3D2'
ACCENT_TEXT = '#071F1A'
SECONDARY_BTN = '#28456E'
SECONDARY_BTN_HOVER = '#33578A'
WARN = '#F5B942'
DANGER = '#F06565'

FONT_FAMILY = 'Microsoft YaHei UI'


def apply_dark_titlebar(widget):
    """Blend native Windows 10/11 caption bar with the dark #0B101B canvas."""
    if sys.platform != 'win32':
        return
    try:
        hwnd = wintypes.HWND(int(widget.winId()))
        dwm = ctypes.windll.dwmapi
        fn = dwm.DwmSetWindowAttribute
        fn.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        fn.restype = ctypes.c_long
        dark = ctypes.c_int(1)
        # Try Win10 2004+/Win11 (20) and legacy Win10 1903 (19).
        if fn(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark)) != 0:
            fn(hwnd, 19, ctypes.byref(dark), ctypes.sizeof(dark))
        # Windows 11 DWMWA_CAPTION_COLOR (35), DWMWA_BORDER_COLOR (34), DWMWA_TEXT_COLOR (36) in 0x00BBGGRR
        caption = ctypes.c_int(0x001B100B)  # #0B101B
        border = ctypes.c_int(0x004A3022)   # #22304A
        text = ctypes.c_int(0x00E6D3C5)     # #C5D3E6
        fn(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))
        fn(hwnd, 34, ctypes.byref(border), ctypes.sizeof(border))
        fn(hwnd, 36, ctypes.byref(text), ctypes.sizeof(text))
    except Exception:
        pass


_ICONS = {
    'logo': """
        <svg viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg">
          <defs>
            <linearGradient id="g" x1="4" y1="3" x2="28" y2="29" gradientUnits="userSpaceOnUse">
              <stop offset="0%" stop-color="#6BF3CE"/>
              <stop offset="100%" stop-color="#19B990"/>
            </linearGradient>
          </defs>
          <path d="M16 2.8L27.2 9.2V22.8L16 29.2L4.8 22.8V9.2L16 2.8Z"
                fill="#0F2828" stroke="url(#g)" stroke-width="2.2" stroke-linejoin="round"/>
          <path d="M16 8.2L22.5 12V20L16 23.8L9.5 20V12L16 8.2Z"
                stroke="#2EE5B5" stroke-width="1.6" stroke-linejoin="round" opacity="0.85"/>
          <circle cx="16" cy="16" r="2.7" fill="#6BF3CE"/>
        </svg>
    """,
    'monitor_scan': """
        <svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.9"
             stroke-linecap="round" stroke-linejoin="round" xmlns="http://www.w3.org/2000/svg">
          <rect x="3" y="4" width="18" height="12" rx="2.2"/>
          <path d="M8 20h8M12 16v4"/>
          <path d="M7.5 10h2.5l1.5-2.5L13.5 12l1.5-2h1.5"/>
        </svg>
    """,
    'monitor_empty': """
        <svg viewBox="0 0 48 48" fill="none" stroke="{color}" stroke-width="2.6"
             stroke-linecap="round" stroke-linejoin="round" xmlns="http://www.w3.org/2000/svg">
          <rect x="6" y="8" width="36" height="24" rx="4"/>
          <path d="M17 40h14M24 32v8"/>
        </svg>
    """,
    'settings': """
        <svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.9"
             stroke-linecap="round" stroke-linejoin="round" xmlns="http://www.w3.org/2000/svg">
          <circle cx="12" cy="12" r="3"/>
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33
                   1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51
                   1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82
                   1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1
                   1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9
                   a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51
                   1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9
                   a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"/>
        </svg>
    """,
    'info': """
        <svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
          <circle cx="12" cy="12" r="9.5" fill="{color}"/>
          <path d="M12 10.6v5.2" stroke="#0B1F1E" stroke-width="2.2" stroke-linecap="round"/>
          <circle cx="12" cy="7.4" r="1.25" fill="#0B1F1E"/>
        </svg>
    """,
    'play': """
        <svg viewBox="0 0 24 24" fill="{color}" xmlns="http://www.w3.org/2000/svg">
          <path d="M7.5 5.2L19 12L7.5 18.8V5.2Z"/>
        </svg>
    """,
    'pause': """
        <svg viewBox="0 0 24 24" fill="{color}" xmlns="http://www.w3.org/2000/svg">
          <rect x="6.5" y="5" width="3.8" height="14" rx="1.2"/>
          <rect x="13.7" y="5" width="3.8" height="14" rx="1.2"/>
        </svg>
    """,
    'stop': """
        <svg viewBox="0 0 24 24" fill="{color}" xmlns="http://www.w3.org/2000/svg">
          <rect x="6" y="6" width="12" height="12" rx="2.2"/>
        </svg>
    """,
    'folder': """
        <svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.9"
             stroke-linecap="round" stroke-linejoin="round" xmlns="http://www.w3.org/2000/svg">
          <path d="M3 7a2 2 0 0 1 2-2h4.2l2 2.2H19a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"/>
        </svg>
    """,
    'coffee': """
        <svg viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.9"
             stroke-linecap="round" stroke-linejoin="round" xmlns="http://www.w3.org/2000/svg">
          <path d="M5 8h11v6.5a4.5 4.5 0 0 1-4.5 4.5h-2A4.5 4.5 0 0 1 5 14.5V8Z" fill="#E89D4A" fill-opacity="0.28"/>
          <path d="M16 9.5h2a2.5 2.5 0 0 1 0 5h-2"/>
          <path d="M4 21h13"/>
        </svg>
    """,
}


def svg_pixmap(name, color=TEXT, size=18):
    svg = _ICONS[name].format(color=color)
    renderer = QSvgRenderer(QByteArray(svg.encode('utf-8')))
    scale = 3
    pm = QPixmap(size * scale, size * scale)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size * scale, size * scale))
    painter.end()
    pm.setDevicePixelRatio(scale)
    return pm


def svg_icon(name, color=TEXT, size=16):
    return QIcon(svg_pixmap(name, color=color, size=size))


def repolish(widget):
    """Re-apply QSS rules after dynamic property or objectName changes."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.updateGeometry()
    widget.update()


_repolish_widget = repolish


def set_compact(widget, compact):
    """Toggle responsive compact styling on any Qt or custom widget."""
    compact = bool(compact)
    custom = getattr(widget, 'set_compact', None)
    if callable(custom):
        custom(compact)
        return True
    if bool(widget.property('compact')) == compact:
        return False
    widget.setProperty('compact', compact)
    repolish(widget)
    return True


class FlowLayout(QLayout):
    """Responsive wrapping layout that flows child widgets onto new rows as width shrinks."""

    def __init__(self, parent=None, *, margin=0, h_spacing=-1, v_spacing=-1):
        super().__init__(parent)
        self._items = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        if margin is not None:
            self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self):
        while self._items:
            self.takeAt(0)

    def addItem(self, item):
        self._items.append(item)

    def horizontalSpacing(self):
        if self._h_space >= 0:
            return self._h_space
        return self._smart_spacing(QStyle.PixelMetric.PM_LayoutHorizontalSpacing)

    def verticalSpacing(self):
        if self._v_space >= 0:
            return self._v_space
        return self._smart_spacing(QStyle.PixelMetric.PM_LayoutVerticalSpacing)

    def setHorizontalSpacing(self, spacing):
        self._h_space = int(spacing)
        self.invalidate()

    def setVerticalSpacing(self, spacing):
        self._v_space = int(spacing)
        self.invalidate()

    def setSpacing(self, spacing):
        self._h_space = int(spacing)
        self._v_space = int(spacing)
        super().setSpacing(spacing)
        self.invalidate()

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def clear(self):
        while self._items:
            self.takeAt(0)

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):
        margins = self.contentsMargins()
        h_space = self.horizontalSpacing()
        total_w = 0
        max_h = 0
        visible = 0
        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            hint = item.sizeHint()
            if visible > 0:
                total_w += h_space
            total_w += hint.width()
            max_h = max(max_h, hint.height())
            visible += 1
        return QSize(
            total_w + margins.left() + margins.right(),
            max_h + margins.top() + margins.bottom(),
        )

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect, *, test_only):
        left, top, right, bottom = self.getContentsMargins()
        effective = rect.adjusted(+left, +top, -right, -bottom)
        x = effective.x()
        y = effective.y()
        line_height = 0
        has_row_item = False
        default_h = self.horizontalSpacing()
        default_v = self.verticalSpacing()

        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            space_x = default_h
            space_y = default_v
            if widget is not None:
                style = widget.style()
                if space_x == -1:
                    space_x = style.layoutSpacing(
                        QSizePolicy.ControlType.PushButton,
                        QSizePolicy.ControlType.PushButton,
                        Qt.Orientation.Horizontal,
                    )
                if space_y == -1:
                    space_y = style.layoutSpacing(
                        QSizePolicy.ControlType.PushButton,
                        QSizePolicy.ControlType.PushButton,
                        Qt.Orientation.Vertical,
                    )
            space_x = max(0, space_x)
            space_y = max(0, space_y)

            hint = item.sizeHint()
            item_w = min(hint.width(), max(1, effective.width())) if effective.width() > 0 else hint.width()
            item_h = hint.height()
            next_x = x + item_w + space_x
            if has_row_item and (x + item_w > effective.right() + 1) and line_height > 0:
                x = effective.x()
                y = y + line_height + space_y
                next_x = x + item_w + space_x
                line_height = 0

            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), QSize(item_w, item_h)))

            x = next_x
            line_height = max(line_height, item_h)
            has_row_item = True

        return y + line_height - rect.y() + bottom

    def _smart_spacing(self, pm):
        parent = self.parent()
        if parent is None:
            return -1
        if parent.isWidgetType():
            return parent.style().pixelMetric(pm, None, parent)
        return parent.spacing()


class ElidedLabel(QLabel):
    """Single-line label that elides gracefully instead of forcing parent layouts wider."""

    def __init__(
        self,
        text='',
        parent=None,
        *,
        min_width=0,
        elide_mode=Qt.TextElideMode.ElideRight,
        auto_tooltip=True,
    ):
        super().__init__(text, parent)
        self._min_width = max(0, int(min_width))
        self._elide_mode = elide_mode
        self._auto_tooltip = bool(auto_tooltip)
        self._custom_tooltip = ''
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def setToolTip(self, tip):
        self._custom_tooltip = tip or ''
        super().setToolTip(self._custom_tooltip)

    def setText(self, text):
        super().setText(text)
        self._sync_auto_tooltip()

    def _sync_auto_tooltip(self):
        if not self._auto_tooltip or self._custom_tooltip:
            return
        text = self.text()
        avail = self.contentsRect().width()
        is_elided = bool(text and avail > 0 and self.fontMetrics().horizontalAdvance(text) > avail)
        super().setToolTip(text if is_elided else '')

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_auto_tooltip()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_auto_tooltip()

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), self._min_width), hint.height())

    def paintEvent(self, event):
        rect = self.contentsRect()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        fm = self.fontMetrics()
        text = self.text()
        if not text or fm.horizontalAdvance(text) <= rect.width():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        elided = fm.elidedText(text, self._elide_mode, max(0, rect.width()))
        self.style().drawItemText(
            painter,
            rect,
            int(self.alignment()) | Qt.TextFlag.TextSingleLine,
            self.palette(),
            self.isEnabled(),
            elided,
            self.foregroundRole(),
        )
        painter.end()


class FluentComboBox(QComboBox):
    """QComboBox with a crisp vector chevron and translucent dark rounded popup."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._compact = False
        self.setItemDelegate(QStyledItemDelegate(self))
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(4)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._configure_popup()

    def set_compact(self, compact):
        compact = bool(compact)
        if compact == self._compact:
            return
        self._compact = compact
        self.setProperty('compact', compact)
        repolish(self)

    def sizeHint(self):
        base = super().sizeHint()
        fm = self.fontMetrics()
        longest = 0
        for i in range(self.count()):
            longest = max(longest, fm.horizontalAdvance(self.itemText(i)))
        # Account for left/right padding + vector chevron width.
        pad = 44 if self._compact else 54
        ideal_w = max(base.width(), min(260, max(108 if self._compact else 124, longest + pad)))
        return QSize(ideal_w, base.height())

    def minimumSizeHint(self):
        base = super().minimumSizeHint()
        return QSize(min(72, base.width()), base.height())

    def _configure_popup(self):
        view = self.view()
        view.setObjectName('ComboPopupView')
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setSpacing(2)
        view.viewport().setObjectName('TransparentHost')
        view.viewport().setAutoFillBackground(False)
        container = view.window()
        if container is not None and container is not self:
            container.setObjectName('ComboPopupContainer')
            container.setWindowFlags(
                container.windowFlags()
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.NoDropShadowWindowHint
            )
            container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            container.setAutoFillBackground(False)
            container.setStyleSheet(
                'QFrame#ComboPopupContainer, QWidget#ComboPopupContainer {'
                '  background: transparent; border: none;'
                '}'
            )

    def showPopup(self):
        self._configure_popup()
        work = resolve_work_area(self)
        max_popup_w = max(120, work.width - 16)
        desired_w = max(self.width(), min(320, self.sizeHint().width()))
        view = self.view()
        view.setMinimumWidth(min(desired_w, max_popup_w))
        super().showPopup()
        container = view.window()
        if container is not None and container is not self:
            bottom_left = self.mapToGlobal(self.rect().bottomLeft())
            top_left = self.mapToGlobal(self.rect().topLeft())
            screen = QApplication.screenAt(bottom_left) or self.screen() or QApplication.primaryScreen()
            if screen is not None:
                bounds = screen.availableGeometry()
                left_bound, top_bound = bounds.left() + 4, bounds.top() + 4
                right_bound, bottom_bound = bounds.right() - 4, bounds.bottom() - 4
            else:
                left_bound, top_bound = work.left + 4, work.top + 4
                right_bound, bottom_bound = work.right - 4, work.bottom - 4

            popup_w = container.width()
            popup_h = container.height()
            x = max(left_bound, min(bottom_left.x(), max(left_bound, right_bound - popup_w + 1)))
            below_y = bottom_left.y() + 4
            above_y = top_left.y() - popup_h - 4
            if below_y + popup_h <= bottom_bound + 1:
                y = below_y
            elif above_y >= top_bound:
                y = above_y
            else:
                y = max(top_bound, min(below_y, max(top_bound, bottom_bound - popup_h + 1)))
            container.move(x, y)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor('#9CB0CC' if self.isEnabled() else '#4A5B75')
        pen = QPen(color, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx = self.width() - (14 if self._compact else 16)
        cy = self.height() / 2.0
        path = QPainterPath()
        path.moveTo(QPointF(cx - 4.2, cy - 2.0))
        path.lineTo(QPointF(cx, cy + 2.4))
        path.lineTo(QPointF(cx + 4.2, cy - 2.0))
        painter.drawPath(path)
        painter.end()


class StatusDot(QWidget):
    """Crisp circular indicator with soft outer glow."""

    def __init__(self, color=MUTED, size=10, parent=None):
        super().__init__(parent)
        self._color = QColor(color)
        self.setFixedSize(size + 6, size + 6)

    def set_color(self, color):
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        glow = QColor(self._color)
        glow.setAlpha(60)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(QPointF(cx, cy), 6.5, 6.5)
        painter.setBrush(self._color)
        painter.drawEllipse(QPointF(cx, cy), 3.7, 3.7)
        painter.end()


class SegmentedSwitch(QFrame):
    """Modern pill segmented control for Mode Switcher and QQ/WeChat selector."""

    changed = Signal(str)

    def __init__(self, items, *, variant='mode', parent=None):
        super().__init__(parent)
        self.setObjectName('ModeSwitch' if variant == 'mode' else 'AccountSwitch')
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._layout = QHBoxLayout(self)
        pad = 4 if variant == 'mode' else 3
        self._layout.setContentsMargins(pad, pad, pad, pad)
        self._layout.setSpacing(4 if variant == 'mode' else 2)
        self._keys = []
        self._buttons = {}
        self._value = items[0][0]
        self._locked = False
        self._variant = variant
        self._compact = False
        self._expanding = False
        for key, label in items:
            btn = QPushButton(label, self)
            btn.setCheckable(True)
            btn.setMinimumWidth(0)
            btn.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setObjectName('ModeTabButton' if variant == 'mode' else 'AccountTabButton')
            btn.clicked.connect(lambda _checked=False, k=key: self._on_click(k))
            self._layout.addWidget(btn)
            self._keys.append(key)
            self._buttons[key] = btn
        self.set_value(items[0][0], emit=False)

    def set_expanding(self, expanding):
        """Allow the segmented pill to stretch evenly across full row width."""
        expanding = bool(expanding)
        if expanding == self._expanding:
            return
        self._expanding = expanding
        self._sync_policies()

    def _sync_policies(self):
        expand = self._expanding or (self._variant == 'mode' and self._compact)
        h_policy = QSizePolicy.Policy.Expanding if expand else QSizePolicy.Policy.Preferred
        self.setSizePolicy(h_policy, QSizePolicy.Policy.Fixed)
        for btn in self._buttons.values():
            btn.setSizePolicy(h_policy, QSizePolicy.Policy.Fixed)
        self.updateGeometry()

    def set_compact(self, compact):
        compact = bool(compact)
        if compact == self._compact:
            return
        self._compact = compact
        if self._variant == 'mode':
            pad = 3 if compact else 4
            self._layout.setContentsMargins(pad, pad, pad, pad)
            self._layout.setSpacing(3 if compact else 4)
        else:
            pad = 2 if compact else 3
            self._layout.setContentsMargins(pad, pad, pad, pad)
            self._layout.setSpacing(2)
        self.setProperty('compact', compact)
        repolish(self)
        for btn in self._buttons.values():
            btn.setProperty('compact', compact)
            repolish(btn)
        self._sync_policies()

    def _on_click(self, key):
        if self._locked:
            self._sync_checked()
            return
        if key == self._value:
            self._sync_checked()
            return
        self._value = key
        self._sync_checked()
        self.changed.emit(key)

    def _sync_checked(self):
        for key, btn in self._buttons.items():
            btn.setChecked(key == self._value)

    def value(self):
        return self._value

    def set_value(self, key, emit=False):
        if key not in self._buttons:
            return
        changed = key != self._value
        self._value = key
        self._sync_checked()
        if emit and changed:
            self.changed.emit(key)

    def set_locked(self, locked):
        self._locked = bool(locked)
        for key, btn in self._buttons.items():
            if self._variant == 'mode':
                btn.setEnabled(not locked or key == self._value)
            else:
                btn.setEnabled(not locked)

    def button(self, key):
        return self._buttons[key]


class MetricCard(QFrame):
    """Compact Option A telemetry KPI card."""

    def __init__(self, title, value, *, accent=False, parent=None):
        super().__init__(parent)
        self.setObjectName('MetricCardAccent' if accent else 'MetricCard')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setMinimumHeight(82)
        self._compact = False
        self._value_scale = ''
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(16, 12, 16, 12)
        self._layout.setSpacing(4)
        self.title_label = ElidedLabel(title, self, min_width=0)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setObjectName('MetricTitle')
        self.value_label = ElidedLabel(str(value), self, min_width=0)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.value_label.setObjectName('MetricValueAccent' if accent else 'MetricValue')
        self._layout.addWidget(self.title_label)
        self._layout.addWidget(self.value_label)

    def sizeHint(self):
        return QSize(96 if self._compact else 136, self.minimumHeight())

    def minimumSizeHint(self):
        return QSize(0, self.minimumHeight())

    def set_compact(self, compact):
        compact = bool(compact)
        if compact == self._compact:
            self._sync_value_scale()
            return
        self._compact = compact
        if compact:
            self.setMinimumHeight(66)
            self._layout.setContentsMargins(8, 8, 8, 8)
            self._layout.setSpacing(2)
        else:
            self.setMinimumHeight(82)
            self._layout.setContentsMargins(16, 12, 16, 12)
            self._layout.setSpacing(4)
        self.title_label.setProperty('compact', compact)
        self.value_label.setProperty('compact', compact)
        repolish(self.title_label)
        repolish(self.value_label)
        self._sync_value_scale()
        self.updateGeometry()

    def _text_width(self, text, px):
        font = QFont(FONT_FAMILY)
        font.setPixelSize(px)
        font.setBold(True)
        return QFontMetrics(font).horizontalAdvance(text)

    def _sync_value_scale(self):
        margins = self._layout.contentsMargins()
        avail = max(0, self.width() - margins.left() - margins.right() - 4)
        text = self.value_label.text()
        scale = ''
        if avail > 0 and text:
            if self._compact:
                if self._text_width(text, 18) > avail:
                    scale = 'tiny'
            else:
                if self._text_width(text, 22) > avail:
                    scale = 'tiny' if self._text_width(text, 18) > avail else 'medium'
        if scale != self._value_scale:
            self._value_scale = scale
            self.value_label.setProperty('scale', scale)
            self.value_label.setProperty('tiny', scale == 'tiny')
            repolish(self.value_label)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_value_scale()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_value_scale()

    def set_value(self, text):
        self.value_label.setText(str(text))
        self._sync_value_scale()


class PreviewWidget(QWidget):
    """16:9 dark live-game preview viewport with subtle dot-grid idle canvas."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = None
        self._frame_token = 0
        self._scaled_cache_key = None
        self._scaled_cache = None
        self._empty_icon_lg = svg_pixmap('monitor_empty', '#566882', 44)
        self._empty_icon_sm = svg_pixmap('monitor_empty', '#566882', 30)
        self._compact = False
        self._aspect_height = False
        self._aspect_min_h = 170
        self._aspect_max_h = 360
        self._base_min_h = 120
        self.setMinimumWidth(0)
        self.setMinimumHeight(self._base_min_h)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_compact(self, compact):
        compact = bool(compact)
        if compact == self._compact:
            return
        self._compact = compact
        if not self._aspect_height:
            self._base_min_h = 104 if compact else 120
            self.setMinimumHeight(self._base_min_h)
            self.updateGeometry()
        self.update()

    def set_aspect_height(self, enabled, *, min_height=170, max_height=360):
        """Enable 16:9 height-for-width sizing for stacked/scrollable narrow layouts."""
        enabled = bool(enabled)
        min_height = max(96, int(min_height))
        max_height = max(min_height, int(max_height))
        changed = (
            enabled != self._aspect_height
            or min_height != self._aspect_min_h
            or max_height != self._aspect_max_h
        )
        self._aspect_height = enabled
        self._aspect_min_h = min_height
        self._aspect_max_h = max_height
        if not changed:
            return
        if enabled:
            policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)
            self.setMinimumHeight(min_height)
        else:
            policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            policy.setHeightForWidth(False)
            self.setSizePolicy(policy)
            self.setMinimumHeight(self._base_min_h)
        self.updateGeometry()

    def hasHeightForWidth(self):
        return self._aspect_height

    def heightForWidth(self, width):
        if width <= 0:
            return self._aspect_min_h
        return max(self._aspect_min_h, min(self._aspect_max_h, round(width * 9 / 16)))

    def sizeHint(self):
        if self._aspect_height:
            w = self.width() if self.width() > 0 else 480
            return QSize(w, self.heightForWidth(w))
        return QSize(560, 315)

    def minimumSizeHint(self):
        return QSize(0, self._aspect_min_h if self._aspect_height else self._base_min_h)

    def set_bgr_frame(self, image):
        if image is None:
            self.clear()
            return
        rgb = np.ascontiguousarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        h, w, _ = rgb.shape
        qimg = QImage(rgb.data, w, h, w * 3, QImage.Format.Format_RGB888)
        self._pixmap = QPixmap.fromImage(qimg)
        self._frame_token += 1
        self._scaled_cache_key = None
        self._scaled_cache = None
        self.update()

    def clear(self):
        self._pixmap = None
        self._frame_token += 1
        self._scaled_cache_key = None
        self._scaled_cache = None
        self.update()

    def has_frame(self):
        return self._pixmap is not None

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        if w <= 1 or h <= 1:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        rect = QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))
        clip = QPainterPath()
        clip.addRoundedRect(rect, 10, 10)
        painter.setClipPath(clip)

        # Dark stage fill
        painter.fillRect(rect, QColor(PREVIEW_BG))

        if self._pixmap is None:
            # Subtle dot-grid texture matching Option A mockup
            dot_color = QColor('#1A263A')
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot_color)
            step = 18
            for y in range(12, h - 8, step):
                for x in range(12, w - 8, step):
                    painter.drawEllipse(QPointF(x, y), 1.0, 1.0)

            pad_x = 12 if w < 280 else 18
            text_w = max(1, w - pad_x * 2)
            font = QFont(FONT_FAMILY)
            font.setPointSizeF(9.0 if (h < 165 or w < 280) else 10.0)
            painter.setFont(font)
            fm = QFontMetrics(font)
            prompt = '点击「检测连接 / 识别画面」预览实时画面'
            flags = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap
            text_h = fm.boundingRect(QRect(0, 0, text_w, max(24, h)), flags, prompt).height() + 2

            if h >= 165:
                icon_pm, icon_size, gap = self._empty_icon_lg, 44, 12
            elif h >= 96:
                icon_pm, icon_size, gap = self._empty_icon_sm, 30, 8
            else:
                icon_pm, icon_size, gap = None, 0, 0

            block_h = (icon_size + gap if icon_pm is not None else 0) + text_h
            top_y = max(8, int((h - block_h) / 2.0))
            if icon_pm is not None:
                painter.drawPixmap(int((w - icon_size) / 2.0), top_y, icon_pm)
                text_y = top_y + icon_size + gap
            else:
                text_y = top_y
            painter.setPen(QColor('#7F93B0'))
            text_rect = QRect(pad_x, text_y, text_w, max(16, h - text_y - 6))
            painter.drawText(text_rect, flags, prompt)
        else:
            dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
            target_w = max(1, round(w * dpr))
            target_h = max(1, round(h * dpr))
            cache_key = (self._frame_token, target_w, target_h, dpr)
            if self._scaled_cache_key != cache_key or self._scaled_cache is None:
                scaled = self._pixmap.scaled(
                    target_w,
                    target_h,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                scaled.setDevicePixelRatio(dpr)
                self._scaled_cache_key = cache_key
                self._scaled_cache = scaled
            scaled = self._scaled_cache
            logical_w = scaled.width() / dpr
            logical_h = scaled.height() / dpr
            x = int(round((w - logical_w) / 2.0))
            y = int(round((h - logical_h) / 2.0))
            painter.drawPixmap(x, y, scaled)

        painter.setClipping(False)
        painter.setPen(QPen(QColor('#1E2C45'), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 10, 10)
        painter.end()


class _DarkMessageBox(QMessageBox):
    def showEvent(self, event):
        super().showEvent(event)
        apply_dark_titlebar(self)


def _message_box(parent, icon, title, text, buttons):
    box = _DarkMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(text)
    box.setIcon(icon)
    box.setStandardButtons(buttons)
    box.setStyleSheet(STYLESHEET)
    work = resolve_work_area(parent)
    max_w = max(260, min(560, work.width - 48))
    box.setMaximumWidth(max_w)
    for label in box.findChildren(QLabel):
        label.setWordWrap(True)
    apply_dark_titlebar(box)
    return box


def show_error(parent, title, text):
    box = _message_box(parent, QMessageBox.Icon.Critical, title, text, QMessageBox.StandardButton.Ok)
    box.button(QMessageBox.StandardButton.Ok).setText('知道了')
    box.exec()


def show_warning(parent, title, text):
    box = _message_box(parent, QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.Ok)
    box.button(QMessageBox.StandardButton.Ok).setText('知道了')
    box.exec()


def show_info(parent, title, text):
    box = _message_box(parent, QMessageBox.Icon.Information, title, text, QMessageBox.StandardButton.Ok)
    box.button(QMessageBox.StandardButton.Ok).setText('确定')
    box.exec()


def ask_yes_no(parent, title, text):
    box = _message_box(
        parent,
        QMessageBox.Icon.Question,
        title,
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
    )
    box.button(QMessageBox.StandardButton.Yes).setText('停止并关闭')
    box.button(QMessageBox.StandardButton.No).setText('取消')
    box.setDefaultButton(QMessageBox.StandardButton.No)
    return box.exec() == QMessageBox.StandardButton.Yes


STYLESHEET = f"""
QMainWindow, QDialog {{
    background-color: {BG};
    color: {TEXT};
    font-family: "{FONT_FAMILY}";
    font-size: 13px;
}}
QWidget {{
    color: {TEXT};
    font-family: "{FONT_FAMILY}";
}}
QLabel {{
    background: transparent;
}}
QLabel#BrandTitle {{
    font-size: 20px;
    font-weight: 700;
    color: {TEXT};
}}
QLabel#VersionPill {{
    background-color: #122E30;
    color: {ACCENT};
    border: 1px solid #1E5450;
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#MetaText {{
    color: {MUTED};
    font-size: 12px;
}}
QLabel#CardTitle {{
    font-size: 14px;
    font-weight: 700;
    color: {TEXT};
}}
QLabel#FieldLabel {{
    color: {TEXT_SOFT};
    font-size: 13px;
}}
QLabel#MutedLabel {{
    color: {MUTED};
    font-size: 12px;
}}
QLabel#StatusText {{
    color: {TEXT};
    font-size: 13px;
    font-weight: 600;
}}
QLabel#OrderPill {{
    background-color: #1A2740;
    color: {TEXT_SOFT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 10px;
    padding: 4px 14px;
    min-height: 18px;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#MetricTitle {{
    color: {MUTED};
    font-size: 12px;
    font-weight: 500;
}}
QLabel#MetricValue {{
    color: {TEXT};
    font-size: 22px;
    font-weight: 700;
}}
QLabel#MetricValueAccent {{
    color: {ACCENT};
    font-size: 22px;
    font-weight: 700;
}}
QLabel#NoteText {{
    color: #8CF0D5;
    font-size: 12px;
}}
QLabel#HintText {{
    color: #7A8FA9;
    font-size: 11.5px;
}}
QLabel#FooterText {{
    color: #6E829E;
    font-size: 12px;
}}
QLabel#SponsorSubtitle {{
    color: {ACCENT};
    font-size: 13px;
    font-weight: 600;
}}

/* Cards & Containers */
QFrame#Card, QFrame#WorkspaceCard {{
    background-color: {CARD};
    border: 1px solid {BORDER};
    border-radius: 14px;
}}
QFrame#MetricCard {{
    background-color: {CARD};
    border: 1px solid {BORDER};
    border-radius: 12px;
}}
QFrame#MetricCardAccent {{
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #183E3D, stop:1 #112A2E);
    border: 1px solid #215954;
    border-radius: 12px;
}}
QFrame#StatusStrip {{
    background-color: {CARD};
    border: 1px solid {BORDER};
    border-radius: 11px;
}}
QFrame#InfoBanner {{
    background-color: {CARD_ACCENT};
    border: 1px solid {BORDER_ACCENT};
    border-radius: 10px;
}}
QFrame#CardDivider {{
    background-color: #1E2C45;
    max-height: 1px;
    min-height: 1px;
}}

/* Mode & Account Segmented Switches */
QFrame#ModeSwitch {{
    background-color: #141E30;
    border: 1px solid {BORDER};
    border-radius: 19px;
}}
QPushButton#ModeTabButton {{
    background: transparent;
    color: {MUTED};
    border: 1px solid transparent;
    border-radius: 15px;
    padding: 6px 22px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#ModeTabButton:hover:!checked:enabled {{
    color: {TEXT};
    background: rgba(255, 255, 255, 0.05);
}}
QPushButton#ModeTabButton:checked {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2EE5B5, stop:1 #87F6D9);
    border: 1px solid #4AF0C5;
    border-radius: 15px;
    color: {ACCENT_TEXT};
}}
QPushButton#ModeTabButton:disabled {{
    color: #46566E;
}}

QFrame#AccountSwitch {{
    background-color: #0D1524;
    border: 1px solid {BORDER};
    border-radius: 16px;
}}
QPushButton#AccountTabButton {{
    background: transparent;
    color: {MUTED};
    border: 1px solid transparent;
    border-radius: 13px;
    padding: 4px 18px;
    font-size: 13px;
    font-weight: 600;
    min-width: 44px;
}}
QPushButton#AccountTabButton:hover:!checked:enabled {{
    color: {TEXT};
}}
QPushButton#AccountTabButton:checked {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2EE5B5, stop:1 #6AF2CE);
    border: 1px solid #4AF0C5;
    border-radius: 13px;
    color: {ACCENT_TEXT};
}}
QPushButton#AccountTabButton:disabled:!checked {{
    color: #46566E;
}}
QPushButton#AccountTabButton:disabled:checked {{
    background: #236B5D;
    border: 1px solid #2D8575;
    color: #A7DBD0;
}}

/* Inputs & Comboboxes */
QLineEdit {{
    background-color: {INPUT_BG};
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    padding: 7px 11px;
    font-size: 13px;
    selection-background-color: #25645C;
}}
QLineEdit:focus {{
    border: 1px solid {ACCENT};
}}
QLineEdit:disabled {{
    background-color: #111A2B;
    color: #546680;
    border-color: #1C2940;
}}

QComboBox {{
    background-color: {INPUT_BG};
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    padding: 6px 32px 6px 12px;
    font-size: 13px;
    min-height: 22px;
}}
QComboBox:hover:enabled {{
    border-color: #3D5782;
}}
QComboBox:focus {{
    border-color: {ACCENT};
}}
QComboBox:disabled {{
    background-color: #111A2B;
    color: #546680;
    border-color: #1C2940;
}}
QComboBox::drop-down {{
    border: none;
    width: 28px;
}}
QComboBox::down-arrow {{
    image: none;
}}
QComboBox QAbstractItemView, QAbstractItemView#ComboPopupView {{
    background-color: #162238;
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 10px;
    padding: 5px;
    selection-background-color: #193D42;
    selection-color: {ACCENT};
    outline: 0;
}}
QComboBox QAbstractItemView::item, QAbstractItemView#ComboPopupView::item {{
    min-height: 30px;
    padding: 4px 10px;
    border-radius: 6px;
    border: none;
    background: transparent;
    color: {TEXT};
}}
QComboBox QAbstractItemView::item:hover, QAbstractItemView#ComboPopupView::item:hover {{
    background-color: #213452;
    color: {TEXT};
}}
QComboBox QAbstractItemView::item:selected, QAbstractItemView#ComboPopupView::item:selected {{
    background-color: #193D42;
    color: {ACCENT};
}}

/* Buttons */
QPushButton#PrimaryButton {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2EE5B5, stop:1 #65F3CE);
    color: {ACCENT_TEXT};
    border: 1px solid #4AF0C5;
    border-radius: 10px;
    padding: 9px 18px;
    font-size: 14px;
    font-weight: 700;
}}
QPushButton#PrimaryButton:hover:enabled {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #49ECC1, stop:1 #86F8DA);
}}
QPushButton#PrimaryButton:pressed:enabled {{
    background: #22C79C;
}}
QPushButton#PrimaryButton:disabled {{
    background: #1C4542;
    border-color: #245753;
    color: #6B948E;
}}

QPushButton#DetectButton {{
    background-color: {SECONDARY_BTN};
    color: {TEXT};
    border: 1px solid #396094;
    border-radius: 9px;
    padding: 8px 12px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#DetectButton:hover:enabled {{
    background-color: {SECONDARY_BTN_HOVER};
    border-color: #4B7AB8;
}}
QPushButton#DetectButton:pressed:enabled {{
    background-color: #20395C;
}}
QPushButton#DetectButton:disabled {{
    background-color: #162235;
    color: #536682;
    border-color: #1F2D45;
}}

QPushButton#GhostButton {{
    background-color: #182338;
    color: {TEXT_SOFT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 9px;
    padding: 8px 14px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#GhostButton:hover:enabled {{
    background-color: #21304C;
    border-color: #3E5985;
    color: {TEXT};
}}
QPushButton#GhostButton:pressed:enabled {{
    background-color: #141E30;
}}
QPushButton#GhostButton:disabled {{
    background-color: #111929;
    color: #4B5D77;
    border-color: #1B273D;
}}

QPushButton#ResumeButton {{
    background-color: #173C3A;
    color: {ACCENT};
    border: 1px solid #266A61;
    border-radius: 9px;
    padding: 8px 14px;
    font-size: 13px;
    font-weight: 700;
}}
QPushButton#ResumeButton:hover:enabled {{
    background-color: #1D4E4B;
    border-color: {ACCENT};
}}

QPushButton#StopButton {{
    background-color: #182338;
    color: {TEXT_SOFT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 9px;
    padding: 8px 14px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#StopButton:hover:enabled {{
    background-color: #341E28;
    border-color: #7D3645;
    color: #FF9494;
}}
QPushButton#StopButton:disabled {{
    background-color: #111929;
    color: #4B5D77;
    border-color: #1B273D;
}}

QPushButton#SponsorButton {{
    background-color: #141E30;
    color: {TEXT_SOFT};
    border: 1px solid {BORDER};
    border-radius: 9px;
    padding: 5px 14px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#SponsorButton:hover {{
    background-color: #1D2B44;
    border-color: #3D557C;
    color: {TEXT};
}}

/* Underline Workspace Tabs */
QPushButton#StageTab {{
    background: transparent;
    color: {MUTED};
    border: none;
    border-bottom: 2.5px solid transparent;
    padding: 10px 18px 9px 18px;
    font-size: 13.5px;
    font-weight: 600;
}}
QPushButton#StageTab:hover:!checked {{
    color: {TEXT};
}}
QPushButton#StageTab:checked {{
    color: {ACCENT};
    border-bottom: 2.5px solid {ACCENT};
}}

/* Progressbar */
QProgressBar {{
    background-color: #1D2940;
    border: none;
    border-radius: 3px;
    min-height: 6px;
    max-height: 6px;
}}
QProgressBar::chunk {{
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #23C89E, stop:1 #58F2CB);
    border-radius: 3px;
}}

/* Table & Log Viewer */
QTableWidget {{
    background-color: {PREVIEW_BG};
    alternate-background-color: #0E1626;
    color: {TEXT};
    border: 1px solid #1E2C45;
    border-radius: 10px;
    gridline-color: #172338;
    selection-background-color: #1C3E44;
    selection-color: {TEXT};
    outline: none;
}}
QHeaderView::section {{
    background-color: #162236;
    color: {MUTED};
    border: none;
    border-bottom: 1px solid {BORDER};
    padding: 8px 10px;
    font-size: 12px;
    font-weight: 600;
}}
QTableWidget::item {{
    padding: 6px 10px;
    border: none;
}}

QPlainTextEdit#LogBox {{
    background-color: {PREVIEW_BG};
    color: #9FB2CC;
    border: 1px solid #1E2C45;
    border-radius: 10px;
    padding: 10px;
    font-family: "Consolas", "{FONT_FAMILY}";
    font-size: 12px;
    selection-background-color: #1C3E44;
}}

/* Auth choice cards */
QPushButton#AuthChoiceCard {{
    background-color: {INPUT_BG};
    color: {TEXT};
    border: 1.5px solid {BORDER_STRONG};
    border-radius: 11px;
    padding: 14px 16px;
    font-size: 14px;
    font-weight: 600;
    text-align: left;
}}
QPushButton#AuthChoiceCard:hover:!checked {{
    background-color: #21304C;
    border-color: #466594;
}}
QPushButton#AuthChoiceCard:checked {{
    background-color: #143638;
    border: 1.5px solid {ACCENT};
    color: {ACCENT};
}}

/* ScrollAreas & Slim Dark Scrollbars */
QWidget#TransparentHost {{
    background: transparent;
}}
QScrollArea, QScrollArea#PageScroll {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}

/* Compact responsive overrides (active on compact / narrow viewports) */
QLabel#BrandTitle[compact="true"] {{
    font-size: 17px;
}}
QLabel#CardTitle[compact="true"] {{
    font-size: 13px;
}}
QLabel#FieldLabel[compact="true"] {{
    font-size: 12.5px;
}}
QLabel#OrderPill[compact="true"] {{
    padding: 3px 10px;
    font-size: 11.5px;
}}
QLabel#SponsorSubtitle[compact="true"] {{
    font-size: 12px;
}}
QLabel#MetricTitle[compact="true"] {{
    font-size: 11px;
}}
QLabel#MetricValue[compact="true"], QLabel#MetricValueAccent[compact="true"],
QLabel#MetricValue[scale="medium"], QLabel#MetricValueAccent[scale="medium"] {{
    font-size: 18px;
}}
QLabel#MetricValue[tiny="true"], QLabel#MetricValueAccent[tiny="true"],
QLabel#MetricValue[scale="tiny"], QLabel#MetricValueAccent[scale="tiny"] {{
    font-size: 15px;
}}
QFrame#Card[compact="true"], QFrame#WorkspaceCard[compact="true"] {{
    border-radius: 12px;
}}
QLineEdit[compact="true"] {{
    padding: 5px 9px;
    font-size: 12.5px;
}}
QComboBox[compact="true"] {{
    padding: 5px 28px 5px 10px;
    font-size: 12.5px;
}}
QPushButton#ModeTabButton[compact="true"] {{
    padding: 6px 12px;
    font-size: 12.5px;
}}
QPushButton#AccountTabButton[compact="true"] {{
    padding: 4px 12px;
    min-width: 30px;
    font-size: 12.5px;
}}
QPushButton#StageTab[compact="true"] {{
    padding: 9px 11px 8px 11px;
    font-size: 13px;
}}
QPushButton#SponsorButton[compact="true"] {{
    padding: 4px 10px;
    font-size: 11.5px;
}}
QPushButton#PrimaryButton[compact="true"] {{
    padding: 7px 14px;
    font-size: 13px;
}}
QPushButton#DetectButton[compact="true"],
QPushButton#GhostButton[compact="true"],
QPushButton#StopButton[compact="true"],
QPushButton#ResumeButton[compact="true"] {{
    padding: 7px 10px;
    font-size: 12.5px;
}}
QPushButton#AuthChoiceCard[compact="true"] {{
    padding: 10px 12px;
    font-size: 13px;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 4px 1px 4px 1px;
}}
QScrollBar::handle:vertical {{
    background: #2A3B59;
    border-radius: 3px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: #3B547D;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 7px;
    margin: 1px 4px 1px 4px;
}}
QScrollBar::handle:horizontal {{
    background: #2A3B59;
    border-radius: 3px;
    min-width: 28px;
}}
QScrollBar::handle:horizontal:hover {{
    background: #3B547D;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
    width: 0px;
}}

/* MessageBox */
QMessageBox {{
    background-color: {BG};
}}
QMessageBox QLabel {{
    color: {TEXT};
    font-size: 13px;
}}
QMessageBox QPushButton {{
    background-color: #1D2B44;
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    padding: 6px 18px;
    min-width: 72px;
    font-weight: 600;
}}
QMessageBox QPushButton:hover {{
    background-color: #273A5C;
    border-color: {ACCENT};
}}
"""
