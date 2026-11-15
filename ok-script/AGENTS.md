# AI Coding Instructions

## Python Environment

When running Python commands in this repository, prefer the repository virtual environment if it exists.

On Windows PowerShell, use:

```powershell
$py = if (Test-Path .\.venv\Scripts\python.exe) { ".\.venv\Scripts\python.exe" } else { "python" }
& $py -m pytest
```

For direct scripts, use `& $py path\to\script.py`. For package tooling, use `& $py -m pip`, `& $py -m pytest`, and `& $py -m py_compile`.

Do not use the global `python` when `.\.venv\Scripts\python.exe` exists, unless the user explicitly asks for the global interpreter.

## macOS：抢前台只能用这一条路（必须遵守）

**禁止**用 `osascript -e 'tell application "System Events" ...'`（或任何 System Events 调用）
去把游戏/窗口切到前台。原因：每一次调用都会让 LaunchServices 启动一次 System Events 进程，
**每个这样的进程都会在用户 Dock 里留下一个"孤儿图块"**（实测 10 次调用 → 10 个图块，
会把 Dock 里真正的图标挤到最小尺寸）。用户会直接看到，属于明显的破坏性副作用。

正确做法（按顺序尝试，全部不产生图块）：

1. `ok-macos-helper activate <pid>`
   —— 直接调用 `NSRunningApplication.activate(options:)`，见 `ok/platform/macos/native_helper.swift`。
2. `open -b <bundle id>`（例如 `com.kurogame.mingchao`）
   —— 走 LaunchServices 激活已注册的应用，不会新增图块。
3. 兜底：**直接点窗口标题栏**（鼠标事件进窗口服务器，本身就会把窗口带到前台）。
   对没有 bundle 的 Qt/Python 窗口（例如 OK-WW 自己的 GUI）这是唯一有效的办法。

如果发现 Dock 里已经堆了幽灵图块，用 `killall Dock` 清理（Dock 会自动重启，不影响任何应用）。
参考实现：`ok-ww/scripts/macos_gui_click.py` 的 `activate_app()`。
