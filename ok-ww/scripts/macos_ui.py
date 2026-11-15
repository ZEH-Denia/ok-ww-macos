"""Shared OCR driven UI driver for the macOS helper scripts.

Several of ok-ww's menu templates are older than the installed client, so menu
navigation here reads the screen with the same OCR engine the tasks use (measured
1.00 confidence on the Chinese UI) and clicks by text. The canvas -> frame -> window
point -> global point conversion stays the one the tasks use, so every click goes
through the same code path that the real tasks exercise.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
for _candidate in (REPO_ROOT / 'ok-script', APP_DIR):
    if str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))
os.chdir(APP_DIR)

# (label, key to press first, text to click, seconds to wait afterwards)
# Steps are (label, key to press, text to click, seconds to wait, optional).
TACET_FIELD_STEPS = (
    ('打开图鉴', 'f2', None, 2.5, False),
    ('进入无音清剿页', None, '无音清剿', 2.5, False),
    ('选择副本', None, '直接挑战', 3.0, False),
    ('开始挑战', None, '开启挑战', 14.0, False),
)
BOSS_CHALLENGE_STEPS = (
    ('打开图鉴', 'f2', None, 2.5, False),
    ('进入讨伐强敌页', None, '讨伐强敌', 2.5, False),
    ('选择首领', None, '直接挑战', 3.5, False),
    # Echo farming only needs the lowest tier that drops an echo (level 80) and the
    # detail page keeps the last choice, so it is selected when the list is shown.
    # Not every entry has the list, so this step must not abort the entry.
    ('选择 80 级', None, '推荐等级80', 1.5, True),
    ('开始挑战', None, '开启挑战', 15.0, False),
)
TACET_FIELD_HINT = '清理无音区'
BOSS_ARENA_HINTS = ('击败敌人', '讨伐', 'Lv.')
# A modal 「提示」 dialog blocks every click behind it (measured: it made the F2 book
# navigation fail with "找不到「讨伐强敌」" while the dialog asked 确认离开).
DIALOG_TITLES = ('提示', '确认', '确定')
LEAVE_TEXTS = ('确认离开', '退出副本', '退出秘境', '返回大世界')
# A wipe shows its own screen; the loop must clear it and move on, the way ok-ww's
# revive flow does, instead of aborting the farm.
DEATH_TEXTS = ('复活', '原地复活', '返回主城', '返回村庄', '放弃挑战', '挑战失败', '重新挑战')


def ocr_items(lib, frame):
    result = lib.ocr(frame)
    items = (result[0] if result and isinstance(result[0], list) and result[0]
             and isinstance(result[0][0], (list, tuple)) else result)
    parsed = []
    for item in items or []:
        try:
            box, (text, score) = item[0], item[1]
        except (IndexError, TypeError, ValueError):
            continue
        parsed.append((str(text), float(score),
                       (sum(point[0] for point in box) / 4, sum(point[1] for point in box) / 4)))
    return parsed


class Driver:
    """Capture one frame at a time and act on it by reading text."""

    def __init__(self, manager, helper, ocr_lib):
        self.manager = manager
        self.capture = manager.capture_method
        self.window = manager.hwnd_window
        self.helper = helper
        self.library = ocr_lib

    @classmethod
    def open(cls):
        from ok.device.DeviceManager import DeviceManager
        from ok.platform.macos.helper import MacOSHelper
        from ok.util.handler import ExitEvent
        from onnxocr.onnx_paddleocr import ONNXPaddleOcr

        import config as okww_config

        exit_event = ExitEvent()
        manager = DeviceManager(okww_config.config, exit_event=exit_event)
        manager.do_refresh(True)
        manager.do_start(notify=False)
        driver = cls(manager, MacOSHelper(), ONNXPaddleOcr(use_npu=False, use_openvino=False))
        driver.exit_event = exit_event
        return driver

    def close(self):
        self.manager.close()
        self.window.stop()
        self.exit_event.set()

    def frame(self):
        frame = None
        for _ in range(6):
            frame = self.capture.do_get_frame()
        return frame

    def texts(self, frame=None):
        return ocr_items(self.library, frame if frame is not None else self.frame())

    def find(self, needle, frame=None, min_score=0.5, exact=False):
        """Find a text. ``exact`` matters for dialog buttons: the label 「确认」 also
        appears inside the dialog *title* 「确认离开」, and clicking the title does
        nothing while the loop then retries forever."""
        matches = [item for item in self.texts(frame)
                   if (item[0].strip() == needle if exact else needle in item[0])
                   and item[1] >= min_score]
        if not matches:
            return None
        matches.sort(key=lambda item: -item[1])
        return matches[0]

    BOOK_MARKERS = ('素材获取', '培养目标', '所需材料', '讨伐强敌', '战歌重奏')

    def ensure_book_open(self, attempts=3) -> bool:
        """Make sure the guidebook is open, whatever state it was left in.

        F2 is a toggle: pressing it while the book is already open closes it, which
        is why navigation used to succeed once and then fail every later round (the
        previous attempt had left the book open).
        """
        for _ in range(max(1, attempts)):
            texts = [text for text, score, _ in self.texts() if score >= 0.5]
            if any(marker in text for marker in self.BOOK_MARKERS for text in texts):
                return True
            self.press('f2', wait=2.5)
            self.clear_blocking_dialog(prefer_leave=True)
        return False

    def press(self, key, wait=1.0):
        self.window.bring_to_front()
        time.sleep(0.3)
        self.helper.run('key', 'press', key, 25, timeout=5)
        time.sleep(wait)

    def click(self, needle, wait=1.5, frame=None, attempts=3, exact=False):
        """Find and click a text, retrying because menus need a moment to render."""
        match = None
        for attempt in range(max(1, attempts)):
            match = self.find(needle, frame=frame if attempt == 0 else None, exact=exact)
            if match is not None:
                break
            time.sleep(1.2)
        if match is None:
            return False
        text, score, (canvas_x, canvas_y) = match
        global_x, global_y = self.capture.get_abs_cords(canvas_x, canvas_y)
        self.window.bring_to_front()
        time.sleep(0.3)
        self.helper.run('mouse', 'click', global_x, global_y, 'left', 30, timeout=5)
        print(f'    点击「{text}」({score:.2f}) 画布({canvas_x:.0f},{canvas_y:.0f}) → 全局({global_x:.0f},{global_y:.0f})')
        time.sleep(wait)
        return True

    def try_step(self, text, wait=1.5) -> bool:
        """Optional step: click if the text is there, otherwise carry on."""
        if self.click(text, wait=wait):
            print(f'    已选择「{text}」')
            return True
        print(f'    （没有「{text}」，跳过）')
        return False

    def run_steps(self, steps, success_check, label: str, leave_first=True) -> bool:
        if success_check():
            print(f'  {label}：已经在目标场景里，跳过')
            return True
        if leave_first:
            # The guidebook does not open behind an overlay, so start from the world.
            self.ensure_world()
        last_key = None
        for index, step in enumerate(steps):
            step_label, key, text, wait = step[:4]
            optional = bool(step[4]) if len(step) > 4 else False
            print(f'  {step_label}…')
            if key:
                # Inside a cleared instance the menu key opens a 「确认离开」 dialog
                # instead of the book, so clear dialogs on both sides of the press.
                self.clear_blocking_dialog(prefer_leave=True)
                if key == 'f2':
                    self.ensure_book_open()
                else:
                    self.press(key, wait=wait)
                self.clear_blocking_dialog(prefer_leave=True)
                last_key = key
            if text and optional:
                self.try_step(text, wait=wait)
                continue
            if text and not self.click(text, wait=wait):
                # Menus need a moment, and the key that opens them can be swallowed
                # while the previous screen animates - re-press the *opening* key
                # (the later steps have no key of their own) and look again.
                if last_key:
                    for _ in range(2):
                        self.press(last_key, wait=wait)
                        if self.click(text, wait=wait):
                            break
                    else:
                        print(f'    找不到「{text}」')
                        return False
                else:
                    print(f'    找不到「{text}」')
                    return False
            if index == 0 and key:
                time.sleep(0.5)
        return success_check()

    def blocking_dialog(self):
        """Return True when a modal confirmation dialog is covering the screen."""
        texts = self.texts()
        strong = [text for text, score, _ in texts if score >= 0.6]
        if any('提示' == text.strip() for text in strong) and any(
                text.strip() in ('确认', '取消', '确定') for text in strong):
            return True
        return any('确认离开' in text for text in strong)

    def handle_death_screen(self) -> bool:
        """Leave a wipe / revive screen so the next round can start."""
        handled = False
        for _ in range(3):
            texts = [text for text, score, _ in self.texts() if score >= 0.5]
            hit = next((word for word in DEATH_TEXTS for text in texts if word in text), None)
            if hit is None:
                return handled
            print(f'    检测到死亡/结算界面「{hit}」，点它继续')
            for candidate in ('返回主城', '返回村庄', '复活', '原地复活', '放弃挑战'):
                if any(candidate in text for text in texts) and self.click(candidate, wait=3.0):
                    handled = True
                    break
            else:
                self.press('esc', wait=2.0)
                handled = True
        return handled

    def clear_blocking_dialog(self, prefer_leave=False) -> bool:
        """Dismiss a modal dialog so the intended screen becomes reachable."""
        cleared = False
        for _ in range(3):
            if not self.blocking_dialog():
                return cleared
            print(f'    检测到模态弹窗，{"确认离开" if prefer_leave else "尝试关闭"}…')
            if prefer_leave and self.click('确认', wait=3.0, exact=True):
                cleared = True
                continue
            if self.click('取消', wait=2.0, exact=True):
                cleared = True
                continue
            self.press('esc', wait=2.0)
            cleared = True
        return cleared

    def ensure_world(self, attempts=4) -> bool:
        """Close whatever overlay is on screen until the open world is visible.

        A failed run can leave an overlay behind (a team dialog, a cleared instance,
        the book), and the next run then fails at its first step because the menu key
        goes to that overlay instead of the game - which is why navigation looked
        flaky. This clears any of them, whatever it is.
        """
        for _ in range(max(1, attempts)):
            if self.in_world():
                return True
            if self.in_instance():
                self.leave_current_instance()
            self.clear_blocking_dialog(prefer_leave=True)
            self.press('esc', wait=1.5)
            self.clear_blocking_dialog(prefer_leave=True)
            if self.wait_for_world(timeout=12.0):
                return True
        return self.in_world()

    def in_world(self, texts=None):
        """True when the open-world HUD is up (health / level readouts are present).

        Loading screens have no HUD text, which is what makes this a usable signal to
        wait on before sending menu keys: a key pressed during loading is swallowed.
        """
        import re as _re

        texts = texts if texts is not None else [text for text, score, _ in self.texts() if score >= 0.5]
        return any(_re.search(r'\d+/\d+', text) or 'Lv.' in text for text in texts)

    def wait_for_world(self, timeout=45.0) -> bool:
        """Wait for the open world: two consecutive in-world frames, no instance UI.

        One frame is not enough - loading screens paint text that can look like a HUD
        readout, and acting on that early makes every later key press disappear.
        """
        deadline = time.time() + timeout
        confirmations = 0
        while time.time() < deadline:
            if self.blocking_dialog():
                self.clear_blocking_dialog(prefer_leave=True)
                confirmations = 0
                continue
            texts = [text for text, score, _ in self.texts() if score >= 0.5]
            if any(keyword in text for keyword in ('击败敌人', '领取奖励', '挑战失败', '清理无音区')
                   for text in texts):
                confirmations = 0
                time.sleep(1.5)
                continue
            confirmations = confirmations + 1 if self.in_world(texts) else 0
            if confirmations >= 2:
                return True
            time.sleep(1.5)
        return False

    def walk(self, direction: str, seconds: float) -> None:
        self.helper.run('key', 'down', direction, 25, timeout=5)
        time.sleep(max(0.1, seconds))
        self.helper.run('key', 'up', direction, 25, timeout=5)

    def absorb_echoes(self, seconds: float = 60.0) -> int:
        """Walk a small square pattern and press F on every drop prompt.

        This is upstream's ``run_in_circle_to_find_echo``: walk w/a/s/d with growing
        steps, stop as soon as the prompt appears and press F. The prompt is read by
        OCR (the F badge template does not match the App Store client), and 领取奖励
        counts too because a boss challenge hands the echo over through that claim.
        """
        prompts = ('吸收', 'Absorb', '领取奖励', '拾取')
        directions = ['w', 'a', 's', 'd']
        duration = 0.8
        index = 0
        pressed = 0
        empty_sweeps = 0
        deadline = time.time() + seconds
        while time.time() < deadline:
            hit = next((prompt for prompt in prompts if self.find(prompt, min_score=0.55)), None)
            if hit:
                print(f'    发现「{hit}」提示，按 F 吸取')
                self.press('f', wait=1.2)
                self.press('f', wait=1.2)
                pressed += 1
                empty_sweeps = 0
                if pressed >= 6:
                    break
                continue
            empty_sweeps += 1
            if pressed and empty_sweeps >= 6:
                break
            direction = directions[index % 4]
            index += 1
            self.walk(direction, duration)
            if index > 2 and index % 2 == 0:
                duration += 0.8
        return pressed

    def claim_reward_if_any(self) -> bool:
        """Claim a cleared boss/domain reward (the C4 echo is in it)."""
        texts = [text for text, score, _ in self.texts() if score >= 0.5]
        if not any('领取奖励' in text or '结算' in text for text in texts):
            return False
        self.press('f', wait=1.5)
        for _ in range(3):
            if self.click('领取奖励', wait=2.0):
                return True
            self.press('f', wait=1.5)
        return False

    def in_tacet_field(self):
        return self.find(TACET_FIELD_HINT) is not None

    def in_instance(self):
        """True inside a domain / boss arena, cleared or not.

        The guidebook cannot be opened inside an instance ("F2 does nothing"), so the
        instance has to be left before any book navigation - and a cleared arena shows
        领取奖励 instead of 击败敌人, which is why this looks at both.
        """
        texts = [text for text, score, _ in self.texts() if score >= 0.5]
        return any(keyword in text for keyword in
                   ('击败敌人', '领取奖励', '挑战失败', '清理无音区') for text in texts)

    def in_boss_arena(self):
        """True once the boss arena is showing (it carries a 「击败敌人」 objective)."""
        texts = [text for text, score, _ in self.texts() if score >= 0.5]
        if any('素材获取' in text or '培养目标' in text for text in texts):
            return False
        return any('击败敌人' in text for text in texts)

    def enter_tacet_field(self):
        return self.run_steps(TACET_FIELD_STEPS, self.in_tacet_field, '无音区')

    def enter_boss_challenge(self):
        return self.run_steps(BOSS_CHALLENGE_STEPS, self.in_boss_arena, '世界 boss')

    def leave_current_instance(self):
        """Leave a boss arena / tacet field, however it has to be done.

        A cleared arena may offer no visible leave button at all, in which case the
        instance menu (esc) is where 退出副本 lives - and that in turn asks for
        confirmation.
        """
        if not self.in_instance():
            return True
        for _ in range(3):
            for text in ('退出副本', '返回大世界', '退出秘境', '离开秘境'):
                if self.click(text, wait=2.5):
                    self.clear_blocking_dialog(prefer_leave=True)
            if self.blocking_dialog():
                self.clear_blocking_dialog(prefer_leave=True)
            if self.wait_for_world(timeout=8.0):
                return True
            self.press('esc', wait=2.0)
            self.clear_blocking_dialog(prefer_leave=True)
        return self.wait_for_world(timeout=40.0)

    def list_texts(self):
        for text, score, (cx, cy) in self.texts():
            print(f'  {score:4.2f}  ({cx:5.0f},{cy:5.0f})  {text}')
