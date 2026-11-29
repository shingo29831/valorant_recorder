#include "NativeRecorderSession.h"
#include "FFmpegProcess.h"
#include "NativeAudioUtils.h"
#include "NativeRecorderAudio.h"
#include <windows.h>
#include <mmsystem.h>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <exception>
#include <string>
#include <thread>
#include <vector>

namespace {

struct ActiveProcessGuard {
    RecorderSharedState& state;
    explicit ActiveProcessGuard(RecorderSharedState& s, FFmpegProcess* proc) : state(s) {
        std::lock_guard<std::mutex> lock(state.processMutex);
        state.activeProcess = proc;
    }
    ~ActiveProcessGuard() {
        std::lock_guard<std::mutex> lock(state.processMutex);
        state.activeProcess = nullptr;
    }
};

struct TimerPeriodGuard {
    bool active = false;
    TimerPeriodGuard() {
        timeBeginPeriod(1);
        active = true;
    }
    void End() {
        if (active) {
            timeEndPeriod(1);
            active = false;
        }
    }
    ~TimerPeriodGuard() {
        End();
    }
};

void WriterThreadFunc(
    RecorderSharedState* state,
    std::atomic<bool>* isWriterRunning,
    FFmpegProcess* ffmpeg,
    AudioSyncQueue* outQueue,
    size_t outChannels
) {
    NativeLog("Starting WriterThreadFunc (channels=" + std::to_string(outChannels) + ")...");
    std::vector<float> outBuf;
    const size_t outSamples = kFramesPerChunk * outChannels;

    // 停止要求後もキュー内の未書き込み音声を全てパイプへ書き切って末尾欠損を防止
    while (isWriterRunning->load() || outQueue->AvailableSamples() >= outSamples) {
        if (outQueue->PopWait(outSamples, outBuf, 50)) {
            DWORD written = 0;
            if (!ffmpeg->WriteAudio(outBuf.data(), outBuf.size() * sizeof(float), written)) {
                DWORD err = GetLastError();
                NativeLog("WriteFile failed. Error code: " + std::to_string(err) + ". Pipe closed.");
                state->isRunning = false;
                break;
            }
        }
    }
    ffmpeg->FlushInput();
    NativeLog("Exiting WriterThreadFunc...");
}

struct WriterThreadGuard {
    std::atomic<bool> isRunning{true};
    AudioSyncQueue& outQueue;
    std::thread thread;

    WriterThreadGuard(RecorderSharedState& state, FFmpegProcess& ffmpeg, AudioSyncQueue& queue, size_t outChannels)
        : outQueue(queue),
          thread(WriterThreadFunc, &state, &isRunning, &ffmpeg, &queue, outChannels) {}

    void Join() {
        isRunning.store(false);
        outQueue.NotifyAll();
        if (thread.joinable()) {
            thread.join();
        }
    }

    ~WriterThreadGuard() {
        Join();
    }
};

} // namespace

void RunRecordingSession(RecorderSharedState& state, RecorderSessionConfig session) {
    try {
        NativeLog("Starting RecordingThreadFunc...");

        RecorderAudioPipeline pipeline;
        pipeline.Initialize(session);

        const std::string ffmpegLogPath = ResolveSessionLogPath(session.saveFilePath, "native_ffmpeg.log");
        const bool lowPriority = (session.configCopy.low_priority != 0);

        FFmpegProcess ffmpeg;
        ffmpeg.SetLogger(NativeLog);
        std::string ffmpegErr;
        if (!ffmpeg.Start(session.ffmpegCmd, ffmpegLogPath, lowPriority, ffmpegErr)) {
            SetLastErrorMsg(ffmpegErr);
            state.startupState.store(kStartupFailed);
            state.isRunning = false;
            return;
        }

        ActiveProcessGuard processGuard(state, &ffmpeg);

        pipeline.StartCaptures();

        const size_t outChannels = pipeline.OutChannels();
        const size_t framesPerChunk = pipeline.FramesPerChunk();
        AudioSyncQueue outQueue(outChannels, 10000);
        WriterThreadGuard writerGuard(state, ffmpeg, outQueue, outChannels);

        TimerPeriodGuard timerGuard;
        SetThreadPriority(GetCurrentThread(), lowPriority ? THREAD_PRIORITY_NORMAL : THREAD_PRIORITY_ABOVE_NORMAL);

        // FFmpegのpipe:0プローブ完了を促すため最小限(10ms)の無音フレームのみ先行投入
        outQueue.Push(std::vector<float>(framesPerChunk * outChannels, 0.0f));

        const size_t cushionSamples = framesPerChunk * 2;
        auto syncWaitStart = std::chrono::steady_clock::now();
        while (state.isRunning) {
            if (ffmpeg.IsExited(0)) {
                DWORD exitCode = ffmpeg.GetExitCode();
                SetLastErrorMsg("FFmpeg process exited during initialization with code " + std::to_string(exitCode));
                state.startupState.store(kStartupFailed);
                state.isRunning = false;
                break;
            }
            auto elapsedMs = std::chrono::duration_cast<std::chrono::milliseconds>(
                std::chrono::steady_clock::now() - syncWaitStart
            ).count();
            // D3D11/ハードウェアエンコーダの初期化完了とキャプチャ開始を検知して同期
            if ((ffmpeg.HasCaptureStarted() && pipeline.AreQueuesReady(cushionSamples)) || elapsedMs >= 3000) {
                break;
            }
            Sleep(5);
        }

        if (state.isRunning && !ffmpeg.IsExited(0)) {
            state.startupState.store(kStartupRunning);
        } else if (state.startupState.load() == kStartupInitializing) {
            state.startupState.store(kStartupFailed);
            state.isRunning = false;
        }

        // 映像キャプチャ開始と同時にキューを直近20msにアラインし、A/Vの初期ズレを根絶
        pipeline.AlignQueues(cushionSamples);

        auto actualStartSysMs = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::system_clock::now().time_since_epoch()
        ).count();
        state.actualStartTimeMs.store(actualStartSysMs);

        auto startTime = std::chrono::steady_clock::now();
        uint64_t totalWrittenFrames = 0;
        auto lastLogTime = startTime;

        NativeLog("Entering main recording loop (A/V Aligned 48kHz Pipeline)...");

        while (state.isRunning) {
            if (ffmpeg.IsExited(0)) {
                DWORD exitCode = ffmpeg.GetExitCode();
                SetLastErrorMsg("FFmpeg process terminated unexpectedly with code " + std::to_string(exitCode));
                state.isRunning = false;
                break;
            }

            auto now = std::chrono::steady_clock::now();
            double elapsedSec = std::chrono::duration<double>(now - startTime).count();
            uint64_t targetFrames = static_cast<uint64_t>(elapsedSec * static_cast<double>(kOutputSampleRate));

            // 一時的負荷による遅延を蓄積させず、目標フレーム数まで即座に追従
            while (state.isRunning && (totalWrittenFrames + framesPerChunk) <= targetFrames) {
                pipeline.ProcessAndPushChunk(false, outQueue, totalWrittenFrames);
            }

            if (std::chrono::duration_cast<std::chrono::seconds>(now - lastLogTime).count() >= 5) {
                NativeLog("Status: Running. Total frames written: " + std::to_string(totalWrittenFrames) +
                          ", Target: " + std::to_string(targetFrames));
                lastLogTime = now;
            }

            Sleep(lowPriority ? 4 : 2);
        }

        // パイプエラー等で異常終了した場合は末尾ドレインを行わず即座にクリーンアップへ進む
        if (writerGuard.isRunning.load() && !ffmpeg.IsExited(0)) {
            auto tailEnd = std::chrono::steady_clock::now() + std::chrono::milliseconds(250);
            while (writerGuard.isRunning.load() && !ffmpeg.IsExited(0) && std::chrono::steady_clock::now() < tailEnd) {
                auto now = std::chrono::steady_clock::now();
                double elapsedSec = std::chrono::duration<double>(now - startTime).count();
                uint64_t targetFrames = static_cast<uint64_t>(elapsedSec * static_cast<double>(kOutputSampleRate));
                while ((totalWrittenFrames + framesPerChunk) <= targetFrames) {
                    pipeline.ProcessAndPushChunk(false, outQueue, totalWrittenFrames);
                }
                Sleep(2);
            }
        }

        timerGuard.End();
        NativeLog("Exiting main recording loop...");

        pipeline.StopCaptures();

        if (writerGuard.isRunning.load() && !ffmpeg.IsExited(0)) {
            size_t remainingSamples = pipeline.GetRemainingSamples();
            size_t drainChunks = (std::max)(remainingSamples / pipeline.ReqStreamSamples() + 1, static_cast<size_t>(10));
            for (size_t c = 0; c < drainChunks; ++c) {
                pipeline.ProcessAndPushChunk(true, outQueue, totalWrittenFrames);
            }
        }

        pipeline.ReleaseAudioProcessor();
        writerGuard.Join();

        auto actualEndSysMs = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::system_clock::now().time_since_epoch()
        ).count();
        state.actualEndTimeMs.store(actualEndSysMs);

        ffmpeg.Stop(10000);
        state.isRunning = false;
    } catch (const std::exception& e) {
        SetLastErrorMsg(std::string("Exception in RecordingThreadFunc: ") + e.what());
        if (state.startupState.load() == kStartupInitializing) {
            state.startupState.store(kStartupFailed);
        }
        state.isRunning = false;
    } catch (...) {
        SetLastErrorMsg("Unknown exception in RecordingThreadFunc.");
        if (state.startupState.load() == kStartupInitializing) {
            state.startupState.store(kStartupFailed);
        }
        state.isRunning = false;
    }
}
