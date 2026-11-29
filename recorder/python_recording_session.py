"""Module: @role: Pure Python録画セッションのパイプライン統合・A/V同期ループ・後処理を担うモジュール"""
from dataclasses import dataclass
from enum import IntEnum
import logging
import subprocess
import threading
import time
from typing import Callable, Optional
import numpy as np

from recorder.python_audio_dsp import FRAMES_PER_CHUNK, SAMPLE_RATE
from recorder.python_audio_mixer import (
    AudioMixerConfig,
    PythonAudioMixer,
    init_optional_audio_processor,
)
from recorder.python_ffmpeg_pipe import (
    CAPTURE_STARTED_MARKERS,
    PythonFFmpegPipe,
    force_signal_writer_stop,
)

__all__ = [
    "CAPTURE_STARTED_MARKERS",
    "PythonRecordingSession",
    "RecordingSessionConfig",
    "SessionCallbacks",
    "StartupState",
    "force_signal_writer_stop",
    "init_optional_audio_processor",
]

class StartupState(IntEnum):
    IDLE = 0
    INITIALIZING = 1
    RUNNING = 2
    FAILED = 3

@dataclass
class RecordingSessionConfig:
    sys_device: str
    mic_device: str
    chat_device: str
    save_file_path: str
    ffmpeg_cmd: str
    system_gain: float
    mic_gain: float
    chat_gain: float
    noise_gate_threshold: float
    denoise_mode: int
    preprocess_mode: int
    low_priority: bool
    chat_enabled: bool

@dataclass
class SessionCallbacks:
    is_running: Callable[[], bool]
    request_stop: Callable[[], None]
    get_startup_state: Callable[[], StartupState]
    set_startup_state: Callable[[StartupState], None]
    set_actual_start_time_ms: Callable[[int], None]
    set_actual_end_time_ms: Callable[[int], None]
    set_active_process: Callable[[Optional[subprocess.Popen]], None]
    clear_active_process: Callable[[], None]
    add_lingering_threads: Callable[[list[threading.Thread]], None]
    log: Callable[[str], None]
    set_last_error: Callable[[str], None]

class PythonRecordingSession:
    """単一録画セッションのA/V同期パイプライン実行と確実なリソース解放を担当する"""

    def __init__(self, cfg: RecordingSessionConfig, callbacks: SessionCallbacks) -> None:
        self._cfg = cfg
        self._cb = callbacks

    def _cleanup(
        self,
        mixer: Optional[PythonAudioMixer],
        ffmpeg_pipe: Optional[PythonFFmpegPipe],
        capture_stop: threading.Event,
    ) -> None:
        """try内複数returnによるNuitkaのfinally複製肥大化・一時変数衝突を防ぐため専用メソッドへ分離"""
        if mixer is not None:
            mixer.cleanup_workers(self._cb.add_lingering_threads)
        else:
            capture_stop.set()

        if ffmpeg_pipe is not None:
            ffmpeg_pipe.cleanup()
        else:
            self._cb.clear_active_process()

        self._cb.request_stop()

    def run(self) -> None:
        cfg = self._cfg
        cb = self._cb
        capture_stop = threading.Event()
        mixer: Optional[PythonAudioMixer] = None
        ffmpeg_pipe: Optional[PythonFFmpegPipe] = None

        try:
            mixer = PythonAudioMixer(
                AudioMixerConfig(
                    sys_device=cfg.sys_device,
                    mic_device=cfg.mic_device,
                    chat_device=cfg.chat_device,
                    system_gain=cfg.system_gain,
                    mic_gain=cfg.mic_gain,
                    chat_gain=cfg.chat_gain,
                    noise_gate_threshold=cfg.noise_gate_threshold,
                    denoise_mode=cfg.denoise_mode,
                    preprocess_mode=cfg.preprocess_mode,
                    chat_enabled=cfg.chat_enabled,
                ),
                capture_stop,
                cb.log,
            )
            ffmpeg_pipe = PythonFFmpegPipe(
                cfg.save_file_path,
                cfg.ffmpeg_cmd,
                cfg.low_priority,
                is_running=cb.is_running,
                request_stop=cb.request_stop,
                log=cb.log,
                set_last_error=cb.set_last_error,
                set_active_process=cb.set_active_process,
                clear_active_process=cb.clear_active_process,
            )

            if not ffmpeg_pipe.start_process():
                cb.set_startup_state(StartupState.FAILED)
                cb.request_stop()
                return

            ffmpeg_pipe.start_log_reader()
            time.sleep(0.2)
            if ffmpeg_pipe.poll() is not None:
                cb.set_last_error(f"FFmpeg process crashed immediately with exit code {ffmpeg_pipe.returncode}")
                cb.set_startup_state(StartupState.FAILED)
                cb.request_stop()
                return

            # pipe:0へプローブ投入する前に音声ワーカーとプリバッファを先行準備し、映像開始後のA/V遅延ズレを防ぐ
            mixer.start_and_prebuffer(cb.is_running, ffmpeg_pipe.is_process_alive)
            ffmpeg_pipe.start_writer()

            # pipe:0プローブ解放用の1チャンク(20ms)を投入し、サンプル総数へ厳密に計上する
            out_channels = 6 if cfg.chat_enabled else 4
            probe_enqueued = ffmpeg_pipe.enqueue(
                np.zeros((FRAMES_PER_CHUNK, out_channels), dtype=np.float32).tobytes()
            )
            total_written_frames = FRAMES_PER_CHUNK if probe_enqueued else 0

            if (
                probe_enqueued
                and ffmpeg_pipe.wait_for_capture_started(3.0)
                and cb.is_running()
                and ffmpeg_pipe.poll() is None
            ):
                cb.set_startup_state(StartupState.RUNNING)
            else:
                if not probe_enqueued:
                    ffmpeg_pipe.wait_for_capture_started(0.0)
                if cb.get_startup_state() == StartupState.INITIALIZING:
                    cb.set_startup_state(StartupState.FAILED)
                cb.request_stop()
                return

            # 60msのジッター吸収帯を残してアラインし、映像開始時刻から先行20ms分を相殺してA/V同期を固定
            mixer.align_queues()
            ref_perf = ffmpeg_pipe.capture_started_perf if ffmpeg_pipe.capture_started_perf > 0.0 else time.perf_counter()
            start_perf = ref_perf - (total_written_frames / float(SAMPLE_RATE))
            cb.set_actual_start_time_ms(int(time.time() * 1000))

            def _emit_chunk(drain_mode: bool) -> bool:
                nonlocal total_written_frames
                if not ffmpeg_pipe.enqueue(mixer.build_mixed_bytes(drain_mode)):
                    return False
                total_written_frames += FRAMES_PER_CHUNK
                return True

            cb.log("Entering main Python recording loop (A/V Aligned 48kHz Pipeline)...")
            sleep_sec = 0.006 if cfg.low_priority else 0.003

            while cb.is_running():
                if ffmpeg_pipe.poll() is not None:
                    cb.set_last_error(f"FFmpeg process terminated unexpectedly with code {ffmpeg_pipe.returncode}")
                    cb.request_stop()
                    break

                # start_perfは巻き戻さず経過時間に一致する総サンプル数を欠落なく供給する
                target_frames = int((time.perf_counter() - start_perf) * SAMPLE_RATE)
                burst = 0
                while cb.is_running() and (total_written_frames + FRAMES_PER_CHUNK) <= target_frames and burst < 50:
                    if not _emit_chunk(False):
                        break
                    burst += 1

                if burst < 50:
                    time.sleep(sleep_sec)

            # 正常停止時のみ最大200msの末尾追従と残余キューのドレインを実施
            if ffmpeg_pipe.writer_alive and ffmpeg_pipe.poll() is None:
                tail_deadline = time.perf_counter() + 0.20
                while ffmpeg_pipe.writer_alive and ffmpeg_pipe.poll() is None and time.perf_counter() < tail_deadline:
                    target_frames = int((time.perf_counter() - start_perf) * SAMPLE_RATE)
                    while (total_written_frames + FRAMES_PER_CHUNK) <= target_frames:
                        if not _emit_chunk(False):
                            break
                    time.sleep(0.003)

            mixer.stop_and_join_workers(0.50)

            if ffmpeg_pipe.writer_alive and ffmpeg_pipe.poll() is None:
                rem_frames = mixer.max_available_frames()
                drain_chunks = min(20, max(5, rem_frames // FRAMES_PER_CHUNK + 1))
                for _ in range(drain_chunks):
                    if not _emit_chunk(True):
                        break

            ffmpeg_pipe.finish_writer()
            cb.set_actual_end_time_ms(int(time.time() * 1000))
        except Exception as e:
            logging.error(f"[PythonRecorder] Recording loop exception: {e}", exc_info=True)
            cb.set_last_error(f"Exception in PythonRecorder loop: {e}")
            if cb.get_startup_state() == StartupState.INITIALIZING:
                cb.set_startup_state(StartupState.FAILED)
            cb.request_stop()
        finally:
            self._cleanup(mixer=mixer, ffmpeg_pipe=ffmpeg_pipe, capture_stop=capture_stop)
