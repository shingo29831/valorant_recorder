"""Module: @role: DeepFilterNet3モデルアーカイブの探索・整合性検証・安全ダウンロード・非同期取得を担うモジュール"""
import logging
import os
import tarfile
import threading
import time
from typing import Callable, Optional
import urllib.request

from recorder.audio_processor_loader import get_search_base_dirs, get_short_path_name

DEEPFILTER_MODEL_URL = "https://github.com/Rikorose/DeepFilterNet/raw/main/models/DeepFilterNet3_onnx.tar.gz"
_MIN_MODEL_ARCHIVE_BYTES = 1024 * 1024
_MODEL_DOWNLOAD_TIMEOUT_SEC = 20
_DOWNLOAD_CHUNK_BYTES = 65536
_ASYNC_DOWNLOAD_RETRY_COOLDOWN_SEC = 60.0
_MODEL_DOWNLOAD_LOCK = threading.Lock()
_VALIDATED_ARCHIVE_CACHE: dict[str, tuple[int, int, bool]] = {}
_VALIDATED_ARCHIVE_LOCK = threading.Lock()
_ASYNC_DOWNLOAD_LOCK = threading.Lock()
_ASYNC_DOWNLOAD_IN_PROGRESS = False
_ASYNC_DOWNLOAD_RETRY_AFTER = 0.0
_ASYNC_DOWNLOAD_CALLBACKS: list[Callable[[str], None]] = []

def is_deepfilter_async_waiting() -> bool:
    """非同期ダウンロードが進行中、または失敗後の再試行クールダウン中かを返す"""
    with _ASYNC_DOWNLOAD_LOCK:
        if _ASYNC_DOWNLOAD_IN_PROGRESS:
            return True
        return time.monotonic() < _ASYNC_DOWNLOAD_RETRY_AFTER

def _get_app_data_model_path() -> str:
    try:
        from core.config import get_app_data_dir

        base_data_dir = get_app_data_dir()
    except Exception:
        base_data_dir = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ValoReco")
    return os.path.join(base_data_dir, "models", "DeepFilterNet3", "DeepFilterNet3_onnx.tar.gz")

def _get_download_target_paths(app_data_model: str) -> list[str]:
    """配布バイナリの一時展開先への保存を避け、永続保存先の候補リストを返す"""
    targets: list[str] = []
    try:
        from core.config import is_compiled_binary, is_temp_extraction_dir

        module_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        if not is_compiled_binary() and not is_temp_extraction_dir(module_root):
            targets.append(
                os.path.join(
                    module_root,
                    "cpp",
                    "audio_processor",
                    "models",
                    "DeepFilterNet3",
                    "DeepFilterNet3_onnx.tar.gz",
                )
            )
    except Exception:
        pass
    targets.append(app_data_model)
    seen: set[str] = set()
    unique: list[str] = []
    for t in targets:
        norm = os.path.normcase(os.path.abspath(t))
        if norm not in seen:
            seen.add(norm)
            unique.append(t)
    return unique

def _is_valid_deepfilter_archive(path: str, use_cache: bool = True, save_cache: bool = True) -> bool:
    """tar.gzアーカイブの切り詰め・破損・HTMLエラーページを検証（成否ともstatキャッシュ）"""
    try:
        if not os.path.isfile(path):
            return False
        st = os.stat(path)
        norm = os.path.normcase(os.path.abspath(path))
        if st.st_size < _MIN_MODEL_ARCHIVE_BYTES:
            return False
        if use_cache:
            with _VALIDATED_ARCHIVE_LOCK:
                cached = _VALIDATED_ARCHIVE_CACHE.get(norm)
                if cached is not None and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
                    return cached[2]

        valid = False
        onnx_verified = False
        try:
            with tarfile.open(path, "r:gz") as tf:
                for member in tf:
                    if member.isfile() and member.name.lower().endswith(".onnx") and member.size > 0:
                        extracted = tf.extractfile(member)
                        if extracted is None or len(extracted.read(16)) == 0:
                            onnx_verified = False
                            break
                        onnx_verified = True
                valid = onnx_verified
        except Exception:
            valid = False

        if save_cache:
            with _VALIDATED_ARCHIVE_LOCK:
                _VALIDATED_ARCHIVE_CACHE[norm] = (st.st_size, st.st_mtime_ns, valid)
        return valid
    except Exception:
        return False

def _download_deepfilter_archive(target_path: str) -> bool:
    """タイムアウト付きストリーミング取得と整合性検証のうえで原子的配置する"""
    tmp_path = f"{target_path}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        req = urllib.request.Request(DEEPFILTER_MODEL_URL, headers={"User-Agent": "ValoReco"})
        with urllib.request.urlopen(req, timeout=_MODEL_DOWNLOAD_TIMEOUT_SEC) as resp:
            with open(tmp_path, "wb") as out_f:
                while True:
                    chunk = resp.read(_DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    out_f.write(chunk)
        # 一時ファイルパスで検証キャッシュ辞書を汚染しないようsave_cache=Falseを指定
        if not _is_valid_deepfilter_archive(tmp_path, use_cache=False, save_cache=False):
            logging.warning(f"[DeepFilterNet] Downloaded archive failed integrity check: {tmp_path}")
            return False
        os.replace(tmp_path, target_path)
        _is_valid_deepfilter_archive(target_path, use_cache=False, save_cache=True)
        logging.info(f"[DeepFilterNet] Model downloaded and verified: {target_path}")
        return True
    except Exception as e:
        logging.warning(f"[DeepFilterNet] Model download failed for {target_path}: {e}")
        return False
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

def find_or_download_deepfilter_model(allow_download: bool = False) -> str:
    """DeepFilterNet3モデルアーカイブ(.tar.gz)を探索し、必要時は永続領域へ安全にダウンロードする"""
    global _ASYNC_DOWNLOAD_RETRY_AFTER
    base_dirs = get_search_base_dirs()
    app_data_model = _get_app_data_model_path()

    candidate_paths: list[str] = []
    for bdir in base_dirs:
        candidate_paths.extend([
            os.path.join(bdir, "cpp", "audio_processor", "models", "DeepFilterNet3", "DeepFilterNet3_onnx.tar.gz"),
            os.path.join(bdir, "cpp", "audio_processor", "DeepFilterNet3_onnx.tar.gz"),
            os.path.join(bdir, "models", "DeepFilterNet3", "DeepFilterNet3_onnx.tar.gz"),
            os.path.join(bdir, "models", "DeepFilterNet3_onnx.tar.gz"),
            os.path.join(bdir, "cpp", "audio_processor", "models", "DeepFilterNet3_onnx.tar.gz"),
        ])
    candidate_paths.append(app_data_model)

    for p in candidate_paths:
        if _is_valid_deepfilter_archive(p):
            return get_short_path_name(os.path.abspath(p)).replace("\\", "/")

    # 無関係な大量ファイルの走査を避けるためcppとmodelsサブディレクトリのみ探索
    for bdir in base_dirs:
        for sub in (os.path.join(bdir, "cpp"), os.path.join(bdir, "models")):
            if not os.path.isdir(sub):
                continue
            for root, _, files in os.walk(sub):
                for f in files:
                    if f.endswith(".tar.gz") and "deepfilter" in f.lower():
                        full_p = os.path.join(root, f)
                        if _is_valid_deepfilter_archive(full_p):
                            return get_short_path_name(os.path.abspath(full_p)).replace("\\", "/")

    if allow_download:
        with _MODEL_DOWNLOAD_LOCK:
            targets = _get_download_target_paths(app_data_model)
            for target_path in targets:
                if _is_valid_deepfilter_archive(target_path):
                    _ASYNC_DOWNLOAD_RETRY_AFTER = 0.0
                    return get_short_path_name(os.path.abspath(target_path)).replace("\\", "/")
            for target_path in targets:
                if _download_deepfilter_archive(target_path):
                    _ASYNC_DOWNLOAD_RETRY_AFTER = 0.0
                    return get_short_path_name(os.path.abspath(target_path)).replace("\\", "/")
    return ""

def ensure_deepfilter_model_async(on_ready: Optional[Callable[[str], None]] = None) -> None:
    """UI・音声ループをブロックしない専用デーモンスレッドでDeepFilterNetモデルを事前取得する"""
    global _ASYNC_DOWNLOAD_IN_PROGRESS, _ASYNC_DOWNLOAD_RETRY_AFTER
    with _ASYNC_DOWNLOAD_LOCK:
        if _ASYNC_DOWNLOAD_IN_PROGRESS:
            if on_ready is not None:
                _ASYNC_DOWNLOAD_CALLBACKS.append(on_ready)
            return
        if time.monotonic() < _ASYNC_DOWNLOAD_RETRY_AFTER:
            return

    existing = find_or_download_deepfilter_model(allow_download=False)
    if existing:
        if on_ready is not None:
            try:
                on_ready(existing)
            except Exception:
                pass
        return

    with _ASYNC_DOWNLOAD_LOCK:
        if on_ready is not None:
            _ASYNC_DOWNLOAD_CALLBACKS.append(on_ready)
        if _ASYNC_DOWNLOAD_IN_PROGRESS:
            return
        if time.monotonic() < _ASYNC_DOWNLOAD_RETRY_AFTER:
            _ASYNC_DOWNLOAD_CALLBACKS.clear()
            return
        _ASYNC_DOWNLOAD_IN_PROGRESS = True

    def _worker() -> None:
        global _ASYNC_DOWNLOAD_IN_PROGRESS, _ASYNC_DOWNLOAD_RETRY_AFTER
        model_path = ""
        try:
            model_path = find_or_download_deepfilter_model(allow_download=True)
        except Exception as e:
            logging.warning(f"[DeepFilterNet] Background model download failed: {e}")
        finally:
            with _ASYNC_DOWNLOAD_LOCK:
                callbacks = list(_ASYNC_DOWNLOAD_CALLBACKS)
                _ASYNC_DOWNLOAD_CALLBACKS.clear()
                _ASYNC_DOWNLOAD_IN_PROGRESS = False
                if not model_path:
                    _ASYNC_DOWNLOAD_RETRY_AFTER = time.monotonic() + _ASYNC_DOWNLOAD_RETRY_COOLDOWN_SEC
                else:
                    _ASYNC_DOWNLOAD_RETRY_AFTER = 0.0
        if model_path:
            for cb in callbacks:
                try:
                    cb(model_path)
                except Exception:
                    pass

    threading.Thread(target=_worker, name="DeepFilterModelDownloader", daemon=True).start()
