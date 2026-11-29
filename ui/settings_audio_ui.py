"""Module: @role: 音声設定画面のウィジェット構築・スライダー行生成・レイアウト配置を担うUIビルダーモジュール"""
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence, Union
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QSlider,
    QVBoxLayout,
    QWidget,
)
from recorder.audio_processor_wrapper import AudioProcessorWrapper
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
    list_microphone_names,
    list_speaker_names,
)
from ui.settings_utils import HoverWheelComboBox
from ui.volume_meter import VolumeMeter

SLIDER_LABEL_MIN_WIDTH = 56
WARNING_LABEL_STYLE = "color: #FFB400; font-size: 13px; font-weight: bold; padding: 2px 0;"
HINT_LABEL_STYLE = "color: #B8C4D0; font-size: 13px; padding-left: 26px;"

@dataclass
class AudioSettingsUi:
    audio_layout: QFormLayout
    sys_audio_input: HoverWheelComboBox
    system_gain_slider: QSlider
    system_gain_label: QLabel
    system_volume_meter: VolumeMeter
    chat_separate_cb: QCheckBox
    chat_audio_input: HoverWheelComboBox
    chat_unselected_warning_label: QLabel
    chat_audio_widget: QWidget
    chat_gain_slider: QSlider
    chat_gain_label: QLabel
    chat_gain_widget: QWidget
    chat_volume_meter: VolumeMeter
    chat_audio_title_label: QLabel
    chat_gain_title_label: QLabel
    chat_level_title_label: QLabel
    mic_input: HoverWheelComboBox
    mic_gain_slider: QSlider
    mic_gain_label: QLabel
    mic_denoise_combo: HoverWheelComboBox
    mic_preprocess_combo: HoverWheelComboBox
    preprocess_warning_label: QLabel
    mic_gate_slider: QSlider
    mic_gate_label: QLabel
    volume_meter: VolumeMeter
    mic_monitor_cb: QCheckBox
    monitor_warning_label: QLabel

def create_slider_row(
    min_val: int,
    max_val: int,
    init_val: int,
    text: str,
    on_changed: Optional[Callable[[int], None]] = None,
    *,
    wrap_widget: bool = False,
) -> tuple[QSlider, QLabel, Union[QWidget, QHBoxLayout]]:
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setCursor(Qt.CursorShape.PointingHandCursor)
    slider.setRange(min_val, max_val)
    slider.setValue(init_val)
    if on_changed is not None:
        slider.valueChanged.connect(on_changed)

    label = QLabel(text)
    label.setMinimumWidth(SLIDER_LABEL_MIN_WIDTH)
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

def set_chat_rows_visible(
    audio_layout: QFormLayout,
    rows: Sequence[tuple[QLabel, QWidget]],
    visible: bool,
) -> None:
    for label, field in rows:
        if hasattr(audio_layout, "setRowVisible"):
            audio_layout.setRowVisible(field, visible)
        else:
            label.setVisible(visible)
            field.setVisible(visible)

def build_audio_settings_ui(parent_widget: QWidget, t: Any) -> AudioSettingsUi:
    outer_layout = QVBoxLayout(parent_widget)
    outer_layout.setContentsMargins(0, 0, 0, 0)

    audio_group = QGroupBox(t.audio_settings)
    audio_layout = QFormLayout()
    audio_layout.setContentsMargins(16, 18, 16, 14)
    audio_layout.setHorizontalSpacing(20)
    audio_layout.setVerticalSpacing(14)
    audio_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    audio_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    speaker_names = list_speaker_names()
    default_label = getattr(t, "default_device", "Default")

    sys_audio_input = HoverWheelComboBox()
    sys_audio_input.setCursor(Qt.CursorShape.PointingHandCursor)
    sys_audio_input.addItem(default_label, DEVICE_DEFAULT)
    sys_audio_input.addItem(t.none_option, DEVICE_NONE)
    for name in speaker_names:
        sys_audio_input.addItem(name, name)

    system_gain_slider, system_gain_label, sys_gain_layout = create_slider_row(
        0, GAIN_SLIDER_MAX, 100, "1.00x"
    )
    system_volume_meter = VolumeMeter()
    system_volume_meter.setMinimumHeight(20)

    chat_separate_cb = QCheckBox(
        getattr(t, "chat_audio_separate", "Record voice chat from a separate output device (e.g., Discord)")
    )
    chat_separate_cb.setCursor(Qt.CursorShape.PointingHandCursor)

    chat_audio_input = HoverWheelComboBox()
    chat_audio_input.setCursor(Qt.CursorShape.PointingHandCursor)
    chat_audio_input.addItem(t.none_option, DEVICE_NONE)
    chat_audio_input.addItem(default_label, DEVICE_DEFAULT)
    for name in speaker_names:
        chat_audio_input.addItem(name, name)

    chat_unselected_warning_label = QLabel(
        getattr(
            t,
            "chat_audio_unselected_warning",
            "No chat output device is selected (None). Select a device to record a separate chat track.",
        )
    )
    chat_unselected_warning_label.setWordWrap(True)
    chat_unselected_warning_label.setStyleSheet(WARNING_LABEL_STYLE)

    chat_audio_widget = QWidget()
    chat_audio_field_layout = QVBoxLayout(chat_audio_widget)
    chat_audio_field_layout.setContentsMargins(0, 0, 0, 0)
    chat_audio_field_layout.setSpacing(4)
    chat_audio_field_layout.addWidget(chat_audio_input)
    chat_audio_field_layout.addWidget(chat_unselected_warning_label)

    chat_gain_slider, chat_gain_label, chat_gain_container = create_slider_row(
        0, GAIN_SLIDER_MAX, 100, "1.00x", wrap_widget=True
    )
    assert isinstance(chat_gain_container, QWidget)

    chat_volume_meter = VolumeMeter()
    chat_volume_meter.setMinimumHeight(20)

    chat_audio_title_label = QLabel(getattr(t, "chat_audio_device", "Chat Audio:"))
    chat_gain_title_label = QLabel(getattr(t, "chat_gain", "Chat Gain:"))
    chat_level_title_label = QLabel(getattr(t, "chat_level", "Chat Level:"))

    mic_input = HoverWheelComboBox()
    mic_input.setCursor(Qt.CursorShape.PointingHandCursor)
    mic_input.addItem(t.none_option, DEVICE_NONE)
    mic_input.addItem(default_label, DEVICE_DEFAULT)
    for name in list_microphone_names():
        mic_input.addItem(name, name)

    mic_gain_slider, mic_gain_label, gain_layout = create_slider_row(
        0, GAIN_SLIDER_MAX, 100, "1.00x"
    )

    mic_denoise_combo = HoverWheelComboBox()
    mic_denoise_combo.setCursor(Qt.CursorShape.PointingHandCursor)
    mic_denoise_combo.addItem(t.none_option, DENOISE_NONE)
    if AudioProcessorWrapper.is_available():
        mic_denoise_combo.addItem(DENOISE_DEEPFILTER, DENOISE_DEEPFILTER)
    mic_denoise_combo.addItem(DENOISE_RNNOISE, DENOISE_RNNOISE)
    mic_denoise_combo.addItem(DENOISE_NVIDIA, DENOISE_NVIDIA)

    mic_preprocess_combo = HoverWheelComboBox()
    mic_preprocess_combo.setCursor(Qt.CursorShape.PointingHandCursor)
    none_opt = getattr(t, "none_option", "None")
    mic_preprocess_combo.addItem(f"{none_opt} (無効化)", PREPROCESS_NONE)
    mic_preprocess_combo.addItem("SpeexDSP (HPF有効)", PREPROCESS_SPEEX)

    preprocess_warning_label = QLabel("※前処理が無効化されているため、低周波ノイズが入りやすくなります")
    preprocess_warning_label.setWordWrap(True)
    preprocess_warning_label.setStyleSheet(WARNING_LABEL_STYLE)

    preprocess_layout = QVBoxLayout()
    preprocess_layout.setContentsMargins(0, 0, 0, 0)
    preprocess_layout.setSpacing(4)
    preprocess_layout.addWidget(mic_preprocess_combo)
    preprocess_layout.addWidget(preprocess_warning_label)

    mic_gate_slider, mic_gate_label, gate_layout = create_slider_row(
        GATE_SLIDER_MIN, GATE_SLIDER_MAX, 0, "0%"
    )

    volume_meter = VolumeMeter()
    volume_meter.setMinimumHeight(20)

    mic_monitor_cb = QCheckBox(t.listen_to_mic)
    mic_monitor_cb.setCursor(Qt.CursorShape.PointingHandCursor)
    mic_monitor_cb.setChecked(False)

    monitor_warning_label = QLabel(t.monitor_warning)
    monitor_warning_label.setWordWrap(True)
    monitor_warning_label.setStyleSheet(HINT_LABEL_STYLE)

    monitor_layout = QVBoxLayout()
    monitor_layout.setContentsMargins(0, 0, 0, 0)
    monitor_layout.setSpacing(4)
    monitor_layout.addWidget(mic_monitor_cb)
    monitor_layout.addWidget(monitor_warning_label)

    audio_layout.addRow(getattr(t, "system_audio_device", "System Audio:"), sys_audio_input)
    audio_layout.addRow(t.system_gain, sys_gain_layout)
    audio_layout.addRow(t.system_level, system_volume_meter)
    audio_layout.addRow("", chat_separate_cb)
    audio_layout.addRow(chat_audio_title_label, chat_audio_widget)
    audio_layout.addRow(chat_gain_title_label, chat_gain_container)
    audio_layout.addRow(chat_level_title_label, chat_volume_meter)
    audio_layout.addRow(t.microphone, mic_input)
    audio_layout.addRow(t.mic_gain, gain_layout)
    audio_layout.addRow(t.noise_cancel, mic_denoise_combo)
    audio_layout.addRow(getattr(t, "mic_preprocess", "Pre-process (HPF)"), preprocess_layout)
    audio_layout.addRow(t.noise_gate, gate_layout)
    audio_layout.addRow(t.mic_level, volume_meter)
    audio_layout.addRow("", monitor_layout)

    audio_group.setLayout(audio_layout)
    outer_layout.addWidget(audio_group)

    return AudioSettingsUi(
        audio_layout=audio_layout,
        sys_audio_input=sys_audio_input,
        system_gain_slider=system_gain_slider,
        system_gain_label=system_gain_label,
        system_volume_meter=system_volume_meter,
        chat_separate_cb=chat_separate_cb,
        chat_audio_input=chat_audio_input,
        chat_unselected_warning_label=chat_unselected_warning_label,
        chat_audio_widget=chat_audio_widget,
        chat_gain_slider=chat_gain_slider,
        chat_gain_label=chat_gain_label,
        chat_gain_widget=chat_gain_container,
        chat_volume_meter=chat_volume_meter,
        chat_audio_title_label=chat_audio_title_label,
        chat_gain_title_label=chat_gain_title_label,
        chat_level_title_label=chat_level_title_label,
        mic_input=mic_input,
        mic_gain_slider=mic_gain_slider,
        mic_gain_label=mic_gain_label,
        mic_denoise_combo=mic_denoise_combo,
        mic_preprocess_combo=mic_preprocess_combo,
        preprocess_warning_label=preprocess_warning_label,
        mic_gate_slider=mic_gate_slider,
        mic_gate_label=mic_gate_label,
        volume_meter=volume_meter,
        mic_monitor_cb=mic_monitor_cb,
        monitor_warning_label=monitor_warning_label,
    )
