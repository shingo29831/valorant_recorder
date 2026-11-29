#pragma once

#include "NativeRecorder.h"
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <string>

class FFmpegProcess;

constexpr int32_t kStartupIdle = 0;
constexpr int32_t kStartupInitializing = 1;
constexpr int32_t kStartupRunning = 2;
constexpr int32_t kStartupFailed = 3;

constexpr uint32_t kOutputSampleRate = 48000;
constexpr size_t kFramesPerChunk = 480;

struct RecorderSessionConfig {
    RecorderConfig configCopy{};
    std::string sysDevice;
    std::string micDevice;
    std::string chatDevice;
    std::string saveFilePath;
    std::string ffmpegCmd;
    std::string dfModelPath;
};

struct RecorderSharedState {
    std::atomic<bool> isRunning{false};
    std::atomic<int32_t> startupState{kStartupIdle};
    std::atomic<int64_t> actualStartTimeMs{0};
    std::atomic<int64_t> actualEndTimeMs{0};
    std::mutex processMutex;
    FFmpegProcess* activeProcess = nullptr;
};

inline std::string ResolveSessionLogPath(const std::string& saveFilePath, const std::string& fileName) {
    if (!saveFilePath.empty()) {
        size_t pos = saveFilePath.find_last_of("\\/");
        if (pos != std::string::npos) {
            return saveFilePath.substr(0, pos) + "/" + fileName;
        }
    }
    return fileName;
}

void NativeLog(const std::string& msg);
void SetLastErrorMsg(const std::string& msg);
