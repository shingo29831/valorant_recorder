"""Module: @role: 録画一覧画面の全体レイアウト、検索・フィルタ・ソート制御、戦績サマリー、および一括操作バーを統括するページ"""
from typing import Optional
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QScrollArea, QMessageBox
from PyQt6.QtCore import Qt, pyqtSignal, QTimer
from PyQt6.QtGui import QResizeEvent, QShowEvent
from core.config import Config
from core.i18n import get_trans
from ui.record_data_loader import RecordDataLoader
from ui.in_app_notification import InAppNotification
from ui.player_list_header import PlayerListHeader
from ui.player_list_renderer import PlayerListRenderer
from ui.player_list_toolbar import (
    FILTER_SVG,
    REFRESH_SVG,
    SORT_SVG,
    PlayerListBatchBar,
    PlayerListToolbar,
)
from ui.player_list_refetch_controller import PlayerLogRefetchController
from ui.player_list_actions import (
    delete_single_record_files,
    prompt_and_rename_record,
    reveal_record_in_explorer,
    show_record_filter_menu,
    show_record_sort_menu,
    toggle_favorite_status,
)


class PlayerListPage(QWidget):
    settingsRequested = pyqtSignal()
    recordSelected = pyqtSignal(str)
    listRefreshed = pyqtSignal()

    def __init__(self, config: Config, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.config = config
        self.t = get_trans(getattr(self.config, "LANGUAGE", "en"))
        self._is_ja = getattr(self.t, "mode_all", "All") == "全て"

        self.delete_mode = False
        self.favorite_mode = False
        self.current_filter: Optional[tuple[str, object]] = None
        self.current_sort = "date_desc"
        self.current_mode = "All"
        self.search_query = ""
        self.available_agents: set[str] = set()
        self.available_maps: set[str] = set()
        self.all_loaded_records: list[dict] = []
        self._needs_refresh = False
        self._refresh_scheduled = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(8)

        # 1. 上段ナビゲーションヘッダー
        self.header = PlayerListHeader(self.t, self)
        self.header.tabChanged.connect(self._on_tab_clicked)
        self.header.deleteModeToggled.connect(self.toggle_delete_mode)
        self.header.favoriteModeToggled.connect(self.toggle_favorite_mode)
        self.header.settingsRequested.connect(self.settingsRequested)
        self.header.searchChanged.connect(self._on_search_changed)
        layout.addWidget(self.header)

        # 2. 中段サブツールバー (件数・勝率サマリー、アクティブフィルターチップ、フィルター・ソートボタン)
        self.toolbar = PlayerListToolbar(self.t, self._is_ja, self)
        self.toolbar.clearFilterRequested.connect(lambda: self.apply_filter(None))
        self.toolbar.batchRefetchRequested.connect(self.batch_refetch_logs)
        self.toolbar.filterRequested.connect(self.show_filter_menu)
        self.toolbar.sortRequested.connect(self.show_sort_menu)
        layout.addWidget(self.toolbar)

        self.toolbar_widget = self.toolbar
        self.summary_label = self.toolbar.summary_label
        self.active_filter_chip = self.toolbar.active_filter_chip
        self.batch_refetch_btn = self.toolbar.batch_refetch_btn
        self.filter_btn = self.toolbar.filter_btn
        self.sort_btn = self.toolbar.sort_btn

        # 3. 一括操作アクションバー (削除モード / お気に入りモード時に出現)
        self.batch_bar = PlayerListBatchBar(self.t, self._is_ja, self)
        self.batch_bar.selectAllRequested.connect(lambda: self.renderer.set_all_checked(True))
        self.batch_bar.deselectAllRequested.connect(lambda: self.renderer.set_all_checked(False))
        self.batch_bar.applyRequested.connect(self._execute_batch_action)
        self.batch_bar.cancelRequested.connect(self._cancel_selection_mode)
        layout.addWidget(self.batch_bar)

        self.batch_status_label = self.batch_bar.batch_status_label
        self.select_all_btn = self.batch_bar.select_all_btn
        self.deselect_all_btn = self.batch_bar.deselect_all_btn
        self.batch_apply_btn = self.batch_bar.batch_apply_btn
        self.batch_cancel_btn = self.batch_bar.batch_cancel_btn

        # 4. スクロールエリア
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setStyleSheet("""
            QScrollArea { 
                border: none; 
                background-color: transparent; 
            }
            QScrollBar:vertical {
                background: #121A24;
                width: 10px;
                margin: 0px;
                border-radius: 5px;
            }
            QScrollBar::handle:vertical {
                background: #3A4B5C;
                min-height: 24px;
                border-radius: 5px;
            }
            QScrollBar::handle:vertical:hover {
                background: #5A7088;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
                background: none;
            }
        """)

        self.scroll_content = QWidget()
        self.scroll_content.setStyleSheet("background-color: transparent;")
        self.scroll_layout = QVBoxLayout(self.scroll_content)
        self.scroll_layout.setContentsMargins(0, 0, 4, 12)
        self.scroll_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.scroll_area.setWidget(self.scroll_content)
        layout.addWidget(self.scroll_area)

        self.renderer = PlayerListRenderer(
            config=self.config,
            scroll_area=self.scroll_area,
            scroll_layout=self.scroll_layout,
            t=self.t,
            on_record_selected=self.recordSelected.emit,
            on_rename_requested=self.rename_record,
            on_delete_requested=self.delete_record,
            on_favorite_toggled=self._on_single_favorite_toggled,
            on_reveal_requested=self._on_reveal_requested,
            on_refetch_log_requested=self.refetch_record_log,
            on_selection_changed=self._update_batch_bar_state,
            on_reset_filters=self._reset_all_filters,
        )

        self.notification = InAppNotification(self)
        self.refetch_controller = PlayerLogRefetchController(
            self.config, self.t, self._is_ja, parent=self
        )
        self.refetch_controller.refreshRequested.connect(self.refresh_list)
        self.refetch_controller.listRefreshed.connect(self.listRefreshed.emit)
        self.refetch_controller.notificationRequested.connect(
            lambda msg, duration: self.notification.show_message(msg, duration=duration)
        )
        self.refresh_list()

    def _on_tab_clicked(self, mode: str) -> None:
        self.current_mode = mode
        self._apply_filters_and_render()
        self.listRefreshed.emit()

    def _on_search_changed(self, text: str) -> None:
        self.search_query = (text or "").strip().lower()
        self._apply_filters_and_render()

    def _reset_all_filters(self) -> None:
        self.current_filter = None
        self.search_query = ""
        self.current_mode = "All"
        self.header.search_input.blockSignals(True)
        self.header.search_input.clear()
        self.header.search_input.blockSignals(False)
        self.header._on_tab_clicked("All")
        self.refresh_list()

    def _apply_filters_and_render(self) -> None:
        self.toolbar.update_state(
            self.current_filter,
            self.current_sort,
            getattr(self, "all_loaded_records", []),
            self.refetch_controller.is_batch_running(),
        )
        filtered_records = []
        if hasattr(self, "all_loaded_records"):
            for rec in self.all_loaded_records:
                mode = rec.get("mode", "Unknown")
                if self.current_mode != "All" and mode.lower() != self.current_mode.lower():
                    continue
                if self.search_query:
                    searchable = " ".join([
                        str(rec.get("display_name", "")),
                        str(rec.get("custom_name", "")),
                        str(rec.get("map_name", "")),
                        str(rec.get("agent_name", "")),
                        str(rec.get("mode", "")),
                        " ".join(rec.get("party_members") or []),
                    ]).lower()
                    if self.search_query not in searchable:
                        continue
                filtered_records.append(rec)

        if self.current_sort == "date_desc":
            filtered_records.sort(key=lambda x: x.get("timestamp", 0), reverse=True)
        elif self.current_sort == "date_asc":
            filtered_records.sort(key=lambda x: x.get("timestamp", 0), reverse=False)
        elif self.current_sort == "mmr_desc":
            filtered_records.sort(key=lambda x: x.get("mmr_change", 0), reverse=True)
        elif self.current_sort == "mmr_asc":
            filtered_records.sort(key=lambda x: x.get("mmr_change", 0), reverse=False)

        self.toolbar.update_summary(filtered_records)
        has_active_filter = bool(
            self.current_filter or self.search_query or self.current_mode != "All"
        )
        self.renderer.set_records(
            filtered_records,
            self.current_sort,
            self.delete_mode,
            self.favorite_mode,
            has_active_filter=has_active_filter,
        )
        self._update_batch_bar_state()

    def _update_batch_bar_state(self) -> None:
        selected_count = len(self.renderer.get_selected_files())
        self.batch_bar.update_state(self.delete_mode, self.favorite_mode, selected_count)

    def _execute_batch_action(self) -> None:
        if self.delete_mode:
            self.toggle_delete_mode(False)
        elif self.favorite_mode:
            self.toggle_favorite_mode(False)

    def _cancel_selection_mode(self) -> None:
        self.delete_mode = False
        self.favorite_mode = False
        self.header.set_delete_mode(False)
        self.header.set_favorite_mode(False)
        self.renderer.update_selection_mode(False, False)
        self._update_batch_bar_state()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "notification") and self.notification.isVisible():
            self.notification.move((self.width() - self.notification.width()) // 2, 20)
        if hasattr(self, "renderer"):
            QTimer.singleShot(0, self.renderer.check_need_more_items)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if getattr(self, "_needs_refresh", False) or getattr(self.renderer, "displayed_count", 0) == 0:
            if not self._refresh_scheduled:
                self._refresh_scheduled = True
                QTimer.singleShot(0, self._run_scheduled_refresh)

    def _run_scheduled_refresh(self) -> None:
        self._refresh_scheduled = False
        if self.isVisible() and (
            getattr(self, "_needs_refresh", False) or getattr(self.renderer, "displayed_count", 0) == 0
        ):
            self.refresh_list()

    def toggle_delete_mode(self, checked: bool) -> None:
        if checked:
            self.delete_mode = True
            self.favorite_mode = False
            self.header.set_delete_mode(True)
            self.header.set_favorite_mode(False)
            self.renderer.update_selection_mode(self.delete_mode, self.favorite_mode)
        else:
            selected_files = self.renderer.get_selected_files()
            if selected_files:
                title = "録画の削除" if self._is_ja else "Delete Records"
                msg = (
                    f"選択した {len(selected_files)} 件の録画データを削除してもよろしいですか？\nこの操作は取り消せません。"
                    if self._is_ja
                    else f"Are you sure you want to delete {len(selected_files)} selected record(s)?"
                )
                reply = QMessageBox.question(
                    self,
                    title,
                    msg,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    for json_filename in selected_files:
                        self._delete_single_record_files(json_filename)
                    self.delete_mode = False
                    self.header.set_delete_mode(False)
                    self.renderer.update_selection_mode(self.delete_mode, self.favorite_mode)
                    self.refresh_list()
                else:
                    self.header.set_delete_mode(True)
            else:
                self.delete_mode = False
                self.header.set_delete_mode(False)
                self.renderer.update_selection_mode(self.delete_mode, self.favorite_mode)
        self._update_batch_bar_state()

    def toggle_favorite_mode(self, checked: bool) -> None:
        if checked:
            self.favorite_mode = True
            self.delete_mode = False
            self.header.set_favorite_mode(True)
            self.header.set_delete_mode(False)
            self.renderer.update_selection_mode(self.delete_mode, self.favorite_mode)
        else:
            selected_files = self.renderer.get_selected_files()
            if selected_files:
                for json_filename in selected_files:
                    self._toggle_favorite_status(json_filename)
            self.favorite_mode = False
            self.header.set_favorite_mode(False)
            self.renderer.update_selection_mode(self.delete_mode, self.favorite_mode)
            if selected_files:
                self.refresh_list()
        self._update_batch_bar_state()

    def _toggle_favorite_status(self, json_filename: str) -> bool:
        return toggle_favorite_status(self.config.SAVE_DIR, json_filename)

    def _on_single_favorite_toggled(self, json_filename: str) -> None:
        new_state = self._toggle_favorite_status(json_filename)
        for rec in self.all_loaded_records:
            if rec.get("filename") == json_filename:
                rec["is_favorite"] = new_state
                break
        if self.current_filter and self.current_filter[0] == "favorite":
            self.refresh_list()

    def _on_reveal_requested(self, json_filename: str) -> None:
        reveal_record_in_explorer(self.config.SAVE_DIR, json_filename)

    def refetch_record_log(self, json_filename: str) -> None:
        self.refetch_controller.refetch_single(json_filename)

    def batch_refetch_logs(self) -> None:
        self.refetch_controller.refetch_batch(
            getattr(self.renderer, "filtered_records", []),
            getattr(self, "all_loaded_records", []),
        )

    def show_filter_menu(self) -> None:
        show_record_filter_menu(
            self,
            self.toolbar.filter_btn,
            self.t,
            self.available_agents,
            self.available_maps,
            self.apply_filter,
        )

    def apply_filter(self, filter_tuple: Optional[tuple[str, object]]) -> None:
        self.current_filter = filter_tuple
        self.refresh_list()

    def show_sort_menu(self) -> None:
        show_record_sort_menu(
            self, self.toolbar.sort_btn, self.t, self.current_sort, self.apply_sort
        )

    def apply_sort(self, sort_key: str) -> None:
        self.current_sort = sort_key
        self._apply_filters_and_render()

    def _delete_single_record_files(self, json_filename: str) -> None:
        delete_single_record_files(self.config.SAVE_DIR, json_filename)

    def delete_record(self, json_filename: str) -> None:
        title = "録画の削除" if self._is_ja else "Delete Record"
        msg = (
            "この録画データを削除してもよろしいですか？\nこの操作は取り消せません。"
            if self._is_ja
            else "Are you sure you want to delete this record?"
        )
        reply = QMessageBox.question(
            self,
            title,
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._delete_single_record_files(json_filename)
            self.refresh_list()

    def rename_record(self, json_filename: str, current_name: str) -> None:
        if prompt_and_rename_record(self, self.config.SAVE_DIR, json_filename, current_name):
            self.refresh_list()

    def clear_list(self) -> None:
        self._needs_refresh = True
        self.renderer.clear()

    def refresh_list(self) -> None:
        # ウィンドウが非表示(ゲーム中など)の時にUIを再構築すると、
        # OSがフォーカス要求と誤認してゲームが裏画面に行くため、更新を保留する
        window = self.window()
        is_window_visible = window and not window.isHidden() and not window.isMinimized()
        is_current_widget = getattr(self.parent(), "currentWidget", lambda: self)() == self
        if not (self.isVisible() or (is_window_visible and is_current_widget)):
            self._needs_refresh = True
            return

        self._needs_refresh = False

        loader = RecordDataLoader(self.config)
        records_by_date, agents, maps = loader.load_records(self.current_filter)

        self.available_agents = agents
        self.available_maps = maps

        self.all_loaded_records = []
        for date_key in sorted(records_by_date.keys(), reverse=True):
            for rec in records_by_date[date_key]:
                rec["date_key"] = date_key
                self.all_loaded_records.append(rec)

        self._apply_filters_and_render()
