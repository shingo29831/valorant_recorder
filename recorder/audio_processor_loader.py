"""Module: @role: audio_processor.dllの探索・ロード・実行ディレクトリ解決およびWindows短パス変換を担うモジュール"""
import ctypes
from ctypes import wintypes
import logging
import os
import platform
import sys
import threading
from typing import Any, Optional

_AUDIO_PROCESSOR_DLL_LOCK = threading.Lock()
_AUDIO_PROCESSOR_DLL_LOADED = False
_AUDIO_PROCESSOR_POLICY_BLOCKED = False
_CACHED_AUDIO_PROCESSOR_LIB: Optional[ctypes.CDLL] = None
_CACHED_AUDIO_PROCESSOR_PATH = ""
_ADDED_DLL_DIRS: set[str] = set()
_DLL_DIR_HANDLES: list[Any] = []
_WINERROR_APP_CONTROL_BLOCKED = 4551

def is_audio_processor_dll_loaded() -> bool:
    return _AUDIO_PROCESSOR_DLL_LOADED

def get_search_base_dirs() -> list[str]:
    """PyInstaller/Nuitka/通常実行のすべてでリソース配置先を網羅する基準ディレクトリ一覧を返す"""
    candidates: list[str] = []
    if hasattr(sys, "_MEIPASS"):
        candidates.append(sys._MEIPASS)
    module_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    candidates.append(module_root)
    try:
        from core.config import get_app_base_dir

        app_base = get_app_base_dir()
        if app_base:
            candidates.append(os.path.abspath(app_base))
    except Exception:
        pass
    seen: set[str] = set()
    unique: list[str] = []
    for c in candidates:
        norm = os.path.normcase(os.path.abspath(c))
        if norm not in seen and os.path.isdir(c):
            seen.add(norm)
            unique.append(c)
    return unique

def get_short_path_name(long_name: str) -> str:
    """
    Windowsの短いパス名(8.3形式)を取得する。
    非ASCII文字(日本語など)を含むパスをC/Rustライブラリに渡す際のエラーを回避する。
    """
    if platform.system() != "Windows":
        return long_name
    try:
        _get_short_path_name_w = ctypes.windll.kernel32.GetShortPathNameW
        _get_short_path_name_w.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        _get_short_path_name_w.restype = wintypes.DWORD

        output_buf_size = _get_short_path_name_w(long_name, None, 0)
        if output_buf_size == 0:
            return long_name

        output_buf = ctypes.create_unicode_buffer(output_buf_size)
        success = _get_short_path_name_w(long_name, output_buf, output_buf_size)
        if success > 0:
            return output_buf.value
    except Exception:
        pass
    return long_name

def find_audio_processor_dll(dll_path: Optional[str] = None) -> Optional[str]:
    if dll_path is not None:
        return dll_path if os.path.isfile(dll_path) else None
    ext = ".dll" if platform.system() == "Windows" else ".so"
    for root_dir in get_search_base_dirs():
        possible_paths = [
            os.path.join(root_dir, "cpp", "audio_processor", "build", "Release", f"audio_processor{ext}"),
            os.path.join(root_dir, "cpp", "audio_processor", "build", f"audio_processor{ext}"),
            os.path.join(root_dir, "bin", f"audio_processor{ext}"),
            os.path.join(root_dir, f"audio_processor{ext}"),
        ]
        for p in possible_paths:
            if os.path.isfile(p):
                return p
    return None

def load_audio_processor_dll(dll_path: str) -> ctypes.CDLL:
    global _AUDIO_PROCESSOR_DLL_LOADED, _AUDIO_PROCESSOR_POLICY_BLOCKED
    global _CACHED_AUDIO_PROCESSOR_LIB, _CACHED_AUDIO_PROCESSOR_PATH
    norm_dll_path = os.path.normcase(os.path.abspath(dll_path))
    with _AUDIO_PROCESSOR_DLL_LOCK:
        if _AUDIO_PROCESSOR_POLICY_BLOCKED:
            err = OSError("AudioProcessor DLL is blocked by application control policy")
            err.winerror = _WINERROR_APP_CONTROL_BLOCKED  # type: ignore[attr-defined]
            raise err
        if _CACHED_AUDIO_PROCESSOR_LIB is not None and _CACHED_AUDIO_PROCESSOR_PATH == norm_dll_path:
            return _CACHED_AUDIO_PROCESSOR_LIB

        if platform.system() == "Windows":
            short_dll_dir = get_short_path_name(os.path.dirname(os.path.abspath(dll_path)))
            norm_dir = os.path.normcase(os.path.abspath(short_dll_dir))
            if hasattr(os, "add_dll_directory") and norm_dir not in _ADDED_DLL_DIRS:
                # 返却ハンドルを保持しないとGC時に検索パスが解除されるため保存する
                _DLL_DIR_HANDLES.append(os.add_dll_directory(short_dll_dir))
                _ADDED_DLL_DIRS.add(norm_dir)
            for dep_name in ("deep_filter.dll", "libspeexdsp.dll"):
                dep_path = os.path.join(short_dll_dir, dep_name)
                if os.path.isfile(dep_path):
                    try:
                        ctypes.CDLL(dep_path, winmode=0)
                    except OSError as e:
                        if getattr(e, "winerror", None) == _WINERROR_APP_CONTROL_BLOCKED:
                            _AUDIO_PROCESSOR_POLICY_BLOCKED = True
                            raise
                        logging.warning(f"[AudioProcessorWrapper] Failed to preload {dep_name}: {e}")
                    except Exception as e:
                        logging.warning(f"[AudioProcessorWrapper] Failed to preload {dep_name}: {e}")
        try:
            lib = ctypes.CDLL(get_short_path_name(dll_path), winmode=0)
        except OSError as e:
            if getattr(e, "winerror", None) == _WINERROR_APP_CONTROL_BLOCKED:
                _AUDIO_PROCESSOR_POLICY_BLOCKED = True
            raise
        _CACHED_AUDIO_PROCESSOR_LIB = lib
        _CACHED_AUDIO_PROCESSOR_PATH = norm_dll_path
        _AUDIO_PROCESSOR_DLL_LOADED = True
        return lib

def is_audio_processor_dll_available() -> bool:
    with _AUDIO_PROCESSOR_DLL_LOCK:
        if _AUDIO_PROCESSOR_DLL_LOADED:
            return True
        if _AUDIO_PROCESSOR_POLICY_BLOCKED:
            return False
    try:
        # main.py非経由の直接呼び出しでも未ロード時1回だけリビルドを済ませてからロード
        try:
            from recorder.native_bridge import try_rebuild_native_recorder

            try_rebuild_native_recorder()
        except Exception:
            pass
        dll_path = find_audio_processor_dll()
        if not dll_path:
            return False
        load_audio_processor_dll(dll_path)
        return True
    except Exception as e:
        logging.warning(f"[AudioProcessorWrapper] Failed to load DLL: {e}")
        return False
