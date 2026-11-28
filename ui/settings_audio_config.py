"""Module: @role: 音声設定のデバイス列挙・設定値正規化・モデル事前取得・設定保存を担うモジュール"""
from contextlib import contextmanager
import math
from typing import Any, Iterator, Optional
from PyQt6.QtCore import QObject
from PyQt6.QtWidgets import QComboBox
from core.config import get_app_data_dir
from recorder.audio_processor_wrapper import AudioProcessorWrapper, ensure_deepfilter_model_async
from recorder.ffmpeg_downloader import ensure_rnnoise_model_async

DEVICE_NONE = "None"
DEVICE_DEFAULT = "default"
DENOISE_NONE = "None"
DENOISE_RNNOISE = "AI (RNNoise)"
DENOISE_DEEPFILTER = "AI (DeepFilterNet)"
DENOISE_NVIDIA = "NVIDIA Broadcast"
PREPROCESS_NONE = "None"
PREPROCESS_SPEEX = "SpeexDSP"
MIN_GAIN = 0.0
MAX_GAIN = 3.0
GAIN_SLIDER_MAX = 300
GATE_SLIDER_MIN = 0
GATE_SLIDER_MAX = 100

def parse_gain(raw_val: Any, default: float = 1.0) -> float:
    try:
        val = float(raw_val)
        if not math.isfinite(val):
            return default
        if val > 10.0:
            val = val / 100.0
        return max(MIN_GAIN, min(MAX_GAIN, val))
    except (ValueError, TypeError):
        return default

def parse_gate(raw_val: Any, default: int = 0) -> int:
    try:
        val = float(raw_val)
        if not math.isfinite(val):
            return default
        return max(GATE_SLIDER_MIN, min(GATE_SLIDER_MAX, int(round(val))))
    except (ValueError, TypeError):
        return default

def list_speaker_names() -> list[str]:
    names: list[str] = []
    try:
        import soundcard as sc
        seen: set[str] = set()
        for spk in sc.all_speakers():
            name = spk.name
            if name not in seen:
                names.append(name)
                seen.add(name)
    except Exception:
        pass
    return names

def list_microphone_names() -> list[str]:
    names: list[str] = []
    try:
        import soundcard as sc
        seen: set[str] = set()
        for mic in sc.all_microphones(include_loopback=False):
            name = mic.name
            if name not in seen:
                names.append(name)
                seen.add(name)
    except Exception:
        pass
    return names

def normalize_system_device(raw_val: Any) -> str:
    cur = str(raw_val).strip() if raw_val is not None else ""
    if not cur or cur.lower() == "default":
        return DEVICE_DEFAULT
    if cur.lower() == "none":
        return DEVICE_NONE
    return cur

def normalize_chat_device(raw_val: Any) -> str:
    cur = str(raw_val).strip() if raw_val is not None else ""
    if not cur or cur.lower() == "none":
        return DEVICE_NONE
    if cur.lower() == "default":
        return DEVICE_DEFAULT
    return cur

def normalize_mic_device(raw_val: Any) -> str:
    cur = str(raw_val).strip() if raw_val is not None else ""
    if cur.lower() == "none":
        return DEVICE_NONE
    if not cur or cur.lower() == "default":
        return DEVICE_DEFAULT
    return cur

def normalize_denoise_mode(raw_val: Any) -> str:
    raw_str = str(raw_val).strip() if raw_val is not None else ""
    lowered = raw_str.lower()
    if lowered in ("", "false", "none"):
        denoise_val = DENOISE_NONE
    elif lowered in ("true", "standard (ffmpeg)", "rnnoise", "speexdsp", "ai (rnnoise)"):
        denoise_val = DENOISE_RNNOISE
    elif lowered in ("deepfilternet", "ai (deepfilternet)"):
        denoise_val = DENOISE_DEEPFILTER
    elif lowered == "nvidia broadcast":
        denoise_val = DENOISE_NVIDIA
    else:
        denoise_val = DENOISE_NONE

    if denoise_val == DENOISE_DEEPFILTER and not AudioProcessorWrapper.is_available():
        denoise_val = DENOISE_RNNOISE
    return denoise_val

def normalize_preprocess_mode(raw_val: Any) -> str:
    raw_str = str(raw_val).strip() if raw_val is not None else ""
    lowered = raw_str.lower()
    if lowered in ("none", "false"):
        return PREPROCESS_NONE
    if not lowered or lowered in ("webrtc", "speexdsp"):
        return PREPROCESS_SPEEX
    return PREPROCESS_SPEEX

def trigger_denoise_model_prefetch(mode: str) -> None:
    if mode == DENOISE_DEEPFILTER:
        ensure_deepfilter_model_async()
    elif mode == DENOISE_RNNOISE and not AudioProcessorWrapper.is_available():
        ensure_rnnoise_model_async(get_app_data_dir())

@contextmanager
def blocked_signals(*objects: QObject) -> Iterator[None]:
    prev_states = [(obj, obj.signalsBlocked()) for obj in objects]
    for obj, _ in prev_states:
        obj.blockSignals(True)
    try:
        yield
    finally:
        for obj, was_blocked in prev_states:
            obj.blockSignals(was_blocked)

def select_combo_data(combo: QComboBox, value: str, *, block_signals: bool = False) -> None:
    if block_signals:
        with blocked_signals(combo):
            if combo.findData(value) < 0:
                combo.addItem(value, value)
            idx = combo.findData(value)
            if idx >= 0:
                combo.setCurrentIndex(idx)
        return

    if combo.findData(value) < 0:
        combo.addItem(value, value)
    idx = combo.findData(value)
    if idx >= 0:
        combo.setCurrentIndex(idx)

def save_audio_config(
    config: Any,
    *,
    sys_dev: str,
    sys_gain: float,
    chat_separate: bool,
    chat_dev: str,
    chat_gain: float,
    mic_dev: Optional[str],
    mic_gain: float,
    mic_gate: int,
    mic_denoise: Any,
    mic_preprocess: Any,
) -> None:
    config.RECORD_AUDIO_SYSTEM = sys_dev or DEVICE_DEFAULT
    config.RECORD_AUDIO_SYSTEM_GAIN = str(sys_gain)
    config.RECORD_AUDIO_CHAT_SEPARATE = chat_separate
    config.RECORD_AUDIO_CHAT = chat_dev or DEVICE_NONE
    config.RECORD_AUDIO_CHAT_GAIN = str(chat_gain)
    if mic_dev == DEVICE_NONE:
        config.RECORD_AUDIO_MIC = DEVICE_NONE
    elif mic_dev == DEVICE_DEFAULT:
        config.RECORD_AUDIO_MIC = DEVICE_DEFAULT
    else:
        config.RECORD_AUDIO_MIC = mic_dev or ""
    config.RECORD_AUDIO_MIC_GAIN = str(mic_gain)
    config.RECORD_AUDIO_MIC_NOISE_GATE = str(mic_gate)
    config.RECORD_AUDIO_MIC_DENOISE = mic_denoise or DENOISE_NONE
    config.RECORD_AUDIO_MIC_PREPROCESS = mic_preprocess or PREPROCESS_SPEEX
    config.save()
