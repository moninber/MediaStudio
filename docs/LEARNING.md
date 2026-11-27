# MediaStudio 学习使用文档

## 目录

1. [项目整体框架](#1-项目整体框架)
2. [阅读顺序与学习路径](#2-阅读顺序与学习路径)
3. [核心模块深度解析](#3-核心模块深度解析)
4. [FFmpeg音视频处理](#4-ffmpeg音视频处理)
5. [OpenGL视频渲染](#5-opengl视频渲染)
6. [音频处理与可视化](#6-音频处理与可视化)
7. [Qt GUI与多线程](#7-qt-gui与多线程)
8. [MySQL数据库集成](#8-mysql数据库集成)
9. [媒体转码](#9-媒体转码)
10. [问题排查与调试思路](#10-问题排查与调试思路)
11. [核心概念速查表](#11-核心概念速查表)

---

## 1. 项目整体框架

### 1.1 技术栈全景图

```
┌─────────────────────────────────────────────────────────────────┐
│                         应用层 (Application Layer)                 │
│  MainWindow (Qt QMainWindow) - 用户界面、事件处理、播放列表管理      │
├─────────────────────────────────────────────────────────────────┤
│                      控制层 (Controller Layer)                     │
│  PlayerController - 播放状态管理、线程同步、播放列表控制              │
├─────────────────────────────────────────────────────────────────┤
│                      解码层 (Decoder Layer)                        │
│  MediaDecoder (FFmpeg) - 解封装、解码、色彩转换、音频重采样          │
├─────────────────────────────────────────────────────────────────┤
│                      输出层 (Output Layer)                         │
│  VideoWidget (Qt OpenGL) - 视频帧显示、OpenGL 渲染                  │
│  VideoRenderer (OpenGL) - 着色器特效、纹理管理                       │
│  AudioOutput (WASAPI) - 音频播放、音量控制                          │
│  AudioVisualizer (FFT) - 音频频谱可视化                             │
├─────────────────────────────────────────────────────────────────┤
│                      数据层 (Data Layer)                           │
│  MediaDatabase (MySQL) - 媒体库、收藏、播放历史                       │
└─────────────────────────────────────────────────────────────────┘
```

### 1.2 数据流向图

```
用户操作 (点击/键盘/拖拽)
    ↓
MainWindow (Qt 事件)
    ↓
PlayerController (状态管理)
    ↓
    ├─→ MediaDecoder (FFmpeg 解码)
    │       ├─→ av_read_frame() (读取压缩包)
    │       ├─→ avcodec_send/receive() (解码)
    │       ├─→ sws_scale() (YUV→RGB)
    │       └─→ swr_convert() + atempo (音频重采样+变速)
    │
    ├─→ VideoWidget (Qt OpenGL 显示)
    │       └─→ VideoRenderer (OpenGL 渲染)
    │               └─→ glTexSubImage2D() (纹理上传)
    │
    ├─→ AudioOutput (WASAPI 播放)
    │       └─→ IAudioRenderClient (PCM 写入)
    │
    └─→ AudioVisualizer (FFT 可视化)
            └─→ fft() + 汉宁窗 (频谱分析)
```

### 1.3 线程模型

#### 当前架构（第三步多线程重构）

```
┌─────────────────────────────────────────────────────────────┐
│                    Qt 主线程 (GUI Thread)                       │
│  - QApplication 事件循环                                       │
│  - 用户输入处理 (鼠标/键盘/菜单)                               │
│  - VideoWidget::paintGL() (OpenGL 渲染)                        │
│  - UI 控件更新 (进度条/按钮/状态栏)                             │
│  - QMetaObject::invokeMethod (跨线程 UI 更新)                   │
├─────────────────────────────────────────────────────────────┤
│            demux/control 线程 (主线程)                          │
│  - PlayerController::playbackThread() 主循环                   │
│  - decoder_->readPacket() (读取 AVPacket)                      │
│  - 判断音频/视频流，分发到对应队列                               │
│  - seek 处理：清空队列 + decoder_->seek()                      │
│  - 变速处理：等待旧缓冲排空后再切速，再更新 setPlaybackSpeed() │
│  - 队列流控：队列超过 80 个包时休眠                              │
├─────────────────────────────────────────────────────────────┤
│                  音频工作线程 (Audio Worker)                     │
│  - audio_packets_.pop() (从队列取包)                           │
│  - decoder_->decodeAudioPacket() (解码音频)                    │
│  - 音量调整 → audio_output_->play() (WASAPI 播放)               │
│  - 更新音频主时钟 (audio_clock_base + playedSeconds * speed)    │
│  - FFT 频谱可视化 → video_widget_->setSpectrumData()           │
│  - generation 检查：跳过旧车次的帧                              │
├─────────────────────────────────────────────────────────────┤
│                  视频工作线程 (Video Worker)                     │
│  - video_packets_.pop() (从队列取包)                           │
│  - decoder_->decodeVideoPacket() (解码视频)                    │
│  - 音视频同步：根据音频主时钟等待/丢帧                          │
│  - 纯视频文件：根据单调时钟同步                                 │
│  - video_widget_->setVideoFrame() (渲染视频帧)                  │
│  - generation 检查：跳过旧车次的帧                              │
├─────────────────────────────────────────────────────────────┤
│              异步加载线程 (Async Load Thread)                    │
│  - MainWindow::requestLoadAndPlay() 中的 std::thread            │
│  - player_->loadFile() (文件加载)                              │
│  - 数据库同步 (getMediaByPath / addMedia / recordPlayHistory)   │
└─────────────────────────────────────────────────────────────┘
```

#### 关键设计：generation 机制（车次号）

- **类比**：generation = 车次号，packet/frame = 乘客，音频/视频线程 = 接站的人
- **seek/变速时**：`stream_generation.fetch_add(1)` 换车次
- **旧包处理**：队列里的旧车次包被丢弃（`packet_generation != stream_generation`）
- **避免混用**：旧速度的包不会用新速度解码，避免音频忽快忽慢

#### 关键设计：音频主时钟

- **WASAPI 播放进度**：`audio_output_->getPlayedSeconds()` 返回已播放秒数
- **时钟计算**：`audio_clock_base + playedSeconds * active_speed`
- **视频同步**：视频帧根据音频主时钟等待/丢帧
- **纯视频文件**：无音频时使用单调时钟同步（`playback_anchor` + `anchor_pts`）；纯音频仍使用音频输出时钟

#### 关键设计：播放调试信息

播放器状态栏会显示一组轻量统计：渲染 FPS、解码 FPS、A/V diff、丢帧总数、音频/视频队列和音频缓冲。它们主要用于快速判断是解码、同步还是输出侧出现压力。

当前“渲染 FPS”实际统计视频 worker 向控件提交帧的次数；A/V diff 在进入同步等待前记录，停滞时二者都可能保留旧值。判断播放或 EOF 是否完成，需要同时观察媒体位置、输出与线程收尾，不能只看统计数值或“正在播放”的文字。声卡环回能够提供端点输出的证据，但包含系统混音，不能替代主观听感、精确音画同步或尾音完整性验证。

#### 与单线程版本对比

| 特性 | 单线程版本 | 多线程版本（第三步） |
|------|----------|-------------------|
| 线程数 | 1 个播放线程 | 3 个线程（demux + 音频 + 视频） |
| 解码方式 | 顺序解码 | 并行解码 |
| 音视频同步 | 视频时钟优先 | 音频主时钟 |
| 队列 | 无 | PacketQueue（线程安全） |
| seek/变速 | 直接调用 | generation 机制 + 队列清空 |
| 性能 | 单核受限 | 多核并行 |

### 1.4 核心依赖库


| 库名                  | 版本          | 用途          | 关键 API                                              |
| ------------------- | ----------- | ----------- | --------------------------------------------------- |
| Qt                  | 6.11        | GUI 框架      | QApplication, QMainWindow, QOpenGLWidget, QShortcut |
| FFmpeg              | 8.0         | 音视频编解码      | avformat, avcodec, swscale, swresample, avfilter    |
| OpenGL              | 3.3 Core    | 图形渲染        | glGenTextures, glTexSubImage2D, glUseProgram        |
| GLEW                | 2.3.1       | OpenGL 扩展加载 | glewInit, glewGetProcAddress                        |
| WASAPI              | Windows API | 音频输出        | IAudioClient, IAudioRenderClient                    |
| MySQL Connector/C++ | 8.0         | 数据库连接       | sql::Connection, sql::PreparedStatement             |


---

## 2. 阅读顺序与学习路径

### 2.1 建议阅读顺序（由浅入深）

阅读代码时，**顺着数据流走**最容易理解：


| 阶段        | 文件                        | 作用            | 需要关注的重点                                                                                              | 技术栈                        |
| --------- | ------------------------- | ------------- | ---------------------------------------------------------------------------------------------------- | -------------------------- |
| **入口**    | `main.cpp`                | 程序入口          | COM 初始化、QApplication 创建、命令行参数处理                                                                      | Qt, COM                    |
| **界面声明**  | `MainWindow.h`            | GUI 声明        | UI 控件、信号槽、核心成员变量、快捷键方法                                                                               | Qt Widgets                 |
| **界面实现**  | `MainWindow.cpp`          | GUI 实现 + 事件处理 | `requestLoadAndPlay()` 异步加载、`setupShortcuts()` 全局快捷键、数据库同步逻辑                                         | Qt, 多线程, MySQL             |
| **控制枢纽**  | `PlayerController.h/.cpp` | 播放控制          | `loadFile()`/`play()`/`stop()` 生命周期、`playbackThread()` 三线程架构、`stream_generation` 机制、音频主时钟 | C++17, std::thread, atomic |
| **队列**     | `PacketQueue.h/.cpp`      | 线程安全队列       | `push()`/`pop()` 阻塞等待、`abort()`/`finish()` 终止标志、线程同步                                          | C++17, std::mutex, condition_variable |
| **解码器**   | `MediaDecoder.h/.cpp`     | FFmpeg 解码     | `readPacket()`/`decodeAudioPacket()`/`decodeVideoPacket()` 分离接口、`setPlaybackSpeed()` atempo 滤镜重建       | FFmpeg, 音视频处理              |
| **音频输出**  | `AudioOutput.h/.cpp`      | WASAPI 音频     | `init()` 六步流程、`play()` 缓冲区写入、`getPlayedSeconds()` 音频主时钟、`reset()` 重置                               | WASAPI, COM                |
| **视频显示**  | `VideoWidget.h/.cpp`      | Qt OpenGL     | `QOpenGLWidget` 三件套、帧缓冲互斥锁、`clearFrame()`、焦点策略 `NoFocus`                                             | Qt OpenGL, 多线程             |
| **视频渲染**  | `VideoRenderer.h/.cpp`    | OpenGL 渲染     | 着色器编译、纹理上传、`glTexSubImage2D`、7 种 GLSL 特效                                                             | OpenGL, GLSL               |
| **音频可视化** | `AudioVisualizer.h/.cpp`  | FFT 频谱        | `fft()` Cooley-Tukey 实现、窗函数、分贝归一化                                                                    | 数字信号处理                     |
| **数据结构**  | `MediaInfo.h`             | 结构定义          | `MediaInfo`、`VideoStreamInfo`、`AudioStreamInfo`、`VideoEffect` 枚举、`db_id`、`is_favorite`               | C++ 结构体                    |
| **数据库**   | `MediaDatabase.h/.cpp`    | MySQL 媒体库     | MariaDB C API、`mysql_real_connect()`、`mysql_query()`、CRUD 操作、播放历史记录                                    | MariaDB/MySQL C API         |
| **转码器**   | `MediaTranscoder.h/.cpp`  | 格式转码          | FFmpeg 编码 API 完整链路、PTS 换算、YUV420P 兼容性                                                                | FFmpeg 编码                  |


### 2.2 架构理解口诀

- **一条主线**：`MainWindow` 收到用户操作 → 调用 `PlayerController` → `MediaDecoder` 解码 → `AudioOutput` 播放音频 + `VideoWidget` 显示视频
- **三个线程**：Qt 主线程（GUI + OpenGL）+ demux/control 线程（读包分发）+ 音频线程（解码播放）+ 视频线程（解码渲染）
- **两个队列**：`audio_packets_`（音频包队列）+ `video_packets_`（视频包队列）
- **generation 机制**：seek/变速时换车次，旧车次的包被丢弃
- **音频主时钟**：WASAPI 播放进度作为时间基准，视频根据音频时钟同步
- **四道关卡**：`load_request_id_`（UI 层去重）→ `lifecycle_mutex_`（控制器层互斥）→ `session_id_`（播放线程层会话隔离）→ `stream_generation`（队列层车次隔离）
- **五个同步**：原子变量（标志位）、互斥锁（临界区）、递归锁（生命周期）、条件变量（队列阻塞）、Qt 队列调用（跨线程 UI 更新）

### 2.3 分步改进与文档维护

网络能力改造按“阶段.编号”逐项推进，默认每轮完成一个子改动。每轮在聊天中说明编号、改动、验证结果、未通过项、阅读顺序和下一项；相关项目改动验证后创建 Git 本地提交，经用户确认该编号完成后再推送一次。

长期内容按用途更新现有文档：操作方法放在 `USAGE.md`，必要的技术解释放在 `LEARNING.md`，完成的改动摘要放在 `SUMMARY.md`。不为每次实验或改动另建进度、报告或交接文档，单次验证细节直接在聊天中说明，原始日志和素材留在项目外的验证目录。

---

## 3. 核心模块深度解析

### 3.1 MainWindow - 用户界面与事件中心

#### 技术栈

- Qt 6.11 (QMainWindow, QDockWidget, QShortcut, QMetaObject)
- 多线程 (std::thread, std::atomic, std::mutex)
- MySQL Connector/C++ (sql::Connection, sql::PreparedStatement)

#### 核心逻辑

**1. 异步文件加载 (`requestLoadAndPlay`)**

```cpp
// 问题：快速切换文件时，多个 loadFile() 并发调用导致 FFmpeg 状态损坏
// 解决：使用原子 ID + 互斥锁实现请求序列化
void MainWindow::requestLoadAndPlay(const std::string& path, const QString& display_name) {
    // 生成唯一请求 ID
    int request_id = ++load_request_id_;
    
    std::thread([this, path, display_name, request_id]() {
        std::lock_guard<std::mutex> lock(load_mutex_);
        // 检查请求是否过期（如果有新请求到达，旧请求直接返回）
        if (request_id != load_request_id_.load()) return;
        
        // 加载文件
        bool loaded = player_->loadFile(path);
        
        // 数据库同步逻辑
        if (loaded && db_connected_) {
            MediaInfo info = player_->getMediaInfo();
            MediaInfo db_info;
            if (database_->getMediaByPath(path, db_info)) {
                // 已存在：同步数据库中的 ID 和收藏状态
                info.db_id = db_info.db_id;
                info.is_favorite = db_info.is_favorite;
            } else {
                // 不存在：添加到数据库
                int id = database_->addMedia(info);
                info.db_id = id;
            }
            player_->setMediaInfo(info);
            database_->recordPlayHistory(info.db_id);
        }
        
        // 跨线程更新 UI
        QMetaObject::invokeMethod(this, [this]() {
            btn_play_->setText("⏸");
            statusBar()->showMessage("正在播放: xxx");
        }, Qt::QueuedConnection);
    }).detach();
}
```

**2. 全局快捷键 (`setupShortcuts`)**

```cpp
// 问题：UI 控件焦点导致快捷键失效（如 VideoWidget 抢占焦点）
// 解决：使用 QShortcut + ApplicationShortcut 上下文
void MainWindow::setupShortcuts() {
    // Space - 播放/暂停
    QShortcut* shortcutSpace = new QShortcut(QKeySequence(Qt::Key_Space), this);
    shortcutSpace->setContext(Qt::ApplicationShortcut);  // 全局生效
    connect(shortcutSpace, &QShortcut::activated, this, &MainWindow::togglePlayPause);
    
    // Esc - 退出
    QShortcut* shortcutEsc = new QShortcut(QKeySequence(Qt::Key_Escape), this);
    shortcutEsc->setContext(Qt::ApplicationShortcut);
    connect(shortcutEsc, &QShortcut::activated, this, &MainWindow::close);
    
    // F - 收藏切换
    QShortcut* shortcutF = new QShortcut(QKeySequence(Qt::Key_F), this);
    shortcutF->setContext(Qt::ApplicationShortcut);
    connect(shortcutF, &QShortcut::activated, this, [this]() {
        if (db_connected_) {
            MediaInfo info = player_->getMediaInfo();
            info.is_favorite = !info.is_favorite;
            database_->updateMedia(info);
            player_->setMediaInfo(info);
        }
    });
}
```

**3. 焦点策略修复**

```cpp
// VideoWidget.cpp
VideoWidget::VideoWidget(QWidget* parent) : QOpenGLWidget(parent) {
    setFocusPolicy(Qt::NoFocus);  // 关键：不抢占焦点，确保 Esc 等全局快捷键生效
}
```

#### 使用方法

- **打开文件**：菜单 文件 → 打开，或拖拽文件到窗口
- **播放控制**：工具栏按钮或快捷键（Space 播放/暂停、Esc 退出、↑/↓ 音量）
- **数据库连接**：菜单 工具 → 连接数据库，输入 MySQL 连接信息
- **收藏功能**：按 F 键切换收藏状态（需先连接数据库）

### 3.2 PlayerController - 播放状态与线程管理

#### 技术栈

- C++17 (std::thread, std::atomic, std::recursive_mutex, std::condition_variable)
- FFmpeg (通过 MediaDecoder)
- WASAPI (通过 AudioOutput)

#### 核心逻辑

**1. 生命周期互斥 (`lifecycle_mutex`_)**

```cpp
// 问题：loadFile() 内部调用 stop()，两者都需要加锁，std::mutex 会死锁
// 解决：使用 std::recursive_mutex 允许同一线程重复加锁
bool PlayerController::loadFile(const std::string& filename) {
    std::lock_guard<std::recursive_mutex> lock(lifecycle_mutex_);
    stop();  // stop() 内部也要加同一把锁，递归锁允许
    // ... 打开新文件
}

void PlayerController::stop() {
    std::lock_guard<std::recursive_mutex> lock(lifecycle_mutex_);
    // ... 停止逻辑
}
```

**2. 会话隔离 (`session_id_`)**

```cpp
// 问题：旧播放线程在新文件加载后继续运行，导致状态混乱
// 解决：每次 play() 递增 session_id_，旧线程检测到不匹配则退出
void PlayerController::play() {
    session_id_++;  // 新会话
    playing_ = true;
    paused_ = false;
    if (!playback_thread_.joinable()) {
        playback_thread_ = std::thread(&PlayerController::playbackThread, this);
    }
}

void PlayerController::playbackThread() {
    const int my_session = session_id_.load();  // 记录当前会话 ID
    while (!stop_requested_ && session_id_.load() == my_session) {
        // 播放逻辑
    }
    // session_id_ 变化时自动退出
}
```

**3. 视频时钟优先 (倍速时间跳动修复)**

```cpp
// 问题：倍速时音频/视频 PTS 混合更新导致时间显示跳动
// 解决：优先使用视频时钟，无视频时才用音频时钟
const bool use_video_clock = decoder_->hasVideo();

if (use_video_clock && frame.type == DecodedFrame::Type::Video) {
    // 视频帧：直接使用视频 PTS
    current_time_ = frame.pts;
} else if (!use_video_clock && frame.type == DecodedFrame::Type::Audio) {
    // 纯音频：使用音频 PTS
    current_time_ = frame.pts;
}
// 避免：音频/视频 PTS 混合更新导致时间跳动
```

#### 使用方法

- **加载文件**：`loadFile(path)` - 打开媒体文件
- **播放控制**：`play()` / `pause()` / `stop()` / `seek(seconds)`
- **参数调节**：`setVolume(0.0-1.0)` / `setSpeed(0.25-4.0)` / `setEffect(effect)`
- **播放列表**：`setPlaylist(files)` / `nextFile()` / `prevFile()`

### 3.3 MediaDecoder - FFmpeg 解码核心

#### 技术栈

- FFmpeg 8.0 (avformat, avcodec, swscale, swresample, avfilter)
- C++17 (std::unique_ptr, RAII)

#### 核心逻辑

**1. 解码流程**

```cpp
bool MediaDecoder::open(const std::string& filename) {
    // 1. 打开文件
    avformat_open_input(&format_ctx_, filename, nullptr, nullptr);
    // 2. 探测流信息
    avformat_find_stream_info(format_ctx_, nullptr);
    // 3. 查找解码器
    AVCodec* codec = avcodec_find_decoder(codec_params->codec_id);
    // 4. 创建解码器上下文
    video_codec_ctx_ = avcodec_alloc_context3(codec);
    // 5. 复制参数
    avcodec_parameters_to_context(video_codec_ctx_, codec_params);
    // 6. 打开解码器
    avcodec_open2(video_codec_ctx_, codec, nullptr);
    // 7. 初始化转换上下文
    sws_ctx_ = sws_getContext(...);  // 视频色彩转换
    swr_ctx_ = swr_alloc_set_opts(...);  // 音频重采样
}

bool MediaDecoder::decodeVideoPacket(const AVPacket* packet, std::vector<DecodedFrame>& out_frames) {
    // 1. 将压缩包发送给解码器
    avcodec_send_packet(video_codec_ctx_, packet);
    // 2. 拉取当前可用的视频帧
    receiveVideoFrames(out_frames);
    // 4. 转换格式
    if (video) sws_scale(sws_ctx_, ...);  // YUV→RGB
    if (audio) swr_convert(swr_ctx_, ...);  // 重采样 + atempo
}
```

**2. 音频倍速滤波器 (`atempo`)**

```cpp
// 问题：倍速时音频变调或静音
// 解决：使用 FFmpeg atempo 滤波器
bool MediaDecoder::initAudioFilterGraph() {
    // 创建滤波图：abuffer → atempo → abuffersink
    audio_filter_graph_ = avfilter_graph_alloc();
    
    // abuffer (音频源)
    avfilter_graph_create_filter(&audio_buffer_src_ctx_, 
        avfilter_get_by_name("abuffer"), "in", args, nullptr, audio_filter_graph_);
    
    // atempo (变速)
    std::string filter_desc = buildAtempoFilterChain(playback_speed_);
    avfilter_graph_parse_ptr(audio_filter_graph_, filter_desc.c_str(), 
        &inputs, &outputs, nullptr);
    
    // abuffersink (音频接收)
    avfilter_graph_create_filter(&audio_buffer_sink_ctx_,
        avfilter_get_by_name("abuffersink"), "out", nullptr, nullptr, audio_filter_graph_);
    
    avfilter_graph_config(audio_filter_graph_, nullptr);
}

std::string MediaDecoder::buildAtempoFilterChain(float speed) const {
    if (speed == 1.0f) return "";  // 1.0x 时 bypass
    // atempo 只支持 0.5-2.0x，需要级联实现更大倍速
    if (speed > 2.0f) {
        return "atempo=2.0,atempo=" + std::to_string(speed / 2.0f);
    } else if (speed < 0.5f) {
        return "atempo=0.5,atempo=" + std::to_string(speed / 0.5f);
    } else {
        return "atempo=" + std::to_string(speed);
    }
}
```

#### 使用方法

- **打开文件**：`open(path)` - 初始化解码器
- **解码视频包**：`decodeVideoPacket(packet, frames)` - 从视频包获取解码帧
- **解码音频包**：`decodeAudioPacket(packet, frames)` - 从音频包获取解码帧
- **跳转**：`seek(seconds)` - 跳转到指定时间
- **倍速**：`setPlaybackSpeed(speed)` - 设置播放速度
- **获取信息**：`getMediaInfo()` - 获取媒体元数据

### 3.4 MediaDatabase - MySQL 媒体库

#### 技术栈

- MySQL Connector/C++ 8.0
- SQL (PreparedStatement, 事务)

#### 核心逻辑

**1. 连接管理 (Debug/Release 兼容)**

```cpp
// 问题：Debug 模式下连接数据库崩溃（STL 二进制不兼容）
// 解决：使用 ConnectOptionsMap + 建议 Release 模式
bool MediaDatabase::connect(const std::string& host, const std::string& user,
                             const std::string& password, const std::string& database) {
    try {
        driver_ = sql::mysql::get_mysql_driver_instance();
        sql::ConnectOptionsMap connection_options;
        connection_options["hostName"] = host;
        connection_options["userName"] = user;
        connection_options["password"] = password;
        connection_options["schema"] = database;
        connection_options["port"] = 3306;
        connection_options["OPT_RECONNECT"] = true;
        connection_ = driver_->connect(connection_options);
        return connection_ != nullptr;
    } catch (const sql::SQLException& e) {
        last_error_ = std::string("连接失败: ") + e.what();
        return false;
    }
}
```

**2. 路径查询 (`getMediaByPath`)**

```cpp
// 用途：加载文件时检查是否已在数据库中
bool MediaDatabase::getMediaByPath(const std::string& path, MediaInfo& info) {
    sql::PreparedStatement* pstmt = connection_->prepareStatement(
        "SELECT * FROM media_library WHERE file_path = ?"
    );
    pstmt->setString(1, path);
    sql::ResultSet* rs = pstmt->executeQuery();
    bool found = false;
    if (rs->next()) {
        readMediaFromResultSet(rs, info);
        found = true;
    }
    delete rs;
    delete pstmt;
    return found;
}
```

**3. 自动同步逻辑**

```cpp
// MainWindow.cpp 中的调用
if (db_connected_) {
    MediaInfo info = player_->getMediaInfo();
    MediaInfo db_info;
    if (database_->getMediaByPath(path, db_info)) {
        // 已存在：同步数据库状态
        info.db_id = db_info.db_id;
        info.is_favorite = db_info.is_favorite;
        info.title = db_info.title;
        info.tags = db_info.tags;
    } else {
        // 不存在：插入新记录
        int id = database_->addMedia(info);
        info.db_id = id;
    }
    player_->setMediaInfo(info);
    database_->recordPlayHistory(info.db_id);
}
```

#### 使用方法

- **连接数据库**：`connect(host, user, password, database)`
- **添加媒体**：`addMedia(info)` - 插入新记录
- **查询媒体**：`getMediaById(id)` / `getMediaByPath(path)`
- **更新媒体**：`updateMedia(info)` - 更新收藏状态等
- **播放历史**：`recordPlayHistory(media_id)` - 记录播放
- **获取收藏**：`getFavorites()` - 获取收藏列表

---

## 4. FFmpeg音视频处理

### 4.1 核心概念

FFmpeg处理媒体文件的核心数据流：

```
媒体文件 → AVPacket(压缩包) → AVFrame(原始帧) → 像素/音频数据
         解封装(av_read_frame)    解码(avcodec_send/receive)
```

**四个核心结构体**：


| 结构体               | 含义      | 类比    |
| ----------------- | ------- | ----- |
| `AVFormatContext` | 文件格式上下文 | 书的目录  |
| `AVCodecContext`  | 编解码器上下文 | 翻译官   |
| `AVPacket`        | 压缩数据包   | 压缩的包裹 |
| `AVFrame`         | 解码后的帧   | 打开的包裹 |


### 4.2 代码学习路线

**第一步**：阅读 `MediaDecoder.cpp` 的 `open()` 函数

以下是简化的调用顺序。实际打开前先分配格式上下文并安装中断回调，再按源类型设置输入选项。

```cpp
// 打开、探测、初始化解码器：
avformat_open_input(&format_ctx_, filename, nullptr, nullptr);  // 1.打开文件
avformat_find_stream_info(format_ctx_, nullptr);                  // 2.探测流信息
avcodec_find_decoder(codec_params->codec_id);                     // 3.找解码器
avcodec_alloc_context3(codec);                                     // 4.创建上下文
avcodec_parameters_to_context(codec_ctx_, codec_params);           // 5.复制参数
avcodec_open2(codec_ctx_, codec, nullptr);                         // 6.打开解码器
```

**第二步**：阅读 `decodeVideoFrame()` 函数

```cpp
// 解码循环的核心：
while (av_read_frame(format_ctx_, packet) >= 0) {           // 读取压缩包
    if (packet->stream_index == video_stream_index_) {       // 过滤视频流
        avcodec_send_packet(codec_ctx_, packet);              // 发送给解码器
        avcodec_receive_frame(codec_ctx_, frame);             // 获取解码帧
    }
}
```

**第三步**：理解色彩空间转换

```cpp
// 视频解码后是YUV格式，OpenGL需要RGB
sws_scale(sws_ctx_,           // 转换上下文
    frame->data,              // 源数据（YUV）
    frame->linesize,          // 源行跨度
    0, frame->height,         // 起始行和行数
    rgb_data, rgb_linesize);  // 目标数据（RGB）
```

### 4.3 关键知识点

- **时间基(Time Base)**：FFmpeg用分数表示时间单位，`av_q2d()` 转为秒
- **seek操作**：必须seek到关键帧（`AVSEEK_FLAG_BACKWARD`），然后继续解码
- **刷新缓冲区**：seek后必须 `avcodec_flush_buffers()` 清除旧帧
- **文件结束**：发送 `nullptr` packet可刷新解码器中的剩余帧

### 4.4 输入类型与可取消 I/O

1. 从 `PlaybackSource.h` 和 `PlaybackSource.cpp` 看三类输入的策略。直播和点播共用 I/O 基础设施，但分别描述暂停、EOF、队列满和恢复落点。点播初始能力不会从 URL 或已知时长推断出可 seek、可倍速或可原位恢复。
2. 从 `MediaIo.h` 和 `MediaDecoder::open()` 看一次打开尝试怎样拥有取消对象。打开、探测和每次读取分别设置单调时钟期限；FFmpeg 回调只读取原子状态和时钟。取消后不复位该对象，收尾关闭格式上下文后再释放它。本地文件不套网络读取期限。
3. 从 `readPacketResult()` 看读包结果：包、暂时无包、EOF、超时、主动取消和其他错误各自保留 FFmpeg 返回码。结果分类负责描述这一次读取，正常 EOF 排空和直播恢复属于控制器策略。
4. 从 `PlaybackSnapshot.h` 看 UI 如何按值读取状态、能力和媒体元信息。媒体库只回写匹配请求编号的本地库字段；读取快照不持有解码或生命周期锁。

### 4.5 播放命令与输出标签

主窗口把打开和停止提交给 `PlayerController`，定时读取快照。打开命令先发布新的请求编号和取消对象。`supervisorLoop()` 完成旧连接的取消、音视频线程回收和解封装关闭，然后取最新的打开命令。

`PlaybackEpoch` 包含用户请求编号、连接尝试编号和播放代次。解复用线程把当次标签和包一起推入 `PacketQueue`。工作线程使用出队时获得的标签进行解码和提交，seek 或变速刷新后旧包不能继承新代次。`VideoWidget` 在接收和绘制时检查标签。seek 可保留最后绘出的画面，只有当前标签的帧提交后，快照才会标记本代有视频输出。

### 4.6 读包锁与音频设备线程

supervisor 打开媒体后缓存所选音视频流的 time_base。worker 用其把 PTS 的刻度转换为秒。阻塞读包只操作 supervisor 拥有的格式上下文，音视频 worker 可以同时消费已有队列。解码、排空和本地定位引起的编解码器刷新仍受编解码锁保护。

音频线程在自己的作用域内创建和销毁 AudioOutput。本地文件暂停保留未写入 PCM 的帧偏移及设备里已提交的数据，继续从该偏移写入；直播暂停则释放整次连接和设备，见 4.10。seek 提升代次，旧 PCM 失效，音频线程在新一代开始前重置设备。每次采样从同一份 padding 推出已播时长和待播时长，按代次发布给视频同步、倍速刷新和界面统计。

### 4.7 关窗与线程回收

`MainWindow::closeEvent()` 第一次收到关窗请求时忽略事件，封闭入口并发出取消。窗口继续处理 Qt 事件，定时检查播放和转码是否收尾；满足条件才再次关窗。这样 `VideoWidget` 等控件在工作线程最后一次访问期间仍然存活。

`PlayerController::requestShutdown()` 在命令锁下丢弃待打开的请求、取消活动 I/O 并清除输出标签。FFmpeg 的中断回调退出阻塞调用后，supervisor 中止队列唤醒消费者、回收音视频线程，再关闭解码器和输入资源。最后才发布完成信号，主窗口析构时接回线程句柄。普通停止仍允许随后打开新文件，关窗进入的终止状态则不可恢复。

### 4.8 直播入口与混合播放列表

打开网络媒体时，用 `QUrl` 严格检查 RTSP 地址的结构，由 `PlaybackSource` 保存原始编码、源类型和 TCP/UDP 选项。列表、快照和错误提示只使用派生的协议标签；只有打开输入的代码需要原始地址。列表按源对象切换，文件路径和直播 URL 不经过同一个本地文件入口，媒体库同步也只接受本地请求。

直播没有可定位的总时长。界面按快照区分文件进度与直播计时；控制器同时检查源类型，拒绝对直播执行定位或改速。直播按 1.0 倍运行，本地文件的倍速偏好保留，切回文件时恢复。TCP/UDP 的选择只传给 FFmpeg 的 RTSP 输入选项，与界面的控制能力分开。

### 4.9 RTSP 首包、首段声音和首帧

打开和探测完成后，直播先进入 `Buffering`。播放器拿到第一份解复用包时只登记首包；视频包要等到 FFmpeg 标记为关键且未标损坏的包才开始送解码。关键包标志是提示，解码后仍检查帧的损坏标记，跳过的损坏帧与 A/V 同步丢帧分开统计。

有音轨时，第一段成功写入 WASAPI 的 PCM 建立音频媒体时间基准，声卡已播放的采样量驱动后续视频同步。首次对齐时，能够换算的 PTS 也未必与另一轨共享起点：如果首个有效视频 PTS 与此时的音频进度相差超过 1 秒，就给视频建立到音频时钟的偏移，保留视频后续帧之间的间隔。纯视频把第一帧的有效 PTS 对齐到本连接的单调时钟，之后只等时间戳的差值；初始 PTS 再大，也不会变成起播要等待的时间。

音频实际写入声卡、视频被当前会话的控件接受，各自只记一次；需要的轨道都就绪才进入 `Playing`。首输出期限从探测完成后计算，持续收到没有可用画面的包也不能延长期限。首帧绘制由 Qt 的 OpenGL 绘制路径按相同会话标签另记；频谱视图可以继续播放而不绘制视频，留存的静态画面也不算新会话输出。四个里程碑的时间都从当前连接尝试开始算；自动重建会清空这些事件，显式用户请求起点另用于记录连接的相对开始时间。

### 4.10 直播暂停为何需要新请求

本地文件暂停会保留解码器、队列和播放位置；直播暂停采用断开策略。控制器在命令锁内先发布取消并中止队列，撤销原连接和媒体代次的输出归属，将状态改为 `Paused`。已显示的静态帧可以保留，但旧 worker 不能再提交新视频、频谱或进度。Qt 线程只投递命令；音频设备仍由音频 worker 停止和释放，supervisor 等待 worker 退出并关闭解码器。

`is_session_active` 表示 supervisor 还在打开输入或占用、收尾会话资源，不直接等同于网络连接是否存在。因此界面在暂停命令后先显示正在断开，观察到收尾完成后才显示已断开。暂停期间没有待打开命令，直播计时冻结。已成功打开的 RTSP 输入在关闭时给 TEARDOWN 写入单独的 250 ms 期限，取消标志保持不变，也不等待服务端回应；否则 UDP 服务端可能在控制连接断开后仍保留会话。这只用于关闭阶段，不重新允许读包。结束消息是尽力发送，部分握手失败或服务端不响应时仍以本地资源按时释放为准。

继续和“回到直播”复用内部保存的源值及网络选项，创建新的 request ID、I/O 取消对象和连接时钟；新连接重新从关键包开始，首包、PCM、视频提交与绘制重新登记。内部带锁的打开辅助函数避免在已持锁时再次调用公开打开接口。连续操作只保留最新待处理请求；旧连接先退出，才执行新打开。停止和关窗会清除内部源，迟到的继续或回到直播不能使它复活。音量、特效和频谱偏好属于播放器设置，不随连接重置。

### 4.11 失败后的历史与当前输出

进入 `Failed` 时，声音线程和解码资源已经回收，但控件也必须同步撤销旧连接的输出标签。只修改状态文字会留下一个漏洞：未绘制的旧帧还能变成新画面，甚至旧标签的频谱仍被接受。直播失败收尾现在先保存已发生的首帧绘制时间，再撤销待绘制数据和连接/代次，清除当前视频有效标记。已绘制的静态画面可以留下；历史首包、PCM、提交和绘制记录不证明当前还在播放。

切源验收以实际音画输出为边界：先确认上一源有输出，再打开下一源，等待下一源自己的轨道与标签就绪。在不同视频尺寸、声音有无和大 PTS 的源之间切换，能检查旧元信息、PCM 时钟和待绘制数据是否串到新源。向控件提交旧标签应被拒绝；另行核对服务端 TEARDOWN 和声卡释放，避免只凭客户端状态声称旧连接已经退出。

### 4.12 直播有限恢复策略（3.1）

`LiveRecovery` 把故障判定、预算状态机和可取消等待分开。分类器使用源类型、应用状态、操作阶段和原始错误码：主动取消不算网络故障；明确的参数、认证或解码器问题终止重试，暂未发布的 404、临时拒绝的 429、直播 EOF 和读取/输出超时可以有限恢复。本地和点播不进入这套直播规则。应用已判定超时时，FFmpeg 原始返回码即使是 0 也照样保留，不能据此改成成功。

预算从首个可恢复故障开始，最多允许 3 次额外尝试，依次退避 1、2、4 秒。排出候选不计数，只有 `startAttempt()` 真正开始才增加计数；重复故障通知不会重排等待或增加次数。打开、探测和首输出都取“操作期限与剩余 45 秒总预算的较早者”，退避到达总期限也立即终止。

实际音画恢复后进入健康观察，不因打开成功清空预算。需要连续 30 秒所需轨道都有效输出、缓冲处于限界内，并在有可信媒体推进指标时没有持续积压，才能恢复可用次数和下一轮时间预算；本次用户请求的累计自动重试次数仍保留。没有可信时间戳用空值，仍可凭有效输出和受控缓冲恢复。面向每秒健康采样，超过 2 秒的观察空窗重新累计，避免两个相隔很久的快照冒充持续播放；3.2 每秒观测实际输出，并已通过真实 TCP/UDP 重启后的健康输出核验。正常持续出音画不会因旧 45 秒期限到达而被强行停播，但稳定满 30 秒前再次失败仍沿用原预算。

策略只在 supervisor 所在线程驱动，时间由调用方传入，因此测试可以直接推进到 45 秒或 30 秒。退避等待由请求独享的 `RecoveryWait` 使用条件变量等待，取消在短锁下发布并唤醒，覆盖检查与入睡之间的竞争；FFmpeg 的中断回调继续只使用 `MediaIoControl`，不会去等待这个锁。

3.1 先独立实现并验证策略；3.2 已将它接入实际连接流程，见下一节。队列限界事件已在 3.3 接入，见 4.14。自动连接共享本次用户请求的取消对象；显式重新打开、继续和手动回到直播各自创建新的取消对象与恢复预算。

### 4.13 实际自动重连与分轨输出保护（3.2）

先读 `PlayerController::supervisorLoop()`：一个外层循环处理用户请求，内层串行处理初始连接和自动重试。故障发生时启动预算，先停止、接回音视频 worker 并释放声卡，再关闭旧输入；收尾时间也消耗原预算。`retireLiveOutputLocked()` 保存已发生的绘制历史和冻结计时，清除旧连接/媒体代次及待绘制数据，只保留已经显示的静帧。随后 `RecoveryWait` 在不持快照锁时等待退避；每 200 ms 更新倒计时，用户取消通过条件变量立即唤醒。

实际启动下一次连接时，在用户命令使用的同一把锁内重新核对请求仍有效、计数并发布新的 `MediaIoControl`。因此停止不会只取消旧 I/O 而漏掉刚创建的新对象。自动重试保持 request ID，connection attempt ID 递增，generation 从 1 开始；重新打开、继续及回到直播则创建新 request。新连接重新分配输入、解码状态和声卡，清空队列与元信息，重新建立关键包门控、PCM 媒体基准和视频单调时钟锚点，音量/特效/频谱及源选项继续保留。

再读 `MediaIoControl`：单次打开/探测/读取期限、恢复过程的总期限、首次输出期限以及音频/视频各自的输出期限彼此独立，FFmpeg 中断回调只读原子状态。活动轨道从探测完成后各有 10 秒期限；音频仅实际 PCM 写入刷新自己的期限，视频仅有效帧被当前标签接受时刷新自己的期限。两轨都恢复后撤销首次输出和本次打开的总时间限制，持续输出保护仍保留；否则恢复后正常播放到旧 45 秒时仍可能被错误中断。过期轨道不能靠一帧迟到输出把自己复活。

最后读 `demuxAndPlay()` 的 `record_live_output` 和 `update_recovery`：worker 在快照锁内登记真实输出，所需轨道齐备后进入 Playing；supervisor 每秒采样，最近 2 秒内各轨有输出、观察到的包数未超过当前预设阈值、声卡排队不超过 1 秒，并在媒体时钟可换算时推进至少 0.8x，才累计健康时间。时间域跳变撤销该次推进测量；缺失时间戳不能单独阻止预算恢复。连续 30 秒满足条件后清空本轮已用次数，累计实际重试次数保留。3.2 当时仅做包数观测；3.3 已将健康判据换成队列实际包数、字节和可信跨度的限界快照。完整相对积压指标留到阶段 4。

测试先看 `RecoveryTests` 的独立期限，再看 `ControllerTests` 的实际断开重连、1/2/4 秒次数耗尽、退避及第二次自动打开中的暂停/停止/切源/关窗取消、单轨停发和重建后轨道变化。首包、输入就绪、PCM、视频提交和绘制都属于当前连接；频谱隐藏视频时不要求绘制，静帧也不能当作新输出。

### 4.14 队列限界、Full 与可取消回压（3.3）

调用先到 `playbackPolicy()`：它按源类型生成队列策略，稳定直播每轨 512 包、音频 2 MiB/视频 16 MiB、跨度 2 秒；低延迟参数为 256 包、1/8 MiB、750 ms，但完整低延迟 UI 尚未开放。本地限额为 0，保留原有两个活动队列都超过约 80 包时暂停读取的行为；点播策略仍是 Backpressure，输入入口留后续阶段。`supervisorLoop()` 等旧线程退出后清空新连接的队列和统计；`runRequest()` 探测成功后用缓存的音视频 time_base 配置 `PacketQueue::reset(limits, time_base)`，不让 GUI 或队列跨线程访问 AVStream。

随后 `demuxAndPlay()` 读到选中包，音频直接调用内部 `enqueue`，视频先通过已有关键包门控。`enqueue` 根据源策略调用 `PacketQueue::push()`；直播立即返回，本地不套直播限额，未来点播可使用 WaitForSpace。等待模式调用前必须释放播放器快照/命令锁，队列内部的条件变量等待也原子释放队列锁，否则用户取消和消费者出队都可能被阻塞。

`push()` 在同一把队列锁中核对 abort/finish/revision，先判断单包是否过大，再计算“加入这个包之后”会不会超过包数、payload 或可信跨度。没有空间时直播返回带具体限界维度的 Full；单包本身过大返回 PacketTooLarge，等待模式也不会等一个永远装不下的包。只有能够接受时才 `av_packet_clone()` 并插入，随后更新占用/峰值，再在锁外唤醒消费者。Full、过大或取消不克隆原包，分配失败由临时独占指针释放引用，不把拒收包静默跳过。

时间戳由 `timestampCandidateLocked()` 先选择 DTS，缺少 DTS 才回退 PTS，并用缓存 time_base 换算。负 DTS 和很大的绝对 PTS 可以正常使用；减法先转 long double，避免整数极值溢出。缺失、倒退、相邻大跳变、DTS/PTS 基准切换或 epoch 变化会重新建立测量域；3.4 补充已知包间隔下的短时缺口判定，见 4.15。队列中仍有旧域、缺失或跳变包时，`spanLocked()` 返回不可用，不能把不相关的时间戳相减。旧域前缀消费完后，同域可信后缀可重新报告跨度。跨度指排队包首尾时间差，不包含最后一个包的持续时长，也不是端到端延迟。

消费者调用 `pop()` 时，在队列锁内取走条目并扣减包数/字节，释放锁后唤醒等待空间的生产者，再把包引用及原 epoch 移交给消费者。这样出队包不受后来队列清空影响。`finish()` 拒绝新包但允许排空，空消费者和生产者都会被唤醒；`abort()` 则立即释放仍排队的引用并同时唤醒两类等待者，实际解码/声卡资源仍由原 worker 收尾。`reset()` 清空引用、峰值和本连接事件，递增 revision；等待者记住入睡前的 revision，即使 abort 后马上 reset，旧等待也不能把包投进新连接。无参数 reset 保留配置供同连接刷新；新连接和切回文件必须显式更换配置。

拒收结果返回 `enqueue` 后，Full/PacketTooLarge 成为应用级 `MediaReadResult`，原始 FFmpeg 码为 0，不伪造一个协议错误。直播分类器把 Full 映射为可恢复 QueueLimit，把单包过大映射为致命 PacketTooLarge；本地与点播不进入直播重连规则。Full 先启动原恢复预算，再中止两个队列、接回 worker 和关闭输入；次数/45 秒上限、可取消退避均沿用 3.2。音频停止导致视频等待主时钟时，视频队列可能先积压到跨度限额，因此可以在音频 10 秒期限之前以明确的 Full 原因重建。

最后 GUI 通过 `getPlaybackSnapshot()` 取得队列锁内一致的 stats 副本，不调用网络或 WASAPI。Opening 会隔离旧连接的统计；当前/峰值按连接重置，Full 和超大单包按用户请求累计并跨自动尝试保留，手动重新打开再归零。`updateMediaInfoPanel()` 展示这些值及触发维度；超大单包在低延迟模式提示重新以稳定模式打开，稳定模式仍超限则提示不支持负载。队列 payload 限额不覆盖已经在 FFmpeg 解析、解码器、在途帧或设备中的内存。

测试从 `QueueTests` 的三种限界、时间戳异常、引用计数、并发原子入队与两类等待者唤醒开始，再到 `ControllerTests` 的真实 RTSP 单轨突发、共享预算耗尽、Full 退避取消和 FU-A 重组超 16 MiB 单包。旧正常播放夹具改为限界内供包，超限突发保留专门用例，避免用放宽生产阈值让旧测试通过。

### 4.15 稳定模式故障矩阵与短暂停包修复（3.4）

验收从真实 RTSP 服务端的行为开始区分故障。`RtspBlackhole::sendContinuous()` 能保持控制连接并暂停媒体时间，也能停止一轨 RTP、让时间戳继续前进；两者都不使用客户端主动暂停代替故障。`serve()` 另提供 401/403 致命拒绝、404/429 暂时响应，以及打开、探测、读取各自的黑洞。每个用例核对原请求/连接/代次、真实 PCM/视频输出、错误阶段、实际额外连接次数和远端收尾，而不是只看 Playing 或读到包。

原来的 10 秒时间戳跳变容差遗漏了约 2 秒停包：队列里可能只剩一个旧视频包，新包跨过缺失时间后就把首尾差推到 2 秒以上。这不是同等时长的压缩数据积压。`PacketQueue::timestampCandidateLocked()` 现在在锁内用 packet.duration 或已接受包的正常间隔建立节奏基准；超过至少 1 秒且超过正常间隔八倍时撤销测量域，节奏未知仍使用原来的 10 秒容差。候选拒收不改变基准，缺失/换代也清除基准。普通连续包的相邻间隔没有变化，仍按原来的包数、字节和 2 秒跨度硬限界返回 Full；回归同时验证了两种情况，不能以扩大容量掩盖短暂停包问题。

恢复后的音频也不能沿用旧的连续映射。设备的 played_seconds 只累计实际提交并播放的采样，源 PTS 却可能跳过停包丢失的两秒。音频 worker 的 `output` 回调记录上一段实际提交 PCM 对应的预期下一 PTS；直播可信 PTS 偏离超过 1 秒时，先由音频线程读取 padding，等旧 PCM 完整播完，再调用 `AudioOutput::reset()`。等待不持快照锁/解码锁，约每 5 ms 检查请求取消、代次和 I/O/输出期限，最多等待 1 秒；读取或重置失败走明确音频错误。取消则立即退出，不投递旧声音。

设备重置后，worker 清空本地音频基准与 FFT，短暂发布当前代次的“尚无音频位置”；只有新 PCM 确实写入后，才按新 PTS 和归零的设备采样量重新建立时钟。输入、解码器、request/attempt/generation 均不重建，首输出历史也不重复计数。“本连接音频时间戳重建”单独加一，不能混入自动重试或 Full。该分支仅用于直播，本地文件继续保持原来的定位、倍速和设备归属。

GUI 每 200 ms 调用 `getPlaybackSnapshot()`。所需轨道超过约 1 秒没有新输出时，这个函数只在返回的按值快照中派生 Buffering/is_playing=false，不修改 supervisor 的播放意图，不关闭输入，也不影响故障预算；实际输出重新新鲜后返回 Playing。`updateMediaInfoPanel()` 将对应轨道标为输出中断、等待恢复。打开/读取和每轨 10 秒保护仍是恢复边界，不能把 UI 的缓冲提示当成已发生重连。

分类统计的验证使用真正的 H.264 输入：`setVideoSignal()` 发送落后时间戳以产生同步丢帧，再发送截短 IDR，经 FFmpeg 实际解码得到损坏帧并跳过。用例分别确认 Drop 和 corrupt_frames_skipped 增长，另一类计数、Full、超大单包与自动重试保持原值。Drop、损坏跳过、音频时间戳重建按连接统计；Full、超大单包和实际额外连接按显式用户请求累计，不能统称网络丢包。

`testRealRecoveryTimeBudget()` 运行真实单调时间及真实 RTSP 连接：首次故障后两次恢复各不足 30 秒，在原预算约 42.5 秒时再断开，最后 4 秒候选退避被 45 秒总期限截断。只计两个真正开始的额外连接，未开始的第三候选不计数。这补充了策略可控时间和 400 ms I/O 期限测试，证明短暂成功没有悄悄清空真实恢复预算；正常输出自身仍不受旧 45 秒期限强行截断。

---

### 4.16 成套直播预设、声卡实际容量与失败回退（4.1）

入口仍是 `PlaybackSource::networkLive()` 保存播放项设置，`playbackPolicy()` 按源类型选择策略。直播的打开/探测/读取期限、首输出及分轨输出期限、三维队列限额、音频请求和 RTSP 重排参数现在统一来自 `livePresetSettings()`，不再在控制器和声卡后端分别写常量。本地文件继续使用原有预读与 350 ms 请求，HTTP 点播也不继承直播限额；RTMP/SRT 在阶段 5 接入，不能收到 RTSP 专属选项。

| 参数 | Stable | LowLatency（4.1 接入，4.3 开放界面） |
| --- | --- | --- |
| 打开 / 探测 / 读取 | 5 s / 5 s / 5 s | 5 s / 5 s / 3 s |
| 首输出 / 活动轨道无输出 | 10 s / 10 s | 10 s / 10 s |
| 每轨包数 | 512 | 256 |
| 音频 / 视频 payload | 2 MiB / 16 MiB | 1 MiB / 8 MiB |
| 可信时间戳跨度 | 2 s | 750 ms |
| WASAPI 请求 | 350 ms | 100 ms，初始化失败可回退 350 ms |
| RTSP/UDP max_delay / reorder_queue_size | 500 ms / 512 包 | 100 ms / 128 包 |
| RTSP 帧率估算帧数 | FFmpeg 默认 | 8 帧 |

`MediaDecoder::open()` 只对 RTSP/UDP 传 `max_delay`（内部 microseconds，直接写微秒整数）和 `reorder_queue_size`（包数）。打开后从实际加载的 FFmpeg 格式上下文和私有 AVOption 回读并核对，缓存的是实际配置值，不能拿这些值冒充实时积压或全链路延迟；TCP 没有 UDP 重排观测，close/重开会清掉缓存。参数语义见 [FFmpeg RTSP 协议文档](https://ffmpeg.org/ffmpeg-protocols.html#rtsp)。

本轮实测还发现：样片以低延迟参数起播时，默认探测缓存集中吐包，音频队列约 33 包后触发 750 ms 跨度限界。仅对低延迟 RTSP 将 `fps_probe_size` 设为 8 后解决短时起播；稳定模式和本地文件保留默认探测。它只减少帧率估算样本，不跳过格式/轨道探测，不启用 nobuffer，不丢参考帧，也不放宽队列限额。8 帧是首批 H.264/AAC 样片的工程校准值，不能保证所有可变帧率输入的估算精度；字段和默认分析逻辑见 [FFmpeg 8.0 AVFormatContext](https://ffmpeg.org/doxygen/8.0/structAVFormatContext.html) 与 [avformat_find_stream_info 实现](https://ffmpeg.org/doxygen/8.0/demux_8c_source.html)。

延长观察后，推流端日志显示它在握手延迟约 0.6 秒后，以 1.05 倍速追赶发送。媒体主时钟按约 1.00 倍速前进，队列跨度因此持续增长并最终 Full；进一步减少帧率探测不能消除发送速率差，故保留 8 帧。正常实时验证显式使用 `-readrate_catchup 1 -readrate_initial_burst 0`，而原默认追赶发送的 Full 证据仍保留，不能把它混入正常 1.00 倍速场景。参数意义见 [FFmpeg readrate 文档](https://ffmpeg.org/ffmpeg.html#Main-options)。4.1 对持续快送仍执行既有硬限界/有限恢复，提前根据相对积压返回直播留给 4.3。

`PlayerController::demuxAndPlay()` 在音频 worker 中创建 `AudioOutput`，把选中预设的请求及取消查询传给 `init()`。`init()` 先校验正数和单位转换溢出，再初始化当前线程 COM、默认端点和客户端；保留共享模式 16 位 PCM 及自动格式转换。毫秒乘 10000 后成为 WASAPI 的 100 ns 单位。只有第一次 `Initialize` 失败且存在 fallback 时，才释放 render/audio client，再从保留的端点 Activate 新客户端，尝试一次 350 ms；格式、激活或取得实际容量失败不靠改变时长盲目重试。微软说明初始化失败后的同一客户端也可能无法再次初始化，因此必须释放重建，见 [IAudioClient::Initialize](https://learn.microsoft.com/en-us/windows/win32/api/audioclient/nf-audioclient-iaudioclient-initialize)。

取消查询检查请求取消、当前代次和直播期限：在初始化前、首次失败释放后、新客户端激活后和初始化成功后检查，取消即收尾且不继续回退。WASAPI 原生调用在当前调用返回后观察取消，不承诺强行中断驱动内部调用。设备初始化和释放不持快照锁/解码锁。`releaseClient()` 在设备线程 Stop 后依次 Release render/client 并清设备运行状态；`cleanup()` 再释放端点、枚举器、格式，平衡本线程的 CoInitializeEx。没有跨线程 COM 共享，也没有增加设备互斥锁。

成功后只用 `GetBufferSize()` 帧数除以当前 PCM 采样率记录实际容量，和请求值、最终尝试值、次数、首次/最终 HRESULT 分开保存于 `AudioBufferReport`。本机实际得到 100 ms = 4410 帧、350 ms = 15435 帧（44100 Hz）；其他设备须以实际返回为准，不能从请求值推断。状态栏 Buf 仍是当前 padding 对应的待播时长，不是设备总容量。

`bufferReport()` 只由音频 worker 读取并按值交给 `publish`：发布时短暂取得 snapshot_mutex，再核对 request/attempt/generation 及取消，匹配才写入快照。GUI 的 `updateMediaInfoPanel()` 只读快照，显示原始请求、最终尝试和实际容量，回退成功明确显示 100→350 ms；回退失败不显示成功容量。暂停/失败可保留“最近初始化”历史，同连接 seek 不丢设备容量；新请求和自动连接尝试清掉旧报告，避免切到纯视频文件还显示上路声卡容量。

`AudioOutputTests` 用真实设备 COM 代理注入首次 Initialize 失败，核对旧客户端先 Release 才 Activate 新客户端，并真实执行后续 350 ms 初始化和 PCM 写入；另覆盖两次失败、回退前取消、非法时长/溢出和格式失败不回退。控制器用例核对四组预设/传输的真实 PCM 和暂停/切源隔离，界面用例只注入诊断快照检查文案。故障注入不代表本机硬件自然拒绝了 100 ms。本轮只完成成套参数及必要观测；相对积压指标、持续积压恢复和低延迟公开入口仍按 4.2～4.3 推进。

---

### 4.17 接收秒窗、DTS 媒体推进与相对滞后（4.2）

观测入口放在 `PlayerController::demuxAndPlay()`：supervisor 从 `readPacketResult()` 得到选中的音视频 AVPacket 后立即记录单调到达时间，再在入队前记接收量。因等待关键帧而未入队的视频包仍是已经收到的包，触发 Full 的最后一个包也计接收；统计不等于入队成功数。只累计 packet.size 的压缩 payload，不含网络头、容器头、side data 或 FFmpeg 内部尚未返回的探测/预读流量，所以 Rx 是应用接收口径，不是网卡码率。非选中轨和空 payload 不计；带坏包标记的 payload 计流量，但不刷新有效包龄或可信 DTS。

`runRequest()` 在实际媒体探测后调用 `LiveReceiveMonitor::reset()`，有选中视频就固定以视频为参考，否则使用音频。supervisor 用打开时缓存的流 time_base 将 DTS/duration 转为秒；缺少 DTS 不以 PTS、播放位置或另一轨时间戳代替。B 帧的呈现顺序可与解码顺序不同，不能用 PTS 回退误判媒体推进；DTS/PTS/duration 的单位与缺失约定见 [FFmpeg 8.0 AVPacket](https://ffmpeg.org/doxygen/8.0/structAVPacket.html)。

`LiveReceiveMonitor` 不持媒体对象、线程、计时器或锁。控制器沿用 snapshot_mutex 保护 reset、recordPacket、finish 和 snapshot；记录前核对请求仍活动且 request/attempt/generation 匹配。固定八个一秒槽只保存 payload/包数及最后参考点，空间不会随播放时长增长。秒窗按本连接单调起点对齐，采用左闭右开的区间；累计只在真正收包时增加，右边界的包属于下一秒。`snapshot(now)` 只做有界纯计算，返回最近结束的一秒，窗口码率为 payload 字节数乘 8。未满一秒为不可用，已完整静默一秒才是零；重复 GUI 刷新不增加窗口编号，也不改变采样边界。即使 supervisor 阻塞在 FFmpeg，GUI 仍能得到零码率、增长的包龄，不需要额外采样线程。

参考 DTS 的计算与接收窗口分开。第一次可信参考点建立本连接的时间戳锚点，至少预热两秒并确认有实际推进后才输出指标。令左右边界前最后一个同域可信 DTS 为 D_left/D_right，窗口单调时刻为 T_begin/T_end，第一参考点为 T_anchor/D_anchor：

```text
媒体推进速率 = (D_right - D_left) / (T_end - T_begin)   // 完整一秒窗口
相对滞后变化 = (T_end - T_anchor) - (D_right - D_anchor)
```

正常 1.00x 输入通常接近 1.00x；0.50x 输入会增加相对滞后，快送可以产生负值。这里比较的是应用接收到的媒体时间与本机单调时间相对各自锚点的变化，不知道捕获时刻、服务器积压或初始链路延迟，不能将“相对滞后 80 ms”解释为现在只落后服务器 80 ms。边界前最后一个帧的采样粒度也会影响数值；不插值合成未收到的 DTS。

缺少 DTS、非法 time_base、非有限 DTS、坏包、重复或回退 DTS 都撤销当前测量域，清掉锚点和推进值，但不清真实接收字节/包数。已知包节奏时，超过至少一秒且超过正常间隔八倍的前跳也撤销测量域；节奏未知保留十秒容差，与队列测量的保守原则一致。DTS 超过三秒不新鲜则显示过期和不可用；之后收到包要重新预热。新鲜音频不能掩盖参考视频失效。`timestamp_domain` 仅标识观测基准变化，不修改播放器 generation，也不增加 Full、Drop、损坏跳过或重试。

`getPlaybackSnapshot()` 在已有快照锁内取得接收值副本，GUI 的 `updateMediaInfoPanel()` 与 `updatePlaybackControls()` 使用同一份快照。详情显示窗口包数/码率、窗口龄、本连接累计、有效包龄、参考流/不可用原因、DTS 新鲜度、推进及相对滞后。直播状态栏保留协议/预设所在的状态文本和 Rx/重连/FPS/A/V/Drop 摘要；队列、设备总容量与当前声卡待播 padding 放入详情，本地状态栏仍保留原来的队列/Buf。1280×720 原生窗口验证文字完整可见，不把所有详情堆到状态栏。

暂停或故障退出时，`retireLiveOutputLocked()` 调用 `finish()` 冻结最近连接的接收历史，状态栏 Rx 显示不可用；历史包龄不继续增长成“仍在接收”的假象。新请求和自动尝试先清空旧观测，探测后重新选参考流，累计字节/包数、秒窗及 DTS 锚点都按连接重置；自动重试总数、Full 等原有请求累计仍按其原口径保留。取消后迟到读包通过活动状态/标签校验被拒绝，旧对象没有新线程或包引用需要 join/释放；FFmpeg、队列和 WASAPI 的原有取消与收尾流程保持不变。

独立 `LiveReceiveMonitorTests` 用显式时钟核对秒窗边界、轮询独立、静默零值、有限历史、0.5/1.0/1.5x、负/大绝对 DTS、缺失/跳变/重复/非法 DTS、视频优先、三秒过期、重定锚及历史冻结。实际 RTSP TCP/UDP 用例在读包阻塞期间核对这些展示，再验证恢复预热、手动重接、暂停和本地切源；自动重连用服务器实际发送量核对接收累计清零且请求重试累计仍为 1。此编号提供观测，不新增自动积压重连，不修改恢复预算健康判定；持续候选/撤销/重接和公开低延迟入口留在 4.3。

---

### 4.18 持续积压候选、共享恢复预算与低延迟入口（4.3）

调用从 `MainWindow::openNetworkMedia()` 开始：打开对话框默认稳定/TCP/自动重连，新增模式选项；确认后调用 `createRtspSource()`，将预设、传输和自动选项按值保存到播放项。稳定入口 `createStableRtspSource()` 保留并转调通用校验。`livePresetSettings()` 集中提供两套参数，只有 LowLatency 带 `LiveBacklogSettings`；`playbackPolicy()` 把它交给控制器。本地文件和稳定模式没有主动积压策略；关闭自动重连也会禁用该策略。继续直播、手动回到直播和自动连接都沿用原播放项配置，不热改活动输入。

`requestOpenLocked()` 清理旧请求并建立新请求统计，重置 `LiveBacklogPolicy`。supervisor 自动尝试只重置当前连接策略、接收窗口和基准，保留本次请求累计的候选、撤销、重接请求及实际自动重试。`runRequest()` 完成选轨后重置接收观测；有视频就使用视频 DTS，没有视频才使用音频，不拿播放位置或音频推进替代失效的视频参考。

`demuxAndPlay()` 中的 `update_recovery()` 先调用 `update_backlog()`，在读包前和完成记录/入队后的安全点驱动策略。包返回后先写接收观测、处理硬限界，再解开快照锁评估积压，使刚收到的无效 DTS 或换域能先撤销候选；Full/输出期限等已发生的故障仍按自己的类型退出。GUI 刷新只读策略结果，不运行策略，不会因为刷新更快而增加有效观测。

`LiveBacklogPolicy::observe()` 是纯策略，无线程、I/O、锁或媒体引用。它校验连接仍活动、参考为 Ready、所有指标有限、DTS 龄不超过三秒、最新完整窗口龄小于一秒、该窗口边界时基准已预热两秒。窗口号必须与连接单调起点相符；同一窗口只消费一次，缺失窗口不补算。`LiveReceiveStats::baseline_age_seconds` 提供基准年龄，减去窗口龄得到窗口结束时的预热年龄；仅容忍纳秒级浮点舍入，不放宽阈值。

候选规则严格为相对滞后增长 **>1.5 秒**、媒体推进 **<0.8x**。第一次满足记录窗口结束边界，后续连续有效窗口增加次数及实际持续时间；必须同时满足至少三秒、至少三次观测才返回一次 `request_reconnect`。例如第 6/7/8 秒三次样本只跨两秒，不能触发；第 9 秒第四次样本才跨满三秒。边界来自连接起点加窗口号，不使用 GUI 或读包到达时刻，以免调度抖动缩短确认时间。

滞后回落、回到阈值内、推进恢复到至少 0.8x、参考失效/过期、基准或参考轨变化、有效窗口中断都会撤销原候选；变化后的新域或缺口后的新窗口可以从零开始独立候选。`last_sequence_` 在无效样本时也记下，防止同窗恢复后又补一次有效观测。`cancel(UserCancelled/ConnectionEnded)` 锁住该连接的取消状态，之后的迟到观察不能重新产生候选，只有下次 `reset()` 解除。已经发出的请求不重复计为候选撤销。

锁与取消沿用既有机制：`receive_monitor_` 和 `backlog_policy_` 都由 `snapshot_mutex_` 保护。`update_backlog()` 在锁内核对 request/attempt/generation、取消及直播期限，读取观测、推进策略和增加计数；事件日志在锁外写出。`getPlaybackSnapshot()` 只返回副本。GUI 的暂停/停止/切源/关窗在同一快照锁内调用 `cancelCurrentLocked()`，同时取消 I/O、可取消退避令牌和积压候选，再通过原有队列 abort 唤醒消费者；没有另建恢复线程，也不会在 GUI 线程关闭 FFmpeg 或声卡。

触发时 supervisor 返回 `MediaReadStatus::LiveBacklog`，由 `classifyLiveFailure()` 归类为可恢复的 `Backlog`，应用事件的 FFmpeg 错误码为 0。随后走已有退出路径：故障当场启动共享恢复预算，设置 workers_done、abort 两个队列、释放当前 AVPacket、join 音视频 worker；声卡在音频所属线程释放，`runRequest()` 再关闭 decoder/输入，完成旧连接收尾后才进入可取消退避。积压、EOF、Full 和输出失活都使用同一 `LiveRecoveryBudget` 的三次额外尝试、45 秒及 1/2/4 秒规则。

预算只在实际各轨输出持续、缓冲有界且连续健康三十秒后恢复。`update_recovery()` 使用可信接收 DTS 的推进率判断是否至少 0.8x，避免播放时钟仍前进时慢输入被误判健康；DTS 不可用时保持空的推进判定，按实际输出及有界缓冲恢复，不因缺少 DTS 永久耗尽。输出标记来自实际 PCM/视频提交，不以收包或打开成功替代。

`updateMediaInfoPanel()` 解释当前候选状态、有效次数/持续时间、累计候选/撤销/重接请求及最近撤销原因，`recoveryFailureLabel()` 显示持续积压。候选请求和实际启动连接分开：第四次积压请求可能因三次预算耗尽进入 Failed，但实际自动连接始终只有三次。新连接重新预热，相对滞后回到小值只证明换了锚点，不能证明绝对延迟已经降低。

验证分三层：七项纯策略测试用显式时钟检查严格边界、重复窗口、撤销与粘性取消、真实 monitor 输入以及 Full/积压混合预算；实际 RTP 控制器测试覆盖 TCP/UDP 慢输入恢复、短暂候选撤销、参考失效、稳定/自动关闭、次数耗尽、候选及退避取消；原生主窗口使用实际 MediaMTX、用户样片、WASAPI 和 GL 验证公开入口、重新输出及三十秒预算恢复。全量 129 项 CTest 通过。正常实时四组合通过；慢速样片 UDP 首轮曾先触发输出超时，保留为负向证据，之后同条件的诊断和原程序各复测一次通过，未为通过测试改动产品超时或重排参数。完整弱网/耐久对照继续按 4.4 验收。

---

### 4.19 预设对照、真实弱网与验收口径（4.4）

`testPresetJitterWithdrawal()` 按同一流程运行稳定/低延迟 × TCP/UDP 四组实际 RTP 用例。`RtspBlackhole::setFramePeriod(80ms)` 只改变发送间隔，媒体时间仍每帧推进 40 ms，控制器实际得到约 0.5x 的接收推进。测试等待真实 Playing、推进 <0.8x、滞后 >1.5 秒；低延迟还必须已经产生候选，而稳定模式维持策略关闭。恢复 40 ms 发送后，等待推进达到 0.8x、低延迟候选撤销，再持续 3.2 秒核对旧候选没有重接。纯视频使这组边界测试不依赖声卡时序，真实双轨另由原生主窗口验证。

测试不直接调用策略或改写诊断快照。`requestOpen()`、包接收、monitor 及策略均走生产链路；GUI 事件循环轮询 `getPlaybackSnapshot()` 的按值结果，读快照不会增加观测。最后要求 `stopAsync()` 在 100 ms 内返回、两秒内会话退出且服务端远端会话为零，真实 accept 始终只有一次。控制器仍用快照锁发布取消标记及撤销候选，I/O 中断检查和可取消退避分别观察原子标记/条件变量；队列 abort 清除包引用并唤醒等待，supervisor 等待 worker 退出，声卡由音频所属线程释放，测试没有增加新锁或恢复线程。

`testLiveBacklog()` 新增 UDP 耗尽变体，按真实慢送跨四个连接持续满足积压条件，核对同一用户请求的四次候选/重接请求、仅三次实际额外尝试、Full 为零、Backlog 分类及 FFmpeg 错误码为零。Failed 且本地 worker 退出之后，允许服务端再处理至多一秒的 TEARDOWN，不能用本地退出时刻冒充远端已收尾；最终远端必须为零。CMake 将四组短暂慢送和 UDP 耗尽加入自动回归，全量 134 项通过，无失败/跳过。

原生验证用 Windows FFmpeg 8 将原样片按明确 1.00 倍速复制发布到 Ubuntu MediaMTX，再由公开打开对话框选择预设/传输，使用实际 WASAPI 和 GL。逐秒记录接收、DTS、候选、队列、padding、输出龄、重试、Private Bytes、线程和句柄。阶段包括正常输出、约两秒延迟抖动后解除、约 35 秒 1.6 Mbit/s 合成带宽不足、解除规则后手动回到直播，以及切回本地 350 ms/暂停继续和关窗。内存样本只解释本轮状态变化，不代替 5.3 的长时耐久。

弱网规则只管理本轮创建的链路：确认 ens33 为既有默认 fq_codel 且没有分类器后，用 add 创建独立 prio/netem；未匹配流量走普通 band。TCP 精确匹配播放器连接的目的端口，自动尝试的新连接由测试进程 PID 对应套接字重新登记；UDP 匹配本轮 RTP 服务源端口。SSH、发布连接和 loopback 不进入最终规则。删除前比较本轮记录的完整配置，归属变化则拒绝删除；正常/异常退出清理自有服务进程和规则，核对默认 qdisc、分类器及 loopback 恢复，不覆盖用户现有配置，也不新增永久 sudo 设置。

首轮 TCP 规则只按服务端口匹配，覆盖了推流 ACK；收窄后仍需区分延迟抖动与包重排。netem 的 tfifo 可能因不同包的发送时刻而改变顺序，因此短暂延迟抖动的对照增加 FIFO 子队列，原重排场景保留为负向证据。netem 的发送端限速还受调度/TSQ 影响，1.6 Mbit/s 是实验配置，不等于测得的真实链路容量；应用损坏帧统计也不是网卡丢包率。机制和限制见 [tc-netem 手册](https://man7.org/linux/man-pages/man8/tc-netem.8.html)。

验收区分三种行为：正常 LAN 不使用恢复；短暂扰动可以先 Buffering，解除后恢复，若真实触及低延迟硬限界则允许有分类、有限的一次恢复，不能要求所有短扰动绝不重接；持续退化按实际 DTS 证据或 I/O/输出/Full 分类共用原预算。本轮低延迟 TCP 在短扰动时先发生一次 Full，持续带宽不足又产生积压请求，合计只启动三次额外连接并因次数耗尽 Failed，验证了两类故障确实共用预算。稳定模式没有主动积压策略，仍受限界与失活保护；UDP 参考失效时不伪造 Backlog。

相对画面比较使用同一发布者在编码前烧入帧号和媒体 PTS，两个原生窗口同时接该 TCP 流，再成对读取 GL framebuffer。八对截图的双帧读取间隔约 2.8～5.1 ms；抽核第 0/3/7 对，低延迟分别领先 12/11/12 帧，即约 400/367/400 ms，设备容量实测 350/100 ms。共同源时标免除了机器时钟差，但该结果仍含特定编码、预设、排队和采样因素，不能把窗口内音频位置直接相减或据此给出绝对端到端延迟。辅助流改用保留 B 帧并复制原 AAC 后取得对照；首种零 B 帧/重新编码 AAC 的辅助流曾在低延迟起播时达到音频跨度上限并有限失败，两次结果都保留，不为辅助实验放宽产品上限。

一次 UDP 弱网解除后的手动接入出现持续同步丢帧，后续五轮正常接入诊断及最终对照未复现，原因仍未定位。诊断仅在项目外控制器副本增加时钟日志，未将未经证实的同步重定锚修改带入产品。阶段 4 的功能对照和已知限制在本编号交付；长时耐久继续按 5.3 验收，既有本地 EOF 基线保持单独记录。

---

### 4.20 RTMP / SRT 适配、探测缓存与首帧元信息（5.1）

公开入口 `openNetworkMedia()` 在确认时调用 `createLiveSource()`；原始 URL 仅进入内存中的 `PlaybackSource`。RTSP 继续保留兼容工厂，RTMP 和 SRT 走相同的播放请求、supervisor、解复用、分轨解码和输出流程。界面禁用不适用的 TCP/UDP 控件，安全标签由协议/预设枚举生成；HTML、播放列表和错误不会拼回主机、streamid 或口令。网络源仍不进入数据库，点播尚未接入。

`parseSrtOptions()` 按原始 `&` 查询项识别 `mode/transtype/latency/rcvlatency/peerlatency` 及旧别名 `tsbpddelay`，与 FFmpeg 8 的大小写敏感键匹配一致。百分号解码及小写仅用于发现伪装键，不用于重写 URL；受控键的非原名、重复及别名冲突直接拒绝。模式只接受 caller/live，延迟用 `from_chars` 要求完整十进制且允许 FFmpeg 的未指定值 -1；在微秒转换到 libsrt 有符号 int 毫秒前检查范围。未知参数保持原字节，由 FFmpeg 处理。源对象缓存校验后的纯数值，`playbackPolicy()` 在音频/快照路径只复制配置，不重新解析或分配查询字符串。

`livePresetSettings()` 仍是整组预设的唯一数值来源。RTMP 稳定/低延迟缓冲为 1000/200 ms；SRT 默认 latency 为 1500000/400000 µs。任一显式 URL 延迟会使整组预设延迟失效，而非只覆盖同名一项；例如只写 rcvlatency 时，policy 不再附加 latency。RTSP UDP 重排、RTMP 缓冲和 SRT 延迟分别适用，不相互叠加。三协议继续共用声卡 350/100 ms、队列维度、I/O 期限、积压判断和三次/45 秒恢复预算。

`MediaDecoder::open()` 在当前运行库中枚举 RTMP/SRT 输入协议，固定使用 FLV/MPEG-TS demuxer，再设置最小协议白名单。RTMP 固定 `rtmp_live=live` 和 `listen=0`，不设置会隐式启用监听的 RTMP `timeout`；SRT 固定 caller/live，只有 URL 未指定延迟时才传预设 latency。打开后使用公开 `av_opt_get_int(pb, ..., AV_OPT_SEARCH_CHILDREN)` 检查实际 buffer、mode、transtype 和 latency 数值，不依赖 FFmpeg 私有 URLContext；核对失败按打开错误收尾。`LiveInputReport` 仅含数字，`runRequest()` 在当前 epoch 检查及既有快照锁内发布副本。

真实样片首次四组接入均因起播 Full 失败：仅减少低延迟帧率采样仍不足，FLV/TS 的默认分析把超过队列跨度的音频保存在探测缓存，之后集中交给生产队列。修正为只对这两种容器设置 `max_analyze_duration`：稳定 1 s、低延迟 250 ms；低延迟的 `fps_probe_size=8` 也统一用于三种直播。分析媒体时长不等于五秒墙钟探测期限，不开启 nobuffer、不丢探测包、不跳参考帧，也不扩大队列上限。本地文件、HTTP 契约和 RTSP 的分析媒体时长设置保持原行为。新增两协议/两预设 10 fps 回归，防止只用短 GOP/25 fps 测试流掩盖缓存问题。

较早结束探测可能已识别 H.264 轨道，但 SPS 尚未来到，尺寸为零、帧率仅是内部回退。`extractMediaInfo()` 增加 `frame_rate_known`；`convertVideoFrame()` 只从视频 worker 所属 codec context 复制尺寸、像素格式和有效标称帧率，不在 worker 访问仍由 supervisor 管理的 AVStream。`demuxAndPlay()` 在实际帧被接受、标签仍有效且持有既有快照锁的发布闭包中调用 `publishLiveVideoInfoLocked()`，只更新快照副本，旧连接不能补写新源信息。视频时间戳缺失时，局部回退步长也改用后来取得的有效帧率；GUI 未确认前明确显示等待首帧。新增一秒延后视频、音频先到的真实 SRT 回归，必须先观察未知信息，再验证尺寸和已知帧率补齐及完整重接控制链。

没有增加协议专属锁或恢复线程。用户操作和快照/标签仍由既有 `snapshot_mutex_` 串行化；取消先置 `MediaIoControl` 原子标记、abort 队列并唤醒条件变量，FFmpeg interrupt callback 中断 open/probe/read，退避条件变量被立即唤醒。supervisor 等待视频/音频 worker join 后关闭输入；WASAPI 客户端由音频线程释放。新输入选项在每次连接重建时重新核对，暂停/继续和手动回到直播建立新用户请求，自动恢复沿用原请求和共享预算。

测试夹具 `LiveProtocolServer` 使用 FFmpeg 自带 listener **输出**、固定 H.264 和实时 AAC 构造可控服务；listener 仅在测试代码出现，产品仍是客户端。系统端口表确认监听不消耗单客户端连接；原子 pause/revision/deadline 控制慢送、中断及重建，析构置停止并 join，RAII 释放 packet、编码器、AVIO 和封装。测试覆盖 URL/单位/优先级、实际 AVOption、双轨解码、打开/读取期限、三阶段取消、控制器恢复及公开 GUI 脱敏；真实 MediaMTX 则补足用户样片、WASAPI、GL 和服务重启证据。最终 160 项 CTest 无失败/跳过；用户样片五组原生窗口均通过正常音画、暂停/继续/回到直播、服务重启恢复和健康三十秒预算恢复，额外 SRT 显式参数跨重接保持。原始失败记录与最终成功结果共同保存在项目外验证目录，网络整合见 4.21，长时耐久仍按 5.3。

单位、模式和 URL 解析约束依据 [FFmpeg 协议文档](https://ffmpeg.org/ffmpeg-protocols.html) 及 [FFmpeg 8 libsrt 实现](https://github.com/FFmpeg/FFmpeg/blob/n8.0.1/libavformat/libsrt.c)、[RTMP 实现](https://github.com/FFmpeg/FFmpeg/blob/n8.0.1/libavformat/rtmpproto.c)，最终以本机已加载运行库的 AVOption 核对和实际读流结果验证。

---

### 4.21 直播整合、本地控制与 EOF 当前基线（5.2）

`LocalMediaFixtures` 在每个用例的独占临时目录生成 24 秒三类文件：raw I420/PCM 的 AVI 双轨、PCM WAV 纯音频和 I420 AVI 纯视频。`writeMedia()` 按 15 fps 写入视频，每个视频间隔对应 2940 个 44100 Hz 双声道采样，左右声道分别为 440/660 Hz 正弦而非静音；带索引且时长一致，使定位和实际速率可验证。Output RAII 释放 packet、AVIO 和封装，构造失败也释放；QTemporaryDir 仅回收自己的目录。测试默认用系统临时目录，本轮用 `MEDIASTUDIO_TEST_DATA_ROOT` 指到项目外验证目录。窗口先析构/关闭，再删除文件，避免 worker 仍读文件时清理。

`testWindowLocalRegression()` 从列表打开三个轨道类型，等待实际 PCM 写入/视频提交，核对能力、时长和本地 350 ms 请求。之后实际操作音量滑块与静音槽，暂停观察位置稳定，进度条定位 25% 到 6 秒，再调用快捷键共用的相对定位助手前进两秒。每次 seek 都必须推进 generation，但保留 request/connection，旧帧和频谱被标签拒绝。0.5×、2×、1×分别在暂停位置重建代次，再按单调时钟观察 900 ms 的实际媒体推进；这能发现只改变选择值、跳到预读尾部或音频 atempo 未生效的问题。最后循环特效、切频谱、停止、从头重播并真实关窗。

`testWindowLocalEof()` 从实际播放定位到 24 秒文件的 95%，要求至少继续播放 850 ms，四秒内进入 Ended 且会话已回收，再从列表创建新请求重播。该测试补上“结束后可重播”的当前基线，不把时间直接改成结尾或伪造 Ended。原生用户样片三类五秒切片及完整原样片最后两秒，也均进入 Ended、声卡归零；0.2 记录的有声 EOF 挂起在本轮材料中未复现，历史记录仍保留，不能归因成本编号修复了 EOF 算法。现有 `sample_device()` 以 padding ≤5 ms 判定尾端排空，音频主时钟与容器的最长轨道时长可能略有差异；因此这次证明状态/资源退出，不宣称逐样本尾音已完整，严格排空继续按 6.4。

`testWindowLiveIntegration()` 为两预设各构造七种播放项：本地双轨、RTSP TCP、RTSP UDP、RTMP、带显式 rcvlatency 的 SRT、本地纯视频、本地纯音频。每个用例按十个选择步骤实际使用下一项、上一项和列表入口，等待新输出后核对选中行、完整标签、能力灰显、协议报告及媒体库请求归属。直播不能 seek/改速度，文件速度偏好 1.5×仍保留；从 SRT 切回 RTSP 不得保留 SRT 报告，从网络切回文件不得保留网络统计或 100 ms 请求。切本地及关窗后，所有真实远端会话必须为零；设置 Secret 标记并用 CTest 输出正则检查泄漏。

这些回归未增加播放锁或线程：命令和快照仍由 `snapshot_mutex_` 串行化，I/O 原子取消、队列 abort/条件变量及可取消退避保持公共链路。切源只发布新请求并取消旧请求，supervisor 在锁外等待 worker 退出；WASAPI 在音频线程析构，输入关闭后才开始下一次请求。用例等待 Qt 事件和按值快照，不在锁内睡眠或直接改写生产快照；TestWindow 异常析构也会回收线程，随后才释放临时素材和测试服务。

原生测试进一步使用用户样片、真实 WASAPI/GL，在同一主窗口完成两预设各七种源/十次选择，观察新帧、频谱变化及旧标签拒绝。三类本地控制另核对实际速度；暂停留帧后逐个验证七种特效的像素，灰度需实际成为灰度，其他有色效果需改变帧。中性亮度/对比度的浮点运算在本机最多带来单通道一个量化级差异，首轮逐字节相等断言过严的失败保留，最终按 ≤1 色阶核对中性输出，恢复原始仍要求哈希一致，未改产品着色器。

MySQL ON 的原构建与项目外全新 OFF 构建均通过，测试窗口使用实际 OFF 分支；数据库模块和 SQL 保持原内容。验证关注构建可选性和网络不进入本地媒体库路由，不连接真实用户数据库执行写入。RTSP 两传输/两预设的原生定向弱网及服务重启与本节自动回归共同形成 5.2 整合证据；低延迟 TCP 的一次 Full 与后续积压请求共用三次额外连接后有限退出，规则解除后的手动接入及服务重启均恢复真实音画。测试服务重启的端口预检查按实际 TCP 复用方式处理关闭中的连接，RTP/RTCP 使用合法偶/奇端口，仍拒绝活动监听冲突；这些脚本修正没有改变播放器参数。最终规则、监听及服务进程清理并关闭本轮启动的 VM。合成网络实验及秒级资源样本不代替 5.3 的长时耐久。

---

### 4.22 资源探针、混合压力与长时窗口（5.3）

`sampleCurrentProcessResources()` 仅在测试代码中同步读取当前 PID，返回按值的时间点、Private Bytes、句柄数和线程数，任一 API 失败返回空值。Private Bytes 取 `PROCESS_MEMORY_COUNTERS_EX::PrivateUsage`，是进程的私有提交量，与 working set、GPU 显存和 PacketQueue payload 分别解释，定义见 [Microsoft 内存计数文档](https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-process_memory_counters_ex)。线程快照的 TH32CS_SNAPTHREAD 包含全系统线程，必须按 th32OwnerProcessID 筛选；快照句柄用 RAII 关闭后再调用 GetProcessHandleCount，避免把探针自己的临时句柄计入。API 依据见 [线程快照](https://learn.microsoft.com/en-us/windows/win32/api/tlhelp32/nf-tlhelp32-createtoolhelp32snapshot) 与 [句柄计数](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesshandlecount)。计数来自相邻的 API 调用，不是一次原子化的全系统快照。

`testProcessResourceProbe()` 在创建 QApplication 前先暖探针，再提交并触及 16 MiB 内存、创建 64 个事件，要求 Private Bytes 至少增加相应提交量、句柄准确增加 64、线程不增加；RAII 释放后句柄/线程恢复，提交量回到允许的分配器余量内。这个校准证明探针能观察已知资源变化，不能据此证明播放器无泄漏。

`collectStoppedResources()` 在已经确认播放会话退出后，以至少五个观测覆盖 1.2 秒窗口，分别取私有提交量、句柄、线程的中位数。窗口期间持续派发 Qt 事件并确认会话不会复活。`testManagedControlStress()` 先暖齐七种文件/网络播放项及音频、频谱路径，停止后取基线；之后 28 次实际打开、每四次一次停止，合计 35 次切源/停止。再通过测试服务真实断开 RTSP TCP 两次、UDP/RTMP/SRT 各一次，要求同用户请求的 attempt 2 恢复 PCM/视频，随后停止。稳定和低延迟分别执行；停止中位数相对暖基线最多增加 8 个句柄、2 个线程，捕捉重复累积而保留少量系统池波动的余量。私有提交量同时记录但不简单套用队列限额，也不以两个端点宣称无泄漏。

测试服务和播放器处于同一 CTest 进程，其监听线程也计入资源基线；原生耐久另将播放器、MediaMTX 和推流器放在独立进程，明确只对播放器 PID 采样。播放器未增加资源采样线程或播放锁，窗口命令仍经 snapshot_mutex_ 串行化，I/O 原子取消、队列 abort/唤醒与退避取消复用已有链路。supervisor 在锁外 join worker，WASAPI 在音频线程析构，随后关闭输入；压力用例等待本地 worker 与真实远端会话都退出，最终关窗。临时素材在窗口析构后才由独占目录回收，探针快照、校准事件及 VirtualAlloc 块均有独立 RAII 归属。

长时核验使用用户样片按 1.00 倍速循环复制发布到本机隔离的 MediaMTX。三组并行调度中，每个案例都有独立服务和推流，自己的重启不打断其他组：稳定 TCP 30 分钟；低延迟 TCP、稳定/低延迟 UDP 各 10 分钟；RTMP/SRT 两预设各 5 分钟。连续段后各执行一次真实服务重启、35 秒健康输出及停止窗口，稳定 TCP 还执行五批混合控制与批后资源采样。短冒烟只校验驱动流程，不计入耐久时长。测试进程用作用域内执行状态请求防止系统自动休眠，退出恢复；未修改全局电源配置。

原生窗口避免抢焦点；每秒同步读取按值播放快照、资源及 GL framebuffer 哈希，记录探针耗时，读回不持播放锁。FPS 字段仍是提交帧率，framebuffer 证据不等于合成器或屏幕呈现频率。长跑将软件音量置零以免持续出声，仍经过实际解码和 WASAPI 写入/设备容量路径；有声样片与频谱像素已由 5.2 验证。CSV 分开记录暖停止、正常、恢复、混合控制和最终停止；正常段前 120 秒按预先约定排除出稳态趋势，并同时保留全段数据、分钟中位数、首尾窗口、斜率、句柄/线程及队列峰值。正斜率也可能由有限台阶造成，必须结合后段和停止窗口判断，不能单靠线性拟合命名泄漏；跨机弱网与同机长稳分别取证。

2026-11-26 首轮规定的八组连续段及各自一次真实服务重启均通过；正常段未出现 Full 或自动重试，稳定 TCP 的 30 分钟跨越原样片循环仍正常。RTMP 稳定模式最初五分钟的私有提交量包含台阶，额外独立延长至 15 分钟后，排除前两分钟的拟合斜率为 +0.281 MiB/分钟，末三分钟中位数约 289.09/289.26/289.39 MiB；该有限观察不能外推无限期无泄漏。稳定 TCP 连续段相应斜率约 +0.029 MiB/分钟；各进程绝对提交量不用于比较协议开销。首轮混合控制后的停止提交量确实持续增长，后续定位和处理如下；前后窗口见 SUMMARY 3.36。


原生图形资源是首轮明确未通过项：独立 20 批、100 次混合操作的停止提交量从约 262 MiB 增至 450 MiB，空闲一分钟不回落。关闭 COM 音频枚举或频繁 GL 读回后仍复现；单独取消特效/频谱切换以及额外 glFinish 也没有消除。真正无 GL 对照的五批停止约 73～75 MiB，因而不能把增长直接归于网络包队列、音频输出或某一个特效。第一版隐藏窗口仍调用 QWidget::grab，截图间接触发 GL 初始化，不能当成无 GL 对照；修正版去掉截图、强制读回和对话框，另核对初始化日志为零。

项目外通过 [HeapSummary](https://learn.microsoft.com/en-us/windows/win32/api/heapapi/nf-heapapi-heapsummary) 对比堆内已分配/已提交量；已分配量约 54 MiB 平稳。再以 [VirtualQueryEx](https://learn.microsoft.com/en-us/windows/win32/api/memoryapi/nf-memoryapi-virtualqueryex) 只读记录页状态，发现同一约 1 GiB 预留区域在相邻两批新增提交约 7.5 MiB，不能混淆预留和实际提交。首轮子进程断点中的 Qt QBackingStore/rhiFlush → glTexImage2D → nvoglv64.dll 只证明存在图形分配，包含初始化噪声，不能单凭它把全部增长归于纹理上传。

2026-11-27 将重现缩到仅链接 Qt 的空白 `QOpenGLWidget`：固定尺寸/FBO，只清屏刷新，不链接播放器、FFmpeg 或音频；每轮创建并 join 32 个空 `std::thread`，40 轮共 1,280 个线程。默认线程优化下，暖态至结束空闲约 101.8→192.6 MiB，线程计数仍返回原位。控制阶段的 VirtualAlloc 断点捕获到多个新线程在 Windows 加载器初始化 → nvoglv64.dll → 64 KiB 提交的栈；这定位到驱动线程初始化的持续保留，而不是队列未释放或仍存活的播放器线程。导出符号只能定位模块/加载阶段，不能由最近的导出函数名推断驱动内部实现。手动解绑 WGL、debug context/debug 回调和同步 debug 输出均未消除本机增长。

用临时独占应用配置逐项对照，只有关闭 `OGL_THREAD_CONTROL_ID`（0x20C1221E，DWORD 2）有效：相同 1,280 线程，暖态至结束约 107.31→107.27 MiB；仅关闭事件日志选项仍增长约 90.8 MiB。临时配置逐个恢复，全局原值核对不变。随后用同名 EXE 的两个目录验证标记条件：配置目录约 -0.04 MiB，另一目录仍约 +90.63 MiB。当前驱动仍是 NVIDIA 621.01；这是已验证的程序兼容规避，不声称修复厂商二进制、所有驱动或所有内存台阶。

维护工具 `tools/nvidia_opengl_compat.py` 从 `main()` 创建 `NvApi()` 会话，再按命令调用 `inspect()`、`apply()` 或 `restore()`；后两者也先读取关联/备份，结束时统一 `close()`。它不加入播放器启动/构建链路，也没有新的播放器线程、播放锁或取消逻辑。接口与枚举依据 [NVIDIA 官方 NVAPI SDK](https://github.com/NVIDIA/nvapi/blob/main/nvapi.h)、[设置定义](https://github.com/NVIDIA/nvapi/blob/main/NvApiDriverSettings.h) 和 [QueryInterface 标识](https://github.com/NVIDIA/nvapi/blob/main/nvapi_interface.h)：

- `NvApi.__init__()` 从 Windows 系统目录加载 nvapi64.dll，显式声明参数类型并校验结构大小/版本；设置联合体按 SDK 四字节对齐。Initialize/Unload 和 CreateSession/DestroySession 成对，初始化失败与 with 异常退出也释放会话；释放不会隐式恢复配置。
- `inspect()` 用 EXE **完整路径**查询实际匹配的应用配置，不回退裸文件名，避免绕过 `NVDRS_APPLICATION_V2.fileInFolder`。新建配置以 EXE 文件名加目录内唯一标记限定范围；已有单应用配置保持原有绑定，拒绝对共享/全局配置写入。
- `apply()` 先用 `write_backup()` 将原设置/覆盖来源和配置归属完整写入临时文件、flush/fsync，再原子替换备份；成功后才写目录标记和待保存设置，保存并重新读取核对程序值与全局原值。备份有 prepared/applied/restored 状态，中断后保留原状和清理依据；重复应用不能覆盖未恢复备份。
- `restore()` 先校验备份和标记归属，并确认当前仍是本工具写入的显式用户覆盖；只有数值相同但已改成继承/预定义也拒绝覆盖。原本有用户覆盖就恢复该值；原本继承/预定义则删除本工具增加的覆盖，恢复继承关系，避免把历史全局值写死。新建配置仅在仍是本工具的一个应用/一个设置时删除；标记已丢失可按备份找到孤立配置，标记被别人改过则拒绝。用户后来修改线程优化或扩展配置时，保留现场并拒绝覆盖，不强制重置。保存成功后只删除本工具拥有的单个标记并将备份标为 restored。

工具只绑定必要的单配置写接口，没有全局重置或全局写接口；不要并行运行维护写命令。持久生效的是驱动程序配置，Git 回退需另外执行 restore，且清理/移动 EXE 前先恢复。使用方法见 USAGE 6.11；原生长时与 100 次混合操作的处理后复测见 SUMMARY 3.36，短离屏压力仍不能代替真实 GPU 核验。

处理后八组原规定时长及服务重启恢复全部通过，正常段 Full/重试和正常/恢复质量异常采样均为零。额外两轮 100 次操作仍看到可回落台阶，因此再延长到 200 次：首/末批停止约 180.45/184.30 MiB，最终空闲一分钟约 184.13 MiB，后 20 批范围约 183.93～202.18 MiB、斜率 -0.120 MiB/批；原先约 9.64 MiB/批的持续累积已消除。不能把有限台阶全归于同一原因，也不能从这些窗口外推任意时长/所有驱动无泄漏。临时测试配置已恢复，只保留当前构建目录中播放器的兼容项，全部自有测试/服务进程退出；最终数据及中断后完整重跑记录见 SUMMARY 3.36。

首轮全量回归出现一次本地双轨倍速断言失败，当时失败速率尚未打印。日志已移到断言前，补齐起止位置、单调耗时、请求/连接/代次及音频状态；没有放宽阈值或修改播放实现。单项连续 20 轮、三类媒体各 20 轮并行重复均通过，随后全量 171 项复跑通过。原失败仍保留且原因未定位，不将复跑通过描述为已修复。

---

## 5. OpenGL视频渲染

### 5.1 渲染管线

```
顶点数据 → 顶点着色器 → 光栅化 → 片段着色器 → 帧缓冲
  (VBO)    (变换位置)    (生成像素) (计算颜色)   (显示)
```

### 5.2 代码学习路线

**第一步**：理解 `VideoRenderer.cpp` 的 `createGeometry()`

```cpp
// 全屏四边形：4个顶点覆盖整个屏幕
// NDC坐标范围：[-1, 1]
float vertices[] = {
    // 位置(x,y,z)     // 纹理坐标(s,t)
     1.0f,  1.0f, 0,   1.0f, 0.0f,  // 右上
     1.0f, -1.0f, 0,   1.0f, 1.0f,  // 右下
    -1.0f, -1.0f, 0,   0.0f, 1.0f,  // 左下
    -1.0f,  1.0f, 0,   0.0f, 0.0f,  // 左上
};
```

**第二步**：理解纹理上传

```cpp
// 每帧视频数据上传到GPU纹理
glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, width, height,
    GL_RGB, GL_UNSIGNED_BYTE, data);
```

**第三步**：学习片段着色器特效

打开 `VideoRenderer.cpp` 中的 `fragment_shader_source`，逐个特效阅读：

```glsl
// 灰度效果 - 最简单的特效
float gray = dot(color.rgb, vec3(0.299, 0.587, 0.114));
// 为什么是这三个数？这是人眼对红绿蓝的感知权重
// 人眼对绿色最敏感(0.587)，红色次之(0.299)，蓝色最弱(0.114)

// 边缘检测 - Sobel算子
// 计算水平和垂直方向的亮度梯度
// 梯度大的地方就是边缘
float gx = -tl - 2.0*l - bl + tr + 2.0*r + br;  // 水平梯度
float gy = -tl - 2.0*t - tr + bl + 2.0*b + br;  // 垂直梯度
float edge = sqrt(gx*gx + gy*gy);                  // 梯度幅值
```

### 5.3 关键OpenGL概念


| 概念      | 作用          | 代码中对应               |
| ------- | ----------- | ------------------- |
| VAO     | 存储顶点属性配置    | `glGenVertexArrays` |
| VBO     | 存储顶点数据      | `glGenBuffers`      |
| Shader  | GPU程序       | `glCreateShader`    |
| Uniform | CPU→GPU参数传递 | `glUniform1i/f`     |
| Texture | 图像数据        | `glGenTextures`     |


---

## 6. 音频处理与可视化

### 6.1 FFT算法学习

**阅读文件**：`AudioVisualizer.cpp` 的 `fft()` 函数

FFT将时域信号（振幅随时间变化）转换为频域信号（振幅随频率变化）：

```
时域：          频域：
  /\  /\        |
 /  \/  \  →   |  |     |
/        \      |__|_____|___
 时间轴          频率轴
```

**关键步骤**：

1. **位反转排列**：重排输入数据，为分治做准备
2. **蝶形运算**：合并两个N/2点DFT为N点DFT
3. **旋转因子**：`W_N^k = e^(-2πik/N)`，复数运算

### 6.2 窗函数

```cpp
// 汉宁窗：使信号两端平滑衰减到0
window_[i] = 0.5 * (1.0 - cos(2.0 * M_PI * i / (FFT_SIZE - 1)));
```

**为什么需要窗函数？**

- FFT假设输入信号是无限周期的
- 实际只取有限长度，直接截断会产生频谱泄漏
- 窗函数使两端平滑衰减，减少泄漏

### 6.3 频谱柱状图

```cpp
// 将FFT结果分组为bar_count_个频段
// 使用对数缩放：低频段更精细（人耳对低频更敏感）
// dB归一化：20*log10(magnitude)，映射[-60,0]dB → [0,1]
```

---

## 7. MySQL数据库集成

### 7.1 连接流程

**阅读文件**：`MediaDatabase.cpp` 的 `connect()` 函数

```cpp
// 三步连接：
driver_ = sql::mysql::get_mysql_driver_instance();  // 1.获取驱动
connection_ = driver_->connect(url, user, password);  // 2.建立连接
connection_->setSchema(database);                      // 3.选择数据库
```

### 7.2 PreparedStatement防SQL注入

```cpp
// ❌ 危险写法（SQL注入风险）：
stmt->execute("SELECT * FROM media WHERE name = '" + name + "'");

// ✅ 安全写法（参数化查询）：
pstmt = connection_->prepareStatement("SELECT * FROM media WHERE name = ?");
pstmt->setString(1, name);  // 参数自动转义
```

### 7.3 数据库初始化

```bash
# 命令行执行
mysql -u root -p < sql/init_database.sql
```

### 7.4 在代码中启用数据库

编辑 `main.cpp`，取消以下行的注释：

```cpp
window.connectDatabase("127.0.0.1", "root", "你的密码", "media_center");
```

---

## 8. Qt GUI与多线程

### 8.1 为什么需要多线程

视频解码是**CPU密集型**任务，如果在 Qt 主线程（UI线程）中直接解码，界面会卡死。因此必须将解码放到独立线程。

### 8.2 实际线程模型（Qt 版本）

```
Qt 主线程                              播放线程 (playbackThread)
│                                      │
├─ QApplication 事件循环               ├─ av_read_frame() → 读取 AVPacket
├─ 处理鼠标/键盘/菜单事件              ├─ avcodec_send_packet() → 发送给解码器
├─ paintGL() → 渲染 OpenGL 帧          ├─ avcodec_receive_frame() → 获取 AVFrame
├─ update() 触发重绘                   ├─ 如果是音频帧：
│                                      │     swr_convert() → 重采样
│                                      │     atempo filter → 变速（可选）
│                                      │     audio_output_->playPCM() → WASAPI
│                                      │     推送 spectrum 给 AudioVisualizer
│                                      ├─ 如果是视频帧：
│                                      │     sws_scale() → YUV→RGB
│                                      │     video_widget_->setVideoFrame() → 存入缓冲
│                                      └─ 根据 pts 计算 sleep 时间 → 帧率控制
```

### 8.3 线程安全的 UI 更新

**Qt 规定：只能在主线程操作 GUI 控件。**

跨线程更新 UI 的正确方式：

```cpp
// ❌ 错误：直接在子线程修改按钮文字
btn_play_->setText("⏸");  // 可能崩溃！

// ✅ 正确：使用 QMetaObject::invokeMethod 回到主线程
QMetaObject::invokeMethod(this, [this]() {
    btn_play_->setText("⏸");
    statusBar()->showMessage("正在播放: xxx");
}, Qt::QueuedConnection);
```

### 8.4 生命周期互斥 —— 为什么用递归锁

`PlayerController` 的三个方法都需要加锁：

```cpp
bool PlayerController::loadFile(const std::string& filename) {
    std::lock_guard<std::recursive_mutex> lock(lifecycle_mutex_);
    stop();  // stop() 内部也要加同一把锁！
    // ... 打开新文件
}
```

如果用 `std::mutex`，`loadFile()` 持有锁后调用 `stop()`，`stop()` 再尝试加同一把锁 → **死锁**。

`std::recursive_mutex` 允许**同一线程多次加锁**，完美解决此问题。

### 8.5 三道关卡防止并发冲突


| 关卡  | 位置                                     | 作用                  | 机制                                      |
| --- | -------------------------------------- | ------------------- | --------------------------------------- |
| 第1道 | `MainWindow::requestLoadAndPlay()`     | 防止 UI 层快速切换产生并发加载请求 | `std::atomic<int> load_request_id_`     |
| 第2道 | `PlayerController::loadFile/play/stop` | 防止生命周期方法被多线程同时调用    | `std::recursive_mutex lifecycle_mutex_` |
| 第3道 | `PlayerController::playbackThread()`   | 防止旧线程在新文件加载后继续运行    | `std::atomic<int> session_id_`          |


### 8.6 同步机制对比


| 机制                          | 适用场景         | 代码中示例                                | 注意事项                        |
| --------------------------- | ------------ | ------------------------------------ | --------------------------- |
| `std::atomic<bool/int>`     | 简单标志位，无需复杂同步 | `playing_`, `paused_`, `session_id_` | 适合读多写少，无需锁开销                |
| `std::mutex`                | 临界区保护        | `seek_mutex_`, `load_mutex_`         | 注意死锁，尽量缩小锁范围                |
| `std::recursive_mutex`      | 同线程需要重复加锁    | `lifecycle_mutex_`                   | 性能略低于普通 mutex，仅在必须时使用       |
| `QMetaObject::invokeMethod` | 跨线程更新 Qt GUI | `MainWindow` 中的状态栏/按钮更新              | 必须指定 `Qt::QueuedConnection` |


---

## 9. 媒体转码

### 9.1 转码流程

```
源文件 → 解封装 → 解码 → 原始帧 → 缩放/重采样 → 编码 → 封装 → 目标文件
```

### 9.2 转码核心优化 (PTS 换算与兼容性)

**1. 时间戳 (PTS) 正确换算**

```cpp
// 核心逻辑：使用 av_rescale_q 进行输入时间基到编码器时间基的转换
out_frame->pts = av_rescale_q(frame->pts, in_time_base, enc_ctx->time_base);
```

**2. MP4/移动端最大兼容性**
强制视频编码器输出 `YUV420P` 格式，并延迟初始化 `sws_ctx` 到接收首帧时，确保转码生成的 MP4 在所有平台均可正常播放。

### 9.3 使用示例

```cpp
MediaTranscoder transcoder;
transcoder.transcode(
    "input.avi",           // 输入文件
    "output.mp4",          // 输出文件
    1920, 1080,            // 目标分辨率
    "libx264",             // 视频编码器
    "aac",                 // 音频编码器
    4000000,               // 目标码率 4Mbps
    [](float progress) {   // 进度回调
        printf("进度: %.1f%%\n", progress * 100);
    }
);
```

### 9.4 编码参数说明

- **preset**：编码速度 vs 压缩率权衡（ultrafast→slow）
- **CRF**：恒定质量因子（0=无损，18=高质量，28=中等，51=最差）
- **码率**：直接控制输出文件大小

---

## 10. 问题排查与调试思路（实战案例）

### 10.1 编译错误


| 错误信息                            | 原因               | 解决方法                                                          |
| ------------------------------- | ---------------- | ------------------------------------------------------------- |
| `无法打开 avcodec.h`                | FFmpeg头文件路径未配置   | 检查 `vcxproj` → `AdditionalIncludeDirectories`                 |
| `无法解析的外部符号 avformat_open_input` | FFmpeg lib 未链接   | 检查 `AdditionalDependencies` 添加 `avcodec.lib;avformat.lib;...` |
| `glewInit失败`                    | GLEW DLL 不在 PATH | 复制 `glew32.dll` 到 exe 目录                                      |
| Qt 相关编译错误                       | Qt 版本/路径不匹配      | 确认 Qt 6.11 MSVC2022 64-bit，检查 `QTDIR` 环境变量                    |


### 10.2 运行时 DLL 清单

运行前确保以下 DLL 在 exe 目录或 PATH 中：

```
avcodec.dll, avformat.dll, avutil.dll, swscale.dll, swresample.dll, avfilter.dll  ← FFmpeg
glew32.dll                                                                       ← GLEW
Qt6Core.dll, Qt6Gui.dll, Qt6Widgets.dll, Qt6OpenGLWidgets.dll                    ← Qt 6
```

---

### 10.3 播放倍速后音频静音

**排查步骤**：

1. 先确认 `atempo` filter 是否被正确创建：`avfilter_graph_create_filter()` 返回值检查。
2. 检查 filter graph 的输入格式是否与 `SwrContext` 的输出格式一致（采样率、声道布局、采样格式）。
3. 用 `av_log_set_level(AV_LOG_DEBUG)` 查看 FFmpeg 内部日志，观察 filter 是否报错。
4. 在 `1.0x` 时 bypass filter，确认原路径是否正常；若正常则说明问题在 filter 链路。

**学到的知识**：`atempo` 只接受 `AV_SAMPLE_FMT_FLT` 或 `AV_SAMPLE_FMT_FLTP`，如果输入 `S16` 会导致格式不匹配。

### 10.4 切换视频后播放卡顿（1-2 fps）

**排查步骤**：

1. **定位卡顿层级**：是解码慢？还是渲染慢？在 `playbackThread` 中加入计时日志。
2. **检查并发**：在 `loadFile` 入口处打印线程 ID，确认是否有多个线程同时调用。
3. **检查旧线程是否退出**：`stop()` 是否真正 `join()` 了旧线程？`session_id_` 是否生效？
4. **检查音频端点状态**：`AudioOutput` 是否残留了旧文件的采样率/声道数？
5. **尝试控制变量**：先禁用音频（注释掉 `audio_output_->playPCM()`），若只播视频不卡，则问题在音频链路。

**学到的知识**：WASAPI 共享模式下的 `IAudioClient` 对格式变化敏感，切换文件时可能需要重新初始化。

### 10.5 必须手动 pause/play 才能恢复

**排查步骤**：

1. 对比 "正常播放" 和 "卡顿播放" 时的 `PlayerController` 状态变量（`playing_`, `paused_`, `stop_requested_`）。
2. 检查 `playbackThread` 的 `while` 循环条件是否意外提前退出或进入死循环。
3. 在 `pause()` 和 `play()` 中加入状态打印，观察状态机是否进入异常状态。
4. 考虑时间戳问题：新文件的 `pts` 基准是否从 0 开始？如果 `pts` 跳变，帧率控制 sleep 可能计算为负数或极大值。

**学到的知识**：FFmpeg 不同文件的 `pts` 不一定从 0 开始，必须用 `av_q2d(time_base)` 正确转换。

### 10.6 调试技巧速查


| 技巧          | 操作                                                              | 适用场景             |
| ----------- | --------------------------------------------------------------- | ---------------- |
| FFmpeg 详细日志 | `av_log_set_level(AV_LOG_DEBUG)`                                | 解码器/filter 初始化失败 |
| 播放线程 FPS 计数 | 每 1 秒打印已解码帧数                                                    | 量化卡顿程度，区分解码/渲染瓶颈 |
| 状态机打印       | 在 `play/pause/stop/loadFile` 中输出 `playing_/paused_/session_id_` | 状态机异常            |
| 音频隔离测试      | 注释掉 `playPCM()` 调用                                              | 确认问题是否由音频引起      |
| OpenGL 错误检查 | 关键 GL 调用后加 `glGetError()`                                       | 纹理上传失败、着色器编译失败   |
| Qt 信号槽日志    | 重写 `event()` 或连接 `qDebug()`                                     | UI 事件丢失或重复触发     |


---

## 11. 核心概念速查表

### 11.1 FFmpeg 核心结构体


| 结构体               | 作用                 | 生命周期                                               | 本项目中的位置                                              |
| ----------------- | ------------------ | -------------------------------------------------- | ---------------------------------------------------- |
| `AVFormatContext` | 文件格式上下文，管理所有流      | `open()` 创建，`close()` 释放                           | `MediaDecoder::format_ctx_`                          |
| `AVCodecContext`  | 编解码器上下文，保存解码状态     | `open()` 创建，`close()` 释放                           | `MediaDecoder::video_codec_ctx_`, `audio_codec_ctx_` |
| `AVPacket`        | 压缩数据包（从文件读取的原始数据）  | `av_packet_alloc()` / `av_packet_unref()`          | `MediaDecoder::readPacket()`                         |
| `AVFrame`         | 解码后的原始帧（YUV / PCM） | `av_frame_alloc()` / `av_frame_free()`             | 每次解码后临时创建                                            |
| `SwsContext`      | 视频色彩空间转换上下文        | `sws_getContext()` / `sws_freeContext()`           | `MediaDecoder::sws_ctx_`                             |
| `SwrContext`      | 音频重采样上下文           | `swr_alloc_set_opts()` / `swr_free()`              | `MediaDecoder::swr_ctx_`                             |
| `AVFilterGraph`   | 音频滤波图（`atempo` 链路） | `avfilter_graph_alloc()` / `avfilter_graph_free()` | `MediaDecoder::filter_graph_`                        |


### 11.2 Qt 核心类


| 类                           | 作用                    | 本项目用法                                       |
| --------------------------- | --------------------- | ------------------------------------------- |
| `QApplication`              | Qt 应用程序入口，事件循环        | `main.cpp` 中创建                              |
| `QMainWindow`               | 主窗口，含菜单栏/工具栏/状态栏/停靠窗口 | `MainWindow` 继承                             |
| `QOpenGLWidget`             | 带 OpenGL 上下文的 QWidget | `VideoWidget` 继承，用于渲染视频                     |
| `QTimer`                    | 定时器，触发周期性事件           | `VideoWidget` 中 16ms 触发 `update()` 实现 60fps |
| `QMetaObject::invokeMethod` | 跨线程调用槽函数              | `MainWindow` 中子线程更新 UI                      |
| `QThread` / `std::thread`   | 多线程                   | `MainWindow` 用 `std::thread(detach)` 做异步加载  |


### 11.3 OpenGL 核心对象


| 对象      | 作用             | 创建/销毁函数                                      |
| ------- | -------------- | -------------------------------------------- |
| VAO     | 存储顶点属性配置       | `glGenVertexArrays` / `glDeleteVertexArrays` |
| VBO     | 存储顶点数据         | `glGenBuffers` / `glDeleteBuffers`           |
| EBO     | 存储索引数据         | `glGenBuffers` / `glDeleteBuffers`           |
| Shader  | GPU 程序         | `glCreateShader` / `glDeleteShader`          |
| Program | 着色器程序（顶点+片段链接） | `glCreateProgram` / `glDeleteProgram`        |
| Texture | 图像/视频帧数据       | `glGenTextures` / `glDeleteTextures`         |
| FBO     | 帧缓冲对象（离屏渲染）    | `glGenFramebuffers` / `glDeleteFramebuffers` |


### 11.4 关键设计模式


| 模式   | 本项目应用                                       | 解决的问题               |
| ---- | ------------------------------------------- | ------------------- |
| 请求去重 | `load_request_id_` + `requestLoadAndPlay()` | 连续切换媒体时避免旧加载结果覆盖新请求 |
| 单例   | `sql::mysql::get_mysql_driver_instance()`   | MySQL 驱动全局唯一        |
| 状态机  | `PlayerController` (playing/paused/stopped) | 播放生命周期管理            |
| 命令队列 | `MainWindow::requestLoadAndPlay()`          | 异步操作序列化、去重          |
| 观察者  | Qt 信号槽机制                                    | UI 与逻辑解耦            |
