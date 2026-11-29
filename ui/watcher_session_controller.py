"""Module: @role: 録画セッションの開始・停止・手動操作・復旧およびアカウント同期制御を担うモジュール"""

import os
import threading
import time
from typing import TYPE_CHECKING, Optional

from ui.watcher_helpers import detect_and_sync_player, format_recording_error
from ui.watcher_recording_ops import (
    RecordingStopPayload,
    execute_async_stop_and_process,
    resolve_native_actual_start,
    resume_recording_segment_safe,
)

if TYPE_CHECKING:
    from ui.watcher_thread import WatcherThread

class WatcherSessionController:
    """録画セッションのライフサイクル、タイマー管理、およびプレイヤー同期を制御する"""

    def __init__(self, watcher_thread: "WatcherThread") -> None:
        self._wt = watcher_thread

    def update_current_player(self) -> bool:
        wt = self._wt
        with wt._state_lock:
            cur_id = wt.current_riot_id
            cur_tag = wt.current_tag_line
            cur_region = wt.current_region
        verified, riot_id, tag_line, region = detect_and_sync_player(
            config=wt.config,
            t=wt.t,
            emit_log=wt.log_signal.emit,
            current_riot_id=cur_id,
            current_tag_line=cur_tag,
            current_region=cur_region,
        )
        with wt._state_lock:
            # I/O中に別スレッドが最新アカウントへ書き換えていた場合は古い失敗値で上書きしない
            if verified or (wt.current_riot_id == cur_id and wt.current_tag_line == cur_tag):
                wt.current_riot_id = riot_id
                wt.current_tag_line = tag_line
                wt.current_region = region
        return verified

    def get_player_snapshot(self) -> tuple[Optional[str], Optional[str], str]:
        wt = self._wt
        with wt._state_lock:
            return wt.current_riot_id, wt.current_tag_line, wt.current_region

    def cancel_stop_timer(self) -> None:
        wt = self._wt
        if wt._stop_timer is not None:
            try:
                wt._stop_timer.cancel()
            except Exception:
                pass
            wt._stop_timer = None

    def capture_match_player_snapshot(self, verified: bool) -> None:
        wt = self._wt
        with wt._state_lock:
            wt._match_riot_id = wt.current_riot_id
            wt._match_tag_line = wt.current_tag_line
            wt._match_region = wt.current_region
            wt._match_player_verified = verified
            wt._match_map_name = wt._resolve_valid_watcher_map()

    def init_session_fields_locked(self, is_manual: bool) -> int:
        wt = self._wt
        wt._is_starting_recording = True
        wt.recording_start_time = time.time()
        wt.local_recording_start_time_ms = int(wt.recording_start_time * 1000)
        wt.real_match_end_time_ms = None
        wt.local_round_events = []
        wt.local_ability_events = []
        wt._is_manual_recording = is_manual
        wt._recording_session_id += 1
        return wt._recording_session_id

    def finalize_started_recording(self, started_path: str, session_id: int) -> bool:
        """起動完了前にstop()等でセッションが無効化されていた場合はプロセスを残留させず停止する"""
        wt = self._wt
        with wt._state_lock:
            invalidated = not wt._is_running or wt._recording_session_id != session_id
            if invalidated:
                wt._is_starting_recording = False
            else:
                wt.current_video_path = started_path
                wt._is_starting_recording = False
        if invalidated:
            try:
                wt.recorder.stop_recording(target_filepath=started_path)
            except Exception:
                pass
            return False
        return True

    def resume_active_recording_segment(self, allow_gdigrab_fallback: bool = False) -> bool:
        """試合中・手動録画中に中断されたパイプラインをUIロックを阻害せず同一セッションのまま復旧する"""
        wt = self._wt
        with wt._state_lock:
            if wt._is_starting_recording or wt.current_video_path is None:
                return False
            if not wt._is_manual_recording:
                if not getattr(wt.watcher, "is_in_match", False) or wt._is_range_match():
                    return False
            session_id = wt._recording_session_id
            expected_path = wt.current_video_path

        def _is_still_active() -> bool:
            with wt._state_lock:
                return (
                    wt._is_running
                    and wt._recording_session_id == session_id
                    and wt.current_video_path == expected_path
                )

        # ロック外でFFmpeg起動検証を実行し、手動停止などUIスレッド操作のフリーズを防止
        return resume_recording_segment_safe(
            recorder=wt.recorder,
            expected_path=expected_path,
            allow_gdigrab_fallback=allow_gdigrab_fallback,
            is_session_still_active=_is_still_active,
        )

    def start_manual_recording(self) -> None:
        wt = self._wt
        with wt._state_lock:
            if wt.current_video_path is not None or wt._is_starting_recording:
                already_active = True
                session_id = wt._recording_session_id
            else:
                already_active = False
                wt._cancel_stop_timer()
                session_id = wt._init_session_fields_locked(is_manual=True)
        if already_active:
            wt.log_signal.emit(wt.t.log_manual_already_recording)
            return

        verified = wt._update_current_player()
        wt._capture_match_player_snapshot(verified)
        wt.log_signal.emit(wt.t.log_manual_starting)
        try:
            started_path = wt.recorder.start_recording()
            if not wt._finalize_started_recording(started_path, session_id):
                return
            wt.log_signal.emit(wt.t.log_manual_recording_to.format(path=started_path))
            wt._is_manual_action = True
            wt.recording_state_changed.emit(True)
            wt._is_manual_action = False
        except Exception as e:
            with wt._state_lock:
                wt._is_manual_recording = False
                wt._is_starting_recording = False
                wt.current_video_path = None
            wt.log_signal.emit(
                format_recording_error(wt.t.log_manual_start_failed, "録画の開始に失敗しました", e)
            )

    def stop_manual_recording(self) -> None:
        wt = self._wt
        with wt._state_lock:
            has_video = wt.current_video_path is not None
            if has_video:
                wt._cancel_stop_timer()
        if not has_video:
            return
        wt.log_signal.emit(wt.t.log_manual_stopping)
        wt._is_manual_action = True
        wt._stop_and_process_recording()
        wt._is_manual_action = False

    def stop_and_process_recording(self) -> None:
        wt = self._wt
        with wt._state_lock:
            wt._cancel_stop_timer()
            video_path = wt.current_video_path
            if video_path is None:
                return
            wt.recording_end_time = time.time()
            start_time = wt.recording_start_time
            end_time = wt.recording_end_time
            events = list(wt.local_round_events)
            ability_events = list(wt.local_ability_events)
            start_time_ms = wt.local_recording_start_time_ms
            real_match_end_time_ms = wt.real_match_end_time_ms
            match_riot_id = wt._match_riot_id or wt.current_riot_id
            match_tag_line = wt._match_tag_line or wt.current_tag_line
            match_region = wt._match_region or wt.current_region
            match_player_verified = bool(wt._match_player_verified)
            # 射撃場や次マップへの遷移でwatcher.current_map_nameが上書きされても前試合の退避マップ名を最優先する
            match_map_name = wt._match_map_name or "Unknown"
            if match_map_name == "Unknown" or wt._is_range_map_name(match_map_name):
                match_map_name = wt._resolve_valid_watcher_map()

            # UIフリーズを防ぐため、軽量ロック内で状態を即座にリセットし世代IDを更新
            wt._processing_video_paths.add(os.path.basename(video_path))
            wt.current_video_path = None
            wt._is_manual_recording = False
            wt._recording_session_id += 1
            wt.local_recording_start_time_ms = None
            wt.real_match_end_time_ms = None
            wt._match_riot_id = None
            wt._match_tag_line = None
            wt._match_region = None
            wt._match_player_verified = False
            wt._match_map_name = "Unknown"
            wt.local_round_events = []
            wt.local_ability_events = []

        start_time, start_time_ms = resolve_native_actual_start(
            wt.recorder, start_time, start_time_ms
        )

        # 再入デッドロック防止のためシグナルはロック外で発火
        wt.recording_state_changed.emit(False)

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
            target=wt._async_stop_and_process,
            args=(payload,),
            daemon=True,
        ).start()

    def async_stop_and_process(self, payload: RecordingStopPayload) -> None:
        wt = self._wt
        execute_async_stop_and_process(
            payload=payload,
            recorder=wt.recorder,
            metadata_service=wt.metadata_service,
            t=wt.t,
            emit_log=wt.log_signal.emit,
            refresh_player_cb=wt._update_current_player,
            get_player_snapshot_cb=wt._get_player_snapshot,
            on_finished_cb=wt._processing_video_paths.discard,
        )
