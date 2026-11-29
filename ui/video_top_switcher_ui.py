"""Module: @role: 動画スイッチャーのSVGアイコン定義およびバー・カルーセルUIレイアウト構築を担うモジュール"""

from dataclasses import dataclass

from PyQt6.QtCore import QByteArray, QSize, Qt
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

SCROLL_AREA_PADDING_Y = 6

CHEVRON_LEFT_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white">
  <path d="M15.41 7.41L14 6l-6 6 6 6 1.41-1.41L10.83 12z"/>
</svg>"""

CHEVRON_RIGHT_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white">
  <path d="M10 6L8.59 7.41 13.17 12l-4.58 4.59L10 18l6-6z"/>
</svg>"""

def create_svg_icon(svg_bytes: bytes, size: int = 20) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer = QSvgRenderer(QByteArray(svg_bytes))
    renderer.render(painter)
    painter.end()
    return QIcon(pixmap)

@dataclass
class VideoTopSwitcherUi:
    btn_left: QPushButton
    scroll_area: QScrollArea
    btn_right: QPushButton
    cards_container: QWidget
    cards_layout: QHBoxLayout
    handle_bar: QLabel

def build_video_top_switcher_ui(
    parent: QWidget,
    card_height: int,
    card_gap: int,
    scroll_area_width: int,
) -> VideoTopSwitcherUi:
    parent.setStyleSheet("""
        VideoTopSwitcher {
            background-color: rgba(15, 25, 35, 0.96);
            border-bottom-left-radius: 8px;
            border-bottom-right-radius: 8px;
            border: 1px solid #FF4655;
            border-top: none;
        }
    """)

    main_layout = QVBoxLayout(parent)
    main_layout.setContentsMargins(10, 6, 10, 0)
    main_layout.setSpacing(2)

    carousel_container = QWidget()
    carousel_container.setStyleSheet("background: transparent;")
    carousel_layout = QHBoxLayout(carousel_container)
    carousel_layout.setContentsMargins(0, 0, 0, 0)
    carousel_layout.setSpacing(8)
    carousel_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

    btn_left = QPushButton()
    btn_left.setFixedSize(32, card_height)
    btn_left.setIcon(create_svg_icon(CHEVRON_LEFT_SVG, 20))
    btn_left.setIconSize(QSize(20, 20))
    btn_left.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_left.setToolTip("前の動画へスライド")

    scroll_area = QScrollArea()
    scroll_area.setFixedSize(scroll_area_width, card_height + SCROLL_AREA_PADDING_Y)
    scroll_area.setWidgetResizable(True)
    scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll_area.setStyleSheet("QScrollArea { background: transparent; border: none; }")

    btn_right = QPushButton()
    btn_right.setFixedSize(32, card_height)
    btn_right.setIcon(create_svg_icon(CHEVRON_RIGHT_SVG, 20))
    btn_right.setIconSize(QSize(20, 20))
    btn_right.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_right.setToolTip("次の動画へスライド")

    btn_style = """
        QPushButton {
            background-color: rgba(20, 30, 42, 0.9);
            border: 1px solid rgba(255, 70, 85, 0.6);
            border-radius: 6px;
        }
        QPushButton:hover:!disabled {
            background-color: #FF4655;
            border: 1px solid #FFFFFF;
        }
        QPushButton:pressed:!disabled {
            background-color: #CC3744;
        }
        QPushButton:disabled {
            background-color: rgba(20, 30, 42, 0.35);
            border: 1px solid rgba(80, 80, 80, 0.25);
        }
    """
    btn_left.setStyleSheet(btn_style)
    btn_right.setStyleSheet(btn_style)

    carousel_layout.addStretch()
    carousel_layout.addWidget(btn_left)
    carousel_layout.addWidget(scroll_area)
    carousel_layout.addWidget(btn_right)
    carousel_layout.addStretch()

    cards_container = QWidget()
    cards_container.setStyleSheet("background: transparent;")
    cards_layout = QHBoxLayout(cards_container)
    cards_layout.setContentsMargins(0, 0, 0, 0)
    cards_layout.setSpacing(card_gap)
    scroll_area.setWidget(cards_container)

    handle_bar = QLabel("▼ ほかの録画 (クリックで切替) ▼")
    handle_bar.setFixedHeight(24)
    handle_bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
    handle_bar.setStyleSheet("""
        QLabel {
            color: #FFFFFF;
            font-size: 11px;
            font-weight: bold;
            background-color: rgba(255, 70, 85, 0.85);
            border-top-left-radius: 6px;
            border-top-right-radius: 6px;
        }
        QLabel:hover {
            background-color: #FF4655;
        }
    """)
    handle_bar.setCursor(Qt.CursorShape.PointingHandCursor)

    main_layout.addWidget(carousel_container)
    main_layout.addWidget(handle_bar)

    return VideoTopSwitcherUi(
        btn_left=btn_left,
        scroll_area=scroll_area,
        btn_right=btn_right,
        cards_container=cards_container,
        cards_layout=cards_layout,
        handle_bar=handle_bar,
    )
