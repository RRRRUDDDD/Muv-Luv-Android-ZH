# 技术文档（Muv-Luv REMASTERED Android 汉化逆向与实现）

本文档记录 Android 版 **Muv-Luv REMASTERED (`v1.2.43`)** 与 PC 汉化补丁 **`MUV-LUV1.1`** 的底层格式逆向分析与移植实现细节。

## 1. Android APK 资源结构

原版 APK（约 2.74 GB）采用 Fuzz/Smash C++/Vulkan 引擎（`lib/arm64-v8a/libnative-activity.so`，保留完整符号表），核心游戏资产封装在两个未压缩（`ZIP_STORED`）的内嵌 ZIP 资源包中：

| APK 内路径 | 大小 | 内含核心文件 |
| --- | --- | --- |
| `assets/assetpack1` | ~2.07 GB | `files/obb/pack00d.bin`（FPD v2，34,179 个条目：图像、UI `.webp` 贴图、音频、8 个 `.otf` 字体、`Font.cfg`、`Font_en.cfg`） |
| `assets/assetpack2` | ~593 MB | `files/obb/pack00m.bin`（FPD v2，20,389 个条目：20,277 个 `.xml`、104 个 `.egpack`、8 个 `.epk`）、`pack01d.bin`（含 `config.json`）、`pack01m.bin` |
| `lib/arm64-v8a/libnative-activity.so` | 58.5 MB | 引擎主逻辑，`.data + 0x18` 存有 65,536 字节 FPD 初始混淆表，`0x37CF2F4` 存有 `purchase::BlowFish` 初始表 |

## 2. FPD v2 档案格式与密钥流派生

逆向自 `smash::fw::util::PackFile::{initScramble, descramble, map, calcCrc32UnsignedInt32}` 与 `smashB5E5C88C1FD4EB8FDD3B173218B9ADFE_GetPackSolt`：

- **文件头（`0x38` 字节，大端序）**：
  - `0x00..0x04`：`b"FPD\x00"`
  - `0x04..0x08`：`version`（`uint32_be = 2`）
  - `0x08..0x10`：`count`（`uint64_be`）
  - `0x10..0x18`：`header_size`（`uint64_be = 0x38 + len(dir_blob)`）
  - `0x18..0x38`：32 字节保留零值
- **65,536 字节 XOR 密钥流派生**：
  1. 从 `libnative-activity.so` 的 `.data` 段偏移 `0x18` 读取 65,536 字节初始表 `tbl`。
  2. 固定盐值 `salt = b"11f32b0d98cfe8395fe4deeb75fff578"`。
  3. 对 `i = 0 .. 4095`：
     - `crc = zlib.crc32(struct.pack(">I", i), 0x73FBCBBE) & 0xFFFFFFFF`
     - `digest = md5(salt + struct.pack(">I", crc))`
     - `tbl[i*16 : i*16+16] ^= digest`
- **目录与数据区**：
  - 目录区（`0x38 .. header_size`）与每个文件的加密负载均从 `tbl[0]` 开始循环 XOR。
  - 目录明文前 `count * 32` 字节为 `(name_off, data_off, stored_size, uncomp_size)`（`>QQQQ`），剩余部分为 `zlib` 压缩的 `\0` 分隔 UTF-8 路径池。
  - 若 `uncomp_size > 0`，条目解密后再经 `zlib.decompress` 还原。
  - 重打包时未修改条目直接以 4 MiB 分块流式拷贝原始密文，避免对 2 GB `pack00d.bin` 进行全量加解密。

## 3. `.egpack` (`EPK\x00`) 本地化二进制格式

`pack00m.bin` 内 `root/assets/data_spec/adv/game/scr/localized/` 共有 104 个 `.egpack` 文件（101 个剧情脚本 + `__speakers__.egpack` + `__staffroll__.egpack` + `theater.egpack`）：

- 头部 16 字节：`b"EPK\x00"` + 4 字节标志 + `uint64_le total_size`。
- 随后为语言键池（含 `de, en, es, fr, id, it, jp, pt, pt_br, zh_hans, zh_hant`），以 `b"\x1a\x00"` 结束。
- 数组计数标记：`0xA7` (`u8`) / `0xA8` (`u16_le`) / `0xA9` (`u32_le`)。
- 每行字典以 `0xDB` 开始、`0x85` 结束，内部键值对为 `0x87 <4B key_hash> 0xA6 <utf8_bytes> 0x00`：
  - `KEY_ID = 506739bf`
  - `KEY_JP = eee0ce8e`
  - `KEY_EN = 42c159f3`
- 全部 104 个 `.egpack` 均已验证可实现**字节级无损往返（byte-exact round-trip）**。

## 4. PC 汉化补丁 `cnpack` 格式与精确脚本对齐

逆向自 `MUV-LUV1.1/rugpHook.dll`（`0x10002380`、`0x10002400`、`0x10002430`、`0x10001240`、`0x100015c0`）：

- **索引结构**：40 字节小端文件头（魔数 `0x21857507`），内置 Double-Array Trie（`base[]` / `check[]` 均为 `int16[]`）与 16 字节条目表。
- **解密算法**：对 UTF-8 文件名（含 `\0`）计算 `h = djb2_zero(name_nul)`（`h = (h * 33 + b) & 0xFFFFFFFF`），条目偏移 `off = e0 ^ h`、长度 `sz = e2 ^ (h << 2)`，负载反向 XOR 解密：`for i in range(sz - 1, 0, -1): buf[i] ^= buf[i - 1] ^ key4[i & 3]`。
- **精确哈希锚点 + 补充补丁对齐**：
  - `txt\NN.tbl` 从偏移 8 起每 16 字节对应 `txt\NN.txt` 的一行，其中 `h1` 为原版日文 rUGP Shift-JIS（CP932）字节串的 `djb2_zero` 哈希。
  - Android `.egpack` 日文文本经 `\w -> \x03`、`\p -> \x01`、`\n -> \n`（及 `\f`/`\k` 变体）转换并补回 `【Speaker】` 前缀后，结合最长递增子序列（LIS）构造单调锚点链，自动跳过全年龄版删减的 18+ 桥段，并在局部微调窗口内安全挽救唯一哈希命中。
  - 剩余由全年龄改写或 PC 版缺失的 **604** 条剧情行，由按行 ID 索引的校对补丁 [`scripts/extra_zh_补丁.json`](../scripts/extra_zh_补丁.json) 精确补齐。
  - 最终在全部 101 个剧情脚本上达到 **60,251 / 60,274 (99.96%)** 翻译覆盖率（精确哈希 **59,647** 行 + 补充补丁 **604** 行；说话人名 **181/181**、剧场模式 **20/20**）。
  - 文本清洗自动剥离 PC 独有的 `【Speaker】`、`Tag:`、`Sel:` 前缀及 `\01`..`\05` 控制码，并严格保留 Android 原行的 `\p`、`\k` 与 `\n`。

## 5. `uistring.epk` 加解密与界面文本汉化

逆向自 `DatabasePackBase::loadEpk` -> `smash::fw::util::Crypt::decode` -> `purchase::Crypt::decode`：

- **加密算法**：`purchase::BlowFish` 从 `libnative-activity.so` 偏移 `0x37CF2F4` 读取 5,120 字节初始状态表（18 个 `uint32_be` P-box + 4 组 256×`uint32_be` S-box，采用 `stride = 4` 交错排布），密钥为 `b"uistring"`，按 8 字节大端分组加解密。
- **48 字节尾部校验**：
  - `[0x00..0x10]`：16 字节零值
  - `[0x10..0x14]`：`uint32_be plain_len`
  - `[0x14..0x20]`：12 字节零值
  - `[0x20..0x30]`：`MD5(ciphertext + b"8FE9D249BD2689BB4B70F5AE88A9E645")`
- `uistring_patcher.py` 解密日文主表（保留 BGM 资产路径），将系统按钮、设置菜单、弹窗提示与全部 31 首 BGM 曲名替换为简体中文并重新加密回写，同时在默认 `--target-lang en` 模式下将日语表的 `msg_langen` 标注为「中国語」。

## 6. 三路径双主题 UI `.webp` 贴图汉化

`ui_texture_patcher.py` 同时扫描 `pack00d.bin`（`root/assets/data/gui/textures/`）与 `pack01d.bin`（`root/assets/data_spec/gui/textures/` 与 `root/assets/data_spec02/gui/textures/`）全部三套本地化贴图目录，解析每个目标槽位（`_en.webp` / `_ja.webp` / `_zh.webp`）各自的 RIFF/WebP (`VP8X`/`VP8 `/`VP8L`) 原始宽高后，使用多线程并行调用 `ffmpeg`（零第三方 Python 依赖）按原尺寸零偏差重绘除主标题 Logo 原图（`title/01_title_000`）外的全部 **115** 组本地化贴图：

- **双主题自动配色**：`data/`（基础）与 `data_spec02/`（UNLIMITED 篇）采用冰蓝/青色描边方案，`data_spec/`（EXTRA 篇）采用粉红/玫红描边方案，并保留常态/选中态双色高亮与启动免责声明纯灰底色。
- **纯文字贴图（82 组）**：覆盖标题画面全部 11 组按钮（含特别菜单/鉴赏模式、CG 鉴赏、音乐鉴赏、剧场模式、通关列表、返回）、主菜单、存读档、履历、环境设定、22 组角色语音开关名牌（`option/11_name00..20` 与 `11_name_non`）、操作控制按钮、触控/键鼠/手柄说明及启动免责声明。
- **原位保留立绘与底纹重绘（34 组）**：
  - **CG 鉴赏角色胶囊按钮（`gallery/09_chr_bt00..07`）**：采样右侧 1px 纯净渐变列水平拉伸覆盖原文字区，无损保留左侧 Q 版角色立绘与胶囊渐变底色后绘制对应角色主题色中文名。
  - **通关列表 Q 版结局徽章（`clearlist/21_ex_*` × 7、`21_un_*` × 16 + 冗余项 `21_un_chizu01`）**：精确擦除卡片纯白文字区并按 EXTRA 粉红 / UNLIMITED 冰蓝主题重绘中文结局名，完整保留 Q 版角色贴纸、圆角边框与通关对勾。
  - **剧场模式开场封面（`theater/22_thumb01..03`）**：由边缘纯净带平铺还原粉色爱心马赛克底纹与深蓝垂直渐变底图后绘制居中中文片头曲标题。

## 7. 字体策略与字形覆盖

原版 `pack00d.bin` 的日文字体均缺失约 1,040–1,130 个简体常用汉字；游戏内置的 `FOTC-ARDABIAOSONGGBHEAVY.otf` 覆盖约 98.5%。

`font_patcher.py` 解析 SFNT `cmap`（format 4 / 12），汇总剧情脚本、`uistring.epk` 与 UI 贴图中的全部已用汉字校验覆盖率，将 `Font.cfg` 与 `Font_en.cfg` 中的 `Common`、`Message`、`Speaker`、`Hud` 全部重定向至 `FOTC-ARDABIAOSONGGBHEAVY.otf`（同时将 `Font_en.cfg` 的 `LineBreak` 调整为 `1.05`），并默认嵌入完整简体中文字体（如 Windows `Deng.ttf`），实现 **100.00%** 字形覆盖。

## 8. >2 GiB APK 重打包与签名注意事项

Python 标准库 `zipfile.ZIP64_LIMIT` 默认为 2 GiB（`0x7FFFFFFF`），导致 2.74 GB 的 APK 被写入 ZIP64 EOCD，触发 Android SDK `zipalign` 报错。标准 ZIP32 无符号 32 位偏移上限为 4 GiB（`0xFFFFFFFF`），原版 APK 亦采用纯 ZIP32 结构。`apk_patcher.py` 在流式写入期间临时将 `zipfile.ZIP64_LIMIT` 设为 `0xFFFFFFFF`，即可顺利通过 `zipalign -p -f 4` 与 `apksigner` v1+v2 签名校验。

## 9. 横屏锁定与标题画面云存档图标隐藏

### 横屏锁定（Manifest + `libstub.so` 双重补丁）

原版 APK 不仅在 `AndroidManifest.xml` 中将 `muvluvaActivity` 与 `GuiWebView` 的 `android:screenOrientation` 设为 `-1`（`UNSPECIFIED`），其 Dex2C 原生壳 `lib/arm64-v8a/libstub.so` 在 `muvluvaActivity.{onCreate, refreshOrientation, setDeviceOrientation}` 中还会于运行时通过 JNI 调用 `Activity.setRequestedOrientation(int)` 动态改写屏幕方向。

`apk_patcher.py` 提供双重锁定（默认 `--orientation sensorLandscape`，对应值 `6`）：

1. **`patch_manifest_orientation`**：直接修补二进制 AXML 中资源 ID `0x0101001E`（`android:screenOrientation`）的属性值为目标方向，不破坏 AXML 结构。
2. **`patch_libstub_orientation`**：在 `lib/arm64-v8a/libstub.so` 中动态定位 `"setRequestedOrientation\0"` 的全部 ARM64 `ADRP+ADD` 引用点，将其中传参指令（`MOVN`/`MOVZ W8, #imm`）就地改写为 `MOVZ W8, #orientation`，确保运行时不再切回竖屏。

### 隐藏标题画面云存档图标（`libnative-activity.so`）

`patch_native_hide_cloud_icon` 解析 `lib/arm64-v8a/libnative-activity.so` 的 `.dynsym` 与 `.rela.plt`，将 `bxgame::menus::Title::CloudWidget_::onSetup_()` 内所有对 `Component::show()` 的分支调用重定向为 `Component::hide()`，并将 `CloudWidget_::CloudButton::onButtonClicked_()` 首指令改写为 ARM64 `RET`（`0xD65F03C0`），在保持组件正常初始化的同时隐藏按钮并禁用点击响应。

### 画面外纯黑显示（`libnative-activity.so` + CG 鉴赏 `.gut`）

原版引擎在 `bxgame::menus::Screen::onSetup()` 中仅在 PC 模式（`GameInstance::getPlatformMode() == 1`）下调用 `bg_.hide()` 隐藏画面外装饰背景，移动端则跳过该调用并渲染 `screen_h.gut` / `screen_v.gut` 中的粉红或深蓝背景层。

- **`patch_native_hide_screen_bg`**：将 `bxgame::menus::Screen::onSetup()` 中 `BL GameInstance::getPlatformMode()` 与 `CMP W0, #1` 之后的 `B.NE` 指令就地改写为 ARM64 `NOP`（`0xD503201F`），使 `bg_.hide()` 在移动端无条件执行，画面外区域直接透出纯黑清屏底色。
- **`strip_gut_bg_widget`**：清空 `pack00d.bin` 与 `pack01d.bin` 中 `cgviewer_h.gut` / `cgviewer_v.gut` 内 `<WidgetNode><Name>bg</Name>` 的 `<Children>`，使 CG 鉴赏画面外同样保持纯黑。

### 极速冷启动与全程纯黑防闪白（Manifest + `libnative-activity.so` + 精准字体子集化）

原版启动链路存在两类闪白源与多项移动端冗余阻塞：

- **闪白消除**：
  1. `res/raw/appdata.bin` 内 `root/system/bootlogo.conf` 配置了 `bgcolor: ffffff` 与 `fade_out_sec: 0.5`。即便跳过 `BootLogoManager::drawMain()`，原版 `BootLogoManager::onDraw()` 仍会在后台线程执行 `build()` 解码 6 张 Logo `.webp`，并在 State 2 激活全屏纯白背景（经 `onDrawPrevMovie()` 绘制），随后在 State 4/5 阻塞等待 `0.5s` 白色淡出。`patch_native_fast_boot` 直接改写 `BootLogoManager::onDraw()` 入口立即置位 `+0x6d = 1` 与 `+0x6f = 1` 并返回，彻底跳过 `build()` 线程、贴图上传与白屏绘制。
  2. `patch_manifest_black_theme` 将 `AndroidManifest.xml` 中的 `Theme.NoTitleBar.Fullscreen`（`0x01030007`）就地替换为 `Theme.Black.NoTitleBar.Fullscreen`（`0x0103000A`），防止 Android 12+ 系统启动页在浅色模式下闪白。
- **启动提速**：
  1. **`SubFrameLogo::onUpdate`**：状态 3 完成后直跳状态 7，跳过片头 Logo 视频。
  2. **`Hid::loadResidentVibrateData`**：入口改写为 `RET`，跳过启动后台线程解压解析 17.9 MiB Switch HD 震动曲线 `vib.txt`（Android 端所有震动播放函数均为空 `RET`）。
  3. **`MainFrame::onUpdate`**：State 7（挂载常驻 FPD 资源包）结束后由 `MOV W8, #8` 改写为 `MOV W8, #9`，直入 `SubFrameApplication`，跳过 `SubFramePatch`（在线 `Conductor::query` HTTPS 请求与补丁 UI 初始化/销毁）及 `SubFrameAccount`。
  4. **`SpecConfig::hasPurchaseItemPack` 与 `PurchaseManager::getItemPackBoughtFlag`**：前者直接返回 `0`，跳过 `GameInstance::onInitialize` 中 `PurchaseManager` 的 2.1 MiB 缓冲分配与 Google Play Billing 启动查询；后者同步改写为 `MOVZ W0, #1; RET`（不解引用 `this` 指针），避免点击「全新开始」进入 `TitleSelect::onOpen_()` / `TitleSelect::update_()` 时因 `PurchaseManager*` 为空指针触发 `SIGSEGV`（`0x5a`），同时保持 UNLIMITED 篇章与全部皮肤解锁状态。
  5. **`bxgame::views::Boot::onUpdateView`**：跳过加载与卸载 `"Boot"` 菜单（`boot_h.gut` 及 4 张启动 `.webp`），待 `savedata::Requestable` 完成后在黑幕下无缝切换至 `TitleView`。
  6. **`bxgame::views::TitleView::onUpdateView`**：将标题画面初始黑屏淡入由 `1.0s` 缩短为 `0.125s`（`FMOV S0, #0.125`）。
  7. **精准字体子集化**：`GuiFontCreator::FaceMapContainer::addFace` 不按文件名去重，启动时会按 `Font_en.cfg` 将重定向的字体同步读取并解析 5 份。将 `collect_subset_codepoints` 由全量 GB2312（3.24 MiB）精简为全游戏实需字符集 + 基础标点/假名/拉丁字符（1.43 MiB，100% 字形覆盖），同步字体读取与 FreeType 解析量减少约 9 MiB。

### Android 14/15 ARM64 PAC 栈回溯闪退修复（`libnative-activity.so`）

在启用了 ARM64 Pointer Authentication（PAC，`pac_enabled_keys = 0x0f`）的 Android 14/15+ 设备上，原版 `libnative-activity.so` 静态链接的旧版 NDK `libunwind`（`_Unwind_Backtrace`）不会剥离系统帧（`libart.so` / `libc.so`）保存的 `LR` 高位 PAC 签名。一旦 `eg::egLogging::emit_` 收到任意 `>= 0x190` 级别的日志（例如原版脚本 `10Apart_10月23日（火）夢あり.xml` 第 10640 行与 `20Bpart_04回目 11月15日（木）.xml` 第 11370 行残留的 `en!` 前缀背景节点在预加载期间被 `AdvManager::loadTexture` 跳过，随后 `AdvManager::isLoadedTexture` 打印无害警告 `TEXTURE NOT FOUND: %s`），即会调用 `eg::egDebugging::backtrace()` 触发 `unw_step` 解引用带 PAC 签名的返回地址导致 `SIGSEGV`。

- **`patch_native_fix_pac_backtrace`**：由于引擎自身 `eg::egDebugging::isBacktraceEnabled()` 已固定返回 `0`，补丁通过 `.dynsym` 锚定 `eg::egDebugging::backtrace` 与 `egCaptureBacktrace` 并将两者改写为 `MOVZ W0, #0; RET`，同时经由两者共用的唯一 `BL` 目标定位静态链接的 `_Unwind_Backtrace` 并改写为 `MOVZ W0, #5 (_URC_END_OF_STACK); RET`（不触碰 C++ 异常展开 `_Unwind_RaiseException`），彻底消除全作在 ARM64 PAC 设备上的日志回溯闪退。
