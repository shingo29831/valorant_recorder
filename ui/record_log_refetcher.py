"""Module: @role: 録画データの単体・一括ログ再取得（HenrikAPI照合およびローカルShooterGame.log補完）を担うモジュール"""
import json
import os
from typing import Optional
from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QWidget
from api.henrik_api import HenrikAPI
from core.config import Config
from ui.record_log_local import (
    apply_matched_data_to_record,
    resolve_record_time_bounds,
    set_multiple_records_fetching_state,
    set_record_fetching_state,
)
from ui.record_log_matcher import (
    SYNTHETIC_MATCH_PREFIXES,
    collect_account_candidates,
    compute_match_time_diff,
    find_best_matching_api_match,
    resolve_player_identity,
)
from ui.watcher_bg_service import NON_MMR_MODES, MatchMetadataService

API_FETCH_MATCH_SIZE = 10
API_FETCH_RETRIES = 2
API_FETCH_DELAY_SEC = 2

__all__ = [
    "BatchLogRefetchThread",
    "LogRefetchThread",
    "batch_refetch_record_logs",
    "refetch_record_log",
    "set_multiple_records_fetching_state",
    "set_record_fetching_state",
]


def refetch_record_log(config: Config, json_filename: str, is_ja: bool = True) -> tuple[bool, str, str]:
    save_dir = config.SAVE_DIR
    json_path = os.path.join(save_dir, json_filename)
    if not os.path.exists(json_path):
        msg = "対象のメタデータファイルが見つかりません" if is_ja else "Metadata file not found"
        return False, json_filename, msg

    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("Invalid metadata JSON root")
    except Exception as e:
        return False, json_filename, str(e)

    raw_match_info = data.get("match_info")
    match_info = raw_match_info if isinstance(raw_match_info, dict) else data
    video_path, start_time, end_time = resolve_record_time_bounds(
        save_dir, json_filename, data, match_info
    )

    riot_id, tag_line, region = resolve_player_identity(config)
    if not riot_id or not tag_line:
        set_record_fetching_state(save_dir, json_filename, False)
        err = (
            "Riot IDとタグラインが未設定です。設定画面で入力するかVALORANTを起動してください"
            if is_ja
            else "Riot ID and Tag Line are not configured."
        )
        return False, json_filename, err

    existing_match_id = str((match_info.get("metadata") or {}).get("matchid") or "")
    api_error_str = ""
    matched_data = None
    mmr_change = int(data.get("mmr_change") or 0)
    used_riot_id, used_tag_line, used_region = riot_id, tag_line, region

    account_candidates = collect_account_candidates(config, riot_id, tag_line, region, match_info)
    for cand_id, cand_tag, cand_region in account_candidates:
        try:
            api = HenrikAPI(cand_region, cand_id, cand_tag)
            matches = api.fetch_matches(
                size=API_FETCH_MATCH_SIZE, retries=API_FETCH_RETRIES, delay=API_FETCH_DELAY_SEC
            )
            cand_match = find_best_matching_api_match(
                matches, start_time, end_time, existing_match_id, cand_id, cand_tag
            )
            if cand_match:
                matched_data = cand_match
                used_riot_id, used_tag_line, used_region = cand_id, cand_tag, cand_region
                matched_meta = matched_data.get("metadata") or {}
                match_id = str(matched_meta.get("matchid") or "")
                mode = str(matched_meta.get("mode") or "")
                if match_id and mode.lower() not in NON_MMR_MODES:
                    try:
                        mmr_change = api.fetch_mmr_change(
                            match_id, retries=API_FETCH_RETRIES, delay=API_FETCH_DELAY_SEC
                        )
                    except Exception:
                        pass
                break
        except Exception as e:
            if not api_error_str:
                api_error_str = str(e)

    updated, new_filename, is_api_matched = apply_matched_data_to_record(
        config,
        json_path,
        json_filename,
        data,
        match_info,
        matched_data,
        mmr_change,
        used_riot_id,
        used_tag_line,
        video_path,
        start_time,
        end_time,
        region=used_region,
    )

    if is_api_matched:
        msg = "✅ 試合ログを再取得しました" if is_ja else "✅ Successfully refetched match log."
        return True, new_filename, msg

    if updated:
        msg = (
            "ローカルログからマップ・ラウンド情報を復元しました（APIには該当試合が見つかりませんでした）"
            if is_ja
            else "Restored map/round info from local logs (match not found on API)."
        )
        return True, new_filename, msg

    if api_error_str:
        err = f"⚠️ API通信エラー ({api_error_str})" if is_ja else f"⚠️ API error ({api_error_str})"
    else:
        err = (
            "⚠️ APIの直近履歴に該当する試合データが見つかりませんでした"
            if is_ja
            else "⚠️ Matching game data was not found in recent API history."
        )
    return False, new_filename, err


def batch_refetch_record_logs(
    config: Config, json_filenames: list[str], is_ja: bool = True
) -> tuple[int, int, str]:
    save_dir = config.SAVE_DIR
    total = len(json_filenames)
    if total == 0:
        msg = "未取得のログはありません" if is_ja else "No records with missing logs found."
        return 0, 0, msg

    riot_id, tag_line, region = _resolve_player_identity(config)
    if not riot_id or not tag_line:
        set_multiple_records_fetching_state(save_dir, json_filenames, False)
        err = (
            "⚠️ Riot IDとタグラインが未設定です。設定画面で入力するかVALORANTを起動してください"
            if is_ja
            else "⚠️ Riot ID and Tag Line are not configured."
        )
        return 0, total, err

    records_ctx = []
    for fname in json_filenames:
        jpath = os.path.join(save_dir, fname)
        if not os.path.exists(jpath):
            continue
        try:
            with open(jpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("Invalid metadata JSON root")
            raw_minfo = data.get("match_info")
            minfo = raw_minfo if isinstance(raw_minfo, dict) else data
            vpath, stime, etime = resolve_record_time_bounds(save_dir, fname, data, minfo)
            records_ctx.append({
                "filename": fname,
                "json_path": jpath,
                "data": data,
                "match_info": minfo,
                "video_path": vpath,
                "start_time": stime,
                "end_time": etime,
                "existing_match_id": str((minfo.get("metadata") or {}).get("matchid") or ""),
            })
        except Exception:
            set_record_fetching_state(save_dir, fname, False)

    if not records_ctx:
        set_multiple_records_fetching_state(save_dir, json_filenames, False)
        msg = "対象のメタデータファイルが見つかりません" if is_ja else "Metadata files not found."
        return 0, total, msg

    api_error_str = ""
    assigned_matches: dict[int, tuple[dict, str, str, str]] = {}
    used_match_ids: set[str] = set()
    mmr_maps_by_account: dict[tuple[str, str], dict[str, int]] = {}

    account_candidates = collect_account_candidates(config, riot_id, tag_line, region)
    for cand_id, cand_tag, cand_region in account_candidates:
        if len(assigned_matches) >= len(records_ctx):
            break
        try:
            api = HenrikAPI(cand_region, cand_id, cand_tag)
            matches = api.fetch_matches(
                size=API_FETCH_MATCH_SIZE, retries=API_FETCH_RETRIES, delay=API_FETCH_DELAY_SEC
            )
        except Exception as e:
            if not api_error_str:
                api_error_str = str(e)
            continue

        if not matches:
            continue

        valid_matches = [m for m in matches if MatchMetadataService.is_player_in_match(m, cand_id, cand_tag)]
        if not valid_matches:
            continue

        newly_assigned = []
        for idx, rctx in enumerate(records_ctx):
            if idx in assigned_matches:
                continue
            ex_id = rctx["existing_match_id"]
            if ex_id and not ex_id.startswith(SYNTHETIC_MATCH_PREFIXES):
                for m in valid_matches:
                    mid = str((m.get("metadata") or {}).get("matchid") or "")
                    if mid == ex_id:
                        assigned_matches[idx] = (m, cand_id, cand_tag, cand_region)
                        used_match_ids.add(mid)
                        newly_assigned.append(m)
                        break

        candidate_pairs = []
        for idx, rctx in enumerate(records_ctx):
            if idx in assigned_matches:
                continue
            for m_idx, m in enumerate(valid_matches):
                diff = compute_match_time_diff(m, rctx["start_time"], rctx["end_time"])
                if diff is not None:
                    candidate_pairs.append((diff, idx, m_idx))

        candidate_pairs.sort(key=lambda x: x[0])
        for _diff, idx, m_idx in candidate_pairs:
            if idx in assigned_matches:
                continue
            m = valid_matches[m_idx]
            mid = str((m.get("metadata") or {}).get("matchid") or "")
            if mid and mid not in used_match_ids:
                assigned_matches[idx] = (m, cand_id, cand_tag, cand_region)
                used_match_ids.add(mid)
                newly_assigned.append(m)

        # 分割録画等で同一試合に複数動画が対応する場合のフォールバック割当
        for _diff, idx, m_idx in candidate_pairs:
            if idx not in assigned_matches:
                m = valid_matches[m_idx]
                assigned_matches[idx] = (m, cand_id, cand_tag, cand_region)
                newly_assigned.append(m)

        need_mmr = any(
            str((m.get("metadata") or {}).get("mode") or "").lower() not in NON_MMR_MODES
            for m in newly_assigned
        )
        if need_mmr:
            try:
                mmr_maps_by_account[(cand_id.lower(), cand_tag.lower())] = api.fetch_mmr_history_map(
                    retries=API_FETCH_RETRIES, delay=API_FETCH_DELAY_SEC
                )
            except Exception:
                mmr_maps_by_account[(cand_id.lower(), cand_tag.lower())] = {}

    success_count = 0
    for idx, rctx in enumerate(records_ctx):
        assigned = assigned_matches.get(idx)
        matched_data = assigned[0] if assigned else None
        used_id = assigned[1] if assigned else riot_id
        used_tag = assigned[2] if assigned else tag_line
        used_reg = assigned[3] if assigned else region

        mmr_change = int(rctx["data"].get("mmr_change") or 0)
        if matched_data is not None:
            matched_meta = matched_data.get("metadata") or {}
            mid = str(matched_meta.get("matchid") or "")
            mode = str(matched_meta.get("mode") or "")
            acc_mmr_map = mmr_maps_by_account.get((used_id.lower(), used_tag.lower()), {})
            if mode.lower() not in NON_MMR_MODES and mid in acc_mmr_map:
                mmr_change = acc_mmr_map[mid]

        updated, _new_fname, _is_api = apply_matched_data_to_record(
            config,
            rctx["json_path"],
            rctx["filename"],
            rctx["data"],
            rctx["match_info"],
            matched_data,
            mmr_change,
            used_id,
            used_tag,
            rctx["video_path"],
            rctx["start_time"],
            rctx["end_time"],
            region=used_reg,
        )
        if updated:
            success_count += 1

    if success_count > 0:
        msg = (
            f"✅ {success_count} / {total} 件の試合ログを再取得しました"
            if is_ja
            else f"✅ Refetched logs for {success_count} / {total} record(s)."
        )
    elif api_error_str:
        msg = (
            f"⚠️ 一括取得失敗: API通信エラー ({api_error_str})"
            if is_ja
            else f"⚠️ Batch refetch failed: API error ({api_error_str})"
        )
    else:
        msg = (
            f"⚠️ 該当する試合データがAPIに見つかりませんでした (0 / {total} 件)"
            if is_ja
            else f"⚠️ No matching game data found in recent API history (0 / {total})."
        )
    return success_count, total, msg


class LogRefetchThread(QThread):
    finishedRefetch = pyqtSignal(str, bool, str, str)

    def __init__(
        self, config: Config, json_filename: str, is_ja: bool = True, parent: Optional[QWidget] = None
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.json_filename = json_filename
        self.is_ja = is_ja

    def run(self) -> None:
        success, new_filename, message = refetch_record_log(
            self.config, self.json_filename, is_ja=self.is_ja
        )
        self.finishedRefetch.emit(self.json_filename, success, new_filename, message)


class BatchLogRefetchThread(QThread):
    finishedBatchRefetch = pyqtSignal(int, int, str)

    def __init__(
        self,
        config: Config,
        json_filenames: list[str],
        is_ja: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.json_filenames = list(json_filenames)
        self.is_ja = is_ja

    def run(self) -> None:
        success_count, total_count, message = batch_refetch_record_logs(
            self.config, self.json_filenames, is_ja=self.is_ja
        )
        self.finishedBatchRefetch.emit(success_count, total_count, message)
