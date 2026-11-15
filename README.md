# ok-ww-macos

**OK-WW（鸣潮自动化工具）的 macOS 原生移植工程** — 移植文档、一键启动器、自检工具，以及 `ok-script` / `ok-ww` 两侧 macOS 适配源码与补丁。

> 上游是纯 Windows 项目（`pywin32` / `PostMessage` / `WGC` / DX11）。本仓库记录把它搬到 macOS 的全部改动：ScreenCaptureKit 抓帧、CGEvent 输入、16:9 画布映射、CoreML 推理、F9 全局急停。

- 上游框架：[ok-oldking/ok-script](https://github.com/ok-oldking/ok-script)
- 上游应用：[ok-oldking/ok-wuthering-waves](https://github.com/ok-oldking/ok-wuthering-waves)
- 参考实现：[hjs12345678900/ok-script](https://github.com/hjs12345678900/ok-script) 的 `agent/macos-support` 分支（见 `ref-ok-script/`）

---

## 仓库结构

| 路径 | 内容 |
|---|---|
| `ok-ww/` | 应用层源码树（分支状态：`macos-native`，含 48 个 macOS 提交后的快照） |
| `ok-script/` | 框架层源码树（含 35 个 macOS 提交后的快照） |
| `ok-ww/docs/macos/` | 使用说明、故障排查、真机验证截图 |
| `启动 OKWW.command` | 双击启动器：定位仓库 → 自检 → 拉起 GUI（路径含中文/空格时自动转安装版） |
| `ok-ww/scripts/macos_doctor.py` | 8 组自检（权限 / 窗口 / 抓帧 / 画布 / 输入 / 性能），退出码可直接门控启动 |
| `ok-ww/scripts/macos_device_check.py` | 无需权限的链路检查：`--tasks` 验证任务能否全部导入 |
| `ok-ww/scripts/install_macos.sh` | 安装器，`--with-venv` 可装到纯英文路径并脱离源码目录运行 |
| `ref-ok-script/` `ref-ok-ww/` | 参考实现的源码副本（第三方，AGPL-3.0） |
| `patches/` | 移植提交的**纯文本**补丁序列（`ok-ww` 48 个、`ok-script` 35 个） |
| `configs/` `tools/` | 抓帧性能探针、设备配置样例 |
| `*.md` | 可用性评估、替代方案调研、移植进度报告（按日期） |

## 快速开始

```bash
# 1. 依赖（Python 3.11+，OCR / onnxruntime 会按需安装）
cd ok-ww && pip install -r requirements.txt

# 2. 自检：先跑到全绿，再启动
python scripts/macos_doctor.py

# 3. 启动
./"启动 OKWW.command"      # 或 python main.py
```

**路径要求**：ok-ww 上游要求安装目录为纯英文无空格。若本仓库位于含中文的路径（如本目录），启动器会自动改用安装版目录（默认 `~/Desktop/okww-mac`），并先同步代码过去。

**首次运行需要授予的权限**（缺一即抓不到画面或点不动）：

| 权限 | 用途 |
|---|---|
| 屏幕录制 | ScreenCaptureKit 抓游戏窗口 |
| 辅助功能 | CGEvent 点击 / 按键 / 滚轮 |
| 输入监控 | F9 全局热键（缺失自动降级，不影响其他功能） |

## 移植完成度

状态：**P0 / P1 / P3 / P4 / P6 / P7 已完成并验证；P2 实机验收、P5 刷声骸闭环待实机操作后继续**。
细节见 [移植进度-2026-10-04.md](移植进度-2026-10-04.md)（以代码实测为准）。

已落地的关键技术点：

- **抓帧**：ScreenCaptureKit 优先，Quartz 兜底；窗口失效自动重选，空白帧检测，抓帧缩放参数降 4 倍开销
- **画布映射**：`auto / none / crop_bars / pad_16_9`，连续 3 帧投票后锁定决策，点击坐标做逆变换
  （裁切 / 补边时点击仍落在正确位置，单测覆盖）
- **输入**：`win32api` → `ok.util.window`；非前台自动抢焦点（2 秒节流）；粘贴代替逐字输入
- **性能**：YOLO 声骸检测走 CoreML（39.8ms → 20.3ms/帧），中文 OCR 约 40ms/次
- **急停**：F9 全局热键 + 鼠标移至左上角（零额外权限、一次性、不误触发重启）

## 关于历史与补丁

本仓库是**源码快照**，`ok-ww/` 与 `ok-script/` 的原 git 历史未随仓库推送（原克隆指向 `ok-oldking/*` 上游）。移植历史以两种形式保留：

1. **`patches/`** — 相对上游 `origin/master` 的提交序列，可完整重放：
   ```bash
   git clone https://github.com/ok-oldking/ok-script.git
   cd ok-script && git checkout -b macos && git am /path/to/patches/ok-script/*.patch
   ```
2. **`.git-history-backup/*.bundle`** — 只在本机（已 gitignore），包含完整历史，可直接克隆恢复：
   ```bash
   git clone ok-ww.bundle ok-ww        # 恢复带历史的仓库
   git clone ok-script.bundle ok-script
   ```

补丁不含二进制资产（`--no-binary`），图片/二进制文件以快照为准。

## 许可与免责

- 上游 `ok-script`、`ok-ww` 均为 **AGPL-3.0**（见 `ok-script/LICENSE.txt`、`ok-ww/LICENSE.txt`）。本仓库是它们的衍生作品，同样以 **AGPL-3.0** 分发；分发二进制时须提供对应源码。
- `ref-ok-script/`、`ref-ok-ww/` 为第三方仓库副本，版权归原作者，仅作参考归档。
- 本项目仅用于**学习 macOS 图形捕获、输入模拟与自动化框架移植**。游戏自动化可能违反游戏用户协议并导致封号；使用风险自负，请勿用于商业或代练用途。
