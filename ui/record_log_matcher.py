"""Module: @role: Riotアカウント識別情報の解決とHenrikAPIマッチ履歴・録画時刻の照合を担うモジュール"""
from typing import Optional
from core.config import Config
from ui.watcher_bg_service import MatchMetadataService

GAME_LEN_MS_THRESHOLD = 10800.0
MIN_MATCH_DURATION_SEC = 300.0
MIN_RECORD_DURATION_SEC = 60.0
OVERLAP_BEFORE_SEC = 900.0
OVERLAP_AFTER_SEC = 600.0
MAX_DIRECT_START_DIFF_SEC = 2400.0
MAX_OVERLAP_START_DIFF_SEC = 5400.0
SYNTHETIC_MATCH_PREFIXES = ("custom_", "pending_", "recovered_")

def compute_match_time_diff(
    api_match: dict, start_time: float, end_time: float
) -> Optional[float]:
    meta = api_match.get("metadata") or {}
    game_start = float(meta.get("game_start") or 0)
    if game_start <= 0:
        return None
    raw_len = float(meta.get("game_length") or 0)
    game_len_sec = raw_len / 1000.0 if raw_len > GAME_LEN_MS_THRESHOLD else raw_len
    game_end = game_start + max(game_len_sec, MIN_MATCH_DURATION_SEC)

    rec_end = max(start_time + MIN_RECORD_DURATION_SEC, end_time)
    diff = abs(game_start - start_time)
    overlaps = (
        (start_time - OVERLAP_BEFORE_SEC) <= game_end
        and (rec_end + OVERLAP_AFTER_SEC) >= game_start
    )
    if diff <= MAX_DIRECT_START_DIFF_SEC or (overlaps and diff <= MAX_OVERLAP_START_DIFF_SEC):
        return diff
    return None

def find_best_matching_api_match(
    matches: list[dict],
    start_time: float,
    end_time: float,
    existing_match_id: str,
    riot_id: str = "",
    tag_line: str = "",
) -> Optional[dict]:
    if existing_match_id and not existing_match_id.startswith(SYNTHETIC_MATCH_PREFIXES):
        for m in matches:
            if str((m.get("metadata") or {}).get("matchid") or "") == existing_match_id:
                if not riot_id or not tag_line or MatchMetadataService.is_player_in_match(m, riot_id, tag_line):
                    return m

    best_match = None
    best_diff = float("inf")
    for m in matches:
        if riot_id and tag_line and not MatchMetadataService.is_player_in_match(m, riot_id, tag_line):
            continue
        diff = compute_match_time_diff(m, start_time, end_time)
        if diff is not None and diff < best_diff:
            best_diff = diff
            best_match = m
    return best_match

def resolve_player_identity(config: Config) -> tuple[str, str, str]:
    riot_id = (getattr(config, "RIOT_ID", "") or "").strip()
    tag_line = (getattr(config, "TAG_LINE", "") or "").strip()
    region = (getattr(config, "REGION", "ap") or "ap").strip() or "ap"

    try:
        from scripts.get_local_api_info import get_client_region, get_current_player

        det_name, det_tag = get_current_player()
        det_region = get_client_region()
        if det_name and det_tag:
            riot_id = det_name
            tag_line = det_tag
            region = det_region or region
            changed = False
            if hasattr(config, "register_known_account") and config.register_known_account(riot_id, tag_line):
                changed = True
            if config.RIOT_ID != riot_id or config.TAG_LINE != tag_line or config.REGION != region:
                config.RIOT_ID = riot_id
                config.TAG_LINE = tag_line
                config.REGION = region
                changed = True
            if changed:
                config.save()
        elif det_region and config.REGION != det_region:
            region = det_region
            config.REGION = region
            config.save()
    except Exception:
        pass

    return riot_id, tag_line, region

def collect_account_candidates(
    config: Config,
    primary_riot_id: str,
    primary_tag_line: str,
    primary_region: str,
    match_info: Optional[dict] = None,
) -> list[tuple[str, str, str]]:
    candidates: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(name: str, tag: str, reg: str) -> None:
        c_name = (name or "").strip()
        c_tag = (tag or "").strip()
        if not c_name or not c_tag:
            return
        key = (c_name.lower(), c_tag.lower())
        if key not in seen:
            seen.add(key)
            candidates.append((c_name, c_tag, (reg or primary_region or "ap").strip() or "ap"))

    if isinstance(match_info, dict):
        rec_p = match_info.get("recorded_player")
        if isinstance(rec_p, dict):
            _add(
                str(rec_p.get("name") or ""),
                str(rec_p.get("tag") or ""),
                str(rec_p.get("region") or primary_region),
            )
        party_members = [m for m in (match_info.get("party_members") or []) if isinstance(m, str) and "#" in m]
        if len(party_members) == 1:
            p_name, p_tag = party_members[0].rsplit("#", 1)
            _add(p_name, p_tag, primary_region)

    _add(primary_riot_id, primary_tag_line, primary_region)

    for entry in getattr(config, "KNOWN_ACCOUNTS", []) or []:
        if isinstance(entry, str) and "#" in entry:
            k_name, k_tag = entry.rsplit("#", 1)
            _add(k_name, k_tag, primary_region)

    return candidates
