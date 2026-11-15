#!/bin/bash
# 把 OK-WW 打包成可双击的 macOS 应用（OK-WW.app）。
#
# 做法是"启动器包裹"而不是 py2app/PyInstaller：后者要把 Python + Qt + onnxruntime
# 全打进去（500MB+、签名麻烦、还容易在别人的机器上崩）。这里生成的 .app 只是一个
# 壳，内部调用安装目录里的虚拟环境和源码 —— 源码一改就立刻生效，不需要重新打包。
#
# 用法：bash scripts/build_macos_app.sh [输出目录]     （默认输出到安装目录）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SOURCE_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"          # ok-ww/
REPO_ROOT="$(cd "$SOURCE_ROOT/.." && pwd)"           # 含 ok-script/ 与 ok-ww/
TARGET_ROOT="${1:-${OKWW_INSTALL_DIR:-$HOME/Desktop/okww-mac}}"
APP="$TARGET_ROOT/OK-WW.app"

if [ ! -d "$REPO_ROOT/ok-script" ] || [ ! -d "$REPO_ROOT/ok-ww" ]; then
  echo "❌ 找不到仓库根目录（需要同时存在 ok-script/ 和 ok-ww/）：$REPO_ROOT"
  exit 1
fi

echo "== 清理旧包 =="
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "== 生成图标 =="
ICONSET="$(mktemp -d)/AppIcon.iconset"
mkdir -p "$ICONSET"
ICON_PNG="$REPO_ROOT/ok-ww/icons/icon.png"
if [ -f "$ICON_PNG" ]; then
  for size in 16 32 64 128 256 512; do
    sips -z $size $size "$ICON_PNG" --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
    double=$((size * 2))
    sips -z $double $double "$ICON_PNG" --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns" >/dev/null
  echo "   已生成 AppIcon.icns"
else
  echo "   （没有 icons/icon.png，用系统默认图标）"
fi

echo "== 写入 Info.plist =="
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>OK-WW</string>
    <key>CFBundleDisplayName</key><string>OK-WW（鸣潮自动化）</string>
    <key>CFBundleIdentifier</key><string>com.okww.macos</string>
    <key>CFBundleVersion</key><string>1.0</string>
    <key>CFBundleShortVersionString</key><string>1.0</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleExecutable</key><string>OKWW</string>
    <key>CFBundleIconFile</key><string>AppIcon</string>
    <key>LSMinimumSystemVersion</key><string>12.0</string>
    <key>NSHighResolutionCapable</key><true/>
    <key>LSApplicationCategoryType</key><string>public.app-category.utilities</string>
    <key>NSHumanReadableCopyright</key><string>OK-WW macOS port</string>
</dict>
</plist>
PLIST

echo "== 写入启动脚本 =="
cat > "$APP/Contents/Resources/launch.py" <<'PYLAUNCH'
"""OK-WW 应用入口（被 Contents/MacOS/OKWW 这个 python 软链执行）。"""
import os
import runpy
import subprocess
import sys
from pathlib import Path

app_dir = Path(__file__).resolve().parents[2]          # .../OK-WW.app
install_dir = app_dir.parent                           # 含 ok-script/、ok-ww/、.venv
app_root = install_dir / 'ok-ww'

failures = []
for name, path in (('ok-ww', install_dir / 'ok-ww'), ('ok-script', install_dir / 'ok-script'),
                   ('.venv', install_dir / '.venv')):
    if not path.exists():
        failures.append(f'{name}: {path}')
if failures:
    (app_root / 'logs').mkdir(parents=True, exist_ok=True)
    (app_root / 'logs' / '启动失败.txt').write_text('缺少以下内容：\n' + '\n'.join(failures))
    os.system(f'open -a Console "{app_root / "logs" / "app-launch.log"}"')
    sys.exit(1)

try:
    # Dock / 活动监视器 里显示的名字：窗口是 python 创建的，不改的话会显示 "python"
    import setproctitle

    setproctitle.setproctitle('OK-WW')
except Exception:
    pass

def clear_stale_instance_lock() -> None:
    """Remove ok-script's instance lock when its owner is gone.

    After a hard kill the lock can outlive its owner (a child process inherits the file
    descriptor), and main.py then refuses to start with "Another application instance is
    still running and could not be stopped safely" - seen right after pkill-ing the app.
    Only a lock whose recorded pid is dead is cleared.
    """
    import hashlib
    import tempfile

    lock = Path(tempfile.gettempdir()) / f'ok-script-{hashlib.md5(str(app_root).encode()).hexdigest()}.lock'
    if not lock.is_file():
        return
    owner = lock.read_text().strip()
    if not owner.isdigit():
        return
    try:
        os.kill(int(owner), 0)
    except OSError:
        print(f'清除残留的实例锁（pid={owner} 已不存在）: {lock}')
        lock.unlink(missing_ok=True)
        lock.with_suffix('.lock.cleared').unlink(missing_ok=True)


clear_stale_instance_lock()


# 单实例保护：双击两次、或用 open -b 激活时，绝不能起第二个实例 ——
# ok-script 的实例锁会把"上一个实例"直接杀掉，正在跑的刷取任务就没了（实测被坑过一次）。
import fcntl

lock_path = Path('/tmp/okww-app.lock')
# Open without truncating: opening with 'w' wiped the running instance's pid before the
# check, so the second launch could neither report nor focus it (measured).
lock_file = open(lock_path, 'a+')
try:
    fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    lock_file.seek(0)
    previous = lock_file.read().strip()
    helper = install_dir / 'ok-ww' / 'cache' / 'macos' / 'ok-macos-helper'
    if previous.isdigit() and helper.exists():
        subprocess.run([str(helper), 'activate', previous], capture_output=True)
    print(f'OK-WW 已经在运行（pid={previous}），已把它带到前台，不启动第二个实例。')
    sys.exit(0)
lock_file.seek(0)
lock_file.truncate()
lock_file.write(str(os.getpid()))
lock_file.flush()

os.environ['PYTHONPATH'] = f'{install_dir / "ok-script"}:{install_dir / "ok-ww"}'
os.environ.setdefault('OK_MACOS_HELPER', str(install_dir / 'ok-ww' / 'cache' / 'macos' / 'ok-macos-helper'))
os.chdir(app_root)
sys.path.insert(0, str(app_root))
runpy.run_path(str(app_root / 'main.py'), run_name='__main__')
PYLAUNCH

cat > "$APP/Contents/MacOS/OKWW" <<'LAUNCH'
#!/bin/bash
# OK-WW 应用入口：找到安装目录 → 定位虚拟环境 → 跑自检（缺权限时引导授权）→ 打开 GUI
set -u
APP_DIR="$(cd "$(dirname "$0")/../.." && pwd)"       # OK-WW.app
INSTALL_DIR="$(cd "$APP_DIR/.." && pwd)"             # 含 ok-script/ 、ok-ww/ 、.venv

LOG="$INSTALL_DIR/ok-ww/logs/app-launch.log"
mkdir -p "$(dirname "$LOG")"
exec >>"$LOG" 2>&1
echo "==== $(date '+%F %T') 启动 ===="

# 失败时不用 osascript 弹框（System Events / osascript 进程会在 Dock 里留下幽灵图标），
# 改成写日志 + 用系统「控制台」打开日志，用户一眼能看到原因。
fail() {
  echo "失败: $1"
  echo "$1" > "$INSTALL_DIR/ok-ww/logs/启动失败.txt"
  /usr/bin/open -a Console "$LOG" >/dev/null 2>&1
  exit 1
}

[ -d "$INSTALL_DIR/ok-ww" ] || fail "找不到 ok-ww 目录：$INSTALL_DIR"
[ -d "$INSTALL_DIR/ok-script" ] || fail "找不到 ok-script 目录：$INSTALL_DIR"
PY="$INSTALL_DIR/.venv/bin/python"
[ -x "$PY" ] || fail "找不到 Python 环境：$PY（请先运行 ok-ww/scripts/install_macos.sh）"

# 让系统把这个 python 进程认成我们的 App 包：Dock 里就会显示 OK-WW 的名字和图标，
# 而不是一个孤立的 python 进程（窗口是 python 创建的，靠这个变量做归属）。
export __CFBundleIdentifier="com.okww.macos"
export PYTHONPATH="$INSTALL_DIR/ok-script:$INSTALL_DIR/ok-ww"
export OK_MACOS_HELPER="${OK_MACOS_HELPER:-$INSTALL_DIR/ok-ww/cache/macos/ok-macos-helper}"
cd "$INSTALL_DIR/ok-ww" || fail "无法进入 $INSTALL_DIR/ok-ww"

# 权限没给全时先走一遍授权流程，避免"界面开了但点不动游戏"的困惑
"$PY" scripts/macos_doctor.py --allow-no-window --seconds 1 --prompt-permissions >/dev/null 2>&1

# 注意这里是"等待子进程"而不是 exec：exec 会把 App 自身的进程替换掉，
# 那样 Dock 和系统权限都会认成 python，而不是这个 App。
"$PY" "$APP_DIR/Contents/Resources/launch.py"
STATUS=$?
if [ "$STATUS" -ne 0 ]; then
  echo "main.py 退出码 $STATUS"
  open -a Console "$LOG" >/dev/null 2>&1
fi
exit "$STATUS"
LAUNCH
chmod +x "$APP/Contents/MacOS/OKWW"

echo "== 自签名（本机使用，避免 Gatekeeper 直接拦下）=="
codesign --force --deep --sign - "$APP" >/dev/null 2>&1 && echo "   已 ad-hoc 签名" || echo "   （签名跳过，一般也能运行）"

# 让 Finder 立刻刷新图标缓存
touch "$APP"
echo
echo "✅ 打包完成: $APP"
echo "   双击它即可打开 OK-WW（不再需要终端窗口）"
echo "   首次运行如果按钮点不动游戏，是系统权限还没给 OK-WW："
echo "   系统设置 → 隐私与安全性 → 屏幕录制 / 辅助功能 → 勾选 OK-WW，然后重新打开它。"
