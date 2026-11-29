#pragma once

#include "NativeAudioUtils.h"
#include "NativeRecorderInternal.h"
#include "WasapiCapture.h"
#include <cstddef>
#include <cstdint>
#include <memory>
#include <mutex>
#include <vector>

// System / Mic / Chat のキャプチャ・リサンプリング・信号処理・インターリーブを統合管理
class RecorderAudioPipeline {
public:
    RecorderAudioPipeline();
    ~RecorderAudioPipeline();

    RecorderAudioPipeline(const RecorderAudioPipeline&) = delete;
    RecorderAudioPipeline& operator=(const RecorderAudioPipeline&) = delete;

    void Initialize(const RecorderSessionConfig& session);
    void StartCaptures();
    void StopCaptures();

    bool AreQueuesReady(size_t cushionSamples);
    void AlignQueues(size_t cushionSamples);
    void ProcessAndPushChunk(bool drainMode, AudioSyncQueue& outQueue, uint64_t& totalWrittenFrames);
    size_t GetRemainingSamples();
    void ReleaseAudioProcessor();

    size_t OutChannels() const { return m_outChannels; }
    size_t FramesPerChunk() const { return kFramesPerChunk; }
    size_t ReqStreamSamples() const { return kFramesPerChunk * 2; }
    bool IsChatEnabled() const { return m_chatEnabled; }

private:
    struct AudioProcessorDeleter {
        void operator()(void* p) const;
    };

    RecorderConfig m_config{};
    bool m_chatEnabled = false;
    size_t m_outChannels = 4;
    bool m_hasActiveSys = false;
    bool m_hasActiveMic = false;
    bool m_hasActiveChat = false;

    AudioSyncQueue m_sysQueue{2, 2000};
    AudioSyncQueue m_micQueue{2, 2000};
    AudioSyncQueue m_chatQueue{2, 2000};

    std::unique_ptr<Resampler> m_sysResampler;
    std::unique_ptr<Resampler> m_micResampler;
    std::unique_ptr<Resampler> m_chatResampler;
    std::mutex m_sysResamplerMtx;
    std::mutex m_micResamplerMtx;
    std::mutex m_chatResamplerMtx;

    std::vector<float> m_sysRawIn;
    std::vector<float> m_sysStereoIn;
    std::vector<float> m_sysStereoOut;
    std::vector<float> m_micRawIn;
    std::vector<float> m_micStereoIn;
    std::vector<float> m_micStereoOut;
    std::vector<float> m_chatRawIn;
    std::vector<float> m_chatStereoIn;
    std::vector<float> m_chatStereoOut;

    std::unique_ptr<void, AudioProcessorDeleter> m_audioProc;
    NoiseGate m_micNoiseGate;

    std::vector<float> m_sysBuf;
    std::vector<float> m_micBuf;
    std::vector<float> m_micProcessed;
    std::vector<float> m_chatBuf;
    std::vector<float> m_outBuf;

    // コールバック参照先の寿命を保証するためキャプチャインスタンスを末尾に配置
    std::unique_ptr<WasapiCapture> m_sysCapture;
    std::unique_ptr<WasapiCapture> m_micCapture;
    std::unique_ptr<WasapiCapture> m_chatCapture;
};
