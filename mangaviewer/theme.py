"""어두운 테마."""
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

ACCENT = QColor("#e8a33d")      # 즐겨찾기·강조색
BG = QColor("#16181c")
PANEL = QColor("#1e2127")
CARD = QColor("#262a31")
TEXT = QColor("#e6e6e6")
SUBTEXT = QColor("#9aa0a8")

STYLE = """
QWidget { font-size: 13px; }
QToolBar { background: #1e2127; border: none; padding: 4px; spacing: 6px; }
QToolButton { padding: 4px 8px; border-radius: 6px; }
QToolButton:hover { background: #2c3038; }
QToolButton:checked { background: #3a3f49; color: #e8a33d; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: #262a31; border: 1px solid #333842; border-radius: 6px; padding: 4px 8px;
}
QListWidget#sidebar { background: #1e2127; border: none; outline: none; padding-top: 6px; }
QListWidget#sidebar::item { padding: 6px 14px; border-radius: 6px; margin: 1px 6px; }
QListWidget#sidebar::item:selected { background: #2f343d; color: #e8a33d; }
QTableView { background: #16181c; alternate-background-color: #1b1e23; border: none;
             gridline-color: transparent; selection-background-color: #2f3a4a; }
QHeaderView::section { background: #1e2127; color: #9aa0a8; border: none; padding: 6px; }
QListView#grid { background: #16181c; border: none; }
QStatusBar { background: #1e2127; color: #9aa0a8; }
QSlider::groove:horizontal { height: 4px; background: #3a3f49; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #e8a33d; border-radius: 2px; }
QSlider::add-page:horizontal { background: #3a3f49; border-radius: 2px; }
QSlider::handle:horizontal { background: #f0f0f0; width: 14px; margin: -6px 0; border-radius: 7px; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: #3a3f49; border-radius: 5px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; }
QScrollBar::handle:horizontal { background: #3a3f49; border-radius: 5px; min-width: 30px; }
QLabel#toast { background: rgba(20,20,20,220); color: #f0f0f0; border-radius: 8px; padding: 10px 16px; }
QTabWidget#mainTabs::pane { border: none; }
QTabWidget#mainTabs > QTabBar { background: #121417; }
QTabWidget#mainTabs > QTabBar::tab { background: #121417; color: #9aa0a8; padding: 8px 22px;
    border: none; border-bottom: 2px solid transparent; font-size: 14px; }
QTabWidget#mainTabs > QTabBar::tab:selected { color: #f0f0f0; border-bottom: 2px solid #e8a33d; }
QTabWidget#mainTabs > QTabBar::tab:hover { color: #e6e6e6; }
QLabel#empty { color: #9aa0a8; font-size: 15px; }
"""


def apply(app: QApplication):
    app.setStyle("Fusion")
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, BG)
    p.setColor(QPalette.ColorRole.WindowText, TEXT)
    p.setColor(QPalette.ColorRole.Base, PANEL)
    p.setColor(QPalette.ColorRole.AlternateBase, CARD)
    p.setColor(QPalette.ColorRole.Text, TEXT)
    p.setColor(QPalette.ColorRole.Button, PANEL)
    p.setColor(QPalette.ColorRole.ButtonText, TEXT)
    p.setColor(QPalette.ColorRole.Highlight, QColor("#3b5577"))
    p.setColor(QPalette.ColorRole.HighlightedText, TEXT)
    p.setColor(QPalette.ColorRole.ToolTipBase, PANEL)
    p.setColor(QPalette.ColorRole.ToolTipText, TEXT)
    p.setColor(QPalette.ColorRole.PlaceholderText, SUBTEXT)
    app.setPalette(p)
    app.setStyleSheet(STYLE)
