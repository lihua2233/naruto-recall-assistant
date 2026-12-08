"""可暂停的页面状态机。只在识别到相应页面时发出操作。"""
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
import csv
import difflib
import json
import math
import re
import threading
import time
import cv2
import numpy as np
from .device import DeviceError
from .paths import ensure_data, atomic_text
from .vision import (LABELS, ACCOUNTS, account_channel, compact,
                     is_novice_activity_hand, is_unlocked_main_lobby,
                     role_present, under_maintenance, screen_changed)

SPEED_MODES = {'fast': '极速模式', 'steady': '稳健模式'}
UNLOCKED_LOBBY_SKIP_REASON = '主界面已解锁（未经过教学战斗），已点齿轮退出并跳过'
SERVER_FULL_SKIP_REASON = '跳过：服务器注册已满'
MAX_CONSECUTIVE_FULL_SKIPS = 10
_HAND_SAME_RADIUS = 65.0
_DIALOG_SAME_RATIO = .78
_POPUP_SAME_JACCARD = .45
_BATTLE_TIP_HINTS = ('通灵', '特殊资源', '进入冷却', '效果不同', '使用时机')
_ARENA_TOOLTIP_TERMS = (
    '为一个赛季', '战斗训练任务', '实力相近', '每周任务',
    '大量金币', '提升段位', '完成周任务', '专属忍者', '名忍者后开启',
)


@dataclass
class _PageWait:
    kind: str
    tag: str = 'page'
    words: frozenset = frozenset()
    text: str = ''
    hand: tuple | None = None
    group: tuple | None = None
    panel: np.ndarray | None = None
    miss_count: int = 0
    logged: bool = False
    armed_at: float = 0.0


def _dialog_text(ob):
    items = [w for w in ob.words if 490 <= w.y <= 670 and w.score >= .55]
    items.sort(key=lambda w: (round(w.y / 25), w.x))
    return ''.join(compact(w.text) for w in items)


def _popup_words(ob):
    result = set()
    for w in ob.words:
        if w.score >= .65 and w.y <= 620:
            text = compact(w.text)
            if len(text) >= 2:
                result.add(text)
    return frozenset(result)


def _cjk_count(text):
    return sum(1 for ch in text if '\u4e00' <= ch <= '\u9fff')


def _battle_prompt(ob):
    """Collect upper and lower battle tutorial prompts while ignoring HUD headers and damage numbers."""
    items = [
        w for w in ob.words
        if 80 <= w.y <= 640 and w.score >= .60 and _cjk_count(compact(w.text)) >= 3
    ]
    items.sort(key=lambda w: (round(w.y / 25), w.x))
    return ''.join(compact(w.text) for w in items)


def _battle_tip_text(ob):
    """Extract multi-line summon/scroll explanation text, tolerating OCR jitter on 兽."""
    items = []
    for w in ob.words:
        if w.score < .55 or not (70 <= w.y <= 360):
            continue
        text = compact(w.text)
        if '通灵兽和秘卷' in text or ('秘卷' in text and any(h in text for h in _BATTLE_TIP_HINTS)):
            items.append(w)
    items.sort(key=lambda w: (round(w.y / 25), w.x))
    return ''.join(compact(w.text) for w in items)


def _has_arena_tooltips(ob):
    """Detect post-battle 决斗场 feature tooltip boxes (wrapped 6-10 char lines)."""
    if ob.has(*_ARENA_TOOLTIP_TERMS):
        return True
    if sum(1 for w in ob.words if len(compact(w.text)) > 12) >= 2:
        return True
    body_lines = [
        w for w in ob.words
        if (w.score >= .60 and 140 <= w.y <= 555 and 140 <= w.x <= 1140 and
            len(compact(w.text)) >= 6 and '荣耀' not in w.text)
    ]
    return len(body_lines) >= 2


def _crop_gray(img, y1, y2, x1, x2):
    if img is None or img.size == 0:
        return None
    h, w = img.shape[:2]
    roi = img[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
    if not roi.size:
        return None
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
    return cv2.resize(gray, (max(1, roi.shape[1] // 4), max(1, roi.shape[0] // 4)),
                      interpolation=cv2.INTER_AREA)


def _gray_panel_same(before, after):
    if before is None or after is None or before.shape != after.shape:
        return False
    return float(np.mean(cv2.absdiff(before, after) > 18)) <= .015

def _frames_identical(before, after):
    """Strict downsampled pixel comparison for static-frame OCR skip and scroll stability."""
    if before is None or after is None or before.shape != after.shape:
        return False
    if before is after:
        return True
    a = cv2.resize(cv2.cvtColor(before, cv2.COLOR_BGR2GRAY), (320, 180), interpolation=cv2.INTER_AREA)
    b = cv2.resize(cv2.cvtColor(after, cv2.COLOR_BGR2GRAY), (320, 180), interpolation=cv2.INTER_AREA)
    diff = cv2.absdiff(a, b)
    panel = diff[122:170, 17:305]
    return bool(np.mean(diff > 10) < .003 and np.mean(panel > 10) < .002)

def _fast_adb_wait(seconds):
    if seconds <= 0:
        return 0.
    if seconds < .3:
        return seconds
    if abs(seconds - .55) < 1e-6:
        return .25
    return max(.15, seconds * .5)

class Stopped(Exception):
    pass

class ReselectServer(Exception):
    """连续多个区服注册已满，停止任务并提示用户重新选择起始区号。"""
    pass

class FlowError(RuntimeError):
    pass

class Reobserve(Exception):
    """暂停期间界面可能变化，旧观察作废。"""
    pass

@dataclass
class RunConfig:
    start: int
    count: int
    timeout: int = 90
    mode: str = 'create'
    login_start: str = 'first'
    account_type: str = 'qq'
    speed_mode: str = 'fast'

    def validate(self):
        if self.account_type not in ACCOUNTS:
            raise ValueError('请选择 QQ 或微信。')
        if self.mode not in ('create', 'login'):
            raise ValueError('任务模式无效。')
        if self.login_start not in ('first', 'choose'):
            raise ValueError('换区登录起始方式无效。')
        if self.speed_mode not in SPEED_MODES:
            raise ValueError('运行速度模式无效。')
        if not 1 <= self.start <= 99999:
            raise ValueError('起始区号应为 1～99999 的整数。')
        if not 1 <= self.count <= 9999:
            raise ValueError('创建数量应为 1～9999 的整数。')
        if not 30 <= self.timeout <= 600:
            raise ValueError('等待时限应为 30～600 秒。')

class Controller:
    def __init__(self):
        self.stopped = threading.Event()
        self.running = threading.Event()
        self.running.set()
        self.revision = 0
        self.lock = threading.Lock()

    def pause(self):
        with self.lock:
            if self.running.is_set() and not self.stopped.is_set():
                self.revision += 1
                self.running.clear()

    def resume(self):
        with self.lock:
            if not self.running.is_set() and not self.stopped.is_set():
                self.revision += 1
                self.running.set()

    def stop(self):
        with self.lock:
            self.stopped.set()
            self.running.set()

    def check(self):
        while not self.running.wait(.1):
            if self.stopped.is_set():
                raise Stopped()
        if self.stopped.is_set():
            raise Stopped()

    def sleep(self, seconds):
        remaining = seconds
        while remaining > 0:
            self.check()
            delta = min(.08, remaining)
            if self.stopped.wait(delta):
                raise Stopped()
            remaining -= delta

PHASES = {
    'open': '打开区服列表', 'group': '寻找区服分组', 'card': '检查目标区服',
    'start': '进入目标区服', 'entry': '创建角色与初始引导', 'battle': '完成教学战斗',
    'post': '处理战后引导', 'exit': '返回登录页面',
    'owned_open': '打开拥有角色列表', 'owned_reset': '回到拥有角色列表起点',
    'owned_scan': '读取拥有角色区服', 'owned_find': '寻找下一个区服',
    'owned_select': '等待选择起始区服',
    'owned_start': '核对区号并登录', 'owned_entry': '处理登录奖励与回归页面',
    'owned_exit': '退出当前区服', 'owned_done': '全部区服已完成',
}

COMBO_ACTIONS = (
    ('普通攻击 1 / 4', (1144, 590), .3, 0),
    ('普通攻击 2 / 4', (1144, 590), .3, 0),
    ('普通攻击 3 / 4', (1144, 590), .3, 0),
    ('普通攻击 4 / 4', (1144, 590), .3, 0),
    ('长按普通攻击 3 秒', (1144, 590), .45, 3000),
    ('释放一技能', (1006, 640), 0, 0),
    ('释放二技能', (1027, 501), .2, 0),
)

class Engine:
    def __init__(self, device, vision, config, emit, control=None, *, initial_ob=None):
        config.validate()
        self.device, self.vision, self.cfg, self.emit = device, vision, config, emit
        self.control = control or Controller()
        self.ob_revision = self.control.revision
        self.server, self.completed, self.skipped = config.start, 0, 0
        self.phase = 'open'
        self.group = None
        self.records = []
        self.ob = None
        self.seen_victory = False
        self.unlocked_lobby_exit = False
        self.consecutive_full_skips = 0
        self.consecutive_full_servers = []
        self._server_full_skip = False
        self.combo_index = 0
        self.combo_started = False
        self.attack_finished = False
        self.difficulty_selected = False
        self.post_seen = set()
        self.last_signature = None
        self.last_progress = time.monotonic()
        self.phase_start = time.monotonic()
        self.last_scroll_ranges = None
        self.scroll_repeats = 0
        self.selection_attempts = 0
        self.logout_requested = self.settings_verified = False
        self.saved_records = -1
        self.write_errors = {}
        self.step_wait = 0.
        self.auth_choice = None
        self._pending_ob = initial_ob
        self._pending_frame = None
        self._last_ocr_ob = None
        self._last_ocr_phase = None
        self._last_ocr_time = 0.
        self._step_acted = False
        self._last_step_acted = False
        self._tap_seq = 0
        self._awaiting_page = None
        self._retry_wait_anchor = None
        base = ensure_data()
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        for suffix in ('', *(f'-{i}' for i in range(1, 100))):
            candidate = base / f'{stamp}{suffix}'
            try:
                candidate.mkdir()
                self.run_dir = candidate
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError(f'无法创建运行记录目录：{base / stamp}')
        self.logfile = self.run_dir / '运行日志.txt'

    def log(self, message):
        line = f'{datetime.now():%H:%M:%S}  {message}'
        try:
            with self.logfile.open('a', encoding='utf-8') as f:
                f.write(line+'\n')
            self.write_errors.pop(self.logfile.name, None)
        except OSError as error:
            self.write_warning(self.logfile.name, error)
        self.emit('log', line)

    def write_warning(self, name, error):
        message = f'{name} 未能保存：{error}'
        if self.write_errors.get(name) != message:
            self.emit('log', message)
        self.write_errors[name] = message

    def snapshot(self):
        return dict(config=asdict(self.cfg), server=self.server, completed=self.completed,
                    skipped=self.skipped, phase=self.phase, records=self.records,
                    auth_choice=self.auth_choice, write_errors=list(self.write_errors.values()),
                    seen_victory=self.seen_victory, unlocked_lobby_exit=self.unlocked_lobby_exit,
                    consecutive_full_skips=self.consecutive_full_skips,
                    combo_index=self.combo_index, attack_finished=self.attack_finished)

    def save(self):
        name = '区服结果.csv'
        if self.saved_records != len(self.records):
            try:
                with atomic_text(self.run_dir / name, 'utf-8-sig') as stream:
                    writer = csv.writer(stream)
                    writer.writerow(['区服', '结果', '时间'])
                    writer.writerows((r['server'], r['result'], r['time']) for r in self.records)
                self.saved_records = len(self.records)
                self.write_errors.pop(name, None)
            except OSError as error:
                self.write_warning(name, error)
        name = '进度.json'
        try:
            with atomic_text(self.run_dir / name) as stream:
                json.dump(self.snapshot(), stream, ensure_ascii=False, indent=2)
            self.write_errors.pop(name, None)
        except OSError as error:
            self.write_warning(name, error)

    def server_label(self):
        return f'{self.server} 区'

    def progress(self):
        self.emit('progress', dict(server=self.server, completed=self.completed,
                                   skipped=self.skipped, target=self.cfg.count,
                                   phase=PHASES[self.phase], directory=str(self.run_dir)))

    def _is_fast(self):
        return self.cfg.speed_mode == 'fast'

    def _fast_capture(self):
        return bool(getattr(self.device, 'is_fast_capture', False))

    def _clear_ocr_cache(self):
        self._last_ocr_ob = None
        self._last_ocr_phase = None
        self._last_ocr_time = 0.

    def _clear_frame_cache(self):
        self._pending_ob = None
        self._pending_frame = None
        self._clear_ocr_cache()

    def _wait_for_new_page(self):
        return self.cfg.mode == 'create' or bool(getattr(self, 'tutorial', False))

    def _clear_page_wait(self):
        self._awaiting_page = None
        self._retry_wait_anchor = None

    def _arm_page_wait(self, ob, tag='page', *, group=None):
        anchor, self._retry_wait_anchor = self._retry_wait_anchor, None
        if not self._wait_for_new_page() or ob is None:
            return
        now = time.monotonic()
        same_anchor = anchor is not None and anchor.kind == ob.kind and anchor.tag == tag
        if tag == 'popup':
            self._awaiting_page = _PageWait(
                ob.kind, tag='popup', words=_popup_words(ob),
                panel=_crop_gray(ob.image, 100, 620, 120, 1160),
                armed_at=now,
            )
        elif tag == 'dialog':
            cur_text = _dialog_text(ob)
            text = (anchor.text if (same_anchor and anchor.text and cur_text and
                                    difflib.SequenceMatcher(None, anchor.text, cur_text).ratio() >= _DIALOG_SAME_RATIO)
                    else cur_text)
            self._awaiting_page = _PageWait(
                'dialog', tag='dialog', text=text,
                panel=_crop_gray(ob.image, 490, 680, 70, 1220),
                armed_at=now,
            )
        elif tag == 'hand':
            hand = ob.hand
            if (same_anchor and anchor.hand is not None and ob.hand is not None and
                    math.hypot(ob.hand[0] - anchor.hand[0], ob.hand[1] - anchor.hand[1]) <= _HAND_SAME_RADIUS):
                hand = anchor.hand
            cur_prompt = _battle_prompt(ob) if ob.kind == 'battle' else ''
            text = (anchor.text if (same_anchor and ob.kind == 'battle' and anchor.text and cur_prompt and
                                    difflib.SequenceMatcher(None, anchor.text, cur_prompt).ratio() >= _DIALOG_SAME_RATIO)
                    else cur_prompt)
            self._awaiting_page = _PageWait(
                ob.kind, tag='hand', hand=hand, text=text, armed_at=now,
            )
        elif tag == 'battle_tip':
            cur_tip = _battle_tip_text(ob)
            text = (anchor.text if (same_anchor and anchor.text and cur_tip and
                                    difflib.SequenceMatcher(None, anchor.text, cur_tip).ratio() >= _DIALOG_SAME_RATIO)
                    else cur_tip)
            self._awaiting_page = _PageWait(
                'battle', tag='battle_tip', text=text, armed_at=now,
            )
        elif tag == 'group':
            self._awaiting_page = _PageWait('servers', tag='group', group=group, armed_at=now)
        else:
            self._awaiting_page = _PageWait(ob.kind, tag=tag, armed_at=now)

    def _page_wait_retry_seconds(self, wait):
        """Return bounded stale-wait retry delay, or None for slow server/load transitions."""
        fast = self._is_fast()
        if wait.tag in ('diff_start', 'start', 'card', 'group'):
            return None
        if wait.tag in ('dialog', 'battle_tip'):
            return 1.2 if fast else 1.6
        if wait.tag == 'hand':
            return (1.5 if fast else 2.0) if wait.kind == 'battle' else (2.0 if fast else 2.5)
        if wait.tag in ('arena_desc', 'arena_back'):
            return 1.5 if fast else 2.0
        if wait.tag == 'popup':
            return 2.0 if fast else 2.5
        if wait.kind == 'victory':
            return 1.2 if fast else 1.6
        if wait.kind in ('reward', 'newcomer', 'tasks', 'match', 'server_full'):
            return 2.0 if fast else 2.5
        if wait.kind == 'logout_confirm':
            return 4.5 if fast else 5.5
        if wait.kind == 'login':
            return 3.0 if fast else 4.0
        return 2.5 if fast else 3.0

    def _log_page_wait(self, wait, ob):
        if not wait.logged:
            wait.logged = True
            self.log(f'已点击，等待新页面出现（当前仍为“{LABELS.get(ob.kind, ob.kind)}”）')

    def _hold_page_wait(self, wait, ob, *, allow_retry=True):
        if allow_retry:
            retry_after = self._page_wait_retry_seconds(wait)
            if retry_after is not None and (time.monotonic() - wait.armed_at) >= retry_after:
                # Do not reset last_progress: retrying a stuck page must still honor cfg.timeout.
                self._retry_wait_anchor = wait
                self._awaiting_page = None
                self.log(f'等待 {retry_after:.1f} 秒后页面仍未切换（“{LABELS.get(ob.kind, ob.kind)}”），重新点击')
                return False
        self._log_page_wait(wait, ob)
        return True

    def _is_waiting_for_new_page(self, ob):
        wait = self._awaiting_page
        if not self._wait_for_new_page():
            self._clear_page_wait()
            return False
        if wait is None:
            return False
        effective_hand = None if is_novice_activity_hand(ob) else ob.hand
        if ob.kind == 'unknown' and effective_hand is None:
            return True
        if wait.tag == 'group':
            if ob.kind != 'servers':
                self._clear_page_wait()
                self.last_progress = time.monotonic()
            return False
        if wait.tag == 'popup':
            if ob.kind == wait.kind:
                cur_words = _popup_words(ob)
                if wait.words and cur_words:
                    same = (len(wait.words & cur_words) / len(wait.words | cur_words)) >= _POPUP_SAME_JACCARD
                else:
                    same = _gray_panel_same(wait.panel, _crop_gray(ob.image, 100, 620, 120, 1160))
                if same:
                    return self._hold_page_wait(wait, ob)
        elif wait.tag == 'dialog':
            if ob.kind == 'dialog':
                cur_text = _dialog_text(ob)
                if wait.text and cur_text:
                    same = difflib.SequenceMatcher(None, wait.text, cur_text).ratio() >= _DIALOG_SAME_RATIO
                else:
                    same = _gray_panel_same(wait.panel, _crop_gray(ob.image, 490, 680, 70, 1220))
                if same:
                    return self._hold_page_wait(wait, ob)
        elif wait.tag == 'hand':
            if ob.kind == wait.kind:
                if ob.kind == 'battle':
                    cur_prompt = _battle_prompt(ob)
                    if (ob.has('接下来试着击败', '试着击败伊鲁卡') or
                            bool(_battle_tip_text(ob)) or
                            (wait.text and cur_prompt and
                             difflib.SequenceMatcher(None, wait.text, cur_prompt).ratio() < _DIALOG_SAME_RATIO)):
                        self._clear_page_wait()
                        self.last_progress = time.monotonic()
                        return False
                if ob.kind == 'main' and ((self.phase == 'post' and 'tasks' in self.post_seen) or
                                          (self.phase == 'entry' and is_unlocked_main_lobby(ob))):
                    self._clear_page_wait()
                    self.last_progress = time.monotonic()
                    return False
                if effective_hand is None:
                    if self.phase == 'post' and ob.kind == 'arena':
                        wait.miss_count += 1
                        if wait.miss_count >= 2:
                            self._clear_page_wait()
                            self.last_progress = time.monotonic()
                            return False
                    return self._hold_page_wait(wait, ob, allow_retry=False)
                wait.miss_count = 0
                if (wait.hand is not None and
                        math.hypot(effective_hand[0] - wait.hand[0], effective_hand[1] - wait.hand[1]) <= _HAND_SAME_RADIUS):
                    return self._hold_page_wait(wait, ob)
        elif wait.tag == 'battle_tip':
            cur_tip = _battle_tip_text(ob) if ob.kind == 'battle' else ''
            if (ob.kind == 'battle' and effective_hand is None and cur_tip and
                    not ob.has('接下来试着击败', '试着击败伊鲁卡')):
                if not wait.text or difflib.SequenceMatcher(None, wait.text, cur_tip).ratio() >= _DIALOG_SAME_RATIO:
                    return self._hold_page_wait(wait, ob)
        elif wait.tag == 'arena_desc':
            if ob.kind == 'arena' and effective_hand is None and _has_arena_tooltips(ob):
                return self._hold_page_wait(wait, ob)
        elif wait.tag == 'arena_back':
            if ob.kind == 'arena' and effective_hand is None and not _has_arena_tooltips(ob):
                return self._hold_page_wait(wait, ob)
        elif ob.kind == wait.kind:
            return self._hold_page_wait(wait, ob)
        self._clear_page_wait()
        self.last_progress = time.monotonic()
        return False

    def _needs_hand(self):
        return (self.phase in ('entry', 'post') or
                (self.phase == 'battle' and not self.combo_started))

    def move(self, phase):
        self.phase = phase
        self.last_signature = None
        self._retry_wait_anchor = None
        self._clear_ocr_cache()
        self.last_progress = self.phase_start = time.monotonic()
        self.log(f'{self.server_label()} · {PHASES[phase]}')
        self.save()
        self.progress()

    def tap(self, point, label, wait=.55, *, adaptive=True):
        self.check_action()
        before = None
        if adaptive:
            before = (self._pending_frame if self._pending_frame is not None else
                      (self.ob.image if self.ob is not None else None))
        self._step_acted = True
        self._tap_seq += 1
        self._pending_frame = None
        self._clear_ocr_cache()
        self.log(label)
        self.device.tap(*point)
        self.settle(wait, before=before, adaptive=adaptive)

    def long_press(self, point, duration_ms, label, wait=.55, *, adaptive=True):
        self.check_action()
        before = None
        if adaptive:
            before = (self._pending_frame if self._pending_frame is not None else
                      (self.ob.image if self.ob is not None else None))
        self._step_acted = True
        self._tap_seq += 1
        self._pending_frame = None
        self._clear_ocr_cache()
        self.log(label)
        x, y = point
        self.device.swipe(x, y, x, y, int(duration_ms))
        self.settle(wait, before=before, adaptive=adaptive)

    def settle(self, seconds, *, before=None, kind='tap', adaptive=True):
        if not adaptive or not self._is_fast():
            self.control.sleep(seconds)
            self.step_wait += seconds
            return
        if seconds <= 0:
            return
        if before is not None and self._fast_capture():
            floor = min(seconds, .14 if (seconds >= .9 or kind == 'swipe') else .10)
            poll_interval = .045
            stabilize = .06
            start = time.monotonic()
            self.control.sleep(floor)
            elapsed = floor
            last_frame = None
            while True:
                self.check_action()
                frame = self.device.capture()
                self.check_action()
                last_frame = frame
                if screen_changed(before, frame):
                    self.control.sleep(stabilize)
                    elapsed += stabilize
                    self.check_action()
                    fresh = self.device.capture()
                    self.check_action()
                    self._pending_frame = fresh
                    self.step_wait += max(elapsed, time.monotonic() - start)
                    return
                remaining = seconds - max(elapsed, time.monotonic() - start)
                if remaining <= 1e-9:
                    self._pending_frame = last_frame
                    self.step_wait += max(elapsed, time.monotonic() - start)
                    return
                pause = min(poll_interval, remaining)
                self.control.sleep(pause)
                elapsed += pause
        wait = _fast_adb_wait(seconds)
        self.control.sleep(wait)
        self.step_wait += wait

    def observe_frame(self, image):
        return self.vision.observe(image, detect_hand=self._needs_hand())

    def validate_observation(self, ob):
        if ob.error:
            raise FlowError(ob.error)
        if ob.kind == 'auth':
            raise FlowError('游戏已退回账号授权页，请手动登录同一账号后再点击继续。')

    def validate_auth_choice(self, choice):
        from .auth import AUTH_OPTIONS
        account = AUTH_OPTIONS[choice][1]
        has_progress = bool(self.records or getattr(self, 'servers', []) or
                            self.phase not in ('open', 'owned_open'))
        if has_progress and (account != self.cfg.account_type or
                             (self.auth_choice is not None and choice != self.auth_choice)):
            raise FlowError('所选登录入口与当前任务不一致。为避免混用区服清单，请停止任务后重新开始；恢复任务请选择原来的平台和账号。')
    def select_auth_account(self, choice):
        from .auth import AUTH_OPTIONS
        self.validate_auth_choice(choice)
        account = AUTH_OPTIONS[choice][1]
        reused = self.auth_choice == choice
        self.auth_choice = choice
        self.cfg.account_type = self.vision.account_type = account
        self._clear_ocr_cache()
        prefix = '沿用本次任务登录入口' if reused else '用户选择登录入口'
        self.log(f'{prefix}：{AUTH_OPTIONS[choice][0]}')
        self.emit('auth_account', account)
        self.save()

    def on_auth_start(self):
        pass

    def on_auth_finished(self, ob=None):
        if (self.phase == 'exit' and self.settings_verified and self.logout_requested and
                ob is not None and ob.kind in ('login', 'servers')):
            self.finish_created()
            return
        if self.phase not in ('open', 'group', 'card', 'start'):
            raise FlowError('已返回开始游戏页，当前创建教学尚未完成，请确认游戏进度后重新开始任务。')
        self.move('open')

    def recover_auth(self, ob):
        from .auth import AuthSession
        self._clear_frame_cache()
        self._clear_page_wait()
        self._step_acted = self._last_step_acted = False
        self.on_auth_start()
        self.save()
        session = AuthSession(self.device, self.vision, self.control, self.emit,
                              self.select_auth_account, owner=self,
                              preset_choice=self.auth_choice)
        self.ob = session.run(ob)
        self._clear_frame_cache()
        self._clear_page_wait()
        self.log('已确认返回开始游戏页面，恢复任务。')
        self.on_auth_finished(self.ob)
        self.emit('auth_status', '运行中')
        self.last_progress = self.phase_start = time.monotonic()

    def check_action(self):
        self.control.check()
        if self.ob_revision != self.control.revision:
            raise Reobserve()

    def tap_word(self, word, label, wait=.55, *, adaptive=True):
        if word:
            self.tap((word.x, word.y), label, wait, adaptive=adaptive)
            return True
        return False

    def advance_dialog(self, ob, label):
        # Middle-right of the game surface, above the dialogue panel.
        point = (960, 360)
        before = ob.image
        fast = self._is_fast()
        if self._wait_for_new_page():
            self.check_action()
            if time.monotonic() - self.last_progress >= self.cfg.timeout:
                raise FlowError(f'对话点击后画面持续未变化，已达到 {self.cfg.timeout} 秒等待上限。')
            self.tap(point, label, .45 if fast else .5, adaptive=False)
            self._arm_page_wait(ob, 'dialog')
            self.check_action()
            after = self.device.capture()
            self.check_action()
            self.emit('preview', after)
            self._pending_frame = after
            return
        # Compare pixels directly after waiting; full OCR on each retry would
        # otherwise turn the requested interval into several seconds.
        fast_cap = fast and self._fast_capture()
        max_attempts = max(1, self.cfg.timeout * (4 if fast else 2))
        for attempt in range(max_attempts):
            self.check_action()
            if time.monotonic() - self.last_progress >= self.cfg.timeout:
                break
            tap_label = label if attempt == 0 else '对话画面未变化，再次点击中间偏右'
            if fast_cap:
                floor, max_wait, poll_interval = .10, .45, .045
                attempt_start = time.monotonic()
                self.tap(point, tap_label, floor, adaptive=False)
                elapsed = floor
                while True:
                    self.check_action()
                    after = self.device.capture()
                    self.check_action()
                    if screen_changed(before, after):
                        self.emit('preview', after)
                        self._pending_frame = after
                        self.last_progress = time.monotonic()
                        self.log('对话画面已变化，重新识别下一步。')
                        return
                    remaining = max_wait - max(elapsed, time.monotonic() - attempt_start)
                    if remaining <= 1e-9:
                        self.emit('preview', after)
                        break
                    pause = min(poll_interval, remaining)
                    self.settle(pause, adaptive=False)
                    elapsed += pause
            else:
                self.tap(point, tap_label, .25 if fast else .5, adaptive=False)
                self.check_action()
                after = self.device.capture()
                self.check_action()
                self.emit('preview', after)
                if screen_changed(before, after):
                    self._pending_frame = after
                    self.last_progress = time.monotonic()
                    self.log('对话画面已变化，重新识别下一步。')
                    return
        raise FlowError(f'对话点击后画面持续未变化，已达到 {self.cfg.timeout} 秒等待上限。')

    def fault(self, reason):
        self._clear_frame_cache()
        self._clear_page_wait()
        self._step_acted = self._last_step_acted = False
        self.control.pause()
        path = ''
        if self.ob is not None:
            path = str(self.run_dir / f'异常-{self.server_label()}-{datetime.now():%H%M%S}.png')
            ok, data = cv2.imencode('.png', self.ob.image)
            if ok:
                try:
                    data.tofile(path)
                except OSError as error:
                    self.write_warning(Path(path).name, error)
                    path = ''
        self.log(f'已暂停：{reason}')
        self.save()
        self.emit('fault', dict(server=self.server_label(), phase=PHASES[self.phase], reason=reason,
                                completed=self.completed, target=self.cfg.count, screenshot=path))
        self.control.check()
        self.on_resume()
        self.log('已手动继续，将重新识别当前页面。')

    def on_resume(self):
        self._clear_frame_cache()
        self._clear_page_wait()
        self._step_acted = self._last_step_acted = False
        self.last_progress = self.phase_start = time.monotonic()
        self.last_signature = self.last_scroll_ranges = None
        self.scroll_repeats = self.selection_attempts = 0

    def task_pending(self):
        return self.completed < self.cfg.count

    def start_message(self):
        return f'任务开始：从 {self.server} 区起，完成 {self.cfg.count} 个新角色。'

    def completion_message(self):
        return f'任务完成：新建 {self.completed} 个，跳过已有角色 {self.skipped} 个。'

    def run(self):
        self.log(self.start_message())
        self.progress()
        self.save()
        try:
            while self.task_pending():
                self.control.check()
                revision = self.control.revision
                if revision != self.ob_revision:
                    self.on_resume()
                try:
                    self.step_wait = 0.
                    self._step_acted = False
                    self.ob_revision = revision
                    now = time.monotonic()
                    skipped_ocr = False
                    if (self._pending_ob is not None and
                            (not self._needs_hand() or self._pending_ob.hand is not None)):
                        self.ob = self._pending_ob
                        self._pending_ob = None
                        self._pending_frame = None
                    else:
                        self._pending_ob = None
                        if self._pending_frame is not None:
                            frame = self._pending_frame
                            self._pending_frame = None
                        else:
                            frame = self.device.capture()
                        self.check_action()
                        if (self._is_fast() and
                                not self._last_step_acted and
                                self._last_ocr_ob is not None and
                                self.phase == self._last_ocr_phase and
                                (now - self._last_ocr_time) < 1.2 and
                                _frames_identical(self._last_ocr_ob.image, frame)):
                            self.ob = self._last_ocr_ob
                            skipped_ocr = True
                        else:
                            self.ob = self.observe_frame(frame)
                            if self.ob.kind == 'return_choice':
                                self._clear_ocr_cache()
                            else:
                                self._last_ocr_ob = self.ob
                                self._last_ocr_phase = self.phase
                                self._last_ocr_time = now
                    if not skipped_ocr:
                        self.emit('preview', self.ob.image)
                        self.emit('page', LABELS.get(self.ob.kind, self.ob.kind))
                    self.check_action()
                    if self.ob.kind == 'auth':
                        self.recover_auth(self.ob)
                        continue
                    self.validate_observation(self.ob)
                    self.check_action()
                    visible_hand = None if is_novice_activity_hand(self.ob) else self.ob.hand
                    wait = self._awaiting_page
                    if (wait is not None and wait.tag == 'hand' and self.ob.kind == wait.kind and
                            wait.hand is not None and
                            (visible_hand is None or
                             math.hypot(visible_hand[0] - wait.hand[0], visible_hand[1] - wait.hand[1]) <= _HAND_SAME_RADIUS)):
                        # Keep a bouncing/blinking same-target hand from resetting last_progress.
                        visible_hand = wait.hand
                    hand = tuple(int(v)//20 for v in visible_hand) if visible_hand else None
                    dlg = _dialog_text(self.ob) if self.ob.kind == 'dialog' else None
                    if (wait is not None and wait.tag == 'dialog' and self.ob.kind == 'dialog' and
                            wait.text and dlg and
                            difflib.SequenceMatcher(None, wait.text, dlg).ratio() >= _DIALOG_SAME_RATIO):
                        dlg = wait.text
                    sig = (self.phase, self.ob.kind, hand, dlg,
                           tuple(w.text for w in self.ob.words if 120 < w.y < 250 and len(w.text) > 8))
                    if sig != self.last_signature:
                        self.last_signature, self.last_progress = sig, time.monotonic()
                    if time.monotonic() - self.last_progress > self.cfg.timeout:
                        raise FlowError(f'在“{PHASES[self.phase]}”等待超过 {self.cfg.timeout} 秒，'
                                        f'当前识别为“{LABELS[self.ob.kind]}”。')
                    limit = max(self.cfg.timeout * 3, 240) if self.phase not in ('group', 'owned_scan', 'owned_reset', 'owned_find') else 1800
                    if time.monotonic() - self.phase_start > limit:
                        raise FlowError(f'“{PHASES[self.phase]}”总耗时超过 {limit} 秒，已暂停避免重复操作。')
                    if not skipped_ocr:
                        try:
                            self.step(self.ob)
                        finally:
                            self._retry_wait_anchor = None
                    self._last_step_acted = self._step_acted
                except Reobserve:
                    self.on_resume()
                    continue
                except (DeviceError, FlowError) as e:
                    self.fault(str(e))
                # Tap/swipe settling already supplies the loop's minimum wait.
                # Keep polling idle pages gently without adding a second delay.
                idle = (.08 if self._fast_capture() else .12) if self._is_fast() else .3
                self.control.sleep(max(0., idle - self.step_wait))
            self.log(self.completion_message())
            terminal = 'done'
        except Stopped:
            self.log('任务已停止。当前游戏页面保留，已完成记录已保存。')
            terminal = 'stopped'
        except ReselectServer as e:
            self.log(str(e))
            terminal = 'reselect_server'
            reselect_payload = dict(
                reason=str(e),
                consecutive=self.consecutive_full_skips,
                skipped_servers=list(self.consecutive_full_servers),
                completed=self.completed,
                skipped=self.skipped,
                directory=str(self.run_dir),
            )
        except Exception as e:
            import traceback
            self.control.pause()
            self.log(traceback.format_exc())
            terminal = 'fatal'
            reason = f'程序遇到异常，已停止操作：{e}\n记录位置：{self.run_dir}'
        self.save()
        if terminal == 'fatal':
            payload = reason
        elif terminal == 'reselect_server':
            reselect_payload['snapshot'] = self.snapshot()
            payload = reselect_payload
        else:
            payload = self.snapshot()
        self.emit(terminal, payload)

    def check_account(self, ob):
        actual = account_channel(ob)
        if actual and actual != self.cfg.account_type:
            raise FlowError(f'当前游戏为{ACCOUNTS[actual]}区，助手选择的是{ACCOUNTS[self.cfg.account_type]}。'
                            '请停止任务，切换“游戏账号”后重新开始。')

    def close_foreground_popup(self, ob):
        """Close a bright foreground announcement, activity, or promo overlay via its red X."""
        if ob.kind == 'announcement':
            self.tap(self.vision.find_popup_close(ob.image) or (1060, 90), '关闭登录公告')
            self._arm_page_wait(ob, 'popup')
            return True
        if ob.kind == 'return_activity':
            self.tap(self.vision.find_popup_close(ob.image) or (1235, 35), '关闭重返木叶活动窗口')
            self._arm_page_wait(ob, 'popup')
            return True
        if ob.kind == 'popup_close':
            close = self.vision.find_popup_close(ob.image)
            if close:
                self.tap(close, '关闭当前活动窗口')
                self._arm_page_wait(ob, 'popup')
                return True
        return False

    def step(self, ob):
        self.check_account(ob)
        if self.server > 99999:
            raise FlowError('区号已超出支持范围。')
        if self.phase == 'post' and not self.seen_victory:
            raise FlowError('未确认胜利结算，无法记为完成。')
        if self._is_waiting_for_new_page(ob):
            return
        if self.phase == 'open':
            if self.close_foreground_popup(ob):
                return
            if ob.kind == 'login':
                if self.tap_word(ob.find('点击换区'), '打开区服列表', adaptive=False):
                    self._arm_page_wait(ob, 'page')
                    self.move('group')
            elif ob.kind == 'servers':
                self.move('group')
            elif ob.kind not in ('loading', 'unknown'):
                raise FlowError('请先将游戏停在“开始游戏”页面，再点继续。')
        elif self.phase == 'group':
            if self.close_foreground_popup(ob):
                return
            self.select_group(ob)
        elif self.phase == 'card':
            if self.close_foreground_popup(ob):
                return
            self.select_card(ob)
        elif self.phase == 'start':
            if self.close_foreground_popup(ob):
                return
            if ob.kind == 'servers':
                if self.selection_attempts >= 3:
                    raise FlowError('已尝试选择目标区服三次，仍停在区服列表，请检查后继续。')
                self.select_card(ob)
            elif ob.kind == 'server_full':
                if self.cfg.mode != 'create':
                    raise FlowError('当前区服提示服务器注册已满，请手动检查后继续。')
                self.move('entry')
                self._dismiss_server_full(ob)
            elif ob.kind == 'login':
                # Verify selected numeric server, rather than clicking after an assumed successful selection.
                nums = ob.login_numbers()
                if str(self.server) not in nums:
                    raise FlowError(f'登录页面区号与目标 {self.server} 不一致，或区号无法识别。')
                if self.tap_word(ob.find('开始游戏'), '开始游戏', 1., adaptive=False):
                    self._arm_page_wait(ob, 'start')
                    self.selection_attempts = 0
                    self.move('entry')
        elif self.phase == 'entry':
            self.entry(ob)
        elif self.phase == 'battle':
            self.battle(ob)
        elif self.phase == 'post':
            self.post(ob)
        elif self.phase == 'exit':
            self.exit_game(ob)
        self._retry_wait_anchor = None

    def select_group(self, ob):
        if ob.kind == 'login':
            if self.tap_word(ob.find('点击换区'), '重新打开区服列表', adaptive=False):
                self._arm_page_wait(ob, 'page')
            return
        if ob.kind != 'servers':
            return
        groups = ob.group_ranges()
        for lo, hi, x, y in groups:
            if lo <= self.server <= hi and 170 < y < 635:
                self.tap((x, y), f'选择 {lo}～{hi} 区分组', adaptive=False)
                self.group = (lo, hi)
                self._arm_page_wait(ob, 'group', group=(lo, hi))
                self.last_scroll_ranges = None
                self.scroll_repeats = 0
                self.move('card')
                return
        if not groups:
            raise FlowError('无法识别左侧区服分组，请确认列表已完整显示。')
        signature = tuple((lo, hi, round(y / 15)) for lo, hi, x, y in groups)
        if signature == self.last_scroll_ranges:
            self.scroll_repeats += 1
        else:
            self.last_progress = time.monotonic()
            self.scroll_repeats = 0
        if self.scroll_repeats >= 3:
            raise FlowError(f'区服列表已无法继续滚动，未找到 {self.server} 区；可能尚未开放或已到列表边界。')
        self.last_scroll_ranges = signature
        self.check_action()
        self._step_acted = True
        self._tap_seq += 1
        self._pending_frame = None
        self._clear_ocr_cache()
        # Android 上的列表滑动等价于鼠标滚轮；不占用桌面鼠标。
        if self.server < min(g[0] for g in groups) or any(g[0] <= self.server <= g[1] and g[3] >= 635 for g in groups):
            self.device.swipe(110, 570, 110, 310, 450)
        else:
            self.device.swipe(110, 310, 110, 570, 450)
        self.log(f'滚动区服列表，寻找 {self.server} 区')
        self.settle(.65, kind='swipe')

    def select_card(self, ob):
        if ob.kind == 'login':
            self.move('open')
            return
        if ob.kind != 'servers':
            return
        try:
            cards = dict(self.vision.read_cards(ob.image, full_words=ob.words))
        except ValueError as error:
            raise FlowError(str(error)) from error
        if self.group and any(not self.group[0] <= n <= self.group[1] for n in cards):
            wait = self._awaiting_page
            if wait is not None and wait.tag == 'group' and wait.group == self.group:
                if not wait.logged:
                    wait.logged = True
                    self.log(f'已选择 {self.group[0]}～{self.group[1]} 区分组，等待区服卡片刷新')
                return
            raise FlowError('当前卡片区号与已选分组不一致，请确认分组是否切换成功。')
        if self._awaiting_page is not None and self._awaiting_page.tag == 'group':
            self._clear_page_wait()
        if self.server not in cards:
            # Incomplete groups (newest servers) must not silently shift to another number.
            raise FlowError(f'当前分组未识别到 {self.server} 区，可能未开放或识别失败。')
        x = cards[self.server]
        if role_present(ob.image, x):
            self.record('跳过：已有角色')
            self.skipped += 1
            self.server += 1
            self.move('card' if self.group and self.server <= self.group[1] else 'group')
            return
        if under_maintenance(ob.image, x):
            raise FlowError(f'{self.server} 区显示灰色维护标记，请处理后继续。')
        self.tap((x, 285), f'选择 {self.server} 区（未发现已有角色标记）', adaptive=False)
        self._arm_page_wait(ob, 'card')
        self.selection_attempts += 1
        self.move('start')

    def _dismiss_server_full(self, ob):
        if self.cfg.mode != 'create':
            raise FlowError('当前区服提示服务器注册已满，请手动检查后继续。')
        btn = self.vision.find_server_full_confirm(ob) or ob.find('确定', region=(420, 380, 860, 540))
        point = (btn.x, btn.y) if btn is not None else (640, 452)
        self._server_full_skip = True
        self.tap(point, f'{self.server} 区服务器注册已满，点击确定跳过该区', adaptive=False)
        self._arm_page_wait(ob, 'page')

    def _complete_server_full_skip(self):
        self._server_full_skip = False
        skipped_server = self.server
        self.skipped += 1
        self.consecutive_full_skips += 1
        self.consecutive_full_servers.append(skipped_server)
        self.record(SERVER_FULL_SKIP_REASON)
        self.reset_tutorial_state()
        self.selection_attempts = 0
        self.group = None
        if self.consecutive_full_skips >= MAX_CONSECUTIVE_FULL_SKIPS:
            first = self.consecutive_full_servers[0]
            last = self.consecutive_full_servers[-1]
            self.progress()
            self.save()
            raise ReselectServer(
                f'已连续跳过 {self.consecutive_full_skips} 个注册已满区服（{first} 区～{last} 区），'
                '请重新选择起始区号后再开始创建。\n'
                '提示：老区通常已满无法创建，建议选择最新四十区。'
            )
        self.server += 1
        self.move('open')

    def entry(self, ob):
        if self.close_foreground_popup(ob):
            return
        if ob.kind == 'server_full':
            self._dismiss_server_full(ob)
            return
        if self._server_full_skip and ob.kind in ('login', 'servers'):
            self._complete_server_full_skip()
            return
        if ob.kind == 'difficulty':
            self._server_full_skip = False
            self.consecutive_full_skips = 0
            self.consecutive_full_servers.clear()
            if not self.difficulty_selected:
                self.tap((665, 562), '选择格斗高手', .55, adaptive=False)
                self.difficulty_selected = True
            else:
                self.tap((1135, 607), '开启格斗高手流程', 1., adaptive=False)
                self._arm_page_wait(ob, 'diff_start')
        elif ob.kind == 'battle':
            self._server_full_skip = False
            self.consecutive_full_skips = 0
            self.consecutive_full_servers.clear()
            self.move('battle')
        elif ob.kind == 'dialog':
            self._server_full_skip = False
            self.consecutive_full_skips = 0
            self.consecutive_full_servers.clear()
            self.advance_dialog(ob, '点击中间偏右，继续初始对话')
        elif ob.kind == 'main' and is_unlocked_main_lobby(ob):
            self.unlocked_lobby_exit = True
            self.log('检测到已解锁主界面（左侧设置齿轮可用），跳过新手活动引导，直接点击齿轮退出。')
            self.move('exit')
        elif ob.hand and ob.kind in ('main', 'arena', 'match', 'unknown'):
            if is_novice_activity_hand(ob):
                return
            self.tap(ob.hand, '跟随初始引导')
            self._arm_page_wait(ob, 'hand')
        elif ob.kind == 'login':
            raise FlowError('进入区服后返回了登录页，请检查是否登录失败。')

    def battle(self, ob):
        if self.close_foreground_popup(ob):
            return
        if ob.kind == 'victory':
            self.attack_finished = True
            self.seen_victory = True
            self.post_seen.add('victory')
            self.tap((640, 645), '确认胜利结算', 1., adaptive=False)
            self._arm_page_wait(ob, 'page')
            self.move('post')
            return
        if ob.kind == 'dialog':
            if self.combo_started and not self.attack_finished:
                self.attack_finished = True
                self.log('检测到击败后的教学对话，停止点击二技能。')
            self.advance_dialog(ob, '点击中间偏右，继续教学对话')
            return
        if ob.kind == 'battle':
            if self.combo_started and ob.has('成功击败', '已击败', '挑战成功', '战斗结束', '到此为止'):
                if not self.attack_finished:
                    self.attack_finished = True
                    self.log('检测到击败结束提示，停止点击二技能，等待后续引导。')
                return
            if self.combo_started:
                if not self.attack_finished:
                    if self.combo_index < len(COMBO_ACTIONS):
                        self.execute_combo()
                    else:
                        self.tap((1027, 501), '持续点击二技能，等待击败提示', .2)
                return
            if ob.has('接下来试着击败', '试着击败伊鲁卡'):
                self.combo_started = True
                if self.combo_index < len(COMBO_ACTIONS):
                    self.execute_combo()
            elif ob.hand:
                self.tap(ob.hand, '点击战斗教学指示按钮', .45)
                self._arm_page_wait(ob, 'hand')
            elif _battle_tip_text(ob):
                self.tap((640, 300), '继续通灵与秘卷说明')
                self._arm_page_wait(ob, 'battle_tip')
        elif ob.kind == 'login':
            raise FlowError('教学中返回了登录页，请检查连接状态。')

    def execute_combo(self):
        # Keep a checkpoint per action so a paused sequence resumes at the next action.
        while self.combo_index < len(COMBO_ACTIONS):
            label, point, delay, hold_ms = COMBO_ACTIONS[self.combo_index]
            if hold_ms > 0:
                self.long_press(point, hold_ms, label, delay, adaptive=False)
            else:
                self.tap(point, label, delay, adaptive=False)
            self.combo_index += 1
            # No programmed delay or checkpoint write between the two skills.
            if delay != 0 or self.combo_index == len(COMBO_ACTIONS):
                self.save()
        self.log('首轮连招已执行，继续识别战斗画面并重复点击二技能。')

    def post(self, ob):
        if not self.seen_victory:
            raise FlowError('未确认胜利结算，无法记为完成。')
        if self.close_foreground_popup(ob):
            return
        if ob.kind == 'victory':
            self.tap((640, 645), '继续离开胜利结算', 1., adaptive=False)
            self._arm_page_wait(ob, 'page')
        elif ob.kind == 'reward':
            self.tap((640, 650), '关闭战后奖励说明')
            self._arm_page_wait(ob, 'page')
            self.post_seen.add('reward')
        elif ob.kind == 'match':
            self.tap((1238, 27), '关闭忍术对战页面')
            self._arm_page_wait(ob, 'page')
        elif ob.kind == 'newcomer':
            self.tap(ob.hand or (64, 292), '查看新手教学说明')
            self._arm_page_wait(ob, 'page')
            self.post_seen.add('newcomer')
        elif ob.kind == 'tasks':
            self.tap(ob.hand or (1103, 177), '完成新手教学入口引导')
            self._arm_page_wait(ob, 'page')
            self.post_seen.add('tasks')
        elif ob.kind == 'arena':
            if ob.hand:
                self.tap(ob.hand, '跟随战后决斗场引导')
                self._arm_page_wait(ob, 'hand')
            elif _has_arena_tooltips(ob):
                self.tap((640, 310), '关闭决斗场功能说明')
                self._arm_page_wait(ob, 'arena_desc')
            elif 'tasks' in self.post_seen:
                self.tap((1238, 27), '返回木叶主界面')
                self._arm_page_wait(ob, 'arena_back')
        elif ob.kind == 'dialog':
            self.advance_dialog(ob, '点击中间偏右，继续战后对话')
        elif ob.kind == 'main':
            # The adventure hand remaining in the village is outside the agreed scope.
            if 'tasks' not in self.post_seen:
                raise FlowError('已返回主界面，但未确认新手教学说明已处理；请检查后再继续。')
            self.move('exit')
        elif ob.hand and not is_novice_activity_hand(ob):
            self.tap(ob.hand, '跟随后续引导')
            self._arm_page_wait(ob, 'hand')
        elif ob.kind == 'login':
            raise FlowError('战后引导尚未确认完成，但已回到登录页；请手动检查当前角色。')

    def exit_game(self, ob):
        if self.close_foreground_popup(ob):
            return
        if ob.kind == 'main':
            self.tap((55, 148), '打开设置')
            self._arm_page_wait(ob, 'page')
        elif ob.kind == 'settings':
            if self.tap_word(ob.find('重新登录', '重新登陆'), '点击重新登录'):
                self._arm_page_wait(ob, 'page')
                self.settings_verified = True
        elif ob.kind == 'logout_confirm':
            if self.settings_verified and self.tap_word(ob.find('确定', region=(350, 390, 650, 520)), '确认返回登录界面', 1., adaptive=False):
                self._arm_page_wait(ob, 'page')
                self.logout_requested = True
        elif ob.kind == 'login':
            self.finish_created()

    def reset_tutorial_state(self):
        self.seen_victory = self.combo_started = self.attack_finished = False
        self.unlocked_lobby_exit = False
        self._server_full_skip = False
        self.combo_index = 0
        self.difficulty_selected = False
        self.post_seen.clear()
        self._clear_page_wait()

    def finish_created(self):
        if self.seen_victory and 'tasks' in self.post_seen and self.settings_verified and self.logout_requested:
            self.completed += 1
            self.consecutive_full_skips = 0
            self.consecutive_full_servers.clear()
            self.record('创建完成')
        elif self.unlocked_lobby_exit and not self.seen_victory and self.settings_verified and self.logout_requested:
            self.skipped += 1
            self.record(UNLOCKED_LOBBY_SKIP_REASON)
        else:
            raise FlowError('未确认教学胜利、战后引导或退出操作，不能增加完成数量。')
        self.server += 1
        self.reset_tutorial_state()
        self.settings_verified = self.logout_requested = False
        self.group = None
        self.move('open')

    def record(self, result):
        record = dict(server=self.server, result=result, time=f'{datetime.now():%Y-%m-%d %H:%M:%S}')
        self.records.append(record)
        self.log(f'{self.server} 区：{result}')
        self.emit('record', record)
        self.save()
