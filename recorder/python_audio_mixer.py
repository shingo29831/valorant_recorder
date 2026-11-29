"""Module: @role: Pure Python録画の音声キャプチャワーカー管理・DSP適用・プリバッファ・ミキシングを担うモジュール"""
from dataclasses import dataclass
import threading
import time
from typing import Any, Callable, Optional
import numpy as np

from recorder.python_audio_dsp import (
    AudioFrameQueue,
    FRAMES_PER_CHUNK,
    HARD_MAX_CHUNKS,
    PREBUFFER_CHUNKS,
    PythonNoiseGate,
    SAMPLE_RATE,
    SOFT_MAX_CHUNKS,
    SoftLimiter,
)
from recorder.python_capture_workers import CaptureWorker, join_threads_within_budget

@dataclass
class AudioMixerConfig:
    sys_device: str
    mic_device: str
    chat_device: str
    system_gain: float
    mic_gain: float
    chat_gain: float
    noise_gate_threshold: float
    denoise_mode: int
    preprocess_mode: int
    chat_enabled: bool

def init_optional_audio_processor(
    denoise_mode: int,
    preprocess_mode: int,
    log_fn: Callable[[str], None],
) -> Any:
    if denoise_mode <= 0 and preprocess_mode <= 0:
        return None
    try:
        from recorder.audio_processor_wrapper import AudioProcessorWrapper

        if not AudioProcessorWrapper.is_available():
            return None
        proc = AudioProcessorWrapper(sample_rate=SAMPLE_RATE, channels=2)
        proc.set_preprocess_type("SpeexDSP" if preprocess_mode == 1 else "None")
        if denoise_mode == 1:
            proc.set_denoise_type("DeepFilterNet")
        elif denoise_mode == 2:
            proc.set_denoise_type("RNNoise")
        else:
            proc.set_denoise_type("None")
        return proc
    except Exception as e:
        log_fn(f"Optional AudioProcessorWrapper skipped: {e}")
        return None

class PythonAudioMixer:
    """WASAPIキャプチャワーカー群の制御・ジッター吸収プリバッファ・マルチトラックミキシングを担当する"""

    def __init__(
        self,
        cfg: AudioMixerConfig,
        capture_stop: threading.Event,
        log_fn: Callable[[str], None],
    ) -> None:
        self._cfg = cfg
        self._capture_stop = capture_stop
        self._sys_queue = AudioFrameQueue(max_delay_ms=2000)
        self._mic_queue = AudioFrameQueue(max_delay_ms=2000)
        self._chat_queue = AudioFrameQueue(max_delay_ms=2000)
        self._workers: list[CaptureWorker] = []

        self._sys_worker: Optional[CaptureWorker] = None
        self._mic_worker: Optional[CaptureWorker] = None
        self._chat_worker: Optional[CaptureWorker] = None

        if cfg.sys_device != "__NONE__":
            self._sys_worker = CaptureWorker(
                "system", cfg.sys_device, cfg.system_gain, True, self._sys_queue, capture_stop, log_fn
            )
            self._workers.append(self._sys_worker)
        if cfg.mic_device != "__NONE__":
            self._mic_worker = CaptureWorker(
                "mic", cfg.mic_device, cfg.mic_gain, True, self._mic_queue, capture_stop, log_fn
            )
            self._workers.append(self._mic_worker)
        if cfg.chat_enabled and cfg.chat_device != "__NONE__":
            chat_allow_fb = cfg.chat_device.strip().lower() in ("", "default")
            self._chat_worker = CaptureWorker(
                "chat", cfg.chat_device, cfg.chat_gain, chat_allow_fb, self._chat_queue, capture_stop, log_fn
            )
            self._workers.append(self._chat_worker)

        self._audio_proc: Any = None
        self._df_needs_activation = False
        if self._mic_worker is not None:
            self._audio_proc = init_optional_audio_processor(cfg.denoise_mode, cfg.preprocess_mode, log_fn)
            if self._audio_proc is not None and cfg.denoise_mode == 1:
                self._df_needs_activation = not self._audio_proc.try_activate_deepfilter_if_ready()

        self._has_active_sys = False
        self._has_active_mic = False
        self._has_active_chat = False
        self._prebuffer_frames = FRAMES_PER_CHUNK * PREBUFFER_CHUNKS
        self._soft_max_frames = FRAMES_PER_CHUNK * SOFT_MAX_CHUNKS
        self._hard_max_frames = FRAMES_PER_CHUNK * HARD_MAX_CHUNKS

        self._mic_gate = PythonNoiseGate(cfg.noise_gate_threshold)
        self._sys_limiter = SoftLimiter()
        self._mic_limiter = SoftLimiter()
        self._chat_limiter = SoftLimiter()
        self._silent_chunk = np.zeros((FRAMES_PER_CHUNK, 2), dtype=np.float32)
        self._chunks_since_df_check = 0

    def start_and_prebuffer(
        self,
        is_running_fn: Callable[[], bool],
        is_proc_alive_fn: Callable[[], bool],
    ) -> None:
        """音声ワーカーを起動し、pipe:0プローブ投入前にプリバッファを先行確保する"""
        for w in self._workers:
            w.start()
        init_deadline = time.monotonic() + 1.5
        for w in self._workers:
            w.init_done.wait(timeout=max(0.0, init_deadline - time.monotonic()))

        self._has_active_sys = bool(self._sys_worker and self._sys_worker.is_active)
        self._has_active_mic = bool(self._mic_worker and self._mic_worker.is_active)
        self._has_active_chat = bool(self._chat_worker and self._chat_worker.is_active)
        sys_wait_audio = self._has_active_sys and bool(self._sys_worker and self._sys_worker.has_silence_keepalive)
        chat_wait_audio = self._has_active_chat and bool(self._chat_worker and self._chat_worker.has_silence_keepalive)

        prebuf_deadline = time.monotonic() + 0.5
        while is_running_fn() and is_proc_alive_fn() and time.monotonic() < prebuf_deadline:
            sys_ready = (not sys_wait_audio) or (self._sys_queue.available_frames() >= self._prebuffer_frames)
            mic_ready = (not self._has_active_mic) or (self._mic_queue.available_frames() >= self._prebuffer_frames)
            chat_ready = (not chat_wait_audio) or (self._chat_queue.available_frames() >= self._prebuffer_frames)
            if sys_ready and mic_ready and chat_ready:
                break
            time.sleep(0.005)

    def align_queues(self) -> None:
        """60msのジッター吸収帯を残してキュー先端を揃える"""
        self._sys_queue.drain_keep_latest(self._prebuffer_frames)
        self._mic_queue.drain_keep_latest(self._prebuffer_frames)
        if self._cfg.chat_enabled:
            self._chat_queue.drain_keep_latest(self._prebuffer_frames)

    def _pop_track(self, frame_queue: AudioFrameQueue, drain_mode: bool) -> np.ndarray:
        if drain_mode:
            return frame_queue.pop_exact(FRAMES_PER_CHUNK)
        return frame_queue.pop_chunk(
            FRAMES_PER_CHUNK, self._soft_max_frames, self._hard_max_frames, self._prebuffer_frames
        )

    def build_mixed_bytes(self, drain_mode: bool) -> bytes:
        """各系統から1チャンク取得しDSP・ミキシングを施したfloat32バイト列を返す"""
        if self._has_active_sys:
            sys_buf = self._pop_track(self._sys_queue, drain_mode)
            sys_out = self._sys_limiter.process(sys_buf)
        else:
            sys_out = self._silent_chunk

        if self._has_active_mic:
            mic_buf = self._pop_track(self._mic_queue, drain_mode)
            if self._audio_proc is not None:
                if self._df_needs_activation:
                    self._chunks_since_df_check += 1
                    if self._chunks_since_df_check >= 50:
                        self._chunks_since_df_check = 0
                        if self._audio_proc.try_activate_deepfilter_if_ready():
                            self._df_needs_activation = False
                mic_buf = self._audio_proc.process(mic_buf)
            mic_buf = self._mic_gate.process(mic_buf)
            mic_out = self._mic_limiter.process(mic_buf)
        else:
            mic_out = self._silent_chunk

        if self._cfg.chat_enabled:
            if self._has_active_chat:
                chat_buf = self._pop_track(self._chat_queue, drain_mode)
                chat_out = self._chat_limiter.process(chat_buf)
            else:
                chat_out = self._silent_chunk
            combined = np.concatenate((sys_out, mic_out, chat_out), axis=1)
        else:
            combined = np.concatenate((sys_out, mic_out), axis=1)

        return np.ascontiguousarray(combined, dtype=np.float32).tobytes()

    def max_available_frames(self) -> int:
        rem = max(self._sys_queue.available_frames(), self._mic_queue.available_frames())
        if self._cfg.chat_enabled:
            rem = max(rem, self._chat_queue.available_frames())
        return rem

    def stop_and_join_workers(self, timeout: float = 0.50) -> None:
        self._capture_stop.set()
        join_threads_within_budget(self._workers, timeout)

    def cleanup_workers(self, add_lingering_threads: Callable[[list[threading.Thread]], None]) -> None:
        """全ワーカーおよび補助スレッドを予算内で回収し、残留スレッドを親へ引き渡す"""
        self._capture_stop.set()
        join_threads_within_budget(self._workers, 0.40)

        # 停止シグナルで終了するaux_threadsを先に回収し、ハング中のworkerによる予算枯渇を防ぐ
        pending_threads: list[threading.Thread] = []
        for w in self._workers:
            w.stop_silence_keepalive()
            pending_threads.extend(w.get_auxiliary_threads())
        for w in self._workers:
            if w.is_alive():
                pending_threads.append(w)
        if pending_threads:
            join_threads_within_budget(pending_threads, 0.30)
        lingering = [t for t in pending_threads if t.is_alive()]
        if lingering:
            add_lingering_threads(lingering)
