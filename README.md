# Muv-Luv Android ZH

Android 版《**Muv-Luv REMASTERED**》与《**Muv-Luv Alternative REMASTERED**》纯 Python 简体中文自动化移植工具链。

本工具链可将 PC 版官中/汉化补丁（`cnpack`）的简体中文剧情文本，与全套本地化 UI 文本（`uistring.epk`）、UI `.webp` 贴图、子集化简体中文字体以及多项移动端体验优化，全自动移植并重打包为可安装的已签名 Android APK。

> [!TIP]
> 可直接前往 [GitHub Releases](https://github.com/RRRRUDDDD/Muv-Luv-Android-ZH/releases/) 下载最新可直接安装的游戏。

> [!IMPORTANT]
> **版权与合规声明**
> - 本代码仓库**不包含任何游戏本体安装包（APK）、解包游戏资源、反编译源码，也不包含任何汉化组文本、字库、图片或二进制文件**。
> - 运行构建脚本前，请自行购买支持正版原作（âge / aNCHOR Inc.），并自行获取【Alternative6筹委会 & 杏爱会】PC 简体中文汉化补丁。
> - 本仓库仅开源移植自动化脚本、人工校对补充表与逆向技术文档，仅供技术学习与个人自用。

## 支持作品一览

| 项目 | Muv-Luv REMASTERED (`v1.2.43`) | Muv-Luv Alternative REMASTERED (`v1.2.43`) |
| --- | --- | --- |
| 子目录 | [`Muv-Luv-REMASTERED/`](Muv-Luv-REMASTERED/) | [`Muv-Luv-Alternative-REMASTERED/`](Muv-Luv-Alternative-REMASTERED/) |
| 对应 PC 补丁 | **Alternative6筹委会 & 杏爱会** `MUV-LUV1.1` | **Alternative6筹委会 & 杏爱会** `MUV-LUV Alternative_1.8汉化补丁` |
| 剧情脚本对齐 | **101 / 101** 个脚本，**60,251 / 60,274 (99.96%)**（精确哈希 59,647 + 补充校对 604；未对齐的 23 行为无需翻译的纯控制符行） | **76 / 76** 个主线脚本，**53,480 / 53,580 (99.81%)**（精确哈希 53,204 + 补充校对 276；非控制行 **100%** 覆盖，未对齐的 100 行为无需翻译的纯控制符行） |
| 说话人名 / 附加表 | 说话人名 **181 / 181 (100%)**；剧场模式 **20 / 20 (100%)** | 说话人名 **337 / 337 (100%)** |
| UI 文本 (`uistring.epk`) | 完整汉化 **100%**（含系统菜单、设置、弹窗与 31 首 BGM 曲名） | 完整汉化 **286 / 286 (100%)**（含系统菜单、设置、13 篇章、104 章节与 85 存档标题） |
| UI `.webp` 贴图 | 覆写 3 套目录双主题（EXTRA 粉红 / UNLIMITED 冰蓝）115 组贴图，原位保留 Q 版立绘与结局徽章 | 覆写双路径全部本地化贴图（含 11 组标题按钮、章节选择、31 组角色语音名牌等） |
| 字体与子集化 | **100%** 汉字覆盖（等线默认子集化至 ~1.43 MiB） | **100%** 汉字覆盖（等线默认子集化至 ~1.36 MiB，共 2,974 汉字） |
| 详细文档 | [使用说明](Muv-Luv-REMASTERED/README.md) · [技术文档](Muv-Luv-REMASTERED/docs/TECHNICAL.md) | [使用说明](Muv-Luv-Alternative-REMASTERED/README.md) · [技术文档](Muv-Luv-Alternative-REMASTERED/docs/TECHNICAL.md) |

## 共同核心特性

- **零第三方 Python 依赖**：仅使用 Python 3.10+ 标准库实现 FPD v2 加密流式解包/重打包、`EPK\x00` (`.egpack`) 字节级无损往返、`uistring.epk` 自定义 Blowfish 加解密、`cnpack` Double-Array Trie 解密、SFNT 字体解析与精准子集化，以及 >2 GiB APK 的 ZIP32 流式重打包。
- **高精度剧情对齐**：基于 `rugpHook.dll` 同源 CP932 `djb2` 哈希与最长递增子序列（LIS）单调锚点算法，自动跳过全年龄版删减桥段并零错行对齐；全年龄改写与 REMASTERED 新增台词由人工校对补丁表精确补齐。
- **多语言槽位自由选择**：默认 `--target-lang en`（将游戏内英文槽位替换为简体中文，保留原版日语且将日语菜单中的英文选项标注为「中国語」），亦支持 `both` 或 `jp`。
- **移动端深度优化**：
  - **双重横屏锁定**：同时修补 `AndroidManifest.xml` 与 `libstub.so` 运行时 `setRequestedOrientation` 调用（默认 `sensorLandscape`）。
  - **极速冷启动与全程纯黑防闪白**：切换 `Theme.Black.NoTitleBar.Fullscreen` 并通过 ELF 符号锚定跳过片头白屏/Logo 视频、17.9 MiB Switch 震动表、在线补丁与计费查询，结合精准字体子集化大幅缩短冷启动时间。
  - **隐藏无效云存档与画面外纯黑**：默认隐藏标题画面不可用的云存档按钮，并将游戏画面及 CG 鉴赏画面外边缘改为纯黑（OLED 省电、无装饰条干扰）。
  - **自动幂等剥离 ApkVision 钩子**：默认安全清理 `libstub.so` 与 `classes2.dex` 中的第三方弹窗挂钩（支持 `--keep-apkvision` 关闭）。
  - **自动对齐与签名校验**：全程流式拷贝 >2 GiB 资源，自动完成 `zipalign -p -f 4` 与 `apksigner` v1/v2 签名验证。

## 致谢

- **原作开发与发行**：**âge（アージュ）**、**aNCHOR Inc.** 及重制版移植开发团队 **fuzz, Inc.**，感谢带来《Muv-Luv》系列经典作品。
- **PC 汉化补丁**：感谢 **Alternative6筹委会 & 杏爱会** 制作并发布《Muv-Luv》（`MUV-LUV1.1`）与《Muv-Luv Alternative》（`MUV-LUV Alternative_1.8汉化补丁`）PC 简体中文汉化补丁。

## 许可证

本仓库中的原创脚本、补丁代码基于 [MIT License](https://github.com/RRRRUDDDD/Muv-Luv-Android-ZH/blob/main/LICENSE) 开源。游戏原作及汉化组资源版权仍归各自权利人所有。
