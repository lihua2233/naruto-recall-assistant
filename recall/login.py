"""Traverse the owned-role list, reusing the established new-role tutorial."""
import queue
import time

import cv2
import numpy as np

from .engine import Engine, FlowError, PHASES, UNLOCKED_LOBBY_SKIP_REASON, _frames_identical
from .vision import middle_role_selected, under_maintenance

MAIN_GEAR_WAIT = 0.5


def _return_choice_same_screen(before, after):
    """Verify header/footer outside the glowing middle card did not navigate away or dim."""
    if before is None or after is None or before.shape != after.shape:
        return False
    a = cv2.cvtColor(before, cv2.COLOR_BGR2GRAY)
    b = cv2.cvtColor(after, cv2.COLOR_BGR2GRAY)
    diff = cv2.absdiff(cv2.GaussianBlur(a, (3, 3), 0), cv2.GaussianBlur(b, (3, 3), 0))
    return bool(np.mean(diff[0:120, :] > 18) < .08 and np.mean(diff[550:700, :] > 18) < .08)


class LoginEngine(Engine):
    def __init__(self, device, vision, config, emit, control=None, *, initial_ob=None):
        super().__init__(device, vision, config, emit, control, initial_ob=initial_ob)
        self.phase = 'owned_open'
        self.servers = []
        self.visited = set()
        self.inventory_ready = False
        self.finished = False
        self.tutorial = False
        self.settings_verified = False
        self.logout_requested = False
        self.choice_confirmations = 0
        self.scroll_signature = None
        self.scroll_stable = 0
        self.main_attempts = 0
        self.reset_destination = 'owned_scan'
        self.open_requested = False
        self.search_direction = None
        self.start_index = 0
        self.start_choices = queue.Queue(maxsize=1)
        self.selection_attempts = 0
        self.login_attempts = 0
        self.entry_seen = False
        self.reopen_after_auth = False

    def on_auth_start(self):
        self.reopen_after_auth = True
        self.open_requested = False
        self.reset_scroll()

    def on_auth_finished(self, ob=None):
        # Some reconnects pass through the entrance after an intentional
        # settings logout. Count that already verified exit once the start
        # screen is observed, rather than clearing proof and visiting it again.
        if (ob is not None and ob.kind in ('login', 'servers') and
                self.phase in ('owned_exit', 'exit') and
                self.settings_verified and self.logout_requested):
            skipped_reason = None
            if self.tutorial and not (self.seen_victory and 'tasks' in self.post_seen):
                if self.unlocked_lobby_exit and not self.seen_victory:
                    skipped_reason = UNLOCKED_LOBBY_SKIP_REASON
                else:
                    raise FlowError('新区教学尚未验证完成，不能把授权恢复计为本区完成。')
            self.reopen_after_auth = False
            self.reset_scroll()
            self.complete_server(skipped_reason=skipped_reason)
            return
        if self.phase in ('entry', 'battle', 'post', 'exit'):
            raise FlowError('教学或退出进度尚未确认完成，请人工核对当前角色后重新开始任务。')
        # This is a sign-in, not a successfully completed server visit.
        self.settings_verified = self.logout_requested = False
        self.selection_attempts = self.login_attempts = 0
        self.entry_seen = self.tutorial = False
        self.reset_tutorial_state()
        self.main_attempts = self.choice_confirmations = 0
        self.reset_destination = 'owned_find' if self.inventory_ready else 'owned_scan'
        self.open_requested = self.reopen_after_auth = False
        self.reset_scroll()
        self.move('owned_open')

    def validate_observation(self, ob):
        if ob.kind == 'auth' and self.phase in (
                'owned_open', 'owned_reset', 'owned_scan', 'owned_find', 'owned_start'):
            self.reopen_after_auth = True
            self.open_requested = False
            self.reset_scroll()
            reason = ob.error or '游戏已退回账号授权页。'
            raise FlowError(reason + f'\n已保留 {len(self.servers)} 个区服的扫描清单；'
                            '请手动重新登录同一账号，停在开始游戏或我的服务器页面，再点击继续。'
                            '尚未确认完成的扫描会重新核对，未计为已登录。')
        super().validate_observation(ob)

    def on_resume(self):
        super().on_resume()
        self.main_attempts = self.login_attempts = self.choice_confirmations = 0
        self.reset_scroll()

    def server_label(self):
        return super().server_label() if self.inventory_ready else '列表扫描'

    def snapshot(self):
        data = super().snapshot()
        data.update(mode='login', servers=self.servers, visited=sorted(self.visited),
                    inventory_ready=self.inventory_ready, tutorial=self.tutorial,
                    settings_verified=self.settings_verified, logout_requested=self.logout_requested,
                    selection_attempts=self.selection_attempts, login_attempts=self.login_attempts,
                    entry_seen=self.entry_seen,
                    reopen_after_auth=self.reopen_after_auth,
                    start_index=self.start_index, planned_servers=self.servers[self.start_index:])
        return data

    def progress(self):
        self.emit('progress', dict(server=self.server if self.inventory_ready and self.phase != 'owned_select' else '—',
            completed=self.completed, skipped=self.skipped, target=len(self.servers) - self.start_index,
            scanned=None if self.inventory_ready else len(self.servers), phase=PHASES[self.phase], directory=str(self.run_dir)))

    def task_pending(self):
        return not self.finished

    def start_message(self):
        if self.cfg.login_start == 'choose':
            return '自动换区登录开始：先扫描全部拥有角色区服，扫描完成后等待选择起始位置。'
        return '自动换区登录开始：从“拥有角色”右侧第一张卡片起，按列表顺序遍历全部区服。'

    def submit_start(self, index):
        """Called by the UI; only the worker changes the traversal plan."""
        if (self.phase != 'owned_select' or self.control.stopped.is_set() or
                type(index) is not int or not 0 <= index < len(self.servers)):
            return False
        try:
            self.start_choices.put_nowait(index)
            return True
        except queue.Full:
            return False

    def finish_inventory(self):
        if not self.servers:
            raise FlowError('未读取到拥有角色区服，无法开始登录。')
        self.inventory_ready = True
        self.cfg.count = len(self.servers)
        self.log('完整列表：' + ' → '.join(map(str, self.servers)))
        if self.cfg.login_start == 'choose':
            self.move('owned_select')
            self.emit('choose_login_start', dict(engine=self, servers=tuple(self.servers)))
            # Wait inside this step: no screenshots, game actions or screen timeout.
            # Controller checks keep pause, stop and window close responsive.
            while True:
                self.control.check()
                try:
                    index = self.start_choices.get(timeout=.1)
                    break
                except queue.Empty:
                    continue
            self.control.check()
            self.start_index = index
        self.cfg.count = len(self.servers) - self.start_index
        self.server = self.servers[self.start_index]
        self.log(f'共扫描 {len(self.servers)} 个区服，从第 {self.start_index + 1} 个（{self.server} 区）开始，'
                 f'本次登录 {self.cfg.count} 个区服，直到列表末尾。')
        self.reset_scroll()
        self.move('owned_find')

    def completion_message(self):
        if self.skipped:
            return f'换区登录完成：完成 {self.completed} 个区服，跳过 {self.skipped} 个，已返回登录页面。'
        return f'换区登录完成：共 {self.completed} 个区服，已返回登录页面。'

    def reset_scroll(self):
        self.scroll_signature = None
        self.scroll_stable = 0
        self.search_direction = None

    def cards(self, ob):
        try:
            return self.vision.read_owned_cards(ob.image, full_words=ob.words)
        except ValueError as e:
            raise FlowError(str(e)) from e

    def scroll(self, right=False, quick=False):
        self.check_action()
        self._step_acted = True
        self._pending_frame = None
        self._clear_ocr_cache()
        a, b = (530, 1000) if right else (1000, 670)
        wechat = self.cfg.account_type == 'wechat'
        fast = self._is_fast()
        use_quick = quick if fast else (quick and wechat)
        self.log('短促右滑确认列表起点' if (use_quick and right) else
                 ('向右横向滑动拥有角色列表，查看前面的区服' if right else
                  '向左横向滑动拥有角色列表，查看后续区服'))
        if not fast:
            self.device.swipe(a, 330, b, 330, (180 if use_quick else 250) if wechat else 550)
            self.settle(.8, adaptive=False)
            return
        duration = 160 if use_quick else (220 if wechat else 280)
        self.device.swipe(a, 330, b, 330, duration)
        if not self._fast_capture():
            self.settle(.35, adaptive=False)
            return
        floor, poll_interval, max_wait = .14, .05, .65
        start = time.monotonic()
        self.control.sleep(floor)
        elapsed = floor
        self.check_action()
        prev = self.device.capture()
        self.check_action()
        while True:
            remaining = max_wait - max(elapsed, time.monotonic() - start)
            if remaining <= 1e-9:
                self._pending_frame = prev
                self.step_wait += max(elapsed, time.monotonic() - start)
                return
            pause = min(poll_interval, remaining)
            self.control.sleep(pause)
            elapsed += pause
            self.check_action()
            cur = self.device.capture()
            self.check_action()
            if _frames_identical(prev, cur):
                self._pending_frame = cur
                self.step_wait += max(elapsed, time.monotonic() - start)
                return
            prev = cur

    def at_edge(self, cards, confirmations=2):
        signature = tuple(n for n, x in cards)
        if signature == self.scroll_signature:
            self.scroll_stable += 1
        else:
            self.scroll_stable = 0
            self.last_progress = time.monotonic()
        self.scroll_signature = signature
        # Full inventory scanning still needs two unchanged swipes at its end.
        # Initial positioning uses one short probe plus the clipped-edge check.
        return self.scroll_stable >= confirmations

    def open_list(self, ob):
        if ob.kind == 'login':
            if self.tap_word(ob.find('点击换区'), '打开拥有角色列表', adaptive=False):
                self.open_requested = False
        elif ob.kind == 'servers':
            if self.inventory_ready and ob.has('拥有角色'):
                # Reuse the current viewport. Do not click the category or reset
                # its position when it is already the owned-role list.
                cards = self.cards(ob)
                self.reset_scroll()
                self.move('owned_find')
                self.find_owned_card(ob, cards)
                return
            if not self.open_requested:
                if self.tap_word(ob.find('我的服务器', region=(0, 100, 210, 300)), '选择我的服务器'):
                    self.open_requested = True
                else:
                    raise FlowError('未识别到“我的服务器”入口。')
            else:
                if not ob.has('拥有角色'):
                    self.open_requested = False
                    self._clear_ocr_cache()
                    return
                # Validate this is the owned list before resetting its horizontal position.
                self.cards(ob)
                self.reset_scroll()
                self.move('owned_reset')
        elif ob.kind in ('main', 'settings', 'logout_confirm'):
            # Starting from the village is also supported; do not count this as a visit.
            self.exit_controls(ob)
        elif self.close_foreground_popup(ob):
            return
        elif ob.kind not in ('loading', 'auth', 'unknown'):
            raise FlowError('请从开始游戏页、我的服务器列表或可打开设置的主界面启动。')

    def step(self, ob):
        self.check_account(ob)
        if self.reopen_after_auth:
            if ob.kind in ('unknown', 'loading'):
                return
            if ob.kind not in ('login', 'servers'):
                raise FlowError('请先手动登录同一账号，停在开始游戏或我的服务器页面，再点击继续。')
            self.on_auth_finished(ob)
        if self.phase in ('owned_find', 'owned_scan', 'owned_reset', 'owned_start') and (
                (ob.kind == 'login' and self.phase != 'owned_start') or
                (ob.kind == 'servers' and not ob.has('拥有角色'))):
            self.reset_scroll()
            self.open_requested = False
            self.move('owned_open')
            return
        if self.phase in ('entry', 'battle', 'post', 'exit'):
            # New-role flow owns its battle checkpoints and completion requirements.
            if self.phase == 'post' and not self.seen_victory:
                raise FlowError('未确认胜利结算，无法记为完成。')
            if self._is_waiting_for_new_page(ob):
                return
            if self.phase != 'battle' and self.handle_popup(ob):
                return
            super().step(ob)
            return
        if self.phase == 'owned_open':
            self.open_list(ob)
        elif self.phase in ('owned_reset', 'owned_scan', 'owned_find', 'owned_start') and self.close_foreground_popup(ob):
            return
        elif self.phase == 'owned_reset':
            if ob.kind != 'servers':
                return
            confirmations = 1 if (self._is_fast() or self.cfg.account_type == 'wechat') else 2
            if self.at_edge(self.cards(ob), confirmations=confirmations):
                if self.vision.owned_boundary_clipped(ob.image, right=False):
                    raise FlowError('列表左侧仍有被截断的卡片，未确认回到起点，请检查滑动是否生效。')
                self.reset_scroll()
                self.move(self.reset_destination)
            else:
                self.scroll(right=True, quick=True)
        elif self.phase == 'owned_scan':
            if ob.kind != 'servers':
                return
            cards = self.cards(ob)
            numbers = [n for n, x in cards]
            if self.servers and not set(numbers).intersection(self.servers):
                raise FlowError('滑动后区服列表没有重叠，无法确认是否漏区，请检查后继续。')
            for n in numbers:
                if n not in self.servers:
                    self.servers.append(n)
                    self.log(f'发现拥有角色区服：{n}')
            self.save()
            self.progress()
            if self.at_edge(cards):
                if self.vision.owned_boundary_clipped(ob.image, right=True):
                    raise FlowError('列表右侧仍有被截断的卡片，未确认遍历到末尾，请检查滑动是否生效。')
                self.finish_inventory()
            else:
                self.scroll()
        elif self.phase == 'owned_find':
            if ob.kind != 'servers':
                return
            self.find_owned_card(ob)
        elif self.phase == 'owned_start':
            if ob.kind == 'login':
                self.start_login(ob)
            elif ob.kind == 'servers':
                # A sent tap is not proof that a card opened. Re-read the fresh
                # list, recheck maintenance and retry only the same target.
                self.find_owned_card(ob)
        elif self.phase in ('owned_entry', 'owned_exit'):
            self.login_entry(ob)

    def find_owned_card(self, ob, cards=None):
        if cards is None:
            cards = self.cards(ob)
        for n, x in cards:
            if n == self.server:
                if under_maintenance(ob.image, x):
                    raise FlowError(f'{n} 区显示维护标记，请处理后继续。')
                if self.selection_attempts >= 3:
                    raise FlowError(f'{n} 区已尝试选择 3 次仍未进入登录页，暂停检查；未跳过该区。')
                self.tap((x, 285), f'目标 {n} 区已在当前画面，直接选择', adaptive=False)
                self.selection_attempts += 1
                self.move('owned_start')
                return
        # Position is based on the captured list order, not numeric server order.
        positions = {n: i for i, n in enumerate(self.servers)}
        if self.server not in positions:
            raise FlowError('目标区服不在本次遍历清单中，请检查任务记录。')
        visible = [positions[n] for n, x in cards if n in positions]
        if not visible or visible != sorted(visible):
            raise FlowError('当前列表与已记录顺序不一致，无法判断滑动方向，请检查后继续。')
        target = positions[self.server]
        if visible[0] < target < visible[-1]:
            raise FlowError(f'{self.server} 区应在当前列表中，但未可靠识别；未跳过该区，请检查后继续。')
        right = target < visible[0]
        if right != self.search_direction:
            self.reset_scroll()
            self.search_direction = right
        if self.at_edge(cards):
            raise FlowError(f'横向滑动后列表持续不变，未找到 {self.server} 区；未跳过该区，请检查后继续。')
        self.scroll(right=right)

    def start_login(self, ob):
        nums = ob.login_numbers()
        if str(self.server) not in nums:
            raise FlowError(f'登录页区号与目标 {self.server} 不一致，或区号无法可靠识别。')
        if self.login_attempts >= 3:
            raise FlowError(f'{self.server} 区已点击开始游戏 3 次仍停在登录页，暂停检查；未计为完成。')
        if self.tap_word(ob.find('开始游戏'), f'登录 {self.server} 区（第 {self.login_attempts + 1} 次）',
                         1., adaptive=False):
            self.login_attempts += 1
            self.settings_verified = self.logout_requested = False
            self.main_attempts = 0
            self.choice_confirmations = 0
            self.move('owned_entry')

    def handle_popup(self, ob):
        seq_before = self._tap_seq
        if ob.kind != 'return_choice':
            self.choice_confirmations = 0
        if ob.kind == 'item_reward':
            self.tap_word(self.vision.find_item_reward_confirm(ob), '关闭获得物品弹窗：点击确定')
        elif ob.kind in ('skip_tutorial', 'friend_rank'):
            label = '开始冒险' if ob.kind == 'skip_tutorial' else '确定'
            button = ob.popup_button(ob.kind)
            self.tap_word(button, f'{"跳过新手关卡提示" if ob.kind == "skip_tutorial" else "好友排名展示"}：点击{label}')
        elif ob.kind == 'announcement':
            self.tap(self.vision.find_popup_close(ob.image) or (1060, 90), '关闭登录公告')
        elif ob.kind == 'return_welcome':
            self.tap_word(ob.find('我回来了', '我回买了'), '确认重返木叶')
        elif ob.kind == 'return_gift':
            self.tap_word(ob.find('领取礼物'), '领取回归专属礼物')
        elif ob.kind == 'return_choice':
            if middle_role_selected(ob.image):
                if (self.choice_confirmations == 0 and self._is_fast() and
                        self._fast_capture()):
                    confirm_word = ob.find('确定选择')
                    self.choice_confirmations = 1
                    self.control.sleep(.20)
                    self.step_wait += .20
                    self.check_action()
                    fresh = self.device.capture()
                    self.check_action()
                    self.emit('preview', fresh)
                    same_shape = fresh is not None and fresh.shape == ob.image.shape
                    selected_fresh = same_shape and middle_role_selected(fresh)
                    if selected_fresh and _return_choice_same_screen(ob.image, fresh):
                        self.tap_word(confirm_word, '已确认中间角色金色选框和绿色勾选，确定选择')
                        self.choice_confirmations = 0
                    else:
                        self.choice_confirmations = 1 if selected_fresh else 0
                        self._pending_frame = fresh
                else:
                    self.choice_confirmations += 1
                    if self.choice_confirmations >= 2:
                        self.tap_word(ob.find('确定选择'), '已确认中间角色金色选框和绿色勾选，确定选择')
                        self.choice_confirmations = 0
            else:
                self.choice_confirmations = 0
                self.tap((640, 350), '选择中间角色，等待选定特效')
        elif ob.kind == 'return_activity':
            self.tap(self.vision.find_popup_close(ob.image) or (1235, 35), '关闭重返木叶活动窗口')
        elif ob.kind == 'popup_close':
            claim = None if ob.has('立即前往', '进入直播') else self.vision.find_claim_button(ob)
            if claim:
                self.tap_word(claim, '领取当前弹窗奖励')
            elif (close := self.vision.find_popup_close(ob.image)):
                self.tap(close, '关闭当前活动窗口')
            else:
                return False
        elif ob.kind == 'login_reward':
            self.tap_word(ob.popup_button(ob.kind), '领取登录奖励')
        else:
            return False
        self.main_attempts = 0
        if self._tap_seq != seq_before and self._wait_for_new_page() and ob.kind != 'return_choice':
            tag = 'popup' if ob.kind in ('announcement', 'return_activity', 'popup_close') else 'page'
            self._arm_page_wait(ob, tag)
        return True

    def login_entry(self, ob):
        if ob.kind not in ('login', 'loading', 'unknown', 'auth'):
            self.entry_seen = True
        if self.handle_popup(ob):
            return
        if ob.kind == 'server_full':
            raise FlowError('当前区服提示服务器注册已满，请手动检查后继续。')
        if ob.kind == 'difficulty' or (ob.kind == 'dialog' and ob.has('欢迎来到木叶村')):
            self.tutorial = True
            self.reset_tutorial_state()
            self.log('识别到新区初始页面，接入自动创建新区账号流程。')
            self.move('entry')
            self.entry(ob)
        elif ob.kind in ('main', 'settings', 'logout_confirm'):
            self.exit_controls(ob)
        elif ob.kind == 'login':
            if not (self.settings_verified and self.logout_requested):
                if self.phase == 'owned_entry' and self.login_attempts and not self.entry_seen:
                    self.start_login(ob)
                    return
                raise FlowError('尚未验证设置中的退出操作就返回登录页，不计为成功，请检查是否掉线。')
            self.complete_server()
        elif ob.kind not in ('loading', 'auth'):
            # Handle visible claim buttons and recognized close icons even if another
            # activity appears; never open activities or chase red-dot badges.
            claim = self.vision.find_claim_button(ob)
            if claim:
                self.main_attempts = 0
                self.tap_word(claim, '领取当前弹窗奖励')
            elif (close := self.vision.find_popup_close(ob.image)):
                self.main_attempts = 0
                self.tap(close, '关闭当前活动窗口')

    def exit_controls(self, ob):
        if ob.kind == 'main':
            # A visible village is only a candidate. Settings must actually open.
            claim = self.vision.find_claim_button(ob)
            if claim:
                self.main_attempts = 0
                self.tap_word(claim, '领取当前弹窗奖励')
                return
            if (close := self.vision.find_popup_close(ob.image)):
                self.main_attempts = 0
                self.tap(close, '关闭当前活动窗口')
                return
            if self.main_attempts >= 5:
                raise FlowError('点击左侧齿轮后未能打开设置，可能仍有引导或弹窗遮挡；未计为完成。')
            if self.main_attempts == 0:
                self.check_action()
                self.log('识别到木叶主界面，等待 0.5 秒后点击左侧齿轮')
                self.settle(MAIN_GEAR_WAIT, adaptive=False)
                self.check_action()
            self.main_attempts += 1
            self.tap((55, 148), '点击左侧齿轮，验证能否退出登录', MAIN_GEAR_WAIT, adaptive=False)
            self._arm_page_wait(ob, 'page')
        elif ob.kind == 'settings':
            self.main_attempts = 0
            if self.tap_word(ob.find('重新登录', '重新登陆'), '设置已打开，点击重新登录/换区'):
                self._arm_page_wait(ob, 'page')
                self.settings_verified = self.phase != 'owned_open'
                if self.phase == 'owned_entry':
                    self.move('owned_exit')
        elif ob.kind == 'logout_confirm':
            if self.phase != 'owned_open' and not self.settings_verified:
                raise FlowError('未确认设置入口，不能将当前退出计为本区完成。')
            if self.tap_word(ob.find('确定', region=(350, 390, 650, 520)), '确认退出当前区服', 1., adaptive=not self._wait_for_new_page()):
                self._arm_page_wait(ob, 'page')
                self.logout_requested = self.phase != 'owned_open'

    def exit_game(self, ob):
        # Called by the reused tutorial after victory + post-battle guide, or an unlocked-lobby exit.
        if ob.kind == 'login':
            if (self.seen_victory and 'tasks' in self.post_seen and
                    self.settings_verified and self.logout_requested):
                self.complete_server()
            elif (self.unlocked_lobby_exit and not self.seen_victory and
                    self.settings_verified and self.logout_requested):
                self.complete_server(skipped_reason=UNLOCKED_LOBBY_SKIP_REASON)
            else:
                raise FlowError('新区教学、战后引导或退出尚未确认完成，不能继续下一区。')
        elif not self.handle_popup(ob):
            self.exit_controls(ob)

    def complete_server(self, *, skipped_reason=None):
        if self.server in self.visited:
            raise FlowError('当前区服已经完成，停止重复计数。')
        self.visited.add(self.server)
        if skipped_reason is not None:
            self.skipped += 1
            self.record(skipped_reason)
        else:
            self.completed += 1
            self.record('新区流程完成并退出' if self.tutorial else '登录领取完成并退出')
        remaining = [n for n in self.servers[self.start_index:] if n not in self.visited]
        if not remaining:
            self.finished = True
            self.move('owned_done')
            return
        self.server = remaining[0]
        self.tutorial = False
        self.reset_tutorial_state()
        self.choice_confirmations = 0
        self.settings_verified = self.logout_requested = False
        self.main_attempts = 0
        self.selection_attempts = self.login_attempts = 0
        self.entry_seen = False
        self.open_requested = False
        self.reset_destination = 'owned_find'
        self.move('owned_open')
