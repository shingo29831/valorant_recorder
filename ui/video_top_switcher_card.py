"""Module: @role: 動画スイッチャー用の録画一覧取得ワーカーおよびサムネイルカードウィジェットを提供するモジュール"""

import os
from typing import Any, Dict, Optional

from PyQt6.QtCore import QObject, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QFontMetrics, QMouseEvent, QPixmap, QPixmapCache
from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget

from core.config import Config
from ui.record_data_loader import RecordDataLoader

CARD_WIDTH = 140
CARD_HEIGHT = 100
THUMB_WIDTH = 132
THUMB_HEIGHT = 74
THUMB_RETRY_INTERVAL_MS = 800
MAX_THUMB_RETRIES = 15

class SwitcherRecordsWorker(QThread):
    loaded = pyqtSignal(int, list)

    def __init__(
        self,
        config: Config,
        current_filename: Optional[str],
        generation: int,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.current_filename = current_filename
        self.generation = generation

    def run(self) -> None:
        try:
            loader = RecordDataLoader(self.config)
            records_by_date, _, _ = loader.load_records()
            flat_records = []
            for records in records_by_date.values():
                flat_records.extend(records)
            # 左から右にかけて時間順に降順（最新→過去）で並べる
            flat_records.sort(key=lambda r: float(r.get("timestamp") or 0), reverse=True)
            filtered = [r for r in flat_records if r.get("filename") != self.current_filename]
        except Exception as e:
            print(f"[VideoTopSwitcher] Background record load failed: {e}")
            filtered = []
        self.loaded.emit(self.generation, filtered)

class SwitcherItemCard(QWidget):
    clicked = pyqtSignal(str)

    def __init__(self, record: Dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.filename = str(record.get("filename") or "")
        self.thumb_path = str(record.get("thumb_path") or "")
        self.display_name = str(record.get("display_name") or "")
        self.result = str(record.get("result") or "unknown")
        self.thumb_timer: Optional[QTimer] = None

        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(0)
        self._click_timer.timeout.connect(self._emit_clicked)

        self.setFixedSize(CARD_WIDTH, CARD_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(2)

        self.thumb_label = QLabel()
        self.thumb_label.setObjectName("thumbLabel")
        self.thumb_label.setFixedSize(THUMB_WIDTH, THUMB_HEIGHT)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setScaledContents(True)

        self._thumb_retries = 0
        if not self._load_thumbnail():
            self.thumb_label.setText("No Image")
            self.thumb_label.setStyleSheet(
                "background-color: #111111; color: #888888; font-size: 10px; border-radius: 4px;"
            )
            if self.thumb_path:
                self.thumb_timer = QTimer(self)
                self.thumb_timer.timeout.connect(self._check_thumbnail)
                self.thumb_timer.start(THUMB_RETRY_INTERVAL_MS)

        self.title_label = QLabel()
        self.title_label.setStyleSheet("color: #FFFFFF; font-size: 11px; font-weight: bold; background: transparent;")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        fm = QFontMetrics(self.title_label.font())
        elided = fm.elidedText(self.display_name, Qt.TextElideMode.ElideMiddle, THUMB_WIDTH)
        self.title_label.setText(elided)
        self.title_label.setToolTip(self.display_name)

        layout.addWidget(self.thumb_label, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.title_label)

        border_color = "#4CAF50" if self.result == "win" else ("#FF4655" if self.result == "loss" else "#757575")
        self.setStyleSheet(f"""
            SwitcherItemCard {{
                background-color: rgba(20, 30, 42, 0.92);
                border: 2px solid {border_color};
                border-radius: 6px;
            }}
            SwitcherItemCard:hover {{
                background-color: rgba(40, 60, 85, 0.98);
                border: 2px solid #FFFFFF;
            }}
            QLabel#thumbLabel {{
                background-color: transparent;
                border-radius: 4px;
            }}
        """)

    def _apply_thumbnail_pixmap(self, pixmap: QPixmap) -> None:
        self.thumb_label.setText("")
        self.thumb_label.setStyleSheet("background-color: transparent; border-radius: 4px;")
        self.thumb_label.setPixmap(pixmap)

    def _load_thumbnail(self) -> bool:
        if not self.thumb_path or not os.path.exists(self.thumb_path):
            return False

        cache_key = f"switcher_thumb_{self.thumb_path}"
        cached = QPixmapCache.find(cache_key)
        if cached is not None and not cached.isNull():
            self._apply_thumbnail_pixmap(cached)
            return True

        pixmap = QPixmap(self.thumb_path)
        if not pixmap.isNull():
            scaled = pixmap.scaled(
                THUMB_WIDTH,
                THUMB_HEIGHT,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            if scaled.width() > THUMB_WIDTH or scaled.height() > THUMB_HEIGHT:
                x = max(0, (scaled.width() - THUMB_WIDTH) // 2)
                y = max(0, (scaled.height() - THUMB_HEIGHT) // 2)
                scaled = scaled.copy(x, y, THUMB_WIDTH, THUMB_HEIGHT)

            QPixmapCache.insert(cache_key, scaled)
            self._apply_thumbnail_pixmap(scaled)
            return True
        return False

    def _check_thumbnail(self) -> None:
        self._thumb_retries += 1
        if self._load_thumbnail():
            if self.thumb_timer is not None and self.thumb_timer.isActive():
                self.thumb_timer.stop()
        elif self._thumb_retries >= MAX_THUMB_RETRIES:
            if self.thumb_timer is not None and self.thumb_timer.isActive():
                self.thumb_timer.stop()

    def _emit_clicked(self) -> None:
        self.clicked.emit(self.filename)

    def mousePressEvent(self, event: Optional[QMouseEvent]) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            # イベント処理中のウィジェット自己破壊によるAccess Violationを防止（所有タイマーで破棄時自動停止）
            if not self._click_timer.isActive():
                self._click_timer.start()
            return
        super().mousePressEvent(event)
