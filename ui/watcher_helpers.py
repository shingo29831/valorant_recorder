"""Module: @role: Watcherスレッド向けのプレイヤーアカウント同期、射撃場・有効マップ判定、およびエラー整形を担うモジュール"""

from typing import Any, Callable, Optional

from core.config import Config

RANGE_MAP_KEYWORDS: tuple[str, ...] = (
    "the range",
    "range",
    "rangev2",
    "poveglia",
    "basictraining",
    "shooting",
    "tutorial",
    "pingo",
)

def is_range_map_name(map_name: str) -> bool:
    """マップ名が射撃場・チュートリアル系かを判定する"""
    if not map_name:
        return False
    lower_name = map_name.lower()
    return any(k in lower_name for k in RANGE_MAP_KEYWORDS)

def is_range_watcher_state(watcher: Any, is_range: bool = False) -> bool:
    """LogWatcherの状態とマップ名から現在の試合が射撃場かを判定する"""
    if is_range or getattr(watcher, "is_range", False):
        return True
    if hasattr(watcher, "is_range_detected") and watcher.is_range_detected():
        return True
    return is_range_map_name(getattr(watcher, "current_map_name", ""))

def resolve_valid_watcher_map(watcher: Any) -> str:
    """LogWatcherから射撃場・Unknownを除外した有効な実戦マップ名を解決する"""
    cur_map = getattr(watcher, "current_map_name", "Unknown") or "Unknown"
    if cur_map != "Unknown" and not is_range_map_name(cur_map):
        return cur_map
    last_map = getattr(watcher, "last_valid_map_name", "Unknown") or "Unknown"
    if last_map != "Unknown" and not is_range_map_name(last_map):
        return last_map
    return "Unknown"

def detect_and_sync_player(
    config: Config,
    t: Any,
    emit_log: Callable[[str], None],
    current_riot_id: Optional[str],
    current_tag_line: Optional[str],
    current_region: str,
) -> tuple[bool, Optional[str], Optional[str], str]:
    """ローカルAPIからプレイヤー情報を取得しConfigへ同期して更新後タプルを返す"""
    from scripts.get_local_api_info import get_client_region, get_current_player

    name, tag = get_current_player()
    region = get_client_region()
    if name and tag:
        resolved_region = region if region else (config.REGION or "ap")
        changed = False
        if hasattr(config, "register_known_account") and config.register_known_account(name, tag):
            changed = True

        # UI側が自分を特定できるようにConfigを更新して保存する
        if config.RIOT_ID != name or config.TAG_LINE != tag or config.REGION != resolved_region:
            config.RIOT_ID = name
            config.TAG_LINE = tag
            config.REGION = resolved_region
            changed = True
        if changed:
            config.save()

        emit_log(t.log_player_detected.format(name=name, tag=tag, region=resolved_region))
        return True, name, tag, resolved_region

    updated_region = current_region
    if region and config.REGION != region:
        updated_region = region
        config.REGION = region
        config.save()

    updated_riot_id = current_riot_id
    updated_tag_line = current_tag_line
    if config.RIOT_ID and config.TAG_LINE:
        updated_riot_id = config.RIOT_ID.strip()
        updated_tag_line = config.TAG_LINE.strip()
        updated_region = config.REGION or "ap"

    emit_log(t.log_player_detect_failed)
    return False, updated_riot_id, updated_tag_line, updated_region

def format_recording_error(template: Any, fallback_prefix: str, error: Exception) -> str:
    """録画開始失敗時の翻訳テンプレートへエラー詳細を安全に埋め込む"""
    err_str = str(error)
    try:
        msg = template.format(error=err_str)
        if err_str not in msg:
            msg = f"{msg}: {err_str}"
        return msg
    except Exception:
        return f"{fallback_prefix}: {err_str}"
