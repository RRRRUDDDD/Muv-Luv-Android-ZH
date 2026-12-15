# Muv-Luv Alternative REMASTERED Android 简体中文移植工具链

[← 返回总览（Muv-Luv Android ZH）](../README.md)

纯 Python 自动化构建工具链，将 PC 版《Muv-Luv Alternative》（**Alternative6筹委会 & 杏爱会** 制作的 `MUV-LUV Alternative_1.8汉化补丁` 的 `cnpack`）的简体中文剧情文本与全套中文界面、贴图、字体移植到 Android 版 **Muv-Luv Alternative REMASTERED (`v1.2.43`)** APK 中，并自动完成 ZIP32 4 字节对齐与 v1/v2 签名验证。

> **免责声明**：本仓库仅包含构建脚本、补充校对表与技术文档，不包含任何游戏本体 APK、PC 汉化补丁（`cnpack`）、官方图像、音频或字体等受版权保护的资源。请自行准备合法获取的原版 APK 与 PC 汉化补丁。

## 核心特性

- **零第三方 Python 依赖**：仅使用 Python 3.10+ 标准库完成 FPD v2 加密解包/重打包、`EPK\x00` (`.egpack`) 无损读写（含小数组标签 `0xC0..0xCF`）、`uistring.epk` Blowfish 加解密、`cnpack` Double-Array Trie 解密、SFNT 字体子集化与 `cmap` 覆盖率校验以及流式 APK 重打包。
- **100% 剧情非控制行精确对齐**：基于 `rugpHook.dll` 同源 `djb2` CP932 哈希（`txt\NN.tbl`）与最长递增子序列（LIS）单调锚点算法，修复 PC `txt\48.txt` / `txt\58.txt` 孤立换行符引起的行号偏移，并结合人工校对的补充补丁表 [`scripts/extra_zh_补丁.json`](scripts/extra_zh_补丁.json)，完成全部 **76/76** 个主线剧情脚本对齐：
  - 剧情正文：**53,480 / 53,580 (99.81%)** 行汉化（全部非控制行 **100%** 覆盖；其中精确哈希命中 **53,204** 行、补充校对补丁 **276** 行，其余 100 行为纯 `\f` / `\f\n` 控制行），零错行、零缺陷校验通过。
  - 说话人名：**337 / 337 (100%)** 完整汉化，与 PC 1.8 版译名高度一致。
- **全套 UI 文本与双路径贴图汉化**：
  - **`uistring.epk`**：逆向定位 Alternative 版 `purchase::BlowFish` 初始表（`0x37F1314`），完整汉化全部 **286 / 286 (100%)** 条系统菜单、环境设定、章节标题、篇章名与存档日期标题，并在默认 `--target-lang en` 模式下将日语表的英文选项标注为「中国語」。
  - **UI `.webp` 贴图**：同时覆写 `pack.bin` 内 `data/gui/textures/` 与 `data_spec/gui/textures/` 两套目录的本地化贴图（含标题画面全部 11 组按钮、章节选择、主菜单、存档/读档、履历、CG 鉴赏、31 组角色语音开关名牌、触控/键鼠/手柄操作说明与启动免责声明）。
- **100% 汉字字形覆盖与精准子集化**：自动嵌入并子集化简体中文字体（Windows 默认选用等线 `Deng.ttf`，由 15.6 MiB 精简至 1.36 MiB），实时校验全部 2,974 个已用汉字（100% 覆盖），大幅减少冷启动字体加载开销。
- **移动端体验优化**：
  - **双重横屏锁定**：同时修补二进制 `AndroidManifest.xml` 与 `libstub.so` 运行时 `setRequestedOrientation` 调用点（默认 `sensorLandscape`）。
  - **极速冷启动与全程纯黑防闪白**：切换 `Theme.Black.NoTitleBar.Fullscreen` 并应用 8 处 ARM64 符号锚定补丁（跳过片头白屏与 Logo 视频、跳过 17.9 MiB Switch 震动表、跳过在线补丁/账户/计费查询并加固 `PurchaseManager` 空指针访问、跳过启动菜单、缩短标题淡入至 `0.125s`）。
  - **隐藏无效云存档图标与画面外纯黑省电显示**：默认隐藏标题画面不可用的云存档按钮，并隐藏游戏画面及 CG 鉴赏画面（`data/` 与 `data_spec/` 四份 `.gut`）外的装饰性背景。
  - **大体积 APK (>2 GiB) 流式重打包**：突破 Python `zipfile` 2 GiB ZIP64 限制，全程流式拷贝 2.5+ GiB 资源并自动完成 `zipalign -p -f 4` 与 `apksigner` v1/v2 签名校验。

## 环境要求

- **Python 3.10+**（无需安装任何第三方 pip 包）
- **FFmpeg**（需在 `PATH` 中可用，并包含 `drawtext` 滤镜与 `libwebp` 编码器）
- **Android SDK Build-Tools**（提供 `zipalign` 与 `apksigner`）
- **JDK 17+**（提供 `keytool`，首次构建自动生成测试密钥库）
- **7-Zip / NanaZip**（首次从 NSIS `setup.exe` 解包提取 `cnpack` 时使用）

## 快速开始

先将 PC 补丁 `setup.exe` 解包获取 `cnpack`（如 `7z x setup.exe -oextracted`），然后在 `Muv-Luv-Alternative-REMASTERED/` 目录下运行：

**Windows (CMD)：**

```cmd
cd Muv-Luv-Alternative-REMASTERED
python -m scripts.build_zh_apk ^
    --apk "Muv-Luv-Alternative-REMASTERED-v1.2.43-full.apk" ^
    --cn-patch "MUV-LUV Alternative_1.8汉化补丁/extracted" ^
    --output "build/Muv-Luv-Alternative-REMASTERED-v1.2.43-zh.apk"
```

**Linux / macOS / Git Bash：**

```bash
cd Muv-Luv-Alternative-REMASTERED
python3 -m scripts.build_zh_apk \
    --apk "Muv-Luv-Alternative-REMASTERED-v1.2.43-full.apk" \
    --cn-patch "MUV-LUV Alternative_1.8汉化补丁/extracted" \
    --font "/path/to/NotoSansSC-Regular.ttf" \
    --output "build/Muv-Luv-Alternative-REMASTERED-v1.2.43-zh.apk"
```

构建完成后，已签名的中文 APK 位于 `--output` 指定路径，详细脚本匹配统计保存在 `build/work/match_report.json`。

### 命令行参数

| 参数 | 说明 | 默认值 |
| --- | --- | --- |
| `--apk` | 原版 Android APK 路径（必填） | — |
| `--cn-patch` | 解包后的 PC 汉化补丁目录（或 `cnpack` 文件路径，必填） | — |
| `--output` | 输出已签名中文 APK 路径（必填） | — |
| `--target-lang` | 替换游戏内语言槽位：`en`（替换英文为简中，保留日语）、`both`、`jp` | `en` |
| `--font` | 指定自定义 `.ttf` / `.otf` 简体中文字体路径 | 自动检测系统字体 |
| `--builtin-font` | 使用游戏内置 `FOTC-ARDABIAOSONGGBHEAVY.otf` | 关闭 |
| `--orientation` | 屏幕方向锁定：`sensorLandscape`、`landscape`、`userLandscape`、`unspecified` | `sensorLandscape` |
| `--official-url` | 覆盖标题画面外链地址并将按钮文字设为「项目主页」（传空字符串 `""` 保留原链接与「官方网站」文字） | `https://github.com/RRRRUDDDD/Muv-Luv-Android-ZH` |
| `--version-text` | 覆盖标题画面右下角版本文字（传空字符串 `""` 保留原文字） | `Ver 1.2.43 汉化移植 v1.1.0` |
| `--version-code` | 覆盖 `AndroidManifest.xml` 中的 `android:versionCode` 并同步写入 `files/obb/check<versionCode>.txt`，确保覆盖安装时 `DataExtractor` 自动重新解压 `pack*.bin` | 根据 `--version-text` 自动递增 |
| `--keep-cloud-icon` | 保留标题画面云存档图标 | 关闭 |
| `--keep-screen-bg` | 保留画面外装饰背景填充 | 关闭 |
| `--keep-boot-logos` | 保留片头 Logo 与启动等待画面 | 关闭 |
| `--no-font-subset` | 嵌入完整字体不子集化 | 关闭 |
| `--keep-apkvision` | 保留 ApkVision 弹窗钩子（默认自动幂等剥离） | 关闭 |
| `--keystore` | 指定签名密钥库（`.keystore` / `.jks`） | `build/work/muvluv_zh.keystore` |
| `--key-alias` | 签名密钥别名 | `muvluvzh` |
| `--key-pass` | 签名密钥库与密钥密码 | `muvluvzh` |
| `--work-dir` | 中间产物与 `match_report.json` 输出目录 | `build/work` |
| `--keep-temp` | 保留中间临时文件以便调试 | 关闭 |

## 项目结构

```text
.
├── scripts/
│   ├── __init__.py
│   ├── build_zh_apk.py       # 一键端到端构建 CLI 入口
│   ├── fpd_pack.py           # Fuzz/Smash FPD v2 档案解析、密钥流派生与流式重打包
│   ├── egpack.py             # EPK\x00 (.egpack) 无损解析与序列化（支持 0xC0..0xCF 短数组标签）
│   ├── cnpack.py             # PC 汉化补丁 cnpack Double-Array Trie 解包与 CRLF 严格分行
│   ├── script_matcher.py     # 哈希锚点 + LIS 单调对齐、补充补丁合并与文本校验
│   ├── extra_zh_补丁.json     # 新增字幕与全年龄改写的 276 条校对补充中文翻译
│   ├── uistring_patcher.py   # uistring.epk Blowfish 加解密与 286 条界面/篇章/章节汉化
│   ├── ui_texture_patcher.py # 基于 FFmpeg 的双路径 UI .webp 贴图原尺寸重绘
│   ├── font_patcher.py       # SFNT cmap 字形覆盖率校验、精准子集化与 Font.cfg / Font_en.cfg 补丁
│   └── apk_patcher.py        # 流式 APK 重打包、横屏锁定、极速冷启动、ApkVision 剥离与签名封装
├── docs/
│   └── TECHNICAL.md          # 底层格式分析及与前作的差异技术文档
├── requirements.txt
├── .gitignore
└── README.md
```

详细逆向细节及与前作的差异请参阅 [`docs/TECHNICAL.md`](docs/TECHNICAL.md)。

## 致谢

- 感谢 **Alternative6筹委会 & 杏爱会** 制作并发布 PC 版《Muv-Luv Alternative》简体中文汉化补丁（`MUV-LUV Alternative_1.8汉化补丁`）。
