"""Module: @role: ローカルShooterGame.logの解析、録画時刻範囲の解決、およびメタデータJSONの更新・永続化を担うモジュール"""
from datetime import datetime
import json
import os
import re
import time
from typing import Optional
from core.config import Config
from storage.metadata_store import MetadataStore
from ui.player_utils import find_video_for_json
from ui.watcher_bg_service import MatchMetadataService
from watcher.log_parser import (
    END_LOG_PATTERNS,
    IGNORED_MODULE_PATTERN,
    RELEVANT_LOG_KEYWORDS,
    TIME_PATTERN,
    estimate_log_tz_offset,
    normalize_map_name,
    parse_game_mode_from_line,
    parse_log_timestamp,
    parse_map_update_from_line,
    parse_state_transition,
)

_DATE_FILENAME_RE = re.compile(r"(\d{8}_\d{6})")
DEFAULT_MATCH_DURATION_SEC = 1800.0
GAME_LEN_MS_THRESHOLD = 10800.0
LOG_MTIME_MARGIN_SEC = 600.0
LOG_WINDOW_MARGIN_SEC = 180.0
EVENT_WINDOW_MARGIN_SEC = 3600.0
EPOCH_MS_THRESHOLD = 1_000_000_000_000

def _resolve_default_log_dir() -> str:
    local_app_data = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.path.expanduser("~"), "AppData", "Local"
    )
    return os.path.join(local_app_data, "VALORANT", "Saved", "Logs")

def set_record_fetching_state(save_dir: str, json_filename: str, is_fetching: bool) -> None:
    json_path = os.path.join(save_dir, json_filename)
    if not os.path.exists(json_path):
        return
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return
        data["is_fetching_api"] = is_fetching
        if isinstance(data.get("match_info"), dict):
            data["match_info"]["is_fetching_api"] = is_fetching
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
    except (OSError, ValueError):
        pass

def set_multiple_records_fetching_state(
    save_dir: str, json_filenames: list[str], is_fetching: bool
) -> None:
    for fname in json_filenames:
        set_record_fetching_state(save_dir, fname, is_fetching)

def resolve_record_time_bounds(
    save_dir: str, json_filename: str, data: dict, match_info: dict
) -> tuple[str, float, float]:
    video_path = find_video_for_json(save_dir, json_filename, data) or ""
    meta = match_info.get("metadata") or {}
    start_time = float(
        match_info.get("local_match_start_time")
        or data.get("local_match_start_time")
        or (
            (
                match_info.get("local_recording_start_time_ms")
                or data.get("local_recording_start_time_ms")
                or 0
            )
            / 1000.0
        )
        or 0.0
    )
    if start_time <= 0:
        for candidate in (os.path.basename(video_path), json_filename):
            m = _DATE_FILENAME_RE.search(candidate)
            if m:
                try:
                    start_time = datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").timestamp()
                    break
                except ValueError:
                    pass
    if start_time <= 0:
        start_time = float(meta.get("game_start") or time.time())

    end_time = float(
        match_info.get("local_match_end_time")
        or data.get("local_match_end_time")
        or (
            (
                match_info.get("local_real_match_end_time_ms")
                or data.get("local_real_match_end_time_ms")
                or 0
            )
            / 1000.0
        )
        or 0.0
    )
    if end_time <= start_time and video_path and os.path.exists(video_path):
        try:
            mtime = os.path.getmtime(video_path)
            if mtime > start_time:
                end_time = mtime
        except OSError:
            pass
    if end_time <= start_time:
        raw_len = float(meta.get("game_length") or 0)
        len_sec = raw_len / 1000.0 if raw_len > GAME_LEN_MS_THRESHOLD else raw_len
        end_time = start_time + (len_sec if len_sec > 0 else DEFAULT_MATCH_DURATION_SEC)

    return video_path, start_time, end_time

def extract_events_from_local_logs(
    start_time: float, end_time: float, log_dir: Optional[str] = None
) -> dict:
    result = {
        "map_name": "",
        "mode": "",
        "round_events": [],
        "ability_events": [],
        "real_match_end_time_ms": None,
    }
    target_log_dir = log_dir if log_dir is not None else _resolve_default_log_dir()
    if not target_log_dir or not os.path.isdir(target_log_dir):
        return result

    log_files = []
    try:
        for fname in os.listdir(target_log_dir):
            if fname.startswith("ShooterGame") and fname.endswith(".log"):
                fpath = os.path.join(target_log_dir, fname)
                try:
                    mtime = os.path.getmtime(fpath)
                    if mtime >= start_time - LOG_MTIME_MARGIN_SEC:
                        log_files.append((mtime, fpath))
                except OSError:
                    continue
    except OSError:
        return result

    log_files.sort(key=lambda x: x[0])
    win_start = start_time - LOG_WINDOW_MARGIN_SEC
    win_end = end_time + LOG_WINDOW_MARGIN_SEC

    for file_mtime, fpath in log_files:
        try:
            with open(fpath, "r", encoding="utf-8", errors="replace") as lf:
                lines = lf.readlines()
        except OSError:
            continue
        if not lines:
            continue

        # mtimeが極端にズレた古いコピー等では誤シフトを避けUTC解釈へフォールバック
        tz_offset: Optional[float] = None
        for rev_line in reversed(lines):
            if TIME_PATTERN.match(rev_line):
                last_raw_ts = parse_log_timestamp(rev_line)
                tz_offset = estimate_log_tz_offset(last_raw_ts, file_mtime)
                break

        cur_map = "Unknown"
        is_range = False
        for raw_line in lines:
            line = raw_line.strip()
            if not line or not TIME_PATTERN.match(line):
                continue
            ts = parse_log_timestamp(line, tz_offset=tz_offset, assume_utc=(tz_offset is None))
            if ts < win_start or ts > win_end:
                continue

            cur_map, is_range, updated_map, _ = parse_map_update_from_line(line, cur_map, is_range)
            if updated_map and not is_range and cur_map not in ("Unknown", ""):
                result["map_name"] = normalize_map_name(cur_map)

            parsed_mode = parse_game_mode_from_line(line)
            if parsed_mode and parsed_mode != "The Range":
                result["mode"] = parsed_mode

            if not any(k in line for k in RELEVANT_LOG_KEYWORDS) or IGNORED_MODULE_PATTERN.search(line):
                continue

            _, to_state = parse_state_transition(line)
            ts_ms = int(ts * 1000)
            if to_state in ("PreRound", "InProgress", "PostRound"):
                result["round_events"].append({"phase": to_state, "time_ms": ts_ms})
            if "LogAbilitySystem:" in line and "Ability activated" in line:
                result["ability_events"].append({"time_ms": ts_ms})
            if any(p in line for p in END_LOG_PATTERNS) or to_state in ("WaitingPostMatch", "PostGame"):
                result["real_match_end_time_ms"] = ts_ms

    return result

def are_events_near_window(events: list[dict], start_time: float, end_time: float) -> bool:
    if not events:
        return False
    win_lo = (start_time - EVENT_WINDOW_MARGIN_SEC) * 1000.0
    win_hi = (max(start_time + EVENT_WINDOW_MARGIN_SEC, end_time) + EVENT_WINDOW_MARGIN_SEC) * 1000.0
    for ev in events:
        t = ev.get("time_ms", 0)
        if t < EPOCH_MS_THRESHOLD or (win_lo <= t <= win_hi):
            return True
    return False

def apply_matched_data_to_record(
    config: Config,
    json_path: str,
    json_filename: str,
    data: dict,
    match_info: dict,
    matched_data: Optional[dict],
    mmr_change: int,
    riot_id: str,
    tag_line: str,
    video_path: str,
    start_time: float,
    end_time: float,
    region: str = "",
) -> tuple[bool, str, bool]:
    custom_name = data.get("custom_name")
    is_favorite = data.get("is_favorite", False)
    sync_offset_ms = match_info.get("timeline_sync_offset_ms")
    sync_source = match_info.get("timeline_sync_source")
    local_round_events = list(match_info.get("local_round_events") or [])
    local_ability_events = list(match_info.get("local_ability_events") or [])
    start_time_ms = match_info.get("local_recording_start_time_ms")
    real_match_end_time_ms = match_info.get("local_real_match_end_time_ms")
    recording_segments = match_info.get("local_recording_segments")

    # 過去バージョンのUTC時差バグ等で動画時刻から大きく逸脱した壊れたローカルイベントを排除
    if local_round_events and not are_events_near_window(local_round_events, start_time, end_time):
        local_round_events = []
    if local_ability_events and not are_events_near_window(local_ability_events, start_time, end_time):
        local_ability_events = []

    log_extracted = extract_events_from_local_logs(start_time, end_time)
    if not local_round_events and log_extracted["round_events"]:
        local_round_events = log_extracted["round_events"]
    if not local_ability_events and log_extracted["ability_events"]:
        local_ability_events = log_extracted["ability_events"]
    if real_match_end_time_ms is None and log_extracted["real_match_end_time_ms"] is not None:
        real_match_end_time_ms = log_extracted["real_match_end_time_ms"]

    if matched_data is not None:
        api_copy = dict(matched_data)
        rec_player = MatchMetadataService.build_recorded_player_info(api_copy, riot_id, tag_line, region)
        if rec_player:
            api_copy["recorded_player"] = rec_player
        party_members = MatchMetadataService.extract_party_members(api_copy, riot_id, tag_line)
        api_copy["party_members"] = party_members
        api_copy["local_video_path"] = video_path
        api_copy["local_match_start_time"] = start_time
        api_copy["local_match_end_time"] = end_time
        api_copy["local_round_events"] = local_round_events
        api_copy["local_ability_events"] = local_ability_events
        api_copy["is_fetching_api"] = False
        if start_time_ms is not None:
            api_copy["local_recording_start_time_ms"] = start_time_ms
        if real_match_end_time_ms is not None:
            api_copy["local_real_match_end_time_ms"] = real_match_end_time_ms
        if recording_segments:
            api_copy["local_recording_segments"] = recording_segments
        if sync_offset_ms is not None and sync_source == "manual":
            api_copy["timeline_sync_offset_ms"] = sync_offset_ms
            api_copy["timeline_sync_source"] = sync_source

        store = MetadataStore(config)
        new_filepath = store.save_match_metadata(api_copy, mmr_change)

        if custom_name or is_favorite:
            try:
                with open(new_filepath, "r", encoding="utf-8") as nf:
                    saved_payload = json.load(nf)
                if custom_name:
                    saved_payload["custom_name"] = custom_name
                if is_favorite:
                    saved_payload["is_favorite"] = True
                with open(new_filepath, "w", encoding="utf-8") as nf:
                    json.dump(saved_payload, nf, ensure_ascii=False, indent=4)
            except (OSError, ValueError):
                pass

        new_filename = os.path.basename(new_filepath)
        if os.path.abspath(new_filepath) != os.path.abspath(json_path):
            old_thumb = os.path.splitext(json_path)[0] + ".jpg"
            new_thumb = os.path.splitext(new_filepath)[0] + ".jpg"
            if os.path.exists(old_thumb) and not os.path.exists(new_thumb):
                try:
                    os.replace(old_thumb, new_thumb)
                except OSError:
                    pass
            try:
                if os.path.exists(json_path):
                    os.remove(json_path)
            except OSError:
                pass

        return True, new_filename, True

    updated_local = False
    meta = match_info.get("metadata")
    if not isinstance(meta, dict):
        meta = {}
        match_info["metadata"] = meta
    if log_extracted["map_name"] and meta.get("map") in ("Unknown", "Custom / Unknown", "Fetching...", None):
        meta["map"] = log_extracted["map_name"]
        updated_local = True
    if log_extracted["mode"] and meta.get("mode") in ("Unknown", "Custom", None):
        meta["mode"] = log_extracted["mode"]
        updated_local = True
    if local_round_events and not match_info.get("local_round_events"):
        match_info["local_round_events"] = local_round_events
        updated_local = True
    if local_ability_events and not match_info.get("local_ability_events"):
        match_info["local_ability_events"] = local_ability_events
        updated_local = True
    if real_match_end_time_ms is not None and match_info.get("local_real_match_end_time_ms") is None:
        match_info["local_real_match_end_time_ms"] = real_match_end_time_ms
        updated_local = True

    match_info["is_fetching_api"] = False
    data["is_fetching_api"] = False
    try:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
    except OSError:
        pass

    return updated_local, json_filename, False
