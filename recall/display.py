"""Desktop layout and game viewport geometry are independent of monitor inches."""
from dataclasses import dataclass
import sys

import cv2
import numpy as np


@dataclass(frozen=True)
class ScreenWorkArea:
    """Usable screen work area in Qt logical pixels (excluding taskbar/docks)."""

    left: int
    top: int
    width: int
    height: int
    dpr: float = 1.0

    @property
    def right(self):
        return self.left + self.width

    @property
    def bottom(self):
        return self.top + self.height


@dataclass(frozen=True)
class WindowGeometry:
    """Clamped initial and minimum geometry in Qt logical pixels."""

    x: int
    y: int
    width: int
    height: int
    min_width: int
    min_height: int


def configure_high_dpi():
    """Enable crisp fractional HiDPI scaling (125%/150%/175%) before QApplication starts."""
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
    except ImportError:
        return False
    if QApplication.instance() is not None:
        return False
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    return True


def window_size(work_width, work_height, dpi=96):
    scale = max(.75, dpi / 96)
    available_w = max(1, work_width - 40)
    available_h = max(1, work_height - 72)
    return min(round(1120 * scale), available_w), min(round(850 * scale), available_h)


def _monitor_dpi(monitor_handle, hwnd=None):
    """Best-effort effective DPI for the target window or monitor on Windows."""
    import ctypes
    from ctypes import wintypes

    user = ctypes.windll.user32
    if hwnd:
        try:
            user.GetDpiForWindow.argtypes = [wintypes.HWND]
            user.GetDpiForWindow.restype = wintypes.UINT
            dpi = int(user.GetDpiForWindow(hwnd) or 0)
            if dpi > 0:
                return dpi
        except (AttributeError, OSError):
            pass
    try:
        shcore = ctypes.windll.shcore
        dpi_x = wintypes.UINT()
        dpi_y = wintypes.UINT()
        # MDT_EFFECTIVE_DPI = 0
        if shcore.GetDpiForMonitor(monitor_handle, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
            if dpi_x.value > 0:
                return int(dpi_x.value)
    except (AttributeError, OSError):
        pass
    if not hwnd:
        try:
            user.GetDpiForWindow.argtypes = [wintypes.HWND]
            user.GetDpiForWindow.restype = wintypes.UINT
            dpi = int(user.GetDpiForWindow(user.GetForegroundWindow()) or 0)
            if dpi > 0:
                return dpi
        except (AttributeError, OSError):
            pass
    return 96


def desktop_metrics(window=None):
    try:
        import ctypes
        from ctypes import wintypes
        user = ctypes.windll.user32

        class MonitorInfo(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('monitor', wintypes.RECT),
                        ('work', wintypes.RECT), ('flags', wintypes.DWORD)]

        user.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user.MonitorFromWindow.restype = wintypes.HANDLE
        user.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        user.GetForegroundWindow.restype = wintypes.HWND
        hwnd = window or user.GetForegroundWindow()
        handle = user.MonitorFromWindow(hwnd, 2)
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        if not user.GetMonitorInfoW(handle, ctypes.byref(info)):
            raise OSError('monitor unavailable')
        dpi = _monitor_dpi(handle, window)
        r = info.work
        return r.left, r.top, r.right - r.left, r.bottom - r.top, dpi
    except (OSError, AttributeError, ImportError):
        return 0, 0, 1280, 720, 96


_ORIG_DESKTOP_METRICS = desktop_metrics


def _work_area_from_metrics(metrics):
    left, top, work_w, work_h, dpi = metrics
    scale = max(0.75, float(dpi or 96) / 96.0)
    return ScreenWorkArea(
        left=round(left / scale),
        top=round(top / scale),
        width=max(160, round(work_w / scale)),
        height=max(140, round(work_h / scale)),
        dpr=scale,
    )


def _find_patched_metrics(metrics_fn=None):
    if metrics_fn is not None and metrics_fn is not _ORIG_DESKTOP_METRICS:
        return metrics_fn
    if desktop_metrics is not _ORIG_DESKTOP_METRICS:
        return desktop_metrics
    for mod_name in ('recall.ui', 'recall.ui_dialogs'):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            fn = getattr(mod, 'desktop_metrics', _ORIG_DESKTOP_METRICS)
            if fn is not _ORIG_DESKTOP_METRICS:
                return fn
    return None


def resolve_work_area(widget=None, *, metrics_fn=None):
    """Return usable screen work area in Qt logical coordinates.

    Uses Qt's QScreen.availableGeometry() at runtime for accurate multi-monitor
    and mixed-DPI geometry, while honoring monkeypatched `desktop_metrics`
    functions in automated tests.
    """
    patched = _find_patched_metrics(metrics_fn)
    if patched is not None:
        return _work_area_from_metrics(patched())

    try:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
    except ImportError:
        QApplication = None
        Qt = None

    if QApplication is not None and QApplication.instance() is not None:
        screen = None
        if widget is not None:
            win = widget.window()
            if win is not None:
                if win.isVisible():
                    screen = QApplication.screenAt(win.frameGeometry().center())
                if screen is None:
                    screen = win.screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is not None:
            rect = screen.availableGeometry()
            if rect.isValid() and rect.width() > 0 and rect.height() > 0:
                dpr = max(0.75, float(screen.devicePixelRatio() or 1.0))
                return ScreenWorkArea(
                    left=rect.x(),
                    top=rect.y(),
                    width=max(160, rect.width()),
                    height=max(140, rect.height()),
                    dpr=dpr,
                )

    hwnd = None
    if widget is not None and Qt is not None:
        win = widget.window()
        if win is not None and win.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            try:
                hwnd = int(win.winId())
            except Exception:
                hwnd = None
    return _work_area_from_metrics(desktop_metrics(hwnd))


def available_client_size(work_area, *, margin_x=24, margin_y=36, floor_w=180, floor_h=140):
    """Return max client (width, height) that fits inside work_area including window chrome."""
    pad_x = min(margin_x, max(0, work_area.width - floor_w))
    pad_y = min(margin_y, max(0, work_area.height - floor_h))
    return max(1, work_area.width - pad_x), max(1, work_area.height - pad_y)


def compute_window_geometry(
    widget=None,
    *,
    ideal_width=1160,
    ideal_height=710,
    max_width=1360,
    max_height=840,
    min_width=380,
    min_height=340,
    margin_x=24,
    margin_y=38,
    work_area=None,
    metrics_fn=None,
):
    """Compute centered, screen-clamped initial & minimum geometry for the main window."""
    work = work_area or resolve_work_area(widget, metrics_fn=metrics_fn)
    avail_w, avail_h = available_client_size(
        work, margin_x=margin_x, margin_y=margin_y, floor_w=200, floor_h=160
    )

    # Gently expand on spacious high-resolution logical desktops (2K/4K at 100-150%)
    # while keeping 1080p / standard desktops at the classic 1160x710 proportion.
    desired_w = int(ideal_width)
    desired_h = int(ideal_height)
    if work.width >= 2200 and work.height >= 1200:
        desired_w = min(int(max_width), max(desired_w, round(work.width * 0.50)))
        desired_h = min(int(max_height), max(desired_h, round(work.height * 0.56)))

    target_w = max(1, min(desired_w, avail_w))
    target_h = max(1, min(desired_h, avail_h))
    safe_min_w = max(1, min(int(min_width), target_w))
    safe_min_h = max(1, min(int(min_height), target_h))

    frame_pad_x = max(0, work.width - avail_w)
    frame_pad_y = max(0, work.height - avail_h)
    x = work.left + max(0, (work.width - (target_w + frame_pad_x // 2)) // 2)
    y = work.top + max(0, (work.height - (target_h + frame_pad_y)) // 2)
    max_x = work.left + max(0, work.width - target_w)
    max_y = work.top + max(0, work.height - target_h - min(frame_pad_y, 32))
    x = max(work.left, min(x, max_x))
    y = max(work.top, min(y, max_y))

    return WindowGeometry(
        x=x,
        y=y,
        width=target_w,
        height=target_h,
        min_width=safe_min_w,
        min_height=safe_min_h,
    )


def compute_dialog_geometry(
    parent=None,
    *,
    ideal_width,
    ideal_height,
    min_width=240,
    min_height=180,
    margin_x=28,
    margin_y=44,
    work_area=None,
    metrics_fn=None,
):
    """Compute parent-centered, screen-clamped geometry for resizable dialogs."""
    work = work_area or resolve_work_area(parent, metrics_fn=metrics_fn)
    avail_w, avail_h = available_client_size(
        work, margin_x=margin_x, margin_y=margin_y, floor_w=180, floor_h=140
    )

    target_w = max(1, min(int(ideal_width), avail_w))
    target_h = max(1, min(int(ideal_height), avail_h))
    safe_min_w = max(1, min(int(min_width), target_w))
    safe_min_h = max(1, min(int(min_height), target_h))

    frame_pad_y = max(0, work.height - avail_h)
    if parent is not None and parent.isVisible():
        geo = parent.frameGeometry()
        cx = geo.x() + (geo.width() - target_w) // 2
        cy = geo.y() + (geo.height() - target_h) // 2
    else:
        cx = work.left + (work.width - target_w) // 2
        cy = work.top + max(0, (work.height - (target_h + frame_pad_y)) // 2)

    max_x = work.left + max(0, work.width - target_w)
    max_y = work.top + max(0, work.height - target_h - min(frame_pad_y, 32))
    x = max(work.left, min(cx, max_x))
    y = max(work.top, min(cy, max_y))

    return WindowGeometry(
        x=x,
        y=y,
        width=target_w,
        height=target_h,
        min_width=safe_min_w,
        min_height=safe_min_h,
    )


@dataclass(frozen=True)
class Viewport:
    left: int
    top: int
    width: int
    height: int

    def xy(self, x, y):
        a = self.left + round(x * self.width / 1280)
        b = self.top + round(y * self.height / 720)
        return (max(self.left, min(self.left+self.width-1, a)),
                max(self.top, min(self.top+self.height-1, b)))

    def normalize(self, image):
        crop = image[self.top:self.top+self.height, self.left:self.left+self.width]
        method = cv2.INTER_AREA if self.width >= 1280 else cv2.INTER_LINEAR
        return cv2.resize(crop, (1280, 720), interpolation=method)


def game_viewport(image):
    """Accept full-frame 16:9 or a verifiable centered 16:9 picture with black bars.

    Never stretch an unknown game layout: side-anchored controls do not scale
    like center-anchored controls when a game's aspect ratio changes.
    """
    h, w = image.shape[:2]
    if w <= h:
        raise ValueError('请切回横屏游戏。电脑屏幕可以为任意比例，游戏本身需横屏。')
    if abs(w / h - 16 / 9) < .015:
        return Viewport(0, 0, w, h)
    dark = np.max(image, axis=2) <= 12
    rows = np.flatnonzero(np.mean(dark, axis=1) < .995)
    cols = np.flatnonzero(np.mean(dark, axis=0) < .995)
    if not len(rows) or not len(cols):
        raise ValueError('画面全黑，暂时无法确定游戏区域，请等待游戏加载完成。')
    top,bottom = int(rows[0]),int(rows[-1])+1
    left,right = int(cols[0]),int(cols[-1])+1
    vw,vh = right-left,bottom-top
    if (abs(vw/vh-16/9) < .02 and abs(left-(w-right)) <= 6
            and abs(top-(h-bottom)) <= 6 and vw*vh >= w*h*.55):
        return Viewport(left, top, vw, vh)
    raise ValueError(f'当前游戏画面 {w}×{h} 未识别到 16:9 游戏区域。'
                     '无需更改电脑分辨率；请把模拟器内部分辨率设为 1280×720、1920×1080 等横屏比例。')
