#!/usr/bin/env python3
"""macOS pre-flight check for OK-WW.

Run this before starting the GUI (the one-click launcher does it for you).

    cd "<repo>/ok-ww"
    PYTHONPATH="../ok-script:$PWD" ../.venv/bin/python scripts/macos_doctor.py

Every check prints  ✅ pass / ⚠️  warn / ❌ blocking  plus the exact next step.
Exit code is 0 only when no blocking check failed, so the launcher can stop.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import zlib
from pathlib import Path

OK = '✅'
WARN = '⚠️ '
FAIL = '❌'
SKIP = '⏭️ '

RESULTS: list[tuple[str, str, str]] = []  # (status, title, hint)


def record(status: str, title: str, hint: str = '') -> None:
    RESULTS.append((status, title, hint))
    line = f'{status} {title}'
    if hint:
        line += f'\n    → {hint}'
    print(line, flush=True)


def bootstrap() -> Path:
    """Put ok-script on sys.path and run from the ok-ww directory."""
    app_dir = Path(__file__).resolve().parents[1]
    os.chdir(app_dir)
    sibling = app_dir.parent / 'ok-script'
    if sibling.is_dir():
        sys.path.insert(0, str(sibling))
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))
    return app_dir


APP_DIR = bootstrap()

import config  # noqa: E402  (needs the sys.path bootstrap above)


def parse_args():
    parser = argparse.ArgumentParser(description='OK-WW macOS pre-flight check')
    parser.add_argument('--prompt-permissions', action='store_true',
                        help='ask macOS for Screen Recording / Accessibility access')
    parser.add_argument('--open-settings', action='store_true',
                        help='open the System Settings panes for any missing permission')
    parser.add_argument('--input', action='store_true',
                        help='send test keyboard/mouse input to the game (needs the game in front)')
    parser.add_argument('--snapshot', type=Path, help='write one window PNG to this path')
    parser.add_argument('--perf', action='store_true', help='also benchmark YOLO/OCR costs')
    parser.add_argument('--seconds', type=float, default=2.0, help='capture sampling window')
    parser.add_argument('--allow-no-window', action='store_true',
                        help='treat a closed game as a warning (for opening the GUI first)')
    return parser.parse_args()


# --------------------------------------------------------------------------- env
def check_environment() -> None:
    print('\n== 运行环境 ==')
    macos_config = config.config.get('macos') or {}
    record(OK, f'macOS 平台配置已就位: bundle_id={macos_config.get("bundle_id")}')

    path = str(APP_DIR)
    if path.isascii():
        record(OK, f'安装路径为纯英文: {path}')
    else:
        record(WARN, f'安装路径含中文/空格: {path}',
               '官方要求英文目录。可用 scripts/install_macos.sh 安装到 ~/Desktop/okww-mac 后从那里启动。')

    if sys.version_info >= (3, 12):
        record(OK, f'Python {sys.version.split()[0]} ({sys.executable})')
    else:
        record(WARN, f'Python {sys.version.split()[0]} 偏低', '建议 3.12+')

    check_game_client(macos_config)


GAME_SETTINGS = ('Library/Containers/{bundle_id}/Data/Library/Preferences/Client/MacNoEditor/'
                 'GameUserSettings.ini')
GAME_APP_DIRS = (Path('/Applications'), Path.home() / 'Applications')


def check_game_client(macos_config: dict) -> None:
    """Verify the installed game client, language and display mode (no permission needed)."""
    print('\n== 游戏客户端 ==')
    bundle_id = macos_config.get('bundle_id') or 'com.kurogame.mingchao'
    app_path = Path(macos_config.get('app_path') or f'/Applications/鸣潮.app')
    if not app_path.is_dir():
        found = []
        for directory in GAME_APP_DIRS:
            if directory.is_dir():
                found.extend(p.name for p in directory.glob('*鸣潮*.app'))
        if found:
            app_path = GAME_APP_DIRS[0] / found[0]
        else:
            record(FAIL, f'没找到游戏客户端: {app_path}',
                   '确认《鸣潮》Mac 客户端已安装（App Store），或修改 config.py 的 macos.app_path')
            return

    installed_bundle = read_plist_bundle_id(app_path)
    if installed_bundle and installed_bundle != bundle_id:
        record(FAIL, f'客户端与配置不一致: 已安装 {installed_bundle}，配置 {bundle_id}',
               '国服是 com.kurogame.mingchao，国际服/Steam 是 com.kurogame.wutheringwaves.global；'
               '改 config.py 的 macos.bundle_id 以匹配你装的版本')
        return
    record(OK, f'客户端已安装: {app_path} ({installed_bundle or bundle_id})')

    settings = Path.home() / GAME_SETTINGS.format(bundle_id=installed_bundle or bundle_id)
    if not settings.is_file():
        record(WARN, '还没找到游戏的显示设置文件（首次启动游戏后才会生成）',
               '启动一次游戏再跑自检')
        return
    values = read_ini(settings)
    culture = values.get('[Internationalization]', {}).get('Culture', '')
    if culture.lower() in ('zh-hans', 'zh_cn', 'zh-cn'):
        record(OK, f'游戏语言: {culture}（简中，模板与 OCR 依赖它）')
    else:
        record(FAIL, f'游戏语言: {culture or "未知"}',
               '模板与 OCR 按简体中文制作，请在游戏内把语言改成简体中文')

    width = values.get('[/Script/Engine.GameUserSettings]', {}).get('ResolutionSizeX')
    height = values.get('[/Script/Engine.GameUserSettings]', {}).get('ResolutionSizeY')
    mode = values.get('[/Script/Engine.GameUserSettings]', {}).get('FullscreenMode')
    if width and height:
        try:
            ratio = float(width) / float(height)
        except (TypeError, ValueError):
            ratio = 0
        mode_name = {'0': '独占全屏', '1': '无边框全屏', '2': '窗口化'}.get(str(mode), str(mode))
        detail = f'游戏显示模式: {mode_name} {width}x{height}（宽高比 {ratio:.3f}）'
        if abs(ratio - 16 / 9) < 0.02:
            record(OK, f'{detail} → 已是 16:9，画布无需换算')
        else:
            record(WARN, f'{detail}',
                   '不是 16:9。最省事：游戏内改成「窗口化 + 1600x900 或 1920x1080」；'
                   '不改也行，程序会按 macos.canvas 自动裁切/补边（可用 tools/mac_calibration.py 标定）')


def read_plist_bundle_id(app_path: Path) -> str:
    import plistlib

    plist = app_path / 'Contents' / 'Info.plist'
    try:
        with plist.open('rb') as handle:
            return str(plistlib.load(handle).get('CFBundleIdentifier') or '')
    except Exception:  # noqa: BLE001 - a missing plist must not break the doctor
        return ''


def read_ini(path: Path) -> dict:
    sections: dict[str, dict] = {}
    section = ''
    try:
        for line in path.read_text(encoding='utf-8', errors='ignore').splitlines():
            line = line.strip()
            if line.startswith('[') and line.endswith(']'):
                section = line
                sections.setdefault(section, {})
            elif '=' in line and section:
                key, value = line.split('=', 1)
                sections[section][key.strip()] = value.strip()
    except OSError:
        pass
    return sections


def helper_or_none():
    try:
        from ok.platform.macos.helper import MacOSHelper, MacOSHelperError

        return MacOSHelper(), MacOSHelperError
    except Exception as error:  # noqa: BLE001
        record(FAIL, f'无法加载 macOS helper 模块: {error}')
        return None, None


def check_helper(helper) -> None:
    print('\n== 原生辅助程序 ==')
    started = time.time()
    try:
        path = helper.executable
    except Exception as error:  # noqa: BLE001
        record(FAIL, f'helper 不可用: {error}', '需要 Xcode Command Line Tools: xcode-select --install')
        return
    elapsed = time.time() - started
    if elapsed > 5:
        record(WARN, f'helper 本次是现编译的（{elapsed:.0f}s）: {path}',
               '把它固定下来可避免每次重编：导出 OK_MACOS_HELPER 指向该文件。')
    else:
        record(OK, f'helper 就绪: {path}')


SETTINGS_LINKS = {
    'screenRecording': 'x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture',
    'accessibility': 'x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility',
    'inputMonitoring': 'x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent',
}


def open_settings_panels(keys) -> None:
    """Open the matching System Settings panes so granting is a click away."""
    import subprocess

    for key in keys:
        link = SETTINGS_LINKS.get(key)
        if not link:
            continue
        try:
            subprocess.Popen(['open', link],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as error:  # noqa: BLE001
            print(f'    （无法自动打开设置面板: {error}）')


def running_terminal() -> str:
    """Name the app that owns the TCC permission, so the instruction is exact."""
    import os

    program = os.environ.get('TERM_PROGRAM', '')
    mapping = {
        'Apple_Terminal': 'Terminal.app（终端）',
        'iTerm.app': 'iTerm.app',
        'vscode': 'Visual Studio Code',
        'WarpTerminal': 'Warp',
        'Hyper': 'Hyper',
        'WezTerm': 'WezTerm',
        'kitty': 'kitty',
        'Alacritty': 'Alacritty',
    }
    if program in mapping:
        return mapping[program]
    return program or '你启动本程序的终端/应用'


def tcc_entry_hint() -> str:
    """List the names that may appear in the permission list for this launch."""
    from ok.platform.macos.helper import MacOSHelper

    names = [running_terminal()]
    try:
        names.append(str(MacOSHelper().executable.name))
    except Exception:  # noqa: BLE001
        pass
    names.append('python / Python')
    return '、'.join(dict.fromkeys(names))


def check_permissions(helper, prompt: bool, open_settings: bool = False) -> dict:
    print('\n== 隐私权限（TCC）==')
    entries = tcc_entry_hint()
    if not prompt:
        # CGRequestScreenCaptureAccess()/AXIsProcessTrustedWithOptions is what makes
        # the app show up in the System Settings list at all; without it the user
        # often finds an empty list and cannot grant anything.
        print('    提示：加 --prompt-permissions 可让系统弹出授权对话框并把本终端登记进列表')
    try:
        permissions = helper.permissions(prompt=prompt)
    except Exception as error:  # noqa: BLE001
        record(FAIL, f'权限查询失败: {error}')
        return {}
    missing = []
    list_hint = (f'    列表里可能出现这些名字，**需要打勾的那一项**：{entries}\n'
                 '    如果列表里根本看不到，用列表下方的「+」把应用加进去\n'
                 '    授权后必须 Cmd+Q 完整退出终端再重新运行，权限不会热生效')
    if permissions.get('screenRecording'):
        record(OK, '屏幕与系统音频录制: 已授权')
    else:
        missing.append('screenRecording')
        record(FAIL, '屏幕与系统音频录制: 未授权',
               '系统设置 → 隐私与安全性 → 屏幕与系统音频录制 → 打开右侧开关并勾选本应用\n'
               f'{list_hint}\n'
               f'    也可直接打开该面板: open "{SETTINGS_LINKS["screenRecording"]}"')
    if permissions.get('accessibility'):
        record(OK, '辅助功能（合成键鼠）: 已授权')
    else:
        missing.append('accessibility')
        record(FAIL, '辅助功能（合成键鼠）: 未授权',
               '系统设置 → 隐私与安全性 → 辅助功能 → 勾选本应用\n'
               f'{list_hint}\n'
               f'    也可直接打开该面板: open "{SETTINGS_LINKS["accessibility"]}"')
    if missing and prompt:
        print('    已向系统申请授权：请在弹出的对话框里点「打开系统设置」并在列表里勾选本应用。')
    if missing and open_settings:
        print('    正在为你打开对应设置面板…（授权后务必 Cmd+Q 重启终端再重跑自检）')
        open_settings_panels(missing)
    return permissions


# ------------------------------------------------------------------------ window
def check_window(helper, macos_config: dict, allow_no_window: bool = False):
    print('\n== 游戏窗口 ==')
    from ok.platform.macos.window import MacWindow

    exit_event = threading.Event()
    window = MacWindow(
        exit_event,
        bundle_id=macos_config.get('bundle_id'),
        title=macos_config.get('title'),
        owner_name=macos_config.get('owner_name'),
        helper=helper,
    )
    if not window.exists:
        try:
            candidates = helper.list_windows(on_screen_only=False)
        except Exception as error:  # noqa: BLE001
            candidates = []
            print(f'    （窗口枚举失败：{error}）')
        visible = [
            f"{item.get('ownerName')} / {item.get('title') or '-'} "
            f"({int(item.get('width') or 0)}x{int(item.get('height') or 0)})"
            for item in candidates if item.get('onScreen')
        ][:12]
        # Opening the GUI before the game is a normal thing to do, so that case only
        # warns; a farming run still needs the window, and the launcher checks it there.
        record(WARN if allow_no_window else FAIL, '没找到《鸣潮》窗口',
               '先启动游戏并进入大世界（GUI 顶栏的「启动游戏」也能拉起）。已看到的前台窗口: '
               + (' | '.join(visible) if visible else '无'))
        window.stop()
        return window, None

    ratio = (window.width / window.height) if window.height else 0
    record(OK, f'已锁定窗口: {window.owner_name} / {window.title or "-"}')
    print(f'    bundle_id : {window.bundle_id}')
    print(f'    window_id : {window.window_id}   pid: {window.pid}')
    print(f'    位置/尺寸  : ({window.x:.0f}, {window.y:.0f})  {window.width}x{window.height} point '
          f'({ratio:.4f} 宽高比)')
    print(f'    是否前台   : {window.visible and window.pos_valid}')
    if not window.is_foreground():
        # Both input and the in-process capture need the window on screen; the
        # app activates it at task start, so do the same here.
        if window.bring_to_front():
            record(OK, '已把游戏切回前台（抓帧与输入都需要它在前台）')
        else:
            record(WARN, '游戏不在前台，且激活失败',
                   '点击一下游戏窗口再重跑；窗口不在屏幕上时抓帧会失败')
    if abs(ratio - 16 / 9) < 0.01:
        record(OK, f'窗口宽高比 {ratio:.3f} 已是 16:9')
    else:
        record(WARN, f'窗口宽高比 {ratio:.3f} 不是 16:9',
               '模板按 16:9 制作；下一步会按画布模式裁剪/补边。能切 16:9 窗口化最省事。')
    return window, window


def build_capture(window, macos_config: dict):
    """Build the capture backend the app would use, in configured order."""
    configured = macos_config.get('capture_method', [])
    methods = configured if isinstance(configured, list) else [configured]
    backend = next((name for name in methods if name in ('CGWindowList', 'ScreenCaptureKit')),
                   'CGWindowList')
    if backend == 'CGWindowList':
        from ok.device.capture_methods.macos_cgwindow import CGWindowListCaptureMethod
        capture_class = CGWindowListCaptureMethod
    else:
        from ok.device.capture_methods.macos import MacScreenCaptureMethod
        capture_class = MacScreenCaptureMethod
    capture = capture_class(
        window,
        threading.Event(),
        fps=int(macos_config.get('fps', 30)),
        capture_scale=float(macos_config.get('capture_scale', 2.0) or 0.0),
        canvas_mode=macos_config.get('canvas', 'auto'),
    )
    return backend, capture


def check_capture(window, macos_config: dict, seconds: float, snapshot: Path | None) -> None:
    backend, capture = build_capture(window, macos_config)
    print(f'\n== 抓帧（{backend}）==')
    try:
        started = time.time()
        frame = None
        while time.time() - started < 8:
            frame = capture.do_get_frame()
            if frame is not None:
                break
            time.sleep(0.2)
        if frame is None:
            record(FAIL, '抓帧失败：8 秒内没有收到帧',
                   '确认已授权屏幕录制；确认游戏不是最小化；再跑一次 doctor 并看 logs/ok-script.log')
            return
        record(OK, f'首帧到达 ({time.time() - started:.2f}s): {frame.shape[1]}x{frame.shape[0]} px')

        frames = 0
        signatures = set()
        started = time.time()
        while time.time() - started < seconds:
            current = capture.do_get_frame()
            if current is None:
                continue
            frames += 1
            signatures.add(zlib.crc32(current[::32, ::32].tobytes()))
        measured = frames / max(time.time() - started, 1e-6)
        if measured < 5:
            record(WARN, f'实测帧率仅 {measured:.1f} FPS（配置 {macos_config.get("fps", 30)}）',
                   '降低抓帧分辨率/关闭游戏内动态模糊，或把 macos.fps 调到 20 让循环不被拖住。')
        else:
            record(OK, f'实测帧率 {measured:.1f} FPS（配置 {macos_config.get("fps", 30)}）')

        transform = capture.canvas_transform
        raw_width, raw_height = transform['raw_size']
        canvas_width, canvas_height = transform['canvas_size']
        print(f'    画布决策   : mode={transform["mode"]} 原始 {raw_width}x{raw_height} '
              f'→ 画布 {canvas_width}x{canvas_height} '
              f'(crop={transform["crop_x"]},{transform["crop_y"]} '
              f'pad={transform["offset_x"]},{transform["offset_y"]})')
        if canvas_height and abs(canvas_width / canvas_height - 16 / 9) < 0.02:
            record(OK, f'画布已是 16:9: {canvas_width}x{canvas_height}（模式 {transform["mode"]}）')
        else:
            record(WARN, f'画布 {canvas_width}x{canvas_height} 不是 16:9',
                   '把 macos.canvas 从 auto 改成 crop_bars 或 pad_16_9，或把游戏切到 16:9 窗口化。')

        bars = detect_letterbox(frame)
        interesting = {key: value for key, value in bars.items() if value > 0}
        if interesting:
            print(f'    检测到黑边  : {interesting}（画布模式已在处理）')

        if snapshot:
            output = snapshot.expanduser().resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            import cv2

            # Take a fresh frame: the first ones arrive while the canvas decision is
            # still priming and may therefore still carry the window title bar.
            for _ in range(4):
                latest = capture.do_get_frame()
                if latest is not None:
                    frame = latest
                time.sleep(0.05)
            transform = capture.canvas_transform
            canvas_width, canvas_height = transform['canvas_size']
            print(f'    截图用帧   : {frame.shape[1]}x{frame.shape[0]} px '
                  f'(mode={transform["mode"]} canvas={canvas_width}x{canvas_height} '
                  f'content_rect={transform["content_rect"]})')
            cv2.imwrite(str(output), frame)
            record(OK, f'已写出截图: {output}')
    finally:
        capture.close()


def detect_letterbox(frame) -> dict:
    """Return the near-black border width on each edge of the frame."""
    import numpy as np

    height, width = frame.shape[:2]
    row_means = frame.mean(axis=(1, 2))
    col_means = frame.mean(axis=(0, 2))

    def leading(values):
        count = 0
        for value in values:
            if value > 2:
                break
            count += 1
        return count

    return {
        'top': leading(row_means),
        'bottom': leading(row_means[::-1]),
        'left': leading(col_means),
        'right': leading(col_means[::-1]),
    }


# ------------------------------------------------------------------------- input
def frame_signature(frame) -> int:
    import zlib

    y_step = max(1, frame.shape[0] // 36)
    x_step = max(1, frame.shape[1] // 64)
    return zlib.crc32(frame[::y_step, ::x_step].tobytes())


def measure_scene_change(capture, action, *, settle: float = 1.2) -> tuple[bool, int, int]:
    """Send one input and report whether the captured scene actually changed.

    This turns the D1 gate ("does the game accept synthetic input?") into a
    measurement instead of asking the user to watch the screen: frames taken right
    before the action are compared with frames taken after it.
    """
    baseline = set()
    for _ in range(6):
        frame = capture.do_get_frame()
        if frame is not None:
            baseline.add(frame_signature(frame))
        time.sleep(0.05)
    action()
    time.sleep(settle)
    after = set()
    for _ in range(6):
        frame = capture.do_get_frame()
        if frame is not None:
            after.add(frame_signature(frame))
        time.sleep(0.05)
    changed = len(after - baseline)
    return changed >= 2, len(baseline), changed


def check_input(helper, window, permissions: dict, enabled: bool, macos_config: dict | None = None) -> None:
    print('\n== 输入链路 ==')
    if not window or not window.exists:
        record(SKIP, '跳过输入测试：没有游戏窗口')
        return
    if not permissions.get('accessibility'):
        record(FAIL, '辅助功能（合成键鼠）未授权 —— 无法发送任何按键/点击',
               '这是刷声骸唯一的硬性阻塞项：系统设置 → 隐私与安全性 → 辅助功能 → 勾选本应用，'
               '然后 Cmd+Q 完整退出终端再重跑')
        return
    if not enabled:
        record(SKIP, '跳过输入测试：未加 --input（默认不动你的游戏）',
               '确认游戏在前台后运行： scripts/macos_doctor.py --input')
        return
    if not window.is_foreground():
        window.bring_to_front()
        time.sleep(0.6)
    if not window.is_foreground():
        record(FAIL, '游戏不在前台，无法可靠测试输入', '点击一下游戏窗口后重试')
        return

    backend, capture = build_capture(window, macos_config or (config.config.get('macos') or {}))
    try:
        print('    先采一帧基线，然后按 F2（打开图鉴/菜单），比较前后画面是否变化')
        changed, before_count, changed_count = measure_scene_change(
            capture, lambda: helper.run('key', 'press', 'f2', 20, timeout=5))
        print(f'    按 F2 后：基线 {before_count} 个画面签名，其中 {changed_count} 个是新画面')
        if changed:
            record(OK, '游戏响应了合成按键（画面发生变化）',
                   '输入链路可用，可以开始跑任务了')
        else:
            record(FAIL, '按键发出后画面没有变化 —— 游戏可能忽略了合成事件',
                   '按顺序试：① 确认游戏在前台；② 在游戏里把按键设置改回默认；'
                   '③ 用「窗口化」而不是全屏；④ 仍不行则说明该客户端过滤合成输入，需要换方案')
            return

        print('    再测一次鼠标：按住右键转视角所需的移动+点击链路')
        center_x, center_y = window.x + window.width / 2, window.y + window.height / 2
        changed, _, changed_count = measure_scene_change(
            capture, lambda: helper.run('mouse', 'click', center_x, center_y, 'middle', 20, timeout=5))
        if changed:
            record(OK, f'游戏响应了合成鼠标（{changed_count} 个新画面）')
        else:
            record(WARN, '中键点击后画面无变化',
                   'ok-ww 用中键回正视角；若确实无反应，自动战斗可能无法锁视角')
    finally:
        capture.close()


# -------------------------------------------------------------------------- perf
def check_perf() -> None:
    print('\n== 识别性能 ==')
    import cv2
    import numpy as np

    weights = APP_DIR / 'assets' / 'echo_model' / 'echo.onnx'
    if not weights.is_file():
        record(SKIP, f'YOLO 声骸检测模型缺失: {weights}',
               '仅 “Echo Pickup Method = Yolo” 需要它；用 Walk / Run in Circle 不受影响。'
               '恢复：git lfs pull --include="assets/echo_model/echo.onnx"')
    else:
        try:
            from src.OnnxYolo8Detect import OnnxYolo8Detect

            frame = np.random.randint(0, 255, (1080, 1920, 3), dtype=np.uint8)
            detector = OnnxYolo8Detect(weights=str(weights))
            detector.detect(frame, threshold=0.6)
            times = []
            for _ in range(5):
                started = time.perf_counter()
                detector.detect(frame, threshold=0.6)
                times.append(time.perf_counter() - started)
            average = float(np.mean(times)) * 1000
            if average > 25:
                record(WARN, f'YOLO 声骸检测 {average:.1f} ms/帧（CPU）',
                       '可在 src/OnnxYolo8Detect.py 启用 CoreMLExecutionProvider，实测可降到 ~9ms')
            else:
                record(OK, f'YOLO 声骸检测 {average:.1f} ms/帧')
        except Exception as error:  # noqa: BLE001
            record(WARN, f'YOLO 基准失败: {error}')

    try:
        from onnxocr.onnx_paddleocr import ONNXPaddleOcr

        ocr = ONNXPaddleOcr(use_angle_cls=False, use_npu=False, use_openvino=False)
        # A CJK sample with real glyphs, otherwise the detector has nothing to find
        # and the timing is not representative of in-game text.
        sample = np.full((180, 860, 3), 20, dtype=np.uint8)
        font_path = '/System/Library/Fonts/Hiragino Sans GB.ttc'
        if Path(font_path).is_file():
            from PIL import Image, ImageDraw, ImageFont

            image = Image.fromarray(sample[:, :, ::-1])
            draw = ImageDraw.Draw(image)
            draw.text((12, 20), '声骸强化 吸收声骸 怒涛级', font=ImageFont.truetype(font_path, 28), fill=(235, 235, 235))
            draw.text((12, 90), 'F 拾取 挑战等级 80 确认', font=ImageFont.truetype(font_path, 28), fill=(220, 220, 220))
            sample = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)
        ocr.ocr(sample)
        times = []
        for _ in range(3):
            started = time.perf_counter()
            ocr.ocr(sample)
            times.append(time.perf_counter() - started)
        average = float(np.mean(times)) * 1000
        record(OK, f'OCR（860x180 中文文本）{average:.1f} ms/次')
    except Exception as error:  # noqa: BLE001
        record(WARN, f'OCR 基准失败: {error}')


def print_summary() -> int:
    blocking = [item for item in RESULTS if item[0] == FAIL]
    warnings = [item for item in RESULTS if item[0] == WARN]
    print('\n' + '=' * 62)
    print(f'结论: {len(RESULTS) - len(blocking) - len(warnings)} 项通过, '
          f'{len(warnings)} 项提醒, {len(blocking)} 项阻塞')
    print('=' * 62)
    if blocking:
        print('必须先解决:')
        for _, title, hint in blocking:
            print(f'  ❌ {title}')
            if hint:
                print(f'     {hint}')
    if warnings:
        print('提醒:')
        for _, title, _ in warnings:
            print(f'  ⚠️  {title}')
    if not blocking:
        print('可以启动 OK-WW：双击 “启动 OKWW.command”，或在 ok-ww 目录执行 python main.py')
    return 1 if blocking else 0


def main() -> int:
    args = parse_args()
    print('OK-WW macOS 自检 —— ' + time.strftime('%Y-%m-%d %H:%M:%S'))
    macos_config = config.config.get('macos') or {}
    check_environment()
    helper, _ = helper_or_none()
    if helper is None:
        return print_summary()
    check_helper(helper)
    permissions = check_permissions(helper, args.prompt_permissions, args.open_settings)
    if permissions.get('screenRecording'):
        window, _ = check_window(helper, macos_config, args.allow_no_window)
        if window and window.exists:
            check_capture(window, macos_config, args.seconds, args.snapshot)
        check_input(helper, window, permissions, args.input, macos_config)
        if window:
            window.stop()
    else:
        record(SKIP, '跳过窗口/抓帧/输入检查：屏幕录制未授权')
    if args.perf:
        check_perf()
    return print_summary()


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as error:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        print(f'\n自检异常退出: {error}')
        raise SystemExit(2)
