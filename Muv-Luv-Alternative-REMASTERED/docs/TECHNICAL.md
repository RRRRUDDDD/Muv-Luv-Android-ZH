# 技术文档（Muv-Luv Alternative REMASTERED Android 汉化逆向与实现）

本文档记录 Android 版 **Muv-Luv Alternative REMASTERED (`v1.2.43`)** 与 PC 汉化补丁 **`MUV-LUV Alternative_1.8汉化补丁`** 的底层格式分析，以及相对前作 `Muv-Luv REMASTERED` 的关键结构差异。

## 1. Android APK 资源结构（与前作对比）

原版 APK（约 2.45 GiB）同样采用 Fuzz/Smash C++/Vulkan 引擎（`lib/arm64-v8a/libnative-activity.so`，保留完整符号表），但资产包命名与排布与前作存在以下差异：

| APK 内路径 | 大小 | 内含核心文件与差异 |
| --- | --- | --- |
| `assets/assetpack1` | ~1.95 GiB | `files/obb/pack.bin`（前作为 `pack00d.bin`；FPD v2，59,115 个条目，同时包含 `data/gui/textures/`、`data_spec/gui/textures/`、`data_spec/config.json`、四份 `cgviewer_{h,v}.gut`、`Font.cfg`、`Font_en.cfg` 与内置字体） |
| `assets/assetpack2` | ~432 MiB | 仅含 `files/obb/pack00m.bin`（无 `pack01d.bin`；FPD v2，41,470 个条目：79 个 `.egpack`、165 个剧情 `.xml`、8 个 `uistring.epk`） |
| `lib/arm64-v8a/libnative-activity.so` | 56.0 MiB | FPD 初始混淆表与盐值与前作一致；`purchase::BlowFish` 初始表位于偏移 **`0x37F1314`**（前作为 `0x37CF2F4`，5,120 字节内容完全一致） |

## 2. `.egpack` 与 `cnpack` 关键适配点

1. **小数组标签 `0xC0..0xCF`**：`99Dummy2.egpack` 仅含 1 行记录，其数组长度使用内联短标签 `0xC1`（`0xC0 | 1`）而非 `0xA7 0x01`。`egpack.py` 新增 `0xC0..0xCF` 解析与无损回写，实现全部 79 个 `.egpack` 字节级往返一致。
2. **PC `cnpack` CRLF 严格分行**：PC 1.8 汉化补丁通过 NSIS 安装包分发，解包后得到同源 Double-Array Trie 档案 `cnpack`（163 个文件：`txt\00..76.{txt,tbl}` 等）。其中 `txt\48.txt` 与 `txt\58.txt` 内含有孤立 `\n` 字符，若使用 Python `str.splitlines()` 会导致两节各多出 1 行、后续文本整体错位。`cnpack.py` 改用严格按 `b"\r\n"` 分行并剔除行内孤立 `\r`/`\n`，使全部 77 组 `.txt`/`.tbl` 记录数 100% 精确一致。
3. **REMASTERED 新增字幕与全年龄改写**：全部 76 个主线脚本精确哈希命中 **53,204** 行；剩余 276 行非控制文本（PS3/REMASTERED 新增的悠阳全国演说字幕、XM3 演习与甲21号/樱花作战无线电字幕、纯夏告白全年龄改写以及尾声教室彩蛋剧情）由 [`scripts/extra_zh_补丁.json`](../scripts/extra_zh_补丁.json) 按行 ID 精确补全，外加 28 处 PC 原文引号/换行笔误修正，最终在全部 53,480 条非控制行上实现 **100%** 覆盖与零缺陷校验通过。

## 3. `uistring.epk` 与双路径 UI `.webp` 贴图

- **`uistring.epk`**：Alternative 版扩展至 288 行（286 条非空文本），除通用菜单与设定外，新增全部 13 个篇章标题（`msg_ep00`..`msg_ep99`）、104 个章节标题（`msg_epXXcpYY`）以及 85 条存档槽位日期/剧情标题（`game/scr/*.xml`）。
- **双路径 UI 贴图**：Alternative 在 `root/assets/data_spec/gui/textures/` 下额外覆写了 90 组本地化贴图（保留 `title/01_title_000` 主标题 Logo 美术原图，重绘其余 89 组含 11 组标题按钮、章节选择标题、主菜单第 5 按钮及 31 组角色语音开关名牌），`ui_texture_patcher.py` 会按各目录各自的原始像素尺寸分别渲染，确保无拉伸错位。

## 4. 二进制补丁与 ApkVision 幂等处理

- `libnative-activity.so` 内的 Android 14/15 ARM64 PAC 栈回溯防闪退（3 处：桩化 `eg::egDebugging::backtrace`、`egCaptureBacktrace` 与静态链接的 `_Unwind_Backtrace`）、云存档图标隐藏（4 处）、画面外纯黑（1 处）及极速冷启动/防闪白（8 处，含 `PurchaseManager::getItemPackBoughtFlag` 固定返回 `1` 防空指针加固）均通过 ELF `.dynsym` / `.rela.plt` 符号动态锚定，100% 兼容 Alternative v1.2.43。
- `libstub.so` 的 ApkVision 弹窗去钩偏移在 Alternative v1.2.43 中位于 `0x916F8`、`0x93648`、`0x9481C`（相对前作整体前移 `0x50` 字节）；`patch_apkvision_libstub` 与 `patch_apkvision_dex` 均具备幂等检测，可安全作用于原版或已去壳 APK。
