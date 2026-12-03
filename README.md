# MediaStudio

MediaStudio 是一个基于 `C++17`、`Qt 6`、`FFmpeg`、`OpenGL` 和 `WASAPI` 的 Windows 桌面音视频播放器。当前保留本地播放器 V1，并接入 RTSP、RTMP 和 SRT 网络直播；HTTP/HTTPS 单文件点播仍待后续阶段实现。

![MediaStudio 主界面](assets/screenshots/main-window.png)

## 项目特点

- 支持常见音视频文件播放、暂停、停止、进度跳转、音量调节和倍速播放
- 支持 RTSP TCP/UDP、RTMP 客户端/FLV、SRT caller/live/MPEG-TS 直播，提供稳定与低延迟预设
- 直播暂停断开连接，继续或“回到直播”重新接入；断流、队列 Full 与持续积压共用有限恢复预算
- 基于 FFmpeg 完成解封装、音视频解码、重采样和格式转换
- 基于 WASAPI 输出音频，并以音频主时钟驱动视频同步
- 采用受管理的 supervisor/demux、audio worker、video worker 播放架构，按请求、连接和代次隔离输出
- 支持 OpenGL 视频特效，包括灰度、反色、边缘检测、模糊、亮度/对比度和怀旧色调
- 支持音频 FFT 频谱可视化
- 状态栏及详情提供提交/解码 FPS、A/V diff、队列、声卡容量、接收秒窗和恢复状态；提交 FPS 不等于屏幕呈现帧率
- 提供可选媒体库能力，支持数据库记录、收藏和播放历史

## 效果展示

### 视频特效

![边缘检测特效](assets/screenshots/video-effect.png)

### 音频频谱

![音频频谱可视化](assets/screenshots/audio-visualizer.png)

## 技术架构

```text
MainWindow
  |
  v
PlayerController
  |-- demux/control thread
  |-- audio worker ----> AudioOutput (WASAPI)
  |-- video worker ----> VideoWidget ----> VideoRenderer (OpenGL)
  |
  v
MediaDecoder (FFmpeg)
```

播放主链路：

1. `MediaDecoder` 负责读取压缩包并完成音视频解码
2. `PlayerController` 将音频包和视频包分发到独立队列
3. 音频线程输出 PCM，并维护播放器主时钟
4. 视频线程根据音频时钟等待、显示或丢弃视频帧
5. `VideoRenderer` 在 GPU 侧完成纹理上传、YUV 转 RGB 和特效渲染

## 当前功能

| 模块 | 能力 |
| --- | --- |
| 本地控制 | 文件播放/暂停、停止重播、快进/快退、seek、音量、静音、倍速 |
| 网络直播 | RTSP TCP/UDP、RTMP/FLV、SRT caller/live/MPEG-TS；文件与直播混合列表 |
| 直播控制 | 两套预设、暂停断开、继续/回到直播、有限自动恢复；不提供直播 seek/倍速或暂停续播旧位置 |
| 视频渲染 | OpenGL 渲染、YUV420P 纹理路径、7 种视频特效 |
| 音频处理 | WASAPI 输出、重采样、变速、音频主时钟、FFT 频谱 |
| 会话管理 | supervisor 串行打开/关闭，I/O 取消与期限、队列三维限界、请求/连接/代次标签、关窗等待资源释放 |
| 调试信息 | 首次事件、按轨输出龄、接收 payload 秒窗、DTS 推进/相对滞后、队列峰值、重试原因；相对滞后不是端到端延迟 |
| 扩展能力 | 可选数据库媒体库、FFmpeg 转码工具 |

## 目录结构

```text
MediaStudio/
|-- src/                 核心源码
|-- docs/                使用文档、学习笔记、阶段总结
|-- sql/                 数据库初始化脚本
|-- tools/               本地构建与运行脚本
|-- third_party/         第三方依赖说明
|-- assets/screenshots/  README 截图
|-- CMakeLists.txt
|-- CMakePresets.json
`-- README.md
```

## 构建环境

当前项目主要面向 Windows：

- Windows 10 / 11 x64
- CMake `>= 3.24`
- Ninja
- Qt 6
- 与 Qt 套件匹配的 MinGW x64 编译器（本机验证为 Qt 6.11 / MinGW 13.1）
- FFmpeg 开发库
- GLEW
- 可选：MariaDB Connector/C，用于数据库功能

仓库中不包含大型第三方 SDK。你需要在本机准备依赖，并通过 CMake 参数或本地 `CMakeUserPresets.json` 指定路径。

## 快速开始

先让匹配的 MinGW 编译器、CMake 和 Ninja 位于 `PATH`，再在项目根目录执行。以下路径为示例，需改为本机 SDK 位置；完整工具链参数见 [USAGE 4.3](docs/USAGE.md#43-手动-cmake-命令)。

```powershell
cmake --preset mingw-release `
  -DMEDIASTUDIO_QT_ROOT="C:/SDK/Qt/6.11.0/mingw_64" `
  -DMEDIASTUDIO_FFMPEG_ROOT="C:/SDK/ffmpeg" `
  -DMEDIASTUDIO_GLEW_ROOT="C:/SDK/glew"

cmake --build --preset mingw-release
ctest --test-dir build/mingw-release --output-on-failure
```

默认情况下，数据库功能关闭：

```text
MEDIASTUDIO_ENABLE_MYSQL=OFF
```

如果需要启用媒体库功能，再额外提供兼容当前工具链的数据库依赖：

```powershell
cmake --preset mingw-release `
  -DMEDIASTUDIO_ENABLE_MYSQL=ON `
  -DMEDIASTUDIO_MYSQL_CONNECTOR_ROOT="C:/SDK/mariadb-mingw64"
```

更完整的环境准备、运行方式和快捷键说明见 [docs/USAGE.md](docs/USAGE.md)。

启动后用“文件 → 打开网络媒体…”添加直播。命令行参数仅接受本地文件。直播 URL 只保存在内存，界面使用脱敏标签，不写入媒体库；SRT URL 延迟参数使用微秒，显式值优先于预设，详见 [直播操作](docs/USAGE.md#69-打开-rtsp--rtmp--srt-直播)。

本机 NVIDIA 621.01 在反复创建线程时出现过 OpenGL 私有提交增长，5.3 通过目录限定、可恢复的程序配置关闭驱动线程优化后完成复测。该兼容项需要显式应用，迁移 EXE 或回退前需恢复；工具用法见 [资源与兼容处理](docs/USAGE.md#611-资源与压力回归)，Python 仅用于维护。

## 文档索引

- [使用文档](docs/USAGE.md)：环境准备、编译、运行、功能说明和常见问题
- [学习文档](docs/LEARNING.md)：模块拆解、线程模型、阅读顺序和关键概念
- [阶段总结](docs/SUMMARY.md)：项目演进、问题修复记录和后续规划

## 项目状态

5.1～5.3 已由用户验收；5.4 整理直播阶段交付。现有证据覆盖本地控制、七源混合列表、跨机定向弱网、服务重启、八组规定耐久，以及内存增长定位与兼容规避，详见 [阶段交付](docs/USAGE.md#612-直播阶段交付与已知限制) 和 [验证摘要](docs/SUMMARY.md#337-直播阶段交付与点播基线54)。

已知边界继续保留：间歇 UDP 同步现象及一次本地倍速断言失败尚未定位；首种辅助时标编码流曾触发低延迟起播 Full；严格尾音完整性留给改造编号 6.4。程序配置下的有限时长通过，不代表所有显卡、服务器、编码和任意时长均已验证。

下一阶段为 HTTP/HTTPS 单文件点播，包含能力探测、原位置暂停/继续、条件化 seek/倍速和异常原位恢复。当前仅有类型/策略契约，公共入口尚未开放；FFmpeg 列出 HTTP/HTTPS 协议不等于产品已支持点播。不包含网页解析、HLS/DASH、DRM 或直播时移。
