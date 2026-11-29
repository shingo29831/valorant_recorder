"""Module: @role: LogWatcherから通知される試合開始・終了・クライアント終了等のイベント処理を担うモジュール"""

import logging
import threading
import time
from typing import TYPE_CHECKING, Optional

from ui.watcher_helpers import format_recording_error

if TYPE_CHECKING:
    from ui.watcher_thread import WatcherThread

class WatcherMatchHandler:
    """VALORANTログイベントに応じた自動録画開始・遅延停止・イベント記録を制御する"""

    def __init__(self, watcher_thread: "WatcherThread") -> None:
        self._wt = watcher_thread

    def handle_client_closed(self) -> bool:
        wt = self._wt
        # ウィンドウ終了に伴うメニュー遷移で停止待機タイマーが動いていた場合はキャンセルして録画を継続する
        with wt._state_lock:
            if wt._is_manual_recording or wt.current_video_path is None:
                return False
            if wt._stop_timer is not None and not getattr(wt.watcher, "_last_end_was_explicit", False):
                wt._cancel_stop_timer()
                wt.real_match_end_time_ms = None
                cancelled = True
            else:
                cancelled = False
        if cancelled:
            default_msg = (
                "VALORANTの終了を検知したため停止待機をキャンセルし、再接続に備えて録画を継続します。"
                if getattr(wt.config, "LANGUAGE", "ja") == "ja"
                else "VALORANT closed; cancelled stop timer and continuing recording for reconnect."
            )
            wt.log_signal.emit(getattr(wt.t, "log_client_closed_continue", default_msg))
            return True
        return False

    def handle_real_match_end(self) -> None:
        wt = self._wt
        with wt._state_lock:
            if wt._is_manual_recording:
                return
            has_video = wt.current_video_path is not None
        wt.log_signal.emit(wt.t.log_real_match_end)
        if has_video:
            wt.log_signal.emit(wt.t.log_stopping_real_match_end)
            wt._stop_and_process_recording()

    def handle_match_start(
        self,
        is_range: bool,
        match_start_timestamp: Optional[float] = None,
        is_recovery: bool = False,
    ) -> None:
        wt = self._wt
        if wt._is_range_match(is_range):
            # 前試合の終了待機タイマー中に射撃場へ入った場合は前試合の録画を即座に保存・終了する
            with wt._state_lock:
                should_finalize = (
                    wt._stop_timer is not None
                    and not wt._is_manual_recording
                    and wt.current_video_path is not None
                )
                if should_finalize:
                    wt._cancel_stop_timer()
            if should_finalize:
                wt._stop_and_process_recording()
            wt.log_signal.emit(wt.t.log_range_detected_skip)
            return

        need_stop_prev = False
        with wt._state_lock:
            if wt._is_manual_recording and wt.current_video_path is not None:
                wt._cancel_stop_timer()
                wt.real_match_end_time_ms = None
                manual_cont = True
            else:
                manual_cont = False
                if wt._stop_timer is not None:
                    wt._cancel_stop_timer()
                    if wt.current_video_path is not None:
                        need_stop_prev = True
        if manual_cont:
            wt.log_signal.emit(wt.t.log_already_recording_cont)
            return

        # 遅延停止タイマーが動いている間に次の試合が始まった場合、タイマーをキャンセルして即座に前の録画を終了する
        if need_stop_prev:
            wt.log_signal.emit(wt.t.log_new_match_during_delay)
            wt._stop_and_process_recording()

        with wt._state_lock:
            if wt.current_video_path is not None or wt._is_starting_recording:
                already_rec = True
                session_id = wt._recording_session_id
            else:
                already_rec = False
                session_id = wt._init_session_fields_locked(is_manual=False)
        if already_rec:
            wt.log_signal.emit(wt.t.log_already_recording_cont)
            return

        verified = wt._update_current_player()
        wt._capture_match_player_snapshot(verified)
        wt.log_signal.emit(wt.t.log_recovery_mode if is_recovery else wt.t.log_match_started)

        try:
            logging.info("[WatcherThread] Attempting to start FFmpeg recording...")
            started_path = wt.recorder.start_recording()
            if not wt._finalize_started_recording(started_path, session_id):
                return
            logging.info(f"[WatcherThread] Recording successfully started: {started_path}")
            wt.log_signal.emit(wt.t.log_recording_to.format(path=started_path))
            wt.recording_state_changed.emit(True)
        except Exception as e:
            logging.error(f"[WatcherThread] Failed to start recording: {e}")
            # 録画失敗時はログ監視側の状態をリセットし次マッチ検知不能を防ぐ
            with wt._state_lock:
                wt.current_video_path = None
                wt._is_starting_recording = False
            if hasattr(wt, "watcher"):
                wt.watcher.is_in_match = False
                wt.watcher.has_entered_in_progress = False
            wt.log_signal.emit(
                format_recording_error(wt.t.log_start_failed, "録画の開始に失敗しました", e)
            )

    def handle_round_phase_changed(self, phase: str, phase_timestamp: Optional[float] = None) -> None:
        wt = self._wt
        # 絶対時刻(UNIXタイムスタンプミリ秒)で記録し、後でAPIデータと高精度に同期する
        ts_ms = int((phase_timestamp if phase_timestamp else time.time()) * 1000)
        with wt._state_lock:
            if wt.current_video_path is None:
                return
            if wt._match_map_name == "Unknown":
                wt._match_map_name = wt._resolve_valid_watcher_map()
            wt.local_round_events.append({"phase": phase, "time_ms": ts_ms})
        wt.log_signal.emit(wt.t.log_round_phase_changed.format(phase=phase, ts=ts_ms))

    def handle_ability_used(self, timestamp: float) -> None:
        wt = self._wt
        ts_ms = int(timestamp * 1000)
        with wt._state_lock:
            if wt.current_video_path is None:
                return
            if wt._match_map_name == "Unknown":
                wt._match_map_name = wt._resolve_valid_watcher_map()
            wt.local_ability_events.append({"time_ms": ts_ms})

    def handle_performance_drop(self) -> None:
        wt = self._wt
        with wt._state_lock:
            has_video = wt.current_video_path is not None
        if getattr(wt.config, "AUTO_PERFORMANCE_CONTROL", False) and has_video:
            wt.log_signal.emit(wt.t.log_performance_drop)
            wt.recorder.set_low_priority()

    def handle_match_end(self, is_range: bool) -> None:
        wt = self._wt
        if wt._is_range_match(is_range):
            return

        with wt._state_lock:
            if wt._is_manual_recording or wt.current_video_path is None:
                return
            if wt._match_map_name == "Unknown":
                wt._match_map_name = wt._resolve_valid_watcher_map()
            # 実際の試合終了時間を記録
            wt.real_match_end_time_ms = int(time.time() * 1000)
            target_video_path = wt.current_video_path
            wt._cancel_stop_timer()

            def delayed_stop(video_path_to_stop: str) -> None:
                with wt._state_lock:
                    wt._stop_timer = None
                    should_stop = (
                        not wt._is_manual_recording
                        and wt.current_video_path == video_path_to_stop
                    )
                if should_stop:
                    wt.log_signal.emit(wt.t.log_stopping_after_delay)
                    wt._stop_and_process_recording()

            wt._stop_timer = threading.Timer(15.0, delayed_stop, args=[target_video_path])
            wt._stop_timer.start()

        wt.log_signal.emit(wt.t.log_match_ended_wait)
