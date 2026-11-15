#!/usr/bin/env python3
"""4C echo farming loop for macOS: boss challenge in, kill, absorb, repeat.

Cost-4 echoes come from world bosses, and the F2 book's boss challenge is the fastest
way to reach one: it teleports the character into the boss arena without spending
waveplates (only the material claim costs them). The upstream task drives that flow
with templates that are older than the installed client, so this script drives the
*entry* with OCR and leaves the fighting and pickup to ok-ww's own trigger tasks
(auto combat + auto pick), which is where the port's fixes live:

  for each round:
      OCR: F2 -> 讨伐强敌 -> 直接挑战 -> 开启挑战     (enter a boss arena)
      trigger tasks: fight until the arena goes quiet, absorb whatever drops
      OCR: 退出副本 / 返回 / leave the arena, then the next boss in the list

    ../.venv/bin/python scripts/macos_farm_4c.py --rounds 5 --fight-seconds 180
    ../.venv/bin/python scripts/macos_farm_4c.py --rounds 1 --fight-seconds 120 --dry-run
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
for _candidate in (REPO_ROOT / 'ok-script', APP_DIR, APP_DIR / 'scripts'):
    if str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))
os.chdir(APP_DIR)

import config as okww_config  # noqa: E402

EXIT_TEXTS = ('退出副本', '退出秘境', '离开', '返回大世界', '返回')
FIGHT_KEYS = ('q', 'e', 'r', 't', 'f')          # skills the AI rotates through


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rounds', type=int, default=5, help='how many bosses to farm')
    parser.add_argument('--fight-seconds', type=float, default=180.0, help='max fight time per boss')
    parser.add_argument('--log', type=Path, default=APP_DIR / 'logs' / 'ok-script.log')
    parser.add_argument('--absorb-seconds', type=float, default=60.0,
                        help='how long to sweep the arena for drops before leaving')
    parser.add_argument('--dry-run', action='store_true', help='only enter the first arena, do not fight')
    return parser.parse_args()


def count_echoes(log_path: Path, since: float) -> list[str]:
    if not log_path.is_file():
        return []
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(since))
    return [line for line in log_path.read_text(encoding='utf-8', errors='ignore').splitlines()
            if line[:19] >= stamp and 'echo collected' in line]


def enter_arena() -> bool:
    from macos_ui import Driver

    driver = Driver.open()
    try:
        if driver.in_boss_arena():
            print('   已经在 boss 场地里')
            return True
        return driver.enter_boss_challenge()
    finally:
        driver.close()


def leave_arena() -> bool:
    from macos_ui import Driver

    driver = Driver.open()
    try:
        return driver.leave_current_instance()
    finally:
        driver.close()


def absorb_drops(seconds: float) -> int:
    """Walk the drop area and press F: done before leaving, never after."""
    from macos_ui import Driver

    driver = Driver.open()
    try:
        return driver.absorb_echoes(seconds=seconds)
    finally:
        driver.close()


def settle_round() -> None:
    """Claim a cleared reward and clear a wipe screen, then report what happened."""
    from macos_ui import Driver

    driver = Driver.open()
    try:
        if driver.claim_reward_if_any():
            print('    已领取奖励')
        if driver.handle_death_screen():
            print('    已处理死亡/结算界面')
    finally:
        driver.close()


def wait_for_game_foreground(timeout: float = 20.0) -> bool:
    """Block until the game window owns the foreground.

    Input is foreground-only on macOS, so a task started while another window has
    focus does nothing at all - the executor pauses and the character just stands
    there. Waiting here turns that silent no-op into a visible, reported wait.
    """
    import threading
    import time as _time

    import config as okww_config
    from ok.platform.macos.helper import MacOSHelper
    from ok.platform.macos.window import MacWindow

    config = okww_config.config.get('macos') or {}
    window = MacWindow(threading.Event(), bundle_id=config.get('bundle_id'),
                       owner_name=config.get('owner_name'), poll_interval=0.5)
    helper = MacOSHelper()
    deadline = _time.time() + timeout
    try:
        while _time.time() < deadline:
            if window.is_foreground():
                return True
            print('  等待游戏窗口回到前台（macOS 只能向前台窗口发按键）…')
            window.bring_to_front()
            _time.sleep(2.0)
        return window.is_foreground()
    finally:
        window.stop()


def fight(seconds: float, started_at: float, log_path: Path) -> None:
    """Run the real farm task in the arena, restarting it if it stops early.

    The trigger tasks alone are not enough: standing in an arena without a task means
    the character just gets hit (measured: two DPS characters died while the bot stood
    still). FarmEchoTask is upstream's flow for "stay at the boss" - it fights, picks
    up, claims the reward and revives after a wipe - so it is the one that runs here,
    with auto pick left enabled for the drop.
    """
    from ok import og, run_task

    if not wait_for_game_foreground():
        print('   ⚠️ 游戏一直不在前台，任务不会动作（先切到游戏窗口再跑）')

    attempts = 0
    deadline = time.time() + seconds
    while time.time() < deadline and attempts < 3:
        attempts += 1
        stopped = threading.Event()

        def run():
            try:
                run_task(dict(okww_config.config), task='FarmEchoTask')
            except BaseException as error:  # noqa: BLE001
                print(f'   任务结束: {type(error).__name__}: {error}')
            finally:
                stopped.set()

        thread = threading.Thread(target=run, name=f'4c-fight-{attempts}', daemon=True)
        thread.start()

        started_round = time.time()
        acted = False
        last_report = 0.0
        while time.time() < deadline:
            time.sleep(2)
            if time.time() - last_report >= 20:
                last_report = time.time()
                echoes = count_echoes(log_path, started_at)
                lines = recent_lines(log_path, started_round)
                acted = acted or any('combat' in line.lower() or 'info_set Chars' in line
                                     or 'pick' in line.lower() for line in lines)
                print(f'   战斗中… {time.time() - started_round:4.0f}s  声骸 {len(echoes)} 个'
                      f'  {"已在行动" if acted else "⚠️ 还没看到动作"}')
            if stopped.is_set():
                print(f'   任务提前停止（第 {attempts} 次尝试），准备重开')
                time.sleep(3)
                break
        if not stopped.is_set():
            break

    executor = getattr(og, 'executor', None)
    if executor is not None:
        executor.stop()


def recent_lines(log_path: Path, since: float) -> list[str]:
    if not log_path.is_file():
        return []
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(since))
    return [line for line in log_path.read_text(encoding='utf-8', errors='ignore').splitlines()
            if line[:19] >= stamp]


def main() -> int:
    args = parse_args()
    session_started = time.time()
    print(f'4C 声骸循环：{args.rounds} 轮，每轮最多打 {args.fight_seconds:.0f} 秒')

    for round_index in range(1, args.rounds + 1):
        print(f'\n=== 第 {round_index}/{args.rounds} 轮 ===')
        print('  ① OCR 进入 boss 挑战…')
        if not enter_arena():
            print('  进入失败（检查：游戏是否在前台、图鉴是否可打开）')
            break

        if args.dry_run:
            print('  --dry-run：不战斗，直接退出')
            leave_arena()
            continue

        round_started = time.time()
        print(f'  ② 自动战斗（最多 {args.fight_seconds:.0f} 秒，自动吸声骸）…')
        fight(args.fight_seconds, session_started, args.log)
        echoes = count_echoes(args.log, round_started)
        print(f'  本轮声骸 {len(echoes)} 个，用时 {time.time() - round_started:.0f}s')

        print('  ③ 吸声骸（退出副本之前必须做，否则 C4 掉落就白打了）…')
        absorbed = absorb_drops(args.absorb_seconds)
        print(f'    本轮按下 F 吸取 {absorbed} 次')

        print('  ④ 结算/领取（被打死也照常处理，不中断循环）…')
        settle_round()

        print('  ⑤ 离场，准备下一个…')
        if not leave_arena():
            print('  没确认退出（可能是自动结算倒计时），等 12 秒再继续')
            time.sleep(12)

    total = count_echoes(args.log, session_started)
    print('\n' + '=' * 62)
    print(f'4C 循环结束：{(time.time() - session_started) / 60:.1f} 分钟，共吸到 {len(total)} 个声骸')
    for line in total[-5:]:
        print(f'  {line.strip()[:120]}')
    if not total:
        print('  没有声骸记录：确认 boss 已被击杀（未击杀不会掉落），以及自动拾取是否在运行')
        print('  可用 scripts/soak_report.py 看输入是否被跳过、抓帧是否停滞')
    return 0 if total else 1


if __name__ == '__main__':
    raise SystemExit(main())
