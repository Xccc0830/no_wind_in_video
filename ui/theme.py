from __future__ import annotations

DARK_WORKSTATION_QSS = """
QMainWindow, QWidget#RootWindow, QDialog {
    background-color: #0D1117;
    color: #E6EDF3;
    font-family: "Microsoft JhengHei UI", "Segoe UI", "Noto Sans CJK TC", sans-serif;
    font-size: 13px;
}

QFrame#TopBar, QFrame#MonitorDock {
    background-color: #131922;
    border: 1px solid #222C3A;
    border-radius: 10px;
}

QFrame#TunerPanel {
    background-color: #141B26;
    border: 1px solid #263345;
    border-radius: 10px;
}

QFrame#DropZone {
    background-color: #111822;
    border: 2px dashed #2E3D52;
    border-radius: 12px;
}

QFrame#DropZone[dragActive="true"] {
    background-color: #132524;
    border: 2px dashed #10B981;
}

QFrame#JobCard {
    background-color: #151C27;
    border: 1px solid #243041;
    border-radius: 10px;
}

QFrame#JobCard:hover {
    border: 1px solid #354760;
}

QLabel#BrandTitle {
    color: #F0F6FC;
    font-size: 18px;
    font-weight: 700;
    letter-spacing: 0.4px;
}

QLabel#BrandSub {
    color: #7D8B9D;
    font-size: 12px;
}

QLabel#EngineBadge {
    background-color: #162436;
    color: #38BDF8;
    border: 1px solid #254566;
    border-radius: 12px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
}

QLabel#EngineBadge[aiActive="true"] {
    background-color: #102B24;
    color: #34D399;
    border: 1px solid #1C5B49;
}

QLabel#SlotBadge {
    background-color: #1B2432;
    color: #A5B4C7;
    border: 1px solid #2B374A;
    border-radius: 12px;
    padding: 3px 10px;
    font-size: 12px;
}

QLabel#ReportLabel {
    color: #8BE0C3;
    font-size: 12px;
}

QLabel#ErrorLabel {
    color: #F87171;
    font-size: 12px;
}

QPushButton {
    background-color: #1D2634;
    color: #DCE5F0;
    border: 1px solid #2D3A4E;
    border-radius: 7px;
    padding: 6px 12px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #253143;
    border-color: #3D4F69;
}

QPushButton:pressed {
    background-color: #161E29;
}

QPushButton:disabled {
    background-color: #141A23;
    color: #556274;
    border-color: #1F2835;
}

QPushButton#PrimaryBtn {
    background-color: #10B981;
    color: #062118;
    border: 1px solid #14D193;
    font-weight: 700;
}

QPushButton#PrimaryBtn:hover {
    background-color: #20CA91;
}

QPushButton#PrimaryBtn:disabled {
    background-color: #17362C;
    color: #4D7C6B;
    border-color: #1E4739;
}

QPushButton#DangerBtn {
    background-color: #2A181C;
    color: #FCA5A5;
    border: 1px solid #5B2830;
}

QPushButton#DangerBtn:hover {
    background-color: #3B2026;
}

QPushButton#SegmentBtn {
    background-color: #161E29;
    color: #96A5B8;
    border: 1px solid #273244;
    border-radius: 6px;
    padding: 5px 12px;
}

QPushButton#SegmentBtn:checked {
    background-color: #10B981;
    color: #052017;
    border-color: #20CA91;
    font-weight: 700;
}

QPushButton#ABBtn {
    background-color: #161E29;
    color: #9FB0C4;
    border: 1px solid #2A374B;
    padding: 5px 14px;
}

QPushButton#ABBtn:checked {
    background-color: #0284C7;
    color: #F0F9FF;
    border-color: #38BDF8;
    font-weight: 700;
}

QPushButton#LicenseBadgeBtn {
    background-color: #241D12;
    color: #FBBF24;
    border: 1px solid #6B4D1E;
    border-radius: 12px;
    padding: 3px 11px;
    font-size: 12px;
    font-weight: 700;
}

QPushButton#LicenseBadgeBtn[proActive="true"] {
    background-color: #102B24;
    color: #34D399;
    border: 1px solid #1C5B49;
}

QPushButton#UpdateBadgeBtn {
    background-color: #13283B;
    color: #38BDF8;
    border: 1px solid #0284C7;
    border-radius: 12px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 700;
}

QPushButton#UpdateBadgeBtn:hover {
    background-color: #183652;
}

QCheckBox {
    spacing: 6px;
    color: #CBD5E1;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #37475E;
    background-color: #0F151E;
}

QCheckBox::indicator:checked {
    background-color: #10B981;
    border-color: #10B981;
}

QLineEdit, QTextEdit, QPlainTextEdit {
    background-color: #0F151E;
    color: #E6EDF3;
    border: 1px solid #2C394D;
    border-radius: 6px;
    padding: 6px 8px;
}

QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {
    border-color: #10B981;
}

QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: #0F151E;
    color: #E6EDF3;
    border: 1px solid #2C394D;
    border-radius: 6px;
    padding: 4px 8px;
    min-height: 24px;
}

QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    border-color: #3F5370;
}

QSlider::groove:horizontal {
    height: 6px;
    background-color: #0E141C;
    border: 1px solid #263345;
    border-radius: 3px;
}

QSlider::sub-page:horizontal {
    background-color: #10B981;
    border-radius: 3px;
}

QSlider::handle:horizontal {
    background-color: #E6EDF3;
    border: 2px solid #10B981;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 8px;
}

QProgressBar {
    background-color: #0E141D;
    border: 1px solid #243041;
    border-radius: 5px;
    height: 10px;
    text-align: center;
    color: transparent;
}

QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0EA5E9, stop:1 #10B981);
    border-radius: 4px;
}

QScrollArea {
    background-color: transparent;
    border: none;
}

QScrollBar:vertical {
    background-color: #0D1117;
    width: 8px;
    margin: 0px;
}

QScrollBar::handle:vertical {
    background-color: #2A3648;
    border-radius: 4px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background-color: #3B4C66;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""
