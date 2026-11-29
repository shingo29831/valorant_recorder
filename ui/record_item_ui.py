"""Module: @role: 録画カードUIのSVGアイコン・スピナー・メタデータ解析・テーマ・コンテキストメニューを担うモジュール"""
from enum import Enum
from typing import Any, Optional

from PyQt6.QtCore import QByteArray, QPoint, QTimer, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPaintEvent, QPen, QPixmap, QPixmapCache
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QLabel, QMenu, QWidget

STAR_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="#FFD700" stroke="#111111" stroke-width="1.5">
  <path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/>
</svg>"""

STAR_EMPTY_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="rgba(0,0,0,0.35)" stroke="#E0E6ED" stroke-width="1.8">
  <path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/>
</svg>"""

MORE_VERT_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="#B8C4D0">
  <path d="M12 8c1.1 0 2-.9 2-2s-.9-2-2-2-2 .9-2 2 .9 2 2 2zm0 2c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2zm0 6c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2z"/>
</svg>"""

THUMB_CONTAINER_STYLE = "QLabel#thumbContainer { background-color: #0B1219; border-radius: 6px; }"
THUMB_PLACEHOLDER_STYLE = (
    "QLabel#thumbContainer { background-color: #0B1219; color: #5A6B7C; "
    "font-size: 11px; font-weight: bold; border-radius: 6px; }"
)

class CardMenuAction(Enum):
    PLAY = "play"
    TOGGLE_FAVORITE = "fav"
    RENAME = "rename"
    REVEAL = "reveal"
    REFETCH_LOG = "refetch"
    DELETE = "delete"

def render_svg_icon(svg_bytes: bytes, size: int = 20) -> QIcon:
    if size <= 0:
        return QIcon()
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    if painter.isActive():
        renderer = QSvgRenderer(QByteArray(svg_bytes))
        renderer.render(painter)
        painter.end()
    return QIcon(pixmap)

class LoadingSpinner(QWidget):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.angle = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.rotate)
        self.timer.start(50)
        self.setFixedSize(40, 40)

    def rotate(self) -> None:
        self.angle = (self.angle + 30) % 360
        self.update()

    def paintEvent(self, event: Optional[QPaintEvent]) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.width() / 2, self.height() / 2)
        painter.rotate(self.angle)

        pen = QPen(QColor("#FF4655"))
        pen.setWidth(4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(-12, -12, 24, 24, 0, 270 * 16)

def extract_structured_record_info(display_name: str, record_data: dict[str, Any]) -> dict[str, str]:
    safe_display_name = display_name or ""
    map_name = str(record_data.get("map_name") or "")
    agent_name = str(record_data.get("agent_name") or "")
    mode = str(record_data.get("mode") or "")
    time_str = str(record_data.get("time_str") or "")
    custom_name = str(record_data.get("custom_name") or "")
    kda = str(record_data.get("kda") or "")
    score = str(record_data.get("score") or "")
    duration_str = str(record_data.get("duration_str") or "")

    # record_data未指定時のフォールバック解析 ("Mode - Map - Agent - YYYY-MM-DD HH:MM")
    if not map_name and " - " in safe_display_name:
        parts = [p.strip() for p in safe_display_name.split(" - ")]
        if len(parts) >= 4:
            mode = mode or parts[0]
            map_name = parts[1]
            agent_name = parts[2]
            dt_part = parts[3]
            if " " in dt_part:
                time_str = time_str or dt_part.split(" ")[-1]

    clean_agent = agent_name if agent_name and agent_name != "Unknown Agent" else ""
    clean_map = map_name if map_name and map_name != "Unknown" else ""

    if custom_name:
        primary_title = custom_name
        secondary_sub = " • ".join(x for x in (clean_map, clean_agent) if x)
    elif clean_map or clean_agent:
        primary_title = "  •  ".join(x for x in (clean_map, clean_agent) if x)
        secondary_sub = ""
    else:
        primary_title = safe_display_name
        secondary_sub = ""

    return {
        "primary_title": primary_title,
        "secondary_sub": secondary_sub,
        "mode": mode or "Match",
        "time_str": time_str,
        "kda": kda,
        "score": score,
        "duration_str": duration_str,
    }

def get_result_badge_spec(result: str, score: str) -> tuple[str, str, str]:
    suffix = f"  {score}" if score else ""
    if result == "win":
        return f"WIN{suffix}", "rgba(22, 163, 74, 0.92)", "#FFFFFF"
    if result == "loss":
        return f"LOSS{suffix}", "rgba(225, 45, 57, 0.92)", "#FFFFFF"
    if result == "draw":
        return f"DRAW{suffix}", "rgba(120, 130, 145, 0.92)", "#FFFFFF"
    if result == "deathmatch":
        return f"DM{suffix}", "rgba(217, 119, 6, 0.92)", "#FFFFFF"
    return (score if score else "MATCH"), "rgba(45, 60, 78, 0.88)", "#D0D8E0"

def get_card_theme_stylesheet(result: str) -> str:
    if result == "win":
        border_color = "rgba(46, 204, 113, 0.55)"
        hover_border = "#2ECC71"
        bg_color = "#132226"
        hover_bg = "#192E33"
    elif result == "loss":
        border_color = "rgba(255, 70, 85, 0.55)"
        hover_border = "#FF4655"
        bg_color = "#23161C"
        hover_bg = "#2D1C24"
    else:
        border_color = "rgba(100, 120, 140, 0.45)"
        hover_border = "#90A4AE"
        bg_color = "#151F2B"
        hover_bg = "#1D2A3A"

    return f"""
        RecordItemWidget {{
            background-color: {bg_color};
            border: 1.5px solid {border_color};
            border-radius: 10px;
        }}
        RecordItemWidget:hover {{
            background-color: {hover_bg};
            border: 2px solid {hover_border};
        }}
    """

def apply_thumbnail_pixmap(thumb_label: QLabel, thumb_path: str, width: int, height: int) -> bool:
    cache_key = f"card_thumb_{width}x{height}_{thumb_path}"
    cached_pixmap = QPixmapCache.find(cache_key)
    if cached_pixmap is not None and not cached_pixmap.isNull():
        thumb_label.setPixmap(cached_pixmap)
        thumb_label.setStyleSheet(THUMB_CONTAINER_STYLE)
        return True

    pixmap = QPixmap(thumb_path)
    if not pixmap.isNull():
        scaled_pixmap = pixmap.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        if scaled_pixmap.width() > width or scaled_pixmap.height() > height:
            x = max(0, (scaled_pixmap.width() - width) // 2)
            y = max(0, (scaled_pixmap.height() - height) // 2)
            scaled_pixmap = scaled_pixmap.copy(x, y, width, height)

        QPixmapCache.insert(cache_key, scaled_pixmap)
        thumb_label.setPixmap(scaled_pixmap)
        thumb_label.setStyleSheet(THUMB_CONTAINER_STYLE)
        return True

    thumb_label.setText("NO PREVIEW")
    thumb_label.setStyleSheet(THUMB_PLACEHOLDER_STYLE)
    return False

def needs_log_refetch(result: str, game_mode: str, record_data: dict[str, Any]) -> bool:
    if "needs_log_refetch" in record_data:
        return bool(record_data["needs_log_refetch"])
    map_name = record_data.get("map_name", "")
    agent_name = record_data.get("agent_name", "")
    return bool(
        result == "unknown"
        or game_mode in ("Unknown", "Custom", "")
        or map_name in ("Unknown", "Custom / Unknown", "Fetching...", "")
        or agent_name in ("Unknown Agent", "Unknown", "")
        or not record_data.get("kda")
    )

def exec_record_context_menu(
    parent: QWidget,
    global_pos: QPoint,
    *,
    is_favorite: bool,
    is_fetching_api: bool,
    show_refetch: bool,
) -> Optional[CardMenuAction]:
    menu = QMenu(parent)
    menu.setStyleSheet("""
        QMenu {
            background-color: #16222F;
            color: #F0F4F8;
            border: 1px solid #2C3E50;
            border-radius: 6px;
            padding: 4px;
        }
        QMenu::item {
            padding: 6px 20px;
            border-radius: 4px;
        }
        QMenu::item:selected {
            background-color: #FF4655;
            color: #FFFFFF;
        }
        QMenu::separator {
            height: 1px;
            background: #2C3E50;
            margin: 4px 6px;
        }
    """)
    play_action = menu.addAction("▶  再生 (Play)")
    fav_label = "★  お気に入り解除" if is_favorite else "☆  お気に入りに追加"
    fav_action = menu.addAction(fav_label)
    rename_action = menu.addAction("✎  名前を変更 (Rename)")
    reveal_action = menu.addAction("📁  保存先フォルダで表示")
    refetch_action = None
    if show_refetch or is_fetching_api:
        if is_fetching_api:
            refetch_action = menu.addAction("🔄  ログを取得中...")
            refetch_action.setEnabled(False)
        else:
            refetch_action = menu.addAction("🔄  ログを再取得 (Refetch Log)")
    menu.addSeparator()
    delete_action = menu.addAction("🗑  削除 (Delete)")

    action = menu.exec(global_pos)
    if action is None:
        return None
    if action == play_action:
        return CardMenuAction.PLAY
    if action == fav_action:
        return CardMenuAction.TOGGLE_FAVORITE
    if action == rename_action:
        return CardMenuAction.RENAME
    if action == reveal_action:
        return CardMenuAction.REVEAL
    if refetch_action is not None and action == refetch_action:
        return CardMenuAction.REFETCH_LOG
    if action == delete_action:
        return CardMenuAction.DELETE
    return None
