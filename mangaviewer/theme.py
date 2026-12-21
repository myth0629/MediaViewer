"""어두운 테마 (Obsidian + Warm Amber) 및 Windows 네이티브 다크 타이틀바."""
from __future__ import annotations

import ctypes
import sys

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

from . import icons

ACCENT = QColor("#e8a33d")      # 즐겨찾기·강조색
BG = QColor("#13151a")          # 메인 캔버스
PANEL = QColor("#191c22")       # 사이드바·툴바 표면
CARD = QColor("#222630")        # 카드·입력창 표면
BORDER = QColor("#282d38")      # 1px 구분선
TEXT = QColor("#eaedf2")
SUBTEXT = QColor("#8c94a3")

STYLE = """
QWidget {
    font-size: 13px;
    color: #eaedf2;
}
QDialog {
    background: #171a20;
}

/* ── 메인 상단 탭 (브라우저형 멀티 탭) ── */
QFrame#mainTabStrip {
    background: #121419;
    border-bottom: 1px solid #252a35;
}
QTabBar#mainTabBar {
    background: transparent;
    border: none;
    qproperty-drawBase: 0;
}
QTabBar#mainTabBar::tab {
    background: transparent;
    color: #8c94a3;
    padding: 9px 14px 9px 16px;
    margin: 0 1px;
    border: none;
    border-bottom: 2px solid transparent;
    font-size: 13px;
    font-weight: 500;
    max-width: 220px;
}
QTabBar#mainTabBar::tab:selected {
    color: #f4f6fa;
    background: rgba(255, 255, 255, 0.035);
    font-weight: 600;
    border-bottom: 2px solid #e8a33d;
}
QTabBar#mainTabBar::tab:hover:!selected {
    color: #d6dbe4;
    background: rgba(255, 255, 255, 0.025);
}
QToolButton#tabCloseBtn {
    background: transparent;
    border: none;
    border-radius: 4px;
    padding: 0px;
    margin-left: 2px;
}
QToolButton#tabCloseBtn:hover {
    background: rgba(255, 255, 255, 0.12);
}

/* ── 다이얼로그 내부 탭 ── */
QDialog QTabWidget::pane {
    border: 1px solid #282d38;
    border-radius: 8px;
    background: #1b1f27;
    padding: 8px;
    top: -1px;
}
QDialog QTabBar::tab {
    background: transparent;
    color: #8c94a3;
    padding: 7px 14px;
    border: 1px solid transparent;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 2px;
}
QDialog QTabBar::tab:selected {
    background: #1b1f27;
    color: #f2f4f8;
    border-color: #282d38;
    font-weight: 600;
}
QDialog QTabBar::tab:hover:!selected { color: #d6dbe4; }

/* ── 툴바 & 툴 버튼 ── */
QToolBar {
    background: #191c22;
    border: none;
    border-bottom: 1px solid #252a35;
    padding: 6px 10px;
    spacing: 5px;
}
QToolBar::separator {
    background: #2a303c;
    width: 1px;
    margin: 4px 6px;
}
QToolButton {
    background: transparent;
    color: #d8dde6;
    border: 1px solid transparent;
    padding: 4px 8px;
    border-radius: 6px;
}
QToolButton:hover {
    background: #252a35;
    color: #f4f6fa;
}
QToolButton:pressed {
    background: #2d3340;
}
QToolButton:checked {
    background: rgba(232, 163, 61, 0.16);
    border: 1px solid rgba(232, 163, 61, 0.35);
    color: #f2b75c;
}
QToolButton[popupMode="1"] {
    padding-right: 18px;
}
QToolButton::menu-button {
    border: none;
    border-left: 1px solid rgba(255, 255, 255, 0.08);
    width: 16px;
    border-top-right-radius: 6px;
    border-bottom-right-radius: 6px;
}
QToolButton::menu-button:hover {
    background: #303645;
}
QToolButton[updateBadge="true"] {
    background: rgba(232, 163, 61, 0.14);
    border: 1px solid rgba(232, 163, 61, 0.42);
    color: #f3bc65;
    font-weight: 600;
}
QToolButton[updateBadge="true"]:hover {
    background: rgba(232, 163, 61, 0.24);
}

/* ── 툴바 묶음 구분선 & 세그먼트 컨트롤 ── */
QFrame#barSep {
    background: #2a303c;
    border: none;
}
QFrame#segmented {
    background: #14171d;
    border: 1px solid #2a303c;
    border-radius: 8px;
}
QToolButton[segment="true"] {
    color: #8c94a3;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 3px 11px;
}
QToolButton[segment="true"]:hover {
    background: #222630;
    color: #eaedf2;
}
QToolButton[segment="true"]:checked {
    background: #2a303c;
    border: 1px solid rgba(232, 163, 61, 0.35);
    color: #f2b75c;
    font-weight: 600;
}
QToolButton#moreBtn::menu-indicator { image: none; width: 0; }
QToolButton#moreBtn[active="true"] {
    color: #f2b75c;
    background: rgba(232, 163, 61, 0.12);
}

/* ── 설정 창: 왼쪽 분류 목록 + 페이지 ── */
QListWidget#settingsNav {
    background: #14171d;
    border: 1px solid #252a35;
    border-radius: 10px;
    padding: 6px;
    outline: none;
}
QListWidget#settingsNav::item {
    color: #a3abb9;
    padding: 8px 10px;
    border-radius: 6px;
    margin: 1px 0;
}
QListWidget#settingsNav::item:hover:!selected {
    background: #1f242d;
    color: #e3e7ee;
}
QListWidget#settingsNav::item:selected {
    background: #262b36;
    color: #f2b75c;
}
QScrollArea#settingsScroll {
    background: transparent;
    border: none;
}
QWidget#settingsPage {
    background: transparent;
}
QLabel#pageTitle {
    color: #eef1f5;
    font-size: 16px;
    font-weight: 600;
    padding: 2px 2px 0 2px;
}
QLabel#hint {
    color: #8c94a3;
    font-size: 12px;
}

/* ── 버튼 ── */
QPushButton {
    background: #252a35;
    color: #e6eaf0;
    border: 1px solid #343b4a;
    border-radius: 7px;
    padding: 6px 14px;
    font-weight: 500;
}
QPushButton:hover {
    background: #2e3442;
    border-color: #454e62;
}
QPushButton:pressed {
    background: #21252f;
}
QPushButton:disabled {
    background: #1d2028;
    color: #5d6473;
    border-color: #272c36;
}
QPushButton[primary="true"] {
    background: #e8a33d;
    color: #14171d;
    border: 1px solid #f0b356;
    font-weight: 700;
}
QPushButton[primary="true"]:hover {
    background: #f2b250;
    border-color: #f6c473;
}
QPushButton[primary="true"]:pressed {
    background: #d6902d;
}
QPushButton[primary="true"]:disabled {
    background: #55442b;
    color: #8f8474;
    border-color: #55442b;
}

/* ── 입력 / 콤보 / 텍스트 ── */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: #20242d;
    color: #eaedf2;
    border: 1px solid #2e3442;
    border-radius: 7px;
    padding: 4px 9px;
    min-height: 22px;
    selection-background-color: #3a557a;
}
QPlainTextEdit {
    background: #1b1f27;
    color: #dce1ea;
    border: 1px solid #2a303d;
    border-radius: 8px;
    padding: 8px 10px;
    selection-background-color: #3a557a;
}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    border-color: #41495c;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: #e8a33d;
    background: #232833;
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    border: none;
    width: 24px;
}
QComboBox::down-arrow {
    image: url("__CHEVRON_URL__");
    width: 12px;
    height: 12px;
}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {
    background: transparent;
    border: none;
    width: 18px;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background: #2c3240;
    border-radius: 3px;
}
QComboBox QAbstractItemView {
    background: #1f232c;
    color: #eaedf2;
    border: 1px solid #353c4c;
    border-radius: 7px;
    padding: 4px;
    outline: none;
    selection-background-color: #2c3342;
    selection-color: #f2b75c;
}

/* ── 그룹박스 & 체크박스 ── */
QGroupBox {
    background: #1b1f27;
    border: 1px solid #282d38;
    border-radius: 10px;
    margin-top: 22px;
    padding: 14px 14px 12px 14px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    top: 2px;
    left: 4px;
    padding: 0 2px;
    color: #9ea6b5;
    font-size: 12px;
    background: transparent;
}
QCheckBox {
    spacing: 8px;
    color: #dde1e8;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #3e4657;
    background: #20242d;
}
QCheckBox::indicator:hover {
    border-color: #e8a33d;
}
QCheckBox::indicator:checked {
    background: #e8a33d;
    border-color: #e8a33d;
    image: url("__CHECK_URL__");
}

/* ── 진행 바 ── */
QProgressBar {
    background: #20242d;
    border: 1px solid #2e3442;
    border-radius: 6px;
    height: 18px;
    text-align: center;
    color: #eaedf2;
    font-size: 11.5px;
}
QProgressBar::chunk {
    background: #e8a33d;
    border-radius: 5px;
}

/* ── 사이드바 ── */
QWidget#sidebarContainer {
    background: #191c22;
}
QListWidget#sidebar {
    background: transparent;
    border: none;
    outline: none;
    padding: 2px 0;
}
QLabel#sideSection {
    color: #747d8d;
    font-size: 11px;
    font-weight: 600;
    padding-left: 4px;
}
QFrame#sideDivider {
    background: #252a35;
    max-height: 1px;
    min-height: 1px;
}
QLineEdit#sideFilter {
    background: #14171d;
    border: 1px solid #262c38;
    border-radius: 6px;
    padding: 3px 8px;
    min-height: 20px;
    font-size: 12px;
}
QLineEdit#sideFilter:focus {
    border-color: #e8a33d;
}
QToolButton#sideChip {
    background: #20242d;
    color: #8c94a3;
    border: 1px solid #2c3240;
    border-radius: 5px;
    padding: 2px 7px;
    font-size: 11.5px;
}
QToolButton#sideChip:hover {
    color: #dfe4ec;
    border-color: #3f4759;
}
QToolButton#sideChip:checked {
    background: rgba(232, 163, 61, 0.16);
    border-color: rgba(232, 163, 61, 0.42);
    color: #f2b75c;
    font-weight: 600;
}
QToolButton#sideIconBtn {
    padding: 0px;
    border-radius: 5px;
}
QPushButton#sideFooterLink {
    background: transparent;
    border: none;
    color: #747d8d;
    font-size: 11.5px;
    padding: 5px 8px;
    text-align: left;
}
QPushButton#sideFooterLink:hover {
    color: #e8a33d;
}
QSplitter::handle:horizontal {
    background: #252a35;
    width: 1px;
}
QSplitter::handle:horizontal:hover {
    background: #e8a33d;
}

/* ── 테이블 & 격자 ── */
QTableView, QTableWidget, QTreeWidget {
    background: #13151a;
    alternate-background-color: #171a21;
    border: none;
    gridline-color: transparent;
    selection-background-color: #253144;
    selection-color: #f4f6fa;
    outline: none;
}
QTreeWidget {
    border: 1px solid #282d38;
    border-radius: 8px;
}
QTreeWidget::item {
    padding: 4px 4px;
}
QTableView::item, QTableWidget::item {
    padding: 0 6px;
}
QHeaderView::section {
    background: #181b21;
    color: #8c94a3;
    border: none;
    border-bottom: 1px solid #252a35;
    padding: 7px 8px;
    font-weight: 600;
    font-size: 12px;
}
QHeaderView::section:hover {
    color: #dde1e8;
    background: #1f232b;
}
QListView#grid {
    background: #13151a;
    border: none;
    outline: none;
    padding: 8px;
}

/* ── 컨텍스트 메뉴 & 툴팁 ── */
QMenu {
    background: #1f232c;
    color: #eaedf2;
    border: 1px solid #333a49;
    border-radius: 8px;
    padding: 5px;
}
QMenu::item {
    padding: 6px 24px 6px 12px;
    border-radius: 5px;
}
QMenu::item:selected {
    background: #2c3342;
    color: #f5f7fa;
}
QMenu::item:disabled {
    color: #626a78;
}
QMenu::separator {
    height: 1px;
    background: #2e3442;
    margin: 4px 8px;
}
QToolTip {
    background: #222630;
    color: #eaedf2;
    border: 1px solid #383f50;
    border-radius: 6px;
    padding: 5px 8px;
    font-size: 12px;
}

/* ── 상태 표시줄 ── */
QStatusBar {
    background: #161920;
    color: #8c94a3;
    border-top: 1px solid #252a35;
    font-size: 12px;
    padding: 0 6px;
}
QStatusBar::item { border: none; }

/* ── 슬라이더 & 스크롤바 ── */
QSlider::groove:horizontal {
    height: 4px;
    background: #303644;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: #e8a33d;
    border-radius: 2px;
}
QSlider::add-page:horizontal {
    background: #303644;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: #f2f4f8;
    border: 1px solid #16181d;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}
QSlider::handle:horizontal:hover {
    background: #ffffff;
    border-color: #e8a33d;
}
QScrollBar:vertical {
    background: transparent;
    width: 9px;
    margin: 2px 1px;
}
QScrollBar::handle:vertical {
    background: rgba(140, 148, 163, 0.28);
    border-radius: 4px;
    min-height: 32px;
}
QScrollBar::handle:vertical:hover {
    background: rgba(140, 148, 163, 0.50);
}
QScrollBar::add-line, QScrollBar::sub-line,
QScrollBar::add-page, QScrollBar::sub-page {
    background: transparent;
    height: 0;
    width: 0;
}
QScrollBar:horizontal {
    background: transparent;
    height: 9px;
    margin: 1px 2px;
}
QScrollBar::handle:horizontal {
    background: rgba(140, 148, 163, 0.28);
    border-radius: 4px;
    min-width: 32px;
}
QScrollBar::handle:horizontal:hover {
    background: rgba(140, 148, 163, 0.50);
}

/* ── 리더 바 & 배지 ── */
QFrame#readerTop {
    background: #171a21;
    border-bottom: 1px solid #262b36;
}
QFrame#readerBottom {
    background: #171a21;
    border-top: 1px solid #262b36;
}
QLabel#pagePill {
    background: #222630;
    color: #e6eaf0;
    border: 1px solid #303645;
    border-radius: 6px;
    padding: 3px 10px;
    font-weight: 600;
    font-size: 12px;
}
QLabel#pagePill:hover {
    border-color: #e8a33d;
    color: #f3bc65;
}
QLabel#methodBadge {
    background: rgba(255, 255, 255, 0.05);
    color: #9ba3b2;
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 11.5px;
}
QLabel#toast {
    background: rgba(18, 20, 26, 232);
    color: #f2f4f8;
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 10px;
    padding: 10px 18px;
    font-weight: 500;
}
QLabel#emptyTitle {
    color: #d6dbe4;
    font-size: 16px;
    font-weight: 600;
}
QLabel#empty {
    color: #8c94a3;
    font-size: 13.5px;
}

/* ── 플레이리스트 컨텍스트 바 & 태그 칩 ── */
QFrame#playlistBar {
    background: #1a1e26;
    border-bottom: 1px solid #262b36;
}
QPushButton[tagChip="true"] {
    background: #222630;
    color: #b8c0ce;
    border: 1px solid #323948;
    border-radius: 13px;
    padding: 4px 12px;
    font-size: 12.5px;
    font-weight: 500;
}
QPushButton[tagChip="true"]:hover {
    background: #2b313e;
    border-color: #464f64;
    color: #edf0f5;
}
QPushButton[tagChip="true"][chipState="all"] {
    background: rgba(232, 163, 61, 0.18);
    color: #f4be66;
    border: 1px solid rgba(232, 163, 61, 0.58);
    font-weight: 600;
}
QPushButton[tagChip="true"][chipState="some"] {
    background: rgba(232, 163, 61, 0.08);
    color: #d6b681;
    border: 1px dashed rgba(232, 163, 61, 0.45);
}
"""


def apply_dark_titlebar(widget) -> None:
    """Windows 10/11 에서 창 제목 표시줄을 다크 모드로 전환."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        val = ctypes.c_int(1)
        dwm = ctypes.windll.dwmapi
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 20H1+/Win11), 19 = 구버전 Win10
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val)) != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


def apply(app: QApplication):
    app.setStyle("Fusion")
    if sys.platform == "win32":
        f = QFont("Malgun Gothic")
        f.setPixelSize(13)
        app.setFont(f)
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, BG)
    p.setColor(QPalette.ColorRole.WindowText, TEXT)
    p.setColor(QPalette.ColorRole.Base, PANEL)
    p.setColor(QPalette.ColorRole.AlternateBase, CARD)
    p.setColor(QPalette.ColorRole.Text, TEXT)
    p.setColor(QPalette.ColorRole.Button, PANEL)
    p.setColor(QPalette.ColorRole.ButtonText, TEXT)
    p.setColor(QPalette.ColorRole.Highlight, QColor("#2f4666"))
    p.setColor(QPalette.ColorRole.HighlightedText, TEXT)
    p.setColor(QPalette.ColorRole.ToolTipBase, CARD)
    p.setColor(QPalette.ColorRole.ToolTipText, TEXT)
    p.setColor(QPalette.ColorRole.PlaceholderText, SUBTEXT)
    app.setPalette(p)
    check_url = icons._asset_path("check.png").as_posix()
    chevron_url = icons._asset_path("chevron_down.png").as_posix()
    app.setStyleSheet(STYLE.replace("__CHECK_URL__", check_url).replace("__CHEVRON_URL__", chevron_url))
