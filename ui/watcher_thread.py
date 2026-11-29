"""Module: @role: VALORANTログ監視と録画・メタデータ保存サービスを統括するQThreadモジュール"""

import threading
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from core.config import Config
from core.i18n import get_trans
from recorder.ffmpeg_recorder import FFmpegRecorder
from storage.metadata_store import MetadataStore
from ui.watcher_bg_service import MatchMetadataService
from ui.watcher_helpers import (
    is_range_map_name,
    is_range_watcher_state,
    resolve_valid_watcher_map,
)
from ui.watcher_match_handler import WatcherMatchHandler
from ui.watcher_recording_ops import RecordingStopPayload
from ui.watcher_session_controller import WatcherSessionController
from ui.watcher_supervisor import WatcherSupervisor
from watcher.log_watcher import LogWatcher

class WatcherThread(QThread):
    log_signal = pyqtSignal(str)
    match_saved_signal = pyqtSignal()
    recording_state_changed = pyqtSignal(bool)

    def __init__(self, config: Config) -> None:
        super().__init__()
        self.config = config
        self.t = get_trans(self.config.LANGUAGE)
        self.store = MetadataStore(config=self.config)
        self.metadata_service = MatchMetadataService(
            config=self.config,
            store=self.store,
            t=self.t,
            emit_log=self.log_signal.emit,
            emit_match_saved=self.match_saved_signal.emit,
        )
        self.recorder = FFmpegRecorder(config=self.config)
        self.watcher = LogWatcher(
            on_match_start=self.handle_match_start,
            on_match_end=self.handle_match_end,
            on_real_match_end=self.handle_real_match_end,
            on_round_phase_changed=self.handle_round_phase_changed,
            on_ability_used=self.handle_ability_used,
            on_performance_drop=self.handle_performance_drop,
            on_client_closed=self.handle_client_closed,
        )
        self.current_video_path: Optional[str] = None
        self.local_round_events: list[dict] = []
        self.local_ability_events: list[dict] = []
        self.recording_start_time = 0.0
        self.recording_end_time = 0.0
        self.real_start_time = 0.0
        self.local_recording_start_time_ms: Optional[int] = None
        self.real_match_end_time_ms: Optional[int] = None
        self._is_running = True
        self.current_riot_id = (
            self.config.RIOT_ID.strip() if self.config.RIOT_ID and self.config.RIOT_ID.strip() else None
        )
        self.current_tag_line = (
            self.config.TAG_LINE.strip() if self.config.TAG_LINE and self.config.TAG_LINE.strip() else None
        )
        self.current_region = (self.config.REGION or "ap").strip() or "ap"
        self._match_riot_id: Optional[str] = None
        self._match_tag_line: Optional[str] = None
        self._match_region: Optional[str] = None
        self._match_player_verified = False
        self._match_map_name = "Unknown"
        self._stop_timer: Optional[threading.Timer] = None
        self._is_manual_action = False
        self._is_manual_recording = False
        # I/OやFFmpeg待機では絶対に保持しない軽量なメモリ状態専用ロック
        self._state_lock = threading.Lock()
        self._recording_session_id = 0
        self._is_starting_recording = False
        self._processing_video_paths: set[str] = set()
        self._session_controller = WatcherSessionController(self)
        self._match_handler = WatcherMatchHandler(self)
        self.supervisor = WatcherSupervisor(self)

    def _update_current_player(self) -> bool:
        return self._session_controller.update_current_player()

    def _get_player_snapshot(self) -> tuple[Optional[str], Optional[str], str]:
        return self._session_controller.get_player_snapshot()

    def _cancel_stop_timer(self) -> None:
        self._session_controller.cancel_stop_timer()

    def _is_range_map_name(self, map_name: str) -> bool:
        return is_range_map_name(map_name)

    def _resolve_valid_watcher_map(self) -> str:
        return resolve_valid_watcher_map(self.watcher)

    def _is_range_match(self, is_range: bool = False) -> bool:
        return is_range_watcher_state(self.watcher, is_range=is_range)

    def _capture_match_player_snapshot(self, verified: bool) -> None:
        self._session_controller.capture_match_player_snapshot(verified)

    def _init_session_fields_locked(self, is_manual: bool) -> int:
        return self._session_controller.init_session_fields_locked(is_manual)

    def _finalize_started_recording(self, started_path: str, session_id: int) -> bool:
        return self._session_controller.finalize_started_recording(started_path, session_id)

    def resume_active_recording_segment(self, allow_gdigrab_fallback: bool = False) -> bool:
        """試合中・手動録画中に中断されたパイプラインをUIロックを阻害せず同一セッションのまま復旧する"""
        return self._session_controller.resume_active_recording_segment(
            allow_gdigrab_fallback=allow_gdigrab_fallback
        )

    def handle_client_closed(self) -> bool:
        return self._match_handler.handle_client_closed()

    def start_manual_recording(self) -> None:
        self._session_controller.start_manual_recording()

    def stop_manual_recording(self) -> None:
        self._session_controller.stop_manual_recording()

    def handle_real_match_end(self) -> None:
        self._match_handler.handle_real_match_end()

    def handle_match_start(
        self,
        is_range: bool,
        match_start_timestamp: Optional[float] = None,
        is_recovery: bool = False,
    ) -> None:
        self._match_handler.handle_match_start(
            is_range=is_range,
            match_start_timestamp=match_start_timestamp,
            is_recovery=is_recovery,
        )

    def handle_round_phase_changed(self, phase: str, phase_timestamp: Optional[float] = None) -> None:
        self._match_handler.handle_round_phase_changed(phase, phase_timestamp=phase_timestamp)

    def handle_ability_used(self, timestamp: float) -> None:
        self._match_handler.handle_ability_used(timestamp)

    def handle_performance_drop(self) -> None:
        self._match_handler.handle_performance_drop()

    def handle_match_end(self, is_range: bool) -> None:
        self._match_handler.handle_match_end(is_range)

    def _stop_and_process_recording(self) -> None:
        self._session_controller.stop_and_process_recording()

    def _async_stop_and_process(self, payload: RecordingStopPayload) -> None:
        self._session_controller.async_stop_and_process(payload)

    def run(self) -> None:
        self.log_signal.emit(self.t.log_app_initialized)
        with self._state_lock:
            missing_player = not self.current_riot_id or not self.current_tag_line
        if missing_player:
            self._update_current_player()
        self.supervisor.start()

        try:
            self.watcher.start_watching()
        except Exception as e:
            self.log_signal.emit(self.t.log_fatal_error.format(error=e))
            try:
                self.recorder.stop_recording()
            except Exception:
                pass

    def stop(self) -> None:
        with self._state_lock:
            self._is_running = False
            self._cancel_stop_timer()
            active_path = self.current_video_path
            self.current_video_path = None
            self._is_manual_recording = False
            self._recording_session_id += 1
        self.supervisor.stop()
        if hasattr(self, "watcher") and hasattr(self.watcher, "stop"):
            self.watcher.stop()
        if active_path is not None:
            try:
                self.recorder.stop_recording(target_filepath=active_path)
            except Exception:
                pass
        if self.isRunning() and not self.wait(1500):
            self.terminate()
            self.wait(500)
