#include "ProcessResourceProbe.h"

#ifdef _WIN32
#include <windows.h>
#include <psapi.h>
#include <tlhelp32.h>
#endif

std::optional<ProcessResourceSample> sampleCurrentProcessResources() noexcept
{
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS_EX memory{};
    memory.cb = sizeof(memory);
    if (!GetProcessMemoryInfo(GetCurrentProcess(), reinterpret_cast<PROCESS_MEMORY_COUNTERS*>(&memory), sizeof(memory)))
        return {};

    // 快照覆盖系统线程，但只计当前 PID。先关闭快照，再读句柄数，排除探针自身的临时句柄。
    std::uint32_t threads = 0;
    {
        const HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
        if (snapshot == INVALID_HANDLE_VALUE) return {};
        struct CloseSnapshot {
            HANDLE handle;
            ~CloseSnapshot() { CloseHandle(handle); }
        } close{snapshot};
        THREADENTRY32 entry{};
        entry.dwSize = sizeof(entry);
        if (!Thread32First(snapshot, &entry)) return {};
        const auto pid = GetCurrentProcessId();
        do { if (entry.th32OwnerProcessID == pid) ++threads; } while (Thread32Next(snapshot, &entry));
        if (GetLastError() != ERROR_NO_MORE_FILES || threads == 0) return {};
    }
    DWORD handles = 0;
    if (!GetProcessHandleCount(GetCurrentProcess(), &handles)) return {};
    return ProcessResourceSample{std::chrono::steady_clock::now(), memory.PrivateUsage, handles, threads};
#else
    return {};
#endif
}
