"""Module: @role: 録画データの単体および一括ログ再取得スレッドの起動・完了制御を担うコントローラ"""
from typing import Optional
from PyQt6.QtCore import QObject, QThread, pyqtSignal
from core.config import Config
from ui.record_log_refetcher import (
    BatchLogRefetchThread,
    LogRefetchThread,
    set_multiple_records_fetching_state,
    set_record_fetching_state,
)

def _retire_finished_thread(thread: Optional[QThread]) -> None:
    if thread is None:
        return
    # 完了シグナル受信直後にQThread.run()終了前の破棄を防ぐ
    if thread.isRunning():
        thread.finished.connect(thread.deleteLater)
    else:
        thread.deleteLater()

class PlayerLogRefetchController(QObject):
    refreshRequested = pyqtSignal()
    listRefreshed = pyqtSignal()
    notificationRequested = pyqtSignal(str, int)

    def __init__(
        self, config: Config, t: object, is_ja: bool, parent: Optional[QObject] = None
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._t = t
        self._is_ja = is_ja
        self._refetch_threads: dict[str, LogRefetchThread] = {}
        self._batch_refetch_thread: Optional[BatchLogRefetchThread] = None

    def is_batch_running(self) -> bool:
        return (
            self._batch_refetch_thread is not None and self._batch_refetch_thread.isRunning()
        )

    def refetch_single(self, json_filename: str) -> None:
        if json_filename in self._refetch_threads:
            return
        set_record_fetching_state(self._config.SAVE_DIR, json_filename, True)
        self.refreshRequested.emit()
        start_msg = getattr(
            self._t,
            "refetching_log",
            "🔄 ログを再取得しています..." if self._is_ja else "🔄 Refetching match log...",
        )
        self.notificationRequested.emit(start_msg, 3000)

        thread = LogRefetchThread(self._config, json_filename, is_ja=self._is_ja, parent=self)
        self._refetch_threads[json_filename] = thread
        thread.finishedRefetch.connect(self._on_refetch_log_finished)
        thread.start()

    def _on_refetch_log_finished(
        self, orig_filename: str, success: bool, _new_filename: str, message: str
    ) -> None:
        thread = self._refetch_threads.pop(orig_filename, None)
        _retire_finished_thread(thread)
        self.refreshRequested.emit()
        self.listRefreshed.emit()
        self.notificationRequested.emit(message, 4000 if success else 5000)

    def refetch_batch(self, filtered_records: list[dict], all_records: list[dict]) -> None:
        if self.is_batch_running():
            return

        target_files = [
            r["filename"]
            for r in filtered_records
            if r.get("needs_log_refetch")
            and not r.get("is_fetching_api")
            and r.get("filename") not in self._refetch_threads
        ]
        if not target_files:
            target_files = [
                r["filename"]
                for r in all_records
                if r.get("needs_log_refetch")
                and not r.get("is_fetching_api")
                and r.get("filename") not in self._refetch_threads
            ]

        if not target_files:
            none_msg = getattr(
                self._t,
                "batch_refetch_none",
                "未取得のログはありません" if self._is_ja else "No records with missing logs found.",
            )
            self.notificationRequested.emit(none_msg, 3000)
            return

        set_multiple_records_fetching_state(self._config.SAVE_DIR, target_files, True)
        self._batch_refetch_thread = BatchLogRefetchThread(
            self._config, target_files, is_ja=self._is_ja, parent=self
        )
        self._batch_refetch_thread.finishedBatchRefetch.connect(self._on_batch_refetch_finished)
        self._batch_refetch_thread.start()

        self.refreshRequested.emit()
        start_msg = (
            f"🔄 {len(target_files)} 件の未取得ログを一括取得しています..."
            if self._is_ja
            else f"🔄 Fetching logs for {len(target_files)} record(s)..."
        )
        self.notificationRequested.emit(start_msg, 3500)

    def _on_batch_refetch_finished(
        self, success_count: int, _total_count: int, message: str
    ) -> None:
        thread = self._batch_refetch_thread
        self._batch_refetch_thread = None
        _retire_finished_thread(thread)
        self.refreshRequested.emit()
        self.listRefreshed.emit()
        self.notificationRequested.emit(message, 4500 if success_count > 0 else 5000)
