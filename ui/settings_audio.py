"""Module: @role: 録音・システム音声のデバイス選択、ゲイン調整、ノイズ抑制、レベルメーター監視を担うUIモジュール"""
from typing import Any, Optional
from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QMessageBox, QWidget
from ui.audio_monitor_threads import MicMonitorThread, SystemAudioMonitorThread
from ui.settings_audio_config import (
    DENOISE_DEEPFILTER,
    DENOISE_NONE,
    DENOISE_NVIDIA,
    DENOISE_RNNOISE,
    DEVICE_DEFAULT,
    DEVICE_NONE,
    PREPROCESS_NONE,
    PREPROCESS_SPEEX,
    blocked_signals,
    normalize_chat_device,
    normalize_denoise_mode,
    normalize_mic_device,
    normalize_preprocess_mode,
    normalize_system_device,
    parse_gain,
    parse_gate,
    save_audio_config,
    select_combo_data,
    trigger_denoise_model_prefetch,
)
from ui.settings_audio_monitors import AudioMonitorController
from ui.settings_audio_ui import (
    AudioSettingsUi,
    build_audio_settings_ui,
    set_chat_rows_visible,
)

class AudioSettingsWidget(QWidget):
    @staticmethod
    def _parse_gain(raw_val: Any, default: float = 1.0) -> float:
        return parse_gain(raw_val, default)

    @staticmethod
    def _parse_gate(raw_val: Any, default: int = 0) -> int:
        return parse_gate(raw_val, default)

    @property
    def monitor_thread(self) -> Optional[MicMonitorThread]:
        return self._monitors.monitor_thread

    @monitor_thread.setter
    def monitor_thread(self, value: Optional[MicMonitorThread]) -> None:
        self._monitors.monitor_thread = value

    @property
    def sys_monitor_thread(self) -> Optional[SystemAudioMonitorThread]:
        return self._monitors.sys_monitor_thread

    @sys_monitor_thread.setter
    def sys_monitor_thread(self, value: Optional[SystemAudioMonitorThread]) -> None:
        self._monitors.sys_monitor_thread = value

    @property
    def chat_monitor_thread(self) -> Optional[SystemAudioMonitorThread]:
        return self._monitors.chat_monitor_thread

    @chat_monitor_thread.setter
    def chat_monitor_thread(self, value: Optional[SystemAudioMonitorThread]) -> None:
        self._monitors.chat_monitor_thread = value

    @property
    def _stopping_threads(self) -> list[QThread]:
        return self._monitors.stopping_threads

    def __init__(self, config: Any, t: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.config = config
        self.t = t
        self._monitors = AudioMonitorController(self)
        self._bind_ui(build_audio_settings_ui(self, self.t))
        self._sync_widgets_from_config()
        self._connect_signals()

    def _bind_ui(self, ui: AudioSettingsUi) -> None:
        self.audio_layout = ui.audio_layout
        self.sys_audio_input = ui.sys_audio_input
        self.system_gain_slider = ui.system_gain_slider
        self.system_gain_label = ui.system_gain_label
        self.system_volume_meter = ui.system_volume_meter
        self.chat_separate_cb = ui.chat_separate_cb
        self.chat_audio_input = ui.chat_audio_input
        self.chat_unselected_warning_label = ui.chat_unselected_warning_label
        self.chat_audio_widget = ui.chat_audio_widget
        self.chat_gain_slider = ui.chat_gain_slider
        self.chat_gain_label = ui.chat_gain_label
        self.chat_gain_widget = ui.chat_gain_widget
        self.chat_volume_meter = ui.chat_volume_meter
        self.chat_audio_title_label = ui.chat_audio_title_label
        self.chat_gain_title_label = ui.chat_gain_title_label
        self.chat_level_title_label = ui.chat_level_title_label
        self.mic_input = ui.mic_input
        self.mic_gain_slider = ui.mic_gain_slider
        self.mic_gain_label = ui.mic_gain_label
        self.mic_denoise_combo = ui.mic_denoise_combo
        self.mic_preprocess_combo = ui.mic_preprocess_combo
        self.preprocess_warning_label = ui.preprocess_warning_label
        self.mic_gate_slider = ui.mic_gate_slider
        self.mic_gate_label = ui.mic_gate_label
        self.volume_meter = ui.volume_meter
        self.mic_monitor_cb = ui.mic_monitor_cb
        self.monitor_warning_label = ui.monitor_warning_label

    def _connect_signals(self) -> None:
        self.sys_audio_input.currentIndexChanged.connect(self._on_sys_audio_changed)
        self.system_gain_slider.valueChanged.connect(self._on_system_gain_changed)
        self.chat_separate_cb.stateChanged.connect(self._on_chat_separate_changed)
        self.chat_audio_input.currentIndexChanged.connect(self._on_chat_audio_changed)
        self.chat_gain_slider.valueChanged.connect(self._on_chat_gain_changed)
        self.mic_input.currentIndexChanged.connect(self._on_mic_changed)
        self.mic_gain_slider.valueChanged.connect(self._on_gain_changed)
        self.mic_denoise_combo.currentIndexChanged.connect(self._on_denoise_changed)
        self.mic_preprocess_combo.currentIndexChanged.connect(self._on_preprocess_changed)
        self.mic_gate_slider.valueChanged.connect(self._on_gate_changed)
        self.mic_monitor_cb.stateChanged.connect(self._on_monitor_changed)

    def _sync_widgets_from_config(self) -> tuple[bool, str, str]:
        select_combo_data(
            self.sys_audio_input,
            normalize_system_device(getattr(self.config, "RECORD_AUDIO_SYSTEM", DEVICE_DEFAULT)),
            block_signals=True,
        )

        sys_gain_val = parse_gain(getattr(self.config, "RECORD_AUDIO_SYSTEM_GAIN", "1.0"))
        with blocked_signals(self.system_gain_slider):
            self.system_gain_slider.setValue(int(round(sys_gain_val * 100)))
            self.system_gain_label.setText(f"{sys_gain_val:.2f}x")

        chat_sep = bool(getattr(self.config, "RECORD_AUDIO_CHAT_SEPARATE", False))
        with blocked_signals(self.chat_separate_cb):
            self.chat_separate_cb.setChecked(chat_sep)
        self._set_chat_rows_visible(chat_sep)

        select_combo_data(
            self.chat_audio_input,
            normalize_chat_device(getattr(self.config, "RECORD_AUDIO_CHAT", DEVICE_NONE)),
            block_signals=True,
        )
        self._update_chat_warning()

        chat_gain_val = parse_gain(getattr(self.config, "RECORD_AUDIO_CHAT_GAIN", "1.0"))
        with blocked_signals(self.chat_gain_slider):
            self.chat_gain_slider.setValue(int(round(chat_gain_val * 100)))
            self.chat_gain_label.setText(f"{chat_gain_val:.2f}x")

        select_combo_data(
            self.mic_input,
            normalize_mic_device(getattr(self.config, "RECORD_AUDIO_MIC", "")),
            block_signals=True,
        )

        mic_gain_val = parse_gain(getattr(self.config, "RECORD_AUDIO_MIC_GAIN", "1.0"))
        with blocked_signals(self.mic_gain_slider):
            self.mic_gain_slider.setValue(int(round(mic_gain_val * 100)))
            self.mic_gain_label.setText(f"{mic_gain_val:.2f}x")

        gate_val = parse_gate(getattr(self.config, "RECORD_AUDIO_MIC_NOISE_GATE", "0"))
        with blocked_signals(self.mic_gate_slider):
            self.mic_gate_slider.setValue(gate_val)
            self.mic_gate_label.setText(f"{gate_val}%")
            self.volume_meter.set_gate_threshold(gate_val / 100.0)

        effective_denoise = self._apply_denoise_selection_from_config()
        self.monitor_warning_label.setVisible(effective_denoise in (DENOISE_RNNOISE, DENOISE_DEEPFILTER))

        effective_pre = self._apply_preprocess_selection_from_config()
        self.preprocess_warning_label.setVisible(effective_pre == PREPROCESS_NONE)
        return chat_sep, effective_denoise, effective_pre

    def _set_chat_rows_visible(self, visible: bool) -> None:
        set_chat_rows_visible(
            self.audio_layout,
            (
                (self.chat_audio_title_label, self.chat_audio_widget),
                (self.chat_gain_title_label, self.chat_gain_widget),
                (self.chat_level_title_label, self.chat_volume_meter),
            ),
            visible,
        )

    def _update_chat_warning(self) -> None:
        is_enabled = self.chat_separate_cb.isChecked()
        cur_dev = self.chat_audio_input.currentData() or DEVICE_NONE
        self.chat_unselected_warning_label.setVisible(is_enabled and cur_dev == DEVICE_NONE)

    @staticmethod
    def _trigger_denoise_model_prefetch(mode: str) -> None:
        trigger_denoise_model_prefetch(mode)

    def _apply_denoise_selection_from_config(self) -> str:
        """__init__とrefresh_from_configで完全に同一の正規化・DLL不可フォールバック・事前DLを適用する"""
        denoise_val = normalize_denoise_mode(getattr(self.config, "RECORD_AUDIO_MIC_DENOISE", DENOISE_NONE))

        with blocked_signals(self.mic_denoise_combo):
            idx = self.mic_denoise_combo.findData(denoise_val)
            if idx < 0:
                idx = self.mic_denoise_combo.findData(DENOISE_RNNOISE)
            if idx < 0:
                idx = 0
            self.mic_denoise_combo.setCurrentIndex(idx)

        effective_denoise = self.mic_denoise_combo.currentData() or DENOISE_NONE
        trigger_denoise_model_prefetch(effective_denoise)
        return effective_denoise

    def _apply_preprocess_selection_from_config(self) -> str:
        pre_val = normalize_preprocess_mode(getattr(self.config, "RECORD_AUDIO_MIC_PREPROCESS", PREPROCESS_SPEEX))
        with blocked_signals(self.mic_preprocess_combo):
            pre_idx = self.mic_preprocess_combo.findData(pre_val)
            if pre_idx < 0:
                pre_idx = self.mic_preprocess_combo.findData(PREPROCESS_SPEEX)
            if pre_idx >= 0:
                self.mic_preprocess_combo.setCurrentIndex(pre_idx)
        return self.mic_preprocess_combo.currentData() or PREPROCESS_SPEEX

    def apply_lightweight_defaults(self) -> None:
        if self.mic_denoise_combo.currentData() == DENOISE_DEEPFILTER:
            rn_idx = self.mic_denoise_combo.findData(DENOISE_RNNOISE)
            if rn_idx >= 0:
                with blocked_signals(self.mic_denoise_combo):
                    self.mic_denoise_combo.setCurrentIndex(rn_idx)
                if self.monitor_thread:
                    self.monitor_thread.set_denoise(DENOISE_RNNOISE)
        if self.mic_monitor_cb.isChecked():
            self.mic_monitor_cb.setChecked(False)
        self._save_audio_settings()

    def _on_system_gain_changed(self, value: int) -> None:
        gain = value / 100.0
        self.system_gain_label.setText(f"{gain:.2f}x")
        if self.sys_monitor_thread:
            self.sys_monitor_thread.set_gain(gain)
        self._save_audio_settings()

    def _on_chat_separate_changed(self, state: int) -> None:
        enabled = self.chat_separate_cb.isChecked()
        self._set_chat_rows_visible(enabled)
        self._update_chat_warning()
        if enabled:
            if self.isVisible():
                self._start_chat_monitor()
        else:
            self._stop_chat_monitor()
        self._save_audio_settings()

    def _on_chat_audio_changed(self) -> None:
        self._update_chat_warning()
        self._stop_chat_monitor()
        if self.isVisible() and self.chat_separate_cb.isChecked():
            self._start_chat_monitor()
        self._save_audio_settings()

    def _on_chat_gain_changed(self, value: int) -> None:
        gain = value / 100.0
        self.chat_gain_label.setText(f"{gain:.2f}x")
        if self.chat_monitor_thread:
            self.chat_monitor_thread.set_gain(gain)
        self._save_audio_settings()

    def _start_chat_monitor(self) -> None:
        self._monitors.start_chat_monitor(
            self.chat_separate_cb.isChecked(),
            self.chat_audio_input.currentData(),
            self.chat_gain_slider.value() / 100.0,
            self.chat_volume_meter.set_level,
        )

    def _stop_chat_monitor(self) -> None:
        self._monitors.stop_chat_monitor(self.chat_volume_meter.set_level)

    def _on_gain_changed(self, value: int) -> None:
        gain = value / 100.0
        self.mic_gain_label.setText(f"{gain:.2f}x")
        if self.monitor_thread:
            self.monitor_thread.set_gain(gain)
        self._save_audio_settings()

    def _on_gate_changed(self, value: int) -> None:
        self.mic_gate_label.setText(f"{value}%")
        self.volume_meter.set_gate_threshold(value / 100.0)
        if self.monitor_thread:
            self.monitor_thread.set_gate_threshold(value / 100.0)
        self._save_audio_settings()

    def _on_monitor_changed(self, state: int) -> None:
        is_listening = self.mic_monitor_cb.isChecked()
        if is_listening and (self.monitor_thread is None or not self.monitor_thread.isRunning()) and self.isVisible():
            self.start_monitors()
        if self.monitor_thread:
            self.monitor_thread.set_denoise(self.mic_denoise_combo.currentData() or DENOISE_NONE)
            self.monitor_thread.set_monitor_audio(is_listening)

    def _on_preprocess_changed(self, index: int) -> None:
        mode = self.mic_preprocess_combo.currentData() or PREPROCESS_SPEEX
        self.preprocess_warning_label.setVisible(mode == PREPROCESS_NONE)
        if self.monitor_thread:
            self.monitor_thread.set_preprocess(mode)
        self._save_audio_settings()

    def _on_denoise_changed(self, index: int) -> None:
        mode = self.mic_denoise_combo.currentData()
        if mode == DENOISE_NVIDIA:
            found = False
            for i in range(self.mic_input.count()):
                if DENOISE_NVIDIA in str(self.mic_input.itemData(i)):
                    self.mic_input.setCurrentIndex(i)
                    found = True
                    break
            if not found:
                self.mic_denoise_combo.hidePopup()
                QMessageBox.warning(
                    self, self.t.nvidia_broadcast_not_found_title, self.t.nvidia_broadcast_not_found_msg
                )
                idx = self.mic_denoise_combo.findData(DENOISE_RNNOISE)
                if idx >= 0:
                    with blocked_signals(self.mic_denoise_combo):
                        self.mic_denoise_combo.setCurrentIndex(idx)

        effective_mode = self.mic_denoise_combo.currentData() or DENOISE_NONE
        self.monitor_warning_label.setVisible(effective_mode in (DENOISE_RNNOISE, DENOISE_DEEPFILTER))
        trigger_denoise_model_prefetch(effective_mode)
        if self.monitor_thread:
            self.monitor_thread.set_denoise(effective_mode)
        self._save_audio_settings()

    def _on_sys_audio_changed(self) -> None:
        self.stop_monitors()
        if self.isVisible():
            self.start_monitors()
        self._save_audio_settings()

    def _on_mic_changed(self) -> None:
        self.stop_monitors()
        if self.isVisible():
            self.start_monitors()
        self._save_audio_settings()

    def start_monitors(self) -> None:
        self._monitors.start_monitors(
            mic_name=self.mic_input.currentData(),
            mic_gain=self.mic_gain_slider.value() / 100.0,
            is_listening=self.mic_monitor_cb.isChecked(),
            denoise_mode=self.mic_denoise_combo.currentData() or DENOISE_NONE,
            gate=self.mic_gate_slider.value() / 100.0,
            pre_mode=self.mic_preprocess_combo.currentData() or PREPROCESS_SPEEX,
            on_mic_level=self.volume_meter.set_level,
            sys_dev=self.sys_audio_input.currentData(),
            sys_gain=self.system_gain_slider.value() / 100.0,
            on_sys_level=self.system_volume_meter.set_level,
            chat_separate=self.chat_separate_cb.isChecked(),
            chat_dev=self.chat_audio_input.currentData(),
            chat_gain=self.chat_gain_slider.value() / 100.0,
            on_chat_level=self.chat_volume_meter.set_level,
        )

    def _retire_thread(self, thread: QThread) -> None:
        self._monitors.retire_thread(thread)

    def stop_monitors(self) -> None:
        self._monitors.stop_monitors(
            on_mic_reset=self.volume_meter.set_level,
            on_sys_reset=self.system_volume_meter.set_level,
            on_chat_reset=self.chat_volume_meter.set_level,
        )

    def refresh_from_config(self) -> None:
        chat_sep, effective_denoise, effective_pre = self._sync_widgets_from_config()

        # 外部設定変更(推奨設定適用等)に合わせ、稼働中モニタースレッドの起動/停止・デバイス切替を追従
        self._monitors.reconcile_after_refresh(
            is_visible=self.isVisible(),
            sys_dev=self.sys_audio_input.currentData(),
            sys_gain=self.system_gain_slider.value() / 100.0,
            on_sys_level=self.system_volume_meter.set_level,
            chat_separate=chat_sep,
            chat_dev=self.chat_audio_input.currentData(),
            chat_gain=self.chat_gain_slider.value() / 100.0,
            on_chat_level=self.chat_volume_meter.set_level,
            mic_dev=self.mic_input.currentData(),
            mic_gain=self.mic_gain_slider.value() / 100.0,
            is_listening=self.mic_monitor_cb.isChecked(),
            denoise_mode=effective_denoise,
            gate=self.mic_gate_slider.value() / 100.0,
            pre_mode=effective_pre,
            on_mic_level=self.volume_meter.set_level,
        )

    def _save_audio_settings(self) -> None:
        save_audio_config(
            self.config,
            sys_dev=self.sys_audio_input.currentData() or DEVICE_DEFAULT,
            sys_gain=self.system_gain_slider.value() / 100.0,
            chat_separate=self.chat_separate_cb.isChecked(),
            chat_dev=self.chat_audio_input.currentData() or DEVICE_NONE,
            chat_gain=self.chat_gain_slider.value() / 100.0,
            mic_dev=self.mic_input.currentData(),
            mic_gain=self.mic_gain_slider.value() / 100.0,
            mic_gate=self.mic_gate_slider.value(),
            mic_denoise=self.mic_denoise_combo.currentData() or DENOISE_NONE,
            mic_preprocess=self.mic_preprocess_combo.currentData() or PREPROCESS_SPEEX,
        )
