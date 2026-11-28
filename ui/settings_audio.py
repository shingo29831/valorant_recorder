"""Module: @role: 録音・システム音声のデバイス選択、ゲイン調整、ノイズ抑制、レベルメーター監視を担うUIモジュール"""
from typing import Any, Callable, Optional, Union
from PyQt6.QtCore import QThread, Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QSlider,
    QVBoxLayout,
    QWidget,
)
from recorder.audio_processor_wrapper import AudioProcessorWrapper
from ui.audio_monitor_threads import MicMonitorThread, SystemAudioMonitorThread
from ui.settings_audio_config import (
    DENOISE_DEEPFILTER,
    DENOISE_NONE,
    DENOISE_NVIDIA,
    DENOISE_RNNOISE,
    DEVICE_DEFAULT,
    DEVICE_NONE,
    GAIN_SLIDER_MAX,
    GATE_SLIDER_MAX,
    GATE_SLIDER_MIN,
    PREPROCESS_NONE,
    PREPROCESS_SPEEX,
    blocked_signals,
    list_microphone_names,
    list_speaker_names,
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
from ui.settings_utils import HoverWheelComboBox
from ui.volume_meter import VolumeMeter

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

    def _create_slider_row(
        self,
        min_val: int,
        max_val: int,
        init_val: int,
        text: str,
        on_changed: Callable[[int], None],
        *,
        wrap_widget: bool = False,
    ) -> tuple[QSlider, QLabel, Union[QWidget, QHBoxLayout]]:
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setCursor(Qt.CursorShape.PointingHandCursor)
        slider.setRange(min_val, max_val)
        slider.setValue(init_val)
        slider.valueChanged.connect(on_changed)

        label = QLabel(text)
        label.setMinimumWidth(56)
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        label.setStyleSheet("font-weight: bold; color: #FFFFFF;")

        container = QWidget() if wrap_widget else None
        layout = QHBoxLayout(container) if container else QHBoxLayout()
        if container:
            layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(slider, 1)
        layout.addWidget(label)
        return slider, label, (container if container else layout)

    def __init__(self, config: Any, t: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.config = config
        self.t = t
        self._monitors = AudioMonitorController(self)

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        audio_group = QGroupBox(self.t.audio_settings)
        self.audio_layout = QFormLayout()
        audio_layout = self.audio_layout
        audio_layout.setContentsMargins(16, 18, 16, 14)
        audio_layout.setHorizontalSpacing(20)
        audio_layout.setVerticalSpacing(14)
        audio_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        audio_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        speaker_names = list_speaker_names()
        default_label = getattr(self.t, "default_device", "Default")

        self.sys_audio_input = HoverWheelComboBox()
        self.sys_audio_input.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sys_audio_input.addItem(default_label, DEVICE_DEFAULT)
        self.sys_audio_input.addItem(self.t.none_option, DEVICE_NONE)
        for name in speaker_names:
            self.sys_audio_input.addItem(name, name)
        select_combo_data(
            self.sys_audio_input,
            normalize_system_device(getattr(self.config, "RECORD_AUDIO_SYSTEM", DEVICE_DEFAULT)),
        )
        self.sys_audio_input.currentIndexChanged.connect(self._on_sys_audio_changed)

        sys_gain_val = parse_gain(getattr(self.config, "RECORD_AUDIO_SYSTEM_GAIN", "1.0"))
        self.system_gain_slider, self.system_gain_label, sys_gain_layout = self._create_slider_row(
            0, GAIN_SLIDER_MAX, int(round(sys_gain_val * 100)), f"{sys_gain_val:.2f}x", self._on_system_gain_changed
        )

        self.system_volume_meter = VolumeMeter()
        self.system_volume_meter.setMinimumHeight(20)

        self.chat_separate_cb = QCheckBox(
            getattr(self.t, "chat_audio_separate", "Record voice chat from a separate output device (e.g., Discord)")
        )
        self.chat_separate_cb.setCursor(Qt.CursorShape.PointingHandCursor)
        chat_separate = bool(getattr(self.config, "RECORD_AUDIO_CHAT_SEPARATE", False))
        self.chat_separate_cb.setChecked(chat_separate)
        self.chat_separate_cb.stateChanged.connect(self._on_chat_separate_changed)

        self.chat_audio_input = HoverWheelComboBox()
        self.chat_audio_input.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chat_audio_input.addItem(self.t.none_option, DEVICE_NONE)
        self.chat_audio_input.addItem(default_label, DEVICE_DEFAULT)
        for name in speaker_names:
            self.chat_audio_input.addItem(name, name)
        select_combo_data(
            self.chat_audio_input,
            normalize_chat_device(getattr(self.config, "RECORD_AUDIO_CHAT", DEVICE_NONE)),
        )
        self.chat_audio_input.currentIndexChanged.connect(self._on_chat_audio_changed)

        self.chat_unselected_warning_label = QLabel(
            getattr(
                self.t,
                "chat_audio_unselected_warning",
                "No chat output device is selected (None). Select a device to record a separate chat track.",
            )
        )
        self.chat_unselected_warning_label.setWordWrap(True)
        self.chat_unselected_warning_label.setStyleSheet(
            "color: #FFB400; font-size: 13px; font-weight: bold; padding: 2px 0;"
        )

        self.chat_audio_widget = QWidget()
        chat_audio_field_layout = QVBoxLayout(self.chat_audio_widget)
        chat_audio_field_layout.setContentsMargins(0, 0, 0, 0)
        chat_audio_field_layout.setSpacing(4)
        chat_audio_field_layout.addWidget(self.chat_audio_input)
        chat_audio_field_layout.addWidget(self.chat_unselected_warning_label)

        chat_gain_val = parse_gain(getattr(self.config, "RECORD_AUDIO_CHAT_GAIN", "1.0"))
        self.chat_gain_slider, self.chat_gain_label, self.chat_gain_widget = self._create_slider_row(
            0, GAIN_SLIDER_MAX, int(round(chat_gain_val * 100)), f"{chat_gain_val:.2f}x", self._on_chat_gain_changed, wrap_widget=True
        )

        self.chat_volume_meter = VolumeMeter()
        self.chat_volume_meter.setMinimumHeight(20)

        self.chat_audio_title_label = QLabel(getattr(self.t, "chat_audio_device", "Chat Audio:"))
        self.chat_gain_title_label = QLabel(getattr(self.t, "chat_gain", "Chat Gain:"))
        self.chat_level_title_label = QLabel(getattr(self.t, "chat_level", "Chat Level:"))

        self.mic_input = HoverWheelComboBox()
        self.mic_input.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_input.addItem(self.t.none_option, DEVICE_NONE)
        self.mic_input.addItem(default_label, DEVICE_DEFAULT)
        for name in list_microphone_names():
            self.mic_input.addItem(name, name)
        select_combo_data(
            self.mic_input,
            normalize_mic_device(getattr(self.config, "RECORD_AUDIO_MIC", "")),
        )
        self.mic_input.currentIndexChanged.connect(self._on_mic_changed)

        gain_val = parse_gain(getattr(self.config, "RECORD_AUDIO_MIC_GAIN", "1.0"))
        self.mic_gain_slider, self.mic_gain_label, gain_layout = self._create_slider_row(
            0, GAIN_SLIDER_MAX, int(round(gain_val * 100)), f"{gain_val:.2f}x", self._on_gain_changed
        )

        self.mic_denoise_combo = HoverWheelComboBox()
        self.mic_denoise_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_denoise_combo.addItem(self.t.none_option, DENOISE_NONE)
        if AudioProcessorWrapper.is_available():
            self.mic_denoise_combo.addItem(DENOISE_DEEPFILTER, DENOISE_DEEPFILTER)
        self.mic_denoise_combo.addItem(DENOISE_RNNOISE, DENOISE_RNNOISE)
        self.mic_denoise_combo.addItem(DENOISE_NVIDIA, DENOISE_NVIDIA)

        effective_denoise = self._apply_denoise_selection_from_config()
        self.mic_denoise_combo.currentIndexChanged.connect(self._on_denoise_changed)

        self.mic_preprocess_combo = HoverWheelComboBox()
        self.mic_preprocess_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        none_opt = getattr(self.t, "none_option", "None")
        self.mic_preprocess_combo.addItem(f"{none_opt} (無効化)", PREPROCESS_NONE)
        self.mic_preprocess_combo.addItem("SpeexDSP (HPF有効)", PREPROCESS_SPEEX)

        effective_pre = self._apply_preprocess_selection_from_config()
        self.mic_preprocess_combo.currentIndexChanged.connect(self._on_preprocess_changed)

        self.preprocess_warning_label = QLabel("※前処理が無効化されているため、低周波ノイズが入りやすくなります")
        self.preprocess_warning_label.setWordWrap(True)
        self.preprocess_warning_label.setStyleSheet("color: #FFB400; font-size: 13px; font-weight: bold; padding: 2px 0;")
        self.preprocess_warning_label.setVisible(effective_pre == PREPROCESS_NONE)

        preprocess_layout = QVBoxLayout()
        preprocess_layout.setContentsMargins(0, 0, 0, 0)
        preprocess_layout.setSpacing(4)
        preprocess_layout.addWidget(self.mic_preprocess_combo)
        preprocess_layout.addWidget(self.preprocess_warning_label)

        gate_val = parse_gate(getattr(self.config, "RECORD_AUDIO_MIC_NOISE_GATE", "0"))
        self.mic_gate_slider, self.mic_gate_label, gate_layout = self._create_slider_row(
            GATE_SLIDER_MIN, GATE_SLIDER_MAX, gate_val, f"{gate_val}%", self._on_gate_changed
        )

        self.volume_meter = VolumeMeter()
        self.volume_meter.setMinimumHeight(20)
        self.volume_meter.set_gate_threshold(gate_val / 100.0)

        self.mic_monitor_cb = QCheckBox(self.t.listen_to_mic)
        self.mic_monitor_cb.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_monitor_cb.setChecked(False)
        self.mic_monitor_cb.stateChanged.connect(self._on_monitor_changed)

        self.monitor_warning_label = QLabel(self.t.monitor_warning)
        self.monitor_warning_label.setWordWrap(True)
        self.monitor_warning_label.setStyleSheet("color: #B8C4D0; font-size: 13px; padding-left: 26px;")
        self.monitor_warning_label.setVisible(effective_denoise in (DENOISE_RNNOISE, DENOISE_DEEPFILTER))

        monitor_layout = QVBoxLayout()
        monitor_layout.setContentsMargins(0, 0, 0, 0)
        monitor_layout.setSpacing(4)
        monitor_layout.addWidget(self.mic_monitor_cb)
        monitor_layout.addWidget(self.monitor_warning_label)

        audio_layout.addRow(getattr(self.t, "system_audio_device", "System Audio:"), self.sys_audio_input)
        audio_layout.addRow(self.t.system_gain, sys_gain_layout)
        audio_layout.addRow(self.t.system_level, self.system_volume_meter)
        audio_layout.addRow("", self.chat_separate_cb)
        audio_layout.addRow(self.chat_audio_title_label, self.chat_audio_widget)
        audio_layout.addRow(self.chat_gain_title_label, self.chat_gain_widget)
        audio_layout.addRow(self.chat_level_title_label, self.chat_volume_meter)
        audio_layout.addRow(self.t.microphone, self.mic_input)
        audio_layout.addRow(self.t.mic_gain, gain_layout)
        audio_layout.addRow(self.t.noise_cancel, self.mic_denoise_combo)
        audio_layout.addRow(getattr(self.t, "mic_preprocess", "Pre-process (HPF)"), preprocess_layout)
        audio_layout.addRow(self.t.noise_gate, gate_layout)
        audio_layout.addRow(self.t.mic_level, self.volume_meter)
        audio_layout.addRow("", monitor_layout)

        self._set_chat_rows_visible(chat_separate)
        self._update_chat_warning()

        audio_group.setLayout(audio_layout)
        outer_layout.addWidget(audio_group)

    def _set_chat_rows_visible(self, visible: bool) -> None:
        rows = (
            (self.chat_audio_title_label, self.chat_audio_widget),
            (self.chat_gain_title_label, self.chat_gain_widget),
            (self.chat_level_title_label, self.chat_volume_meter),
        )
        for label, field in rows:
            if hasattr(self.audio_layout, "setRowVisible"):
                self.audio_layout.setRowVisible(field, visible)
            else:
                label.setVisible(visible)
                field.setVisible(visible)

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
