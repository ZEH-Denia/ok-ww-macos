#!/bin/bash
# 把 OK-WW 安装到一个“纯英文无空格”的目录（官方要求），并生成双击启动器。
#
#   bash scripts/install_macos.sh                 # 默认安装到 ~/Desktop/okww-mac
#   bash scripts/install_macos.sh ~/ok-ww-mac     # 指定目录
#   bash scripts/install_macos.sh --with-venv     # 额外复制一份独立 venv（约 1.5G，脱离源目录）
#
# 安装内容：ok-script/ + ok-ww/ 的当前工作树（含本地 macOS 改动）、预编译的
# Swift 辅助程序、启动器。默认用软链接指向源工作区的 .venv（不占额外空间）；
# 加 --with-venv 则复制一份独立 venv，之后可以删除源目录。

set -euo pipefail

WITH_VENV=0
ARGS=()
for arg in "$@"; do
  case "$arg" in
    --with-venv) WITH_VENV=1 ;;
    *) ARGS+=("$arg") ;;
  esac
done

SOURCE_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"   # 仓库根目录（含 ok-script/ ok-ww/）
TARGET="${ARGS[0]:-$HOME/Desktop/okww-mac}"

if [ ! -d "$SOURCE_ROOT/ok-ww" ] || [ ! -d "$SOURCE_ROOT/ok-script" ]; then
  echo "❌ 找不到 ok-ww / ok-script，请从仓库的 ok-ww/scripts/ 目录运行本脚本" >&2
  exit 1
fi

PY="${OKWW_PYTHON:-}"
if [ -z "$PY" ]; then
  for candidate in "$SOURCE_ROOT/.venv/bin/python" "$SOURCE_ROOT/../.venv/bin/python"; do
    if [ -x "$candidate" ]; then PY="$candidate"; break; fi
  done
fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
  echo "❌ 找不到 .venv/bin/python。请先按 README 建好虚拟环境。" >&2
  exit 1
fi
PY="$(cd "$(dirname "$PY")" && pwd)/$(basename "$PY")"
SOURCE_VENV="$(cd "$(dirname "$PY")/.." && pwd)"

case "$TARGET" in
  *[!\ -~]*) echo "⚠️  目标目录含非 ASCII 字符：$TARGET —— OK-WW 官方要求英文目录" ;;
esac

echo "源目录  : $SOURCE_ROOT"
echo "安装到  : $TARGET"
echo "解释器  : $PY"
echo

mkdir -p "$TARGET"

RSYNC_EXCLUDES=(
  --exclude '.git/' --exclude '__pycache__/' --exclude '*.pyc'
  --exclude 'logs/' --exclude 'screenshots/' --exclude 'cache/onnxruntime/'
  # cache/macos/ holds the compiled helper and its swift-module-cache. The .pcm files
  # bake in the absolute module-cache path, so syncing them makes the FIRST helper
  # build in the target tree fail with "missing required module 'SwiftShims'" (and the
  # binary is best rebuilt per tree anyway).
  --exclude 'cache/macos/'
  --exclude 'tests/images/' --exclude '.venv/' --exclude 'configs/'
)

echo "→ 同步 ok-script"
rsync -a --delete "${RSYNC_EXCLUDES[@]}" "$SOURCE_ROOT/ok-script/" "$TARGET/ok-script/"

echo "→ 同步 ok-ww"
rsync -a --delete "${RSYNC_EXCLUDES[@]}" "$SOURCE_ROOT/ok-ww/" "$TARGET/ok-ww/"

echo "→ 安装启动器"
cp "$SOURCE_ROOT/启动 OKWW.command" "$TARGET/启动 OKWW.command" 2>/dev/null || \
  cp "$SOURCE_ROOT/ok-ww/scripts/launch_okww.command" "$TARGET/启动 OKWW.command"
chmod +x "$TARGET/启动 OKWW.command"

echo "→ 准备 Python 环境"
if [ "$WITH_VENV" -eq 1 ]; then
  rm -rf "$TARGET/.venv"
  cp -a "$SOURCE_VENV" "$TARGET/.venv"
  PY="$TARGET/.venv/bin/python"
else
  # 软链接而不是复制：路径里的空格/中文都不会被打进任何配置
  ln -sfn "$SOURCE_VENV" "$TARGET/.venv"
fi
cat > "$TARGET/.okww-env" <<EOF
# 由 install_macos.sh 生成：本安装使用的 Python 解释器
# 路径可能含空格，赋值必须带引号，否则 source 会被拆词
OKWW_PYTHON="$PY"
EOF

echo "→ 预编译 Swift 辅助程序"
mkdir -p "$TARGET/ok-ww/cache/macos"
if [ -x "$SOURCE_ROOT/ok-ww/cache/macos/ok-macos-helper" ]; then
  cp "$SOURCE_ROOT/ok-ww/cache/macos/ok-macos-helper" "$TARGET/ok-ww/cache/macos/ok-macos-helper"
else
  ( cd "$TARGET/ok-ww" && PYTHONPATH="$TARGET/ok-script:$TARGET/ok-ww" "$PY" - <<'PY' )
from ok.platform.macos.helper import MacOSHelper
print("helper:", MacOSHelper().executable)
PY
fi

echo "→ 首次自检"
( cd "$TARGET/ok-ww" && PYTHONPATH="$TARGET/ok-script:$TARGET/ok-ww" "$PY" scripts/macos_doctor.py ) || true

cat <<EOF

安装完成：$TARGET
双击启动：$TARGET/启动 OKWW.command

后续更新代码后，重新运行本脚本即可（rsync 会覆盖 ok-script / ok-ww）。
EOF
