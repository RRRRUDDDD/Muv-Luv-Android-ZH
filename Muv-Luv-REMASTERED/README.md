# Muv-Luv REMASTERED Android 简体中文移植工具链

[← 返回总览（Muv-Luv Android ZH）](../README.md)

纯 Python 自动化构建工具链，将 PC 版《Muv-Luv》（**Alternative6筹委会 & 杏爱会** 制作的 `MUV-LUV1.1` 汉化补丁 `cnpack`）的简体中文剧情文本与全套中文界面、贴图、字体移植到 Android 版 **Muv-Luv REMASTERED (`v1.2.43`)** APK 中，并自动完成 ZIP32 4 字节对齐与 v1/v2 签名验证。

> **免责声明**：本仓库仅包含构建脚本、补充校对表与技术文档，不包含任何游戏本体 APK、PC 汉化补丁（`cnpack`）、官方图像、音频或字体等受版权保护的资源。请自行准备合法获取的原版 APK 与 PC 汉化补丁目录。

## 核心特性

- **零第三方 Python 依赖**：仅使用 Python 3.10+ 标准库完成 FPD v2 加密解包/重打包、`EPK\x00` (`.egpack`) 无损读写、`uistring.epk` Blowfish 加解密、`cnpack` Double-Array Trie 解密、SFNT 字体 `cmap` 覆盖率校验与流式 APK 重打包。
- **99.96% 剧情文本精确对齐**：基于 `rugpHook.dll` 同源 `djb2` CP932 哈希（`txt\NN.tbl`）与最长递增子序列（LIS）单调锚点算法，并结合人工校对的补充补丁表 [`scripts/extra_zh_补丁.json`](scripts/extra_zh_补丁.json)，完成全部 **101/101** 个剧情脚本对齐：
  - 剧情正文：**60,251 / 60,274 (99.96%)** 行汉化（其中精确哈希命中 **59,647** 行、补充校对补丁 **604** 行；其余为纯控制符行），自动跳过全年龄版删减桥段，零错行。
  - 说话人名：**181 / 181 (100%)**；剧场模式：**20 / 20 (100%)**。
- **全套 UI 文本与贴图汉化**：
  - **`uistring.epk`**：通过逆向还原的 `purchase::BlowFish` 加解密，完整汉化系统菜单、环境设定、对话框提示及全部 31 首 BGM 曲名，并在保留日语槽位时将英文选项标注为「中国語」。
  - **UI `.webp` 贴图**：同时覆写 `pack00d.bin`（`data/gui/textures/`）与 `pack01d.bin`（`data_spec/gui/textures/` EXTRA 粉红主题、`data_spec02/gui/textures/` UNLIMITED 冰蓝主题）全部三套目录的本地化贴图（保留主标题 Logo 美术原图 `title/01_title_000`，完整覆盖其余 115 组贴图）：包含标题画面全部 11 组按钮、主菜单、存档/读档、履历、CG 鉴赏、音乐鉴赏、剧场模式、通关列表、22 组角色语音开关名牌、触控/键鼠/手柄操作说明、启动免责声明，并以纯 FFmpeg 原位保留立绘与底纹重绘 8 组 CG 鉴赏 Q 版胶囊按钮、23 组通关列表 Q 版结局徽章与 3 组剧场模式开场封面。
- **100% 汉字字形覆盖与精准子集化**：自动检测、嵌入并子集化简体中文字体（Windows 默认选用等线 `Deng.ttf`，精简至 ~1.43 MiB 以减少冷启动 FreeType 解析开销；可通过 `--font` 指定任意 `.ttf`/`.otf`，`--no-font-subset` 嵌入完整字体，或 `--builtin-font` 使用游戏内置 `FOTC-ARDABIAOSONGGBHEAVY.otf`），实时校验全部已用汉字，杜绝缺字与方框。
- **移动端体验优化**：
  - **双重横屏锁定**：同时修补二进制 `AndroidManifest.xml` 与 `libstub.so` 运行时 `setRequestedOrientation` 调用点（默认 `sensorLandscape`）。
  - **极速冷启动与全程纯黑防闪白**：切换 `Theme.Black.NoTitleBar.Fullscreen` 并应用 ARM64 符号锚定补丁（跳过片头白屏与 Logo 视频、跳过 17.9 MiB Switch 震动表、跳过在线补丁/账户/计费查询与启动菜单、缩短标题淡入至 `0.125s`，可通过 `--keep-boot-logos` 恢复）。
  - **隐藏无效云存档图标**：默认在 `libnative-activity.so` 中隐藏标题画面不可用的云存档按钮并禁用其点击回调（可通过 `--keep-cloud-icon` 保留）。
  - **画面外纯黑省电显示**：默认隐藏游戏画面及 CG 鉴赏画面外的装饰性填充背景，使非 16:9 / 4:3 屏幕边缘呈现纯黑（OLED 省电、减少干扰，可通过 `--keep-screen-bg` 恢复原版填充背景）。
  - **大体积 APK (>2 GiB) 流式重打包**：规避 Python `zipfile` 2 GiB ZIP64 限制，全程流式拷贝 2.74 GB 资源，自动执行 `zipalign -p -f 4` 与 `apksigner` v1/v2 签名校验。

## 环境要求

- **Python 3.10+**（无需安装任何第三方 pip 包）
- **FFmpeg**（需在 `PATH` 中可用，并包含 `drawtext` 滤镜与 `libwebp` 编码器，用于渲染汉化 UI `.webp` 贴图）
- **Android SDK Build-Tools**（提供 `zipalign` 与 `apksigner`，脚本会自动从 `PATH`、`ANDROID_HOME`、`ANDROID_SDK_ROOT` 或默认 SDK 路径查找）
- **JDK 17+**（提供 `keytool`，首次构建时自动生成自签名测试密钥库；若通过 `--keystore` 指定已有密钥库则无需 `keytool`）

## 快速开始

将原版 APK 与 PC 汉化补丁目录（包含 `cnpack`）放在本子目录或任意路径，在 `Muv-Luv-REMASTERED/` 目录下运行：

**Windows (CMD)：**

```cmd
cd Muv-Luv-REMASTERED
python -m scripts.build_zh_apk ^
    --apk "Muv-Luv-REMASTERED-v1.2.43-full.apk" ^
    --cn-patch "MUV-LUV1.1" ^
    --output "build/Muv-Luv-REMASTERED-v1.2.43-zh.apk"
```

**Linux / macOS / Git Bash：**

```bash
cd Muv-Luv-REMASTERED
python3 -m scripts.build_zh_apk \
    --apk "Muv-Luv-REMASTERED-v1.2.43-full.apk" \
    --cn-patch "MUV-LUV1.1" \
    --font "/path/to/NotoSansSC-Regular.ttf" \
    --output "build/Muv-Luv-REMASTERED-v1.2.43-zh.apk"
```

构建完成后，生成的已签名 APK 位于 `--output` 指定路径，详细脚本匹配统计保存在 `build/work/match_report.json`。

### 命令行参数

| 参数 | 说明 | 默认值 |
| --- | --- | --- |
| `--apk` | 原版 Android APK 路径（必填） | — |
| `--cn-patch` | PC 汉化补丁目录（`MUV-LUV1.1`）或 `cnpack` 文件路径（必填） | — |
| `--output` | 输出已签名中文 APK 路径（必填） | — |
| `--target-lang` | 替换游戏内语言槽位：`en`（替换英文为简中，保留原版日语）、`both`（日中英均显示简中）、`jp`（仅替换日文） | `en` |
| `--font` | 指定自定义 `.ttf` / `.otf` 简体中文字体路径 | 自动检测系统字体 |
| `--builtin-font` | 不嵌入外部字体，仅将 `Font.cfg` 重定向至游戏内置 `FOTC-ARDABIAOSONGGBHEAVY.otf` | 关闭 |
| `--orientation` | 屏幕方向锁定：`sensorLandscape`、`landscape`、`userLandscape`、`unspecified` | `sensorLandscape` |
| `--official-url` | 覆盖标题画面外链地址并将按钮文字设为「项目主页」（传入空字符串 `""` 保留原链接与「官方网站」文字） | `https://github.com/RRRRUDDDD/Muv-Luv-Android-ZH` |
| `--version-text` | 覆盖标题画面右下角版本文字（传入空字符串 `""` 保留原文字） | `Ver 1.2.43 汉化移植 v1.1.0` |
| `--version-code` | 覆盖 `AndroidManifest.xml` 中的 `android:versionCode` 并同步写入 `files/obb/check<versionCode>.txt`，确保覆盖安装时 `DataExtractor` 自动重新解压 `pack*.bin` | 根据 `--version-text` 自动递增 |
| `--keep-cloud-icon` | 保留标题画面云存档图标（默认隐藏） | 关闭 |
| `--keep-screen-bg` | 保留游戏画面及 CG 鉴赏画面外的背景填充（默认纯黑不显示） | 关闭 |
| `--keep-boot-logos` | 保留片头 Logo 视频与启动等待画面（默认开启极速冷启动并防闪白） | 关闭 |
| `--no-font-subset` | 嵌入完整系统字体不进行子集化（默认仅保留全游戏实需字符集） | 关闭 |
| `--keep-apkvision` | 保留 `libstub.so` 与 `classes2.dex` 中的 ApkVision 弹窗挂钩（默认自动幂等剥离） | 关闭 |
| `--keystore` | 指定签名密钥库（`.keystore` / `.jks`） | `build/work/muvluv_zh.keystore` |
| `--key-alias` | 签名密钥别名 | `muvluvzh` |
| `--key-pass` | 签名密钥库与密钥密码 | `muvluvzh` |
| `--work-dir` | 中间构建产物与 `match_report.json` 输出目录 | `build/work` |
| `--keep-temp` | 保留中间临时文件（`pack00m.bin`、`pack00d.bin` 等）以便调试 | 关闭 |

## 项目结构

```text
.
├── scripts/
│   ├── __init__.py
│   ├── build_zh_apk.py       # 一键端到端构建 CLI 入口
│   ├── fpd_pack.py           # Fuzz/Smash FPD v2 档案解析、密钥流派生与流式重打包
│   ├── egpack.py             # EPK\x00 (.egpack) 本地化表无损解析与序列化
│   ├── cnpack.py             # PC 汉化补丁 cnpack Double-Array Trie 解包与解密
│   ├── script_matcher.py     # 哈希锚点 + LIS 单调对齐、补充补丁合并与控制符清洗
│   ├── extra_zh_补丁.json     # 全年龄改写/缺失桥段的 604 条校对补充中文翻译
│   ├── uistring_patcher.py   # uistring.epk 自定义 Blowfish 加解密与 UI/BGM 汉化
│   ├── ui_texture_patcher.py # 基于 FFmpeg 的三路径双主题 UI .webp 贴图重绘与立绘原位替换
│   ├── font_patcher.py       # SFNT cmap 字形覆盖率校验、精准子集化与 Font.cfg / Font_en.cfg 补丁
│   └── apk_patcher.py        # 流式 APK 重打包、横屏锁定、极速冷启动、云图标隐藏、zipalign 与签名封装
├── docs/
│   └── TECHNICAL.md          # 底层格式逆向分析与实现技术文档
├── requirements.txt
├── .gitignore
└── README.md
```

详细逆向细节与格式规范请参阅 [`docs/TECHNICAL.md`](docs/TECHNICAL.md)。

## 致谢

- 感谢 **Alternative6筹委会 & 杏爱会** 制作并发布 PC 版《Muv-Luv》简体中文汉化补丁（`MUV-LUV1.1`）。
