"""Module: @role: 再生画面上部にホバー連動でスライド出現し、他録画へクイック遷移する横並び動画一覧バーを提供するモジュール"""

from enum import Enum, auto
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import (
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QTimer,
    QVariantAnimation,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import QCursor, QWheelEvent
from PyQt6.QtWidgets import QLabel, QWidget

from core.config import Config
from ui.video_top_switcher_card import (
    CARD_HEIGHT as DEFAULT_CARD_HEIGHT,
    CARD_WIDTH as DEFAULT_CARD_WIDTH,
    SwitcherItemCard,
    SwitcherRecordsWorker as _SwitcherRecordsWorker,
)
from ui.video_top_switcher_ui import (
    CHEVRON_LEFT_SVG,
    CHEVRON_RIGHT_SVG,
    build_video_top_switcher_ui,
)

__all__ = [
    "CHEVRON_LEFT_SVG",
    "CHEVRON_RIGHT_SVG",
    "SwitcherState",
    "SwitcherItemCard",
    "VideoTopSwitcher",
]

class SwitcherState(Enum):
    HIDDEN = auto()
    EXPANDED = auto()


class VideoTopSwitcher(QWidget):
    recordSelected = pyqtSignal(str)

    BAR_HEIGHT = 145
    TRIGGER_ZONE_Y = 65
    CARD_WIDTH = DEFAULT_CARD_WIDTH
    CARD_HEIGHT = DEFAULT_CARD_HEIGHT
    CARD_GAP = 8
    VISIBLE_CARD_COUNT = 5
    SCROLL_AREA_WIDTH = (CARD_WIDTH * VISIBLE_CARD_COUNT) + (CARD_GAP * (VISIBLE_CARD_COUNT - 1))
    SLIDE_STEP = (CARD_WIDTH + CARD_GAP) * 4

    def __init__(self, config: Config, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.config = config
        self.state = SwitcherState.HIDDEN
        self.current_filename: Optional[str] = None
        self._all_records: List[Dict[str, Any]] = []
        self._load_generation: int = 0
        self._active_workers: List[_SwitcherRecordsWorker] = []

        self._pending_emit_filename: Optional[str] = None
        self.setFixedHeight(self.BAR_HEIGHT)
        self.setMouseTracking(True)

        ui = build_video_top_switcher_ui(
            self,
            card_height=self.CARD_HEIGHT,
            card_gap=self.CARD_GAP,
            scroll_area_width=self.SCROLL_AREA_WIDTH,
        )
        self.btn_left = ui.btn_left
        self.scroll_area = ui.scroll_area
        self.btn_right = ui.btn_right
        self.cards_container = ui.cards_container
        self.cards_layout = ui.cards_layout
        self.handle_bar = ui.handle_bar

        self.btn_left.clicked.connect(self._slide_left)
        self.btn_right.clicked.connect(self._slide_right)

        self._offset = 0
        self.anim = QPropertyAnimation(self, b"offset", self)
        self.anim.setDuration(320)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.scroll_anim = QVariantAnimation(self)
        self.scroll_anim.setDuration(260)
        self.scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.scroll_anim.valueChanged.connect(self._on_scroll_anim_step)
        self.scroll_anim.finished.connect(self._update_arrow_buttons)

        bar = self.scroll_area.horizontalScrollBar()
        bar.valueChanged.connect(self._update_arrow_buttons)
        bar.rangeChanged.connect(self._update_arrow_buttons)

        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.setInterval(300)
        self.hide_timer.timeout.connect(self._check_and_hide)

        self._emit_timer = QTimer(self)
        self._emit_timer.setSingleShot(True)
        self._emit_timer.setInterval(30)
        self._emit_timer.timeout.connect(self._emit_pending_record)

        # 動画ウィジェットのマウスイベント遮断対策として定期座標監視
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(60)
        self.poll_timer.timeout.connect(self._poll_mouse_position)
        self.poll_timer.start()

        self.show()
        self.raise_()

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y() or event.angleDelta().x()
        bar = self.scroll_area.horizontalScrollBar()
        bar.setValue(bar.value() - delta)
        event.accept()

    offsetChanged = pyqtSignal(int)

    @pyqtProperty(int)
    def offset(self) -> int:
        return self._offset

    @offset.setter
    def offset(self, val: int) -> None:
        self._offset = val
        self.move(0, val - self.BAR_HEIGHT)
        self.offsetChanged.emit(val)

    def update_geometry(self, parent_width: int) -> None:
        self.setFixedWidth(parent_width)
        target = self._get_target_offset(self.state)
        self.offset = target

    def _get_target_offset(self, state: SwitcherState) -> int:
        if state == SwitcherState.HIDDEN:
            return 0
        return self.BAR_HEIGHT

    def set_state(self, new_state: SwitcherState, immediate: bool = False) -> None:
        if self.state == new_state and not immediate:
            return
        self.state = new_state
        target = self._get_target_offset(new_state)
        self.anim.stop()
        if immediate:
            self.offset = target
        else:
            # 出現時は滑らかに減速、収納時は自然に加速して戻るイージングを設定
            curve = QEasingCurve.Type.OutCubic if new_state == SwitcherState.EXPANDED else QEasingCurve.Type.InCubic
            self.anim.setEasingCurve(curve)
            self.anim.setStartValue(self._offset)
            self.anim.setEndValue(target)
            self.anim.start()

    def _poll_mouse_position(self) -> None:
        parent = self.parentWidget()
        if not parent or not parent.isVisible():
            return

        parent_pos = parent.mapFromGlobal(QCursor.pos())
        if not parent.rect().contains(parent_pos):
            if self.state != SwitcherState.HIDDEN:
                self._start_hide_timer()
            return

        x = parent_pos.x()
        y = parent_pos.y()
        if self.state == SwitcherState.HIDDEN:
            # 左右端の操作ボタン（戻る・編集等）操作時はスイッチャーを展開しない
            if 0 <= y <= self.TRIGGER_ZONE_Y and 75 <= x <= parent.width() - 75:
                self.hide_timer.stop()
                self.set_state(SwitcherState.EXPANDED)
        elif self.state == SwitcherState.EXPANDED:
            # 展開後は画面下半分地点に達するまで戻さない
            dismiss_threshold_y = parent.height() / 2
            if y >= dismiss_threshold_y or y < 0:
                self._start_hide_timer()
            else:
                self.hide_timer.stop()

    def handle_parent_mouse_move(self, local_pos: QPoint) -> None:
        self._poll_mouse_position()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.hide_timer.stop()
        if self.state != SwitcherState.EXPANDED:
            self.set_state(SwitcherState.EXPANDED)

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        parent = self.parentWidget()
        if parent:
            parent_pos = parent.mapFromGlobal(QCursor.pos())
            dismiss_threshold_y = parent.height() / 2
            # 画面上半分にいる間はスイッチャーを戻さない
            if parent.rect().contains(parent_pos) and 0 <= parent_pos.y() < dismiss_threshold_y:
                return
        self._start_hide_timer()

    def _start_hide_timer(self) -> None:
        if not self.hide_timer.isActive():
            self.hide_timer.start()

    def _check_and_hide(self) -> None:
        parent = self.parentWidget()
        if parent:
            parent_pos = parent.mapFromGlobal(QCursor.pos())
            dismiss_threshold_y = parent.height() / 2
            if self.geometry().contains(parent_pos) or (
                parent.rect().contains(parent_pos) and 0 <= parent_pos.y() < dismiss_threshold_y
            ):
                return
        self.set_state(SwitcherState.HIDDEN)

    def _slide_left(self) -> None:
        self._slide_by(-self.SLIDE_STEP)

    def _slide_right(self) -> None:
        self._slide_by(self.SLIDE_STEP)

    def _slide_by(self, delta: int) -> None:
        bar = self.scroll_area.horizontalScrollBar()
        start_val = bar.value()
        target_val = max(bar.minimum(), min(bar.maximum(), start_val + delta))
        if target_val == start_val:
            return
        self.scroll_anim.stop()
        self.scroll_anim.setStartValue(start_val)
        self.scroll_anim.setEndValue(target_val)
        self.scroll_anim.start()

    def _on_scroll_anim_step(self, val: Any) -> None:
        self.scroll_area.horizontalScrollBar().setValue(int(val))

    def _update_arrow_buttons(self) -> None:
        bar = self.scroll_area.horizontalScrollBar()
        has_scroll = bar.maximum() > bar.minimum()
        self.btn_left.setEnabled(has_scroll and bar.value() > bar.minimum())
        self.btn_right.setEnabled(has_scroll and bar.value() < bar.maximum())

    def _clear_cards(self) -> None:
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            widget = item.widget()
            if widget:
                thumb_timer = getattr(widget, "thumb_timer", None)
                if thumb_timer is not None and thumb_timer.isActive():
                    thumb_timer.stop()
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def activate(self) -> None:
        if not self.poll_timer.isActive():
            self.poll_timer.start()

    def deactivate(self) -> None:
        self._load_generation += 1
        self._pending_emit_filename = None
        self._emit_timer.stop()
        self.poll_timer.stop()
        self.hide_timer.stop()
        self.anim.stop()
        self.scroll_anim.stop()
        self.state = SwitcherState.HIDDEN
        self._offset = 0
        self.move(0, -self.BAR_HEIGHT)

    def refresh_records(self, current_filename: Optional[str]) -> None:
        self.current_filename = current_filename
        self._load_generation += 1
        generation = self._load_generation

        # ファイル走査によるUI描画ブロックを防ぐため別スレッドで一覧を取得
        worker = _SwitcherRecordsWorker(self.config, current_filename, generation, self)
        self._active_workers.append(worker)
        worker.loaded.connect(self._on_records_loaded)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        worker.start()

    def _cleanup_worker(self, worker: _SwitcherRecordsWorker) -> None:
        if worker in self._active_workers:
            self._active_workers.remove(worker)
        worker.deleteLater()

    def _on_records_loaded(self, generation: int, records: List[Dict[str, Any]]) -> None:
        if generation != self._load_generation:
            return
        parent = self.parentWidget()
        if parent is not None and not parent.isVisible():
            return

        self._all_records = records
        self.cards_container.setUpdatesEnabled(False)
        try:
            self._clear_cards()

            if not self._all_records:
                empty = QLabel("他の録画がありません")
                empty.setStyleSheet("color: #888888; font-size: 12px; background: transparent;")
                self.cards_layout.addWidget(empty)
                self.handle_bar.setText("▼ ほかの録画はありません ▼")
            else:
                for rec in self._all_records:
                    card = SwitcherItemCard(rec, self.cards_container)
                    card.clicked.connect(self._on_card_clicked)
                    self.cards_layout.addWidget(card)
                self.handle_bar.setText(f"▼ ほかの録画 ({len(self._all_records)}件) ▼")

            self.cards_layout.addStretch()
            self.scroll_area.horizontalScrollBar().setValue(0)
        finally:
            self.cards_container.setUpdatesEnabled(True)
        QTimer.singleShot(0, self._update_arrow_buttons)

    def _emit_pending_record(self) -> None:
        filename = self._pending_emit_filename
        self._pending_emit_filename = None
        if filename is not None:
            self.recordSelected.emit(filename)

    def _on_card_clicked(self, filename: str) -> None:
        self.set_state(SwitcherState.HIDDEN, immediate=True)
        # 画面遷移・非表示時にdeactivate()でキャンセルできるよう所有タイマーで遅延発火
        self._pending_emit_filename = filename
        self._emit_timer.start()
