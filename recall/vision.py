from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
import re
import threading
import weakref
import zlib
import cv2
import numpy as np
from .paths import ASSETS
from .digits import CardDigits

_DET_WIDTH = 960
_STAGE1_MAX_RATIO = 14.0
_DISCLAIMER_MIN_Y = 655.0
_DISCLAIMER_MAX_RATIO = 16.0
_ERROR_REGION = (150.0, 140.0, 1130.0, 590.0)
_STAGE2_KINDS = frozenset({'unknown', 'battle', 'arena', 'dialog'})
_BUTTONED_ERROR_KINDS = frozenset({'main', 'servers', 'dialog'})
_DIALOG_FALLBACK_KINDS = frozenset({'unknown', 'battle', 'match', 'arena', 'main', 'loading', 'victory'})
_POPUP_CLOSE_PAD = 12
_POPUP_MIN_RED_PIXELS = 250
_BUTTON_BRIGHT_V_P90 = 180.0
_CLOSE_LAYER_V_GAP = 15.0
_HAND_MIN_SCORE = .68
_HAND_MIN_BLUE_RATIO = .25
_PROMO_CTA_TERMS = ('立即前往', '进入直播')
_MATCH_SCROLL_TERMS = ('网络优化', '规则说明', '好友切磋', '本周免费', '战备', '决斗任务', '战报')
_MATCH_CONTROL_TERMS = ('单人模式', '双人模式', '调整阵容') + _MATCH_SCROLL_TERMS
_ARENA_ANCHORS = (
    ('术对战',),
    ('段位赛',),
    ('木叶赛事',),
    ('决斗季大奖',),
    ('修炼宝典', '修练宝典'),
    ('新生一阶',),
    ('忍界荣誉',),
    ('更多玩法',),
)
_ARENA_CONTROL_TERMS = (
    '进入忍术对战', '术对战', '段位赛', '木叶赛事',
    '决斗季大奖', '修炼宝典', '修练宝典', '宝典',
    '新生一阶', '忍界荣誉', '更多玩法', '战备',
)
_MAIN_HUD_TERMS = frozenset({
    '忍者', '天赋', '装备', '活动', '招募', '商城', '奖励',
    '忍法帖', '充值', '冒险', '组织', '排行榜', '积分赛', '初入忍界',
})
_MAIN_HUD_EXCLUDE_TERMS = (
    '返回登录界面', '返回登陆界面', '重新登录', '重新登陆',
    '临时更新说明', '重燃特训',
)
_LAYERED_ACTION_KINDS = frozenset({
    'return_welcome', 'return_gift', 'return_choice', 'login_reward',
    'skip_tutorial', 'friend_rank', 'item_reward',
})
_SERVER_FULL_TERMS = ('服务器注册已满', '注册已满', '服务器已满')
_ERROR_TERMS = (
    '连接失败', '登录失败', '登陆失败', '网络异常', '网络错误', '连接超时',
    '服务器维护', '正在维护', '维护中', '登录失效', '重新授权',
    '连接断开', '链接断开', '连接中断', '登录超时', '请重新登录', '系统繁忙',
    '连接服务器失败', '服务暂不可用',
    '身份验证', '验证码', '实名认证', '异地登录', '在其他设备',
)


def _shutdown_pool(pool):
    pool.shutdown(wait=True)


def _make_single_thread_rec():
    from rapidocr_onnxruntime.ch_ppocr_rec.text_recognize import TextRecognizer
    from rapidocr_onnxruntime.main import DEFAULT_CFG_PATH, read_yaml, update_model_path
    cfg = update_model_path(read_yaml(DEFAULT_CFG_PATH))['Rec']
    cfg['intra_op_num_threads'] = 1
    cfg['inter_op_num_threads'] = 1
    cfg['rec_batch_num'] = 1
    return TextRecognizer(cfg)


def _box_metrics(box):
    pts = np.asarray(box, dtype=np.float32)
    bw = float(max(np.linalg.norm(pts[0] - pts[1]), np.linalg.norm(pts[2] - pts[3])))
    bh = float(max(np.linalg.norm(pts[0] - pts[3]), np.linalg.norm(pts[1] - pts[2])))
    x_min = float(pts[:, 0].min())
    x_max = float(pts[:, 0].max())
    y_min = float(pts[:, 1].min())
    y_max = float(pts[:, 1].max())
    cx = float(pts[:, 0].mean())
    cy = float(pts[:, 1].mean())
    return bw, bh, bw / max(bh, 1.0), x_min, y_min, x_max, y_max, cx, cy


def _close_roi_crc(img):
    return zlib.crc32(np.ascontiguousarray(img[0:260, 800:1280]))


def button_is_bright(img, word, *, min_v_p90=_BUTTON_BRIGHT_V_P90):
    """Distinguish an active foreground button from one dimmed under a modal scrim."""
    if word is None or img is None or img.size == 0:
        return False
    h, w = img.shape[:2]
    x, y = round(word.x), round(word.y)
    roi = img[max(0, y - 18):min(h, y + 18), max(0, x - 48):min(w, x + 48)]
    if not roi.size:
        return False
    return float(np.percentile(roi.max(axis=2), 90)) >= min_v_p90


def _is_battle_hud_cross(point):
    """Defeated ninja portraits in the 3v3 duel HUD reuse a smaller red X near top-center."""
    return point[0] < 960 and point[1] < 110


def _is_duel_corner_close(point):
    """Both match (忍术对战) and arena (决斗场) own an orange-red brush X at top-right."""
    return point[0] >= 1170 and point[1] <= 80


def _hand_blue_mask(bgr):
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, np.array([90, 55, 65]), np.array([135, 255, 255])) > 0


def _main_hud_words(ob):
    """Return words matching unlocked Konoha village HUD icon labels."""
    matched = []
    for w in ob.words:
        text = compact(w.text)
        key = '初入忍界' if text.startswith('初入忍界') else text
        if key in _MAIN_HUD_TERMS:
            matched.append((key, w))
    return matched


def _main_hud_count(ob):
    return len({key for key, _ in _main_hud_words(ob)})


def _gear_icon_visible(img):
    """Confirm the un-dimmed top-left settings gear icon is rendered around (55, 148)."""
    if img is None or img.ndim != 3 or img.shape[0] < 174 or img.shape[1] < 81:
        return False
    roi = img[122:174, 29:81]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    s, v = hsv[:, :, 1], hsv[:, :, 2]
    if float(np.percentile(v, 90)) < 165.0 or float(np.std(v)) < 38.0:
        return False
    return float(np.mean((s < 95) & (v >= 145))) >= 0.25


def is_unlocked_main_lobby(ob):
    """Return True only for the full unlocked village lobby with clickable top-left gear."""
    if ob is None or ob.kind != 'main' or ob.has('进入决斗场'):
        return False
    if ob.has(*_MAIN_HUD_EXCLUDE_TERMS):
        return False
    hud = _main_hud_words(ob)
    if len({key for key, _ in hud}) < 3:
        return False
    if not _gear_icon_visible(ob.image):
        return False
    return any(button_is_bright(ob.image, w, min_v_p90=160.0) for _, w in hud)


def is_novice_activity_hand(ob):
    """Return True when ob.hand points at the village top-right novice activity icon."""
    if ob is None or ob.hand is None or ob.kind not in ('main', 'unknown'):
        return False
    hx, hy = ob.hand
    if not (hx >= 1000 and hy <= 165):
        return False
    if ob.has('查看新手活动', '新手活动'):
        return True
    if ob.find('初入忍界', region=(980, 0, 1280, 200)) is not None:
        return True
    if ob.kind == 'main' and not ob.has('进入决斗场') and hx >= 1040 and hy <= 145:
        return True
    if (ob.kind == 'unknown' and hx >= 1040 and hy <= 145 and
            (_main_hud_count(ob) >= 2 or
             ob.find('活动', region=(1160, 0, 1280, 130)) is not None)):
        return True
    return False


def _match_hand_template(small, img, template, color, offset):
    _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(small, template, cv2.TM_CCOEFF_NORMED))
    if score < .59:
        return 0., None
    x, y = loc[0] * 2, loc[1] * 2
    h, w = color.shape[:2]
    left, top = max(0, x - 4), max(0, y - 4)
    roi = img[top:y + h + 4, left:x + w + 4]
    if roi.shape[0] < h or roi.shape[1] < w:
        return 0., None
    _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(roi, color, cv2.TM_CCOEFF_NORMED))
    if score >= _HAND_MIN_SCORE:
        # Reject background-only matches (e.g. hand3 matching bare golden 开战 without the blue glove).
        tmpl_blue = _hand_blue_mask(color)
        tmpl_count = int(np.count_nonzero(tmpl_blue))
        if tmpl_count > 0:
            mx, my = left + loc[0], top + loc[1]
            patch_blue = _hand_blue_mask(img[my:my + h, mx:mx + w])
            if np.count_nonzero(patch_blue & tmpl_blue) / tmpl_count < _HAND_MIN_BLUE_RATIO:
                return 0., None
    return score, (int(left + loc[0] + offset[0]), int(top + loc[1] + offset[1]))

def read_image(path):
    return cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)

def compact(s):
    return re.sub(r'\s+', '', s).replace('—', '-').replace('–', '-').replace('－', '-')

ACCOUNTS = {'qq': 'QQ', 'wechat': '微信'}

def _owned_header_columns(img, account_type):
    hsv = cv2.cvtColor(img[110:145, 420:1280], cv2.COLOR_BGR2HSV)
    low, high = (([85,35,45], [135,255,240]) if account_type == 'qq' else
                 ([30,35,45], [75,255,190]))
    mask = cv2.inRange(hsv, np.array(low), np.array(high))
    return np.count_nonzero(mask, axis=0) >= 8

def account_channel(ob):
    if ob.kind not in ('login', 'servers'):
        return None
    found = set()
    for w in ob.words:
        if ((ob.kind == 'servers' and w.x < 210 and w.y < 170) or
                (ob.kind == 'login' and 490 < w.y < 566)):
            if '微信' in w.text:
                found.add('wechat')
            if 'QQ' in compact(w.text).upper():
                found.add('qq')
    if not found and ob.kind == 'servers':
        # The QQ logo is sometimes graphic-only. An unambiguous header palette
        # can identify the channel without guessing OCR text or changing modes.
        counts = {key: np.count_nonzero(_owned_header_columns(ob.image, key)) for key in ACCOUNTS}
        if counts['qq'] >= 58 and counts['wechat'] < 5:
            found.add('qq')
        elif counts['wechat'] >= 58 and counts['qq'] < 5:
            found.add('wechat')
    return next(iter(found)) if len(found) == 1 else None

def screen_changed(before, after):
    """Lightweight comparison for dialogue retries; ignore minor rendering noise."""
    if before.shape != after.shape:
        return True
    a = cv2.cvtColor(before, cv2.COLOR_BGR2GRAY)
    b = cv2.cvtColor(after, cv2.COLOR_BGR2GRAY)
    diff = cv2.absdiff(cv2.GaussianBlur(a, (3, 3), 0), cv2.GaussianBlur(b, (3, 3), 0))
    # Dialogue text changing is progress even if most of the scene stays still.
    panel = diff[490:680, 70:1220]
    return bool(np.mean(diff > 18) > .025 or np.mean(panel > 18) > .012)

@dataclass
class Word:
    text: str
    score: float
    x: float
    y: float
    box: list

@dataclass
class Observation:
    image: np.ndarray
    words: list
    kind: str
    hand: tuple | None
    hand_score: float
    error: str = ''

    @property
    def text(self):
        return '\n'.join(w.text for w in self.words)

    def find(self, *terms, region=None):
        for w in self.words:
            if region and not (region[0] <= w.x <= region[2] and region[1] <= w.y <= region[3]):
                continue
            if any(compact(t) in compact(w.text) for t in terms):
                return w
        return None

    def has(self, *terms):
        return self.find(*terms) is not None

    def group_ranges(self):
        result = []
        for w in self.words:
            if w.x >= 205 or not 170 <= w.y <= 645:
                continue
            m = re.fullmatch(r'(\d{1,5})区?[-~至一](\d{1,5})区?', compact(w.text))
            if m:
                lo, hi = map(int, m.groups())
                if 0 < lo <= hi and hi - lo < 100:
                    result.append((lo, hi, w.x, w.y))
        return sorted(result, key=lambda a: a[3])

    def login_numbers(self):
        return re.findall(r'\d+', ' '.join(w.text for w in self.words
                          if 250 <= w.x <= 1000 and 490 < w.y < 566))

    def popup_button(self, kind):
        labels = {'skip_tutorial': ('开始冒险',), 'friend_rank': ('确定',),
                  'login_reward': ('领取', '立即领取', '一键领取', '全部领取')}
        return next((w for w in self.words if compact(w.text) in labels[kind] and w.score >= .90
                     and (kind != 'login_reward' or 300 <= w.x <= 1000 and 540 <= w.y <= 690)), None)


def clipped_header(left, right, check_right):
    width = right-left
    if width <= 5:
        return False
    if check_right:
        return right >= 1276 or (right >= 1255 and width < 75)
    return left <= 424 or (left <= 438 and width < 75)


def role_present(img, center):
    """仅检查小人区域，不把上方绿色服务器状态圆点算成已有角色。"""
    x = int(center)
    roi = img[421:456, max(0, x-20):min(1280, x+20)]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array([35, 90, 65]), np.array([95, 255, 255]))
    return cv2.countNonZero(mask) > 100

def under_maintenance(img, center):
    x = int(center)
    roi = img[398:412, max(0,x-7):min(img.shape[1],x+7)]
    if not roi.size:
        return False
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    return float(np.mean(hsv[:, :, 1])) < 45 and float(np.mean(hsv[:, :, 2])) > 85

def middle_role_selected(img):
    """Require both the green check and the two glowing outer edges, not a tap receipt."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    tick = cv2.inRange(hsv[488:535, 687:738], np.array([35, 100, 100]), np.array([95, 255, 255]))
    edges = [hsv[125:515, 480:494], hsv[125:515, 783:798]]
    gold = [cv2.inRange(edge, np.array([17, 160, 185]), np.array([40, 255, 255])) for edge in edges]
    return bool(cv2.countNonZero(tick) > 100 and
                all(np.max(np.mean(edge > 0, axis=0)) > .30 for edge in gold))

def is_dialogue(ob):
    """角色名牌与底部正文同时出现；短句对白也需要点击。"""
    body = [w for w in ob.words if 565 <= w.y <= 665 and 100 <= w.x <= 1180
            and len(compact(w.text)) >= 2]
    if not body:
        return False
    for w in ob.words:
        if not (45 <= w.x <= 410 and 490 <= w.y <= 565 and 2 <= len(compact(w.text)) <= 12):
            continue
        if any(name in w.text for name in ('鸣人', '伊鲁卡', '伊鲁', '卡卡西')):
            return True
        # Other guide characters share the yellow speaker nameplate.
        pts = np.asarray(w.box, dtype=int)
        x1,y1 = pts.min(axis=0)
        x2,y2 = pts.max(axis=0)
        roi = ob.image[max(0,y1):min(720,y2+1),max(0,x1):min(1280,x2+1)]
        if roi.size:
            hsv = cv2.cvtColor(roi,cv2.COLOR_BGR2HSV)
            mask = cv2.inRange(hsv,np.array([15,100,120]),np.array([45,255,255]))
            if cv2.countNonZero(mask) / mask.size > .15:
                return True
    return False

LABELS = {
    'login': '开始游戏页面', 'servers': '区服列表', 'difficulty': '格斗高手选择',
    'battle': '教学战斗', 'dialog': '教学对话', 'victory': '胜利结算',
    'reward': '战后奖励说明', 'newcomer': '新手限免说明', 'tasks': '新手教学说明',
    'match': '忍术对战', 'arena': '决斗场', 'main': '木叶主界面',
    'settings': '设置', 'logout_confirm': '重新登录确认', 'loading': '加载中', 'unknown': '待识别页面'
}
LABELS.update(announcement='登录公告', login_reward='登录奖励', return_welcome='重返木叶欢迎',
              return_gift='回归专属礼包', return_choice='回归忍者选择',
              return_activity='重返木叶活动', auth='等待账号授权', launcher='模拟器安卓桌面',
              skip_tutorial='跳过新手关卡提示', friend_rank='好友排名展示')
LABELS['item_reward'] = '获得物品确认弹窗'
LABELS['server_full'] = '服务器注册已满'
LABELS['popup_close'] = '活动弹窗'

class Vision:
    def __init__(self, account_type='qq'):
        if account_type not in ACCOUNTS:
            raise ValueError('请选择 QQ 或微信。')
        self.account_type = account_type
        from rapidocr_onnxruntime import RapidOCR
        half_cpus = max(2, (os.cpu_count() or 4) // 2)
        det_workers = min(8, half_cpus)
        rec_workers = min(16, half_cpus)
        self.ocr = RapidOCR(intra_op_num_threads=det_workers, inter_op_num_threads=1,
                            det_limit_side_len=_DET_WIDTH, det_limit_type='max',
                            use_cls=False, rec_batch_num=1, text_score=.45)
        self._default_ocr = self.ocr
        self._rec = _make_single_thread_rec()
        self._pool_lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=rec_workers, thread_name_prefix='recall-ocr')
        self._finalizer = weakref.finalize(self, _shutdown_pool, self._pool)
        self._close_cache = None
        self.card_digits = CardDigits(ASSETS / 'server_digits.npz')
        self.digit_rec = self.ocr.text_rec
        loaded_hands = []
        for name, offset in [('hand', (12, 10)), ('hand2', (9, 16)), ('hand3', (30, 24)),
                             ('hand4', (57, 10)), ('hand_battle', (17, 7))]:
            path = ASSETS / (name + '.png')
            if path.exists():
                loaded_hands.append((read_image(path), offset))
        self._hand_base_count = len(loaded_hands)
        self.hands = []
        # Order scale=1.0 unflipped templates first for fast early exit on guide screens.
        for scale in (1., .85, 1.15):
            for flipped in (False, True):
                for im, offset in loaded_hands:
                    raw = cv2.flip(im, 1) if flipped else im
                    dx = im.shape[1] - offset[0] if flipped else offset[0]
                    template = cv2.resize(cv2.cvtColor(raw, cv2.COLOR_BGR2GRAY), None,
                                          fx=scale/2, fy=scale/2, interpolation=cv2.INTER_AREA)
                    self.hands.append((template, cv2.resize(raw, None, fx=scale, fy=scale),
                                       (dx * scale, offset[1] * scale)))
        self.victory = read_image(ASSETS / 'victory_mark.png')
        self.close_templates = []
        for scale in (1., .85, 1.15, .75, 1.25):
            for name in ('close_announcement', 'close_return_activity'):
                sample = read_image(ASSETS / (name + '.png'))
                self.close_templates.append(self.red_mask(cv2.resize(sample, None, fx=scale, fy=scale)))

    def close(self):
        """Shut down the OCR worker pool safely; idempotent."""
        with self._pool_lock:
            self._pool = None
            self._close_cache = None
            finalizer = self._finalizer
        finalizer()

    @staticmethod
    def red_mask(img):
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        return (cv2.inRange(hsv, np.array([0, 145, 140]), np.array([15, 255, 255])) |
                cv2.inRange(hsv, np.array([165, 145, 140]), np.array([179, 255, 255])))

    def find_popup_close(self, img):
        crc = _close_roi_crc(img)
        cached = self._close_cache
        if cached is not None and cached[0] is img and cached[1] == crc:
            return cached[2]
        roi_bgr = img[0:260, 800:1280]
        if not roi_bgr.size:
            self._close_cache = (img, crc, None)
            return None
        mask = self.red_mask(roi_bgr)
        if cv2.countNonZero(mask) < _POPUP_MIN_RED_PIXELS:
            self._close_cache = (img, crc, None)
            return None
        v_map = roi_bgr.max(axis=2)
        mh, mw = mask.shape[:2]
        pad = _POPUP_CLOSE_PAD
        # Pad top, bottom, and right edges so corner close icons near the viewport border still match.
        region = cv2.copyMakeBorder(mask, pad, pad, 0, pad, cv2.BORDER_CONSTANT, value=0)
        best_score, best_v, point = .82, -1.0, None
        for template in self.close_templates:
            th, tw = template.shape[:2]
            if region.shape[0] < th or region.shape[1] < tw:
                continue
            result = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED)
            for _ in range(4):
                _, score, _, loc = cv2.minMaxLoc(result)
                if score <= .82:
                    break
                rx, ry = loc[0], loc[1] - pad
                y0, y1 = max(0, ry), min(mh, ry + th)
                x0, x1 = max(0, rx), min(mw, rx + tw)
                patch_mask = mask[y0:y1, x0:x1] > 0
                if np.any(patch_mask):
                    v_p90 = float(np.percentile(v_map[y0:y1, x0:x1][patch_mask], 90))
                    # When two close icons are both visible, prefer the brighter foreground layer.
                    if (point is None or v_p90 > best_v + _CLOSE_LAYER_V_GAP or
                            (abs(v_p90 - best_v) <= _CLOSE_LAYER_V_GAP and score > best_score)):
                        best_score, best_v = score, v_p90
                        cx = min(img.shape[1] - 1, max(800, 800 + rx + tw // 2))
                        cy = min(mh - 1, max(0, ry + th // 2))
                        point = (cx, cy)
                hy, hx = max(1, th // 2), max(1, tw // 2)
                result[max(0, loc[1] - hy):loc[1] + hy + 1,
                       max(0, loc[0] - hx):loc[0] + hx + 1] = -1.0
            if best_score >= .96 and best_v >= 225.0:
                break
        self._close_cache = (img, crc, point)
        return point

    def find_claim_button(self, ob):
        for word in ob.words:
            if compact(word.text) not in ('领取', '领取礼物', '一键领取', '立即领取', '全部领取'):
                continue
            if not (220 < word.x < 1100 and 220 < word.y < 690):
                continue
            if not button_is_bright(ob.image, word):
                continue
            x, y = int(word.x), int(word.y)
            region = cv2.cvtColor(ob.image[y-20:y+20, x-50:x+50], cv2.COLOR_BGR2HSV)
            mask = cv2.inRange(region, np.array([10, 120, 140]), np.array([40, 255, 255]))
            if np.mean(mask > 0) > .25:
                return word
        return None

    def find_item_reward_confirm(self, ob):
        """Match the foreground 查看/确定 pair, not an arbitrary 确定 behind it."""
        def buttons(label):
            result = []
            for word in ob.words:
                if (compact(word.text) != label or word.score < .85 or
                        not (250 <= word.x <= 1050 and 350 <= word.y <= 680)):
                    continue
                x, y = round(word.x), round(word.y)
                hsv = cv2.cvtColor(ob.image[y-18:y+18, x-48:x+48], cv2.COLOR_BGR2HSV)
                gold = cv2.inRange(hsv, np.array([8, 90, 120]), np.array([40, 255, 255]))
                if np.mean(gold > 0) >= .28:
                    result.append(word)
            return result
        view = buttons('前往查看')
        confirm = buttons('确定')
        matched = [right for right in confirm if any(
            100 <= right.x-left.x <= 450 and abs(right.y-left.y) <= 30 for left in view)]
        return matched[0] if len(matched) == 1 else None

    def find_server_full_confirm(self, ob):
        """Match the foreground server-full notice modal and its bright golden 确定 button."""
        has_notice = any(
            w.score >= .70 and 150 <= w.x <= 1130 and 150 <= w.y <= 450 and
            any(term in compact(w.text) for term in _SERVER_FULL_TERMS)
            for w in ob.words
        )
        if not has_notice:
            return None
        h, w_img = ob.image.shape[:2]
        for word in ob.words:
            if (compact(word.text) != '确定' or word.score < .85 or
                    not (420 <= word.x <= 860 and 380 <= word.y <= 540)):
                continue
            x, y = round(word.x), round(word.y)
            roi = ob.image[max(0, y - 18):min(h, y + 18), max(0, x - 48):min(w_img, x + 48)]
            if not roi.size:
                continue
            hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
            gold = cv2.inRange(hsv, np.array([8, 90, 120]), np.array([40, 255, 255]))
            if np.mean(gold > 0) >= .28 and button_is_bright(ob.image, word):
                return word
        return None

    def _map_pool(self, fn, items):
        if len(items) <= 1:
            return [fn(item) for item in items]
        pool = self._pool
        if pool is not None:
            try:
                return list(pool.map(fn, items))
            except RuntimeError:
                if self._pool is not None:
                    raise
        return [fn(item) for item in items]

    def find_hand(self, img):
        best, point = 0., None
        small = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (640, 360), interpolation=cv2.INTER_AREA)
        base = self._hand_base_count
        if self._pool is not None and base > 0 and len(self.hands) > base * 2:
            batches = (self.hands[:base], self.hands[base:base * 2], self.hands[base * 2:])
            for batch in batches:
                results = self._map_pool(lambda h: _match_hand_template(small, img, h[0], h[1], h[2]), batch)
                for score, candidate in results:
                    if score > best:
                        best, point = score, candidate
                if best >= .90:
                    break
        else:
            for template, color, offset in self.hands:
                score, candidate = _match_hand_template(small, img, template, color, offset)
                if score > best:
                    best, point = score, candidate
                    if best >= .90:
                        break
        return (point if best >= _HAND_MIN_SCORE else None), best

    def _detect_boxes(self, img):
        h, w = img.shape[:2]
        if w > _DET_WIDTH:
            # RapidOCR 1.4.4 snaps limit_type='max' to 1500 for 960<=w<1500;
            # shrink explicitly for detection, then crop from full-res img.
            det_h = int(round(h * (_DET_WIDTH / float(w))))
            det_img = cv2.resize(img, (_DET_WIDTH, det_h), interpolation=cv2.INTER_AREA)
            dt_boxes, _ = self.ocr.auto_text_det(det_img)
            if not dt_boxes:
                return []
            scale = np.array([w / float(_DET_WIDTH), h / float(det_h)], dtype=np.float32)
            lo = np.array([0.0, 0.0], dtype=np.float32)
            hi = np.array([float(w - 1), float(h - 1)], dtype=np.float32)
            return [np.clip(np.asarray(box, dtype=np.float32) * scale, lo, hi).astype(np.float32)
                    for box in dt_boxes]
        dt_boxes, _ = self.ocr.auto_text_det(img)
        return [np.asarray(box, dtype=np.float32) for box in dt_boxes] if dt_boxes else []

    def _recognize_boxes(self, img, indexed_boxes):
        if not indexed_boxes:
            return []
        boxes = [box for _, box in indexed_boxes]
        crops = self.ocr.get_crop_img_list(img, boxes)
        if len(crops) == 1 or self._pool is None:
            multi_rec = self._default_ocr.text_rec
            results = [multi_rec([crop])[0][0] for crop in crops]
        else:
            # Longest-processing-time-first ordering minimizes parallel tail latency.
            order = sorted(range(len(crops)),
                           key=lambda i: crops[i].shape[1] / max(crops[i].shape[0], 1),
                           reverse=True)
            rec = self._rec
            ordered_res = self._map_pool(lambda i: rec([crops[i]])[0][0], order)
            results = [None] * len(crops)
            for idx, item in zip(order, ordered_res):
                results[idx] = item
        min_score = self.ocr.text_score
        words = []
        for (orig_idx, box), (text, score) in zip(indexed_boxes, results):
            sc = float(score)
            if sc >= min_score:
                words.append((orig_idx, Word(text, sc, float(box[:, 0].mean()),
                                             float(box[:, 1].mean()), box.tolist())))
        return words

    @staticmethod
    def _select_stage2(ob, deferred):
        if not deferred:
            return []
        if ob.kind in _STAGE2_KINDS:
            return [(idx, box) for idx, box, *_ in deferred]
        # Foreground popup trigger present without its companion context yet
        # (e.g. '开始冒险' over 'main' whose description line is wide w/h > 14).
        if ((ob.kind != 'skip_tutorial' and ob.popup_button('skip_tutorial') is not None)
                or (ob.kind != 'return_choice' and ob.has('确定选择'))
                or (ob.kind != 'auth' and ob.has('已授权'))
                or (ob.kind != 'friend_rank' and ob.has('炫耀一下')
                    and ob.popup_button('friend_rank') is not None)):
            return [(idx, box) for idx, box, *_ in deferred]
        # Candidate speaker nameplate without a dialogue body word yet: recognize
        # deferred lines so short-name + long-sentence dialogues stay 'dialog'.
        if ob.kind in _DIALOG_FALLBACK_KINDS:
            has_body = any(565 <= w.y <= 665 and 100 <= w.x <= 1180 and len(compact(w.text)) >= 2
                           for w in ob.words)
            if not has_body and any(45 <= w.x <= 410 and 490 <= w.y <= 565
                                    and 2 <= len(compact(w.text)) <= 12 for w in ob.words):
                if any(100 <= cx <= 1180 and 565 <= cy <= 665 for *_, cx, cy in deferred):
                    return [(idx, box) for idx, box, *_ in deferred]
        # Mirror _classify()'s exact error-scan contract so long un-buttoned
        # error sentences (e.g. on login/auth/loading) are never dropped.
        if ob.kind != 'announcement':
            rx1, ry1, rx2, ry2 = _ERROR_REGION
            if ob.kind not in _BUTTONED_ERROR_KINDS:
                return [(idx, box) for idx, box, *_, cx, cy in deferred
                        if rx1 < cx < rx2 and ry1 < cy < ry2]
            if ob.find('确定', '重试', '确认') is not None:
                return [(idx, box) for idx, box, x1, y1, x2, y2, _, _ in deferred
                        if x2 > rx1 and x1 < rx2 and y2 > ry1 and y1 < ry2]
        return []

    def _primary_action_word(self, ob):
        if ob.kind == 'settings':
            return ob.find('重新登录', '重新登陆')
        if ob.kind == 'logout_confirm':
            return ob.find('确定', region=(350, 390, 650, 520)) or ob.find('确定', '取消')
        if ob.kind == 'return_welcome':
            return ob.find('我回来了', '我回买了')
        if ob.kind == 'return_gift':
            return ob.find('领取礼物')
        if ob.kind == 'return_choice':
            return ob.find('确定选择')
        if ob.kind in ('login_reward', 'skip_tutorial', 'friend_rank'):
            return ob.popup_button(ob.kind)
        if ob.kind == 'item_reward':
            return self.find_item_reward_confirm(ob)
        if ob.kind == 'server_full':
            return self.find_server_full_confirm(ob)
        return None

    def _close_v_p90(self, img, point):
        """Measure the 90th-percentile brightness of red pixels around a matched close X."""
        h, w = img.shape[:2]
        x, y = round(point[0]), round(point[1])
        roi = img[max(0, y - 24):min(h, y + 24), max(0, x - 28):min(w, x + 28)]
        if not roi.size:
            return 255.0
        mask = self.red_mask(roi) > 0
        if not np.any(mask):
            return 255.0
        return float(np.percentile(roi.max(axis=2)[mask], 90))

    def _has_bright_promo_cta(self, ob):
        for w in ob.words:
            text = compact(w.text)
            if any(term in text for term in _PROMO_CTA_TERMS) and button_is_bright(ob.image, w):
                return True
        return False

    def _occluded_by_popup_close(self, ob, close):
        """Return True when a bright foreground red X sits above the classified layer."""
        if close is None or ob.kind in ('announcement', 'return_activity', 'popup_close', 'auth', 'launcher'):
            return False
        if ob.kind == 'battle':
            if _is_battle_hud_cross(close):
                return False
            if close[0] >= 1000:
                return True
            hud = next((w for w in ob.words if w.y < 90 and
                        ('佩恩' in w.text or '伊鲁卡' in w.text or '木叶教师' in w.text)), None)
            return hud is not None and not button_is_bright(ob.image, hud)
        if ob.kind in ('settings', 'logout_confirm', 'server_full'):
            # These modals own their own layer; only yield when their own action button is dimmed.
            return not button_is_bright(ob.image, self._primary_action_word(ob))
        if ob.kind in ('match', 'arena'):
            # Duel screens own their top-right orange-red X; only yield to a foreground promo CTA,
            # an inward modal X, or a modal scrim that dims the page's own controls relative to X.
            if self._has_bright_promo_cta(ob) or not _is_duel_corner_close(close):
                return True
            terms = _MATCH_CONTROL_TERMS if ob.kind == 'match' else _ARENA_CONTROL_TERMS
            ctrl_words = [w for w in ob.words if any(term in compact(w.text) for term in terms)]
            if any(button_is_bright(ob.image, w) for w in ctrl_words):
                return False
            # During tutorial spotlight fade-in (e.g. match 开战 scrim), the page's own corner X
            # dims alongside its controls, unlike a bright (~245-255) foreground popup X above a scrim.
            close_v = self._close_v_p90(ob.image, close)
            if close_v <= 215.0:
                if ob.kind == 'match' and any(
                        button_is_bright(ob.image, w) for w in ob.words if '首胜奖励' in compact(w.text)):
                    return False
                if any(button_is_bright(ob.image, w, min_v_p90=max(145.0, close_v - 30.0))
                       for w in ctrl_words):
                    return False
            return True
        if ob.kind in _LAYERED_ACTION_KINDS:
            btn = self._primary_action_word(ob)
            if not button_is_bright(ob.image, btn):
                return True
            if self._has_bright_promo_cta(ob):
                return True
            if ob.kind == 'return_welcome':
                return True
            return ob.kind != 'login_reward' and close[0] >= 1120 and close[1] <= 110
        return True

    def _classify(self, ob):
        img, words, has = ob.image, ob.words, ob.has
        ob.kind, ob.error = 'unknown', ''
        if self.find_item_reward_confirm(ob) is not None:
            ob.kind = 'item_reward'
        elif has('返回登录界面', '返回登陆界面') and has('确定', '取消'):
            ob.kind = 'logout_confirm'
        elif has('重新登录', '重新登陆') and has('游戏公告', '游戏相关', '客服专区'):
            ob.kind = 'settings'
        elif self.find_server_full_confirm(ob) is not None:
            ob.kind = 'server_full'
        elif has('开始游戏') and (has('点击换区', '微信') or any('QQ' in w.text.upper() for w in words)):
            ob.kind = 'login'
        elif ob.group_ranges() or has('我的服务器', '推荐服务器'):
            ob.kind = 'servers'
        elif has('格斗高手') and has('格斗新手', '直升20', '适合格斗'):
            ob.kind = 'difficulty'
        # Foreground popups take priority over the village/reward panel underneath.
        elif ob.popup_button('skip_tutorial') and has('新手关卡', '功能开启', '剧情奖励'):
            ob.kind = 'skip_tutorial'
        elif has('好友排名', '好友排行') and has('炫耀一下') and ob.popup_button('friend_rank'):
            ob.kind = 'friend_rank'
        elif ob.find('公告', region=(100, 0, 800, 200)) and (has('临时更新说明', '异常说明') or self.find_popup_close(img)):
            ob.kind = 'announcement'
        elif has('我回来了', '我回买了'):
            ob.kind = 'return_welcome'
        elif has('领取礼物'):
            ob.kind = 'return_gift'
        elif has('确定选择') and has('鬼灯水月', '纲手', '卯月夕颜', '请选择一名忍者'):
            ob.kind = 'return_choice'
        elif has('重燃特训') and has('分享', '回流总览', '活动倒计时'):
            ob.kind = 'return_activity'
        elif has('登录奖', '登陆奖') and ob.popup_button('login_reward'):
            ob.kind = 'login_reward'
        elif any('与ios好友玩' in compact(w.text).lower() or '与安卓好友玩' in compact(w.text) for w in words) or (has('已授权') and has('用户协议', '隐私政策', '登录入口')):
            ob.kind = 'auth'
            if not ob.error:
                ob.error = '游戏已退回账号授权页，请手动登录同一账号后再点击继续。'
        elif has('游戏中心') and has('浏览器', '每日发现'):
            ob.kind = 'launcher'
            ob.error = '当前读取到模拟器安卓桌面，请切换到《火影忍者》游戏页面后重新检测连接。'
        elif has('继续挑战奖励', '继续桃战奖励') or (has('周胜') and has('继续挑战', '继续桃战', '奖励', '装励')):
            ob.kind = 'reward'
        elif has('新手教学') and has('每周任务', '赛季任务', '长赛季'):
            ob.kind = 'tasks'
        elif has('新手限免') and has('前往练习', '秘卷', '通灵'):
            ob.kind = 'newcomer'
        elif is_dialogue(ob):
            ob.kind = 'dialog'
        elif any(w.y < 90 and ('佩恩' in w.text or '伊鲁卡' in w.text or '木叶教师' in w.text) for w in words):
            ob.kind = 'battle'
        elif has('单人模式', '双人模式', '调整阵容') or sum(1 for t in _MATCH_SCROLL_TERMS if has(t)) >= 2:
            ob.kind = 'match'
        elif has('进入忍术对战') or sum(1 for group in _ARENA_ANCHORS if has(*group)) >= 2:
            ob.kind = 'arena'
        elif (has('进入决斗场') or
              (has('决斗场') and has('忍者', '装备', '招募', '冒险')) or
              (_main_hud_count(ob) >= 3 and not has(*_MAIN_HUD_EXCLUDE_TERMS))):
            ob.kind = 'main'
        elif img.mean() < 16:
            ob.kind = 'loading'
        elif any(compact(w.text) == '胜利' and 350 <= w.x <= 930 and 150 <= w.y <= 570 for w in words) or self.victory_match(img) > .74:
            ob.kind = 'victory'
        if self._occluded_by_popup_close(ob, self.find_popup_close(img)):
            ob.kind = 'popup_close'
        # Match actual error sentences, not the maintenance legend in the server list.
        for w in words:
            if ob.kind != 'announcement' and w.score >= .75 and 150 < w.x < 1130 and 140 < w.y < 590:
                for term in _ERROR_TERMS:
                    if term in w.text and (ob.kind not in _BUTTONED_ERROR_KINDS or
                            (len(compact(w.text)) <= 32 and ob.find('确定', '重试', '确认'))):
                        ob.error = w.text

    def observe(self, img, *, detect_hand=True):
        if img.shape[:2] != (720, 1280):
            img = cv2.resize(img, (1280, 720))
        if self.ocr is not self._default_ocr:
            result, _ = self.ocr(img)
            words = []
            for box, text, score in result or []:
                points = np.array(box)
                words.append(Word(text, float(score), float(points[:, 0].mean()),
                                  float(points[:, 1].mean()), box))
            ob = Observation(img, words, 'unknown', None, 0.)
            self._classify(ob)
        else:
            stage1, deferred = [], []
            for idx, box in enumerate(self._detect_boxes(img)):
                bw, bh, ratio, x1, y1, x2, y2, cx, cy = _box_metrics(box)
                if bw < 1.0 or bh < 1.0:
                    continue
                if y1 > _DISCLAIMER_MIN_Y and ratio > _DISCLAIMER_MAX_RATIO:
                    continue
                if ratio > _STAGE1_MAX_RATIO:
                    deferred.append((idx, box, x1, y1, x2, y2, cx, cy))
                else:
                    stage1.append((idx, box))
            indexed_words = self._recognize_boxes(img, stage1)
            ob = Observation(img, [w for _, w in indexed_words], 'unknown', None, 0.)
            self._classify(ob)
            extra_boxes = self._select_stage2(ob, deferred)
            if extra_boxes:
                extra_words = self._recognize_boxes(img, extra_boxes)
                if extra_words:
                    indexed_words.extend(extra_words)
                    indexed_words.sort(key=lambda item: item[0])
                    ob.words = [w for _, w in indexed_words]
                    self._classify(ob)
        # Full-frame OCR still checks errors and foreground dialogs on EVERY
        # capture. Only tutorial pages consume the expensive hand matching.
        if detect_hand and not ob.error and ob.kind in (
                'main', 'arena', 'match', 'battle', 'newcomer', 'tasks', 'unknown'):
            ob.hand, ob.hand_score = self.find_hand(img)
        return ob

    def read_cards(self, img, *, full_words=None):
        """独立放大每个卡片区号，避免全屏 OCR 把 5005 误认成 6005。"""
        cards = []
        full_results = None if full_words is None else [(w.box, w.text, w.score) for w in full_words]
        for i in range(10):
            x = 260 + 98 * i
            evidence = self.card_digits.read(img[140:185, x-44:x+44])
            # Mirror read_owned_cards: dual evidence from current full-frame OCR
            # plus independent pixel glyphs skips redundant 3x crop OCR.
            if evidence is not None and full_words is not None:
                full_numbers = set()
                for word in full_words:
                    if (x-44 <= word.x <= x+44 and 137 <= word.y <= 187 and word.score >= .95
                            and re.fullmatch(r'[0-9]{1,5}区?', compact(word.text))):
                        full_numbers.add(int(compact(word.text).removesuffix('区')))
                if full_numbers == {evidence[0]}:
                    cards.append((evidence[0], x))
                    continue
            roi = cv2.resize(img[137:187, x-44:x+44], None, fx=3, fy=3)
            result, _ = self.ocr(roi)
            numbers = [int(compact(text).removesuffix('区')) for _, text, score in result or []
                       if re.fullmatch(r'[0-9]{1,5}区?', compact(text)) and score > .90]
            numbers = self.confirm_card_digits(evidence, numbers)
            if evidence is None and numbers:
                if full_results is None:
                    full_results, _ = self.ocr(img)
                corroborated = set()
                for box, text, score in full_results or []:
                    cx, cy = np.asarray(box).mean(axis=0)
                    if (re.fullmatch(r'[0-9]{1,5}区?', compact(text)) and score >= .95
                            and x-44 <= cx <= x+44 and 137 <= cy <= 187):
                        corroborated.add(int(compact(text).removesuffix('区')))
                numbers = list(set(numbers) & corroborated)
            if len(set(numbers)) == 1 and 1 <= numbers[0] <= 99999:
                cards.append((numbers[0], x))
        return cards

    def confirm_card_digits(self, evidence, numbers):
        """Repair OCR only when pixel glyphs and independent clean-line OCR agree.

        No letter substitution, neighbour inference or digit 1/4 replacement.
        A confident pixel disagreement must never fall back to an OCR-only guess.
        """
        if evidence is None:
            return numbers
        number, clean = evidence
        if set(numbers) == {number}:
            return [number]
        results, _ = self.digit_rec(clean)
        confirmed = {int(compact(text).removesuffix('区')) for text, score in results
                     if re.fullmatch(r'[0-9]{1,5}区?', compact(text)) and score >= .95}
        if confirmed == {number}:
            return [number]
        raise ValueError('区服数字笔画与文字识别结果不一致，请等待画面稳定后继续。')

    def owned_header_columns(self, img):
        """Keep QQ's v0.3.9 blue mask separate from WeChat's green mask."""
        return _owned_header_columns(img, self.account_type)

    def read_owned_cards(self, img, *, full_words=None):
        """Read movable cards strictly to the right of the fixed 拥有角色 column.

        Detect full card headers first so a clipped 4179 cannot be read as 179.
        A full header with an unreadable number is an error, never silently skipped.
        """
        active = self.owned_header_columns(img)
        spans, start = [], None
        for i, value in enumerate(np.r_[active, False]):
            if value and start is None:
                start = i
            elif not value and start is not None:
                if i-start >= 58:
                    spans.append((start+420, i+420))
                start = None
        cards = []
        # These words must come from this exact Observation, never a previous
        # frame. Crop OCR remains independent for numeric cross-validation.
        full_results = (None if full_words is None else
                        [(w.box, w.text, w.score) for w in full_words])
        for left, right in spans:
            # Both full edges must be inside the scrolled viewport.
            if clipped_header(left, right, False) or clipped_header(left, right, True):
                continue
            x = (left+right)/2
            evidence = self.card_digits.read(img[140:185, max(420,left-2):min(1280,right+2)])
            # The current full-frame OCR and independent pixel glyphs already
            # provide two reads. Only ambiguous cards need another crop OCR.
            # Do not cache evidence across frames, swipes or account changes.
            if evidence is not None and full_words is not None:
                full_numbers = set()
                for word in full_words:
                    if (left <= word.x <= right and 137 <= word.y <= 187 and word.score >= .95
                            and re.fullmatch(r'[0-9]{1,5}区?', compact(word.text))):
                        full_numbers.add(int(compact(word.text).removesuffix('区')))
                if full_numbers == {evidence[0]}:
                    cards.append((evidence[0], x))
                    continue
            roi = cv2.resize(img[137:187, max(420,left-2):min(1280,right+2)], None, fx=3, fy=3)
            result, _ = self.ocr(roi)
            numbers = [int(m.group(1)) for box, text, score in result or []
                       if (m := re.fullmatch(r'(\d{1,5})区?', compact(text))) and score >= .90]
            numbers = self.confirm_card_digits(evidence, numbers)
            if len(set(numbers)) != 1 or evidence is None:
                numbers = []
                # Scaling a tight crop can reduce recognition confidence (4174 in
                # the reported screenshot). Require agreement with an independent
                # full-frame read instead of lowering the acceptance threshold.
                candidates = {int(m.group(1)) for box, text, score in result or []
                              if (m := re.fullmatch(r'(\d{1,5})区?', compact(text))) and score >= .75}
                if full_results is None:
                    full_results, _ = self.ocr(img)
                full_numbers = set()
                for box, text, score in full_results or []:
                    pts = np.asarray(box)
                    cx, cy = pts.mean(axis=0)
                    m = re.fullmatch(r'(\d{1,5})区?', compact(text))
                    if m and score >= .95 and left <= cx <= right and 137 <= cy <= 187:
                        full_numbers.add(int(m.group(1)))
                corroborated = full_numbers & candidates
                if not candidates and len(full_numbers) == 1:
                    # A tight crop can turn 4621 into "162L". Never replace
                    # letters or infer adjacent numbers: reread more context and
                    # require agreement with the same card in the full frame.
                    crop_left = max(420, left-4)
                    context = img[125:198, crop_left:min(1280, right+4)]
                    for scale, grayscale in ((2, False), (3, True)):
                        variant = cv2.cvtColor(context, cv2.COLOR_BGR2GRAY) if grayscale else context
                        variant = cv2.resize(variant, None, fx=scale, fy=scale,
                                             interpolation=cv2.INTER_CUBIC)
                        reread, _ = self.ocr(variant)
                        strong, possible = set(), set()
                        for box, text, score in reread or []:
                            cx, cy = np.asarray(box).mean(axis=0) / scale
                            m = re.fullmatch(r'(\d{1,5})区?', compact(text))
                            if m and left <= cx+crop_left <= right and 137 <= cy+125 <= 187:
                                if score >= .75:
                                    possible.add(int(m.group(1)))
                                if score >= .95:
                                    strong.add(int(m.group(1)))
                        if possible - full_numbers:
                            break  # Disagreement stays an error, not a vote.
                        if strong == full_numbers:
                            corroborated = strong
                            break
                if len(corroborated) == 1:
                    numbers = list(corroborated)
            if len(set(numbers)) != 1 or not 1 <= numbers[0] <= 99999:
                detail = '、'.join(text for box, text, score in result or []) or '无识别结果'
                raise ValueError(f'拥有角色列表中完整卡片无法交叉确认区号（识别：{detail}），请等待画面稳定后继续。')
            cards.append((numbers[0], x))
        if not cards:
            raise ValueError('未识别到“拥有角色”右侧的完整区服卡片，请确认当前为“我的服务器”列表。')
        if len({n for n, x in cards}) != len(cards):
            raise ValueError('同一页出现重复区号，可能识别不准确，请检查后继续。')
        return cards

    def owned_boundary_clipped(self, img, right):
        """A card header cut by the viewport edge proves the list has not ended."""
        active = self.owned_header_columns(img)
        start = None
        for i, value in enumerate(np.r_[active, False]):
            if value and start is None:
                start = i
            elif not value and start is not None:
                if clipped_header(start+420, i+420, right):
                    return True
                start = None
        return False

    def victory_match(self, img):
        region = img[200:600, 400:900]
        return float(cv2.minMaxLoc(cv2.matchTemplate(region, self.victory, cv2.TM_CCOEFF_NORMED))[1])
