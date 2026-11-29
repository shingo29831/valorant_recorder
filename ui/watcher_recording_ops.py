"""Module: @role: 録画セッションのセグメント復旧および停止後の非同期メタデータ保存処理を担うモジュール"""

import os
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ui.watcher_bg_service import MatchMetadataService

@dataclass
class RecordingStopPayload:
    """録画停止後の非同期メタデータ保存に必要なスナップショットデータ"""

    video_path: str
    start_time: float
    end_time: float
    events: list[dict[str, Any]]
    ability_events: list[dict[str, Any]]
    start_time_ms: Optional[int]
    real_match_end_time_ms: Optional[int]
    match_riot_id: Optional[str]
    match_tag_line: Optional[str]
    match_region: Optional[str]
    match_player_verified: bool
    match_map_name: str

def resolve_native_actual_start(
    recorder: Any,
    start_time: float,
    start_time_ms: Optional[int],
) -> tuple[float, Optional[int]]:
    """C++側が計測した映像・音声パイプラインの実開始時刻を優先して起動遅延ズレを防ぐ"""
    if hasattr(recorder, "get_actual_start_time_ms"):
        native_start_ms = recorder.get_actual_start_time_ms()
        if native_start_ms:
            return native_start_ms / 1000.0, native_start_ms
    return start_time, start_time_ms

def resume_recording_segment_safe(
    recorder: Any,
    expected_path: str,
    allow_gdigrab_fallback: bool,
    is_session_still_active: Callable[[], bool],
) -> bool:
    """ロック外でパイプライン復旧を実行し、復旧中のセッション終了と競合した場合は安全に停止する"""
    if not hasattr(recorder, "resume_recording_segment"):
        return False

    resumed = bool(
        recorder.resume_recording_segment(
            expected_filepath=expected_path,
            allow_gdigrab_fallback=allow_gdigrab_fallback,
        )
    )
    if not resumed:
        return False

    if not is_session_still_active():
        try:
            recorder.stop_recording(target_filepath=expected_path)
        except Exception:
            pass
        return False
    return True

def execute_async_stop_and_process(
    payload: RecordingStopPayload,
    recorder: Any,
    metadata_service: MatchMetadataService,
    t: Any,
    emit_log: Callable[[str], None],
    refresh_player_cb: Callable[[], bool],
    get_player_snapshot_cb: Callable[[], tuple[Optional[str], Optional[str], str]],
    on_finished_cb: Optional[Callable[[str], None]] = None,
) -> None:
    """録画停止・一時メタデータ保存・HenrikAPI照合保存を非同期で実行する"""
    recording_segments: list[dict[str, int]] = []
    video_path = payload.video_path
    try:
        try:
            stopped_segments = recorder.stop_recording(target_filepath=video_path)
            if isinstance(stopped_segments, list):
                recording_segments = stopped_segments
        except Exception as e:
            emit_log(t.log_stop_failed.format(error=e))

        match_riot_id = payload.match_riot_id
        match_tag_line = payload.match_tag_line
        match_region = payload.match_region

        # 録画開始時に未検証だった場合は終了時点の最新ログインアカウントを再取得する
        if not payload.match_player_verified or not match_riot_id or not match_tag_line:
            if refresh_player_cb():
                match_riot_id, match_tag_line, match_region = get_player_snapshot_cb()
            elif not match_riot_id or not match_tag_line:
                match_riot_id, match_tag_line, match_region = get_player_snapshot_cb()

        if not match_region:
            _, _, match_region = get_player_snapshot_cb()

        raw_map = payload.match_map_name or "Unknown"
        temp_filepath = metadata_service.save_temp_metadata(
            video_path=video_path,
            map_name="Fetching..." if raw_map == "Unknown" else raw_map,
            start_time=payload.start_time,
            end_time=payload.end_time,
            events=payload.events,
            ability_events=payload.ability_events,
            start_time_ms=payload.start_time_ms,
            real_match_end_time_ms=payload.real_match_end_time_ms,
            recording_segments=recording_segments,
        )
        metadata_service.fetch_api_and_save(
            video_path=video_path,
            start_time=payload.start_time,
            end_time=payload.end_time,
            events=payload.events,
            riot_id=match_riot_id,
            tag_line=match_tag_line,
            region=match_region,
            map_name="Custom / Unknown" if raw_map == "Unknown" else raw_map,
            ability_events=payload.ability_events,
            temp_filepath=temp_filepath,
            start_time_ms=payload.start_time_ms,
            real_match_end_time_ms=payload.real_match_end_time_ms,
            recording_segments=recording_segments,
        )
    finally:
        if video_path and on_finished_cb is not None:
            on_finished_cb(os.path.basename(video_path))
