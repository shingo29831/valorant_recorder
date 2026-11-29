#include "NativeRecorder.h"
#include "FFmpegProcess.h"
#include "NativeRecorderInternal.h"
#include "NativeRecorderSession.h"
#include <chrono>
#include <cstdlib>
#include <ctime>
#include <exception>
#include <fstream>
#include <iomanip>
#include <mutex>
#include <string>
#include <thread>

namespace {

std::ofstream g_logFile;
std::mutex g_logMutex;
std::string g_lastError;
std::mutex g_errorMutex;
std::mutex g_recorderMutex;
std::thread g_recordingThread;
RecorderSharedState g_sharedState;

void OpenSessionLog(const std::string& logPath, const char* requestedSavePath) {
    std::lock_guard<std::mutex> lockLog(g_logMutex);
    if (g_logFile.is_open()) {
        g_logFile.close();
    }
    g_logFile.open(logPath, std::ios::app);
    if (g_logFile.is_open()) {
        auto now = std::chrono::system_clock::now();
        auto time = std::chrono::system_clock::to_time_t(now);
        g_logFile << "\n--- New Recording Session Started at " << std::put_time(std::localtime(&time), "%Y-%m-%d %H:%M:%S") << " ---\n";
        g_logFile << "Log path: " << logPath << "\n";
        g_logFile << "Requested save path was: " << (requestedSavePath ? requestedSavePath : "NULL") << "\n";
    }
}

void CloseSessionLog() {
    std::lock_guard<std::mutex> lockLog(g_logMutex);
    if (g_logFile.is_open()) {
        g_logFile << "--- Recording Session Ended ---\n";
        g_logFile.close();
    }
}

} // namespace

void NativeLog(const std::string& msg) {
    std::lock_guard<std::mutex> lock(g_logMutex);
    if (g_logFile.is_open()) {
        auto now = std::chrono::system_clock::now();
        auto time = std::chrono::system_clock::to_time_t(now);
        g_logFile << std::put_time(std::localtime(&time), "%Y-%m-%d %H:%M:%S") << " " << msg << std::endl;
    }
}

void SetLastErrorMsg(const std::string& msg) {
    std::lock_guard<std::mutex> lock(g_errorMutex);
    g_lastError = msg;
    NativeLog("[ERROR] " + msg);
}

EXPORT_API bool Recorder_Start(const RecorderConfig* config) {
    std::lock_guard<std::mutex> lock(g_recorderMutex);
    try {
        if (g_recordingThread.joinable()) {
            g_recordingThread.join();
        }

        if (g_sharedState.isRunning) {
            SetLastErrorMsg("Recorder is already running.");
            return false;
        }

        if (!config) {
            SetLastErrorMsg("Invalid configuration.");
            return false;
        }

        const std::string saveFilePath = config->save_file_path ? config->save_file_path : "";
        OpenSessionLog(ResolveSessionLogPath(saveFilePath, "native_recorder_debug.log"), config->save_file_path);

        RecorderSessionConfig session;
        session.configCopy = *config;
        if (config->system_device_name != nullptr) {
            session.sysDevice = config->system_device_name;
        } else {
            // 明示的な""(Default)指定を上書きしないようNULL時のみ旧環境変数を参照
            const char* envSys = std::getenv("VALORECO_SYS_AUDIO_DEVICE");
            if (envSys && envSys[0] != '\0') {
                session.sysDevice = envSys;
            }
        }
        session.micDevice = config->mic_device_name ? config->mic_device_name : "";
        session.chatDevice = config->chat_device_name ? config->chat_device_name : "";
        session.saveFilePath = saveFilePath;
        session.ffmpegCmd = config->ffmpeg_command ? config->ffmpeg_command : "";
        session.dfModelPath = config->df_model_path ? config->df_model_path : "";

        g_sharedState.actualStartTimeMs.store(0);
        g_sharedState.actualEndTimeMs.store(0);
        g_sharedState.startupState.store(kStartupInitializing);
        g_sharedState.isRunning = true;
        SetLastErrorMsg("");

        g_recordingThread = std::thread(
            RunRecordingSession,
            std::ref(g_sharedState),
            std::move(session)
        );
        return true;
    } catch (const std::exception& e) {
        SetLastErrorMsg(std::string("Exception in Recorder_Start: ") + e.what());
        g_sharedState.startupState.store(kStartupFailed);
        g_sharedState.isRunning = false;
        return false;
    } catch (...) {
        SetLastErrorMsg("Unknown exception in Recorder_Start.");
        g_sharedState.startupState.store(kStartupFailed);
        g_sharedState.isRunning = false;
        return false;
    }
}

EXPORT_API void Recorder_Stop() {
    std::lock_guard<std::mutex> lock(g_recorderMutex);
    try {
        g_sharedState.isRunning = false;
        if (g_recordingThread.joinable()) {
            g_recordingThread.join();
        }
        g_sharedState.startupState.store(kStartupIdle);
        CloseSessionLog();
    } catch (const std::exception& e) {
        SetLastErrorMsg(std::string("Exception in Recorder_Stop: ") + e.what());
    } catch (...) {
        SetLastErrorMsg("Unknown exception in Recorder_Stop.");
    }
}

EXPORT_API bool Recorder_IsRunning() {
    return g_sharedState.isRunning.load();
}

EXPORT_API int32_t Recorder_GetStartupState() {
    return g_sharedState.startupState.load();
}

EXPORT_API void Recorder_SetLowPriority(bool lowPriority) {
    try {
        std::lock_guard<std::mutex> lock(g_sharedState.processMutex);
        if (g_sharedState.activeProcess != nullptr) {
            g_sharedState.activeProcess->SetLowPriority(lowPriority);
        }
    } catch (...) {}
}

EXPORT_API const char* Recorder_GetLastError() {
    try {
        std::lock_guard<std::mutex> lock(g_errorMutex);
        return g_lastError.c_str();
    } catch (...) {
        return "";
    }
}

EXPORT_API int64_t Recorder_GetActualStartTimeMs() {
    return g_sharedState.actualStartTimeMs.load();
}

EXPORT_API int64_t Recorder_GetActualEndTimeMs() {
    return g_sharedState.actualEndTimeMs.load();
}

EXPORT_API bool Recorder_SupportsChatTrack() {
    return true;
}
