# ok-wuthering-waves（ok-ww）macOS 可用性评估

评估日期：2026-10-03
上游仓库：https://github.com/ok-oldking/ok-wuthering-waves
评估基线：`master` 分支（HEAD `f5f38c8`）

---

## 一、结论

**官方版本不支持 macOS。** ok-ww 是一个纯 Windows 项目，在 macOS 上无法直接运行——不是"安装麻烦"，而是核心交互层依赖 Windows 专有 API，在 macOS 上会直接导入失败。

游戏本体《鸣潮》有官方 Mac 客户端（App Store，要求 macOS 12.0+ / Apple M1 及以上），因此**游戏能玩，但官方自动化工具不能用**。

---

## 二、判定依据

### 1. 依赖层面：存在无法在 macOS 安装的包

`requirements.txt` 中包含以下 Windows 独占依赖：

| 依赖 | 用途 | 平台限制 |
|------|------|----------|
| `pywin32==311` | Win32 API 绑定（窗口、进程、注册表） | 仅 Windows |
| `comtypes==1.4.16` | Windows COM 组件调用 | 仅 Windows |
| `pycaw==20240210` | Windows Core Audio（自动静音） | 仅 Windows |
| `pydirectinput==1.0.4` | DirectInput 键鼠模拟 | 仅 Windows |
| `pysidesix-frameless-window` | Qt 无边框窗口（依赖 win32） | 仅 Windows |

这些包在 macOS 的 pip 环境中无法构建或安装，安装阶段即会中断。

### 2. 配置层面：交互后端被硬编码为 Windows

`config.py` 中存在一个显式的 `'windows'` 配置块，定义了与游戏交互的全部关键参数：

```python
'windows': {  # required when supporting windows game
    'exe': 'Client-Win64-Shipping.exe',
    'hwnd_class': 'UnrealWindow',
    'interaction': 'PostMessage',              # Win32 消息注入，实现后台输入
    'capture_method': ['WGC', 'BitBlt_RenderFull'],  # Windows 图形捕获
    'top_hwnd_class': [re.compile('CAgreementDlg'), 'CefBrowserWindow', ...],
    ...
}
```

- `PostMessage` 是 Win32 专有机制，也是 ok-ww"后台运行"能力的技术基础；
- `WGC`（Windows Graphics Capture）与 `BitBlt` 均为 Windows 截图 API；
- `UnrealWindow` / `Client-Win64-Shipping.exe` 是 Windows 客户端的窗口类与进程名。

此外，`config.py` 通过 `winreg` 读取注册表来定位游戏安装路径（`_find_pc_exe_from_registry`），同样是 Windows 专有逻辑。

### 3. 框架层面：底层框架 ok-script 本身定位为 Windows

ok-ww 基于自研框架 `ok-script`（`ok-script[ocr,qt]>=2.0.8`）。该框架自述为：

> 基于计算机视觉的 Python 自动化框架，面向 **Windows 应用、Windows 游戏**、安卓模拟器和 ADB 设备。

其窗口管理、捕获、输入三个模块均无条件导入 Win32 相关库，不提供 macOS 后端。

### 4. 其他佐证

- README 平台徽章为 `platform-Windows`，安装包为 `ok-ww-win32-China-setup.exe`；
- 疑难解答章节只涉及 Windows Defender、NVIDIA/AMD 显卡滤镜、Intel NPU 驱动；
- 仓库内测试脚本为 `run_tests.ps1`（PowerShell）。

---

## 三、可复用的部分

从代码结构看，约八成的业务逻辑与平台无关，理论上可移植：

- **任务状态机**：`src/task/` 下的日常、刷声骸、自动战斗等业务逻辑；
- **视觉识别**：OpenCV 模板匹配、ONNX/ONNXOCR 文字识别、YOLO 声骸检测；
- **界面层**：PySide6 + PyQt-Fluent-Widgets 构建的 GUI；
- **场景识别**：`src/scene/WWScene.py`。

真正阻塞的是最底层的三件事：**窗口枚举、屏幕捕获、输入注入**。

---

## 四、社区已有的 macOS 方案（均非官方）

### 方案 A：原生 Mac 客户端移植
仓库：`Junsheng-He-Life/ok-wuthering-waves` → `docs/macos-port-plan.md`

- **技术路线**：保留任务层与识别层，为 ok-script 新增 macOS 后端
  - 捕获：ScreenCaptureKit（Swift helper + BGRA 帧流）
  - 输入：Quartz `CGEvent`（**仅前台输入**）
- **完成度**：前台 MVP 后端"可编译、可测试"，但开发者未安装《鸣潮》Mac 客户端，**尚未经过真机验收**
- **明确限制**：
  - 不承诺后台输入（macOS 无 `PostMessage` 等价物）
  - 不承诺最小化挂机
  - 放弃 OpenVINO/NPU，改走 CPU OCR（Apple Silicon 无 NPU 加速路径）
- **定位**：技术可行性验证，非可直接使用的成品

### 方案 B：PlayCover 路线
仓库：`Yuk-0v0/ok-wuthering-waves-macos`（自用）

- **技术路线**：通过 PlayCover 在 Apple Silicon 上运行 iOS 版《鸣潮》，再沿用后台自动化逻辑
- **完成度**：落后上游 353 个提交，最后更新 2026-05，**已明显滞后于游戏版本**
- **风险**：PlayCover 环境的稳定性与游戏反作弊策略存在不确定性

---

## 五、建议

| 目标 | 建议路径 | 说明 |
|------|----------|------|
| 想在 Mac 上直接使用现成工具 | **不可行** | 无任何可用的官方或稳定第三方成品 |
| 想体验自动化功能 | 使用 Windows 机器 / 虚拟机 | 最稳妥，功能完整 |
| 想自己开发 Mac 版 | 以方案 A 的移植文档为起点 | 需自行补完真机验收、打包签名（Developer ID + 公证） |
| 只想玩《鸣潮》 | 直接装 Mac 官方客户端 | 游戏本体支持 macOS 12.0+ / M1+ |

### 若决定自行移植，关键工作量
1. 为 ok-script 实现 macOS 捕获后端（ScreenCaptureKit）与输入后端（CGEvent）；
2. 处理 Retina 缩放下的坐标换算（frame pixel ↔ global point，不可写死 scale=2）；
3. 处理 macOS TCC 权限（屏幕录制 + 辅助功能授权）；
4. 替换 OpenVINO 推理为 CPU 路径，评估 arm64 wheel 可用性；
5. 打包需 Developer ID 签名 + notarization，否则权限与分发都会受阻。

---

## 六、参考

- 项目主页：https://github.com/ok-oldking/ok-wuthering-waves
- 框架 ok-script：https://github.com/ok-oldking/ok-script
- macOS 移植方案：https://github.com/Junsheng-He-Life/ok-wuthering-waves/blob/main/docs/macos-port-plan.md
- PlayCover 分支：https://github.com/Yuk-0v0/ok-wuthering-waves-macos
- Apple ScreenCaptureKit 文档：https://developer.apple.com/documentation/screencapturekit
