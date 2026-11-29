#include "NativeRecorderAudio.h"
#include <algorithm>
#include <cmath>

extern "C" {
    void* AudioProcessor_Create(int sample_rate, int channels, const char* model_path);
    void AudioProcessor_Destroy(void* processor);
    void AudioProcessor_SetPreProcessType(void* processor, int type);
    void AudioProcessor_SetDenoiseType(void* processor, int type);
    int AudioProcessor_IsDeepFilterActive(void* processor);
    void AudioProcessor_Process(void* processor, const float* input, float* output, int num_frames);
}

void RecorderAudioPipeline::AudioProcessorDeleter::operator()(void* p) const {
    if (p) {
        AudioProcessor_Destroy(p);
    }
}

RecorderAudioPipeline::RecorderAudioPipeline() = default;

RecorderAudioPipeline::~RecorderAudioPipeline() {
    StopCaptures();
    m_sysCapture.reset();
    m_micCapture.reset();
    m_chatCapture.reset();
}

void RecorderAudioPipeline::Initialize(const RecorderSessionConfig& session) {
    m_config = session.configCopy;
    m_chatEnabled = (m_config.chat_enabled != 0);
    m_outChannels = m_chatEnabled ? 6 : 4;

    const size_t reqSamples = kFramesPerChunk * 2;
    m_sysBuf.assign(reqSamples, 0.0f);
    m_micBuf.assign(reqSamples, 0.0f);
    m_micProcessed.assign(reqSamples, 0.0f);
    m_chatBuf.assign(reqSamples, 0.0f);
    m_outBuf.assign(kFramesPerChunk * m_outChannels, 0.0f);

    if (session.sysDevice == "__NONE__") {
        NativeLog("Notice: System audio capture is disabled by configuration (None).");
    } else {
        m_sysCapture = std::make_unique<WasapiCapture>(CaptureType::SystemLoopback, session.sysDevice);
        m_sysCapture->SetLogger(NativeLog);
        if (!m_sysCapture->Initialize(true)) {
            NativeLog("[WARNING] System audio init failed: " + m_sysCapture->GetLastError() + ". Continuing with silent system audio track.");
        }
    }

    if (session.micDevice == "__NONE__") {
        NativeLog("Notice: Microphone capture is disabled by configuration (None).");
    } else {
        m_micCapture = std::make_unique<WasapiCapture>(CaptureType::Microphone, session.micDevice);
        m_micCapture->SetLogger(NativeLog);
        if (!m_micCapture->Initialize(true)) {
            NativeLog("[WARNING] Failed to initialize microphone (" + session.micDevice + "): " + m_micCapture->GetLastError() + ". Continuing with silent mic stream.");
        }
    }

    if (m_chatEnabled) {
        if (session.chatDevice == "__NONE__") {
            NativeLog("Notice: Voice chat capture is disabled by configuration (None).");
        } else {
            m_chatCapture = std::make_unique<WasapiCapture>(CaptureType::SystemLoopback, session.chatDevice);
            m_chatCapture->SetLogger(NativeLog);
            const bool allowFallback = (session.chatDevice.empty() || session.chatDevice == "default" || session.chatDevice == "Default");
            if (!m_chatCapture->Initialize(allowFallback)) {
                NativeLog("[WARNING] Voice chat audio init failed (" + session.chatDevice + "): " + m_chatCapture->GetLastError() + ". Continuing with silent chat track.");
            }
        }
    }

    const float sysGain = m_config.system_gain;
    const float micGain = m_config.mic_gain;
    const float chatGain = m_config.chat_gain;

    if (m_sysCapture) {
        m_sysCapture->SetCallback([this, sysGain](const float* data, uint32_t frames, uint32_t channels, uint32_t sampleRate) {
            std::lock_guard<std::mutex> lock(m_sysResamplerMtx);
            m_sysRawIn.assign(data, data + frames * channels);
            DownmixToStereo(m_sysRawIn, frames, channels, sysGain, m_sysStereoIn);

            if (!m_sysResampler) {
                m_sysResampler = std::make_unique<Resampler>(2, sampleRate, kOutputSampleRate);
            }
            m_sysResampler->Process(m_sysStereoIn.data(), frames, m_sysStereoOut);
            m_sysQueue.Push(m_sysStereoOut);
        });
    }

    if (m_chatCapture) {
        m_chatCapture->SetCallback([this, chatGain](const float* data, uint32_t frames, uint32_t channels, uint32_t sampleRate) {
            std::lock_guard<std::mutex> lock(m_chatResamplerMtx);
            m_chatRawIn.assign(data, data + frames * channels);
            DownmixToStereo(m_chatRawIn, frames, channels, chatGain, m_chatStereoIn);

            if (!m_chatResampler) {
                m_chatResampler = std::make_unique<Resampler>(2, sampleRate, kOutputSampleRate);
            }
            m_chatResampler->Process(m_chatStereoIn.data(), frames, m_chatStereoOut);
            m_chatQueue.Push(m_chatStereoOut);
        });
    }

    if (m_micCapture) {
        m_micCapture->SetCallback([this, micGain](const float* data, uint32_t frames, uint32_t channels, uint32_t sampleRate) {
            std::lock_guard<std::mutex> lock(m_micResamplerMtx);
            m_micRawIn.assign(data, data + frames * channels);
            DownmixToStereo(m_micRawIn, frames, channels, micGain, m_micStereoIn);

            // 2ch USBオーディオインターフェースで片chのみに入力がある場合の片耳化を防止
            if (channels == 2 && frames > 0) {
                float peakL = 0.0f;
                float peakR = 0.0f;
                for (uint32_t i = 0; i < frames; ++i) {
                    peakL = (std::max)(peakL, std::fabs(m_micStereoIn[i * 2 + 0]));
                    peakR = (std::max)(peakR, std::fabs(m_micStereoIn[i * 2 + 1]));
                }
                if (peakL > 1e-4f && peakR < peakL * 0.05f) {
                    for (uint32_t i = 0; i < frames; ++i) {
                        m_micStereoIn[i * 2 + 1] = m_micStereoIn[i * 2 + 0];
                    }
                } else if (peakR > 1e-4f && peakL < peakR * 0.05f) {
                    for (uint32_t i = 0; i < frames; ++i) {
                        m_micStereoIn[i * 2 + 0] = m_micStereoIn[i * 2 + 1];
                    }
                }
            }

            if (!m_micResampler) {
                m_micResampler = std::make_unique<Resampler>(2, sampleRate, kOutputSampleRate);
            }
            m_micResampler->Process(m_micStereoIn.data(), frames, m_micStereoOut);
            m_micQueue.Push(m_micStereoOut);
        });
    }

    m_hasActiveSys = (m_sysCapture && m_sysCapture->IsInitialized());
    m_hasActiveMic = (m_micCapture && m_micCapture->IsInitialized());
    m_hasActiveChat = (m_chatEnabled && m_chatCapture && m_chatCapture->IsInitialized());

    // WASAPI Start()前かつFFmpeg起動前にモデル展開を完了し、初期パイプ遅延・A/V同期ズレを防止
    if (m_hasActiveMic && (m_config.denoise_mode > 0 || m_config.preprocess_mode > 0)) {
        const char* modelPathCStr = (m_config.denoise_mode == 1 && !session.dfModelPath.empty()) ? session.dfModelPath.c_str() : "";
        NativeLog("Initializing AudioProcessor (Preprocess=" + std::to_string(m_config.preprocess_mode) +
                  ", Denoise=" + std::to_string(m_config.denoise_mode) +
                  ", ModelPath=" + (session.dfModelPath.empty() ? "<empty>" : session.dfModelPath) + ")");
        m_audioProc.reset(AudioProcessor_Create(static_cast<int>(kOutputSampleRate), 2, modelPathCStr));
        if (m_audioProc) {
            AudioProcessor_SetPreProcessType(m_audioProc.get(), m_config.preprocess_mode);
            AudioProcessor_SetDenoiseType(m_audioProc.get(), m_config.denoise_mode);
            const bool dfActive = (AudioProcessor_IsDeepFilterActive(m_audioProc.get()) != 0);
            NativeLog("AudioProcessor initialized successfully. DeepFilterActive: " +
                      std::string(dfActive ? "true" : "false"));
        } else {
            NativeLog("Notice: AudioProcessor initialization bypassed or failed. Continuing standard capture.");
        }
    }

    m_micNoiseGate.SetThreshold(m_config.noise_gate_threshold);
}

void RecorderAudioPipeline::StartCaptures() {
    if (m_hasActiveSys) {
        m_sysCapture->Start();
    }
    if (m_hasActiveMic) {
        m_micCapture->Start();
    }
    if (m_hasActiveChat) {
        m_chatCapture->Start();
    }
}

void RecorderAudioPipeline::StopCaptures() {
    if (m_sysCapture) {
        m_sysCapture->Stop();
    }
    if (m_micCapture) {
        m_micCapture->Stop();
    }
    if (m_chatCapture) {
        m_chatCapture->Stop();
    }
}

bool RecorderAudioPipeline::AreQueuesReady(size_t cushionSamples) {
    const bool hasSysAudio = (!m_hasActiveSys || m_sysQueue.AvailableSamples() >= cushionSamples);
    const bool hasMicAudio = (!m_hasActiveMic || m_micQueue.AvailableSamples() >= cushionSamples);
    const bool hasChatAudio = (!m_hasActiveChat || m_chatQueue.AvailableSamples() >= cushionSamples);
    return hasSysAudio && hasMicAudio && hasChatAudio;
}

void RecorderAudioPipeline::AlignQueues(size_t cushionSamples) {
    m_sysQueue.DrainKeepLatest(cushionSamples);
    m_micQueue.DrainKeepLatest(cushionSamples);
    if (m_chatEnabled) {
        m_chatQueue.DrainKeepLatest(cushionSamples);
    }
}

void RecorderAudioPipeline::ProcessAndPushChunk(bool drainMode, AudioSyncQueue& outQueue, uint64_t& totalWrittenFrames) {
    const size_t reqSamples = kFramesPerChunk * 2;
    const size_t maxAllowedBuffer = kFramesPerChunk * 20 * 2;

    if (drainMode) {
        if (m_hasActiveSys) {
            m_sysQueue.PopExact(reqSamples, m_sysBuf);
        } else {
            std::fill(m_sysBuf.begin(), m_sysBuf.end(), 0.0f);
        }
        if (m_hasActiveMic) {
            m_micQueue.PopExact(reqSamples, m_micBuf);
        }
        if (m_hasActiveChat) {
            m_chatQueue.PopExact(reqSamples, m_chatBuf);
        } else if (m_chatEnabled) {
            std::fill(m_chatBuf.begin(), m_chatBuf.end(), 0.0f);
        }
    } else {
        if (!m_hasActiveSys || !m_sysQueue.PopChunk(reqSamples, m_sysBuf, maxAllowedBuffer)) {
            std::fill(m_sysBuf.begin(), m_sysBuf.end(), 0.0f);
        }
        if (m_hasActiveMic) {
            if (!m_micQueue.PopChunk(reqSamples, m_micBuf, maxAllowedBuffer)) {
                std::fill(m_micBuf.begin(), m_micBuf.end(), 0.0f);
            }
        }
        if (m_chatEnabled) {
            if (!m_hasActiveChat || !m_chatQueue.PopChunk(reqSamples, m_chatBuf, maxAllowedBuffer)) {
                std::fill(m_chatBuf.begin(), m_chatBuf.end(), 0.0f);
            }
        }
    }

    if (m_hasActiveMic) {
        if (m_audioProc && (m_config.denoise_mode > 0 || m_config.preprocess_mode > 0)) {
            AudioProcessor_Process(m_audioProc.get(), m_micBuf.data(), m_micProcessed.data(), static_cast<int>(kFramesPerChunk));
        } else {
            std::copy(m_micBuf.begin(), m_micBuf.begin() + reqSamples, m_micProcessed.begin());
        }
        m_micNoiseGate.Process(m_micProcessed.data(), kFramesPerChunk, 2);
    } else {
        std::fill(m_micProcessed.begin(), m_micProcessed.end(), 0.0f);
    }

    if (m_chatEnabled) {
        for (size_t i = 0; i < kFramesPerChunk; ++i) {
            m_outBuf[i * 6 + 0] = m_sysBuf[i * 2 + 0];
            m_outBuf[i * 6 + 1] = m_sysBuf[i * 2 + 1];
            m_outBuf[i * 6 + 2] = m_micProcessed[i * 2 + 0];
            m_outBuf[i * 6 + 3] = m_micProcessed[i * 2 + 1];
            m_outBuf[i * 6 + 4] = m_chatBuf[i * 2 + 0];
            m_outBuf[i * 6 + 5] = m_chatBuf[i * 2 + 1];
        }
    } else {
        for (size_t i = 0; i < kFramesPerChunk; ++i) {
            m_outBuf[i * 4 + 0] = m_sysBuf[i * 2 + 0];
            m_outBuf[i * 4 + 1] = m_sysBuf[i * 2 + 1];
            m_outBuf[i * 4 + 2] = m_micProcessed[i * 2 + 0];
            m_outBuf[i * 4 + 3] = m_micProcessed[i * 2 + 1];
        }
    }

    outQueue.Push(m_outBuf);
    totalWrittenFrames += kFramesPerChunk;
}

size_t RecorderAudioPipeline::GetRemainingSamples() {
    size_t remainingSamples = (std::max)(m_sysQueue.AvailableSamples(), m_micQueue.AvailableSamples());
    if (m_chatEnabled) {
        remainingSamples = (std::max)(remainingSamples, m_chatQueue.AvailableSamples());
    }
    return remainingSamples;
}

void RecorderAudioPipeline::ReleaseAudioProcessor() {
    m_audioProc.reset();
}
