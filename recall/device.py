"""MuMu / 雷电连接与高速传输；所有坐标以游戏画面 1280×720 为基准。"""
from contextlib import nullcontext
import ctypes
from dataclasses import dataclass, field
from datetime import datetime
import json
import math
import os
from pathlib import Path
import queue
import re
import shlex
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import weakref
import cv2
import numpy as np
from .display import Viewport, game_viewport
from .paths import ensure_data

class DeviceError(RuntimeError):
    pass


class _ShellPipeError(DeviceError):
    """Internal marker for broken/timed-out persistent ADB shell pipes."""

    def __init__(self, message: str = '', *, retryable: bool = True, dispatched: bool = False):
        super().__init__(message)
        self.retryable = bool(retryable)
        self.dispatched = bool(dispatched)


GAME_PACKAGE = 'com.tencent.KiHan'
EMULATORS = {'mumu': 'MuMu 模拟器', 'ldplayer': '雷电模拟器'}
TRANSPORT_LABELS = {
    'mumu_ipc': 'MuMu 极速通道',
    'ld_opengl': '雷电极速截图',
    'raw': 'ADB 原始帧',
    'direct': 'ADB PNG',
    'file': 'ADB 文件传输',
}
_MAX_CAPTURE_DIM = 16384
_RGBA_8888 = 1
_IPC_TAP_DWELL = 0.02
_IPC_SWIPE_STEP_MS = 16
_IPC_SWIPE_HOLD = 0.015
_DLL_LOCK = threading.Lock()
_DLL_CACHE: dict[tuple[str, bool], object] = {}
_KERNEL32_VIRTUAL_QUERY = None


class _MemoryBasicInformation(ctypes.Structure):
    """Windows x64 MEMORY_BASIC_INFORMATION (48 bytes)."""

    _fields_ = [
        ('BaseAddress', ctypes.c_void_p),
        ('AllocationBase', ctypes.c_void_p),
        ('AllocationProtect', ctypes.c_uint32),
        ('PartitionId', ctypes.c_uint16),
        ('__pad', ctypes.c_uint16),
        ('RegionSize', ctypes.c_size_t),
        ('State', ctypes.c_uint32),
        ('Protect', ctypes.c_uint32),
        ('Type', ctypes.c_uint32),
    ]


def _get_virtual_query():
    global _KERNEL32_VIRTUAL_QUERY
    vq = _KERNEL32_VIRTUAL_QUERY
    if vq is not None:
        return vq
    with _DLL_LOCK:
        if _KERNEL32_VIRTUAL_QUERY is None:
            k32 = ctypes.WinDLL('kernel32')
            fn = k32.VirtualQuery
            fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MemoryBasicInformation), ctypes.c_size_t]
            fn.restype = ctypes.c_size_t
            _KERNEL32_VIRTUAL_QUERY = fn
        return _KERNEL32_VIRTUAL_QUERY


def _is_win64():
    return sys.platform == 'win32' and struct.calcsize('P') == 8


def _load_dll(path: Path, *, win_dll: bool = True):
    resolved = str(path.resolve())
    key = (resolved, win_dll)
    with _DLL_LOCK:
        cached = _DLL_CACHE.get(key)
        if cached is not None:
            return cached
        add_dir = getattr(os, 'add_dll_directory', None)
        ctx = add_dir(str(path.parent)) if add_dir is not None else nullcontext()
        with ctx:
            loader = ctypes.WinDLL if (win_dll and hasattr(ctypes, 'WinDLL')) else ctypes.CDLL
            dll = loader(resolved)
        _DLL_CACHE[key] = dll
        return dll


def _is_readable_region(ptr: int, size: int) -> bool:
    if not ptr or size <= 0:
        return False
    if sys.platform != 'win32':
        return True
    if not _is_win64():
        return False
    try:
        vq = _get_virtual_query()
        mbi = _MemoryBasicInformation()
        if not vq(ctypes.c_void_p(ptr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            return False
        mem_commit = 0x1000
        page_noaccess = 0x01
        page_guard = 0x100
        if mbi.State != mem_commit:
            return False
        if (mbi.Protect & page_noaccess) or (mbi.Protect & page_guard):
            return False
        base = int(mbi.BaseAddress or 0)
        available = base + int(mbi.RegionSize) - int(ptr)
        return available >= size
    except (OSError, AttributeError, ValueError, ctypes.ArgumentError):
        return False


def console_text(raw):
    try:
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return raw.decode('gb18030', 'replace')


def _ld_instance_entries(raw):
    items = []
    pattern = r'(\d+),(.*?),(\d+),(\d+),([01]),(-?\d+),(-?\d+)(?:,(\d+),(\d+),(\d+))?'
    for line in console_text(raw).splitlines():
        match = re.fullmatch(pattern, line.strip())
        if match and match[5] == '1':
            pid = int(match[6])
            vbox_pid = int(match[7])
            size = None
            if match[8] and match[9]:
                w, h = int(match[8]), int(match[9])
                if 0 < w <= _MAX_CAPTURE_DIM and 0 < h <= _MAX_CAPTURE_DIM:
                    size = (w, h)
            items.append({
                'index': match[1],
                'name': match[2],
                'pid': pid if pid > 0 else None,
                'vbox_pid': vbox_pid if vbox_pid > 0 else None,
                'size': size,
            })
    return items


def ld_instances(raw):
    return [{'index': item['index'], 'name': item['name']} for item in _ld_instance_entries(raw)]


def _read_ld_resolution(root: Path, index: str) -> tuple[int, int] | None:
    cfg_path = root / 'vms' / 'config' / f'leidian{index}.config'
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            return None
        res = data.get('advancedSettings.resolution')
        if isinstance(res, dict):
            w = int(res.get('width', 0))
            h = int(res.get('height', 0))
            if 0 < w <= _MAX_CAPTURE_DIM and 0 < h <= _MAX_CAPTURE_DIM:
                return (w, h)
    except (OSError, ValueError, TypeError):
        return None
    return None


def game_displays(activity_dump):
    """Find resumed game activities within their Android logical display blocks."""
    current = None
    displays = set()
    for line in activity_dump.splitlines():
        match = re.match(r'\s*Display #(\d+)\b', line)
        if match:
            current = int(match.group(1))
        elif line and not line[0].isspace():
            current = None
        if (current is not None and GAME_PACKAGE + '/' in line and
                re.search(r'\b(?:topResumedActivity|mResumedActivity)\s*[:=]', line)):
            displays.add(current)
    return sorted(displays)


def physical_display(display_dump, logical_id):
    """screencap uses a physical ID, while Android input uses a logical ID."""
    current = None
    for line in display_dump.splitlines():
        match = re.search(r'\bmDisplayId\s*=\s*(\d+)', line)
        if match:
            current = int(match.group(1))
        if 'DisplayInfo{' not in line:
            continue
        match = re.search(r'\bdisplayId\s+(\d+)', line)
        logical = int(match.group(1)) if match else current
        physical = re.search(r'\buniqueId\s*[= ]\s*[\"\']local:(\d+)', line)
        if logical == logical_id and physical:
            return physical.group(1)
    return None


def decode_screenshot(raw):
    """Handle PNG bytes with a transport banner or legacy CRLF conversion."""
    if not raw:
        return None
    signature = b'\x89PNG\r\n\x1a\n'
    # Only undo newline conversion when the PNG signature proves it happened.
    if b'\x89PNG\r\r\n\x1a\r\n' in raw[:4096]:
        raw = raw.replace(b'\r\n', b'\n')
    start = raw.find(signature, 0, 4096)
    if start < 0:
        return None
    try:
        return cv2.imdecode(np.frombuffer(raw[start:], np.uint8), cv2.IMREAD_COLOR)
    except cv2.error:
        return None


def decode_raw_screenshot(raw):
    """Decode uncompressed `screencap` RGBA_8888 output (12- or 16-byte header)."""
    if not raw or len(raw) < 16:
        return None
    try:
        width, height, fmt = struct.unpack_from('<III', raw, 0)
    except (struct.error, TypeError):
        return None
    if fmt != _RGBA_8888 or not (0 < width <= _MAX_CAPTURE_DIM and 0 < height <= _MAX_CAPTURE_DIM):
        return None
    pixel_bytes = width * height * 4
    header_size = len(raw) - pixel_bytes
    if header_size not in (12, 16):
        return None
    try:
        rgba = np.frombuffer(raw, np.uint8, count=pixel_bytes, offset=header_size).reshape(height, width, 4)
        return cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)
    except (ValueError, cv2.error):
        return None


def _dedupe_paths(paths):
    seen = set()
    result = []
    for p in paths:
        key = os.path.normcase(str(p))
        if key not in seen:
            seen.add(key)
            result.append(p)
    return result


def _mumu_install_roots(adb: Path, manager: Path | None = None) -> list[Path]:
    bases = [adb.parent]
    if manager is not None:
        bases.append(manager.parent)
    roots = []
    for base in bases:
        cur = base.parent if base.name.lower() in ('shell', 'nx_main') else base
        if cur.parent.name.lower() == 'nx_device':
            roots.append(cur.parent.parent)
        roots.append(cur)
    return _dedupe_paths(roots)


def _mumu_connect_candidates(adb: Path, manager: Path | None = None) -> list[Path]:
    candidates = []
    for root in _mumu_install_roots(adb, manager):
        candidates.append(root)
        candidates.append(root / 'nx_main')
        nx_dev = root / 'nx_device'
        if nx_dev.is_dir():
            try:
                subdirs = sorted((p for p in nx_dev.iterdir() if p.is_dir()), reverse=True)
            except OSError:
                subdirs = []
            candidates.extend(subdirs)
    return _dedupe_paths(candidates)


def find_mumu_ipc_dll(adb: Path, manager: Path | None = None) -> Path | None:
    candidates = []
    for root in _mumu_install_roots(adb, manager):
        candidates.append(root / 'nx_main' / 'sdk' / 'external_renderer_ipc.dll')
        nx_dev = root / 'nx_device'
        if nx_dev.is_dir():
            try:
                candidates.extend(sorted(nx_dev.glob('*/shell/sdk/external_renderer_ipc.dll'), reverse=True))
            except OSError:
                pass
        candidates.append(root / 'shell' / 'sdk' / 'external_renderer_ipc.dll')
        candidates.append(root / 'sdk' / 'external_renderer_ipc.dll')
    candidates.append(adb.parent / 'sdk' / 'external_renderer_ipc.dll')
    for path in _dedupe_paths(candidates):
        if path.is_file():
            return path
    return None


def find_ld_opengl_dll(adb: Path) -> Path | None:
    path = adb.parent / 'ldopengl64.dll'
    return path if path.is_file() else None


def _apply_ld_transform(arr: np.ndarray, flip_y: bool, swap_rb: bool) -> np.ndarray:
    img = cv2.flip(arr, 0) if flip_y else arr
    if swap_rb:
        return cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    return img if flip_y else arr.copy()


def _calibrate_ld_frame(raw_arr: np.ndarray, ref_bgr: np.ndarray) -> tuple[bool, bool] | None:
    if raw_arr is None or ref_bgr is None or raw_arr.ndim != 3 or ref_bgr.ndim != 3:
        return None
    if raw_arr.shape[2] != 3 or ref_bgr.shape[2] != 3:
        return None
    rh, rw = ref_bgr.shape[:2]
    if rh <= 0 or rw <= 0 or raw_arr.shape[0] * raw_arr.shape[1] != rh * rw:
        return None
    cand_base = raw_arr if raw_arr.shape[:2] == (rh, rw) else raw_arr.reshape(rh, rw, 3)
    if int(cand_base.max()) == 0 and int(ref_bgr.max()) > 10:
        return None
    step = max(1, min(rh, rw) // 90)
    ref_small = ref_bgr[::step, ::step].astype(np.float32)
    ref_std = float(ref_small.std())
    best = None
    # Prefer (False, False) when variants tie (e.g. solid or grayscale screens),
    # matching ldopengl64.dll's GL_BGR + reversed-row copy loop.
    for flip_y, swap_rb in ((False, False), (True, False), (False, True), (True, True)):
        sample = cand_base[::-step, ::step] if flip_y else cand_base[::step, ::step]
        if swap_rb:
            sample = sample[:, :, ::-1]
        cand_small = sample.astype(np.float32)
        mae = float(np.mean(np.abs(cand_small - ref_small)))
        cand_std = float(cand_small.std())
        if ref_std > 1.0 and cand_std > 1.0:
            corr = float(np.corrcoef(cand_small.ravel(), ref_small.ravel())[0, 1])
            if np.isnan(corr):
                corr = 0.0
        else:
            corr = 1.0 if mae < 5.0 else 0.0
        if best is None or mae < best[0] - 0.05:
            best = (mae, corr, flip_y, swap_rb)
    if best is None:
        return None
    mae, corr, flip_y, swap_rb = best
    if mae <= 45.0 or (mae <= 65.0 and corr >= 0.70):
        return (flip_y, swap_rb)
    return None


def _bind_mumu_dll(dll):
    if getattr(dll, '_recall_mumu_bound', False):
        return
    dll.nemu_connect.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
    dll.nemu_connect.restype = ctypes.c_int
    dll.nemu_disconnect.argtypes = [ctypes.c_int]
    dll.nemu_disconnect.restype = None
    dll.nemu_capture_display.argtypes = [
        ctypes.c_int, ctypes.c_uint, ctypes.c_int,
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ctypes.c_void_p,
    ]
    dll.nemu_capture_display.restype = ctypes.c_int
    if hasattr(dll, 'nemu_get_display_id'):
        dll.nemu_get_display_id.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        dll.nemu_get_display_id.restype = ctypes.c_int
    if hasattr(dll, 'nemu_input_event_touch_down'):
        dll.nemu_input_event_touch_down.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        dll.nemu_input_event_touch_down.restype = ctypes.c_int
    if hasattr(dll, 'nemu_input_event_touch_up'):
        dll.nemu_input_event_touch_up.argtypes = [ctypes.c_int, ctypes.c_int]
        dll.nemu_input_event_touch_up.restype = ctypes.c_int
    try:
        dll._recall_mumu_bound = True
    except (AttributeError, TypeError):
        pass


def _mumu_release_state(state):
    handle = state.get('handle', 0)
    dll = state.get('dll')
    state['handle'] = 0
    if handle and dll is not None:
        try:
            dll.nemu_disconnect(handle)
        except Exception:
            pass


class _MumuIpcBackend:
    """Fast screenshot + touch input backend over MuMu 12 external_renderer_ipc.dll."""

    def __init__(self, dll_path: Path | None, root_candidates: list[Path], instance_index: int,
                 logical_display_id: int = 0, package: str = GAME_PACKAGE, *, dll=None):
        self.dll_path = dll_path
        self.root_candidates = list(root_candidates)
        self.instance_index = int(instance_index)
        self.logical_display_id = int(logical_display_id)
        self.package = package
        self._injected_dll = dll
        self._dll = dll
        self._state = {'dll': None, 'handle': 0}
        self._connected_root: Path | None = None
        self._ipc_display: int | None = None
        self._buf = None
        self._buf_view = None
        self._buf_size = (0, 0)
        self._had_success = False
        self._lock = threading.Lock()
        self._finalizer = weakref.finalize(self, _mumu_release_state, self._state)

    @property
    def had_success(self) -> bool:
        return self._had_success

    @property
    def connected(self) -> bool:
        return bool(self._state['handle'] and self._ipc_display is not None)

    @property
    def can_input(self) -> bool:
        dll = self._dll
        return (self.connected and dll is not None and
                hasattr(dll, 'nemu_input_event_touch_down') and
                hasattr(dll, 'nemu_input_event_touch_up'))

    def _resolve_display_locked(self, logical_display_id: int) -> int | None:
        self.logical_display_id = int(logical_display_id)
        if self.logical_display_id == 0:
            return 0
        dll = self._dll
        handle = self._state['handle']
        if not handle or dll is None or not hasattr(dll, 'nemu_get_display_id'):
            return None
        try:
            did = int(dll.nemu_get_display_id(handle, self.package.encode('utf-8'), 0))
        except Exception:
            return None
        # For non-zero Android displays, reject <= 0 so we never capture the launcher screen.
        return did if did > 0 else None

    def _disconnect_locked(self):
        _mumu_release_state(self._state)
        self._ipc_display = None
        self._buf = None
        self._buf_view = None
        self._buf_size = (0, 0)

    def _connect_locked(self) -> bool:
        self._disconnect_locked()
        dll = self._injected_dll
        if dll is None:
            if not _is_win64() or self.dll_path is None or not self.dll_path.is_file():
                return False
            try:
                dll = _load_dll(self.dll_path, win_dll=True)
            except OSError:
                return False
        if self._injected_dll is None or isinstance(dll, ctypes.CDLL):
            try:
                _bind_mumu_dll(dll)
            except (AttributeError, TypeError):
                return False
        self._dll = dll
        self._state['dll'] = dll
        ordered = list(self.root_candidates)
        if self._connected_root is not None and self._connected_root in ordered:
            ordered.remove(self._connected_root)
            ordered.insert(0, self._connected_root)
        for candidate in ordered:
            if self._injected_dll is None and not candidate.is_dir():
                continue
            try:
                handle = int(dll.nemu_connect(str(candidate), self.instance_index))
            except Exception:
                continue
            if handle > 0:
                self._state['handle'] = handle
                if not self._finalizer.alive:
                    self._finalizer = weakref.finalize(self, _mumu_release_state, self._state)
                did = self._resolve_display_locked(self.logical_display_id)
                if did is None:
                    self._disconnect_locked()
                    return False
                self._ipc_display = did
                self._connected_root = candidate
                return True
        return False

    def connect(self) -> bool:
        with self._lock:
            return self._connect_locked()

    def reconnect(self) -> bool:
        with self._lock:
            return self._connect_locked()

    def resolve_display(self, logical_display_id: int) -> bool:
        with self._lock:
            if not self._state['handle']:
                self.logical_display_id = int(logical_display_id)
                return False
            did = self._resolve_display_locked(logical_display_id)
            if did is None:
                self._disconnect_locked()
                return False
            if did != self._ipc_display:
                self._ipc_display = did
                self._buf = None
                self._buf_view = None
                self._buf_size = (0, 0)
            return True

    def _alloc_buffer_locked(self, w: int, h: int):
        needed = w * h * 4
        buf = (ctypes.c_ubyte * needed)()
        self._buf = buf
        self._buf_view = np.ctypeslib.as_array(buf).reshape(h, w, 4)
        self._buf_size = (w, h)

    def _probe_size_locked(self, handle: int, disp: int) -> tuple[int, int] | None:
        w = ctypes.c_int(0)
        h = ctypes.c_int(0)
        rc = int(self._dll.nemu_capture_display(handle, disp, 0, ctypes.byref(w), ctypes.byref(h), None))
        if rc != 0 or not (0 < w.value <= _MAX_CAPTURE_DIM and 0 < h.value <= _MAX_CAPTURE_DIM):
            return None
        return (w.value, h.value)

    def capture(self) -> np.ndarray | None:
        with self._lock:
            handle = self._state['handle']
            disp = self._ipc_display
            dll = self._dll
            if not handle or disp is None or dll is None:
                return None
            try:
                if self._buf is None:
                    size = self._probe_size_locked(handle, disp)
                    if size is None:
                        return None
                    self._alloc_buffer_locked(*size)
                bw, bh = self._buf_size
                w = ctypes.c_int(bw)
                h = ctypes.c_int(bh)
                rc = int(dll.nemu_capture_display(handle, disp, bw * bh * 4,
                                                  ctypes.byref(w), ctypes.byref(h), self._buf))
                if rc != 0:
                    size = self._probe_size_locked(handle, disp)
                    if size is None or size == self._buf_size:
                        return None
                    self._alloc_buffer_locked(*size)
                    bw, bh = size
                    w, h = ctypes.c_int(bw), ctypes.c_int(bh)
                    rc = int(dll.nemu_capture_display(handle, disp, bw * bh * 4,
                                                      ctypes.byref(w), ctypes.byref(h), self._buf))
                elif (w.value, h.value) != self._buf_size:
                    if not (0 < w.value <= _MAX_CAPTURE_DIM and 0 < h.value <= _MAX_CAPTURE_DIM):
                        return None
                    self._alloc_buffer_locked(w.value, h.value)
                    bw, bh = self._buf_size
                    w, h = ctypes.c_int(bw), ctypes.c_int(bh)
                    rc = int(dll.nemu_capture_display(handle, disp, bw * bh * 4,
                                                      ctypes.byref(w), ctypes.byref(h), self._buf))
                if rc != 0 or (w.value, h.value) != self._buf_size:
                    return None
                bgr = cv2.flip(cv2.cvtColor(self._buf_view, cv2.COLOR_RGBA2BGR), 0)
            except Exception:
                return None
            self._had_success = True
            return bgr

    def tap(self, x: int, y: int, dwell: float = _IPC_TAP_DWELL) -> bool:
        with self._lock:
            if not self.can_input:
                return False
            handle = self._state['handle']
            disp = self._ipc_display
            dll = self._dll
            pressed = False
            released = False
            try:
                if int(dll.nemu_input_event_touch_down(handle, disp, int(x), int(y))) != 0:
                    return False
                pressed = True
                if dwell > 0:
                    time.sleep(dwell)
                released = True
                return int(dll.nemu_input_event_touch_up(handle, disp)) == 0
            except Exception:
                return False
            finally:
                if pressed and not released:
                    try:
                        dll.nemu_input_event_touch_up(handle, disp)
                    except Exception:
                        pass

    def swipe(self, x1: int, y1: int, x2: int, y2: int, milliseconds: int = 500) -> bool:
        dur = max(0.02, float(milliseconds) / 1000.0)
        start = time.monotonic()
        pressed = False
        released = False
        try:
            if int(x1) == int(x2) and int(y1) == int(y2):
                with self._lock:
                    if not self.can_input:
                        return False
                    handle = self._state['handle']
                    disp = self._ipc_display
                    dll = self._dll
                    if int(dll.nemu_input_event_touch_down(handle, disp, int(x1), int(y1))) != 0:
                        return False
                    pressed = True
                hold_start = time.monotonic()
                slept = 0.0
                while slept < dur:
                    if not self.connected:
                        return False
                    remaining = min(dur - slept, hold_start + dur - time.monotonic())
                    if remaining <= 0:
                        break
                    step = min(0.08, remaining)
                    time.sleep(step)
                    slept += step
            else:
                steps = max(4, min(40, int(round(max(float(milliseconds), 20.0) / _IPC_SWIPE_STEP_MS))))
                for i in range(steps + 1):
                    frac = i / steps
                    px = int(round(x1 + (x2 - x1) * frac))
                    py = int(round(y1 + (y2 - y1) * frac))
                    with self._lock:
                        if not self.can_input:
                            return False
                        handle = self._state['handle']
                        disp = self._ipc_display
                        dll = self._dll
                        if int(dll.nemu_input_event_touch_down(handle, disp, px, py)) != 0:
                            return False
                        pressed = True
                    if i < steps:
                        wait = start + dur * ((i + 1) / steps) - time.monotonic()
                        if wait > 0:
                            time.sleep(wait)
                if _IPC_SWIPE_HOLD > 0:
                    time.sleep(_IPC_SWIPE_HOLD)
            with self._lock:
                if not self.can_input:
                    return False
                released = True
                return int(self._dll.nemu_input_event_touch_up(self._state['handle'], self._ipc_display)) == 0
        except Exception:
            return False
        finally:
            if pressed and not released:
                with self._lock:
                    handle = self._state['handle']
                    disp = self._ipc_display
                    dll = self._dll
                    if handle and disp is not None and dll is not None:
                        try:
                            dll.nemu_input_event_touch_up(handle, disp)
                        except Exception:
                            pass

    def close(self) -> None:
        with self._lock:
            self._disconnect_locked()
            self._finalizer.detach()


def _ld_release_state(state):
    inst = state.get('inst')
    rel_fn = state.get('rel_fn')
    state['inst'] = None
    state['cap_fn'] = None
    state['rel_fn'] = None
    if inst and rel_fn is not None:
        try:
            rel_fn(inst)
        except Exception:
            pass


class _LdOpenGLBackend:
    """Fast screenshot backend over LDPlayer ldopengl64.dll IScreenShotClass."""

    _CAP_TYPE = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)
    _REL_TYPE = ctypes.CFUNCTYPE(None, ctypes.c_void_p)

    def __init__(self, dll_path: Path | None, instance_index: int, instance_pid: int,
                 size: tuple[int, int], *, calibrated: tuple[bool, bool] | None = None,
                 factory=None):
        self.dll_path = dll_path
        self.instance_index = int(instance_index)
        self.instance_pid = int(instance_pid)
        self.size = (int(size[0]), int(size[1]))
        self._calibrated = calibrated
        self._factory = factory
        self._state = {'inst': None, 'cap_fn': None, 'rel_fn': None}
        self._verified_ptr: tuple[int, int] | None = None
        self._had_success = False
        self._disabled = False
        self._lock = threading.Lock()
        self._finalizer = weakref.finalize(self, _ld_release_state, self._state)

    @property
    def had_success(self) -> bool:
        return self._had_success

    @property
    def disabled(self) -> bool:
        return self._disabled

    @property
    def connected(self) -> bool:
        return self._state['inst'] is not None and self._state['cap_fn'] is not None

    def _release_locked(self):
        _ld_release_state(self._state)
        self._verified_ptr = None

    def _connect_locked(self) -> bool:
        self._release_locked()
        w, h = self.size
        if self._disabled or self.instance_pid <= 0 or not (0 < w <= _MAX_CAPTURE_DIM and 0 < h <= _MAX_CAPTURE_DIM):
            return False
        if self._factory is not None:
            try:
                inst, cap_fn, rel_fn = self._factory(self.instance_index, self.instance_pid)
            except Exception:
                return False
            if not inst or cap_fn is None or rel_fn is None:
                return False
            self._state.update(inst=inst, cap_fn=cap_fn, rel_fn=rel_fn)
            if not self._finalizer.alive:
                self._finalizer = weakref.finalize(self, _ld_release_state, self._state)
            return True
        if not _is_win64() or self.dll_path is None or not self.dll_path.is_file():
            return False
        try:
            dll = _load_dll(self.dll_path, win_dll=False)
            create = dll.CreateScreenShotInstance
            create.argtypes = [ctypes.c_uint, ctypes.c_uint]
            create.restype = ctypes.c_void_p
            inst = create(self.instance_index, self.instance_pid)
            if not inst:
                return False
            vtable_ptr = ctypes.cast(inst, ctypes.POINTER(ctypes.c_void_p))[0]
            if not vtable_ptr:
                return False
            vt = ctypes.cast(vtable_ptr, ctypes.POINTER(ctypes.c_void_p))
            if not vt[1] or not vt[2]:
                return False
            cap_fn = self._CAP_TYPE(vt[1])
            rel_fn = self._REL_TYPE(vt[2])
        except Exception:
            return False
        self._state.update(inst=inst, cap_fn=cap_fn, rel_fn=rel_fn)
        if not self._finalizer.alive:
            self._finalizer = weakref.finalize(self, _ld_release_state, self._state)
        return True

    def connect(self) -> bool:
        with self._lock:
            return self._connect_locked()

    def reconnect(self) -> bool:
        with self._lock:
            return self._connect_locked()

    def _grab_raw_locked(self) -> np.ndarray | None:
        inst = self._state['inst']
        cap_fn = self._state['cap_fn']
        if not inst or cap_fn is None:
            return None
        w, h = self.size
        needed = w * h * 3
        try:
            res = cap_fn(inst)
            if res is None:
                return None
            if isinstance(res, np.ndarray):
                if res.size != needed or res.dtype != np.uint8:
                    return None
                return res.reshape(h, w, 3).copy()
            if isinstance(res, (bytes, bytearray, memoryview)):
                if len(res) != needed:
                    return None
                return np.frombuffer(bytes(res), np.uint8).reshape(h, w, 3)
            ptr = int(res)
            if not ptr:
                return None
            if self._verified_ptr != (ptr, needed):
                if not _is_readable_region(ptr, needed):
                    return None
                self._verified_ptr = (ptr, needed)
            raw = ctypes.string_at(ptr, needed)
            return np.frombuffer(raw, np.uint8).reshape(h, w, 3)
        except Exception:
            return None

    def capture(self, reference_fn=None) -> np.ndarray | None:
        with self._lock:
            if self._disabled:
                return None
            arr = self._grab_raw_locked()
            if arr is None:
                return None
            calibrated = self._calibrated
        if calibrated is None:
            if reference_fn is not None:
                ref = reference_fn()
                if ref is not None:
                    calibrated = _calibrate_ld_frame(arr, ref)
                    if calibrated is None:
                        with self._lock:
                            arr_post = self._grab_raw_locked()
                        if arr_post is not None:
                            calibrated = _calibrate_ld_frame(arr_post, ref)
                            if calibrated is not None:
                                arr = arr_post
                    if calibrated is None:
                        with self._lock:
                            self._disabled = True
                            self._release_locked()
                        return None
                    rh, rw = ref.shape[:2]
                    with self._lock:
                        self.size = (rw, rh)
                        self._calibrated = calibrated
                    if arr.shape[:2] != (rh, rw):
                        arr = arr.reshape(rh, rw, 3)
                else:
                    calibrated = (False, False)
                    with self._lock:
                        self._calibrated = calibrated
            else:
                calibrated = (False, False)
                with self._lock:
                    self._calibrated = calibrated
        flip_y, swap_rb = calibrated
        img = _apply_ld_transform(arr, flip_y, swap_rb)
        self._had_success = True
        return img

    def close(self) -> None:
        with self._lock:
            self._release_locked()
            self._finalizer.detach()


def _shell_release_state(state):
    proc = state.get('proc')
    state['proc'] = None
    state['queue'] = None
    if proc is None:
        return
    try:
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=0.15)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=0.4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=0.2)
                    except subprocess.TimeoutExpired:
                        pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
    except Exception:
        pass


class _PersistentShell:
    """Thread-safe persistent `adb -s <serial> shell` pipe with sentinel markers."""

    def __init__(self, adb: Path, serial: str):
        self.adb = adb
        self.serial = serial
        self._state = {'proc': None, 'queue': None}
        self._ever_ok = False
        self._lock = threading.Lock()
        self._finalizer = weakref.finalize(self, _shell_release_state, self._state)

    @property
    def is_running(self) -> bool:
        proc = self._state.get('proc')
        return proc is not None and proc.poll() is None

    @staticmethod
    def _reader_loop(stream, out_queue: queue.Queue):
        try:
            while True:
                line = stream.readline()
                if not line:
                    break
                out_queue.put(line)
        except Exception:
            pass
        finally:
            out_queue.put(None)

    def _ensure_started_locked(self):
        proc = self._state.get('proc')
        if proc is not None and proc.poll() is None:
            return proc, self._state['queue']
        _shell_release_state(self._state)
        try:
            proc = subprocess.Popen(
                [str(self.adb), '-s', self.serial, 'shell'],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        except OSError as e:
            raise _ShellPipeError(f'无法启动 ADB 持久通道：{e}') from e
        if proc.stdin is None or proc.stdout is None:
            self._state['proc'] = proc
            _shell_release_state(self._state)
            raise _ShellPipeError('ADB 持久通道管道不可用')
        out_q: queue.Queue = queue.Queue()
        self._state['proc'] = proc
        self._state['queue'] = out_q
        if not self._finalizer.alive:
            self._finalizer = weakref.finalize(self, _shell_release_state, self._state)
        thread = threading.Thread(
            target=self._reader_loop,
            args=(proc.stdout, out_q),
            name=f'adb-shell-{self.serial}',
            daemon=True,
        )
        thread.start()
        return proc, out_q

    def run(self, *args, timeout=12) -> bytes:
        cmd = ' '.join(shlex.quote(str(a)) for a in args)
        token = f'__RECALL_DONE_{uuid.uuid4().hex}__'
        marker = f'{token}:'.encode('ascii')
        payload = f'{cmd}; rc=$?; echo; echo {token}:$rc\n'.encode('utf-8')
        with self._lock:
            proc, out_q = self._ensure_started_locked()
            # Drop any stray banner/prompt lines buffered before our command.
            while True:
                try:
                    stale = out_q.get_nowait()
                except queue.Empty:
                    break
                if stale is None:
                    proc, out_q = self._ensure_started_locked()
                    break
            try:
                proc.stdin.write(payload)
                proc.stdin.flush()
            except OSError as e:
                _shell_release_state(self._state)
                raise _ShellPipeError(f'ADB 持久通道写入失败：{e}') from e
            deadline = time.monotonic() + float(timeout)
            chunks = []
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _shell_release_state(self._state)
                    raise _ShellPipeError('ADB 持久通道响应超时', retryable=False, dispatched=True)
                try:
                    line = out_q.get(timeout=remaining)
                except queue.Empty as e:
                    _shell_release_state(self._state)
                    raise _ShellPipeError('ADB 持久通道响应超时', retryable=False, dispatched=True) from e
                if line is None:
                    _shell_release_state(self._state)
                    retryable = (not chunks) and (not self._ever_ok)
                    raise _ShellPipeError('ADB 持久通道已断开', retryable=retryable, dispatched=True)
                idx = line.find(marker)
                if idx >= 0:
                    suffix = line[idx + len(marker):].strip()
                    if suffix.isdigit():
                        self._ever_ok = True
                        rc = int(suffix)
                        if chunks and chunks[-1] in (b'\n', b'\r\n', b'\r\r\n'):
                            chunks.pop()
                        output = b''.join(chunks)
                        if rc != 0:
                            raise DeviceError(console_text(output).strip() or '模拟器命令执行失败')
                        return output
                chunks.append(line)

    def close(self) -> None:
        with self._lock:
            _shell_release_state(self._state)
            self._finalizer.detach()

def run(args, timeout=12):
    try:
        p = subprocess.run([str(a) for a in args], capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise DeviceError(f"模拟器连接失败或响应超时：{e}") from e
    if p.returncode:
        raise DeviceError(console_text(p.stderr or p.stdout).strip() or '模拟器命令执行失败')
    return p.stdout

def find_adb(hint='', emulator='mumu'):
    if emulator not in EMULATORS:
        raise DeviceError('请选择 MuMu 或雷电模拟器。')
    label = EMULATORS[emulator]
    relatives = ('adb.exe',) if emulator == 'ldplayer' else ('shell/adb.exe', 'nx_main/adb.exe', 'adb.exe')
    if hint:
        p = Path(hint)
        if p.is_file() and p.name.lower() == 'adb.exe':
            return p
        for rel in relatives:
            if (p / rel).is_file():
                return p / rel
        raise DeviceError(f'该位置未找到{label}连接组件，请选择对应安装目录。')
    candidates = []
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for key in (r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
                        r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'):
                try:
                    with winreg.OpenKey(hive, key) as root:
                        for i in range(winreg.QueryInfoKey(root)[0]):
                            try:
                                with winreg.OpenKey(root, winreg.EnumKey(root, i)) as app:
                                    name = winreg.QueryValueEx(app, 'DisplayName')[0]
                                    if not isinstance(name, str):
                                        continue
                                    matches = ('mumu' in name.lower() if emulator == 'mumu' else
                                               ('ldplayer' in name.lower() or '雷电' in name))
                                    if matches:
                                        try:
                                            location = winreg.QueryValueEx(app, 'InstallLocation')[0]
                                            if isinstance(location, str) and location:
                                                candidates.append(Path(location))
                                        except OSError:
                                            pass
                                        try:
                                            uninstall = winreg.QueryValueEx(app, 'UninstallString')[0]
                                            if not isinstance(uninstall, str):
                                                continue
                                            exe = re.match(r'^\s*"?(.+?\.exe)', uninstall, re.I)
                                            if exe:
                                                candidates.append(Path(exe[1]).parent)
                                        except OSError:
                                            pass
                            except OSError:
                                pass
                except OSError:
                    pass
    except ImportError:
        pass
    suffixes = (('leidian/LDPlayer14', 'leidian/LDPlayer9', 'leidian/LDPlayer4', 'LDPlayer/LDPlayer9',
                 'Program Files/LDPlayer9') if emulator == 'ldplayer' else
                ('MuMu Player 12', 'MuMu Player', 'Program Files/Netease/MuMu Player 12',
                 'Program Files/MuMu Player 12'))
    for drive in ('D:', 'C:', 'E:', 'F:'):
        for suffix in suffixes:
            candidates.append(Path(drive + '/') / suffix)
    for root in candidates:
        for rel in relatives:
            if (root / rel).is_file():
                return root / rel
    raise DeviceError(f'未找到{label}安装目录，请在连接设置中选择。')

@dataclass
class Device:
    adb: Path
    serial: str
    name: str = 'MuMu 模拟器'
    width: int = 0
    height: int = 0
    viewport: Viewport | None = None
    capture_mode: str = 'direct'
    display_id: int = 0
    capture_display_id: str | None = None
    manager: Path | None = None
    instance_index: str | None = None
    emulator: str = 'mumu'
    hint: str = ''
    instance_pid: int | None = None
    _mumu_ipc: _MumuIpcBackend | None = field(default=None, init=False, repr=False, compare=False)
    _ld_opengl: _LdOpenGLBackend | None = field(default=None, init=False, repr=False, compare=False)
    _shell: _PersistentShell | None = field(default=None, init=False, repr=False, compare=False)
    _shell_ok: bool = field(default=False, init=False, repr=False, compare=False)
    _shell_failures: int = field(default=0, init=False, repr=False, compare=False)
    _prefer_fast: bool = field(default=False, init=False, repr=False, compare=False)
    _ld_config_size: tuple[int, int] | None = field(default=None, init=False, repr=False, compare=False)
    _closed: bool = field(default=False, init=False, repr=False, compare=False)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @property
    def is_fast_capture(self) -> bool:
        return self.capture_mode in ('mumu_ipc', 'ld_opengl')

    @property
    def transport_label(self) -> str:
        return TRANSPORT_LABELS.get(self.capture_mode, '')

    def is_alive(self) -> bool:
        if self._closed:
            return False
        if self._shell is not None and self._shell.is_running:
            try:
                self._shell.run('true', timeout=3)
                return True
            except DeviceError:
                self._shell.close()
        try:
            return self.command('get-state', timeout=4).strip() == b'device'
        except (DeviceError, OSError):
            return False

    def close(self) -> None:
        self._closed = True
        mumu = self._mumu_ipc
        self._mumu_ipc = None
        if mumu is not None:
            try:
                mumu.close()
            except Exception:
                pass
        ld = self._ld_opengl
        self._ld_opengl = None
        if ld is not None:
            try:
                ld.close()
            except Exception:
                pass
        shell = self._shell
        self._shell = None
        if shell is not None:
            try:
                shell.close()
            except Exception:
                pass

    def _init_fast_transport(self) -> None:
        self._prefer_fast = True
        if self.emulator == 'mumu' and self.instance_index is not None:
            try:
                idx = int(self.instance_index)
            except ValueError:
                idx = -1
            dll_path = find_mumu_ipc_dll(self.adb, self.manager) if idx >= 0 else None
            if dll_path is not None and _is_win64():
                backend = _MumuIpcBackend(
                    dll_path,
                    _mumu_connect_candidates(self.adb, self.manager),
                    idx,
                    logical_display_id=self.display_id,
                )
                if backend.connect():
                    self._mumu_ipc = backend
                    self.capture_mode = 'mumu_ipc'
                    return
                backend.close()
        elif self.emulator == 'ldplayer' and self.display_id == 0 and self.instance_index is not None and self.instance_pid:
            try:
                idx = int(self.instance_index)
            except ValueError:
                idx = -1
            dll_path = find_ld_opengl_dll(self.adb) if idx >= 0 else None
            size = (_read_ld_resolution(self.adb.parent, self.instance_index) or
                    self._ld_config_size or
                    ((self.width, self.height) if self.width > 0 and self.height > 0 else None))
            if dll_path is not None and size is not None and _is_win64():
                backend = _LdOpenGLBackend(dll_path, idx, self.instance_pid, size)
                if backend.connect():
                    self._ld_opengl = backend
                    self.capture_mode = 'ld_opengl'
                    return
                backend.close()
        self.capture_mode = 'raw'

    @classmethod
    def connect(cls, hint='', emulator='mumu', *, check=None):
        adb = find_adb(hint, emulator)
        if emulator == 'ldplayer':
            manager = next((adb.parent / name for name in ('ldconsole.exe', 'dnconsole.exe')
                            if (adb.parent / name).is_file()), None)
            if manager is None:
                raise DeviceError('未找到雷电控制组件，请选择包含 ldconsole.exe 或 dnconsole.exe 的雷电安装目录。')
            running = _ld_instance_entries(run([manager, 'list2']))
            if len(running) != 1:
                raise DeviceError('请保留一个已启动的雷电模拟器，等待安卓启动完成后重新检测。')
            item = running[0]
            raw = console_text(run([manager, 'adb', '--index', item['index'], '--command', 'get-serialno']))
            serials = [line.strip() for line in raw.splitlines()
                       if re.fullmatch(r'(?:emulator-\d+|127\.0\.0\.1:\d+)', line.strip())]
            if len(serials) != 1:
                raise DeviceError('无法确定该雷电实例的连接编号，请在雷电设置中开启本地 ADB 调试后重试。')
            dev = cls(adb, serials[0], f'雷电 · {item["name"]}', manager=manager,
                      instance_index=item['index'], emulator=emulator,
                      hint=hint, instance_pid=item['pid'])
            dev._ld_config_size = item['size']
            try:
                if dev.command('get-state').strip() != b'device':
                    raise DeviceError('雷电实例尚未连接，请等待启动完成，并确认本地 ADB 调试已开启。')
                dev.bind_game_display(check=check)
                dev._init_fast_transport()
                dev.capture()
                return dev
            except BaseException:
                dev.close()
                raise
        base = adb.parent
        root = base.parent if base.name.lower() in ('shell', 'nx_main') else base
        manager = next((p for p in (base / 'MuMuManager.exe', root / 'nx_main/MuMuManager.exe',
                                    root / 'shell/MuMuManager.exe', root / 'MuMuManager.exe') if p.is_file()), None)
        running = []
        if manager:
            try:
                raw = console_text(run([manager, 'info', '-v', 'all']))
                info, _ = json.JSONDecoder().raw_decode(raw[raw.index('{'):])
                candidates = [info] if 'adb_port' in info else info.values()
                running = [v for v in candidates if isinstance(v, dict) and
                           v.get('is_android_started') in (True, 'true', '1') and v.get('adb_port')]
            except (ValueError, DeviceError) as e:
                raise DeviceError('MuMu 实例查询失败，请检查安装目录并重新启动 MuMu。') from e
            if not running:
                raise DeviceError('未发现已启动的 MuMu 安卓实例，请启动 MuMu 后重新检测。')
        if len(running) > 1:
            raise DeviceError('检测到多个运行中的 MuMu。第一版仅支持单开，请保留一个后重试。')
        if running:
            item = running[0]
            serial = f"127.0.0.1:{int(item['adb_port'])}"
            answer = console_text(run([adb, 'connect', serial])).strip()
            if not re.fullmatch(r'(?:already )?connected to ' + re.escape(serial), answer, re.I):
                raise DeviceError(f'无法连接 MuMu：{answer}')
            dev = cls(adb, serial, item.get('name', 'MuMu 模拟器'), hint=hint)
            dev.manager = manager
            dev.instance_index = str(item['index']) if 'index' in item else None
            pid_val = item.get('pid')
            if isinstance(pid_val, int) and pid_val > 0:
                dev.instance_pid = pid_val
        else:
            lines = run([adb, 'devices']).decode('utf-8', 'replace').splitlines()[1:]
            devices = [s.split()[0] for s in lines if len(s.split()) >= 2 and s.split()[1] == 'device'
                       and re.fullmatch(r'127\.0\.0\.1:(?:7555|16\d{3})', s.split()[0])]
            if len(devices) != 1:
                raise DeviceError('未找到唯一的已启动 MuMu，请启动一个模拟器后重新检测。')
            dev = cls(adb, devices[0], hint=hint)
        try:
            if dev.command('get-state').strip() != b'device':
                raise DeviceError('MuMu 实例尚未就绪，请等待启动完成后重新检测。')
            dev.bind_game_display(check=check)
            dev._init_fast_transport()
            dev.capture()
            return dev
        except BaseException:
            dev.close()
            raise

    def command(self, *args, timeout=12):
        return run([self.adb, '-s', self.serial, *args], timeout)

    def shell_command(self, *args, timeout=12):
        can_use_pipe = (
            not self._closed
            and (self._shell_ok or self._shell_failures < 3)
            and (self._shell is not None or self.adb.is_file())
        )
        if can_use_pipe:
            shell = self._shell
            if shell is None:
                shell = _PersistentShell(self.adb, self.serial)
                self._shell = shell
            try:
                out = shell.run(*args, timeout=timeout)
                self._shell_ok = True
                self._shell_failures = 0
                return out
            except _ShellPipeError as e:
                self._shell_failures += 1
                shell.close()
                if not e.retryable or (e.dispatched and self._shell_ok):
                    raise
        return self.command('shell', *args, timeout=timeout)

    def display_error(self, reason, details):
        message = reason + f'\n请在{EMULATORS[self.emulator]}中打开《火影忍者》，确认游戏已显示后重新检测连接。'
        try:
            path = ensure_data() / f'连接诊断-{datetime.now():%Y%m%d-%H%M%S-%f}.json'
            report = dict(emulator=self.emulator, adb=str(self.adb), device=self.serial, reason=reason,
                          logical_display=self.display_id, capture_display=self.capture_display_id,
                          details=details)
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
            message += f'\n诊断文件：{path}'
        except OSError:
            pass
        return DeviceError(message)

    def focus_game(self):
        # MuMu's app command selects its game tab as well as the Android activity.
        if self.manager is not None and self.instance_index is not None:
            try:
                if self.emulator == 'ldplayer':
                    run([self.manager, 'runapp', '--index', self.instance_index, '--packagename', GAME_PACKAGE])
                else:
                    run([self.manager, 'control', '-v', self.instance_index, 'app',
                         'launch', '-pkg', GAME_PACKAGE])
                return
            except DeviceError:
                pass
        resolved = self.command('shell', 'cmd', 'package', 'resolve-activity',
                                '--brief', GAME_PACKAGE).decode('utf-8', 'replace')
        component = next((line.strip() for line in resolved.splitlines()
                          if re.fullmatch(re.escape(GAME_PACKAGE) + r'/[\w.$]+', line.strip())), None)
        if component is None:
            raise DeviceError('无法找到《火影忍者》的启动页面，请手动切换游戏标签。')
        self.command('shell', 'am', 'start', '-W', '-n', component, timeout=20)

    def bind_game_display(self, *, check=None):
        details = {}
        try:
            activities = self.command('shell', 'dumpsys', 'activity', 'activities').decode('utf-8', 'replace')
            displays = game_displays(activities)
            details['initial_game_displays'] = displays
            details['active_pages'] = [line.strip()[:400] for line in activities.splitlines()
                                       if 'Display #' in line or 'ResumedActivity' in line][:40]
            if not displays:
                if GAME_PACKAGE + '/' not in activities:
                    raise DeviceError('当前模拟器中未检测到已打开的《火影忍者》。')
                if check:
                    check()
                self.focus_game()
                for _ in range(8):
                    time.sleep(.5)
                    activities = self.command('shell', 'dumpsys', 'activity', 'activities').decode('utf-8', 'replace')
                    displays = game_displays(activities)
                    if displays:
                        break
            if len(displays) != 1:
                raise DeviceError('未能确定唯一的《火影忍者》游戏显示区域。')
            self.display_id = displays[0]
            display_dump = self.command('shell', 'dumpsys', 'display').decode('utf-8', 'replace')
            details['display_info'] = [line.strip()[:4000] for line in display_dump.splitlines()
                                       if 'DisplayInfo{' in line][:12]
            self.capture_display_id = physical_display(display_dump, self.display_id)
            # Some MuMu builds expose a separate app display which must be brought
            # back to the active tab before Android's screenshot service can read it.
            if self.display_id != 0 and self.capture_display_id is None:
                if check:
                    check()
                self.focus_game()
                for _ in range(8):
                    if check:
                        check()
                    time.sleep(.5)
                    activities = self.command('shell', 'dumpsys', 'activity', 'activities').decode('utf-8', 'replace')
                    displays = game_displays(activities)
                    if len(displays) == 1:
                        self.display_id = displays[0]
                        display_dump = self.command('shell', 'dumpsys', 'display').decode('utf-8', 'replace')
                        self.capture_display_id = physical_display(display_dump, self.display_id)
                        if self.display_id == 0 or self.capture_display_id is not None:
                            break
            details['game_displays'] = displays
            if self.display_id != 0 and self.capture_display_id is None:
                raise DeviceError('游戏位于独立显示区域，当前模拟器的截图接口未提供该区域的可用编号。')
            if self._mumu_ipc is not None and not self._mumu_ipc.resolve_display(self.display_id):
                self._mumu_ipc.close()
                self._mumu_ipc = None
                if self.capture_mode == 'mumu_ipc':
                    self.capture_mode = 'raw'
            if self._ld_opengl is not None and self.display_id != 0:
                self._ld_opengl.close()
                self._ld_opengl = None
                if self.capture_mode == 'ld_opengl':
                    self.capture_mode = 'raw'
            self.viewport = None
        except DeviceError as e:
            raise self.display_error(str(e), details) from e

    def screencap_args(self, raw=False):
        args = ['screencap'] if raw else ['screencap', '-p']
        if self.capture_display_id is not None:
            args.extend(['-d', self.capture_display_id])
        return args

    def screenshot_file(self):
        # Pulling a PNG file avoids stdout binary transport differences between
        # MuMu/ADB versions. Each attempt owns exactly one temporary remote file.
        remote = f'/data/local/tmp/recall-screen-{uuid.uuid4().hex}.png'
        try:
            self.command('shell', *self.screencap_args(), remote)
            with tempfile.TemporaryDirectory(prefix='recall-screen-') as directory:
                local = Path(directory) / 'screen.png'
                self.command('pull', remote, str(local))
                return local.read_bytes()
        finally:
            try:
                self.command('shell', 'rm', '-f', remote, timeout=3)
            except DeviceError:
                pass

    def _capture_modes(self):
        mode = self.capture_mode
        if mode == 'mumu_ipc':
            return ['mumu_ipc', 'raw', 'direct', 'file']
        if mode == 'ld_opengl':
            return ['ld_opengl', 'raw', 'direct', 'file']
        if mode == 'raw':
            return ['raw', 'direct', 'file']
        if mode == 'file':
            return ['file', 'raw', 'direct'] if self._prefer_fast else ['file', 'direct']
        return ['direct', 'file']

    def _adb_reference_frame(self, cache: dict):
        for ref_mode in ('raw', 'direct'):
            try:
                raw = self.command('exec-out', *self.screencap_args(raw=(ref_mode == 'raw')))
                img = decode_raw_screenshot(raw) if ref_mode == 'raw' else decode_screenshot(raw)
                if img is not None:
                    cache[ref_mode] = img
                    return img
            except (DeviceError, OSError):
                pass
        return None

    def capture_image(self):
        modes = self._capture_modes()
        diagnostics = []
        ref_cache: dict[str, np.ndarray] = {}
        for mode in modes:
            attempt = {'method': mode}
            try:
                if mode == 'mumu_ipc':
                    backend = self._mumu_ipc
                    if backend is None:
                        attempt['error'] = 'MuMu IPC 未初始化'
                        diagnostics.append(attempt)
                        continue
                    had_ok = backend.had_success
                    img = backend.capture()
                    if img is None and had_ok and backend.reconnect():
                        attempt['reconnected'] = True
                        img = backend.capture()
                    if img is not None:
                        self.capture_mode = 'mumu_ipc'
                        return img
                    attempt['error'] = 'MuMu IPC 截图返回空帧'
                elif mode == 'ld_opengl':
                    backend = self._ld_opengl
                    if backend is None or backend.disabled:
                        attempt['error'] = '雷电 OpenGL 截图未初始化或已停用'
                        diagnostics.append(attempt)
                        continue
                    had_ok = backend.had_success
                    img = backend.capture(reference_fn=lambda: self._adb_reference_frame(ref_cache))
                    if img is None and had_ok and not backend.disabled and backend.reconnect():
                        attempt['reconnected'] = True
                        img = backend.capture(reference_fn=lambda: self._adb_reference_frame(ref_cache))
                    if img is not None:
                        self.capture_mode = 'ld_opengl'
                        return img
                    attempt['error'] = ('雷电 OpenGL 画面校验未通过，已回退 ADB'
                                        if backend.disabled else '雷电 OpenGL 截图返回空指针')
                elif mode == 'raw':
                    cached = ref_cache.pop('raw', None)
                    if cached is not None:
                        self.capture_mode = 'raw'
                        return cached
                    raw = self.command('exec-out', *self.screencap_args(raw=True))
                    attempt.update(bytes=len(raw), header_hex=raw[:24].hex())
                    img = decode_raw_screenshot(raw)
                    if img is not None:
                        self.capture_mode = 'raw'
                        return img
                    attempt['error'] = '原始截图格式无效或长度不匹配'
                elif mode == 'direct':
                    cached = ref_cache.pop('direct', None)
                    if cached is not None:
                        self.capture_mode = 'direct'
                        return cached
                    raw = self.command('exec-out', *self.screencap_args(raw=False))
                    attempt.update(bytes=len(raw), header_hex=raw[:24].hex())
                    img = decode_screenshot(raw)
                    if img is not None:
                        self.capture_mode = 'direct'
                        return img
                    attempt['error'] = '截图内容为空或无法解码为 PNG 图片'
                else:
                    raw = self.screenshot_file()
                    attempt.update(bytes=len(raw), header_hex=raw[:24].hex())
                    img = decode_screenshot(raw)
                    if img is not None:
                        self.capture_mode = 'file'
                        return img
                    attempt['error'] = '截图内容为空或无法解码为 PNG 图片'
            except (DeviceError, OSError) as e:
                attempt['error'] = str(e)
            diagnostics.append(attempt)
        count_text = '两种' if len(diagnostics) == 2 else f'{len(diagnostics)} 种'
        message = (f'模拟器画面读取失败，{count_text}截图方式均未成功。\n'
                   f'请在“连接设置”中选择当前运行的{EMULATORS[self.emulator]}安装目录，'
                   '重启对应模拟器后再点“检测连接 / 识别画面”。')
        try:
            path = ensure_data() / f'连接诊断-{datetime.now():%Y%m%d-%H%M%S-%f}.json'
            report = dict(emulator=self.emulator, adb=str(self.adb), device=self.serial, attempts=diagnostics,
                          logical_display=self.display_id, capture_display=self.capture_display_id)
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
            message += f'\n仍失败时，请提供此诊断文件：\n{path}'
        except OSError:
            message += '\n' + '\n'.join(item['error'] for item in diagnostics)
        raise DeviceError(message)

    def capture(self):
        img = self.capture_image()
        h, w = img.shape[:2]
        try:
            if self.viewport is None or (w,h) != (self.width,self.height):
                self.viewport = game_viewport(img)
        except ValueError as e:
            raise DeviceError(str(e)) from e
        self.width, self.height = w, h
        return self.viewport.normalize(img)

    def xy(self, x, y):
        if not self.viewport:
            raise DeviceError('请先读取模拟器画面，再执行点击。')
        return self.viewport.xy(x,y)

    def tap(self, x, y):
        a, b = self.xy(x, y)
        if self.capture_mode == 'mumu_ipc' and self._mumu_ipc is not None and self._mumu_ipc.tap(a, b):
            return
        self.input_command('tap', a, b)

    def swipe(self, x1, y1, x2, y2, milliseconds=500):
        a, b = self.xy(x1, y1)
        c, d = self.xy(x2, y2)
        if self.capture_mode == 'mumu_ipc' and self._mumu_ipc is not None:
            if self._mumu_ipc.swipe(a, b, c, d, milliseconds):
                return
            if self._closed:
                raise DeviceError('模拟器连接已关闭。')
        timeout = max(12, math.ceil(max(0.0, float(milliseconds)) / 1000.0) + 10)
        self.input_command('swipe', a, b, c, d, milliseconds, timeout=timeout)

    def back(self):
        self.input_command('keyevent', 4)

    def input_command(self, *args, timeout=12):
        if self.display_id == 0:
            self.shell_command('input', *args, timeout=timeout)
        else:
            self.shell_command('input', '-d', str(self.display_id), *args, timeout=timeout)
