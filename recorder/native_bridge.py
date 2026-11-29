"""Module: @role: C++ネイティブ録音モジュール(native_recorder.dll)の自動ビルド・ロード・バックエンド切替・診断ログ収集を担うモジュール"""
import ctypes
from datetime import datetime
import logging
import os
import subprocess
import sys
import threading
from typing import Any, Optional
from core.config import get_app_base_dir, is_compiled_binary
from recorder.audio_processor_wrapper import (
    ensure_deepfilter_model_async,
    find_or_download_deepfilter_model,
    is_audio_processor_dll_loaded,
)
from recorder.ffmpeg_remuxer import remux_mkv_segments_to_mp4, remux_mkv_to_mp4
from recorder.python_recorder import get_python_recorder_backend

__all__ = [
    "RecorderConfig",
    "collect_and_save_diagnostic",
    "get_recorder_backend_info",
    "load_native_recorder_dll",
    "load_recorder_backend",
    "remux_mkv_segments_to_mp4",
    "remux_mkv_to_mp4",
    "resolve_deepfilter_model_path",
    "try_rebuild_native_recorder",
]

_REBUILD_LOCK = threading.Lock()
_BACKEND_STATE_LOCK = threading.RLock()
_REBUILD_CHECKED = False
_NATIVE_DLL_LOADED = False
_CACHED_NATIVE_LIB: Optional[ctypes.CDLL] = None
_ACTIVE_BACKEND_MODE: str = "unknown"
_NATIVE_LOAD_ERROR: str = ""
_NATIVE_BLOCKED_BY_POLICY: bool = False
_WINERROR_APP_CONTROL_BLOCKED = 4551


class RecorderConfig(ctypes.Structure):
    _fields_ = [
        ("mic_gain", ctypes.c_float),
        ("system_gain", ctypes.c_float),
        ("noise_gate_threshold", ctypes.c_float),
        ("mic_device_name", ctypes.c_char_p),
        ("ffmpeg_command", ctypes.c_char_p),
        ("save_file_path", ctypes.c_char_p),
        ("temp_file_path", ctypes.c_char_p),
        ("ffmpeg_path", ctypes.c_char_p),
        ("df_model_path", ctypes.c_char_p),
        ("denoise_mode", ctypes.c_int32),
        ("preprocess_mode", ctypes.c_int32),
        ("low_priority", ctypes.c_int32),
        ("system_device_name", ctypes.c_char_p),
        ("chat_device_name", ctypes.c_char_p),
        ("chat_gain", ctypes.c_float),
        ("chat_enabled", ctypes.c_int32),
    ]


def try_rebuild_native_recorder() -> None:
    """C++のソースファイルがDLLより新しい場合、全DLL未ロード時に1回限りCMakeビルドを実行する。"""
    global _REBUILD_CHECKED
    if is_compiled_binary():
        return
    # ビルド完了までロックを保持し、DLL既ロード時はファイルロック競合・シンボル不整合を防ぐためスキップ
    with _REBUILD_LOCK:
        if _REBUILD_CHECKED or _NATIVE_DLL_LOADED or is_audio_processor_dll_loaded():
            return
        _REBUILD_CHECKED = True

        try:
            base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "cpp", "audio_processor"))
            cpp_sources = [
                os.path.join(base_dir, "CMakeLists.txt"),
                os.path.join(base_dir, "NativeRecorder.cpp"),
                os.path.join(base_dir, "NativeRecorder.h"),
                os.path.join(base_dir, "NativeRecorderInternal.h"),
                os.path.join(base_dir, "NativeRecorderAudio.cpp"),
                os.path.join(base_dir, "NativeRecorderAudio.h"),
                os.path.join(base_dir, "NativeRecorderSession.cpp"),
                os.path.join(base_dir, "NativeRecorderSession.h"),
                os.path.join(base_dir, "NativeAudioUtils.h"),
                os.path.join(base_dir, "FFmpegProcess.cpp"),
                os.path.join(base_dir, "FFmpegProcess.h"),
                os.path.join(base_dir, "WasapiCapture.cpp"),
                os.path.join(base_dir, "WasapiCapture.h"),
                os.path.join(base_dir, "AudioProcessor.cpp"),
                os.path.join(base_dir, "AudioProcessor.h"),
                os.path.join(base_dir, "AudioProcessorUtils.h"),
                os.path.join(base_dir, "AudioProcessorLifecycle.cpp"),
                os.path.join(base_dir, "AudioProcessorDfAnalysis.cpp"),
                os.path.join(base_dir, "AudioProcessorDeepFilter.cpp"),
                os.path.join(base_dir, "DeepFilterProbe.cpp"),
                os.path.join(base_dir, "DeepFilterProbe.h"),
            ]
            build_dir = os.path.join(base_dir, "build")
            dll_paths = [
                os.path.join(build_dir, "Release", "native_recorder.dll"),
                os.path.join(build_dir, "Release", "audio_processor.dll"),
            ]

            existing_sources = [p for p in cpp_sources if os.path.exists(p)]
            if not existing_sources:
                return

            max_src_mtime = max(os.path.getmtime(p) for p in existing_sources)
            needs_build = any(
                (not os.path.exists(dll_p) or max_src_mtime > os.path.getmtime(dll_p)) for dll_p in dll_paths
            )

            if needs_build:
                logging.info("[FFmpegRecorder] Newer C++ source detected. Rebuilding native_recorder.dll...")
                os.makedirs(build_dir, exist_ok=True)
                res = subprocess.run(
                    ["cmake", "--build", ".", "--config", "Release"],
                    cwd=build_dir,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    timeout=60,
                )
                if res.returncode == 0:
                    logging.info("[FFmpegRecorder] C++ module successfully rebuilt.")
                else:
                    logging.warning(
                        f"[FFmpegRecorder] Auto-rebuild skipped: {res.stderr.decode('utf-8', errors='replace')}"
                    )
        except Exception as e:
            logging.warning(f"[FFmpegRecorder] Auto-rebuild check skipped: {e}")


def _get_native_dll_candidates() -> list[str]:
    roots: list[str] = []
    if hasattr(sys, "_MEIPASS"):
        roots.append(sys._MEIPASS)
    roots.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
    try:
        app_base = get_app_base_dir()
        if app_base:
            roots.append(os.path.abspath(app_base))
    except Exception:
        pass

    candidates: list[str] = []
    seen: set[str] = set()
    for root in roots:
        if not os.path.isdir(root):
            continue
        for rel in (
            os.path.join("cpp", "audio_processor", "build", "Release", "native_recorder.dll"),
            os.path.join("cpp", "audio_processor", "build", "native_recorder.dll"),
            os.path.join("bin", "native_recorder.dll"),
            "native_recorder.dll",
        ):
            full_p = os.path.abspath(os.path.join(root, rel))
            norm = os.path.normcase(full_p)
            if norm not in seen:
                seen.add(norm)
                candidates.append(full_p)
    return candidates


def get_recorder_backend_info(probe_if_unknown: bool = False) -> dict[str, Any]:
    with _BACKEND_STATE_LOCK:
        if probe_if_unknown and _ACTIVE_BACKEND_MODE == "unknown":
            try:
                load_recorder_backend()
            except Exception:
                pass
        return {
            "mode": _ACTIVE_BACKEND_MODE,
            "native_error": _NATIVE_LOAD_ERROR,
            "blocked_by_policy": _NATIVE_BLOCKED_BY_POLICY,
        }


def load_native_recorder_dll() -> ctypes.CDLL:
    global _NATIVE_DLL_LOADED, _CACHED_NATIVE_LIB, _NATIVE_LOAD_ERROR, _NATIVE_BLOCKED_BY_POLICY
    with _BACKEND_STATE_LOCK:
        if _CACHED_NATIVE_LIB is not None:
            return _CACHED_NATIVE_LIB

        possible_paths = _get_native_dll_candidates()
        dll_path = next((p for p in possible_paths if os.path.exists(p)), None)
        if not dll_path:
            _NATIVE_LOAD_ERROR = "native_recorder.dll not found"
            raise FileNotFoundError(
                f"native_recorder.dll not found in {possible_paths[:2]}. Please ensure C++ build was successful."
            )

        dll_dir = os.path.dirname(dll_path)
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(dll_dir)

        load_with_altered_search_path = 8
        for dep_dll in ("deep_filter.dll", "libspeexdsp.dll", "audio_processor.dll"):
            dep_path = os.path.join(dll_dir, dep_dll)
            if os.path.exists(dep_path):
                try:
                    ctypes.CDLL(dep_path, winmode=load_with_altered_search_path)
                except OSError as e:
                    if getattr(e, "winerror", None) == _WINERROR_APP_CONTROL_BLOCKED:
                        _NATIVE_BLOCKED_BY_POLICY = True
                        _NATIVE_LOAD_ERROR = str(e)
                        raise RuntimeError(f"Failed to load native recorder module: {e}") from e
                    logging.warning(f"[FFmpegRecorder] Failed to preload {dep_dll}: {e}")
                except Exception as e:
                    logging.warning(f"[FFmpegRecorder] Failed to preload {dep_dll}: {e}")
            else:
                logging.warning(f"[FFmpegRecorder] Dependency not found: {dep_path}")

        with _REBUILD_LOCK:
            try:
                native_lib = ctypes.CDLL(dll_path, winmode=load_with_altered_search_path)
                _NATIVE_DLL_LOADED = True
                _NATIVE_LOAD_ERROR = ""
                _NATIVE_BLOCKED_BY_POLICY = False
            except OSError as e:
                if getattr(e, "winerror", None) == _WINERROR_APP_CONTROL_BLOCKED:
                    _NATIVE_BLOCKED_BY_POLICY = True
                _NATIVE_LOAD_ERROR = str(e)
                logging.warning(f"[FFmpegRecorder] Failed to load native_recorder.dll: {e}")
                raise RuntimeError(f"Failed to load native recorder module: {e}") from e
            except Exception as e:
                _NATIVE_LOAD_ERROR = str(e)
                logging.warning(f"[FFmpegRecorder] Failed to load native_recorder.dll: {e}")
                raise RuntimeError(f"Failed to load native recorder module: {e}") from e

        native_lib.Recorder_Start.argtypes = [ctypes.POINTER(RecorderConfig)]
        native_lib.Recorder_Start.restype = ctypes.c_bool
        native_lib.Recorder_Stop.argtypes = []
        native_lib.Recorder_IsRunning.restype = ctypes.c_bool
        if hasattr(native_lib, "Recorder_GetStartupState"):
            native_lib.Recorder_GetStartupState.argtypes = []
            native_lib.Recorder_GetStartupState.restype = ctypes.c_int32
        native_lib.Recorder_GetLastError.restype = ctypes.c_char_p
        if hasattr(native_lib, "Recorder_SetLowPriority"):
            native_lib.Recorder_SetLowPriority.argtypes = [ctypes.c_bool]
            native_lib.Recorder_SetLowPriority.restype = None
        if hasattr(native_lib, "Recorder_GetActualStartTimeMs"):
            native_lib.Recorder_GetActualStartTimeMs.argtypes = []
            native_lib.Recorder_GetActualStartTimeMs.restype = ctypes.c_int64
        if hasattr(native_lib, "Recorder_GetActualEndTimeMs"):
            native_lib.Recorder_GetActualEndTimeMs.argtypes = []
            native_lib.Recorder_GetActualEndTimeMs.restype = ctypes.c_int64
        if hasattr(native_lib, "Recorder_SupportsChatTrack"):
            native_lib.Recorder_SupportsChatTrack.argtypes = []
            native_lib.Recorder_SupportsChatTrack.restype = ctypes.c_bool

        _CACHED_NATIVE_LIB = native_lib
        return native_lib


def load_recorder_backend() -> tuple[Any, str]:
    """ネイティブDLLを優先ロードし、OSポリシー制限(WinError 4551)等で利用不可時はPure Pythonバックエンドへ自動切替する"""
    global _ACTIVE_BACKEND_MODE
    with _BACKEND_STATE_LOCK:
        if _NATIVE_BLOCKED_BY_POLICY:
            _ACTIVE_BACKEND_MODE = "python"
            return get_python_recorder_backend(), "python"
        try:
            native_lib = load_native_recorder_dll()
            _ACTIVE_BACKEND_MODE = "native"
            return native_lib, "native"
        except Exception as e:
            _ACTIVE_BACKEND_MODE = "python"
            if _NATIVE_BLOCKED_BY_POLICY:
                logging.warning(
                    "[FFmpegRecorder] native_recorder.dll was blocked by Windows Application Control "
                    "(Smart App Control / WDAC, WinError 4551). Switching to Pure Python recorder backend."
                )
            else:
                logging.warning(
                    f"[FFmpegRecorder] Native recorder backend unavailable ({e}). "
                    "Switching to Pure Python recorder backend."
                )
            return get_python_recorder_backend(), "python"


def resolve_deepfilter_model_path(denoise_mode: int) -> str:
    if denoise_mode != 1:
        return ""
    # 手動録画(UIスレッド)等のホットパスをブロックしないためローカルのみ即時解決し、不在時は裏で取得
    model_path = find_or_download_deepfilter_model(allow_download=False)
    if not model_path:
        ensure_deepfilter_model_async()
    return model_path


def collect_and_save_diagnostic(native_lib: ctypes.CDLL, save_dir: str, err_msg: str) -> None:
    # PyInstaller環境の一時フォルダ消失を防ぎ永続ログディレクトリへ保存
    app_data_dir = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ValorantRecorder")
    os.makedirs(app_data_dir, exist_ok=True)
    diagnostic_path = os.path.join(app_data_dir, "recording_diagnostic.log")
    try:
        with open(diagnostic_path, "w", encoding="utf-8") as f:
            f.write("=== Recording Error Diagnostic ===\n")
            f.write(f"Timestamp: {datetime.now()}\n")
            f.write(f"Error Message: {err_msg}\n\n")

            try:
                last_err = native_lib.Recorder_GetLastError().decode("utf-8", errors="replace")
                f.write(f"[NativeRecorder Last Error]: {last_err}\n\n")
            except Exception as e:
                f.write(f"[NativeRecorder Last Error]: (Failed to read: {e})\n\n")

            log_targets = [
                ("native_recorder_debug.log", os.path.join(save_dir, "native_recorder_debug.log")),
                ("native_ffmpeg.log", os.path.join(save_dir, "native_ffmpeg.log")),
                (
                    "app.log",
                    os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ValorantRecorder", "app.log"),
                ),
            ]
            for label, path in log_targets:
                f.write(f"--- {label} ({path}) ---\n")
                if os.path.exists(path):
                    with open(path, "r", encoding="utf-8", errors="replace") as lf:
                        f.write(lf.read()[-3000:])
                else:
                    f.write("File not found.\n")
                f.write("\n\n")
        logging.info(f"[FFmpegRecorder] Diagnostic log saved to: {diagnostic_path}")
    except Exception as write_err:
        logging.error(f"[FFmpegRecorder] Failed to write diagnostic log: {write_err}")
