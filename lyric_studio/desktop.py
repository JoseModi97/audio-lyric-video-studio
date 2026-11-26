from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from html import escape
from math import gcd
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QElapsedTimer, QEvent, QItemSelection, QItemSelectionModel, QProcess, QSettings, QSignalBlocker, QSize, QTimer, Qt, QUrl
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QFont, QIcon, QImage, QKeySequence, QResizeEvent, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTabBar,
    QTableView,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .desktop_dialogs import ExportDialog, FormDialog, PRESETS, StyleDialog, TranscriptionDialog, choices, integer
from .desktop_markers import WordMarkerEditor
from .desktop_theme import DEFAULT_THEME, PALETTES, qt_palette, stylesheet
from .desktop_transport import TransportButton
from .desktop_widgets import CueDelegate, CueTableModel, MarkerTimeline, Preview, Timeline, matching_cue, timecode
from .project import Cue, Project, create_project, delete_project, import_subtitles, load_project, plan_project_deletion, read_cues
from .runtime import worker_command
from .startup import startup_splash
from .text_case import CASE_OPTIONS
from .visuals import font_report, load_artwork, render_frame
from .word_captions import word_captions
from .word_markers import project_word_captions

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
except ImportError:
    QAudioOutput = QMediaPlayer = None


APP_NAME = "Audio & Lyric Video Studio"
MEDIA_FILTER = "Audio and video (*.mp3 *.wav *.m4a *.flac *.aac *.ogg *.opus *.wma *.mp4 *.mov *.mkv *.webm *.avi);;All files (*)"
PROJECT_FILTER = "Studio project (*.json *.alsproject);;All files (*)"
STUDIO_ICON = Path(__file__).with_name("assets") / "studio-icon.ico"


@dataclass(frozen=True)
class TranscriptionJob:
    args: list[str]
    output: Path
    reference: Path | None
    marker: Path
    adlibs_output: Path | None
    original_cues: list[Cue]
    original_adlibs: list[Cue]


def button(title: str, callback: Callable, parent=None, *, primary=False, name=None) -> QPushButton:
    widget = QPushButton(title, parent)
    if name:
        widget.setObjectName(name)
    elif primary:
        widget.setObjectName("primary")
    widget.clicked.connect(callback)
    return widget


def case_menu(parent: QWidget, callback: Callable[[Callable[[str], str]], None]) -> QMenu:
    menu = QMenu("Change case", parent)
    for title, transform in CASE_OPTIONS:
        action = menu.addAction(title)
        action.triggered.connect(lambda checked, change=transform: callback(change))
    return menu


def label(text: str, name: str = "") -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(name)
    return widget


def mark(initials="AL"):
    badge = label(initials, "mark")
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setFixedSize(37, 37)
    return badge


def rule():
    separator = QFrame(objectName="rule")
    separator.setFixedHeight(1)
    return separator


class StudioWindow(QMainWindow):
    def __init__(self, opened: Path | None = None, *, settings: QSettings | None = None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 944)
        self.setMinimumSize(890, 650)
        self.settings = settings or QSettings("AudioLyricStudio", "Studio")
        self._scale = 100
        self.project: Project | None = None
        self.position = 0
        self.duration = 0
        self._pending_seek: int | None = None
        self.position_in = None
        self.position_out = None
        self.last_tap: str | None = None
        self.selected_id: str | None = None
        self._editing = False
        self._dirty = False
        self._loading_editor = False
        self._current_frame = None
        self._word_preview: tuple[list[Cue], list[int]] | None = None
        self._artwork_path = None
        self._artwork = QImage()
        self._jobs: dict[str, QProcess] = {}
        self._running_task: str | None = None
        self._cancel_marker: Path | None = None
        self._transcription_job: TranscriptionJob | None = None
        self._switching_project = False
        self._project_actions: list[QAction] = []
        self._last_directory = self.settings.value("lastDirectory", str(Path.home()))

        self.player = QMediaPlayer(self) if QMediaPlayer else None
        if self.player:
            self.audio = QAudioOutput(self)
            self.audio.setVolume(0.85)
            self.player.setAudioOutput(self.audio)
            self.player.positionChanged.connect(self._position_changed)
            self.player.durationChanged.connect(self._player_duration)
            self.player.seekableChanged.connect(self._apply_pending_seek)
            self.player.playbackStateChanged.connect(self._playback_state)
            self.player.errorOccurred.connect(self._media_error)

        self.autosave = QTimer(self, singleShot=True, interval=650)
        self.autosave.timeout.connect(self._autosave)
        self.preview_clock = QTimer(self, interval=33)
        self.preview_clock.timeout.connect(self._tick)

        self._make_menus()
        self._make_pages()
        self._make_status()
        self._refresh_recent()
        self._set_opened(False)
        self.set_theme(self.settings.value("themePreference", DEFAULT_THEME, type=str))
        self._set_scale(self.settings.value("scale", 100, type=int))
        QApplication.instance().installEventFilter(self)
        if opened:
            QTimer.singleShot(0, lambda: self._open(opened))

    def eventFilter(self, watched, event):
        kind = event.type()
        if (kind not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress, QEvent.Type.KeyRelease)
                or event.key() != Qt.Key.Key_Space or event.modifiers() != Qt.KeyboardModifier.NoModifier
                or self.project is None or self.pages.currentIndex() != 1
                or not isinstance(watched, QWidget) or watched.window() is not self
                or QApplication.activeModalWidget() or QApplication.activePopupWidget()):
            return super().eventFilter(watched, event)

        widget = watched
        while widget is not None and widget is not self:
            if isinstance(widget, (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox)):
                return super().eventFilter(watched, event)
            if isinstance(widget, QComboBox) and widget.isEditable():
                return super().eventFilter(watched, event)
            widget = widget.parentWidget()

        # Claim the key before Qt turns it into a native button press or table selection.
        event.accept()
        if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
            self.toggle_play()
        return True

    def _action(self, menu, title, callback, shortcut=None, *, project=False):
        action = QAction(title, self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(callback)
        menu.addAction(action)
        if project:
            self._project_actions.append(action)
        return action

    def _make_menus(self):
        file = self.menuBar().addMenu("&File")
        self._action(file, "&New project…", self.new_project, "Ctrl+N")
        self._action(file, "&Open project…", self.open_project, "Ctrl+O")
        self._action(file, "&Save project", self.save, "Ctrl+S", project=True)
        self._action(file, "&Close project", self.close_project, "Ctrl+W", project=True)
        file.addSeparator()
        self._action(file, "&Relink media…", self.relink_media, project=True)
        self._action(file, "Import &subtitles…", self.import_cues, project=True)
        self._action(file, "&Reference lyrics…", self.edit_reference, "Ctrl+L", project=True)
        self._action(file, "&Export…", self.export, "Ctrl+E", project=True)

        edit = self.menuBar().addMenu("&Edit")
        self.undo_action = self._action(edit, "&Undo cue edit", self.undo)
        self.undo_action.setShortcuts([QKeySequence(key) for key in ("Ctrl+Z", "Ctrl+Alt+Z")])
        self.redo_action = self._action(edit, "&Redo cue edit", self.redo)
        self.redo_action.setShortcuts([QKeySequence(key) for key in ("Ctrl+Y", "Ctrl+Shift+Z", "Ctrl+Alt+Y")])
        edit.addSeparator()
        self._action(edit, "&Insert cue at playhead", self.insert_cue, "Ctrl+I", project=True)
        self._action(edit, "Capture &detected words at playhead", self.capture_lyric, "Ctrl+Alt+I", project=True)
        self._action(edit, "Edit active &cue", self.edit_active_cue, "Ctrl+Shift+E", project=True)
        self._action(edit, "S&plit cue at playhead", self.split_cue, "Ctrl+B", project=True)
        self._action(edit, "&Merge selected cues", self.merge_cues, "Ctrl+M", project=True)
        self._action(edit, "&Duplicate cue", self.duplicate_cue, "Ctrl+D", project=True)
        self._action(edit, "&Delete selected cues", self.delete_cues, "Ctrl+Delete", project=True)
        self._action(edit, "Re-time cue to detected speech", self.retime_cue, project=True)
        self._action(edit, "Shift selected and following cues…", self.shift_cues, project=True)
        self.caption_case_menu = case_menu(self, self._change_caption_case)
        self.caption_case_menu.setTitle("Change caption case")
        section_case_menu = case_menu(self.caption_case_menu, lambda transform: self._change_caption_case(transform, whole_section=True))
        section_case_menu.setTitle("Whole section")
        self.caption_case_menu.addSeparator()
        self.caption_case_menu.addMenu(section_case_menu)
        edit.addMenu(self.caption_case_menu)
        self._project_actions.append(self.caption_case_menu.menuAction())
        self._action(edit, "&Find and replace…", self.search_replace, "Ctrl+F", project=True)

        transport = self.menuBar().addMenu("&Transport")
        play_pause = self._action(transport, "&Play or pause", self.toggle_play, "Ctrl+Space", project=True)
        play_pause.setAutoRepeat(False)
        self._action(transport, "&Stop", self.stop, "Ctrl+Shift+Space", project=True)
        self._action(transport, "Previous cue", lambda: self.navigate_cues(-1), "Alt+Left", project=True)
        self._action(transport, "Next cue", lambda: self.navigate_cues(1), "Alt+Right", project=True)
        transport.addSeparator()
        self._action(transport, "Set cue &start at playhead", lambda: self.capture_bound(False), "Ctrl+[", project=True)
        self._action(transport, "Set cue &end at playhead", lambda: self.capture_bound(True), "Ctrl+]", project=True)
        self._action(transport, "Nudge start earlier", lambda: self.nudge(False, -1), "Alt+Shift+Left", project=True)
        self._action(transport, "Nudge start later", lambda: self.nudge(False, 1), "Alt+Shift+Right", project=True)
        self._action(transport, "Nudge end earlier", lambda: self.nudge(True, -1), "Ctrl+Alt+Left", project=True)
        self._action(transport, "Nudge end later", lambda: self.nudge(True, 1), "Ctrl+Alt+Right", project=True)
        self._action(transport, "Mark in", lambda: self.mark(False), "Alt+I", project=True)
        self._action(transport, "Mark out", lambda: self.mark(True), "Alt+O", project=True)
        self._action(transport, "Toggle loop", lambda: self.loop.setChecked(not self.loop.isChecked()), "Alt+L", project=True)
        self._action(transport, "Tap lyric entrance", self.tap_timing, "Alt+T", project=True)

        view = self.menuBar().addMenu("&View")
        self._action(view, "Visual &style…", self.edit_style, project=True)
        self._action(view, "Font and compatibility &report", self.font_report, project=True)
        self._action(view, "&Preferences…", self.preferences)
        theme_menu = view.addMenu("&Theme")
        group = QActionGroup(self)
        self.theme_actions = {}
        for name in PALETTES:
            theme = self._action(theme_menu, name, lambda checked, theme_name=name: self.set_theme(theme_name))
            theme.setCheckable(True)
            group.addAction(theme)
            self.theme_actions[name] = theme

        audio = self.menuBar().addMenu("&Audio")
        self._action(audio, "&Transcribe locally…", self.transcribe, "Ctrl+T", project=True)
        self._action(audio, "Playback speed", lambda: self.speed.showPopup(), "Alt+P", project=True)
        self._action(audio, "Rebuild &waveform", self.make_waveform, project=True)

    def _home_page(self):
        home = QWidget(objectName="home")
        home_layout = QVBoxLayout(home)
        home_layout.setContentsMargins(0, 0, 0, 0)
        home_layout.setSpacing(0)
        header = QWidget(objectName="header")
        brand = QHBoxLayout(header)
        brand.setContentsMargins(24, 12, 24, 12)
        brand.setSpacing(11)
        icon = QIcon(str(STUDIO_ICON))
        badge = mark() if icon.isNull() else label("")
        if not icon.isNull():
            badge.setPixmap(icon.pixmap(QSize(41, 41), self.devicePixelRatioF()))
        brand.addWidget(badge)
        brand.addWidget(label(APP_NAME, "brand"), 1)
        self.theme_picker = choices((f"{name} theme", name) for name in PALETTES)
        self.theme_picker.setAccessibleName("Studio theme")
        self.theme_picker.activated.connect(lambda: self.set_theme(self.theme_picker.currentData()))
        brand.addWidget(self.theme_picker)
        brand.addWidget(button("Preferences", self.preferences, name="toolbarLink"))
        home_layout.addWidget(header)

        content = QWidget()
        home_split = self.home_split = QHBoxLayout(content)
        home_split.setContentsMargins(24, 0, 24, 0)
        home_split.setSpacing(44)
        welcome = QVBoxLayout()
        welcome.setSpacing(16)
        title = label("Audio & Lyric\nVideo Studio", "homeTitle")
        title.setWordWrap(True)
        welcome.addWidget(title)
        description = label("Transcribe, edit, and export lyric videos offline.", "homeDescription")
        description.setWordWrap(True)
        description.setMaximumWidth(455)
        welcome.addWidget(description)
        welcome.addSpacing(7)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addWidget(button("New project…", self.new_project, name="homePrimary"))
        buttons.addWidget(button("Open project…", self.open_project, name="homeSecondary"))
        buttons.addStretch(1)
        welcome.addLayout(buttons)
        rights = label("Use audio, lyrics, and artwork you have permission to use.", "muted")
        rights.setWordWrap(True)
        welcome.addWidget(rights)
        welcome.addStretch(1)
        home_split.addLayout(welcome, 5)

        recent_panel = QFrame(objectName="recentCard")
        recent_layout = QVBoxLayout(recent_panel)
        recent_layout.setContentsMargins(17, 15, 17, 13)
        recent_layout.setSpacing(12)
        recent_layout.addWidget(label("Recent projects", "sectionTitle"))
        recent_layout.addWidget(rule())
        self.recent = QListWidget(objectName="recentList")
        self.recent.setAccessibleName("Recent projects")
        self.recent.setMinimumHeight(259)
        self.recent.itemActivated.connect(lambda item: self._open(Path(item.data(Qt.ItemDataRole.UserRole))) if item.data(Qt.ItemDataRole.UserRole) else None)
        recent_layout.addWidget(self.recent, 1)
        home_split.addWidget(recent_panel, 4)
        home_layout.addStretch(1)
        home_layout.addWidget(content)
        home_layout.addStretch(3)
        return home

    def _make_pages(self):
        self.pages = QStackedWidget()
        self.setCentralWidget(self.pages)
        self.pages.addWidget(self._home_page())
        workspace = QWidget(objectName="workspace")
        outer = QVBoxLayout(workspace)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = QWidget(objectName="header")
        row = QHBoxLayout(header)
        row.setContentsMargins(24, 10, 24, 10)
        row.setSpacing(10)
        row.addWidget(mark())
        title = QVBoxLayout()
        title.setSpacing(1)
        self.project_label = label("", "heading")
        self.media_label = label("", "muted")
        title.addWidget(self.project_label)
        title.addWidget(self.media_label)
        row.addLayout(title, 1)
        self.save_indicator = label("Saved", "saveIndicator")
        self.save_indicator.setProperty("dirty", False)
        row.addWidget(self.save_indicator)
        row.addSpacing(7)
        row.addWidget(button("Home", self.close_project, name="toolbarLink"))
        row.addWidget(button("Reference lyrics", self.edit_reference, name="toolbarLink"))
        row.addWidget(button("Transcribe", self.transcribe))
        self.header_style = button("Style", self.edit_style)
        self.header_export = button("Export", self.export, primary=True)
        row.addWidget(self.header_style)
        row.addWidget(self.header_export)
        outer.addWidget(header)

        self.editor_switch = QTabBar(objectName="editorSwitch")
        self.editor_switch.setDrawBase(False)
        self.editor_switch.setExpanding(False)
        self.editor_switch.setUsesScrollButtons(False)
        self.editor_switch.setAccessibleName("Editor workspace")
        self.editor_switch.addTab("Caption Editor")
        self.editor_switch.addTab("Word Markers")
        switch_row = QHBoxLayout()
        switch_row.setContentsMargins(24, 10, 24, 0)
        switch_row.addWidget(self.editor_switch)
        switch_row.addStretch(1)
        outer.addLayout(switch_row)

        self.editors = QStackedWidget()
        self.editors.setContentsMargins(24, 11, 24, 14)
        caption_editor = QWidget()
        body = QVBoxLayout(caption_editor)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(15)
        main = QSplitter(Qt.Orientation.Horizontal)
        main.setHandleWidth(16)
        main.setChildrenCollapsible(False)
        main.addWidget(self._preview_panel())
        self.caption_sidebar = QStackedWidget()
        self.caption_sidebar.addWidget(self._cue_panel())
        caption_word_editor = QWidget()
        self.caption_word_layout = QVBoxLayout(caption_word_editor)
        self.caption_word_layout.setContentsMargins(0, 0, 0, 0)
        self.caption_sidebar.addWidget(caption_word_editor)
        main.addWidget(self.caption_sidebar)
        main.setSizes([806, 566])
        main.setStretchFactor(0, 1)
        main.setStretchFactor(1, 1)
        body.addWidget(main, 1)
        self.timeline_panel = self._timeline_panel()
        body.addWidget(self.timeline_panel)
        self.editors.addWidget(caption_editor)
        self.marker_editor = WordMarkerEditor(
            lambda: self.position, self.seek, self.toggle_play,
            lambda: self.export(default_format="typemonkey"), stop=self.stop, add_caption=self._insert_line_from_words,
        )
        self.marker_timeline = MarkerTimeline()
        self.marker_timeline.seek_requested.connect(self.seek)
        self.marker_timeline.marker_selected.connect(self.marker_editor.select_marker)
        self.marker_timeline.marker_time_changed.connect(self.marker_editor.move_marker)
        self.marker_timeline.zoom_changed.connect(self._sync_caption_timeline_zoom)
        self.marker_timeline.snap_time = self._snap
        self.marker_editor.selectionChanged.connect(self.marker_timeline.select_marker)
        self.marker_editor.markersChanged.connect(self._word_markers_changed)
        self.marker_editor.set_timeline_widget(self.marker_timeline)
        marker_workspace = QWidget()
        self.marker_workspace_layout = QVBoxLayout(marker_workspace)
        self.marker_workspace_layout.setContentsMargins(0, 0, 0, 0)
        self.marker_workspace_layout.addWidget(self.marker_editor)
        self.editors.addWidget(marker_workspace)
        self._word_editor_embedded = False
        self.editor_switch.currentChanged.connect(self._switch_editor)
        outer.addWidget(self.editors, 1)
        self.pages.addWidget(workspace)

    def _switch_editor(self, index: int):
        self.editors.setCurrentIndex(index)
        self.header_style.setVisible(index == 0)
        self.header_export.setVisible(index == 0)
        self._update_word_editor_layout()
        self._sync_word_markers()
        self._update_cue_history()

    def _update_word_editor_layout(self):
        # Keep the same track, selection and edit history in both workspaces.
        embedded = self.editors.currentIndex() == 0 and self.caption_mode.currentData() == "word"
        if embedded == self._word_editor_embedded:
            return
        self._word_editor_embedded = embedded
        self.marker_editor.set_compact(embedded)
        if embedded:
            self.caption_word_layout.addWidget(self.marker_editor)
            self.caption_timeline.addWidget(self.marker_timeline)
            self.caption_timeline.setCurrentWidget(self.marker_timeline)
        else:
            self.marker_workspace_layout.addWidget(self.marker_editor)
            self.caption_timeline.setCurrentWidget(self.timeline)
            self.caption_timeline.removeWidget(self.marker_timeline)
            self.marker_editor.set_timeline_widget(self.marker_timeline)
        self.caption_sidebar.setCurrentIndex(int(embedded))
        self.marker_editor.show()
        self.marker_timeline.show()
        self.tap_timing_button.setVisible(not embedded)
        self._sync_caption_timeline_zoom()

    def _sync_caption_timeline_zoom(self, *_):
        with QSignalBlocker(self.zoom):
            self.zoom.setValue(self.caption_timeline.currentWidget().zoom)

    def _marker_editing_active(self) -> bool:
        return self.editors.currentIndex() == 1 or self._word_editor_embedded

    def _sync_word_markers(self):
        if not self.project or not self._marker_editing_active():
            return
        generated = word_captions(self.project.cues)
        custom = self.project.word_markers
        self.marker_timeline.cues = generated if custom is None else custom
        self.marker_timeline.update()
        self.marker_editor.set_track(generated, custom, self.duration)

    def _word_markers_changed(self, markers: list[Cue] | None):
        if self.project:
            self.project.word_markers = markers
            self.marker_timeline.cues = project_word_captions(self.project)
            self.marker_timeline.update()
            self._word_preview = None
            self._render_preview(force=True)
            self._update_cue_history()
            self._mark_dirty()

    def _set_timeline_media(self, duration: int, peaks: list[float]):
        self.timeline.set_media(duration, peaks)
        self.marker_timeline.set_media(duration, peaks)
        self.marker_editor.set_duration(duration)

    def _panel(self, title):
        panel = QFrame(objectName="section")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(15, 11, 15, 12)
        layout.setSpacing(9)
        heading = QHBoxLayout()
        heading.addWidget(label(title, "sectionTitle"), 1)
        layout.addLayout(heading)
        return panel, layout, heading

    def _preview_panel(self):
        panel, layout, heading = self._panel("Preview")
        self.preview_mode = choices(PRESETS)
        self.preview_mode.setAccessibleName("Preview preset")
        self.preview_mode.currentIndexChanged.connect(self._preset_changed)
        self.caption_mode = choices((("Line captions", "line"), ("Word captions", "word")))
        self.caption_mode.setAccessibleName("Caption display")
        self.caption_mode.setToolTip("Show whole lines or one timed word at a time.")
        self.caption_mode.currentIndexChanged.connect(self._caption_mode_changed)
        self.guides = QCheckBox("Safe guides")
        self.guides.setChecked(True)
        self.guides.toggled.connect(self._guide_changed)
        heading.addWidget(self.guides)
        self.adlibs_check = QCheckBox("Ad-libs")
        self.adlibs_check.setToolTip("Show ad-libs in the preview and video and detect them during transcription.")
        self.adlibs_check.toggled.connect(self._adlibs_changed)
        heading.addWidget(self.adlibs_check)
        options = QHBoxLayout()
        options.addWidget(self.preview_mode)
        options.addWidget(self.caption_mode)
        options.addStretch(1)
        self.preview = Preview()
        layout.addWidget(rule())
        layout.addLayout(options)
        layout.addWidget(self.preview, 1)
        self.active_text = label("", "muted")
        self.active_text.setAccessibleName("Current subtitle")
        self.active_text.setMaximumHeight(24)
        self.active_text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        footer = QHBoxLayout()
        self.preview_time = label(timecode(0), "previewTime")
        self.preview_time.setAccessibleName("Preview timecode")
        footer.addWidget(self.preview_time)
        footer.addSpacing(8)
        footer.addWidget(self.active_text, 1)
        self.preview_aspect = label("16:9 preview", "muted")
        footer.addWidget(self.preview_aspect)
        layout.addLayout(footer)
        return panel

    def _cue_panel(self):
        panel, layout, heading = self._panel("Subtitle cues")
        self.cue_count = label("0 cues", "muted")
        heading.addWidget(self.cue_count)
        heading.addWidget(button("Import subtitles", self.import_cues))
        self.model = CueTableModel(self)
        self.table = QTableView(objectName="cueTable")
        self.table.setAccessibleName("Subtitle cues")
        self.table.setModel(self.model)
        self.cue_delegate = CueDelegate(self.table)
        self.table.setItemDelegate(self.cue_delegate)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.doubleClicked.connect(lambda index: self.seek(self.model.cues[index.row()].start_ms))
        self.table.selectionModel().selectionChanged.connect(self._selection_changed)
        layout.addWidget(self.table, 1)

        cue_buttons = QHBoxLayout()
        for title, callback in (
            ("Insert", self.insert_cue), ("Split", self.split_cue), ("Merge", self.merge_cues),
            ("Set start", lambda: self.capture_bound(False)), ("Set end", lambda: self.capture_bound(True)),
            ("Edit active", self.edit_active_cue),
        ):
            cue_buttons.addWidget(button(title, callback, name="toolbarLink"))
        cue_buttons.addStretch(1)
        layout.addLayout(cue_buttons)
        layout.addWidget(rule())
        cue_editor_label = label("Final cue text", "inspectorTitle")
        self.cue_alignment = label("", "cueAlignment")
        editor_heading = QHBoxLayout()
        editor_heading.addWidget(cue_editor_label, 1)
        editor_heading.addWidget(self.cue_alignment)
        self.caption_case_button = QPushButton("Change case")
        self.caption_case_button.setMenu(self.caption_case_menu)
        self.caption_case_button.setToolTip("Change the letter case of selected captions or the current section.")
        self.caption_case_button.setEnabled(False)
        editor_heading.addWidget(self.caption_case_button)
        layout.addLayout(editor_heading)
        self.cue_edit = QPlainTextEdit()
        self.cue_edit.setAccessibleName("Final cue text")
        self.cue_edit.setPlaceholderText("Select a cue to edit its wording")
        self.cue_edit.setMinimumHeight(52)
        self.cue_edit.setMaximumHeight(64)
        self.cue_edit.setTabChangesFocus(True)
        self.cue_edit.textChanged.connect(self._edit_cue_text)
        self.cue_edit.document().setDocumentMargin(8)
        cue_editor_label.setBuddy(self.cue_edit)
        layout.addWidget(self.cue_edit)
        source_row = QHBoxLayout()
        self.source_label = label("", "sourceInfo")
        self.source_label.setWordWrap(True)
        self.source_label.setMaximumHeight(47)
        self.source_label.setAccessibleName("Detected wording, reference wording, and alignment confidence")
        source_row.addWidget(self.source_label, 1)
        self.detected_button = button("Use detected", lambda: self.accept_source("detected"))
        self.reference_button = button("Use reference", lambda: self.accept_source("reference"))
        source_row.addWidget(self.detected_button)
        source_row.addWidget(self.reference_button)
        layout.addLayout(source_row)
        return panel

    def _timeline_panel(self):
        panel, layout, heading = self._panel("Timeline")
        self.undo_button = button("Undo", self.undo)
        self.undo_button.setToolTip("Undo the last edit (Ctrl+Z).")
        heading.addWidget(self.undo_button)
        self.redo_button = button("Redo", self.redo)
        self.redo_button.setToolTip("Redo the last edit (Ctrl+Y).")
        heading.addWidget(self.redo_button)
        heading.addSpacing(13)
        self.time_display = label("00:00:00.000  /  00:00:00.000", "timeDisplay")
        self.time_display.setAccessibleName("Playhead time and media duration")
        heading.addWidget(self.time_display)
        heading.addSpacing(13)
        zoom_label = label("Zoom", "muted")
        heading.addWidget(zoom_label)
        self.zoom = QSlider(Qt.Orientation.Horizontal)
        self.zoom.setRange(Timeline.MIN_ZOOM, Timeline.MAX_ZOOM)
        self.zoom.setFixedWidth(108)
        self.zoom.setAccessibleName("Timeline zoom")
        self.zoom.setToolTip("Drag to zoom around the playhead.")
        zoom_label.setBuddy(self.zoom)
        heading.addWidget(self.zoom)
        self.timeline = Timeline()
        self.timeline.seek_requested.connect(self.seek)
        self.timeline.cue_trim_requested.connect(self._trim_timeline_cue)
        self.timeline.cue_delete_requested.connect(self._delete_timeline_cue)
        self.timeline.snap_time = self._snap
        self.caption_timeline = QStackedWidget()
        self.caption_timeline.addWidget(self.timeline)
        self.zoom.valueChanged.connect(lambda value: self.caption_timeline.currentWidget().set_zoom(value))
        self.timeline.zoom_changed.connect(self._sync_caption_timeline_zoom)
        layout.addWidget(self.caption_timeline)
        controls = QHBoxLayout()
        previous = button("Previous", lambda: self.navigate_cues(-1), name="toolbarLink")
        controls.addWidget(previous)
        self.play = TransportButton("play", self.toggle_play, primary=True)
        controls.addWidget(self.play)
        self.stop_button = TransportButton("stop", self.stop)
        controls.addWidget(self.stop_button)
        controls.addWidget(button("Next", lambda: self.navigate_cues(1), name="toolbarLink"))
        controls.addSpacing(6)
        self.speed = choices((("0.5×", 0.5), ("0.75×", 0.75), ("1×", 1.0), ("1.25×", 1.25), ("1.5×", 1.5), ("2×", 2.0)), 1.0)
        self.speed.setAccessibleName("Playback speed")
        self.speed.currentIndexChanged.connect(lambda _: self.player.setPlaybackRate(self.speed.currentData()) if self.player else None)
        controls.addWidget(self.speed)
        controls.addStretch(1)
        self.tap_timing_button = button("Tap timing", self.tap_timing, name="toolbarLink")
        controls.addWidget(self.tap_timing_button)
        controls.addWidget(button("Mark in", lambda: self.mark(False)))
        controls.addWidget(button("Mark out", lambda: self.mark(True)))
        self.loop = QCheckBox("Loop")
        controls.addWidget(self.loop)
        self.snap = choices((("Snap 1 ms", "ms"), ("Snap frame", "frame")))
        self.snap.setAccessibleName("Timeline snapping")
        controls.addWidget(self.snap)
        layout.addLayout(controls)
        return panel

    def _make_status(self):
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setAccessibleName("Background task progress")
        self.progress.hide()
        self.cancel = button("Cancel", self.cancel_task)
        self.cancel.hide()
        self.pause = button("Pause", self.pause_task)
        self.pause.hide()
        self.resume = button("Resume transcription", self.resume_transcription)
        self.resume.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.pause)
        self.statusBar().addPermanentWidget(self.cancel)
        self.statusBar().addPermanentWidget(self.resume)
        self.statusBar().setMinimumHeight(26)
        self.statusBar().showMessage("Ready")

    def set_theme(self, name: str):
        self._theme = name if name in PALETTES else DEFAULT_THEME
        self.settings.setValue("themePreference", self._theme)
        self.theme_actions[self._theme].setChecked(True)
        self.theme_picker.setCurrentIndex(self.theme_picker.findData(self._theme))
        palette = PALETTES[self._theme]
        QApplication.setPalette(qt_palette(palette))
        self.setStyleSheet(stylesheet(palette, self._scale))
        self.timeline.set_theme(palette)
        self.marker_timeline.set_theme(palette)
        self.play.set_theme(palette)
        self.stop_button.set_theme(palette)
        self.marker_editor.set_transport_theme(palette)
        self.preview.set_theme(palette)
        self.cue_delegate.palette = palette
        self.table.viewport().update()

    def _set_scale(self, scale: int):
        self._scale = scale
        self.setFont(QFont("Segoe UI", round(10 * scale / 100)))
        self.setStyleSheet(stylesheet(PALETTES[self._theme], scale))
        self.table.verticalHeader().setDefaultSectionSize(round(34 * scale / 100))
        self.settings.setValue("scale", scale)

    def resizeEvent(self, event: QResizeEvent):
        super().resizeEvent(event)
        if hasattr(self, "timeline_panel"):
            inset = max(24, (event.size().width() - 1254) // 2)
            self.home_split.setContentsMargins(inset, 0, inset, 0)
            target = min(284, max(171, round(171 + (event.size().height() - 650) * 0.384)))
            self.timeline_panel.setFixedHeight(max(target, self.timeline_panel.minimumSizeHint().height()))
            if self.model.active >= 0:
                self.table.scrollTo(self.model.index(self.model.active, 0), QAbstractItemView.ScrollHint.EnsureVisible)

    def _show_save_indicator(self, dirty: bool, text: str):
        self.save_indicator.setProperty("dirty", dirty)
        self.save_indicator.setText(text)
        self.save_indicator.style().unpolish(self.save_indicator)
        self.save_indicator.style().polish(self.save_indicator)

    def _refresh_recent(self):
        recent = self.settings.value("recentProjects", [], type=list)
        self.recent.clear()
        details = self._recent_details()
        for path in recent[:8]:
            file = Path(path)
            if file.is_file():
                info = details.get(path, {})
                name = info.get("name", file.parent.name)
                item = QListWidgetItem(self.recent)
                item.setData(Qt.ItemDataRole.UserRole, path)
                item.setData(Qt.ItemDataRole.AccessibleTextRole, name)
                item.setSizeHint(QSize(0, 68))
                entry = QWidget()
                entry.setToolTip(path)
                entry_layout = QHBoxLayout(entry)
                entry_layout.setContentsMargins(9, 6, 9, 6)
                entry_layout.setSpacing(10)
                initials = "".join(word[:1] for word in name.split()[:2]).upper() or "AL"
                entry_layout.addWidget(mark(initials))
                title = QVBoxLayout()
                title.setSpacing(2)
                name_label = label(name, "recentName")
                name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                name_label.setToolTip(name)
                title.addWidget(name_label)
                if info.get("media"):
                    source_label = label(info["media"], "muted")
                    source_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                    source_label.setToolTip(info["media"])
                    title.addWidget(source_label)
                entry_layout.addLayout(title, 1)
                open_button = button("Open", lambda checked=False, project_file=file: self._open(project_file))
                open_button.setAccessibleName(f"Open {name}")
                entry_layout.addWidget(open_button)
                delete_button = button("Delete…", lambda checked=False, project_file=file: self._delete_recent_project(project_file),
                                       name="toolbarLink")
                delete_button.setAccessibleName(f"Delete project {name}")
                entry_layout.addWidget(delete_button)
                self.recent.setItemWidget(item, entry)
        if not self.recent.count():
            self.recent.addItem("No recent projects yet")
            item = self.recent.item(0)
            item.setFlags(Qt.ItemFlag.NoItemFlags)

    def _set_opened(self, opened: bool):
        self.pages.setCurrentIndex(int(opened))
        if not opened:
            self.marker_editor.clear_history()
            self.marker_editor.set_track([], None, 0)
            self.statusBar().showMessage("Local processing")
        for item in self._project_actions:
            item.setEnabled(opened)
        self._update_cue_history()

    def _recent_details(self):
        value = self.settings.value("recentProjectDetails", {})
        return value if isinstance(value, dict) else {}

    def _remove_recent(self, file: Path):
        paths = [path for path in self.settings.value("recentProjects", [], type=list) if Path(path) != file]
        details = {path: info for path, info in self._recent_details().items() if Path(path) != file}
        self.settings.setValue("recentProjects", paths)
        self.settings.setValue("recentProjectDetails", details)
        self._refresh_recent()

    def _can_delete_project(self, root: Path) -> bool:
        if self.project and self.project.root == root:
            self._error("Project is open", "Close this project before deleting it.")
            return False
        if any(process.property("projectRoot") == str(root) and process.state() != QProcess.ProcessState.NotRunning
               for process in self._jobs.values()):
            self._error("Project is busy", "Wait for its background task to finish, then try again.")
            return False
        return True

    def _delete_recent_project(self, file: Path):
        try:
            plan = plan_project_deletion(file)
        except FileNotFoundError as error:
            if file.exists():
                self._error("Could not inspect this project", error)
                return
            answer = QMessageBox.question(
                self, "Project file missing", f"Remove the recent entry for this missing file?\n\n{file}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._remove_recent(file)
            return
        except (OSError, ValueError, TypeError, KeyError) as error:
            self._error("Could not inspect this project", error)
            return
        if not self._can_delete_project(plan.root):
            return

        confirmation = QMessageBox(self)
        confirmation.setWindowTitle("Delete project")
        confirmation.setIcon(QMessageBox.Icon.Warning)
        confirmation.setTextFormat(Qt.TextFormat.PlainText)
        confirmation.setText(f"Permanently delete “{plan.name}”?")
        paths = "\n".join(str(path) for path in (plan.file, *plan.managed_paths))
        confirmation.setInformativeText(f"Studio will permanently delete these paths.\n\n{paths}")
        remove = confirmation.addButton("Delete project", QMessageBox.ButtonRole.DestructiveRole)
        cancel = confirmation.addButton(QMessageBox.StandardButton.Cancel)
        confirmation.setDefaultButton(cancel)
        confirmation.setEscapeButton(cancel)
        confirmation.exec()
        if confirmation.clickedButton() != remove or not self._can_delete_project(plan.root):
            return

        try:
            delete_project(plan)
        except (OSError, ValueError, TypeError, KeyError) as error:
            self._error("Could not delete this project", error)
            return
        self._remove_recent(file)
        self.statusBar().showMessage(f"Deleted {plan.name}", 5000)

    def _error(self, title: str, error):
        QMessageBox.warning(self, title, str(error))

    def _can_switch(self):
        if self._running_task:
            self.statusBar().showMessage("Finish or cancel the current task before switching projects.")
            return False
        return not self._dirty or self.save()

    def new_project(self):
        if not self._can_switch():
            return
        original, _ = QFileDialog.getOpenFileName(self, "Choose audio or video", self._last_directory, MEDIA_FILTER)
        if not original:
            return
        dialog = FormDialog("New project", self, "Create project")
        form = dialog.form()
        title = QLineEdit(Path(original).stem)
        default = Path.home() / "Documents"
        location = QLineEdit(str(default if default.is_dir() else Path.home()))
        choose = button("Browse…", lambda: self._choose_directory(location))
        directory_row = QHBoxLayout()
        directory_row.addWidget(location, 1)
        directory_row.addWidget(choose)
        form.addRow("Project name", title)
        form.addRow("Create in", directory_row)
        dialog.finish()
        if not dialog.exec():
            return
        name = title.text().strip()
        if not name or name in {".", ".."} or any(c in name for c in '<>:"/\\|?*') or name[-1] == ".":
            self._error("Invalid project name", "Enter a name that can be used as a Windows folder.")
            return
        parent = Path(location.text()).expanduser()
        if not parent.is_dir():
            self._error("Project location not found", "Choose a directory that already exists.")
            return
        try:
            project = create_project(parent / name, Path(original), name)
        except (OSError, ValueError) as error:
            self._error("Could not create project", error)
            return
        self._remember_directory(Path(original).parent)
        self._use_project(project)

    def _choose_directory(self, target):
        directory = QFileDialog.getExistingDirectory(self, "Choose parent directory", target.text())
        if directory:
            target.setText(directory)

    def _remember_directory(self, directory: Path):
        self._last_directory = str(directory)
        self.settings.setValue("lastDirectory", self._last_directory)

    def open_project(self):
        if not self._can_switch():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open project", self._last_directory, PROJECT_FILTER)
        if path:
            self._open(Path(path))

    def _open(self, path: Path):
        if not self._can_switch():
            return
        try:
            project = load_project(path)
        except (OSError, ValueError) as error:
            self._error("Could not open project", error)
            return
        self._remember_directory(path.parent)
        self._use_project(project)

    def _use_project(self, project: Project):
        self._switching_project = True
        self.autosave.stop()
        self._discard_transcription_job()
        self.stop()
        self.marker_editor.clear_history()
        self.marker_editor.set_track([], None, 0)
        self.project = project
        self._dirty = False
        self._show_save_indicator(False, "Saved")
        self.selected_id = None
        self.duration = self.position = 0
        self.position_in = self.position_out = None
        self.timeline.mark_in = self.timeline.mark_out = None
        self.marker_timeline.mark_in = self.marker_timeline.mark_out = None
        self.last_tap = None
        self.project_label.setText(project.name)
        self.media_label.setText(project.media_path.name)
        self.media_label.setToolTip(str(project.media_path))
        self._current_frame = None
        self.editor_switch.setCurrentIndex(0)
        self._set_opened(True)
        project_file = str(project.file)
        previous = self.settings.value("recentProjects", [], type=list)
        paths = [project_file] + [path for path in previous if path != project_file][:7]
        details = self._recent_details()
        details[project_file] = {"name": project.name, "media": project.media_path.name}
        self.settings.setValue("recentProjects", paths)
        self.settings.setValue("recentProjectDetails", {path: details[path] for path in paths if path in details})
        self._refresh_recent()
        self.preview_mode.blockSignals(True)
        preset_index = self.preview_mode.findData(project.style.get("preset", "centered"))
        self.preview_mode.setCurrentIndex(max(0, preset_index))
        self.preview_mode.blockSignals(False)
        self.caption_mode.blockSignals(True)
        self.caption_mode.setCurrentIndex(max(0, self.caption_mode.findData(project.style.get("caption_mode", "line"))))
        self.caption_mode.blockSignals(False)
        with QSignalBlocker(self.adlibs_check):
            self.adlibs_check.setChecked(bool(project.style.get("show_adlibs", False)))
        self._update_word_editor_layout()
        self._sync_cues()
        self._switching_project = False
        self._load_media()

    def _load_media(self):
        self.duration = self.position = 0
        self._pending_seek = None
        self.marker_timeline.set_zoom(0)
        self._set_timeline_media(0, [])
        self._position_changed(0)
        if not self.project:
            self._stop_waveform()
            return
        path = self.project.media_path
        if not path.is_file():
            self._stop_waveform()
            if self.player:
                self.player.setSource(QUrl())
            self.statusBar().showMessage(f"Media is missing. Use File → Relink media to locate {path.name}.")
            self.media_label.setText(f"Media missing · {path.name}")
            return
        if self.player:
            self.player.setSource(QUrl())
        self.make_waveform()
        if not self.player:
            self.statusBar().showMessage("Qt Multimedia is missing from this installation. Reinstall the complete Studio package for playback.")

    def relink_media(self):
        if not self.project or not self._can_switch():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Relink source media", str(self.project.media_path.parent), MEDIA_FILTER)
        if not path:
            return
        try:
            self.project.relink(Path(path))
            self.project.save()
        except (OSError, ValueError) as error:
            self._error("Could not relink media", error)
            return
        self.media_label.setText(self.project.media_path.name)
        self.media_label.setToolTip(str(self.project.media_path))
        self._load_media()

    def close_project(self):
        if not self._can_switch():
            return
        self._stop_waveform()
        self.stop()
        self.autosave.stop()
        if self.player:
            self.player.setSource(QUrl())
        self.project = None
        self._word_preview = None
        self._discard_transcription_job()
        self._set_opened(False)

    def _mark_dirty(self):
        self._dirty = True
        self._show_save_indicator(True, "Saving…")
        self.statusBar().showMessage("Saving project…")
        self.autosave.start()

    def _autosave(self):
        self._editing = False
        if self._dirty and self.project:
            try:
                self.project.save()
            except (OSError, ValueError) as error:
                self._show_save_indicator(True, "Unsaved")
                self.statusBar().showMessage(f"Autosave failed. Use File → Save to retry. {error}")
            else:
                self._dirty = False
                self._show_save_indicator(False, "Saved")
                if not self._running_task:
                    self.statusBar().showMessage("Project saved", 4500)

    def save(self):
        if not self.project:
            return False
        self.autosave.stop()
        self._editing = False
        try:
            self.project.save()
        except (OSError, ValueError) as error:
            self._show_save_indicator(True, "Unsaved")
            self._error("Could not save project", error)
            return False
        self._dirty = False
        self._show_save_indicator(False, "Saved")
        self.statusBar().showMessage("Project saved", 4500)
        return True

    def closeEvent(self, event: QCloseEvent):
        if self._running_task:
            self.statusBar().showMessage("Cancel the task before exiting.")
            event.ignore()
            return
        if self._dirty and not self.save():
            event.ignore()
            return
        self._discard_transcription_job()
        self.stop()
        self._stop_waveform()
        event.accept()

    def _player_duration(self, duration: int):
        if duration > 0 and not self._switching_project:
            self.duration = duration
            self._set_timeline_media(duration, self.timeline.peaks)
            self._position_changed(self.position)

    def _media_error(self, error, description):
        if self.project and not self._switching_project and error != QMediaPlayer.Error.NoError:
            self.statusBar().showMessage(f"Could not start audio playback. {description}")

    def _playback_state(self, state):
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play.set_playing(playing)
        self.marker_editor.set_playing(playing)
        if playing:
            self.preview_clock.start()
        else:
            self.preview_clock.stop()

    def _tick(self):
        if self.player and self.player.position() != self.position:
            self._position_changed(self.player.position())

    def _position_changed(self, milliseconds: int):
        if self._switching_project or milliseconds < 0:
            return
        if (
            self.player and self.loop.isChecked() and self.position_in is not None
            and self.position_out is not None and self.position_in < self.position_out <= milliseconds
            and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        ):
            self.player.setPosition(self.position_in)
            return
        self.position = milliseconds
        self.timeline.set_position(milliseconds)
        self.marker_timeline.set_position(milliseconds)
        self.marker_editor.set_position(milliseconds)
        timestamp = timecode(milliseconds)
        self.time_display.setText(f"{timestamp}  /  {timecode(self.duration)}")
        self.preview_time.setText(timestamp)
        previous = self.model.active
        active = self.model.set_position(milliseconds)
        if (active != previous or self._current_frame is None) and active >= 0:
            if not self.cue_edit.hasFocus() and not self.table.hasFocus():
                self.table.scrollTo(self.model.index(active, 0), QAbstractItemView.ScrollHint.EnsureVisible)
        self._render_preview()

    def _render_preview(self, *, force=False):
        if not self.project:
            return
        style = self.project.style
        path = style.get("artwork", "")
        if path and not Path(path).is_absolute():
            path = str(self.project.root / path)
        if self._artwork_path != path:
            self._artwork_path = path
            self._artwork = load_artwork(path)
        width, height = max(16, int(self.project.export.get("width", 1920))), max(16, int(self.project.export.get("height", 1080)))
        divisor = gcd(width, height)
        aspect = f"{width // divisor}:{height // divisor}"
        self.preview_aspect.setText(f"{aspect} preview")
        scale = min(1.0, 780 / max(width, height))
        width, height = max(1, round(width * scale)), max(1, round(height * scale))
        word_mode = style.get("caption_mode") == "word"
        if word_mode:
            if self._word_preview is None:
                words = project_word_captions(self.project)
                self._word_preview = words, [word.start_ms for word in words]
            words, starts = self._word_preview
            active = matching_cue(words, self.position, starts)
            visible = words[active] if active >= 0 else None
            preview_cues = [visible] if visible else []
        else:
            active = self.model.active
            visible = self.model.cues[active] if active >= 0 else None
            preview_cues = self.model.cues
        preset = style.get("preset", "centered")
        adlibs = self.project.adlibs if style.get("show_adlibs", False) else []
        active_adlibs = [cue for cue in adlibs if cue.start_ms <= self.position < cue.end_ms]
        fade_ms = style.get("fade_ms", 0)
        animation = fade_ms and any(
            self.position - cue.start_ms < fade_ms or cue.end_ms - self.position < fade_ms
            for cue in (visible, *active_adlibs) if cue is not None
        )
        timestamp = self.position if animation else None
        signature = (word_mode, active, tuple(cue.id for cue in active_adlibs), timestamp, preset, width, height)
        if force or signature != self._current_frame:
            self._current_frame = signature
            text = visible.text.replace("\n", " ") if visible else ""
            if self.active_text.text() != text:
                self.active_text.setText(text)
                self.active_text.setToolTip(text)
            self.preview.safe_margin = float(style.get("safe_margin", 0.08))
            self.preview.transparent = preset == "transparent"
            self.preview.set_frame(render_frame(
                preview_cues, self.position, width, height, style,
                transparent=preset == "transparent", artwork=self._artwork, adlibs=adlibs,
            ))

    def _preset_changed(self, _index):
        if self.project:
            self.project.style["preset"] = self.preview_mode.currentData()
            self._render_preview(force=True)
            self._mark_dirty()

    def _caption_mode_changed(self, _index):
        if self.project:
            self.project.style["caption_mode"] = self.caption_mode.currentData()
            self._update_word_editor_layout()
            self._sync_word_markers()
            self._update_cue_history()
            self._render_preview(force=True)
            self._mark_dirty()

    def _guide_changed(self, enabled):
        self.preview.guides = enabled
        self.preview.update()

    def _adlibs_changed(self, enabled: bool):
        if self.project:
            self.project.style["show_adlibs"] = enabled
            self._render_preview(force=True)
            self._mark_dirty()

    def seek(self, milliseconds: int):
        milliseconds = max(0, min(self.duration, milliseconds)) if self.duration else max(0, milliseconds)
        if self.player:
            if self.player.isSeekable():
                self._pending_seek = None
                self.player.setPosition(milliseconds)
            else:
                self._pending_seek = milliseconds
        self._position_changed(milliseconds)

    def _apply_pending_seek(self, seekable: bool):
        if seekable and self._pending_seek is not None:
            self.seek(self._pending_seek)

    def toggle_play(self):
        if not self.player:
            self.statusBar().showMessage("Playback requires the complete Studio installation.")
            return
        if not self.duration or self.player.source().isEmpty():
            self.statusBar().showMessage("Wait for the audio to load or relink the source media.")
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            if self.position >= self.duration:
                self.seek(0)
            self.player.play()

    def stop(self):
        self._pending_seek = None
        if self.player:
            self.player.stop()
        self._position_changed(0)

    def mark(self, end: bool):
        if end:
            self.position_out = self.timeline.mark_out = self.marker_timeline.mark_out = self._snap(self.position)
        else:
            self.position_in = self.timeline.mark_in = self.marker_timeline.mark_in = self._snap(self.position)
        self.timeline.update()
        self.marker_timeline.update()
        self.statusBar().showMessage(f"Marked {'out' if end else 'in'} at {timecode(self.position)}", 2800)

    def _snap(self, time_ms: int) -> int:
        if self.snap.currentData() == "frame" and self.project:
            fps = max(1.0, float(self.project.export.get("fps", 30)))
            return round(round(time_ms * fps / 1000) * 1000 / fps)
        return round(time_ms)

    def navigate_cues(self, direction: int):
        if self._marker_editing_active():
            self.marker_editor.navigate(direction)
            return
        starts = self.model.starts
        if direction > 0:
            row = next((i for i, start in enumerate(starts) if start > self.position), None)
        else:
            row = next((i for i in range(len(starts) - 1, -1, -1) if starts[i] < self.position), None)
        if row is not None:
            self._select_row(row)
            self.seek(starts[row])

    def _selected_rows(self):
        return sorted(index.row() for index in self.table.selectionModel().selectedRows())

    def _current_cue(self) -> Cue | None:
        if self.selected_id:
            return next((cue for cue in self.model.cues if cue.id == self.selected_id), None)
        if self.model.active >= 0:
            return self.model.cues[self.model.active]
        return None

    def _select_row(self, row):
        if not 0 <= row < len(self.model.cues):
            return
        selection = self.table.selectionModel()
        index = self.model.index(row, 0)
        selection.setCurrentIndex(index, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
        self.table.scrollTo(index)

    def edit_active_cue(self):
        if self.model.active < 0:
            self.statusBar().showMessage("Move the playhead to a cue to edit it.", 4500)
            return
        self._select_row(self.model.active)
        self.cue_edit.setFocus()

    def _selection_changed(self, *_):
        self._editing = False
        rows = self._selected_rows()
        self.caption_case_button.setEnabled(bool(rows))
        cue = self.model.cues[rows[0]] if len(rows) == 1 else None
        self.selected_id = cue.id if cue else None
        self.timeline.selected_ids = {self.model.cues[row].id for row in rows}
        self.timeline.update()
        self._set_editor(cue)

    def _set_editor(self, cue: Cue | None):
        self._loading_editor = True
        self.cue_edit.setEnabled(cue is not None)
        self.cue_edit.setPlainText(cue.text if cue else "")
        self._loading_editor = False
        self.detected_button.setEnabled(bool(cue and cue.detected_text))
        self.reference_button.setEnabled(bool(cue and cue.reference_text))
        self._show_sources(cue)

    def _show_sources(self, cue: Cue | None):
        if not cue:
            self.cue_alignment.clear()
            self.source_label.clear()
            self.source_label.setToolTip("")
            return
        status = (cue.alignment_status or "Manual").replace("_", " ").replace("-", " ").title()
        self.cue_alignment.setText(status if cue.confidence is None else f"{status} · {cue.confidence:.0%}")
        sources = []
        if cue.detected_text:
            sources.append(f"Detected: {cue.detected_text}")
        if cue.reference_text:
            sources.append(f"Reference: {cue.reference_text}")
        if cue.unmatched_reference:
            sources.append(f"Unmatched: {', '.join(cue.unmatched_reference)}")
        if cue.section:
            sources.append(f"Section: {cue.section}")
        summary = "  ·  ".join(sources)
        self.source_label.setText(summary[:240] + "…" if len(summary) > 240 else summary)
        self.source_label.setToolTip("<p>" + "<br>".join(escape(source) for source in sources) + "</p>" if sources else "")

    def _edit_cue_text(self):
        if self._loading_editor or not self.project or not self.selected_id:
            return
        rows = self._selected_rows()
        if len(rows) != 1:
            return
        row = rows[0]
        cue = self.model.cues[row]
        text = self.cue_edit.toPlainText()
        if text == cue.text:
            return
        updated = replace(cue, text=text, alignment_status="manual")
        cues = list(self.model.cues)
        cues[row] = updated
        self.project.replace_cues(cues, record=not self._editing)
        self._editing = True
        self._update_cue_history()
        self._show_sources(updated)
        self.model.update_cue(row, updated)
        self.timeline.cues = self.model.cues
        self.timeline.update()
        self._word_preview = None
        self._sync_word_markers()
        self._render_preview(force=True)
        self._mark_dirty()

    def _sync_cues(self, selected_id=None):
        if not self.project:
            return
        self._editing = False
        current_id = selected_id or self.selected_id
        self._word_preview = None
        self.model.reset_cues(self.project.cues)
        self.timeline.cues = self.model.cues
        if current_id:
            row = next((i for i, cue in enumerate(self.model.cues) if cue.id == current_id), -1)
            self._select_row(row)
        self._selection_changed()
        self._update_cue_history()
        self.cue_count.setText(f"{len(self.model.cues)} {'cue' if len(self.model.cues) == 1 else 'cues'}")
        self.model.set_position(self.position)
        self._sync_word_markers()
        self._render_preview(force=True)

    def _set_cues(self, cues: list[Cue], selected_id: str | None = None, *, adlibs: list[Cue] | None = None) -> bool:
        if self.project:
            try:
                self.project.replace_cues(cues, adlibs=adlibs)
            except ValueError as error:
                self._error("Could not update subtitle", error)
                return False
            self._sync_cues(selected_id)
            self._mark_dirty()
            return True
        return False

    def _replace_cue(self, cue: Cue):
        self._set_cues([cue if item.id == cue.id else item for item in self.model.cues], cue.id)

    def _with_timing(self, cue: Cue, start: int, end: int) -> Cue:
        start = max(0, start)
        return replace(cue, start_ms=start, end_ms=max(start + 1, end))

    def _trim_timeline_cue(self, cue_id: str, start: int, end: int):
        cue = next((item for item in self.model.cues if item.id == cue_id), None)
        if cue is not None:
            trimmed = self._with_timing(cue, start, end)
            if trimmed != cue:
                self._replace_cue(trimmed)

    def capture_bound(self, end: bool):
        cue = self._current_cue()
        if cue is None:
            self.statusBar().showMessage("Select a cue first, or insert one at the playhead.", 4500)
            return
        time = self._snap(self.position)
        if end:
            self._replace_cue(self._with_timing(cue, cue.start_ms, max(cue.start_ms + 1, time)))
        else:
            self._replace_cue(self._with_timing(cue, min(cue.end_ms - 1, time), cue.end_ms))

    def nudge(self, end: bool, direction: int):
        cue = self._current_cue()
        if cue is None:
            return
        change = self.settings.value("nudgeMs", 10, type=int) * direction
        if end:
            self._replace_cue(self._with_timing(cue, cue.start_ms, cue.end_ms + change))
        else:
            self._replace_cue(self._with_timing(cue, min(cue.end_ms - 1, cue.start_ms + change), cue.end_ms))

    def _new_cue(self, text=""):
        start = self._snap(self.position)
        next_start = next((value for value in self.model.starts if value > start), start + 2000)
        limit = self.duration if self.duration > start else start + 2000
        end = max(start + 1, min(next_start, start + 2000, limit))
        return Cue(start, end, text, alignment_status="manual")

    def insert_cue(self):
        if self._marker_editing_active():
            self.marker_editor.add_button.click()
            return
        cue = self._new_cue()
        self._set_cues([*self.model.cues, cue], cue.id)
        self.cue_edit.setFocus()

    def _insert_line_from_words(self):
        self.caption_mode.setCurrentIndex(self.caption_mode.findData("line"))
        self.insert_cue()

    def capture_lyric(self):
        detected = self.model.cues[self.model.active] if self.model.active >= 0 else None
        if detected is None:
            self.statusBar().showMessage("The playhead is outside a detected speech cue.", 4500)
            return
        cue = self._new_cue(detected.detected_text or detected.text)
        self._set_cues([*self.model.cues, cue], cue.id)

    def tap_timing(self):
        cue = self._new_cue()
        previous = next((item for item in self.model.cues if item.id == self.last_tap), None)
        if previous and cue.start_ms <= previous.start_ms:
            self.statusBar().showMessage("Move the playhead forward before tapping the next lyric entrance.", 4000)
            return
        cues = list(self.model.cues)
        if previous:
            cues[cues.index(previous)] = replace(previous, end_ms=cue.start_ms)
        self.last_tap = cue.id
        self._set_cues([*cues, cue], cue.id)

    def split_cue(self):
        cue = self._current_cue()
        position = self._snap(self.position)
        if cue is None or not cue.start_ms < position < cue.end_ms:
            self.statusBar().showMessage("Move the playhead inside the cue to split it.", 4500)
            return
        words_before = [word for word in cue.words if word.start_ms < position]
        words_after = [word for word in cue.words if word.start_ms >= position]
        tokens = list(re.finditer(r"\S+", cue.text))
        fraction = (position - cue.start_ms) / (cue.end_ms - cue.start_ms)
        if len(tokens) > 1:
            length = len(words_before) if len(cue.words) == len(tokens) else round(len(tokens) * fraction)
            cut = tokens[min(len(tokens) - 1, max(1, length))].start()
        else:
            cut = len(cue.text) if fraction >= 0.5 else 0
        before = replace(cue, text=cue.text[:cut].rstrip(), end_ms=position, words=words_before)
        after = replace(cue, id=str(uuid4()), text=cue.text[cut:].lstrip(), start_ms=position, words=words_after)
        cues = [before if item.id == cue.id else item for item in self.model.cues]
        self._set_cues([*cues, after], after.id)

    def merge_cues(self):
        rows = self._selected_rows()
        if len(rows) < 2:
            self.statusBar().showMessage("Select at least two cues to merge.", 4500)
            return
        selected = [self.model.cues[row] for row in rows]
        first = selected[0]
        confidence = [cue.confidence for cue in selected if cue.confidence is not None]
        merged = replace(
            first, end_ms=max(cue.end_ms for cue in selected),
            text=" ".join(cue.text for cue in selected if cue.text),
            words=sorted((word for cue in selected for word in cue.words), key=lambda word: word.start_ms),
            detected_text=" ".join(cue.detected_text for cue in selected if cue.detected_text),
            reference_text=" ".join(cue.reference_text for cue in selected if cue.reference_text),
            unmatched_reference=[word for cue in selected for word in cue.unmatched_reference],
            confidence=min(confidence) if confidence else None, alignment_status="manual",
        )
        self._set_cues([*[cue for index, cue in enumerate(self.model.cues) if index not in rows], merged], merged.id)

    def duplicate_cue(self):
        cue = self._current_cue()
        if cue:
            dupe = replace(cue, id=str(uuid4()))
            self._set_cues([*self.model.cues, dupe], dupe.id)

    def delete_cues(self):
        self._delete_cue_rows(self._selected_rows())

    def _delete_timeline_cue(self, cue_id: str):
        row = next((index for index, cue in enumerate(self.model.cues) if cue.id == cue_id), None)
        if row is not None:
            self._delete_cue_rows([row])

    def _delete_cue_rows(self, rows: list[int]):
        if rows:
            ids = {self.model.cues[row].id for row in rows}
            available = [cue for cue in self.model.cues if cue.id not in ids]
            selected = available[min(rows[0], len(available) - 1)] if available else None
            self._set_cues(available, selected.id if selected else None)

    def retime_cue(self):
        cue = self._current_cue()
        if not cue:
            return
        if not cue.words:
            self.statusBar().showMessage("This cue has no detected word timings.", 4500)
            return
        self._replace_cue(self._with_timing(cue, min(word.start_ms for word in cue.words), max(word.end_ms for word in cue.words)))

    def shift_cues(self):
        cue = self._current_cue()
        if cue is None:
            return
        shift, accepted = QInputDialog.getInt(self, "Shift cues", "Change in milliseconds", 0, -cue.start_ms, 86_400_000, 1)
        if not accepted or not shift:
            return
        result = []
        for item in self.model.cues:
            if item.start_ms >= cue.start_ms:
                shifted = replace(
                    item, start_ms=item.start_ms + shift, end_ms=item.end_ms + shift,
                    words=[replace(
                        word, start_ms=max(0, word.start_ms + shift),
                        end_ms=max(1, word.start_ms + shift + 1, word.end_ms + shift),
                    ) for word in item.words],
                )
                result.append(shifted)
            else:
                result.append(item)
        self._set_cues(result, cue.id)

    def _change_caption_case(self, transform: Callable[[str], str], *, whole_section: bool = False):
        rows = self._selected_rows()
        if not rows and self.model.active >= 0:
            rows = [self.model.active]
        if not rows:
            self.statusBar().showMessage("Select one or more captions to change their case.", 4500)
            return

        cues = list(self.model.cues)
        anchor = rows[0]
        if whole_section:
            current = self.table.currentIndex().row()
            if current in rows:
                anchor = current
            section = cues[anchor].section or None
            first, last = anchor, anchor
            while first > 0 and (cues[first - 1].section or None) == section:
                first -= 1
            while last + 1 < len(cues) and (cues[last + 1].section or None) == section:
                last += 1
            rows = range(first, last + 1)
        for row in rows:
            cues[row] = replace(cues[row], text=transform(cues[row].text))
        if cues == self.model.cues:
            return

        self._set_cues(cues, cues[anchor].id if whole_section or len(rows) == 1 else None)
        if not whole_section and len(rows) > 1:
            selection = QItemSelection()
            for row in rows:
                index = self.model.index(row, 0)
                selection.select(index, index)
            self.table.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect |
                                               QItemSelectionModel.SelectionFlag.Rows)

    def accept_source(self, source: str):
        cue = self._current_cue()
        if not cue:
            return
        text = cue.detected_text if source == "detected" else cue.reference_text
        if text:
            self._replace_cue(replace(cue, text=text, alignment_status=source))

    def search_replace(self):
        if not self.model.cues:
            return
        dialog = FormDialog("Find and replace", self, "Apply")
        form = dialog.form()
        search = QLineEdit()
        replacement = QLineEdit()
        case = QCheckBox("Match case")
        replace_all = QCheckBox("Replace all matches")
        form.addRow("Find", search)
        form.addRow("Replace with", replacement)
        form.addRow(case)
        form.addRow(replace_all)
        dialog.finish()
        if not dialog.exec() or not search.text():
            return
        pattern = re.compile(re.escape(search.text()), 0 if case.isChecked() else re.IGNORECASE)
        if replace_all.isChecked():
            text = replacement.text()
            updated = [replace(cue, text=pattern.sub(lambda _: text, cue.text)) for cue in self.model.cues]
            self._set_cues(updated)
        else:
            row = next((i for i, cue in enumerate(self.model.cues) if pattern.search(cue.text)), None)
            if row is None:
                self.statusBar().showMessage("No matching cue.", 4000)
            else:
                self._select_row(row)
                self.seek(self.model.cues[row].start_ms)

    def _update_cue_history(self):
        can_undo = self.project is not None and self.project.can_undo
        can_redo = self.project is not None and self.project.can_redo
        marker_mode = self.project is not None and self._marker_editing_active()
        self.undo_action.setText("&Undo marker edit" if marker_mode else "&Undo cue edit")
        self.redo_action.setText("&Redo marker edit" if marker_mode else "&Redo cue edit")
        if marker_mode:
            can_undo = self.marker_editor.undo_button.isEnabled()
            can_redo = self.marker_editor.redo_button.isEnabled()
        self.undo_action.setEnabled(can_undo)
        self.undo_button.setEnabled(can_undo)
        self.redo_action.setEnabled(can_redo)
        self.redo_button.setEnabled(can_redo)

    def undo(self):
        if self._marker_editing_active():
            self.marker_editor.undo()
            return
        if self.project and self.project.undo():
            self._sync_cues()
            self._mark_dirty()

    def redo(self):
        if self._marker_editing_active():
            self.marker_editor.redo()
            return
        if self.project and self.project.redo():
            self._sync_cues()
            self._mark_dirty()

    def import_cues(self):
        if not self.project:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import subtitles", self._last_directory, "Subtitle files (*.srt *.vtt)")
        if not path:
            return
        if self.project.cues and not self._replace_cues_confirmed("Import subtitles"):
            return
        try:
            self.project.import_cues(import_subtitles(Path(path)))
        except (OSError, ValueError, TypeError) as error:
            self._error("Could not import subtitles", error)
            return
        self._remember_directory(Path(path).parent)
        self._sync_cues()
        self._mark_dirty()

    def _replace_cues_confirmed(self, title, *, adlibs=False):
        message = ("Replace the current captions and ad-libs? The previous cues stay available in Undo."
                   if adlibs else "Replace the current subtitle cues? The previous cues stay available in Undo.")
        response = QMessageBox.question(
            self, title, message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        return response == QMessageBox.StandardButton.Yes

    def edit_reference(self):
        if not self.project:
            return
        dialog = FormDialog("Reference lyrics", self, "Apply")
        dialog.resize(670, 495)
        guidance = "Studio uses these lyrics to guide the wording."
        if self.project.style.get("show_adlibs", False):
            guidance += " Mark overlapping vocals on their own line, such as [Ad-lib] Hey!"
        hint = label(guidance, "muted")
        hint.setWordWrap(True)
        dialog.body.addWidget(hint)
        editor = QPlainTextEdit(self.project.reference_text)
        editor.setAccessibleName("Reference lyric text")
        editor.setPlaceholderText("Paste the full lyrics here, including repeated lines.")
        dialog.body.addWidget(editor, 1)

        def browse():
            name, _ = QFileDialog.getOpenFileName(dialog, "Open reference text", self._last_directory, "Text files (*.txt);;All files (*)")
            if not name:
                return
            try:
                contents = Path(name).read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError) as error:
                self._error("Could not read reference lyrics", error)
                return
            editor.setPlainText(contents)
            self._remember_directory(Path(name).parent)

        row = QHBoxLayout()
        row.addWidget(button("Open TXT…", browse))
        change_case = QPushButton("Change case")
        change_case.setMenu(case_menu(change_case, lambda transform: self._change_editor_case(editor, transform)))
        change_case.setToolTip("Change the letter case of the selection or all reference lyrics.")
        row.addWidget(change_case)
        row.addStretch(1)
        dialog.body.addLayout(row)
        dialog.finish()
        if dialog.exec():
            self.project.reference_text = editor.toPlainText()
            self._mark_dirty()

    @staticmethod
    def _change_editor_case(editor: QPlainTextEdit, transform: Callable[[str], str]):
        cursor = editor.textCursor()
        selected = cursor.hasSelection()
        if not selected:
            cursor.select(QTextCursor.SelectionType.Document)
        start = cursor.selectionStart()
        value = cursor.selectedText().replace("\u2029", "\n")
        new_value = transform(value)
        if new_value == value:
            return
        cursor.insertText(new_value)
        if selected:
            end = cursor.position()
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)

    def _transcription_settings(self):
        saved = self.settings.value("transcription", {})
        return saved if isinstance(saved, dict) else {}

    def transcribe(self):
        if not self._can_process_media():
            return
        from .transcription import runtime_capabilities

        project = self.project
        settings = self._transcription_settings()
        folder = Path(settings["model_dir"]) if settings.get("model_dir") else None
        dialog = TranscriptionDialog(settings, runtime_capabilities(folder), bool(project.reference_text.strip()), self)
        if not dialog.exec():
            return
        using_reference = dialog.reference.isChecked()
        include_adlibs = bool(project.style.get("show_adlibs", False))
        if (project.cues or (include_adlibs and project.adlibs)) and not self._replace_cues_confirmed(
            "Transcribe audio", adlibs=include_adlibs,
        ):
            return
        config = dialog.settings()
        self.settings.setValue("transcription", config)
        job_id = uuid4().hex
        output = project.cache_dir / f"transcript-{job_id}.json"
        cancel = project.cache_dir / f"cancel-{job_id}"
        reference = project.cache_dir / f"reference-{job_id}.txt" if using_reference else None
        adlibs_output = output.with_suffix(".adlibs.json") if include_adlibs else None
        args = [
            "transcribe", "--media", str(project.media_path), "--output", str(output),
            "--model", config["model"], "--device", config["device"], "--profile", config["profile"],
            "--cache", str(project.cache_dir), "--cancel-file", str(cancel),
        ]
        if adlibs_output is not None:
            args.extend(("--adlibs-output", str(adlibs_output)))
        if project.media_hash:
            args.extend(("--expected-hash", project.media_hash))
        for key in ("language", "model_dir"):
            if config[key]:
                args.extend(("--" + key.replace("_", "-"), config[key]))
        if reference is not None:
            try:
                reference.write_text(project.reference_text, encoding="utf-8")
            except OSError as error:
                self._error("Could not prepare transcription", error)
                return
            args.extend(("--reference", str(reference)))
        self._discard_transcription_job()
        self._transcription_job = TranscriptionJob(
            args, output, reference, cancel, adlibs_output, list(project.cues), list(project.adlibs),
        )
        self.resume_transcription()

    def _can_process_media(self):
        if not self.project:
            return False
        if self._running_task:
            self.statusBar().showMessage("Finish or cancel the current task first.")
            return False
        if not self.project.media_path.is_file():
            self._error("Source media missing", "Use File → Relink media to locate the original file.")
            return False
        return True

    def _discard_transcription_job(self):
        job = self._transcription_job
        if job:
            for path in (job.output, job.adlibs_output, job.marker, job.reference):
                if path is None:
                    continue
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    continue
        self._transcription_job = None
        self.resume.hide()

    def resume_transcription(self):
        job = self._transcription_job
        if job is None or not self._can_process_media():
            return
        project = self.project
        using_reference = job.reference is not None
        try:
            job.marker.unlink(missing_ok=True)
        except OSError as error:
            self._error("Could not resume transcription", error)
            return
        self.resume.hide()

        def done():
            try:
                cues = read_cues(job.output)
                adlibs = read_cues(job.adlibs_output) if job.adlibs_output is not None else None
                if not cues and not adlibs:
                    message = ("Studio couldn’t place the reference lines. Review them in Reference lyrics."
                               if using_reference else "Whisper finished. No speech was detected in the audio.")
                    self.statusBar().showMessage(message, 8500)
                    return
                changed = (
                    (bool(cues) and project.cues != job.original_cues)
                    or (adlibs is not None and project.adlibs != job.original_adlibs)
                )
                if changed and not self._replace_cues_confirmed("Transcription is ready", adlibs=adlibs is not None):
                    return
                if not self._set_cues(cues or project.cues, cues[0].id if cues else None, adlibs=adlibs):
                    return
                title = "Reference captions ready" if using_reference else "Transcription ready"
                message = f"{title} · {len(cues)} cues" if cues else "Ad-libs ready"
                if adlibs:
                    message += f" · {len(adlibs)} ad-libs"
                review_count = sum(cue.alignment_status == "review" for cue in [*cues, *(adlibs or [])])
                if review_count:
                    message += f" · {review_count} to review"
                self.statusBar().showMessage(message, 9000)
            finally:
                self._discard_transcription_job()

        self._start_job("transcription", job.args, done, marker=job.marker)

    def make_waveform(self):
        project = self.project
        if not project or not project.media_path.is_file():
            return
        self._stop_waveform()
        try:
            project.cache_dir.mkdir(exist_ok=True)
        except OSError as error:
            self.statusBar().showMessage(f"Could not prepare waveform and audio playback. {error}")
            return
        digest = project.media_hash[:24] if re.fullmatch(r"[0-9a-fA-F]{64}", project.media_hash) else "source"
        output = project.cache_dir / f"waveform-{digest}.json"
        proxy = project.cache_dir / f"playback-{digest}.wav"
        marker = project.cache_dir / f"cancel-{uuid4().hex}"

        def done():
            if project is not self.project:
                return
            data = json.loads(output.read_text(encoding="utf-8"))
            duration = int(data["duration_ms"])
            raw_peaks = data["peaks"]
            peaks = [
                max((abs(float(part)) for part in value), default=0.0)
                if isinstance(value, (tuple, list)) else abs(float(value))
                for value in raw_peaks
            ]
            self.duration = duration
            self._set_timeline_media(duration, peaks)
            self._position_changed(self.position)
            if self.player and proxy.is_file():
                with proxy.open("rb") as stream:
                    header = stream.read(12)
                if header[:4] not in (b"RIFF", b"RF64") or header[8:] != b"WAVE":
                    raise ValueError("The playback cache is invalid. Rebuild the waveform and playback proxy.")
                self.player.setSource(QUrl.fromLocalFile(str(proxy)))
            elif self.player:
                self.statusBar().showMessage("Could not prepare the local playback proxy.")

        args = [
            "waveform", "--media", str(project.media_path), "--output", str(output),
            "--cache", str(project.cache_dir), "--proxy", str(proxy), "--cancel-file", str(marker),
        ]
        if project.media_hash:
            args.extend(("--expected-hash", project.media_hash))
        self._start_job("waveform", args, done, background=True, marker=marker)

    def _stop_waveform(self):
        process = self._jobs.get("waveform")
        if process is None or process.state() == QProcess.ProcessState.NotRunning:
            return
        process.setProperty("stopReason", "cancelled")
        marker = process.property("cancelMarker")
        if marker:
            try:
                Path(marker).touch(exist_ok=False)
            except OSError:
                pass
            if process.waitForFinished(1200):
                return
        if process.state() != QProcess.ProcessState.NotRunning:
            process.kill()
            process.waitForFinished(600)

    def edit_style(self):
        if not self.project:
            return
        dialog = StyleDialog(self.project.style, self)
        if not dialog.exec():
            return
        style = dialog.settings()
        artwork = style.get("artwork")
        if artwork:
            image = load_artwork(artwork)
            if image.isNull():
                self._error("Artwork could not be loaded", "Choose a supported local image file.")
                return
        self.project.style = style
        index = self.preview_mode.findData(style.get("preset", "centered"))
        self.preview_mode.blockSignals(True)
        self.preview_mode.setCurrentIndex(max(0, index))
        self.preview_mode.blockSignals(False)
        self._render_preview(force=True)
        self._mark_dirty()

    def export(self, *, default_format: str | None = None):
        if not self.project or self._running_task:
            return
        project = self.project
        initial = project.export | {"format": default_format} if default_format else project.export
        dialog = ExportDialog(initial, project.exports_dir, project.name, self)
        if not dialog.exec():
            return
        settings = dialog.settings()
        raw_path = dialog.output.text().strip()
        if not raw_path:
            self._error("Destination required", "Enter a destination for the export.")
            return
        kind = settings["format"]
        target = Path(raw_path).expanduser()
        if not target.is_absolute():
            target = project.exports_dir / target
        if dialog.is_directory_export and target.exists():
            self._error("Destination already exists", "Choose a new package directory.")
            return
        if target.exists():
            answer = QMessageBox.question(
                self, "Replace existing export", f"Replace {target.name}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        targets_media = kind not in ("srt", "vtt", "txt", "csv")
        if targets_media and not self._can_process_media():
            return
        if targets_media and kind not in ("black", "png-sequence", "typemonkey"):
            fonts = font_report(project.style)
            if fonts["missing_families"]:
                missing = ", ".join(fonts["missing_families"])
                answer = QMessageBox.question(
                    self, "Font substitution during export", f"Missing fonts: {missing}. Continue using available fallback fonts?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
        project.export.update(settings)
        if not self.save():
            return
        self._render_preview(force=True)
        args = [
            "export", "--project", str(project.file), "--output", str(target), "--format", kind,
            "--width", str(settings["width"]), "--height", str(settings["height"]), "--fps", str(settings["fps"]),
        ]
        if kind == "ae" and dialog.include_alpha.isChecked():
            args.append("--include-alpha")
        if kind == "srt" and dialog.metadata.isChecked():
            args.append("--metadata")
        marker = project.cache_dir / f"cancel-{uuid4().hex}"
        args.extend(("--cancel-file", str(marker)))

        def done():
            self.statusBar().showMessage(f"Exported {target}", 8500)

        self._start_job("export", args, done, marker=marker)

    def font_report(self):
        if not self.project:
            return
        report = font_report(self.project.style)
        families = ", ".join(report["requested_families"])
        missing = ", ".join(report["missing_families"]) or "None"
        message = QMessageBox(self)
        message.setWindowTitle("Font and compatibility report")
        message.setTextFormat(Qt.TextFormat.PlainText)
        message.setText(
            f"Requested fonts: {families}\n"
            f"Missing fonts: {missing}\n"
            f"Pixel size at 1080p: {report['pixel_size_at_1080p']}\n"
            f"Font weight: {report['weight']}"
        )
        message.exec()

    def preferences(self):
        from .transcription import runtime_capabilities

        dialog = FormDialog("Preferences", self, "Apply")
        form = dialog.form()
        scale = integer(85, 160, self.settings.value("scale", 100, type=int), "%")
        nudge = integer(1, 1000, self.settings.value("nudgeMs", 10, type=int), " ms")
        theme = choices(((name, name) for name in PALETTES), self._theme)
        info = runtime_capabilities()
        available = ", ".join(info.get("available_models", ())) or "No models detected"
        hardware = label(
            f"{info.get('logical_cores', '—')} logical CPU cores · "
            f"{info.get('cuda_devices', 0)} CUDA devices",
            "muted",
        )
        models = label(available, "muted")
        models.setWordWrap(True)
        form.addRow("Theme", theme)
        form.addRow("Text scale", scale)
        form.addRow("Timing nudge", nudge)
        form.addRow("Compute", hardware)
        form.addRow("Local Whisper models", models)
        if info.get("free_disk_gib") is not None:
            form.addRow("Free disk space", label(f"{info['free_disk_gib']:.1f} GB", "muted"))
        dialog.finish()
        if dialog.exec():
            self.set_theme(theme.currentData())
            self._set_scale(scale.value())
            self.settings.setValue("nudgeMs", nudge.value())

    def _start_job(self, task: str, args, done, *, background=False, marker=None):
        command = worker_command(*args)
        process = QProcess(self)
        if self.project:
            process.setProperty("projectRoot", str(self.project.root))
        if marker:
            process.setProperty("cancelMarker", str(marker))
        process.setProgram(command[0])
        process.setArguments(command[1:])
        self._jobs[task] = process
        state = {"output": b"", "stderr": b"", "error": ""}
        if not background:
            self._running_task = task
            self._cancel_marker = marker
            self.progress.setValue(0)
            self.progress.show()
            self.cancel.setEnabled(True)
            self.cancel.show()
            self.pause.setEnabled(True)
            self.pause.setVisible(task == "transcription")
            self.statusBar().showMessage("Starting local processing…")
        elif not self._running_task:
            self.statusBar().showMessage("Preparing local audio playback and waveform…")

        def event(payload):
            if "error" in payload:
                state["error"] = str(payload["error"])
            if self._jobs.get(task) is not process or process.property("stopReason"):
                return
            if not background and isinstance(payload.get("progress"), (int, float)):
                progress = max(0.0, min(1.0, payload["progress"]))
                self.progress.setValue(round(1000 * progress))
            if payload.get("message") and (not background or self._running_task is None):
                self.statusBar().showMessage(str(payload["message"]))

        def read_output(final=False):
            state["output"] += bytes(process.readAllStandardOutput())
            lines = state["output"].split(b"\n")
            state["output"] = b"" if final else lines.pop()
            for line in lines:
                if not line.strip():
                    continue
                try:
                    payload = json.loads(line)
                except (UnicodeError, ValueError):
                    continue
                if isinstance(payload, dict):
                    event(payload)

        def read_errors():
            state["stderr"] = (state["stderr"] + bytes(process.readAllStandardError()))[-8000:]

        def finish(code, status=None):
            read_output(final=True)
            read_errors()
            if marker:
                try:
                    marker.unlink(missing_ok=True)
                except OSError:
                    pass
            if self._jobs.get(task) is not process:
                process.deleteLater()
                return
            self._jobs.pop(task)
            reason = process.property("stopReason")
            process.deleteLater()
            if not background:
                self._running_task = None
                self._cancel_marker = None
                self.progress.hide()
                self.cancel.hide()
                self.pause.hide()
            if reason:
                if background:
                    return
                if task == "transcription" and reason == "paused":
                    self.resume.show()
                    self.statusBar().showMessage("Transcription paused. Resume uses the saved local checkpoint.")
                else:
                    if task == "transcription":
                        self._discard_transcription_job()
                    self.statusBar().showMessage("Processing cancelled.", 6500)
                return
            if code != 0:
                error = state["error"] or state["stderr"].decode(errors="replace").strip()[-1000:] or process.errorString()
                if background:
                    self.statusBar().showMessage(f"Could not prepare waveform and audio playback. {error}")
                else:
                    if task == "transcription":
                        self._discard_transcription_job()
                    self._error("Local processing failed", error)
                return
            try:
                done()
            except (OSError, ValueError, KeyError, TypeError) as error:
                self._error("Could not load processing result", error)

        def process_error(error):
            if error == QProcess.ProcessError.FailedToStart:
                finish(1)

        process.readyReadStandardOutput.connect(read_output)
        process.readyReadStandardError.connect(read_errors)
        process.finished.connect(finish)
        process.errorOccurred.connect(process_error)
        process.start()
        return process

    def _stop_task(self, reason):
        process = self._jobs.get(self._running_task)
        if process is None or process.property("stopReason"):
            return
        process.setProperty("stopReason", reason)
        self.cancel.setEnabled(False)
        self.pause.setEnabled(False)
        self.statusBar().showMessage("Saving transcription progress…" if reason == "paused" else "Cancelling local processing…")
        try:
            if self._cancel_marker:
                self._cancel_marker.touch()
            else:
                process.kill()
        except OSError:
            process.kill()
            return

        def force_stop():
            if process in self._jobs.values() and process.state() != QProcess.ProcessState.NotRunning:
                process.kill()

        QTimer.singleShot(9000, force_stop)

    def pause_task(self):
        self._stop_task("paused")

    def cancel_task(self):
        self._stop_task("cancelled")


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    app = QApplication([APP_NAME])
    app.setApplicationName(APP_NAME)
    icon = QIcon(str(STUDIO_ICON))
    app.setWindowIcon(icon)
    app.setStyle("Fusion")

    splash = startup_splash(APP_NAME, icon)
    splash.show()
    app.processEvents()
    elapsed = QElapsedTimer()
    elapsed.start()
    window = StudioWindow()
    opened = Path(argv[0]) if argv and not argv[0].startswith("-") else None

    def show_window():
        window.show()
        splash.finish(window)
        if opened is not None:
            window._open(opened)

    QTimer.singleShot(max(0, 600 - elapsed.elapsed()), show_window)
    return app.exec()
