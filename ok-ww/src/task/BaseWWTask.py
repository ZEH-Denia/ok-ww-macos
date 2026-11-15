import math
import re
import sys
import time
from datetime import datetime, timedelta
from typing import List

import numpy as np

from ok import BaseTask, Logger, find_boxes_by_name, og, find_color_rectangles, mask_white, Box
from ok import CannotFindException
import cv2

from src.Labels import Labels
from src.scene.WWScene import WWScene

logger = Logger.get_logger(__name__)
number_re = re.compile(r'(\d+)')
stamina_re = re.compile(r'(\d+)/(\d+)')
LOGIN_TEXTS = ["登录", re.compile('Log|点击连接|Click to Connect', re.IGNORECASE), '登入']
LOGIN_CLICK_SETTLE_TIME = 4  # seconds; keep below AutoLoginTask trigger_interval (5) so triggers don't overlap
f_white_color = {
    'r': (235, 255),  # Red range
    'g': (235, 255),  # Green range
    'b': (235, 255)  # Blue range
}
processed_feature = False
WIDE_MODE_UI_SCALE = 0.75


class BaseWWTask(BaseTask):
    map_zoomed = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.monthly_card_config = self.get_global_config('Monthly Card Config')
        self.char_config = self.get_global_config('Character Config')
        self.key_config = self.get_global_config('Game Hotkey')  # 游戏热键配置
        self.next_monthly_card_start = 0
        self.scene: WWScene | None = None
        if sys.platform == 'darwin':
            # Read the interaction prompt by OCR when the badge template is older
            # than the installed client (it never reaches the 0.8 threshold there).
            self.default_config.setdefault('OCR Pickup Prompt (macOS)', True)

    @property
    def logged_in(self):
        return og.my_app.logged_in

    @logged_in.setter
    def logged_in(self, value):
        og.my_app.logged_in = value

    def is_open_world_auto_combat(self):
        from src.task.AutoCombatTask import AutoCombatTask
        from src.task.TacetTask import TacetTask
        from src.task.DailyTask import DailyTask
        if isinstance(self, AutoCombatTask):
            if not self.in_realm():
                return True
        elif isinstance(self, (TacetTask, DailyTask)):
            return True
        return False

    def zoom_map(self, esc=True):
        if not self.map_zoomed:
            self.log_info('zoom map to max')
            self.map_zoomed = True
            self.send_key('m', after_sleep=1)
            self.click_relative(0.94, 0.33, after_sleep=0.5)
            if esc:
                self.send_key('esc', after_sleep=1)

    def validate(self, key, value):
        message = self.validate_config(key, value)
        if message:
            return False, message
        else:
            return True, None

    def absorb_echo_text(self, ignore_config=False):
        if self.game_lang == 'zh_CN' or self.game_lang == 'en_US' or self.game_lang == 'zh_TW':
            return re.compile(r'(吸收|Absorb)')
        else:
            return None

    @property
    def absorb_echo_feature(self):
        return self.get_feature_by_lang('absorb')

    def get_feature_by_lang(self, feature):
        lang_feature = feature + '_' + self.game_lang
        if self.feature_exists(lang_feature):
            return lang_feature
        else:
            return None

    def set_check_monthly_card(self, next_day=False):
        if self.monthly_card_config.get('Check Monthly Card'):
            now = datetime.now()
            hour = self.monthly_card_config.get('Monthly Card Time')
            # Calculate the next 4 o'clock in the morning
            next_four_am = now.replace(hour=hour, minute=0, second=0, microsecond=0)
            if now >= next_four_am or next_day:
                next_four_am += timedelta(days=1)
            next_monthly_card_start_date_time = next_four_am - timedelta(seconds=30)
            # Subtract 1 minute from the next 4 o'clock in the morning
            self.next_monthly_card_start = next_monthly_card_start_date_time.timestamp()
            logger.info('set next monthly card start time to {}'.format(next_monthly_card_start_date_time))
        else:
            self.next_monthly_card_start = 0

    @property
    def f_search_box(self):
        f_search_box = self.get_box_by_name('pick_up_f_hcenter_vcenter')
        f_search_box = f_search_box.copy(x_offset=-f_search_box.width * 0.3,
                                         width_offset=f_search_box.width * 0.65,
                                         height_offset=f_search_box.height * 6.5,
                                         y_offset=-f_search_box.height * 5,
                                         name='search_dialog')
        return f_search_box

    # Labels that appear next to the interaction badge in the Chinese client.
    _F_PROMPT_PATTERN = re.compile('吸收|调查|拾取|开启|采集|领取|挑战|进入|传送|查看|'
                                   'Absorb|Investigate|Pick|Collect|Open|Claim|Enter', re.IGNORECASE)
    # Pressing F at a chest or a herb is harmless, but F in front of an NPC opens a
    # dialog, so the automatic pickup only reacts to these words.
    PICK_UP_TEXT = ['吸收', 'Absorb']

    # Buttons whose templates are older than the installed client, with the labels the
    # current client shows instead. Used only when the template lookup finds nothing.
    _OCR_BUTTON_TEXTS = {
        'boss_proceed': ['直接挑战', '前往挑战', '挑战'],
        'team_start_challenge': ['开启挑战', '单人挑战', '开始挑战'],
        'fast_travel_custom': ['快速编队'],
        'gray_teleport': ['传送'],
        'remove_custom': ['取消'],
        'team_close': ['快速编队', '关闭'],
        'gray_book_boss': ['讨伐强敌'],
        'gray_book_all_monsters': ['残象聚落', '梦魇夜除'],
    }

    def ocr_buttons(self, name, box=None, raise_if_not_found=False, labels_override=None, exact=False):
        """Locate a button by reading its label (macOS fallback).

        Measured on the live client: boss_proceed matches at 0.0 while the button it
        stands for (直接挑战) reads at 1.00 through OCR. Without this the whole
        teleport flow aborted with "can't find boss_proceed", so the task never
        reached the boss and the character just stood in the instance.
        """
        labels = labels_override or self._OCR_BUTTON_TEXTS.get(name)
        if not labels:
            return None
        try:
            if box is None and name in ('boss_proceed',):
                box = self.box_of_screen(0.9113, 0.229, 0.9613, 0.861)
            if name == 'boss_proceed' and box is not None:
                # Upstream's box (x 0.9113-0.9613) is calibrated for a wider window:
                # on this client the 直接挑战 buttons sit around x 0.84-0.88, so the
                # lookup has to look further left or it finds nothing at all.
                box = self.box_of_screen(0.80, 0.229, 0.995, 0.861)
            for attempt in range(3):
                for label in labels:
                    logger.info(f'OCR fallback: looking for {name} as «{label}»'
                                f'{"(exact)" if exact else ""} (attempt {attempt + 1}) in {box}')
                    pattern = re.compile(f'^\\s*{re.escape(label)}\\s*$') if exact \
                        else re.compile(re.escape(label))
                    found = self.ocr(box=box, match=pattern)
                    if not found and not exact and box is not None:
                        # A drop prompt is not always inside the centre box (the camera
                        # moves while walking to it), so look at the whole frame too.
                        found = self.ocr(box=None, match=pattern)
                    if found:
                        boxes = found if isinstance(found, list) else [found]
                        result = [Box(item.x, item.y, item.width, item.height, 0.9, name) for item in boxes]
                        logger.info(f'OCR fallback found {name} as «{label}» x{len(result)}')
                        return result
                # The page may still be rendering right after the tab click.
                self.sleep(1.5)
        except Exception as error:  # noqa: BLE001 - fallback must not break callers
            logger.debug(f'OCR button lookup for {name} failed: {error}')
        return None

    def pick_up_text(self):
        """The words that mean "absorb this drop" in the configured language."""
        return self.config.get('Pick Up White List') or self.PICK_UP_TEXT

    def find_pick_up_f(self, box=None, target_text=None):
        """Return (box, from_ocr) for the interaction prompt badge.

        Template first (exact on Windows builds), then the OCR fallback, because on
        the App Store client the badge template never reaches the 0.8 threshold.
        """
        found = self.find_one(Labels.pick_up_f_hcenter_vcenter, box=box or self.f_search_box,
                              threshold=0.8)
        if found:
            return found, False
        ocr_box = self.find_f_by_ocr(target_text)
        return ocr_box, ocr_box is not None

    def find_f_by_ocr(self, target_text=None):
        """macOS fallback: find the interaction prompt by reading its text.

        The F badge template matches at ~0.15 on the App Store client (measured on a
        live frame, at the right position) while callers ask for 0.8, so prompts were
        never found and echo pickup stalled with "can't find the f to enter". The
        label next to the badge is read by OCR at high confidence, and deriving the
        badge box from it keeps every existing caller working: they click or walk to
        the returned box either way.
        """
        if sys.platform != 'darwin':
            return None
        if not self.config.get('OCR Pickup Prompt (macOS)', True):
            return None

        patterns = target_text if target_text is not None else [self._F_PROMPT_PATTERN]
        if isinstance(patterns, (re.Pattern, str)):
            patterns = [patterns]
        try:
            texts = self.ocr(box=self.f_search_box, match=patterns)
        except Exception as error:  # noqa: BLE001 - a failed OCR must not break pickup
            logger.debug(f'OCR prompt lookup failed: {error}')
            return None
        if not texts:
            return None

        # The label box itself is returned: it is part of the prompt, so callers that
        # only need "is there a prompt" and callers that press F both work, and no
        # guessed badge offset can drift. Upstream derives the label box from the
        # badge with a 5.2 badge-width gap, which is the reverse of this.
        box = texts[0].copy(name='pick_up_label_ocr')
        logger.info(f'macOS OCR found the interaction prompt «{getattr(box, "name", box)}» '
                    f'at ({int(box.x)},{int(box.y)}) {int(box.width)}x{int(box.height)}')
        return box

    def find_f_with_claim_text(self):
        return self.find_f_with_text(target_text=[re.compile('领取|領取|Claim', re.IGNORECASE)])

    def find_f_with_text(self, target_text=None):
        f, from_ocr = self.find_pick_up_f(target_text=target_text)
        if not f:
            return None
        if not target_text:
            return f

        start = time.time()
        percent = 1.0 if from_ocr else 0.0
        while time.time() - start < 1 and not from_ocr:
            percent = self.calculate_color_percentage(f_white_color, f)
            if percent > 0.5:
                break
            self.next_frame()
            self.log_debug(f'f white color percent: {percent} wait')
        if percent < 0.5:
            return None

        if target_text:
            search_text_box = f.copy(x_offset=f.width * 5.2, width_offset=f.width * 6, height_offset=4.5 * f.height,
                                     y_offset=-0.8 * f.height, name='search_text_box')
            text = self.ocr(box=search_text_box, match=target_text)
            logger.debug(f'found f with text {text}, target_text {target_text}')
            if text:
                if text[0].y > search_text_box.y + f.height * 1:
                    logger.debug(f'found f with text {text} below, target_text {target_text}')
                    self.scroll_relative(0.5, 0.5, 1)
                return f
        else:
            return f

    def has_target(self):
        return False

    def walk_to_yolo_echo(self, time_out=8, update_function=None, echo_threshold=0.5):
        last_direction = None
        start = time.time()
        no_echo_start = 0
        while time.time() - start < time_out:
            self.next_frame()
            if self.pick_f():
                self.log_debug('pick echo success')
                self._stop_last_direction(last_direction)
                return True
            if self.in_combat():
                self.log_debug('pick echo has_target return fail')
                self._stop_last_direction(last_direction)
                return False
            echos = self.find_echos(threshold=echo_threshold)
            if not echos:
                if no_echo_start == 0:
                    no_echo_start = time.time()
                elif time.time() - no_echo_start > 3:
                    self.log_debug(f'walk front to_echo, no echos found, break')
                    break
                next_direction = 'w'
            else:
                no_echo_start = 0
                echo = echos[0]
                center_distance = echo.center()[0] - self.width_of_screen(0.5)
                threshold = 0.05 if not last_direction else 0.15
                if abs(center_distance) < self.height_of_screen(threshold):
                    if echo.y + echo.height > self.height_of_screen(0.65):
                        next_direction = 's'
                    else:
                        next_direction = 'w'
                elif center_distance > 0:
                    next_direction = 'd'
                else:
                    next_direction = 'a'
            last_direction = self._walk_direction(last_direction, next_direction)
            if update_function is not None:
                update_function()
        self._stop_last_direction(last_direction)

    def _walk_direction(self, last_direction, next_direction):
        if next_direction != last_direction:
            self._stop_last_direction(last_direction)
            if next_direction:
                self.send_key_down(next_direction)
        return next_direction

    def _stop_last_direction(self, last_direction):
        if last_direction:
            self.send_key_up(last_direction)
            self.sleep(0.01)
        return None

    def walk_to_box(self, find_function, time_out=30, end_condition=None, y_offset=0.05, x_threshold=0.07,
                    use_hook=False):
        start = time.time()
        while time.time() - start < time_out:
            if ended := self.do_walk_to_box(find_function, time_out=time_out - (time.time() - start),
                                            end_condition=end_condition, y_offset=y_offset,
                                            x_threshold=x_threshold, use_hook=use_hook):
                return ended

    def do_walk_to_box(self, find_function, time_out=30, end_condition=None, y_offset=0.05, x_threshold=0.07,
                       use_hook=False):
        if find_function:
            self.wait_until(lambda: (not end_condition or end_condition()) or find_function(), raise_if_not_found=True,
                            time_out=time_out)
        last_direction = None
        start = time.time()
        ended = False
        running = False
        last_target = None
        centered = False
        while time.time() - start < time_out:
            self.next_frame()
            if end_condition:
                ended = end_condition()
                if ended:
                    logger.info(f'do_walk_to_box ended {ended}')
                    break
            treasure_icon = find_function()
            if isinstance(treasure_icon, list):
                if len(treasure_icon) > 0:
                    treasure_icon = treasure_icon[0]
                else:
                    treasure_icon = None
            if treasure_icon:
                last_target = treasure_icon
            if last_target is None:
                next_direction = self.opposite_direction(last_direction)
                self.log_info('find_function not found, change to opposite direction')
            else:
                x, y = last_target.center()
                y = max(0, y - self.height_of_screen(y_offset))
                x_abs = abs(x - self.width_of_screen(0.5))
                threshold = 0.04 if not last_direction else x_threshold
                centered = centered or x_abs <= self.width_of_screen(threshold)
                if not centered:
                    if x > self.width_of_screen(0.5):
                        next_direction = 'd'
                    else:
                        next_direction = 'a'
                else:
                    if last_direction == 's':
                        center = 0.45
                    elif last_direction == 'w':
                        center = 0.6
                    else:
                        center = 0.5
                    if y > self.height_of_screen(center):
                        next_direction = 's'
                    else:
                        next_direction = 'w'
            if next_direction != last_direction:
                if last_direction:
                    self.send_key_up(last_direction)
                    self.sleep(0.001)
                last_direction = next_direction
                if next_direction:
                    self.send_key_down(next_direction)
            if running:
                if not self.find_one('on_the_wall', threshold=0.7):
                    self.log_info('not on the wall, stop running')
                    self.mouse_up(key='right')
            else:
                if next_direction == 'w' and self.find_one('on_the_wall', threshold=0.7):
                    self.log_info('on the wall, start running')
                    running = True
                    self.mouse_down(key='right')
                    self.sleep(0.1)
            if use_hook and next_direction == 'w':
                if self.find_one('tool_teleport', 0.75):
                    self.send_key(self.key_config['Tool Key'])
                    self.sleep(3)
                    continue
        if last_direction:
            self.send_key_up(last_direction)
            self.sleep(0.001)
        if running:
            self.send_key_up(self.key_config.get('Dodge Key'))
        if not end_condition:
            return last_direction is not None
        else:
            return ended

    def opposite_direction(self, direction):
        if direction == 'w':
            return 's'
        elif direction == 's':
            return 'w'
        elif direction == 'a':
            return 'd'
        elif direction == 'd':
            return 'a'
        else:
            return 'w'

    def get_direction(self, location_x, location_y, screen_width, screen_height, centered, current_direction):
        """
        Determines the direction ('w', 'a', 's', 'd') closest to the screen center.
        Args:
            location_x: The x-coordinate of the point.
            location_y: The y-coordinate of the point.
            screen_width: The width of the screen.
            screen_height: The height of the screen.
        Returns:
            A string "w", "a", "s", or "d".
        """
        if screen_width <= 0 or screen_height <= 0:
            # Handle invalid dimensions, default based on horizontal position
            return "a" if location_x < screen_width / 2 else "d"
        center_x = screen_width / 2
        center_y = screen_height / 2
        # Calculate vector from point towards the center
        delta_x = center_x - location_x
        delta_y = center_y - location_y
        # Determine dominant direction based on vector magnitude
        direction = None
        if (abs(delta_x) > abs(delta_y) or (not current_direction and abs(delta_x) > 0.05 * screen_height)
                or abs(delta_x) > 0.15 * screen_height):
            # More horizontal movement needed
            return "a" if delta_x > 0 else "d"

            # More vertical movement needed (or equal)
        return "w" if delta_y > 0 else "s"

    def find_treasure_icon(self):
        return self.find_one('treasure_icon', box=self.box_of_screen(0.03, 0.1, 0.97, 0.81, hcenter=True, vcenter=True),
                             threshold=0.8,
                             target_height=720)

    def click(self, x=-1, y=-1, move_back=False, name=None, interval=-1, move=False, down_time=0.01, after_sleep=0,
              key="left"):
        if x == -1 and y == -1:
            x = self.width_of_screen(0.5)
            y = self.height_of_screen(0.5)
            move = False
            down_time = 0.01
        else:
            down_time = 0.2
        return super().click(x, y, move_back, name, interval, move=move, down_time=down_time, after_sleep=after_sleep,
                             key=key)

    def check_for_monthly_card(self):
        if self.should_check_monthly_card():
            start = time.time()
            logger.info(f'check_for_monthly_card start check')
            if self.in_combat():
                logger.info(f'check_for_monthly_card in combat return')
                return time.time() - start
            if self.in_team_and_world():
                logger.info(f'check_for_monthly_card in team send sleep until monthly card popup')
                monthly_card = self.wait_until(self.handle_monthly_card, time_out=120, raise_if_not_found=False)
                logger.info(f'wait monthly card end {monthly_card}')
                cost = time.time() - start
                return cost
        return 0

    def in_realm(self):
        return not bool(getattr(self, 'treat_as_not_in_realm', False)) and self.find_one('illusive_realm_exit',
                                                                                         threshold=0.7,
                                                                                         frame_processor=convert_bw) and self.in_team() and not self.find_one(
            'world_earth_icon', threshold=0.55,
            frame_processor=convert_bw)

    def in_world(self):
        return self.find_one('world_earth_icon', threshold=0.55,
                             frame_processor=convert_bw) and self.in_team() and not self.find_one('illusive_realm_exit',
                                                                                                  threshold=0.7,
                                                                                                  frame_processor=convert_bw)

    def in_illusive_realm(self):
        return self.find_one('new_realm_4') and self.in_realm() and self.find_one('illusive_realm_menu', threshold=0.6)

    def walk_until_f(self, direction='w', time_out=1, raise_if_not_found=True, backward_time=0, target_text=None,
                     check_combat=False, running=False):
        logger.info(f'walk_until_f direction {direction} target_text: {target_text}')
        if not self.find_f_with_text(target_text=target_text):
            # 视角朝前
            self.middle_click(after_sleep=0.2)
            if backward_time > 0:
                if self.send_key_and_wait_f('s', raise_if_not_found, backward_time, target_text=target_text,
                                            running=running, check_combat=check_combat):
                    logger.info('walk backward found f')
                    return True
            if self.send_key_and_wait_f(direction, raise_if_not_found, time_out, target_text=target_text,
                                        running=running, check_combat=check_combat):
                logger.info('walk forward found f')
                return True
            return False
        else:
            return True

    def get_stamina(self):
        boxes = self.wait_ocr(0.49, 0.0, 0.92, 0.10, raise_if_not_found=False,
                              match=[number_re, stamina_re])
        if not boxes:
            self.screenshot('stamina_error')
            return -1, -1, -1
        current = 0
        back_up = 0
        for box in boxes:
            if match := stamina_re.search(box.name):
                current = int(match.group(1))
            elif match := number_re.search(box.name):
                back_up = int(match.group(1))
        self.info_set('current_stamina', current)
        self.info_set('back_up_stamina', back_up)
        return current, back_up, current + back_up

    def use_stamina(self, once=60, must_use=0):
        self.sleep(1)
        current, back_up, total = self.get_stamina()
        if current >= once * 2:
            used = once * 2
            use_double = True
            logger.info(f"当前体力大于等于双倍, {current} >= {once * 2}")
        elif must_use > once and total >= once * 2:
            used = once * 2
            use_double = True
            logger.info(f"当前加备用大于日常剩余所需, 使用双倍, {must_use} >= {once} and {total} >= {once * 2}")
        else:
            used = once
            use_double = False
            logger.info(f"使用单倍体力")
        if use_double:
            btn = self.click_dialog_right_button()
        else:
            btn = self.click_dialog_left_button()
        if self.wait_feature('gem_add_stamina', horizontal_variance=0.4, vertical_variance=0.05,
                             time_out=2, settle_time=0.5):  # 看是否需要使用备用体力
            self.click_relative(0.70, 0.71, hcenter=True, after_sleep=1)  # 点击确认
            self.click_relative(0.70, 0.71, hcenter=True, after_sleep=1)
            self.back(after_sleep=1)
            self.click(btn, after_sleep=1)

        current -= used
        must_use -= used
        total -= used
        if total < once:
            logger.info(f"current stamina: {current} not enough to continue")
            can_continue = False
        elif must_use <= 0 and current < once:
            can_continue = False
            logger.info(f"current stamina: {current} must_use completed, no need to use back_up")
        else:
            can_continue = True
        return can_continue, used

    def send_key_and_wait_f(self, direction, raise_if_not_found, time_out, running=False, target_text=None,
                            check_combat=False):
        if time_out <= 0:
            return
        self.send_key_down(direction)
        if running:
            self.sleep(0.1)
            self.mouse_down(key='right')
        f_found = self.wait_until(
            lambda: self.find_f_with_text(target_text=target_text) or (check_combat and self.in_combat()),
            time_out=time_out,
            raise_if_not_found=False)
        self.send_key_up(direction)
        if running:
            self.sleep(0.1)
            self.mouse_up(key='right')
        if not f_found:
            if raise_if_not_found:
                raise CannotFindException('cant find the f to enter')
            else:
                logger.warning(f"can't find the f to enter")
                return False
        return f_found

    def run_until(self, condiction, direction, time_out, raise_if_not_found=False, running=False, target=False,
                  post_walk=0):
        if time_out <= 0:
            return
        self.send_key_down(direction)
        if running:
            self.sleep(0.1)
            logger.debug(f'run_until condiction {condiction} direction {direction}')
            self.mouse_down(key='right')
        start = time.time()
        result = None
        while time.time() - start < time_out:
            if result := condiction():
                break
            if target:
                self.middle_click(interval=0.5)
            self.sleep(0.02)
        if result and post_walk:
            self.sleep(post_walk)
        self.send_key_up(direction)
        if running:
            self.sleep(0.1)
            self.mouse_up(key='right')

        if raise_if_not_found and not result:
            raise Exception('wait condition failed while walking')
        return result

    def is_moving(self):
        return False

    def handle_claim_button(self):
        while self.wait_until(self.has_claim, raise_if_not_found=False, time_out=1.5):
            self.sleep(0.5)
            self.send_key('esc')
            self.sleep(0.5)
            logger.info(f"handle_claim_button found a claim reward")
            return True

    def has_claim_stamina(self):
        return not self.in_team()[0] and self.find_one('claim_stamina_sign')

    def has_claim(self):
        return not self.in_team()[0] and self.find_one('claim_cancel_button_hcenter_vcenter', horizontal_variance=0.05,
                                                       vertical_variance=0.1, threshold=0.8)

    def test_absorb(self):
        # self.set_image('tests/images/absorb.png')
        image = cv2.imread('tests/images/absorb.png')
        result = self.executor.ocr_lib(image, use_det=True, use_cls=False, use_rec=True)
        self.logger.info(f'ocr_result {result}')

    def find_echos(self, threshold=0.3):
        """
        Main function to load ONNX model, perform inference, draw bounding boxes, and display the output image.

        Args:
            onnx_model (str): Path to the ONNX model.
            input_image (ndarray): Path to the input image.

        Returns:
            list: List of dictionaries containing detection information such as class_id, class_name, confidence, etc.
        """
        # Load the ONNX model
        ret = og.my_app.yolo_detect(self.frame, threshold=threshold, label=0)

        for box in ret:
            box.y += box.height * 1 / 3
            box.height = 1
        self.draw_boxes("echo", ret)
        return ret

    def yolo_find_all(self, threshold=0.3):
        """
        Main function to load ONNX model, perform inference, draw bounding boxes, and display the output image.

        Args:
            onnx_model (str): Path to the ONNX model.
            input_image (ndarray): Path to the input image.

        Returns:
            list: List of dictionaries containing detection information such as class_id, class_name, confidence, etc.
        """
        # Load the ONNX model
        boxes = og.my_app.yolo_detect(self.frame, threshold=threshold, label=-1)
        ret = sorted(boxes, key=lambda detection: detection.confidence, reverse=True)
        return ret

    def pick_echo(self):
        if self.find_f_with_text(target_text=self.absorb_echo_text()):
            self.send_key('f')
            if not self.handle_claim_button():
                self.log_debug('found a echo picked')
                return True

    def ensure_echo_collected(self, seconds=25.0):
        """Keep looking for a dropped echo before the flow moves on (macOS).

        Measured: after a boss died the task clicked 重新挑战 with the echo still on
        the ground, because the short circle sweep happened to miss it. This sweep
        runs longer, presses F on any prompt it reads, and only gives up after a few
        empty passes - an echo left behind is a wasted run.
        """
        if sys.platform != 'darwin':
            return False
        try:
            fast = bool(self.config.get('Faster Pacing (macOS)', True))
        except Exception:  # noqa: BLE001 - no config loaded: keep the fast default
            fast = True
        if self.pick_echo():
            logger.info('echo collected right away')
            return True
        # The drop lands *after* the kill, not with it: measured, the objective was
        # cleared at 23:15:12 while the echo only showed up on the ground at 23:15:29,
        # and the earlier eight second window had already moved on - an echo was lost
        # with the bot standing right next to it. So wait for it in place first, pressing
        # F the moment a prompt appears, and only walk once something is really there.
        landing_deadline = time.time() + (20.0 if fast else seconds)
        detected = False
        while time.time() < landing_deadline:
            if self.pick_echo():
                logger.info('echo collected while waiting for the drop to land')
                return True
            try:
                if self.find_echos():
                    detected = True
                    logger.info('an echo is on the ground, walking to it')
                    break
            except Exception as error:  # noqa: BLE001 - detection must not block pickup
                logger.debug(f'echo detection failed: {error}')
            self.sleep(0.3 if fast else 0.5)
        if not detected:
            # One last read: the prompt can be there without the model seeing the drop.
            if self.pick_echo():
                logger.info('echo collected on the last check')
                return True
            logger.info(f'no echo landed in time, moving on')
            return False
        directions = ['w', 'a', 's', 'd']
        duration = 0.8
        index = 0
        deadline = time.time() + seconds
        empty = 0
        while time.time() < deadline:
            if self.pick_echo():
                logger.info(f'echo collected after {index} sweep steps')
                return True
            if empty >= (8 if detected else 3):
                break
            empty += 1
            self.send_key(directions[index % 4], after_sleep=0)
            self.send_key_down(directions[index % 4])
            self.sleep(duration)
            self.send_key_up(directions[index % 4])
            index += 1
            if index > 2 and index % 2 == 0:
                duration += 0.8
        logger.info(f'no echo found in {seconds:.0f}s, moving on')
        return False

    def fast_pacing(self):
        """True when the run should keep pauses as short as possible (default on).

        The player asked for a shorter wait: this drives the poll intervals and the
        windows used while waiting for a drop, never the decision to pick a drop up.
        """
        try:
            return bool(self.config.get('Faster Pacing (macOS)', True))
        except Exception:  # noqa: BLE001 - no config loaded yet
            return True

    def leave_instance(self, timeout=40.0):
        """Leave the current domain/arena and wait for the open world.

        The confirm dialog shows 「确认离开」 as its *title* and 「确认」 as the button, so
        the button click has to match exactly - a substring match clicks the title and
        nothing happens.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.in_team_and_world():
                return True
            self.send_key('esc', after_sleep=1.5)
            for labels in (['确认'], ['退出副本'], ['返回大世界'], ['离开秘境']):
                found = self.ocr_buttons('leave_instance', labels_override=labels, exact=True)
                if found:
                    logger.info(f'leaving the instance: clicked «{labels[0]}»')
                    self.click_box(found[0], after_sleep=3)
                    break
            else:
                self.sleep(1.5)
            if self.wait_in_team_and_world(time_out=20, raise_if_not_found=False):
                return True
        return self.in_team_and_world()

    HP_READOUT_PATTERN = re.compile(r'(\d{3,6})\s*/\s*(\d{3,6})')

    def read_team_hp_percent(self):
        """Return the active character's HP as a fraction, or None when unreadable.

        Teleporting back to a beacon restores the team, and the player wants the bot to
        actually stand there until it is full before entering again.
        """
        try:
            texts = self.ocr(box=self.box_of_screen(0.33, 0.945, 0.63, 0.995), name='hp_readout')
        except Exception as error:  # noqa: BLE001 - a failed read must not break recovery
            logger.debug(f'HP read failed: {error}')
            return None
        for text in texts or []:
            match = self.HP_READOUT_PATTERN.search(getattr(text, 'name', '') or '')
            if match:
                current, total = int(match.group(1)), int(match.group(2))
                if total > 0:
                    return current / total
        return None

    def wait_until_healed(self, timeout=30.0, target=0.98):
        """Stand at the beacon until the team is full again (macOS recovery step)."""
        if sys.platform != 'darwin':
            return False
        try:
            fast = bool(self.config.get('Faster Pacing (macOS)', True))
        except Exception:  # noqa: BLE001 - no config loaded: keep the fast default
            fast = True
        deadline = time.time() + timeout
        best = None
        while time.time() < deadline:
            percent = self.read_team_hp_percent()
            if percent is not None:
                best = percent if best is None else max(best, percent)
                logger.info(f'healing at the beacon: HP {percent * 100:.0f}%')
                if percent >= target:
                    return True
            self.sleep(0.8 if fast else 1.5)
        logger.info(f'healing wait finished (best read {best and round(best * 100)}%)')
        return False

    def leave_instance_and_reenter(self):
        """Recover from a death by re-entering the challenge: entering heals the team.

        Upstream heals by travelling to a map waypoint, but those are icon templates and
        they do not match this client. Leaving and re-entering uses the same book flow
        that is already verified end to end, and the game restores the team on entry.
        """
        if sys.platform != 'darwin':
            return False
        teleport = getattr(self, 'teleport_to_configured_boss', None)
        if not callable(teleport) or not getattr(self, 'teleport_to_boss_enabled', lambda: False)():
            return False
        if not self.leave_instance():
            logger.error('could not leave the instance after a death')
            return False
        # The player's rule: back to the open world, stand by the beacon until the team
        # is healed up, and only then enter the instance again.
        self.wait_until_healed()
        try:
            teleport()
            logger.info('re-entered the challenge after a death')
            # The game revives whoever it likes; the farming character must be the one
            # in the field, so switch it back in before the loop continues.
            switch = getattr(self, 'switch_to_main_dps', None)
            if callable(switch):
                switch()
            return True
        except Exception as error:  # noqa: BLE001 - fall back to upstream's heal
            logger.error(f're-entering the challenge failed: {error}')
            return False

    def pick_f(self, handle_claim=True):
        if self.find_pick_up_f(target_text=self.pick_up_text())[0]:
            self.send_key('f', after_sleep=1)
            if not handle_claim:
                return True
            if not self.handle_claim_button():
                self.log_debug('found a echo picked')
                return True

    def is_pick_f(self):
        f = self.find_pick_up_f(target_text=self.pick_up_text())[0]
        if not f:
            return False
        dialog_search = f.copy(x_offset=f.width * 3, width_offset=f.width * 1.8, height_offset=f.height * 2,
                               y_offset=-f.height,
                               name='search_dialog')
        dialog_3_dots = self.find_feature('dialog_3_dots', box=dialog_search,
                                          threshold=0.6)
        return bool(dialog_3_dots)

    def walk_to_treasure(self, send_f=True, raise_if_not_found=True):
        self.log_info('start walk_to_treasure')
        if not self.walk_to_box(self.find_treasure_icon, end_condition=self.find_f_with_claim_text):
            if not self.walk_to_box(self.find_treasure_icon, end_condition=self.find_f_with_text):
                raise Exception(f'can not walk to treasure!')
        if send_f:
            self.walk_until_f(time_out=2, backward_time=0, raise_if_not_found=raise_if_not_found)
        self.sleep(1)

    def yolo_find_echo(self, use_color=False, turn=True, update_function=None, time_out=8, threshold=0.5):
        max_echo_count = 0
        if self.pick_echo():
            self.sleep(0.5)
            return True, True
        front_box = self.box_of_screen(0.35, 0.35, 0.65, 0.53, hcenter=True)
        color_threshold = 0.02
        for i in range(4):
            if turn:
                self.center_camera()
            echos = self.find_echos(threshold=threshold)
            max_echo_count = max(max_echo_count, len(echos))
            self.log_debug(f'max_echo_count {max_echo_count}')
            if echos:
                self.log_info(f'yolo found echo {echos}')
                # return self.walk_to_box(self.find_echos, time_out=15, end_condition=self.pick_echo), max_echo_count > 1
                return self.walk_to_yolo_echo(update_function=update_function, time_out=time_out), max_echo_count > 1
            if use_color:
                color_percent = self.calculate_color_percentage(echo_color, front_box)
                self.log_debug(f'pick_echo color_percent:{color_percent}')
                if color_percent > color_threshold:
                    # if self.debug:
                    #     self.screenshot('echo_color_picked')
                    self.log_debug(f'found color_percent {color_percent} > {color_threshold}, walk now')
                    # return self.walk_to_box(self.find_echos, time_out=15, end_condition=self.pick_echo), max_echo_count > 1
                    return self.walk_to_yolo_echo(update_function=update_function), max_echo_count > 1
            if not turn and i == 0:
                return False, max_echo_count > 1
            self.send_key('a', down_time=0.05)
            self.sleep(0.5)

        self.center_camera()
        return False, max_echo_count > 1

    def center_camera(self):
        self.click(0.5, 0.5, down_time=0.2, key='middle')
        self.sleep(1)

    def turn_direction(self, direction):
        if direction != 'w':
            self.send_key(direction, down_time=0.05, after_sleep=0.5)
        self.center_camera()

    def walk_find_echo(self, backward_time=1, time_out=3):
        if self.walk_until_f(time_out=time_out, backward_time=backward_time, target_text=self.absorb_echo_text(),
                             raise_if_not_found=False, check_combat=True):  # find and pick echo
            logger.debug(f'farm echo found echo move forward walk_until_f to find echo')
            return self.pick_f()

    def incr_drop(self, dropped):
        if dropped:
            self.info['Echo Count'] = self.info.get('Echo Count', 0) + 1
            self.info['Echo per Hour'] = round(
                self.info.get('Echo Count', 0) / max(time.time() - self.start_time, 1) * 3600)
            # Also written to the log so a long unattended run can be measured
            # afterwards (scripts/soak_report.py counts these lines).
            logger.info(
                f'echo collected: count={self.info["Echo Count"]} '
                f'per_hour={self.info["Echo per Hour"]}')

    def should_check_monthly_card(self):
        if self.next_monthly_card_start > 0:
            if 0 < time.time() - self.next_monthly_card_start < 120:
                return True
        return False

    def sleep(self, timeout):
        return super().sleep(timeout - self.check_for_monthly_card())

    def wait_in_team_and_world(self, time_out=10, raise_if_not_found=True, esc=False):
        success = self.wait_until(self.in_team_and_world, time_out=time_out, raise_if_not_found=raise_if_not_found,
                                  post_action=lambda: self.back(after_sleep=2) if esc else None)
        if success:
            self.sleep(0.5)
        return success

    def esc_world_confirm(self, send_esc=True):
        if send_esc:
            self.send_key('esc', after_sleep=1)
        self.click_dialog_right_button()
        self.wait_in_team_and_world(time_out=120)

    def click_dialog_right_button(self):
        confirm = self.find_one([
            Labels.confirm_btn_hcenter_vcenter,
            Labels.confirm_btn_highlight_hcenter_vcenter,
        ])
        if not confirm:
            raise CannotFindException(self.tr("can't find dialog right button"))
        self.click(confirm, after_sleep=2)
        return confirm

    def esc_cancel(self, send_esc=True):
        if send_esc:
            self.send_key('esc', after_sleep=1)
        self.click_dialog_left_button()
        self.wait_in_team_and_world(time_out=120)

    def click_dialog_left_button(self) -> Box:
        cancel = self.find_one([
            Labels.cancel_button_hcenter_vcenter,
            Labels.cancel_button_highlight_hcenter_vcenter,
        ])
        if not cancel:
            raise CannotFindException(self.tr("can't find dialog left button"))
        self.click(cancel, after_sleep=2)
        return cancel

    def ensure_main(self, esc=True, time_out=30):
        self.info_set('current task', f'wait main esc={esc}')
        if not self.logged_in:
            time_out = 600
        if not self.wait_until(lambda: self.is_main(esc=esc), time_out=time_out, raise_if_not_found=False):
            raise Exception('Please start in game world and in team!')
        self.sleep(0.5)
        self.info_set('current task', f'in main esc={esc}')

    def is_main(self, esc=True):
        if self.in_team_and_world():
            self.logged_in = True
            if self.in_realm():
                self.esc_world_confirm()
            return True
        if self.wait_login():
            return False
        if self.handle_monthly_card():
            return False
        if esc:
            self.log_debug('main esc')
            self.back(after_sleep=2)
            return False

    def wait_login(self):
        if not self.logged_in:
            if self.in_team_and_world():
                self.logged_in = True
                return True
            self.handle_monthly_card()
            if login_close := self.find_one('login_close', horizontal_variance=0.15, vertical_variance=0.1):
                self.click(login_close, after_sleep=1)
                self.log_info('关闭公告!')
                return False
            texts = self.ocr(log=self.debug)

            login_box = self.box_of_screen(0.3, 0.3, 0.7, 0.7, hcenter=True, vcenter=True)
            if login := self.find_boxes(texts,
                                        boundary=login_box,
                                        match=LOGIN_TEXTS):
                if not self.find_boxes(texts, boundary=login_box, match="+86"):
                    # the game may be auto logging in with saved credentials, wait and
                    # confirm the login button is still there before clicking (#1356)
                    self.sleep(LOGIN_CLICK_SETTLE_TIME)
                    texts = self.ocr(log=self.debug)
                    login = self.find_boxes(texts, boundary=login_box,
                                            match=LOGIN_TEXTS)
                    if login and not self.find_boxes(texts, boundary=login_box,
                                                     match="+86"):
                        self.click(login, after_sleep=1)
                        self.log_info('点击登录按钮!')
                return False
            if agree := self.find_boxes(texts, boundary=login_box, match="同意"):
                self.log_debug(f'found agree {agree}')
                if self.find_boxes(texts, boundary=login_box, match=re.compile("隐私")):
                    self.click(agree, after_sleep=1)
                    self.log_info('点击同意按钮!')
                return False
            if self.find_boxes(texts, match=[re.compile("游戏即将重启"), re.compile('遊戲即將重啟')]):
                self.sleep(0.2)
                self.log_info('游戏更新成功, 游戏即将重启')
                self.click(self.find_boxes(texts, match=["确认", "確認"]), after_sleep=60)
                result = self.start_device()
                self.log_info(f'start_device end {result}')
                self.sleep(30)
                return False

            if start := self.find_boxes(texts, boundary='bottom_right', match=["开始游戏", re.compile("进入游戏")]):
                if not self.find_boxes(texts, boundary='bottom_right', match=LOGIN_TEXTS):
                    self.click(start)
                    self.log_info(f'点击开始游戏! {start}')
                    return False
            if switch_login := self.find_one(Labels.switch_account, vertical_variance=0.1, threshold=0.7):
                if boxes := self.find_boxes(texts, boundary=self.box_of_screen(0.37, 0.63, 0.63, 0.99, hcenter=True,
                                                                               vcenter=True)):
                    self.log_info(f'wait_login {switch_login} {boxes}')
                    self.click_relative(0.503, 0.926, hcenter=True, vcenter=True, after_sleep=3)
                    return False

    def in_team_and_world(self):
        return self.in_team()[
            0]  # and self.find_one(f'gray_book_button', threshold=0.7, canny_lower=50, canny_higher=150)

    def get_angle_between(self, my_angle, angle):
        if my_angle > angle:
            to_turn = angle - my_angle
        else:
            to_turn = -(my_angle - angle)
        if to_turn > 180:
            to_turn -= 360
        elif to_turn < -180:
            to_turn += 360
        return to_turn

    def get_my_angle(self):
        return self.rotate_arrow_and_find()[0]

    def rotate_arrow_and_find(self):
        arrow_template = self.get_feature_by_name('arrow')
        original_mat = arrow_template.mat
        max_conf = 0
        max_angle = 0
        max_target = None
        max_mat = None
        (h, w) = arrow_template.mat.shape[:2]
        # self.log_debug(f'turn_east h:{h} w:{w}')
        center = (w // 2, h // 2)
        target_box = self.get_box_by_name('arrow')
        # if self.debug:
        #     self.screenshot('arrow_original', original_ mat)
        for angle in range(0, 360):
            # Rotate the template image
            rotation_matrix = cv2.getRotationMatrix2D(center, -angle, 1.0)
            template = cv2.warpAffine(original_mat, rotation_matrix, (w, h))
            # mask = np.where(np.all(template == [0, 0, 0], axis=2), 0, 255).astype(np.uint8)

            target = self.find_one(box=target_box,
                                   template=template, threshold=0.01)
            # if self.debug and angle % 90 == 0:
            #     self.screenshot(f'arrow_rotated_{angle}', arrow_template.mat)
            if target and target.confidence > max_conf:
                max_conf = target.confidence
                max_angle = angle
                max_target = target
                # max_mat = template
        # arrow_template.mat = original_mat
        # arrow_template.mask = None
        # if self.debug and max_mat is not None:
        #     self.screenshot('max_mat',frame=max_mat)
        # self.log_debug(f'turn_east max_conf: {max_conf} {max_angle}')
        return max_angle, max_target

    def get_mini_map_turn_angle(self, feature, threshold=0.72, x_offset=0, y_offset=0):
        box = self.get_box_by_name('box_minimap')
        target = self.find_one(feature, box=box, threshold=threshold)
        if not target:
            self.log_info(f'Can not find {feature} on minimap')
            return None
        else:
            self.log_debug(f'found {box} on minimap')
        target.x += target.width * x_offset
        target.y += target.height * y_offset
        direction_angle = calculate_angle_clockwise(box, target)
        my_angle = self.get_my_angle()
        to_turn = self.get_angle_between(my_angle, direction_angle)
        self.log_info(f'angle: {my_angle}, to_turn: {to_turn}')
        return to_turn

    def _stop_movement(self, current_direction):
        """Releases keys and mouse to stop character movement."""
        if current_direction is not None:
            self.mouse_up(key='right')
            self.send_key_up(current_direction)

    def _navigate_based_on_angle(self, angle, current_direction, current_adjust):
        """
        Core navigation logic to adjust movement based on a target angle.
        This contains the shared logic from the original functions.

        Returns a tuple: (new_direction, new_adjust, should_continue)
        - new_direction: The updated movement direction ('w', 'a', 's', 'd').
        - new_adjust: The updated adjustment state.
        - should_continue: A boolean indicating if the calling loop should `continue`.
        """
        # 1. Handle minor adjustments if already moving forward
        if current_direction == 'w':
            if 10 <= angle <= 80:
                minor_adjust = 'd'
            elif -80 <= angle <= -10:
                minor_adjust = 'a'
            else:
                minor_adjust = None

            if minor_adjust:
                self.send_key_down(minor_adjust)
                self.sleep(0.1)
                self.middle_click(down_time=0.1)
                self.send_key_up(minor_adjust)
                self.sleep(0.01)
                # Tell the caller to continue to the next loop iteration
                return current_direction, current_adjust, True

        # 2. Clean up any previous adjustments
        if current_adjust:
            self.send_key_up(current_adjust)
            current_adjust = None

        # 3. Determine the major new direction based on the angle
        if -45 <= angle <= 45:
            new_direction = 'w'
        elif 45 < angle <= 135:
            new_direction = 'd'
        elif -135 < angle <= -45:
            new_direction = 'a'
        else:
            new_direction = 's'

        # 4. Change direction if needed
        if current_direction != new_direction:
            self.log_info(f'changed direction {angle} {current_direction} -> {new_direction}')
            if current_direction:
                self.mouse_up(key='right')
                self.send_key_up(current_direction)
                self.wait_until(self.in_combat, time_out=0.2)
            self.turn_direction(new_direction)
            self.send_key_down('w')
            self.wait_until(self.in_combat, time_out=0.2)
            self.mouse_down(key='right')
            current_direction = 'w'  # After turning, we always move forward
            self.wait_until(self.in_combat, time_out=1)

        return current_direction, current_adjust, False

    def in_team(self):
        c1 = self.find_one('char_1_text',
                           threshold=0.8)
        c2 = self.find_one('char_2_text',
                           threshold=0.8)
        c3 = self.find_one('char_3_text',
                           threshold=0.8)
        arr = [c1, c2, c3]
        # logger.debug(f'in_team check {arr}')
        current = -1
        exist_count = 0
        for i in range(len(arr)):
            if arr[i] is None:
                if current == -1:
                    current = i
            else:
                exist_count += 1
        if exist_count == 2 or exist_count == 1:
            self.logged_in = True
            return True, current, exist_count + 1
        else:
            return False, -1, exist_count + 1

        # Function to check if a component forms a ring

    def find_monthly_card(self):
        return self.find_one('monthly_card', threshold=0.65, horizontal_variance=0.05, vertical_variance=0.05)

    def handle_monthly_card(self):
        monthly_card = self.find_monthly_card()
        # self.screenshot('monthly_card1')
        if monthly_card is not None:
            # self.screenshot('monthly_card1')
            self.log_info('monthly_card found click')
            self.click_relative(0.50, 0.89)
            self.sleep(2)
            # self.screenshot('monthly_card2')
            self.click_relative(0.50, 0.89)
            self.sleep(2)
            self.wait_until(self.in_team_and_world, time_out=10,
                            post_action=lambda: self.click_relative(0.50, 0.89, after_sleep=1))
            # self.screenshot('monthly_card3')
            self.set_check_monthly_card(next_day=True)
        # logger.debug(f'check_monthly_card {monthly_card}')
        return monthly_card is not None

    @property
    def game_lang(self):
        if '鸣潮' in self.hwnd_title or self.is_browser():
            return 'zh_CN'
        elif 'Wuthering' in self.hwnd_title:
            return 'en_US'
        elif '鳴潮' in self.hwnd_title:
            return 'zh_TW'
        return 'unknown_lang'

    def open_esc_menu(self):
        self.send_key_down('alt')
        self.sleep(0.05)
        self.click_relative(0.95, 0.04)
        self.send_key_up('alt')
        self.sleep(0.5)

    # Book tabs by label, so the page can be opened by reading it instead of relying
    # on the hardcoded y that upstream calibrated for a different window layout
    # (measured: 战歌重奏 sits at y 0.578 here while upstream clicks 0.61, which lands
    # between rows and silently opens the wrong page).
    BOOK_TAB_LABELS = {
        'ningsu': '凝素领域',
        'moni': '模拟领域',
        'qiangdi': '讨伐强敌',
        'wuyin': '无音清剿',
        'zhange': '战歌重奏',
        'canxiang': '残象聚落',
        'mengyan': '梦魇夜除',
    }

    def open_boss_book(self, name, after_sleep=2):
        self.log_info(f'open_boss_book {name}')
        # Read the tab label first: the rows of this client's book are not where the
        # upstream constants expect them, and a wrong row means the later button
        # lookups find nothing at all.
        label = self.BOOK_TAB_LABELS.get(name)
        if label:
            found = self.ocr_buttons(name, labels_override=[label])
            if found:
                self.log_info(f'open_boss_book {name}: clicked «{label}» by text')
                self.click_box(found[0], after_sleep=after_sleep)
                return
            self.log_info(f'open_boss_book {name}: «{label}» not found, using the constant')
        x = 0.24
        self.sleep(0.4)
        if name == 'ningsu':
            y = 0.4
        elif name == 'moni':
            y = 0.3
        elif name == 'qiangdi':
            y = 0.49
        elif name == 'wuyin':
            y = 0.73
        elif name == 'zhange':
            y = 0.61
        elif name == 'canxiang':
            y = 0.83
        elif name == 'mengyan':
            self.click_relative(0.356, 0.882, after_sleep=after_sleep)
            y = 0.86
        else:
            raise Exception(f'unknown_lang {name}')
        self.click_relative(x, y, after_sleep=after_sleep, name=name)

    def openF2Book(self, feature="gray_book_all_monsters"):
        if hasattr(self, 'reset_to_false'):
            self.reset_to_false('opening book')
        self.ensure_main()
        book_key = self.key_config.get('Guidebook Key', self.key_config.get('索拉指南', 'f2'))
        self.log_info(f'click {book_key} to open the book')
        if self.in_team_and_world():
            self.send_key(book_key, after_sleep=4)
            self.log_info(f'send {book_key} key to open')
        if self.in_team_and_world():
            self.log_info('send f2 key mouse key to open the book')
            self.send_key_down('alt')
            self.sleep(0.05)
            self.click_relative(0.77, 0.05)
            self.sleep(0.02)
            self.send_key_up('alt')
            self.sleep(4)
        gray_book_boss = self.wait_book(feature)
        if not gray_book_boss:
            self.log_error("can't find gray_book_boss, make sure f2 is the hotkey for book", notify=True)
            raise Exception("can't find gray_book_boss, make sure f2 is the hotkey for book")
        self.sleep(2)
        self.click_box(gray_book_boss, after_sleep=1.5)
        return gray_book_boss

    def click_traval_button(self):
        for feature_name in ['fast_travel_custom', 'gray_teleport', 'remove_custom']:
            if self.find_one(feature_name, threshold=0.7):
                self.sleep(0.5)
                feature = self.find_one(feature_name, threshold=0.7)
                if not feature:
                    continue
                self.click(feature, after_sleep=1)
                if feature.name == 'fast_travel_custom':
                    if confirm := self.wait_feature(
                            ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
                            raise_if_not_found=False,
                            threshold=0.6,
                            time_out=2):
                        self.click(0.49, 0.55, after_sleep=0.5)  # 点击不再提醒
                        self.click(confirm, after_sleep=0.5)
                        self.click_confirm()
                if feature.name != 'remove_custom':
                    self.wait_click_skip_dialog_confirm()
                return True

    def click_confirm(self, timeout=1):
        self.wait_click_feature(
            ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
            relative_x=-1, raise_if_not_found=False,
            threshold=0.6,
            time_out=1)

    def click_skip_dialog_confirm(self):
        skip_dialog_confirm = self.find_one(
            ['confirm_btn_hcenter_vcenter', 'confirm_btn_highlight_hcenter_vcenter'],
            horizontal_variance=0.1,
            vertical_variance=0.1,
        )
        if not skip_dialog_confirm:
            return False

        skip_dialog_check = self.find_one(
            'skip_dialog_check',
            horizontal_variance=0.1,
            vertical_variance=0.1,
        )
        if not skip_dialog_check:
            check_feature = self.get_feature_by_name('skip_dialog_check')
            wide_check_template = cv2.resize(
                check_feature.mat,
                (0, 0),
                fx=WIDE_MODE_UI_SCALE,
                fy=WIDE_MODE_UI_SCALE,
                interpolation=cv2.INTER_AREA,
            )
            skip_dialog_check = self.find_one(
                'skip_dialog_check',
                box=self.box_of_screen(0.35, 0.45, 0.55, 0.65),
                template=wide_check_template,
            )
        if not skip_dialog_check:
            return False

        logger.info('confirm dialog exists, click confirm')
        self.sleep(0.5)
        self.click(skip_dialog_check)
        self.sleep(0.5)
        self.click(skip_dialog_confirm)
        self.sleep(0.2)
        return True

    def wait_click_skip_dialog_confirm(self, time_out=3):
        return self.wait_until(
            self.click_skip_dialog_confirm,
            time_out=time_out,
            raise_if_not_found=False,
        )

    def click_team_challenge(self):
        try:
            self.wait_click_feature('team_start_challenge', raise_if_not_found=True,
                                    click_after_delay=0.5, after_sleep=1)
        except Exception as error:  # noqa: BLE001 - the button template misses on macOS
            logger.info(f'team_start_challenge template missed ({error}), clicking by label')
            # 开启挑战 starts the fight, but the same screen can also show the
            # 「当前队伍等级偏低」 warning whose 单人挑战 button only dismisses it - so
            # click, then check that the dialog is actually gone before giving up.
            for attempt in range(3):
                for label in ('开启挑战', '单人挑战', '开始挑战'):
                    found = self.ocr_buttons('team_start_challenge', labels_override=[label])
                    if not found:
                        continue
                    self.click_box(found[0], after_sleep=2.5)
                    if not self.ocr_buttons('team_start_challenge', labels_override=['开启挑战', '快速编队'],
                                            raise_if_not_found=False):
                        return
                self.sleep(1.5)
            if not self.ocr_buttons('team_start_challenge', raise_if_not_found=True):
                raise
        self.wait_click_skip_dialog_confirm()

    def wait_click_travel(self):
        self.wait_until(self.click_traval_button, raise_if_not_found=True, time_out=10)

    def wait_book(self, feature="gray_book_all_monsters", time_out=3):
        gray_book_boss = self.wait_until(
            lambda: self.find_one(feature, box='box_gray_book',
                                  threshold=0.3),
            time_out=time_out, settle_time=1)
        logger.info(f'found gray_book_boss {gray_book_boss}')
        # if self.debug:
        #     self.screenshot(feature)
        return gray_book_boss

    def check_main(self):
        if not self.in_team()[0]:
            self.click_relative(0, 0)
            self.send_key('esc')
            self.sleep(1)
            if not self.in_team()[0]:
                raise Exception('must be in game world and in teams')
        return True

    def _find_book_scroll_top(self):
        box = self.box_of_screen(0.969, 0.191, 0.978, 0.271, name="bar")
        self.draw_boxes(boxes=box, color="blue")
        min_width = self.width_of_screen(5 / 2560)
        min_height = self.height_of_screen(10 / 1440)
        boxes = find_color_rectangles(self.frame, book_bar_color, min_width, min_height, threshold=0.8, box=box)
        if not boxes:
            return 424 / 2160
        bar = boxes[0]
        self.draw_boxes(boxes=bar, color="red")
        return bar.y / self.height

    def click_on_book_target(self, serial_number: int, total_number: int, structure: list[int] = None):
        def get_cross_count(structure, sn):
            current_sum = 0
            cross_count = 0
            for s in structure:
                current_sum += s
                if sn > current_sum:
                    cross_count += 1
                else:
                    break
            return cross_count

        self.sleep(0.5)
        bar_bottom = 0.8806
        bar_x = 0.9730
        header_h = 0.028  # calibrated header height (~40px @1440), replaces separator=0.01
        cross_count = 0
        container_max_rows = 4
        target_index = -1

        bar_top = self._find_book_scroll_top()

        if serial_number <= container_max_rows:
            target_index = serial_number - 1
        else:
            calib_cross = get_cross_count(structure, serial_number) if structure else 0
            calib_container_h = (bar_bottom - bar_top - (len(structure) - 1) * header_h) if structure else (
                        bar_bottom - bar_top)
            calib_item_h = calib_container_h / total_number if total_number else 0
            calib_y = min(bar_top + calib_item_h * serial_number + calib_cross * header_h, bar_bottom)
            to_click_y = calib_y
            item_h = calib_item_h
            self.click(bar_x, to_click_y, after_sleep=1)
        boss_box = self.box_of_screen(0.9113, 0.229, 0.9613, 0.861)
        btns = self.find_feature('boss_proceed', box=boss_box, threshold=0.8)
        if not btns:
            btns = self.ocr_buttons('boss_proceed', box=boss_box)
        # adaptive retry: closed-loop correction for residual underscroll (found 3/4 with low max_y)
        if not target_index > -1 and btns and len(btns) in (3, 4) and structure and serial_number > container_max_rows:
            max_y = max(b.y / self.height for b in btns)
            if max_y < 0.73:
                retry_y = min(to_click_y + item_h * 0.55, bar_bottom) if 'item_h' in locals() and item_h else min(
                    to_click_y + 0.018, bar_bottom)
                self.click(bar_x, retry_y, after_sleep=1)
                btns = self.find_feature('boss_proceed', box=boss_box, threshold=0.8) \
                    or self.ocr_buttons('boss_proceed', box=boss_box)
        if not btns:
            raise Exception("can't find boss_proceed")
        if target_index > -1:
            if target_index < len(btns):
                target = btns[target_index]
            else:
                # Fallback: not enough visible rows, scroll with calibrated header
                calib_cross2 = get_cross_count(structure, serial_number) if structure else 0
                calib_h2 = (bar_bottom - bar_top - (len(structure) - 1) * header_h) if structure else (
                            bar_bottom - bar_top)
                calib_y2 = min(bar_top + (calib_h2 / total_number) * serial_number + calib_cross2 * header_h,
                               bar_bottom) if total_number else bar_bottom
                self.click(bar_x, calib_y2, after_sleep=1)
                btns = self.find_feature('boss_proceed', box=boss_box, threshold=0.8) \
                    or self.ocr_buttons('boss_proceed', box=boss_box)
                if not btns:
                    raise Exception("can't find boss_proceed after scroll")
                target = max(btns, key=lambda box: box.y)
        else:
            target = max(btns, key=lambda box: box.y)
        self.draw_boxes(boxes=target, color="red")
        self.click(target, after_sleep=1)
        try:
            feature = self.wait_feature(
                ['fast_travel_custom', 'gray_teleport', 'remove_custom', 'team_close'],
                time_out=6, settle_time=0.5, raise_if_not_found=True)
            return feature.name == 'team_close'
        except Exception as error:  # noqa: BLE001 - fall back to reading the dialog
            logger.info(f'team dialog templates missed ({error}), reading it with OCR')
            for name in ('fast_travel_custom', 'gray_teleport', 'remove_custom', 'team_close'):
                found = self.ocr_buttons(name, raise_if_not_found=True)
                if found:
                    if name == 'team_close':
                        return True
                    self.click_box(found[0], after_sleep=1.5)
                    return False
            raise

    def change_time_to_night(self):
        logger.info('change time to night')
        self.send_key("esc")
        self.sleep(1)
        self.click_relative(0.71, 0.96)
        self.sleep(2)
        self.click_relative(0.19, 0.14)
        self.sleep(1)

        # 调整时间到晚上
        for _ in range(3):
            self.click_relative(0.82, 0.53)
            self.sleep(1)

        self.click_relative(0.52, 0.90)
        self.sleep(6)
        self.send_key("esc")
        self.sleep(1)
        self.send_key("esc")
        self.sleep(1)

    def jump(self, after_sleep=0.01):
        self.send_key(self.key_config.get('Jump Key'), after_sleep=after_sleep)


book_bar_color = {
    "r": (190, 255),
    "g": (190, 255),
    "b": (190, 255),
}

echo_color = {
    'r': (200, 255),  # Red range
    'g': (150, 220),  # Green range
    'b': (130, 170)  # Blue range
}


def calculate_angle_clockwise(box1, box2):
    """
    Calculates angle (radians) from horizontal right to line (x1,y1)->(x2,y2).
    Positive clockwise, negative counter-clockwise.
    """
    x1, y1 = box1.center()
    x2, y2 = box2.center()
    dx = x2 - x1
    dy = y2 - y1
    # math.atan2(dy, dx) gives angle from positive x-axis, positive CCW.
    # Negate for positive CW convention.

    degree = math.degrees(math.atan2(dy, dx))
    if degree < 0:
        degree += 360
    return degree


lower_white = np.array([244, 244, 244], dtype=np.uint8)
lower_white_none_inclusive = np.array([240, 240, 240], dtype=np.uint8)
upper_white = np.array([255, 255, 255], dtype=np.uint8)
black = np.array([0, 0, 0], dtype=np.uint8)


def isolate_white_text_to_black(cv_image):
    """
    Converts pixels in the near-white range (244-255) to black,
    and all others to white.
    Args:
        cv_image: Input image (NumPy array, BGR).
    Returns:
        Black and white image (NumPy array), where matches are black.
    """
    match_mask = cv2.inRange(cv_image, black, lower_white_none_inclusive)
    output_image = cv2.cvtColor(match_mask, cv2.COLOR_GRAY2BGR)

    return output_image


def convert_bw(cv_image):
    match_mask = cv2.inRange(cv_image, lower_white, upper_white)
    output_image = cv2.cvtColor(match_mask, cv2.COLOR_GRAY2BGR)
    return output_image


lower_icon_white = np.array([210, 210, 210], dtype=np.uint8)
upper_icon_white = np.array([255, 255, 255], dtype=np.uint8)


def convert_dialog_icon(cv_image):
    match_mask = cv2.inRange(cv_image, lower_icon_white, upper_icon_white)
    output_image = cv2.cvtColor(match_mask, cv2.COLOR_GRAY2BGR)
    return output_image


def binarize_for_matching(image, threshold=244):
    """
    Converts a colored image to a binary image based on a brightness threshold.

    The rule is: pixels with a value of 240-255 become pure white (255),
    and all other pixels become pure black (0).

    Args:
        image (np.array): The input BGR image from OpenCV.

    Returns:
        np.array: The resulting binary image (single channel, 8-bit).
    """
    # Convert the image to grayscale for a single brightness value per pixel.
    # This is more robust than checking individual R, G, B channels.

    gray_image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    # Apply the binary threshold.
    # Pixels > 239 will be set to 255 (white).
    # Pixels <= 239 will be set to 0 (black).
    # cv2.THRESH_BINARY is the type of thresholding we want.
    _, binary_image = cv2.threshold(gray_image, threshold, 255, cv2.THRESH_BINARY)
    return binary_image
