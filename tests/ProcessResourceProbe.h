#pragma once

#include <chrono>
#include <cstdint>
#include <optional>

// 仅测试使用的当前进程资源副本；Private Bytes 是进程提交量，不等于队列 payload 或工作集。
struct ProcessResourceSample {
    std::chrono::steady_clock::time_point captured_at;
    std::uint64_t private_bytes = 0;
    std::uint32_t handles = 0;
    std::uint32_t threads = 0;
};

// 同步读取当前 PID，不启动采样线程、不持播放锁；任一计数失败返回空值，不能用零冒充成功。
std::optional<ProcessResourceSample> sampleCurrentProcessResources() noexcept;
