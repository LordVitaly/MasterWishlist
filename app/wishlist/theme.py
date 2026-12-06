"""Shared desktop theme, independent of the Windows accent and color scheme."""
from __future__ import annotations

import os
from pathlib import Path
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication


COLORS = {
    'window': '#191d23',
    'base': '#20252c',
    'alternate': '#232830',
    'panel': '#252b34',
    'border': '#343d49',
    'text': '#d7dde6',
    'muted': '#a0abba',
    'disabled': '#818c9b',
    'selection': '#36485f',
    'accent': '#9bb6d6',
    'owned': '#a6c6b5',
}


STYLESHEET = """
QWidget { color: #d7dde6; }
QWidget:disabled { color: #818c9b; }
QMainWindow, QDialog { background: #191d23; }
QLabel { background: transparent; }
QLabel#brandTitle { font-size: 18px; font-weight: 600; }
QLabel#pageTitle { font-size: 19px; font-weight: 600; }
QLabel#sectionLabel { color: #a0abba; font-size: 12px; font-weight: 600; }
QLabel#quietNote, QLabel#visibleCount, QLabel#statsLabel { color: #a0abba; }
QLabel#quietNote { font-size: 12px; }
QWidget#sidebar { background: #20252c; border-radius: 10px; }
QWidget#tablePanel { background: #20252c; border: 1px solid #303844; border-radius: 10px; }
QPushButton, QToolButton {
    background: #2a313b; border: 1px solid #3a4553; border-radius: 6px;
    padding: 6px 12px; min-height: 20px;
}
QPushButton:hover, QToolButton:hover { background: #343e4c; border-color: #536379; }
QPushButton:pressed, QToolButton:pressed { background: #36485f; }
QPushButton:focus, QToolButton:focus { border-color: #9bb6d6; }
QPushButton:checked { background: #36485f; border-color: #718cab; color: #eef2f7; }
QPushButton#primaryButton { background: #435e7c; border-color: #587594; color: #eef2f7; }
QPushButton#primaryButton:hover { background: #506e8e; border-color: #8aa6c6; }
QPushButton#primaryButton:focus { border-color: #b0c8e3; }
QPushButton#quietButton, QToolButton#quietButton { background: transparent; border-color: #343d49; }
QPushButton#quietButton:hover, QToolButton#quietButton:hover { background: #2a333f; }
QPushButton:disabled, QToolButton:disabled, QPushButton#primaryButton:disabled {
    background: #252b34; border-color: #303844; color: #818c9b;
}
QToolButton { padding-right: 22px; }
QToolButton::menu-indicator { subcontrol-position: right center; right: 8px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit {
    background: #252b34; border: 1px solid #3a4553; border-radius: 5px;
    padding: 5px 8px; min-height: 20px; selection-background-color: #36485f;
}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover { border-color: #536379; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {
    border-color: #9bb6d6;
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled { background: #22272f; border-color: #303844; }
QLineEdit#searchField { background: #20252c; padding: 8px 12px; }
QComboBox { padding-right: 24px; }
QComboBox::drop-down { width: 23px; border: none; }
QComboBox::down-arrow { image: url("@icons/chevron-down.svg"); width: 12px; height: 12px; }
QSpinBox, QDoubleSpinBox, QDateEdit { padding-right: 20px; }
QSpinBox::up-button, QDoubleSpinBox::up-button, QDateEdit::up-button {
    subcontrol-origin: border; subcontrol-position: top right; width: 20px; border: none;
}
QSpinBox::down-button, QDoubleSpinBox::down-button, QDateEdit::down-button {
    subcontrol-origin: border; subcontrol-position: bottom right; width: 20px; border: none;
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow, QDateEdit::up-arrow { image: url("@icons/chevron-up.svg"); width: 12px; height: 12px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow, QDateEdit::down-arrow { image: url("@icons/chevron-down.svg"); width: 12px; height: 12px; }
QComboBox QAbstractItemView { background: #252b34; selection-background-color: #36485f; padding: 4px; }
QPlainTextEdit, QTextEdit, QTextBrowser {
    background: #20252c; border: 1px solid #343d49; border-radius: 6px;
    padding: 8px; selection-background-color: #36485f;
}
QAbstractItemView {
    background: #20252c; alternate-background-color: #232830;
    selection-background-color: #36485f; selection-color: #eef2f7;
    border: 1px solid #343d49; outline: 0;
}
QTableView#collectionTable { border: none; }
QTableView::item { padding: 0px 8px; border: none; }
QTableView::item:hover { background: #2d3744; }
QTableView::item:selected { background: #36485f; color: #eef2f7; }
QTableView::item:focus { border: 1px solid #9bb6d6; }
QHeaderView { background: #252b34; }
QHeaderView::section {
    background: #252b34; color: #aeb9c8; border: none;
    border-bottom: 1px solid #3a4553; padding: 9px 8px; font-weight: 500;
}
QHeaderView::section:hover { background: #303b49; color: #d7dde6; }
QTableCornerButton::section { background: #252b34; border: none; }
QListWidget#navigation { background: transparent; border: none; }
QListWidget#navigation::item { padding: 6px 10px; border-left: 3px solid transparent; border-radius: 4px; }
QListWidget#navigation::item:hover { background: #2a333f; }
QListWidget#navigation::item:selected { background: #303e51; border-left-color: #9bb6d6; color: #eef2f7; }
QListWidget#navigation::item:focus { border: 1px solid #9bb6d6; border-left-width: 3px; }
QGroupBox {
    background: #20252c; border: 1px solid #343d49; border-radius: 8px;
    margin-top: 12px; padding: 14px 12px 10px; font-weight: 600;
}
QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0px 6px; color: #aeb9c8; }
QGroupBox QWidget { font-weight: normal; }
QCheckBox, QRadioButton { spacing: 8px; background: transparent; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 14px; height: 14px; background: #252b34; border: 1px solid #697b91; border-radius: 3px;
}
QRadioButton::indicator { border-radius: 8px; }
QCheckBox::indicator:checked { background: #435e7c; border-color: #9bb6d6; image: url("@icons/check.svg"); }
QRadioButton::indicator:checked { background: #435e7c; border-color: #9bb6d6; image: url("@icons/radio.svg"); }
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: #c3d4e9; }
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled { border-color: #465366; background: #252b34; }
QCheckBox:focus, QRadioButton:focus { color: #b9d1ec; }
QTabWidget::pane { background: #20252c; border: 1px solid #343d49; border-radius: 6px; }
QTabBar::tab { background: #252b34; color: #a0abba; padding: 9px 14px; border-bottom: 2px solid transparent; }
QTabBar::tab:selected { background: #303b49; color: #eef2f7; border-bottom-color: #9bb6d6; }
QTabBar::tab:hover { background: #303b49; }
QMenu { background: #252b34; border: 1px solid #465366; padding: 6px; }
QMenu::item { padding: 8px 24px 8px 12px; border-radius: 4px; }
QMenu::item:selected { background: #36485f; }
QMenu::item:disabled { color: #818c9b; }
QMenu::separator { height: 1px; background: #3a4553; margin: 5px 8px; }
QToolTip { background: #2c3541; color: #e0e6ee; border: 1px solid #536379; padding: 6px; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: #20252c; width: 10px; margin: 2px; }
QScrollBar:horizontal { background: #20252c; height: 10px; margin: 2px; }
QScrollBar::handle { background: #495565; border-radius: 3px; min-width: 28px; min-height: 28px; }
QScrollBar::handle:hover { background: #697b91; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QSplitter::handle { background: #191d23; }
QStatusBar { background: #191d23; color: #a0abba; font-size: 12px; }
QStatusBar::item { border: none; }
QProgressBar { background: #252b34; border: 1px solid #3a4553; border-radius: 5px; text-align: center; }
QProgressBar::chunk { background: #526f90; border-radius: 4px; }
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle('Fusion')
    font = QFont('Segoe UI' if os.name == 'nt' else 'Sans Serif', 10)
    if os.name == 'nt':
        font.setFamilies(['Segoe UI', 'Yu Gothic', 'MS Gothic'])
    app.setFont(font)
    palette = QPalette()
    roles = {
        'Window': 'window', 'WindowText': 'text', 'Base': 'base',
        'AlternateBase': 'alternate', 'Text': 'text', 'Button': 'panel',
        'ButtonText': 'text', 'ToolTipBase': 'panel', 'ToolTipText': 'text',
        'Highlight': 'selection', 'HighlightedText': 'text', 'Accent': 'accent',
        'Link': 'accent', 'LinkVisited': 'accent', 'PlaceholderText': 'muted',
        'Light': 'border', 'Midlight': 'panel', 'Mid': 'border',
        'Dark': 'window', 'Shadow': 'window', 'BrightText': 'text',
    }
    # Set inactive colors too: switching to a dialog must not restore the OS accent.
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive, QPalette.ColorGroup.Disabled):
        for role, color in roles.items():
            palette.setColor(group, getattr(QPalette.ColorRole, role), QColor(COLORS[color]))
    for role in ('WindowText', 'Text', 'ButtonText', 'PlaceholderText'):
        palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor(COLORS['disabled']))
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET.replace('@icons', (Path(__file__).parent / 'icons').as_posix()))
