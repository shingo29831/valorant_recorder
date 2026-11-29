"""Module: @role: Pure Python録画のFFmpegサブプロセス起動・標準入力パイプ書込・ログ監視・終了回収を担うモジュール"""
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Callable, Optional

from recorder.python_capture_workers import BELOW_NORMAL_PRIORITY_CLASS, NORMAL_PRIORITY_CLASS

CAPTURE_STARTED_MARKERS = ("Stream mapping:", "Press [q]", "Output #0", "frame=")

def force_signal_writer_stop(
    writer_stop: threading.Event,
    out_pipe_queue: queue.Queue[Optional[bytes]],
) -> None:
    writer_stop.set()
    while True:
        try:
            out_pipe_queue.put_nowait(None)
            return
        except queue.Full:
            try:
                out_pipe_queue.get_nowait()
            except queue.Empty:
                return

class PythonFFmpegPipe:
    """FFmpegプロセスの生成・stdin音声パイプ書込・stderrログ読取・確実なプロセス終了を担う"""

    def __init__(
        self,
        save_file_path: str,
        ffmpeg_cmd: str,
        low_priority: bool,
        *,
        is_running: Callable[[], bool],
        request_stop: Callable[[], None],
        log: Callable[[str], None],
        set_last_error: Callable[[str], None],
        set_active_process: Callable[[Optional[subprocess.Popen]], None],
        clear_active_process: Callable[[], None],
    ) -> None:
        save_dir = os.path.dirname(save_file_path) if save_file_path else "."
        self._ffmpeg_log_path = os.path.join(save_dir or ".", "native_ffmpeg.log")
        self._ffmpeg_cmd = ffmpeg_cmd
        self._low_priority = low_priority
        self._is_running = is_running
        self._request_stop = request_stop
        self._log = log
        self._set_last_error = set_last_error
        self._set_active_process = set_active_process
        self._clear_active_process = clear_active_process

        self._proc: Optional[subprocess.Popen] = None
        self._log_thread: Optional[threading.Thread] = None
        self._writer_thread: Optional[threading.Thread] = None
        self._writer_stop = threading.Event()
        # asetpts=N/SR/TBのため出力音声は破棄せず10秒分の十分なキューでバックプレッシャー制御する
        self._out_pipe_queue: queue.Queue[Optional[bytes]] = queue.Queue(maxsize=500)
        self._writer_alive = False
        self._capture_started = threading.Event()
        self._capture_started_perf = 0.0

    @property
    def writer_alive(self) -> bool:
        return self._writer_alive

    @property
    def capture_started_perf(self) -> float:
        return self._capture_started_perf

    @property
    def returncode(self) -> Optional[int]:
        return self._proc.returncode if self._proc is not None else None

    def poll(self) -> Optional[int]:
        return self._proc.poll() if self._proc is not None else None

    def is_process_alive(self) -> bool:
        return self.poll() is None

    def start_process(self) -> bool:
        creationflags = 0
        startupinfo = None
        if sys.platform == "win32":
            prio_flag = BELOW_NORMAL_PRIORITY_CLASS if self._low_priority else NORMAL_PRIORITY_CLASS
            creationflags = subprocess.CREATE_NO_WINDOW | prio_flag
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = subprocess.SW_HIDE

        self._log(f"Executing FFmpeg command: {self._ffmpeg_cmd}")
        try:
            self._proc = subprocess.Popen(
                self._ffmpeg_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                creationflags=creationflags,
                startupinfo=startupinfo,
            )
        except Exception as e:
            self._set_last_error(f"Failed to start FFmpeg process: {e}")
            return False

        self._set_active_process(self._proc)
        return True

    def start_log_reader(self) -> None:
        proc = self._proc
        if proc is None:
            return

        def _ffmpeg_log_reader() -> None:
            acc = ""
            try:
                with open(self._ffmpeg_log_path, "wb") as lf:
                    stream = proc.stdout
                    while stream is not None:
                        chunk = stream.read(1024)
                        if not chunk:
                            break
                        lf.write(chunk)
                        if not self._capture_started.is_set():
                            lf.flush()
                            acc += chunk.decode("utf-8", errors="replace")
                            if any(m in acc for m in CAPTURE_STARTED_MARKERS):
                                self._capture_started_perf = time.perf_counter()
                                self._capture_started.set()
                            if len(acc) > 16384:
                                acc = acc[-4096:]
            except Exception:
                pass

        self._log_thread = threading.Thread(target=_ffmpeg_log_reader, name="PythonFFmpegLogReader", daemon=True)
        self._log_thread.start()

    def start_writer(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._writer_alive = True

        def _pipe_writer() -> None:
            try:
                stdin = proc.stdin
                while True:
                    try:
                        payload = self._out_pipe_queue.get(timeout=0.05)
                    except queue.Empty:
                        if self._writer_stop.is_set():
                            break
                        continue
                    if payload is None or stdin is None:
                        break
                    try:
                        stdin.write(payload)
                    except (BrokenPipeError, OSError) as write_err:
                        self._log(f"FFmpeg stdin write closed: {write_err}")
                        self._request_stop()
                        break
                if stdin is not None and not self._writer_stop.is_set():
                    try:
                        stdin.flush()
                    except OSError:
                        pass
            finally:
                self._writer_alive = False

        self._writer_thread = threading.Thread(target=_pipe_writer, name="PythonFFmpegPipeWriter", daemon=True)
        self._writer_thread.start()

    def enqueue(self, raw_bytes: bytes) -> bool:
        while self._writer_alive and self.poll() is None and not self._writer_stop.is_set():
            try:
                self._out_pipe_queue.put(raw_bytes, timeout=0.05)
                return True
            except queue.Full:
                if not self._is_running():
                    return False
        return False

    def wait_for_capture_started(self, timeout: float = 3.0) -> bool:
        sync_wait_start = time.monotonic()
        while self._is_running():
            if self.poll() is not None:
                self._set_last_error(
                    f"FFmpeg process exited during initialization with code {self.returncode}"
                )
                return False
            if self._capture_started.is_set() or (time.monotonic() - sync_wait_start) >= timeout:
                return True
            time.sleep(0.005)
        return False

    def finish_writer(self) -> None:
        """正常停止時にキュー残余を書き切ってからライタースレッドを終了する"""
        if self._writer_thread is not None and self._writer_thread.is_alive():
            try:
                self._out_pipe_queue.put(None, timeout=0.5)
            except queue.Full:
                force_signal_writer_stop(self._writer_stop, self._out_pipe_queue)
            self._writer_thread.join(timeout=1.5)

    def cleanup(self) -> None:
        if self._writer_thread is not None and self._writer_thread.is_alive():
            force_signal_writer_stop(self._writer_stop, self._out_pipe_queue)
            self._writer_thread.join(timeout=0.5)

        proc = self._proc
        if proc is not None:
            # 独立-filter_complex + -shortest構成により、pipe:0のEOF(stdin.close)のみでMKV末尾まで綺麗に終了できる
            if (self._writer_thread is None or not self._writer_thread.is_alive()) and proc.stdin is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            if proc.poll() is None:
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    self._log("Warning: FFmpeg process did not exit on pipe EOF in time. Terminating...")
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.0)
                    except Exception:
                        try:
                            proc.kill()
                            proc.wait(timeout=1.0)
                        except Exception:
                            pass
            if self._writer_thread is not None and self._writer_thread.is_alive():
                self._writer_thread.join(timeout=0.5)
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            # ログ欠損を防ぐため、プロセス終了後にlog_threadがEOFまで書き切るのを待ってからstdoutを閉じる
            if self._log_thread is not None and self._log_thread.is_alive():
                self._log_thread.join(timeout=1.5)
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass

        self._clear_active_process()
