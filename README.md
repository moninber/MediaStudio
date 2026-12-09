# MediaStudio

**Windows 桌面音视频播放器 · 本地媒体与实时直播**

C++17 · Qt 6 · FFmpeg · OpenGL · WASAPI

[功能与预览](#功能与预览) · [工程设计](#工程设计) · [快速开始](#快速开始) · [验证与兼容性](#验证与兼容性) · [文档](#文档)

MediaStudio 将本地文件播放、网络直播、GPU 视频特效和音频频谱整合在同一桌面界面中。本版本以 **本地播放 + RTSP / RTMP / SRT 直播** 为完整交付范围，适合作为 C++ 音视频与桌面开发的项目展示。

![MediaStudio 本地播放](assets/screenshots/main-window.png)

## 功能与预览

| 能力 | 本地文件 | 网络直播 |
| --- | --- | --- |
| 输入 | 视频、纯音频、纯视频；文件列表 | RTSP TCP/UDP、RTMP/FLV、SRT caller/live/MPEG-TS |
| 播放控制 | 暂停/继续、停止重播、定位、0.25×～4.0×倍速 | 暂停断开、继续重接、回到直播 |
| 输出 | 音量/静音、视频特效、FFT 频谱 | 同样支持；提供稳定与低延迟预设 |
| 列表 | 双击、上一项/下一项、拖入文件 | 与文件混合排列，每项保留自己的配置 |
| 观测 | 提交/解码 FPS、A/V 差、队列、声卡待播 | 另有接收秒窗、DTS 推进、输出龄及恢复状态 |

### 实时直播

支持同一窗口内的本地/直播切换，展示实际输入与输出状态。直播断流、队列 Full 和持续积压共用有限恢复预算；暂停或关闭窗口会取消恢复。

![MediaStudio 网络直播](assets/screenshots/live-playback.png)

### 视频特效与音频频谱

七种视频效果：原始、灰度、反色、边缘检测、模糊、亮度/对比度、怀旧。音频视图支持实时 FFT 频谱。

| 边缘检测 | 音频频谱 |
| --- | --- |
| ![OpenGL 边缘检测](assets/screenshots/video-effect.png) | ![FFT 音频频谱](assets/screenshots/audio-visualizer.png) |

可选媒体库提供本地文件记录、收藏和播放历史；FFmpeg 转码工具独立于播放流程。数据库默认关闭，不影响播放器使用。

## 工程设计

```mermaid
flowchart LR
    Sources[本地文件 / 网络直播] --> Source[源类型与策略]
    Source --> Controller[PlayerController]
    Controller --> Supervisor[Supervisor / Demux]
    Supervisor --> AudioQueue[音频包队列]
    Supervisor --> VideoQueue[视频包队列]
    AudioQueue --> Audio[音频 Worker]
    VideoQueue --> Video[视频 Worker]
    Audio --> Device[WASAPI / 音频时钟]
    Device -. 同步 .-> Video
    Video --> Widget[VideoWidget]
    Widget --> Render[GUI / OpenGL]
```

- **受管理的会话**：GUI 投递命令并读取按值快照；supervisor 串行拥有输入打开、探测、读包、定位和关闭，旧连接收尾后再开始下一条。
- **输出归属隔离**：请求号、连接尝试号、媒体代次贯穿包、帧、PCM 和统计，拒绝切源/恢复前的晚到数据。
- **有界队列与有限恢复**：包数、payload 字节和可信时间跨度分别限界；重接共用次数、退避与总期限，避免无限缓存或永久重试。
- **按线程释放资源**：WASAPI 与 COM 在音频线程创建和释放；网络 I/O、线程 join 不占用快照锁；关窗保持事件循环直到后台完成。
- **GPU 显示与音频主时钟**：支持的 YUV420P 平面直接上传，在 GPU 转换颜色并执行特效；视频按真实音频消费进度同步。

调用链、锁和引用所有权详见 [技术文档](docs/LEARNING.md#32-playercontroller---播放状态与线程管理)。

## 快速开始

### 1. 准备依赖

| 依赖 | 要求 / 已验证环境 |
| --- | --- |
| 系统 | Windows 10/11 x64，OpenGL 3.3 |
| 工具链 | CMake 3.25+、Ninja、与 Qt 套件匹配的 MinGW x64 |
| Qt | 已验证 Qt 6.11 / MinGW 13.1 |
| FFmpeg | 已验证 8.0，需开发头文件、导入库及运行时 DLL |
| GLEW | 已验证 2.3.1 x64 |
| 可选 | MariaDB Connector/C，用于媒体库 |

SDK 不随源码提交，目录结构及 ABI 要求见 [依赖说明](third_party/README.md)。使用 CMake 预设需要 3.25+；项目的手动配置最低版本为 3.24。

### 2. 配置本机路径

首次克隆后，在项目根目录复制示例。已有本机配置时保留原文件：

```powershell
if (!(Test-Path .\CMakeUserPresets.json)) {
    Copy-Item .\CMakeUserPresets.example.json .\CMakeUserPresets.json
}
```

编辑 `CMakeUserPresets.json` 的 `local-sdk` 配置，把 `C:/SDK/...` 改为本机的 Qt、MinGW、Ninja、FFmpeg 和 GLEW 路径。实际本机配置已被 Git 忽略；源码只包含示例。可选数据库配置见 [使用文档](docs/USAGE.md#83-启用-cmake-数据库构建)。

### 3. 构建与运行

确保 `cmake` 可在 PowerShell 中执行，然后运行：

```powershell
.\tools\build-mingw.ps1
.\tools\run-mingw.ps1
```

Release 输出位于 `build/mingw-release-local/`。运行时保留 EXE 同目录的 DLL 和 Qt 插件目录；它们由构建部署步骤生成，不提交仓库。

也可以传入本地文件：

```powershell
.\tools\run-mingw.ps1 "D:\Videos\demo.mp4"
```

直播使用 **文件 → 打开网络媒体…**，填入可读取的直播地址并选择预设。命令行参数仅接收本地文件，直播操作和 SRT 参数单位详见 [直播用法](docs/USAGE.md#69-打开-rtsp--rtmp--srt-直播)。

### 4. 运行测试

```powershell
ctest --test-dir build/mingw-release-local --output-on-failure --parallel 2
```

新示例还提供同名测试预设，可使用 `ctest --preset mingw-release-local`。测试自动生成素材和回环服务；需要真实音频端点的项目在无设备时会跳过，其他输出错误仍按失败处理。

## 验证与兼容性

最近完整回归基线为 **2026-12-03：171/171 项 CTest 通过，无跳过**。覆盖源契约、队列、有限恢复、积压、混合列表、本地控制、取消、关窗与资源压力；NVIDIA 维护工具另有 9 项保护测试。

原生验证补充了用户样片的真实 WASAPI/GL、跨机定向弱网、服务重启和八组耐久：RTSP TCP 稳定连续 30 分钟，其余 RTSP 组合各 10 分钟，RTMP/SRT 两预设各 5 分钟；另完成两轮 100 次、一轮 200 次混合操作。详细口径与边界见 [验证说明](docs/USAGE.md#612-直播阶段交付与已知限制)。

- NVIDIA 621.01 曾出现 OpenGL 线程初始化的持续内存增长；已验证的单程序兼容处理见 [使用文档 6.11](docs/USAGE.md#611-资源与压力回归)，迁移或回退前需恢复配置。Python 仅用于维护，不是播放器运行依赖。
- 已记录的少量 UDP 同步、辅助编码流起播和本地倍速异常，以及尾音完整性边界继续保留，见上述验证说明。
- 本版本不提供 HTTP/HTTPS 单文件点播、网页解析、HLS/DASH、DRM 或直播时移。直播也不提供定位、倍速或暂停原位置续播。

## 仓库结构

```text
src/                            播放、解码、渲染、会话与界面
tests/                          CTest 回归与可控媒体夹具
tools/                          构建、运行及驱动兼容维护工具
docs/                           操作、技术与项目演进记录
assets/screenshots/             产品展示截图
sql/                            可选媒体库初始化
third_party/                    第三方 SDK 说明
CMakePresets.json               公开构建预设
CMakeUserPresets.example.json   可复制的本机配置示例
```

## 文档

- [使用文档](docs/USAGE.md)：安装、构建、操作、快捷键及兼容处理。
- [技术文档](docs/LEARNING.md)：数据流、线程、锁、音视频同步与资源所有权。
- [项目记录](docs/SUMMARY.md)：实现演进、验证结论与已知问题。

当前维护范围是本地播放器与网络直播。进一步扩展计划暂缓，现有版本作为完整项目整理与展示。
