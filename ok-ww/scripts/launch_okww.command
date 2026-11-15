#!/bin/bash
# 启动 OK-WW（macOS）
#
# 双击即可：先定位仓库根目录（含 ok-script/ 与 ok-ww/），跑自检，
# 全绿后启动 GUI。放在仓库根目录或 ok-ww/scripts/ 下都能用。
#
# 特别注意：ok-ww 官方要求**纯英文无空格**的安装目录，否则 GUI 会拒绝启动。
# 若本脚本位于含中文/空格的目录（例如开发目录），它会自动转去安装版
# （默认 ~/Desktop/okww-mac），必要时先同步最新代码过去。

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

find_repo_root() {
  local dir="$1"
  local i=0
  while [ "$i" -lt 4 ]; do
    if [ -d "$dir/ok-script" ] && [ -d "$dir/ok-ww" ]; then
      echo "$dir"
      return 0
    fi
    dir="$(dirname "$dir")"
    i=$((i + 1))
  done
  return 1
}

ROOT="$(find_repo_root "$SCRIPT_DIR")" || {
  echo "❌ 找不到仓库根目录（需要同时存在 ok-script/ 和 ok-ww/）"
  echo "   本脚本位置：$SCRIPT_DIR"
  read -n 1 -s -r -p "按任意键退出..."
  exit 1
}
cd "$ROOT" || exit 1

INSTALL_DIR="${OKWW_INSTALL_DIR:-$HOME/Desktop/okww-mac}"
INSTALL_LAUNCHER="$INSTALL_DIR/启动 OKWW.command"

is_ascii_path() {
  # 非 ASCII 或空格都不可用
  case "$1" in
    *[!\ -~]*) return 1 ;;
    *) return 0 ;;
  esac
}

# ---------------------------------------------------------------- 目录检查
if ! is_ascii_path "$ROOT"; then
  echo "⚠️  当前目录含中文/空格：$ROOT"
  echo "    OK-WW 要求英文目录，在中文目录下 GUI 会拒绝启动。"
  echo
  if [ -x "$INSTALL_LAUNCHER" ]; then
    echo "    检测到安装版：$INSTALL_DIR"
    read -r -p "    同步最新代码并从安装版启动？[Y/n] " answer
    case "$answer" in
      [nN]*) echo "    已取消。"; read -n 1 -s -r -p "按任意键退出..."; exit 0 ;;
    esac
    echo "    正在同步代码…"
    if [ -f "./ok-ww/scripts/install_macos.sh" ]; then
      bash ./ok-ww/scripts/install_macos.sh "$INSTALL_DIR" >/dev/null 2>&1 \
        || echo "    （同步失败，继续用安装版现有代码）"
    fi
    exec "$INSTALL_LAUNCHER"
  fi
  echo "    还没有可用安装版。要先安装到 $INSTALL_DIR 吗？（约 1 分钟，会同步当前代码）"
  read -r -p "    [Y/n] " answer
  case "$answer" in
    [nN]*) echo "    已取消。"; read -n 1 -s -r -p "按任意键退出..."; exit 0 ;;
  esac
  if [ -f "./ok-ww/scripts/install_macos.sh" ]; then
    bash ./ok-ww/scripts/install_macos.sh "$INSTALL_DIR" || exit 1
    exec "$INSTALL_LAUNCHER"
  fi
  echo "    ❌ 找不到 ok-ww/scripts/install_macos.sh"
  read -n 1 -s -r -p "按任意键退出..."
  exit 1
fi

# ---------------------------------------------------------------- 解释器
if [ -f ./.okww-env ]; then
  # 安装版把解释器路径记录在这里
  # shellcheck disable=SC1091
  . ./.okww-env
fi

PY="${OKWW_PYTHON:-}"
if [ -z "$PY" ]; then
  for candidate in ./.venv/bin/python ../.venv/bin/python "$HOME/.okww-venv/bin/python"; do
    if [ -x "$candidate" ]; then
      PY="$candidate"
      break
    fi
  done
fi

if [ -n "$PY" ] && [ -x "$PY" ]; then
  # 转绝对路径：脚本后面会 cd 到 ok-ww，相对路径会失效
  PY="$(cd "$(dirname "$PY")" && pwd)/$(basename "$PY")"
else
  echo "❌ 找不到 Python 环境（.venv）。"
  echo "   请先执行： bash ok-ww/scripts/install_macos.sh"
  read -n 1 -s -r -p "按任意键退出..."
  exit 1
fi

export PYTHONPATH="$ROOT/ok-script:$ROOT/ok-ww"
export OK_MACOS_HELPER="${OK_MACOS_HELPER:-$ROOT/ok-ww/cache/macos/ok-macos-helper}"

cd "$ROOT/ok-ww" || exit 1

echo "======================= 自检 ======================="
"$PY" scripts/macos_doctor.py --allow-no-window
status=$?
if [ "$status" -ne 0 ]; then
  echo
  echo "自检未通过：请先处理上面 ❌ 的项目，再重新双击本文件。"
  echo "绝大多数情况是权限没给：授权后必须 Cmd+Q 完整退出终端再重新双击本文件。"
  echo
  read -r -p "要现在申请授权并打开系统设置面板吗？[Y/n] " answer
  case "$answer" in
    [nN]*) echo "跳过。也可以手动执行： ../.venv/bin/python scripts/macos_doctor.py --prompt-permissions --open-settings" ;;
    *)
      echo "正在向系统申请授权（会弹出系统对话框）…"
      # --prompt-permissions 会触发系统授权对话框并把本终端登记进设置列表，
      # 否则列表里可能根本没有这一项可勾选。
      "$PY" scripts/macos_doctor.py --prompt-permissions --open-settings >/dev/null 2>&1
      echo "请在系统设置里勾选本应用（屏幕录制 + 辅助功能两项），完成后：Cmd+Q 退出终端 → 重新双击本文件。"
      ;;
  esac
  read -n 1 -s -r -p "按任意键退出..."
  exit "$status"
fi

echo
echo "===================== 启动 OK-WW ====================="

# 菜单：双击运行时会问一句；带参数运行（bash 启动\ OKWW.command 2）时跳过提问。
# 刷取任务期间游戏必须保持前台，所以这里先把它说明白。
set_farm_count() {
  "$PY" - "$1" <<'EOF'
import json, sys
from pathlib import Path
path = Path('configs/FarmEchoTask.json')
config = json.loads(path.read_text()) if path.exists() else {}
config['Repeat Farm Count'] = int(sys.argv[1])
path.write_text(json.dumps(config, ensure_ascii=False, indent=4))
print(f'  Repeat Farm Count = {sys.argv[1]}')
EOF
}

game_window_ready() {
  local count
  count=$("$PY" - <<'EOF'
import json, subprocess, sys
from pathlib import Path
helper = Path('cache/macos/ok-macos-helper')
try:
    out = subprocess.run([str(helper), 'list'], capture_output=True, text=True, timeout=20).stdout
    windows = json.loads(out or '[]')
except Exception:
    print(0); raise SystemExit
print(sum(1 for item in windows if 'kuro' in str(item.get('bundleIdentifier', '')).lower()))
EOF
)
  if [ "${count:-0}" -gt 0 ]; then
    return 0
  fi
  echo "❌ 现在看不到《鸣潮》窗口。"
  echo "   先把它开起来（GUI 顶栏的「启动游戏(F9)」，或直接双击游戏图标），进到游戏里再重试。"
  echo "   注意：窗口被最小化/移到别的桌面空间时也读不到。"
  read -n 1 -s -r -p "按任意键退出..."
  return 1
}

run_farm() {
  game_window_ready || exit 1
  echo "提示：运行期间游戏必须保持前台；F9 停止/继续，鼠标甩到屏幕左上角可急停。"
  echo "       想中途停止：回到这个终端按 Ctrl+C。"
  echo
  exec "$PY" scripts/macos_dry_run.py --task FarmEchoTask --seconds "$1"
}

choice="${1:-}"
if [ -z "$choice" ]; then
  echo "请选择要做什么（直接回车 = 打开 GUI）："
  echo "  1) 打开 GUI（默认；在界面里点任务开始）"
  echo "  2) 刷 3 遍（约 2-3 分钟，前台运行）"
  echo "  3) 挂机 1 小时（前台运行）"
  echo "  4) 只跑自检，不开 GUI"
  echo "  5) 清理 Dock 里堆积的图标（重启 Dock）"
  echo "  6) 退出"
  echo
  read -r -p "输入编号 [1]: " choice
  choice="${choice:-1}"
fi

case "$choice" in
  2)
    echo
    echo "===================== 刷 3 遍 ====================="
    set_farm_count 3
    run_farm 900
    ;;
  3)
    echo
    echo "===================== 挂机 1 小时 ====================="
    set_farm_count 10000
    run_farm 3600
    ;;
  4)
    echo
    echo "自检完成，未启动 GUI。"
    read -n 1 -s -r -p "按任意键退出..."
    exit 0
    ;;
  5)
    echo "正在重启 Dock（只清图标，不影响任何应用）…"
    killall Dock 2>/dev/null
    sleep 3
    echo "Dock 已重启。"
    exit 0
    ;;
  6)
    echo "已退出。"
    exit 0
    ;;
  *)
    echo "提示：任务运行期间游戏必须保持前台；F9 停止/继续，鼠标甩到屏幕左上角可急停。"
    exec "$PY" main.py
    ;;
esac
