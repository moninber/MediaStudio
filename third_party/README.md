# 第三方依赖

仓库提供项目源码、文档、配置示例和展示图片。Qt、FFmpeg、GLEW、MariaDB SDK 及构建生成的 DLL/EXE 由本机准备，不随 Git 提交。

| 依赖 | 本机验证版本 | 配置项 | SDK 目录内容 |
| --- | --- | --- | --- |
| Qt MinGW x64 | 6.11.0 | `MEDIASTUDIO_QT_ROOT` | `include/`、`lib/`、`bin/`、`plugins/`，包含 OpenGLWidgets |
| FFmpeg 开发库 | 8.0 | `MEDIASTUDIO_FFMPEG_ROOT` | `include/`、`lib/`、`bin/` |
| GLEW x64 | 2.3.1 | `MEDIASTUDIO_GLEW_ROOT` | `include/`、`lib/Release/x64/`、`bin/Release/x64/` |
| MariaDB Connector/C，可选 | 匹配 MinGW ABI | `MEDIASTUDIO_MYSQL_CONNECTOR_ROOT` | `include/mysql/`、`lib/libmariadb.dll.a`、`bin/` |

FFmpeg 需要 avcodec、avformat、avdevice、avutil、avfilter、swresample、swscale 的头文件与导入库。直播可用性还取决于实际运行库包含的 RTSP/TCP/UDP、RTMP 和 SRT 能力；程序启动日志会报告当前加载库的协议。

编译器必须与 Qt 套件匹配，本项目已验证 Qt MinGW 13.1 x64。不要把旧 MSVC Qt 或 C++ Connector 的头文件硬塞入编译参数；CMake 负责导入库与宏，编辑器读取它生成的编译数据库。

## 配置与部署

1. 将根目录的 `CMakeUserPresets.example.json` 复制为 `CMakeUserPresets.json`。
2. 修改 `local-sdk` 中的 SDK、编译器和 Ninja 路径；实际本机文件已在 `.gitignore` 中排除。
3. 运行 `tools/build-mingw.ps1`。默认开启运行库部署，构建后复制 FFmpeg/GLEW 依赖并调用 `windeployqt`。
4. 运行时保留完整输出目录，包括 DLL、`platforms/` 等插件目录。

数据库默认 OFF，播放器无需 MariaDB。启用时设置 `MEDIASTUDIO_ENABLE_MYSQL=ON` 并提供匹配工具链的 Connector/C，详见 [USAGE 8.3](../docs/USAGE.md#83-启用-cmake-数据库构建)。完整配置步骤见 [使用文档](../docs/USAGE.md#4-编译步骤)。
