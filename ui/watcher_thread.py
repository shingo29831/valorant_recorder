"""Module: @role: VALORANTログ監視と録画・メタデータ保存サービスを統括するQThreadモジュール"""

import logging
import os
import threading
import time
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from core.config import Config
from core.i18n import get_trans
from recorder.ffmpeg_recorder import FFmpegRecorder
from storage.metadata_store import MetadataStore
from ui.watcher_bg_service import MatchMetadataService
from ui.watcher_helpers import (
    detect_and_sync_player,
    format_recording_error,
    is_range_map_name,
    is_range_watcher_state,
    resolve_valid_watcher_map,
)
from ui.watcher_recording_ops import (
    RecordingStopPayload,
    execute_async_stop_and_process,
    resolve_native_actual_start,
    resume_recording_segment_safe,
)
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
        self.supervisor = WatcherSupervisor(self)

    def _update_current_player(self) -> bool:
        with self._state_lock:
            cur_id = self.current_riot_id
            cur_tag = self.current_tag_line
            cur_region = self.current_region
        verified, riot_id, tag_line, region = detect_and_sync_player(
            config=self.config,
            t=self.t,
            emit_log=self.log_signal.emit,
            current_riot_id=cur_id,
            current_tag_line=cur_tag,
            current_region=cur_region,
        )
        with self._state_lock:
            # I/O中に別スレッドが最新アカウントへ書き換えていた場合は古い失敗値で上書きしない
            if verified or (self.current_riot_id == cur_id and self.current_tag_line == cur_tag):
                self.current_riot_id = riot_id
                self.current_tag_line = tag_line
                self.current_region = region
        return verified

    def _get_player_snapshot(self) -> tuple[Optional[str], Optional[str], str]:
        with self._state_lock:
            return self.current_riot_id, self.current_tag_line, self.current_region

    def _cancel_stop_timer(self) -> None:
        if self._stop_timer is not None:
            try:
                self._stop_timer.cancel()
            except Exception:
                pass
            self._stop_timer = None

    def _is_range_map_name(self, map_name: str) -> bool:
        return is_range_map_name(map_name)

    def _resolve_valid_watcher_map(self) -> str:
        return resolve_valid_watcher_map(self.watcher)

    def _is_range_match(self, is_range: bool = False) -> bool:
        return is_range_watcher_state(self.watcher, is_range=is_range)

    def _capture_match_player_snapshot(self, verified: bool) -> None:
        with self._state_lock:
            self._match_riot_id = self.current_riot_id
            self._match_tag_line = self.current_tag_line
            self._match_region = self.current_region
            self._match_player_verified = verified
            self._match_map_name = self._resolve_valid_watcher_map()

    def _init_session_fields_locked(self, is_manual: bool) -> int:
        self._is_starting_recording = True
        self.recording_start_time = time.time()
        self.local_recording_start_time_ms = int(self.recording_start_time * 1000)
        self.real_match_end_time_ms = None
        self.local_round_events = []
        self.local_ability_events = []
        self._is_manual_recording = is_manual
        self._recording_session_id += 1
        return self._recording_session_id

    def _finalize_started_recording(self, started_path: str, session_id: int) -> bool:
        """起動完了前にstop()等でセッションが無効化されていた場合はプロセスを残留させず停止する"""
        with self._state_lock:
            invalidated = not self._is_running or self._recording_session_id != session_id
            if invalidated:
                self._is_starting_recording = False
            else:
                self.current_video_path = started_path
                self._is_starting_recording = False
        if invalidated:
            try:
                self.recorder.stop_recording(target_filepath=started_path)
            except Exception:
                pass
            return False
        return True

    def resume_active_recording_segment(self, allow_gdigrab_fallback: bool = False) -> bool:
        """試合中・手動録画中に中断されたパイプラインをUIロックを阻害せず同一セッションのまま復旧する"""
        with self._state_lock:
            if self._is_starting_recording or self.current_video_path is None:
                return False
            if not self._is_manual_recording:
                if not getattr(self.watcher, "is_in_match", False) or self._is_range_match():
                    return False
            session_id = self._recording_session_id
            expected_path = self.current_video_path

        def _is_still_active() -> bool:
            with self._state_lock:
                return (
                    self._is_running
                    and self._recording_session_id == session_id
                    and self.current_video_path == expected_path
                )

        # ロック外でFFmpeg起動検証を実行し、手動停止などUIスレッド操作のフリーズを防止
        return resume_recording_segment_safe(
            recorder=self.recorder,
            expected_path=expected_path,
            allow_gdigrab_fallback=allow_gdigrab_fallback,
            is_session_still_active=_is_still_active,
        )

    def handle_client_closed(self) -> bool:
        # ウィンドウ終了に伴うメニュー遷移で停止待機タイマーが動いていた場合はキャンセルして録画を継続する
        with self._state_lock:
            if self._is_manual_recording or self.current_video_path is None:
                return False
            if self._stop_timer is not None and not getattr(self.watcher, "_last_end_was_explicit", False):
                self._cancel_stop_timer()
                self.real_match_end_time_ms = None
                cancelled = True
            else:
                cancelled = False
        if cancelled:
            default_msg = (
                "VALORANTの終了を検知したため停止待機をキャンセルし、再接続に備えて録画を継続します。"
                if getattr(self.config, "LANGUAGE", "ja") == "ja"
                else "VALORANT closed; cancelled stop timer and continuing recording for reconnect."
            )
            self.log_signal.emit(getattr(self.t, "log_client_closed_continue", default_msg))
            return True
        return False

    def start_manual_recording(self) -> None:
        with self._state_lock:
            if self.current_video_path is not None or self._is_starting_recording:
                already_active = True
                session_id = self._recording_session_id
            else:
                already_active = False
                self._cancel_stop_timer()
                session_id = self._init_session_fields_locked(is_manual=True)
        if already_active:
            self.log_signal.emit(self.t.log_manual_already_recording)
            return

        verified = self._update_current_player()
        self._capture_match_player_snapshot(verified)
        self.log_signal.emit(self.t.log_manual_starting)
        try:
            started_path = self.recorder.start_recording()
            if not self._finalize_started_recording(started_path, session_id):
                return
            self.log_signal.emit(self.t.log_manual_recording_to.format(path=started_path))
            self._is_manual_action = True
            self.recording_state_changed.emit(True)
            self._is_manual_action = False
        except Exception as e:
            with self._state_lock:
                self._is_manual_recording = False
                self._is_starting_recording = False
                self.current_video_path = None
            self.log_signal.emit(
                format_recording_error(self.t.log_manual_start_failed, "録画の開始に失敗しました", e)
            )

    def stop_manual_recording(self) -> None:
        with self._state_lock:
            has_video = self.current_video_path is not None
            if has_video:
                self._cancel_stop_timer()
        if not has_video:
            return
        self.log_signal.emit(self.t.log_manual_stopping)
        self._is_manual_action = True
        self._stop_and_process_recording()
        self._is_manual_action = False

    def handle_real_match_end(self) -> None:
        with self._state_lock:
            if self._is_manual_recording:
                return
            has_video = self.current_video_path is not None
        self.log_signal.emit(self.t.log_real_match_end)
        if has_video:
            self.log_signal.emit(self.t.log_stopping_real_match_end)
            self._stop_and_process_recording()

    def handle_match_start(
        self,
        is_range: bool,
        match_start_timestamp: Optional[float] = None,
        is_recovery: bool = False,
    ) -> None:
        if self._is_range_match(is_range):
            # 前試合の終了待機タイマー中に射撃場へ入った場合は前試合の録画を即座に保存・終了する
            with self._state_lock:
                should_finalize = (
                    self._stop_timer is not None
                    and not self._is_manual_recording
                    and self.current_video_path is not None
                )
                if should_finalize:
                    self._cancel_stop_timer()
            if should_finalize:
                self._stop_and_process_recording()
            self.log_signal.emit(self.t.log_range_detected_skip)
            return

        need_stop_prev = False
        with self._state_lock:
            if self._is_manual_recording and self.current_video_path is not None:
                self._cancel_stop_timer()
                self.real_match_end_time_ms = None
                manual_cont = True
            else:
                manual_cont = False
                if self._stop_timer is not None:
                    self._cancel_stop_timer()
                    if self.current_video_path is not None:
                        need_stop_prev = True
        if manual_cont:
            self.log_signal.emit(self.t.log_already_recording_cont)
            return

        # 遅延停止タイマーが動いている間に次の試合が始まった場合、タイマーをキャンセルして即座に前の録画を終了する
        if need_stop_prev:
            self.log_signal.emit(self.t.log_new_match_during_delay)
            self._stop_and_process_recording()

        with self._state_lock:
            if self.current_video_path is not None or self._is_starting_recording:
                already_rec = True
                session_id = self._recording_session_id
            else:
                already_rec = False
                session_id = self._init_session_fields_locked(is_manual=False)
        if already_rec:
            self.log_signal.emit(self.t.log_already_recording_cont)
            return

        verified = self._update_current_player()
        self._capture_match_player_snapshot(verified)
        self.log_signal.emit(self.t.log_recovery_mode if is_recovery else self.t.log_match_started)

        try:
            logging.info("[WatcherThread] Attempting to start FFmpeg recording...")
            started_path = self.recorder.start_recording()
            if not self._finalize_started_recording(started_path, session_id):
                return
            logging.info(f"[WatcherThread] Recording successfully started: {started_path}")
            self.log_signal.emit(self.t.log_recording_to.format(path=started_path))
            self.recording_state_changed.emit(True)
        except Exception as e:
            logging.error(f"[WatcherThread] Failed to start recording: {e}")
            # 録画失敗時はログ監視側の状態をリセットし次マッチ検知不能を防ぐ
            with self._state_lock:
                self.current_video_path = None
                self._is_starting_recording = False
            if hasattr(self, "watcher"):
                self.watcher.is_in_match = False
                self.watcher.has_entered_in_progress = False
            self.log_signal.emit(
                format_recording_error(self.t.log_start_failed, "録画の開始に失敗しました", e)
            )

    def handle_round_phase_changed(self, phase: str, phase_timestamp: Optional[float] = None) -> None:
        # 絶対時刻(UNIXタイムスタンプミリ秒)で記録し、後でAPIデータと高精度に同期する
        ts_ms = int((phase_timestamp if phase_timestamp else time.time()) * 1000)
        with self._state_lock:
            if self.current_video_path is None:
                return
            if self._match_map_name == "Unknown":
                self._match_map_name = self._resolve_valid_watcher_map()
            self.local_round_events.append({"phase": phase, "time_ms": ts_ms})
        self.log_signal.emit(self.t.log_round_phase_changed.format(phase=phase, ts=ts_ms))

    def handle_ability_used(self, timestamp: float) -> None:
        ts_ms = int(timestamp * 1000)
        with self._state_lock:
            if self.current_video_path is None:
                return
            if self._match_map_name == "Unknown":
                self._match_map_name = self._resolve_valid_watcher_map()
            self.local_ability_events.append({"time_ms": ts_ms})

    def handle_performance_drop(self) -> None:
        with self._state_lock:
            has_video = self.current_video_path is not None
        if getattr(self.config, "AUTO_PERFORMANCE_CONTROL", False) and has_video:
            self.log_signal.emit(self.t.log_performance_drop)
            self.recorder.set_low_priority()

    def handle_match_end(self, is_range: bool) -> None:
        if self._is_range_match(is_range):
            return

        with self._state_lock:
            if self._is_manual_recording or self.current_video_path is None:
                return
            if self._match_map_name == "Unknown":
                self._match_map_name = self._resolve_valid_watcher_map()
            # 実際の試合終了時間を記録
            self.real_match_end_time_ms = int(time.time() * 1000)
            target_video_path = self.current_video_path
            self._cancel_stop_timer()

            def delayed_stop(video_path_to_stop: str) -> None:
                with self._state_lock:
                    self._stop_timer = None
                    should_stop = (
                        not self._is_manual_recording
                        and self.current_video_path == video_path_to_stop
                    )
                if should_stop:
                    self.log_signal.emit(self.t.log_stopping_after_delay)
                    self._stop_and_process_recording()

            self._stop_timer = threading.Timer(15.0, delayed_stop, args=[target_video_path])
            self._stop_timer.start()

        self.log_signal.emit(self.t.log_match_ended_wait)

    def _stop_and_process_recording(self) -> None:
        with self._state_lock:
            self._cancel_stop_timer()
            video_path = self.current_video_path
            if video_path is None:
                return
            self.recording_end_time = time.time()
            start_time = self.recording_start_time
            end_time = self.recording_end_time
            events = list(self.local_round_events)
            ability_events = list(self.local_ability_events)
            start_time_ms = self.local_recording_start_time_ms
            real_match_end_time_ms = self.real_match_end_time_ms
            match_riot_id = self._match_riot_id or self.current_riot_id
            match_tag_line = self._match_tag_line or self.current_tag_line
            match_region = self._match_region or self.current_region
            match_player_verified = bool(self._match_player_verified)
            # 射撃場や次マップへの遷移でwatcher.current_map_nameが上書きされても前試合の退避マップ名を最優先する
            match_map_name = self._match_map_name or "Unknown"
            if match_map_name == "Unknown" or self._is_range_map_name(match_map_name):
                match_map_name = self._resolve_valid_watcher_map()

            # UIフリーズを防ぐため、軽量ロック内で状態を即座にリセットし世代IDを更新
            self._processing_video_paths.add(os.path.basename(video_path))
            self.current_video_path = None
            self._is_manual_recording = False
            self._recording_session_id += 1
            self.local_recording_start_time_ms = None
            self.real_match_end_time_ms = None
            self._match_riot_id = None
            self._match_tag_line = None
            self._match_region = None
            self._match_player_verified = False
            self._match_map_name = "Unknown"
            self.local_round_events = []
            self.local_ability_events = []

        start_time, start_time_ms = resolve_native_actual_start(
            self.recorder, start_time, start_time_ms
        )

        # 再入デッドロック防止のためシグナルはロック外で発火
        self.recording_state_changed.emit(False)

        payload = RecordingStopPayload(
            video_path=video_path,
            start_time=start_time,
            end_time=end_time,
            events=events,
            ability_events=ability_events,
            start_time_ms=start_time_ms,
            real_match_end_time_ms=real_match_end_time_ms,
            match_riot_id=match_riot_id,
            match_tag_line=match_tag_line,
            match_region=match_region,
            match_player_verified=match_player_verified,
            match_map_name=match_map_name,
        )
        threading.Thread(
            target=self._async_stop_and_process,
            args=(payload,),
            daemon=True,
        ).start()

    def _async_stop_and_process(self, payload: RecordingStopPayload) -> None:
        execute_async_stop_and_process(
            payload=payload,
            recorder=self.recorder,
            metadata_service=self.metadata_service,
            t=self.t,
            emit_log=self.log_signal.emit,
            refresh_player_cb=self._update_current_player,
            get_player_snapshot_cb=self._get_player_snapshot,
            on_finished_cb=self._processing_video_paths.discard,
        )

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
