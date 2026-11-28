"""Module: @role: システム・チャット・マイク音声モニタースレッドの起動・停止・安全回収・状態追従を担うモジュール"""
from typing import Callable, Optional
from PyQt6.QtCore import QCoreApplication, QObject, QThread, Qt, pyqtSlot
from ui.audio_monitor_threads import MicMonitorThread, SystemAudioMonitorThread
from ui.settings_audio_config import DEVICE_DEFAULT, DEVICE_NONE

class _RetiredThreadKeeper(QObject):
    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.threads: list[QThread] = []

    def track(self, thread: QThread) -> None:
        if thread not in self.threads:
            self.threads.append(thread)
            thread.finished.connect(
                self._cleanup_finished, Qt.ConnectionType.QueuedConnection
            )
        if not thread.isRunning():
            self._cleanup_finished()

    @pyqtSlot()
    def _cleanup_finished(self) -> None:
        self.threads[:] = [t for t in self.threads if t.isRunning()]

    @pyqtSlot()
    def wait_all(self) -> None:
        for t in list(self.threads):
            if t.isRunning():
                t.wait(500)
        self._cleanup_finished()

_RETIRED_KEEPER: Optional[_RetiredThreadKeeper] = None

def _get_retired_thread_keeper() -> Optional[_RetiredThreadKeeper]:
    global _RETIRED_KEEPER
    app = QCoreApplication.instance()
    if app is None:
        return None
    keeper_alive = False
    if _RETIRED_KEEPER is not None:
        try:
            keeper_alive = _RETIRED_KEEPER.parent() is app
        except RuntimeError:
            keeper_alive = False
    if not keeper_alive:
        _RETIRED_KEEPER = _RetiredThreadKeeper(app)
        app.aboutToQuit.connect(_RETIRED_KEEPER.wait_all)
    return _RETIRED_KEEPER

class AudioMonitorController(QObject):
    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.monitor_thread: Optional[MicMonitorThread] = None
        self.sys_monitor_thread: Optional[SystemAudioMonitorThread] = None
        self.chat_monitor_thread: Optional[SystemAudioMonitorThread] = None
        self.stopping_threads: list[QThread] = []

    @pyqtSlot()
    def _cleanup_finished_threads(self) -> None:
        self.stopping_threads[:] = [t for t in self.stopping_threads if t.isRunning()]

    def retire_thread(self, thread: QThread) -> None:
        try:
            thread.level_ready.disconnect()
        except Exception:
            pass
        thread.stop()
        if thread.isRunning():
            # ワーカースレッド上の自己破棄およびWidget破棄時の稼働中QThread解放によるqFatalを防ぐ
            if thread not in self.stopping_threads:
                self.stopping_threads.append(thread)
                thread.finished.connect(
                    self._cleanup_finished_threads, Qt.ConnectionType.QueuedConnection
                )
            keeper = _get_retired_thread_keeper()
            if keeper is not None:
                keeper.track(thread)
            if not thread.isRunning():
                self._cleanup_finished_threads()

    def start_chat_monitor(
        self,
        chat_separate: bool,
        chat_dev: Optional[str],
        chat_gain: float,
        on_level: Callable[[float], None],
    ) -> None:
        if self.chat_monitor_thread is not None and not self.chat_monitor_thread.isRunning():
            self.retire_thread(self.chat_monitor_thread)
            self.chat_monitor_thread = None

        if self.chat_monitor_thread is None and chat_separate and chat_dev and chat_dev != DEVICE_NONE:
            allow_fallback = (chat_dev == DEVICE_DEFAULT)
            self.chat_monitor_thread = SystemAudioMonitorThread(
                chat_gain, device_name=chat_dev, allow_default_fallback=allow_fallback
            )
            self.chat_monitor_thread.level_ready.connect(on_level)
            self.chat_monitor_thread.start()

    def stop_chat_monitor(self, on_reset: Optional[Callable[[float], None]] = None) -> None:
        if self.chat_monitor_thread:
            t = self.chat_monitor_thread
            self.chat_monitor_thread = None
            self.retire_thread(t)
            if on_reset:
                on_reset(0.0)

    def start_monitors(
        self,
        *,
        mic_name: Optional[str],
        mic_gain: float,
        is_listening: bool,
        denoise_mode: str,
        gate: float,
        pre_mode: str,
        on_mic_level: Callable[[float], None],
        sys_dev: Optional[str],
        sys_gain: float,
        on_sys_level: Callable[[float], None],
        chat_separate: bool,
        chat_dev: Optional[str],
        chat_gain: float,
        on_chat_level: Callable[[float], None],
    ) -> None:
        if self.monitor_thread is not None and not self.monitor_thread.isRunning():
            self.retire_thread(self.monitor_thread)
            self.monitor_thread = None

        if self.monitor_thread is None and mic_name and mic_name != DEVICE_NONE:
            self.monitor_thread = MicMonitorThread(mic_name, mic_gain, denoise_mode, gate, pre_mode)
            self.monitor_thread.set_monitor_audio(is_listening)
            self.monitor_thread.level_ready.connect(on_mic_level)
            self.monitor_thread.start()

        if self.sys_monitor_thread is not None and not self.sys_monitor_thread.isRunning():
            self.retire_thread(self.sys_monitor_thread)
            self.sys_monitor_thread = None

        if self.sys_monitor_thread is None and sys_dev and sys_dev != DEVICE_NONE:
            self.sys_monitor_thread = SystemAudioMonitorThread(sys_gain, device_name=sys_dev)
            self.sys_monitor_thread.level_ready.connect(on_sys_level)
            self.sys_monitor_thread.start()

        self.start_chat_monitor(chat_separate, chat_dev, chat_gain, on_chat_level)

    def stop_monitors(
        self,
        *,
        on_mic_reset: Optional[Callable[[float], None]] = None,
        on_sys_reset: Optional[Callable[[float], None]] = None,
        on_chat_reset: Optional[Callable[[float], None]] = None,
    ) -> None:
        if self.monitor_thread:
            t = self.monitor_thread
            self.monitor_thread = None
            self.retire_thread(t)
            if on_mic_reset:
                on_mic_reset(0.0)

        if self.sys_monitor_thread:
            t = self.sys_monitor_thread
            self.sys_monitor_thread = None
            self.retire_thread(t)
            if on_sys_reset:
                on_sys_reset(0.0)

        self.stop_chat_monitor(on_chat_reset)

    def reconcile_after_refresh(
        self,
        *,
        is_visible: bool,
        sys_dev: Optional[str],
        sys_gain: float,
        on_sys_level: Callable[[float], None],
        chat_separate: bool,
        chat_dev: Optional[str],
        chat_gain: float,
        on_chat_level: Callable[[float], None],
        mic_dev: Optional[str],
        mic_gain: float,
        is_listening: bool,
        denoise_mode: str,
        gate: float,
        pre_mode: str,
        on_mic_level: Callable[[float], None],
    ) -> None:
        if self.sys_monitor_thread and (not sys_dev or sys_dev == DEVICE_NONE or self.sys_monitor_thread.device_name != sys_dev):
            t = self.sys_monitor_thread
            self.sys_monitor_thread = None
            self.retire_thread(t)
            on_sys_level(0.0)

        if not chat_separate or not chat_dev or chat_dev == DEVICE_NONE:
            self.stop_chat_monitor(on_chat_level)
        elif self.chat_monitor_thread and self.chat_monitor_thread.device_name != chat_dev:
            self.stop_chat_monitor(on_chat_level)

        if self.monitor_thread and (not mic_dev or mic_dev == DEVICE_NONE or self.monitor_thread.mic_name != mic_dev):
            t = self.monitor_thread
            self.monitor_thread = None
            self.retire_thread(t)
            on_mic_level(0.0)

        if is_visible:
            self.start_monitors(
                mic_name=mic_dev,
                mic_gain=mic_gain,
                is_listening=is_listening,
                denoise_mode=denoise_mode,
                gate=gate,
                pre_mode=pre_mode,
                on_mic_level=on_mic_level,
                sys_dev=sys_dev,
                sys_gain=sys_gain,
                on_sys_level=on_sys_level,
                chat_separate=chat_separate,
                chat_dev=chat_dev,
                chat_gain=chat_gain,
                on_chat_level=on_chat_level,
            )

        if self.sys_monitor_thread:
            self.sys_monitor_thread.set_gain(sys_gain)
        if self.chat_monitor_thread:
            self.chat_monitor_thread.set_gain(chat_gain)
        if self.monitor_thread:
            self.monitor_thread.set_gain(mic_gain)
            self.monitor_thread.set_gate_threshold(gate)
            self.monitor_thread.set_denoise(denoise_mode)
            self.monitor_thread.set_preprocess(pre_mode)
