"""User-confirmed selection of the game's four account/platform entrances."""
from functools import lru_cache
import threading
import queue
import time

import cv2
import numpy as np

from .engine import FlowError, Reobserve
from .paths import ASSETS
from .vision import account_channel, read_image

AUTH_OPTIONS = {
    'ios_wechat': ('iOS 微信', 'wechat', (270, 542)),
    'ios_qq': ('iOS QQ', 'qq', (803, 542)),
    'android_wechat': ('安卓微信', 'wechat', (536, 542)),
    'android_qq': ('安卓 QQ', 'qq', (1070, 542)),
}


def has_auth_buttons(ob):
    if ob.kind != 'auth':
        return False
    if ob.find('开始游戏', '点击换区', region=(250,480,1000,660)):
        return False
    hsv = cv2.cvtColor(ob.image, cv2.COLOR_BGR2HSV)
    for x, green in ((270, True), (536, True), (803, False), (1070, False)):
        roi = hsv[516:564, x-104:x+104]
        lo, hi = ((35, 90) if green else (85, 115))
        mask = cv2.inRange(roi, np.array([lo, 90, 80]), np.array([hi, 255, 255]))
        if np.mean(mask > 0) < .22:
            return False
    return True


@lru_cache(maxsize=1)
def empty_checkbox():
    return read_image(ASSETS / 'auth_checkbox_empty.png')


@lru_cache(maxsize=1)
def _empty_checkbox_border_gray():
    empty = empty_checkbox()
    if empty is None or empty.shape[0] < 11 or empty.shape[1] < 43:
        return None
    return cv2.cvtColor(empty[4:11, 2:43], cv2.COLOR_BGR2GRAY)


def checkbox_state(image):
    """Only toggle a visibly empty box; never toggle an already checked box."""
    patch = image[594:625, 84:130]
    empty = empty_checkbox()
    tmpl = _empty_checkbox_border_gray()
    if empty is None or tmpl is None or patch.shape != empty.shape:
        return None
    # The bottom is obscured by the decorative wave on some backgrounds.
    # Inspect the visible upper interior first so a checked box is never undone.
    roi = patch[7:19, 10:38]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    bright = cv2.inRange(hsv, np.array([35, 90, 130]), np.array([95, 255, 255]))
    white = cv2.inRange(hsv, np.array([0, 0, 215]), np.array([179, 55, 255]))
    if np.count_nonzero(bright | white) >= 10:
        return True
    # Match the upper border in grayscale so animated login backgrounds with
    # different color casts (e.g. bright purple/blue effects vs. dark waves)
    # and minor 1-3px vertical shifts still recognize the empty box.
    strip = cv2.cvtColor(patch[0:16, 2:43], cv2.COLOR_BGR2GRAY)
    res = cv2.matchTemplate(strip, tmpl, cv2.TM_CCOEFF_NORMED)
    _, score, _, loc = cv2.minMaxLoc(res)
    if score < .78:
        return None
    matched = strip[loc[1]:loc[1] + tmpl.shape[0], loc[0]:loc[0] + tmpl.shape[1]]
    return False if float(matched.std()) >= 12.0 else None


class AuthSession:
    def __init__(self, device, vision, control, emit, select_account, owner=None,
                 preset_choice=None):
        self.device, self.vision, self.control, self.emit = device, vision, control, emit
        self.select_account, self.owner = select_account, owner
        self.preset_choice = (preset_choice if isinstance(preset_choice, str) and
                              preset_choice in AUTH_OPTIONS else None)
        self.choices = queue.Queue(maxsize=1)
        self.lock = threading.Lock()
        self.generation = 0
        self.waiting = False
        self._init_revision = control.revision

    def submit(self, choice, generation=None):
        with self.lock:
            if generation is not None and generation != self.generation:
                return False
            return self._submit(choice)

    def _submit(self, choice):
        if (not self.waiting or self.control.stopped.is_set() or not self.control.running.is_set() or
                not isinstance(choice, str) or choice not in AUTH_OPTIONS):
            return False
        try:
            self.choices.put_nowait(choice)
            self.waiting = False
            return True
        except queue.Full:
            return False

    def capture(self):
        while True:
            self.control.check()
            revision = self.control.revision
            ob = self.vision.observe(self.device.capture(), detect_hand=False)
            self.control.check()
            if revision == self.control.revision:
                if self.owner is not None:
                    self.owner.ob = ob  # Fault reports must save the failing frame.
                self.emit('preview', ob.image)
                return ob, revision

    def tap(self, point, revision):
        self.control.check()
        if self.control.revision != revision:
            raise Reobserve()
        self.device.tap(*point)
        self.control.sleep(.5)

    def run(self, initial):
        try:
            absent_since = None
            owner_rev = getattr(self.owner, 'ob_revision', None)
            initial_revision = owner_rev if isinstance(owner_rev, int) else self._init_revision
            pending = initial
            previous_revision = self.control.revision
            while True:
                if pending is not None:
                    self.control.check()
                    if self.control.revision == initial_revision:
                        current, revision = pending, initial_revision
                        pending = None
                        if self.owner is not None:
                            self.owner.ob = current
                        self.emit('preview', current.image)
                    else:
                        pending = None
                        current, revision = self.capture()
                else:
                    current, revision = self.capture()
                if revision != previous_revision:
                    absent_since = None
                    previous_revision = revision
                self.check_error(current)
                if current.kind == 'login':
                    actual = account_channel(current)
                    if actual and actual != self.vision.account_type and self.owner is not None:
                        raise FlowError('页面已恢复，但账号类型与当前任务不同，请检查后重新开始。')
                    if actual:
                        if self.owner is None:
                            self.vision.account_type = actual
                            self.emit('auth_account', actual)
                        self.emit('auth_status', '已返回开始游戏页 · 已关闭登录选择')
                        return current
                available = has_auth_buttons(current)
                if available and self.preset_choice is not None:
                    choice = self.preset_choice
                    break
                event = None
                if self.preset_choice is None:
                    with self.lock:
                        if available:
                            absent_since = None
                            if not self.waiting and self.choices.empty():
                                self.waiting = True
                                self.generation += 1
                                event = 'choose_auth'
                        elif self.waiting:
                            self.waiting = False
                            event = 'auth_hidden'
                    if event:
                        self.emit(event, self)
                if not available:
                    if absent_since is None:
                        absent_since = time.monotonic()
                    if time.monotonic() - absent_since > 30:
                        raise FlowError('未能确认登录入口或账号类型，请检查页面后继续。')
                if self.preset_choice is not None:
                    self.control.sleep(.25)
                    continue
                try:
                    choice = self.choices.get(timeout=.25)
                    if available:
                        break
                    # A choice made as the page disappears is not authorization
                    # to click stale coordinates. Request a fresh selection.
                except queue.Empty:
                    pass
            self.control.check()
            label, account, point = AUTH_OPTIONS[choice]
            auto_reused = self.preset_choice == choice
            if auto_reused:
                self.emit('auth_status', f'自动沿用{label} · 正在勾选协议并重新登录…')
                log = getattr(self.owner, 'log', None)
                if callable(log):
                    log(f'检测到账号授权页，自动沿用本次任务已选登录入口：{label}')
            checked_once = clicked = False
            deadline = time.monotonic() + 30
            while True:
                ob, revision = self.capture()
                if revision != previous_revision:
                    deadline = time.monotonic() + 30
                    previous_revision = revision
                self.check_error(ob)
                if ob.kind == 'login':
                    actual = account_channel(ob)
                    if actual and actual != account:
                        raise FlowError('返回开始游戏页后的账号类型与所选入口不一致，请检查。')
                    if actual:
                        if clicked:
                            self.select_account(choice)
                        elif actual != self.vision.account_type:
                            raise FlowError('页面已变化，当前账号与任务不一致。')
                        return ob
                    if time.monotonic() >= deadline:
                        raise FlowError('无法确认开始游戏页的账号类型，请检查后继续。')
                    self.control.sleep(.4)
                    continue
                if not clicked:
                    if not has_auth_buttons(ob):
                        raise FlowError('登录入口页面已变化，未执行点击，请检查后继续。')
                    if self.owner is not None:
                        self.owner.validate_auth_choice(choice)
                    state = checkbox_state(ob.image)
                    if state is None and not checked_once:
                        raise FlowError('无法确认左下角协议方框，请手动勾选后点击继续。')
                    if checked_once and state is False:
                        raise FlowError('协议方框仍未勾选，请手动勾选后继续。')
                    try:
                        if state is False and not checked_once:
                            self.tap((105, 608), revision)
                            checked_once = True
                            continue
                        # The user explicitly accepted in the dialog. A single
                        # checkbox tap is followed by a fresh page check; never
                        # toggle it repeatedly and accidentally undo agreement.
                        self.tap(point, revision)
                        clicked = True
                        deadline = time.monotonic() + 30
                        self.emit('auth_status', f'已{"自动沿用" if auto_reused else "选择"}{label} · 等待返回开始游戏页')
                    except Reobserve:
                        continue
                elif time.monotonic() >= deadline:
                    raise FlowError('选择登录入口后未返回开始游戏页；如出现账号授权窗口，请手动完成后继续。')
                self.control.sleep(.4)
        finally:
            with self.lock:
                self.waiting = False
            self.emit('auth_closed', self)

    @staticmethod
    def check_error(ob):
        if ob.error and not (ob.kind == 'auth' and any(term in ob.error for term in
                             ('链接断开', '连接断开', '退回账号授权页'))):
            raise FlowError(ob.error)
