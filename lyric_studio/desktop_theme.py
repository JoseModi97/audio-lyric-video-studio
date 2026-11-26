"""Shared colors for the native controls and painted studio tracks."""

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtGui import QColor, QPalette


@dataclass(frozen=True)
class StudioPalette:
    shell: str
    panel: str
    track: str
    field: str
    rule: str
    ink: str
    muted: str
    accent: str
    accent_ink: str
    active: str
    selected: str
    waveform: str
    warning: str


DEFAULT_THEME = "Dark"
ASSETS = Path(__file__).resolve().with_name("assets").as_posix()

PALETTES = {
    "Dark": StudioPalette(
        "#13121a", "#1d1a28", "#100e17", "#252033", "#352c49", "#f7f3ff", "#bdb4cd",
        "#bda7ff", "#211437", "#32264c", "#2b233c", "#9778eb", "#f6bc78",
    ),
    "Light": StudioPalette(
        "#f5f1fc", "#ffffff", "#f0eaf9", "#f8f4fe", "#d9cdec", "#251838", "#625475",
        "#5939c6", "#ffffff", "#e9dfff", "#efe7f9", "#7859c4", "#795020",
    ),
}


def qt_palette(studio: StudioPalette) -> QPalette:
    """Theme standard Qt controls alongside Studio's custom-painted widgets."""
    role = QPalette.ColorRole
    palette = QPalette()
    for color_role, color in {
        role.Window: studio.shell,
        role.WindowText: studio.ink,
        role.Base: studio.track,
        role.AlternateBase: studio.panel,
        role.Text: studio.ink,
        role.Button: studio.field,
        role.ButtonText: studio.ink,
        role.PlaceholderText: studio.muted,
        role.Highlight: studio.accent,
        role.HighlightedText: studio.accent_ink,
        role.ToolTipBase: studio.panel,
        role.ToolTipText: studio.ink,
        role.Link: studio.accent,
        role.LinkVisited: studio.muted,
        role.BrightText: studio.accent_ink,
        role.Light: studio.selected,
        role.Midlight: studio.rule,
        role.Mid: studio.field,
        role.Dark: studio.track,
        role.Shadow: studio.track,
    }.items():
        palette.setColor(color_role, QColor(color))
    for color_role in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, color_role, QColor(studio.muted))
    return palette


def stylesheet(palette: StudioPalette, scale: int) -> str:
    p = palette

    def scaled(size):
        return round(size * scale / 100)

    return f"""
        QMainWindow, QDialog, QWidget#workspace, QWidget#home {{ background: {p.shell}; }}
        QWidget {{ color: {p.ink}; }}
        QMenuBar, QMenu, QStatusBar, QToolTip {{ background: {p.shell}; color: {p.ink}; }}
        QMenuBar::item {{ padding: 4px 8px; }}
        QMenu {{ border: 1px solid {p.rule}; }}
        QMenu::item:selected, QMenuBar::item:selected {{ background: {p.selected}; }}
        QStatusBar {{ border-top: 1px solid {p.rule}; color: {p.muted}; }}
        QWidget#header {{ background: {p.panel}; border-bottom: 1px solid {p.rule}; }}
        QFrame#section, QFrame#recentCard {{ background: {p.panel}; border: 1px solid {p.rule}; border-radius: 12px; }}
        QFrame#rule {{ border: 0; background: {p.rule}; }}
        QLabel#heading {{ font-size: {scaled(16)}pt; font-weight: 700; }}
        QLabel#brand {{ font-size: {scaled(12)}pt; font-weight: 700; }}
        QLabel#homeTitle {{ font-size: {scaled(46)}pt; font-weight: 750; }}
        QLabel#homeDescription {{ font-size: {scaled(13)}pt; color: {p.muted}; }}
        QLabel#sectionTitle {{ font-size: {scaled(12)}pt; font-weight: 700; }}
        QLabel#inspectorTitle {{ font-size: {scaled(10)}pt; font-weight: 650; }}
        QLabel#recentName {{ font-size: {scaled(11)}pt; font-weight: 650; }}
        QLabel#cueAlignment {{ color: {p.accent}; }}
        QLabel#muted, QLabel#sourceInfo {{ color: {p.muted}; }}
        QLabel#mark {{ background: {p.active}; color: {p.accent}; border-radius: 8px; font-size: {scaled(11)}pt; font-weight: 700; }}
        QLabel#timeDisplay {{ font: 650 {scaled(12)}pt "Consolas"; color: {p.ink}; }}
        QLabel#previewTime {{ font: {scaled(10)}pt "Consolas"; color: {p.accent}; }}
        QLabel#saveIndicator {{ color: {p.muted}; }}
        QLabel#saveIndicator[dirty="false"] {{ color: {p.accent}; }}
        QPushButton, QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
            color: {p.ink}; background: {p.field}; border: 1px solid {p.rule}; border-radius: 7px;
            padding: 5px 10px; min-height: 20px;
        }}
        QPushButton:hover, QComboBox:enabled:hover {{ background: {p.selected}; }}
        QPushButton:pressed, QPushButton:checked {{ background: {p.active}; border-color: {p.accent}; }}
        QPushButton:focus, QComboBox:focus, QComboBox:on, QLineEdit:focus, QPlainTextEdit:focus,
        QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {p.accent}; }}
        QPushButton:disabled {{ color: {p.muted}; background: {p.panel}; }}
        QPushButton::menu-indicator {{
            image: url("{ASSETS}/chevron-down.svg"); width: {scaled(12)}px; height: {scaled(8)}px;
            subcontrol-origin: padding; subcontrol-position: right center;
        }}
        QPushButton::menu-indicator:disabled {{ image: url("{ASSETS}/chevron-down-muted.svg"); }}
        QComboBox, QSpinBox, QDoubleSpinBox {{
            min-height: {scaled(20)}px;
            padding: {scaled(5)}px {scaled(32)}px {scaled(5)}px {scaled(10)}px;
        }}
        QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{ color: {p.muted}; background: {p.shell}; }}
        QComboBox::drop-down, QSpinBox::up-button, QSpinBox::down-button,
        QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
            subcontrol-origin: padding; subcontrol-position: top right;
            background: transparent; border: none; width: {scaled(27)}px;
        }}
        QComboBox::down-arrow {{ image: url("{ASSETS}/chevron-down.svg"); width: {scaled(12)}px; height: {scaled(8)}px; }}
        QComboBox::down-arrow:disabled {{ image: url("{ASSETS}/chevron-down-muted.svg"); }}
        QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
            height: {scaled(15)}px; border-radius: 5px;
        }}
        QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; }}
        QSpinBox::up-button:hover:!off, QSpinBox::down-button:hover:!off,
        QDoubleSpinBox::up-button:hover:!off, QDoubleSpinBox::down-button:hover:!off {{ background: {p.selected}; }}
        QSpinBox::up-button:pressed, QSpinBox::down-button:pressed,
        QDoubleSpinBox::up-button:pressed, QDoubleSpinBox::down-button:pressed {{ background: {p.active}; }}
        QSpinBox::up-arrow, QSpinBox::down-arrow, QDoubleSpinBox::up-arrow, QDoubleSpinBox::down-arrow {{
            width: {scaled(9)}px; height: {scaled(6)}px;
        }}
        QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url("{ASSETS}/chevron-up.svg"); }}
        QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url("{ASSETS}/chevron-down.svg"); }}
        QSpinBox::up-arrow:disabled, QSpinBox::up-arrow:off,
        QDoubleSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:off {{ image: url("{ASSETS}/chevron-up-muted.svg"); }}
        QSpinBox::down-arrow:disabled, QSpinBox::down-arrow:off,
        QDoubleSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:off {{ image: url("{ASSETS}/chevron-down-muted.svg"); }}
        QPushButton#primary, QPushButton#homePrimary {{
            background: {p.accent}; color: {p.accent_ink}; border-color: {p.accent}; font-weight: 700;
        }}
        QPushButton#primary:focus, QPushButton#homePrimary:focus {{ border-color: {p.ink}; }}
        QPushButton#homePrimary, QPushButton#homeSecondary {{ min-height: 32px; padding: 6px 15px; }}
        QPushButton#toolbarLink {{ background: transparent; border-color: transparent; }}
        QPushButton#toolbarLink:hover {{ background: {p.selected}; border-color: {p.rule}; }}
        QPushButton#toolbarLink:focus {{ border-color: {p.accent}; }}
        QComboBox QAbstractItemView {{
            color: {p.ink}; background: {p.field}; border: 1px solid {p.rule};
            outline: none; selection-background-color: {p.active}; selection-color: {p.ink};
        }}
        QComboBox QAbstractItemView::item {{ padding: 4px 9px; }}
        QComboBox QAbstractItemView::item:hover:!selected {{ background: {p.selected}; }}
        QListWidget, QTableView, QPlainTextEdit {{
            color: {p.ink}; background: {p.track}; border: 1px solid {p.rule}; border-radius: 7px;
            selection-background-color: {p.active}; selection-color: {p.ink};
        }}
        QTableView#cueTable, QListWidget#recentList {{ border: 0; background: {p.panel}; }}
        QListWidget#recentList::item {{ border-bottom: 1px solid {p.rule}; padding: 9px 10px; }}
        QListWidget#recentList::item:hover {{ background: {p.selected}; }}
        QListWidget#recentList::item:selected {{ color: {p.ink}; background: {p.active}; }}
        QHeaderView {{ background: {p.panel}; }}
        QHeaderView::section {{
            color: {p.muted}; background: {p.panel}; border: 0; border-bottom: 1px solid {p.rule};
            padding: 7px 8px; font-weight: 600;
        }}
        QTabWidget::pane {{ border: 1px solid {p.rule}; }}
        QTabBar::tab {{ background: {p.panel}; color: {p.ink}; padding: 7px 12px; }}
        QTabBar::tab:selected {{ background: {p.selected}; }}
        QTabBar#editorSwitch::tab {{
            color: {p.muted}; background: transparent; border: 1px solid transparent;
            border-radius: 7px; margin-right: 4px; padding: 7px 13px;
        }}
        QTabBar#editorSwitch::tab:hover {{ color: {p.ink}; background: {p.selected}; }}
        QTabBar#editorSwitch::tab:selected {{
            color: {p.accent}; background: {p.active}; border-color: {p.rule}; font-weight: 650;
        }}
        QSlider::groove:horizontal {{ height: 4px; background: {p.rule}; border-radius: 2px; }}
        QSlider::sub-page:horizontal {{ background: {p.waveform}; border-radius: 2px; }}
        QSlider::handle:horizontal {{
            background: {p.accent}; width: 12px; margin: -4px 0; border: 1px solid {p.shell}; border-radius: 6px;
        }}
        QSlider::handle:horizontal:focus {{ border-color: {p.ink}; }}
        QScrollBar:vertical {{ width: 10px; background: {p.track}; }}
        QScrollBar:horizontal {{ height: 10px; background: {p.track}; }}
        QScrollBar::handle {{ min-height: 18px; min-width: 18px; background: {p.rule}; border-radius: 4px; }}
        QScrollBar::handle:hover {{ background: {p.muted}; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
        QSplitter::handle:horizontal {{ width: 15px; background: {p.shell}; }}
        QProgressBar {{ max-height: 12px; min-width: 112px; border: 1px solid {p.rule}; border-radius: 3px; }}
        QProgressBar::chunk {{ background: {p.accent}; }}
    """
