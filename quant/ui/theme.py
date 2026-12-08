"""终端配色与全局样式。"""
from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QFont, QFontDatabase, QPalette
from PyQt5.QtWidgets import QApplication

COL = {
    "bg": "#0A0E15",
    "bg_alt": "#0C121B",
    "sidebar": "#0B1018",
    "card": "#111823",
    "card_hi": "#151E2B",
    "border": "#1C2735",
    "border_hi": "#27364A",
    "text": "#E8EEF7",
    "text2": "#98A7BC",
    "text3": "#5E6D84",
    "accent": "#3D7DFF",
    "accent_dim": "#1E3A6E",
    "cyan": "#2ED3B7",
    "up": "#F6465D",
    "down": "#0ECB81",
    "warn": "#F0B90B",
    "danger": "#FF4D4F",
    "purple": "#A78BFA",
    "orange": "#FF9F45",
}

FONT_UI = "Microsoft YaHei UI"
FONT_NUM = "Consolas"

QSS = """
QWidget {
    background: transparent;
    color: #E8EEF7;
    font-family: "Microsoft YaHei UI";
    font-size: 13px;
}
QWidget#root { background: #0A0E15; }
QWidget#sidebar { background: #0B1018; border-right: 1px solid #151E2B; }
QWidget#header { background: #0C121B; border-bottom: 1px solid #17202D; }
QWidget#statusbar { background: #0B1018; border-top: 1px solid #17202D; }
QFrame#card {
    background: #111823;
    border: 1px solid #1C2735;
    border-radius: 10px;
}
QFrame#cardHi { background: #151E2B; border: 1px solid #27364A; border-radius: 10px; }
QFrame#hline { background: #1C2735; max-height: 1px; border: none; }

QLabel { background: transparent; }
QLabel#h1 { font-size: 20px; font-weight: 600; color: #E8EEF7; }
QLabel#h2 { font-size: 15px; font-weight: 600; color: #E8EEF7; }
QLabel#h3 { font-size: 13px; font-weight: 600; color: #C7D3E4; }
QLabel#dim { color: #5E6D84; font-size: 12px; }
QLabel#sub { color: #98A7BC; font-size: 12px; }
QLabel#kpi { font-family: "Consolas"; font-size: 24px; font-weight: 700; }
QLabel#mono { font-family: "Consolas"; }
QLabel#tag {
    background: #151E2B; border: 1px solid #27364A; border-radius: 9px;
    padding: 2px 9px; color: #98A7BC; font-size: 11px;
}
QLabel#chip {
    background: #141D2A; border: 1px solid #243244; border-radius: 7px;
    padding: 4px 10px; font-size: 12px; color: #E8EEF7;
}

QPushButton {
    background: #151E2B; border: 1px solid #27364A; border-radius: 7px;
    padding: 7px 14px; color: #C7D3E4; font-size: 13px;
}
QPushButton:hover { background: #1B2636; border-color: #35485F; color: #FFFFFF; }
QPushButton:pressed { background: #101823; }
QPushButton:disabled { color: #4A5768; border-color: #1C2735; background: #101720; }
QPushButton#primary {
    background: #2F6BFF; border: 1px solid #2F6BFF; color: #FFFFFF; font-weight: 600;
}
QPushButton#primary:hover { background: #4A82FF; border-color: #4A82FF; }
QPushButton#primary:disabled { background: #1E3A6E; border-color: #1E3A6E; color: #93A7C6; }
QPushButton#danger { background: #3A1520; border: 1px solid #5E2130; color: #FF8A8A; }
QPushButton#danger:hover { background: #4A1A28; }
QPushButton#ghost { background: transparent; border: 1px solid #27364A; }
QPushButton#nav {
    text-align: left; padding: 9px 14px; border: none; border-radius: 8px;
    color: #98A7BC; font-size: 13px; background: transparent;
}
QPushButton#nav:hover { background: #111A26; color: #E8EEF7; }
QPushButton#nav:checked {
    background: #16233A; color: #FFFFFF; font-weight: 600;
    border-left: 2px solid #3D7DFF;
}
QPushButton#seg {
    border: none; background: transparent; color: #7C8BA1;
    padding: 5px 12px; border-radius: 6px; font-size: 12px;
}
QPushButton#seg:checked { background: #1B2636; color: #FFFFFF; font-weight: 600; }

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit {
    background: #0D141E; border: 1px solid #243244; border-radius: 6px;
    padding: 6px 9px; color: #E8EEF7; selection-background-color: #2F6BFF;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus {
    border-color: #3D7DFF;
}
QComboBox::drop-down { border: none; width: 18px; }
QComboBox QAbstractItemView {
    background: #131C29; border: 1px solid #27364A; selection-background-color: #1E3A6E;
    color: #E8EEF7; outline: none;
}
QCheckBox { color: #C7D3E4; spacing: 8px; }
QCheckBox::indicator {
    width: 15px; height: 15px; border-radius: 4px;
    border: 1px solid #35485F; background: #0D141E;
}
QCheckBox::indicator:checked { background: #3D7DFF; border-color: #3D7DFF; }

QTableWidget, QTableView {
    background: transparent; border: none; gridline-color: transparent;
    selection-background-color: #17243A; selection-color: #FFFFFF;
    alternate-background-color: #0E1520;
}
QTableWidget::item, QTableView::item { padding: 0px; border: none; }
QHeaderView::section {
    background: transparent; color: #66758C; border: none;
    border-bottom: 1px solid #1C2735; padding: 7px 8px; font-size: 11px;
    font-weight: 600;
}
QTableCornerButton::section { background: transparent; border: none; }

QScrollBar:vertical { background: transparent; width: 9px; margin: 2px; }
QScrollBar::handle:vertical { background: #253347; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #33465F; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 9px; margin: 2px; }
QScrollBar::handle:horizontal { background: #253347; border-radius: 4px; min-width: 30px; }

QPlainTextEdit, QTextEdit {
    background: #0A0F17; border: 1px solid #1C2735; border-radius: 8px;
    color: #B9C6D8; font-family: "Consolas"; font-size: 12px;
    selection-background-color: #2F6BFF;
}
QProgressBar {
    background: #101822; border: none; border-radius: 3px; height: 6px;
    text-align: center; color: transparent;
}
QProgressBar::chunk { background: #3D7DFF; border-radius: 3px; }

QToolTip {
    background: #151E2B; color: #E8EEF7; border: 1px solid #27364A; padding: 5px;
}
QMenu { background: #131C29; border: 1px solid #27364A; }
QMenu::item:selected { background: #1E3A6E; }
QSplitter::handle { background: transparent; }
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(COL["bg"]))
    pal.setColor(QPalette.WindowText, QColor(COL["text"]))
    pal.setColor(QPalette.Base, QColor(COL["bg_alt"]))
    pal.setColor(QPalette.AlternateBase, QColor(COL["card"]))
    pal.setColor(QPalette.Text, QColor(COL["text"]))
    pal.setColor(QPalette.Button, QColor(COL["card"]))
    pal.setColor(QPalette.ButtonText, QColor(COL["text"]))
    pal.setColor(QPalette.Highlight, QColor(COL["accent"]))
    pal.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ToolTipBase, QColor(COL["card_hi"]))
    pal.setColor(QPalette.ToolTipText, QColor(COL["text"]))
    app.setPalette(pal)
    app.setStyleSheet(QSS)
    f = QFont(FONT_UI, 9)
    app.setFont(f)


def num_font(size: int = 11, bold: bool = False) -> QFont:
    f = QFont(FONT_NUM, size)
    f.setBold(bold)
    return f


def ui_font(px: int = 12, bold: bool = False, mono: bool = False) -> QFont:
    """按像素设字号：Windows 150% 缩放下 pt 会被放大 1.5 倍，表格里容易挤爆。"""
    f = QFont(FONT_NUM if mono else FONT_UI)
    f.setPixelSize(px)
    f.setBold(bold)
    return f


def color_for(value: float, neutral_zero: bool = True) -> str:
    if value > 0:
        return COL["up"]
    if value < 0:
        return COL["down"]
    return COL["text2"] if neutral_zero else COL["text"]
