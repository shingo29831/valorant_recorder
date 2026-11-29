"""Module: @role: C++音声処理パイプライン(HPF・AIノイズ除去・AGC)のPythonラッパーおよび公開ファサードを担うモジュール"""
import ctypes
import logging
import threading
from typing import Optional
import weakref
import numpy as np


from recorder.audio_processor_loader import (
    find_audio_processor_dll,
    get_search_base_dirs,
    get_short_path_name,
    is_audio_processor_dll_available,
    is_audio_processor_dll_loaded,
    load_audio_processor_dll,
)


from recorder.deepfilter_model import (
    DEEPFILTER_MODEL_URL,
    ensure_deepfilter_model_async,
    find_or_download_deepfilter_model,
    is_deepfilter_async_waiting,
)


__all__ = [
    "AudioProcessorWrapper",
    "DEEPFILTER_MODEL_URL",
    "ensure_deepfilter_model_async",
    "find_or_download_deepfilter_model",
    "get_short_path_name",
    "is_audio_processor_dll_loaded",
]


_C_API_BIND_LOCK = threading.Lock()


_BOUND_C_LIBS: set[int] = set()


class AudioProcessorWrapper:
    """
    C++で実装された音声処理パイプライン(HPF -> AI Denoise -> AGC)を
    Pythonから呼び出すためのラッパークラス。
    """

    @classmethod
    def is_available(cls) -> bool:
        return is_audio_processor_dll_available()

    @staticmethod
    def _bind_c_api(lib: ctypes.CDLL) -> None:
        
        lib_id = id(lib)
        with _C_API_BIND_LOCK:
            if lib_id in _BOUND_C_LIBS:
                return
            
            lib.AudioProcessor_Create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p]
            lib.AudioProcessor_Create.restype = ctypes.c_void_p

            lib.AudioProcessor_Process.argtypes = [
                ctypes.c_void_p,
                np.ctypeslib.ndpointer(dtype=np.float32, ndim=1, flags="C_CONTIGUOUS"),
                np.ctypeslib.ndpointer(dtype=np.float32, ndim=1, flags="C_CONTIGUOUS"),
                ctypes.c_int,
            ]
            lib.AudioProcessor_Process.restype = None

            lib.AudioProcessor_SetPreProcessType.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib.AudioProcessor_SetPreProcessType.restype = None

            lib.AudioProcessor_SetDenoiseType.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib.AudioProcessor_SetDenoiseType.restype = None

            if hasattr(lib, "AudioProcessor_LoadDeepFilter"):
                lib.AudioProcessor_LoadDeepFilter.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
                lib.AudioProcessor_LoadDeepFilter.restype = ctypes.c_int

            if hasattr(lib, "AudioProcessor_IsDeepFilterLoaded"):
                lib.AudioProcessor_IsDeepFilterLoaded.argtypes = [ctypes.c_void_p]
                lib.AudioProcessor_IsDeepFilterLoaded.restype = ctypes.c_int

            if hasattr(lib, "AudioProcessor_IsDeepFilterActive"):
                lib.AudioProcessor_IsDeepFilterActive.argtypes = [ctypes.c_void_p]
                lib.AudioProcessor_IsDeepFilterActive.restype = ctypes.c_int

            lib.AudioProcessor_Destroy.argtypes = [ctypes.c_void_p]
            lib.AudioProcessor_Destroy.restype = None
            _BOUND_C_LIBS.add(lib_id)

    def __init__(self, sample_rate: int, channels: int, dll_path: Optional[str] = None) -> None:
        if sample_rate <= 0 or channels <= 0:
            raise ValueError(f"sample_rate and channels must be positive, got {sample_rate}, {channels}")
        self.processor_ptr = None
        self.lib = None
        self.sample_rate = sample_rate
        self.channels = channels
        self._preprocess_type = 1
        self._denoise_type = 0
        self._df_loaded = False
        self._model_path = b""
        self._failed_model_paths: set[bytes] = set()
        self._lock = threading.RLock()
        self._load_lock = threading.Lock()

        resolved_dll = find_audio_processor_dll(dll_path)
        if not resolved_dll:
            raise FileNotFoundError(f"AudioProcessor DLL not found. Searched in {get_search_base_dirs()}")

        self.lib = load_audio_processor_dll(resolved_dll)
        self._bind_c_api(self.lib)

        found_model = find_or_download_deepfilter_model(allow_download=False)
        if found_model:
            self._model_path = found_model.encode("utf-8")
            logging.info(f"[AudioProcessorWrapper] Found DeepFilterNet model archive at: {found_model}")
        else:
            logging.info("[AudioProcessorWrapper] DeepFilterNet model archive not found locally; will fetch asynchronously.")

        # 初期状態はDeepFilterNetモデルをロードせず軽量に生成し、DeepFilterNet選択時のみ遅延ロードする
        self.processor_ptr = self.lib.AudioProcessor_Create(sample_rate, channels, b"")
        if not self.processor_ptr:
            logging.error("[AudioProcessorWrapper] Failed to initialize AudioProcessor in C++ (returned null pointer).")

    def _is_df_loaded_locked(self) -> bool:
        if not self.processor_ptr or self.lib is None:
            return False
        if hasattr(self.lib, "AudioProcessor_IsDeepFilterLoaded"):
            return bool(self.lib.AudioProcessor_IsDeepFilterLoaded(self.processor_ptr))
        return self._df_loaded

    def _is_df_active_locked(self) -> bool:
        if not self.processor_ptr or self.lib is None:
            return False
        if hasattr(self.lib, "AudioProcessor_IsDeepFilterActive"):
            return bool(self.lib.AudioProcessor_IsDeepFilterActive(self.processor_ptr))
        return self._df_loaded and self._denoise_type == 1

    def _set_async_model_path(self, model_path: str) -> None:
        if not model_path:
            return
        with self._lock:
            if not self._model_path:
                self._model_path = model_path.encode("utf-8")

    def _ensure_df_loaded_serialized(self) -> None:
        """ロード専用ロックでTOCTOU二重ロードと失敗モデルの無限再試行を防ぎつつHPF状態を維持してロード"""
        with self._load_lock:
            with self._lock:
                if not self.processor_ptr or self.lib is None or self._is_df_loaded_locked():
                    return
                model_path_bytes = self._model_path

            if not model_path_bytes:
                # 非同期DL中または失敗クールダウン中は高頻度なos.walkと連続HTTPリトライを抑止
                if is_deepfilter_async_waiting():
                    return
                local_model = find_or_download_deepfilter_model(allow_download=False)
                if local_model:
                    model_path_bytes = local_model.encode("utf-8")
                else:
                    self_ref = weakref.ref(self)

                    def _on_model_ready(path: str) -> None:
                        inst = self_ref()
                        if inst is not None:
                            inst._set_async_model_path(path)

                    # ホットパスでの同期HTTP通信を避け、専用デーモンスレッドで事前取得
                    ensure_deepfilter_model_async(on_ready=_on_model_ready)
                    return

            if model_path_bytes in self._failed_model_paths:
                return

            with self._lock:
                if not self.processor_ptr or self.lib is None or self._is_df_loaded_locked():
                    return
                self._model_path = model_path_bytes
                if hasattr(self.lib, "AudioProcessor_LoadDeepFilter"):
                    loaded_ok = bool(self.lib.AudioProcessor_LoadDeepFilter(self.processor_ptr, model_path_bytes))
                    self._df_loaded = loaded_ok and self._is_df_loaded_locked()
                else:
                    new_ptr = self.lib.AudioProcessor_Create(self.sample_rate, self.channels, model_path_bytes)
                    if new_ptr:
                        old_ptr = self.processor_ptr
                        self.processor_ptr = new_ptr
                        self.lib.AudioProcessor_SetPreProcessType(self.processor_ptr, self._preprocess_type)
                        self.lib.AudioProcessor_Destroy(old_ptr)
                        self._df_loaded = self._is_df_loaded_locked()
                    else:
                        self._df_loaded = False

                if not self._df_loaded:
                    self._failed_model_paths.add(model_path_bytes)
                    logging.warning(
                        "[AudioProcessorWrapper] DeepFilterNet failed to load; suppressing retries for this path."
                    )

    def try_activate_deepfilter_if_ready(self) -> bool:
        """非同期ダウンロード完了後にDeepFilterNet選択中なら自動でロード・有効化する"""
        with self._lock:
            if self._denoise_type != 1 or not self.processor_ptr or self._is_df_loaded_locked():
                return self._is_df_active_locked()
        self._ensure_df_loaded_serialized()
        with self._lock:
            if self.processor_ptr and self.lib is not None and self._denoise_type == 1:
                self.lib.AudioProcessor_SetDenoiseType(self.processor_ptr, 1)
                return self._is_df_active_locked()
        return False

    def set_preprocess_type(self, type_str: str) -> None:
        if type_str == "SpeexDSP":
            type_int = 1
        elif type_str == "WebRTC":
            type_int = 2
        else:
            type_int = 0
        with self._lock:
            self._preprocess_type = type_int
            if self.processor_ptr and self.lib is not None:
                self.lib.AudioProcessor_SetPreProcessType(self.processor_ptr, type_int)

    def set_denoise_type(self, type_str: str) -> None:
        t_lower = str(type_str).lower()
        if "deepfilter" in t_lower:
            type_int = 1
        elif "rnnoise" in t_lower or "speex" in t_lower:
            type_int = 2
        else:
            type_int = 0

        if type_int == 1:
            self._ensure_df_loaded_serialized()

        with self._lock:
            if not self.processor_ptr or self.lib is None:
                return
            self._denoise_type = type_int
            self.lib.AudioProcessor_SetDenoiseType(self.processor_ptr, type_int)

    def process(self, input_data: np.ndarray) -> np.ndarray:
        """
        音声データを処理する
        input_data: shape=(frames, channels) または (frames * channels,) のfloat32配列
        """
        if input_data.size == 0:
            return input_data.copy()
        if input_data.ndim == 2 and input_data.shape[1] != self.channels:
            raise ValueError(f"Expected {self.channels} channels, got shape {input_data.shape}")

        with self._lock:
            if not self.processor_ptr or self.lib is None:
                return input_data.copy()

            input_flat = np.ascontiguousarray(input_data.reshape(-1), dtype=np.float32)
            num_frames = len(input_flat) // self.channels
            if num_frames <= 0:
                return input_data.copy()
            usable_samples = num_frames * self.channels
            proc_in = np.ascontiguousarray(input_flat[:usable_samples], dtype=np.float32)
            output_flat = np.zeros_like(proc_in)

            self.lib.AudioProcessor_Process(self.processor_ptr, proc_in, output_flat, num_frames)

        if input_data.ndim == 2:
            return output_flat.reshape(-1, self.channels)
        return output_flat

    def close(self) -> None:
        lock = getattr(self, "_lock", None)
        if lock is not None:
            with lock:
                if getattr(self, "processor_ptr", None) and getattr(self, "lib", None):
                    self.lib.AudioProcessor_Destroy(self.processor_ptr)
                    self.processor_ptr = None
        elif getattr(self, "processor_ptr", None) and getattr(self, "lib", None):
            self.lib.AudioProcessor_Destroy(self.processor_ptr)
            self.processor_ptr = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
