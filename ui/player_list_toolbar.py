"""Module: @role: 録画一覧のサブツールバー（サマリー・フィルター・ソート・ログ一括再取得）および一括操作バーを担うUIモジュール"""
from typing import Optional
from PyQt6.QtCore import QByteArray, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

REFRESH_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white">
  <path d="M17.65 6.35C16.2 4.9 14.21 4 12 4c-4.42 0-7.99 3.58-7.99 8s3.57 8 7.99 8c3.73 0 6.84-2.55 7.73-6h-2.08c-.82 2.33-3.04 4-5.65 4-3.31 0-6-2.69-6-6s2.69-6 6-6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/>
</svg>"""

FILTER_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white">
  <path d="M10 18h4v-2h-4v2zM3 6v2h18V6H3zm3 7h12v-2H6v2z"/>
</svg>"""

SORT_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white">
  <path d="M3 18h6v-2H3v2zM3 6v2h18V6H3zm0 7h12v-2H3v2z"/>
</svg>"""

_TOOLBAR_BASE_BTN_STYLE = """
    QPushButton {
        background-color: #15202B;
        color: #D0D8E0;
        border: 1px solid #2A3A4B;
        border-radius: 6px;
        padding: 4px 12px;
        font-size: 12px;
        font-weight: 600;
    }
    QPushButton:hover {
        background-color: #203040;
        color: #FFFFFF;
        border: 1px solid #5A7088;
    }
"""

_TOOLBAR_ACTIVE_BTN_STYLE = """
    QPushButton {
        background-color: rgba(255, 70, 85, 0.22);
        color: #FFFFFF;
        border: 1px solid #FF4655;
        border-radius: 6px;
        padding: 4px 12px;
        font-size: 12px;
        font-weight: bold;
    }
    QPushButton:hover {
        background-color: rgba(255, 70, 85, 0.35);
    }
"""

def make_svg_icon(svg_bytes: bytes, size: int = 18) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer = QSvgRenderer(QByteArray(svg_bytes))
    renderer.render(painter)
    painter.end()
    return QIcon(pixmap)

def get_sort_display_text(current_sort: str, t: object) -> str:
    mapping = {
        "date_desc": getattr(t, "sort_date_desc", "日付 (新しい順)"),
        "date_asc": getattr(t, "sort_date_asc", "日付 (古い順)"),
        "mmr_desc": getattr(t, "sort_mmr_desc", "MMR変動 (高い順)"),
        "mmr_asc": getattr(t, "sort_mmr_asc", "MMR変動 (低い順)"),
    }
    return mapping.get(current_sort, mapping["date_desc"])

def format_filter_chip_text(current_filter: tuple[str, object], t: object) -> str:
    f_type, f_val = current_filter
    if f_type == "favorite":
        return f"★ {t.filter_favorite}  ✕"
    if f_type == "agent":
        return f"{t.filter_agent}: {f_val}  ✕"
    if f_type == "result":
        res_map = {"win": t.result_win, "loss": t.result_loss, "draw": t.result_draw}
        return f"{t.filter_result}: {res_map.get(str(f_val), f_val)}  ✕"
    if f_type == "map":
        return f"{t.filter_map}: {f_val}  ✕"
    return f"{f_type}: {f_val}  ✕"

def format_summary_text(records: list[dict], is_ja: bool) -> str:
    total = len(records)
    wins = sum(1 for r in records if r.get("result") == "win")
    losses = sum(1 for r in records if r.get("result") == "loss")
    decided = wins + losses
    if is_ja:
        text = f"全 {total} 件"
        if decided > 0:
            wr = int(round((wins / decided) * 100))
            text += f"   |   {wins}勝 {losses}敗  (勝率 {wr}%)"
        return text
    text = f"{total} Record(s)"
    if decided > 0:
        wr = int(round((wins / decided) * 100))
        text += f"   |   {wins}W {losses}L  ({wr}% WR)"
    return text

class PlayerListToolbar(QWidget):
    clearFilterRequested = pyqtSignal()
    batchRefetchRequested = pyqtSignal()
    filterRequested = pyqtSignal()
    sortRequested = pyqtSignal()

    def __init__(self, t: object, is_ja: bool, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._t = t
        self._is_ja = is_ja

        self.setStyleSheet("background: transparent;")
        toolbar_layout = QHBoxLayout(self)
        toolbar_layout.setContentsMargins(2, 0, 2, 4)
        toolbar_layout.setSpacing(8)

        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet(
            "color: #9FB1C4; font-size: 12px; font-weight: 600; background: transparent;"
        )
        toolbar_layout.addWidget(self.summary_label)

        self.active_filter_chip = QPushButton("")
        self.active_filter_chip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.active_filter_chip.setStyleSheet("""
            QPushButton {
                background-color: rgba(255, 70, 85, 0.2);
                color: #FF8A93;
                border: 1px solid #FF4655;
                border-radius: 11px;
                padding: 2px 10px;
                font-size: 11px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #FF4655;
                color: #FFFFFF;
            }
        """)
        self.active_filter_chip.clicked.connect(self.clearFilterRequested.emit)
        self.active_filter_chip.hide()
        toolbar_layout.addWidget(self.active_filter_chip)

        toolbar_layout.addStretch()

        self.batch_refetch_btn = QPushButton()
        self.batch_refetch_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.batch_refetch_btn.setFixedHeight(30)
        self.batch_refetch_btn.setIcon(make_svg_icon(REFRESH_SVG, 16))
        self.batch_refetch_btn.setIconSize(QSize(16, 16))
        self.batch_refetch_btn.clicked.connect(self.batchRefetchRequested.emit)
        toolbar_layout.addWidget(self.batch_refetch_btn)

        self.filter_btn = QPushButton(" フィルター" if self._is_ja else " Filter")
        self.filter_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.filter_btn.setFixedHeight(30)
        self.filter_btn.setIcon(make_svg_icon(FILTER_SVG, 16))
        self.filter_btn.setIconSize(QSize(16, 16))
        self.filter_btn.clicked.connect(self.filterRequested.emit)
        toolbar_layout.addWidget(self.filter_btn)

        self.sort_btn = QPushButton()
        self.sort_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sort_btn.setFixedHeight(30)
        self.sort_btn.setIcon(make_svg_icon(SORT_SVG, 16))
        self.sort_btn.setIconSize(QSize(16, 16))
        self.sort_btn.clicked.connect(self.sortRequested.emit)
        toolbar_layout.addWidget(self.sort_btn)

        self.update_state(None, "date_desc", [], False)

    def update_summary(self, records: list[dict]) -> None:
        self.summary_label.setText(format_summary_text(records, self._is_ja))

    def update_state(
        self,
        current_filter: Optional[tuple[str, object]],
        current_sort: str,
        all_records: list[dict],
        is_batch_running: bool,
    ) -> None:
        self.filter_btn.setStyleSheet(
            _TOOLBAR_ACTIVE_BTN_STYLE if current_filter else _TOOLBAR_BASE_BTN_STYLE
        )
        self.sort_btn.setStyleSheet(_TOOLBAR_BASE_BTN_STYLE)
        self.sort_btn.setText(f" {get_sort_display_text(current_sort, self._t)} ▾")

        missing_count = sum(
            1
            for r in all_records
            if r.get("needs_log_refetch") and not r.get("is_fetching_api")
        )
        if is_batch_running:
            fetching_lbl = getattr(
                self._t,
                "batch_refetching_btn",
                "ログ一括取得中..." if self._is_ja else "Fetching Logs...",
            )
            self.batch_refetch_btn.setText(f" {fetching_lbl}")
            self.batch_refetch_btn.setEnabled(False)
            self.batch_refetch_btn.setStyleSheet(_TOOLBAR_BASE_BTN_STYLE)
        elif missing_count > 0:
            cnt_tpl = getattr(
                self._t,
                "batch_refetch_btn_count",
                "未取得ログを一括取得 ({count})" if self._is_ja else "Retry Missing Logs ({count})",
            )
            self.batch_refetch_btn.setText(f" {cnt_tpl.format(count=missing_count)}")
            self.batch_refetch_btn.setEnabled(True)
            self.batch_refetch_btn.setStyleSheet(_TOOLBAR_ACTIVE_BTN_STYLE)
        else:
            default_lbl = getattr(
                self._t,
                "batch_refetch_btn",
                "ログ一括再取得" if self._is_ja else "Retry Missing Logs",
            )
            self.batch_refetch_btn.setText(f" {default_lbl}")
            self.batch_refetch_btn.setEnabled(True)
            self.batch_refetch_btn.setStyleSheet(_TOOLBAR_BASE_BTN_STYLE)

        if current_filter:
            self.active_filter_chip.setText(format_filter_chip_text(current_filter, self._t))
            self.active_filter_chip.show()
        else:
            self.active_filter_chip.hide()

class PlayerListBatchBar(QWidget):
    selectAllRequested = pyqtSignal()
    deselectAllRequested = pyqtSignal()
    applyRequested = pyqtSignal()
    cancelRequested = pyqtSignal()

    def __init__(self, t: object, is_ja: bool, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._is_ja = is_ja

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("""
            QWidget {
                background-color: #1A2634;
                border: 1px solid #34495E;
                border-radius: 8px;
            }
        """)
        batch_layout = QHBoxLayout(self)
        batch_layout.setContentsMargins(14, 8, 14, 8)
        batch_layout.setSpacing(10)

        self.batch_status_label = QLabel("")
        self.batch_status_label.setStyleSheet(
            "color: #F0F4F8; font-size: 13px; font-weight: bold; border: none; background: transparent;"
        )
        batch_layout.addWidget(self.batch_status_label)
        batch_layout.addStretch()

        sub_btn_style = """
            QPushButton {
                background-color: #243447;
                color: #D0D8E0;
                border: 1px solid #3A4B5C;
                border-radius: 5px;
                padding: 5px 12px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #2F4258;
                color: #FFFFFF;
            }
        """
        self.select_all_btn = QPushButton("すべて選択" if self._is_ja else "Select All")
        self.select_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.select_all_btn.setStyleSheet(sub_btn_style)
        self.select_all_btn.clicked.connect(self.selectAllRequested.emit)
        batch_layout.addWidget(self.select_all_btn)

        self.deselect_all_btn = QPushButton("選択解除" if self._is_ja else "Clear Selection")
        self.deselect_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.deselect_all_btn.setStyleSheet(sub_btn_style)
        self.deselect_all_btn.clicked.connect(self.deselectAllRequested.emit)
        batch_layout.addWidget(self.deselect_all_btn)

        self.batch_apply_btn = QPushButton()
        self.batch_apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.batch_apply_btn.clicked.connect(self.applyRequested.emit)
        batch_layout.addWidget(self.batch_apply_btn)

        self.batch_cancel_btn = QPushButton(
            getattr(t, "cancel", "キャンセル" if self._is_ja else "Cancel")
        )
        self.batch_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.batch_cancel_btn.setStyleSheet(sub_btn_style)
        self.batch_cancel_btn.clicked.connect(self.cancelRequested.emit)
        batch_layout.addWidget(self.batch_cancel_btn)

        self.hide()

    def update_state(self, delete_mode: bool, favorite_mode: bool, selected_count: int) -> None:
        active = delete_mode or favorite_mode
        self.setVisible(active)
        if not active:
            return

        if delete_mode:
            msg = (
                f"🗑  削除する録画を選択してください （選択中: {selected_count} 件）"
                if self._is_ja
                else f"🗑  Select recordings to delete ({selected_count} selected)"
            )
            btn_text = (
                f"選択した {selected_count} 件を削除" if self._is_ja else f"Delete ({selected_count})"
            )
            btn_color = "#FF4655"
            text_color = "#FFFFFF"
        else:
            msg = (
                f"★  お気に入りを切り替える録画を選択してください （選択中: {selected_count} 件）"
                if self._is_ja
                else f"★  Select recordings to toggle favorite ({selected_count} selected)"
            )
            btn_text = (
                f"選択した {selected_count} 件を切替"
                if self._is_ja
                else f"Toggle Favorite ({selected_count})"
            )
            btn_color = "#FFD700"
            text_color = "#111111"

        self.batch_status_label.setText(msg)
        self.batch_apply_btn.setText(btn_text)
        self.batch_apply_btn.setEnabled(selected_count > 0)
        self.batch_apply_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {btn_color};
                color: {text_color};
                border: none;
                border-radius: 5px;
                padding: 5px 14px;
                font-size: 12px;
                font-weight: bold;
            }}
            QPushButton:disabled {{
                background-color: #2B3948;
                color: #6C7D8E;
            }}
        """)
