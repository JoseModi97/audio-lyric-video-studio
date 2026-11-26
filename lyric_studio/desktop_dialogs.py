from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QFontDatabase
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .exports import DIRECTORY_FORMATS, SUBTITLES
from .visuals import artwork_theme, load_artwork


PRESETS = (
    ("Centered lyric", "centered"),
    ("Context", "context"),
    ("Active lyric only", "active-only"),
    ("Active and next", "active-next"),
    ("Full-screen lyric", "full-screen"),
    ("Artwork and lyrics", "artwork"),
    ("Playlist", "playlist"),
    ("Black background", "black"),
    ("Transparent overlay", "transparent"),
)

FORMATS = (
    ("SRT subtitles", "srt", ".srt"),
    ("WebVTT subtitles", "vtt", ".vtt"),
    ("Plain text transcript", "txt", ".txt"),
    ("Cue timing CSV", "csv", ".csv"),
    ("Black video · MP4", "black", ".mp4"),
    ("Styled video · H.264 MP4", "h264", ".mp4"),
    ("Styled video · H.265 MP4", "h265", ".mp4"),
    ("ProRes · MOV", "prores", ".mov"),
    ("Transparent overlay · WebM", "webm-alpha", ".webm"),
    ("Transparent overlay · MOV", "mov-alpha", ".mov"),
    ("PNG image sequence", "png-sequence", ""),
    ("After Effects package", "ae", ""),
    ("Audio with Word Markers", "typemonkey", ""),
)


def choices(items, current=None):
    combo = QComboBox()
    for title, value in items:
        combo.addItem(title, value)
    index = combo.findData(current)
    if index >= 0:
        combo.setCurrentIndex(index)
    return combo


def integer(minimum, maximum, value, suffix=""):
    widget = QSpinBox()
    widget.lineEdit().setTextMargins(8, 0, 0, 0)
    widget.setRange(minimum, maximum)
    widget.setValue(value)
    widget.setSuffix(suffix)
    return widget


def decimal(minimum, maximum, value, step, suffix=""):
    widget = QDoubleSpinBox()
    widget.lineEdit().setTextMargins(8, 0, 0, 0)
    widget.setRange(minimum, maximum)
    widget.setValue(value)
    widget.setSingleStep(step)
    widget.setSuffix(suffix)
    return widget


class FormDialog(QDialog):
    def __init__(self, title: str, parent=None, accept_label: str | None = None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(470, 0)
        self.body = QVBoxLayout(self)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        if accept_label:
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(accept_label)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

    def form(self):
        form = QFormLayout()
        self.body.addLayout(form)
        return form

    def finish(self):
        self.body.addWidget(self.buttons)


class TranscriptionDialog(FormDialog):
    def __init__(self, settings, capabilities, has_reference: bool, parent=None):
        super().__init__("Transcribe audio", parent, "Transcribe")
        form = self.form()
        profiles = (
            ("Fast CPU", "fast"),
            ("Balanced", "balanced"),
            ("Accurate", "accurate"),
            ("GPU accelerated", "gpu"),
            ("Custom", "custom"),
        )
        proposed = capabilities.get("recommended_profile", "balanced").lower().replace(" ", "-")
        profile = {"fast-cpu": "fast", "gpu-accelerated": "gpu"}.get(proposed, proposed)
        self.profile = choices(profiles, settings.get("profile", profile))
        self.device = choices((("Automatic", "auto"), ("CPU", "cpu"), ("GPU with CPU fallback", "cuda")), settings.get("device", "auto"))
        available = capabilities.get("available_models") or []
        variants = (("Tiny", "tiny"), ("Base", "base"), ("Small", "small"), ("Medium", "medium"), ("Large v3", "large-v3"))
        self.model = choices(
            [(name if key in available else f"{name} (not detected)", key) for name, key in variants],
            settings.get("model", capabilities.get("recommended_model") or "base"),
        )
        self.language = QLineEdit(settings.get("language", ""))
        self.language.setPlaceholderText("Automatic detection")
        self.reference = QCheckBox("Use reference lyrics as final captions")
        self.reference.setChecked(has_reference)
        self.reference.setEnabled(has_reference)
        self.model_dir = QLineEdit(settings.get("model_dir", ""))
        self.model_dir.setPlaceholderText("Use bundled and local models")
        choose_model = QPushButton("Browse…")
        choose_model.clicked.connect(self._browse)
        model_row = QHBoxLayout()
        model_row.addWidget(self.model_dir, 1)
        model_row.addWidget(choose_model)
        form.addRow("Processing profile", self.profile)
        form.addRow("Whisper model", self.model)
        form.addRow("Compute device", self.device)
        form.addRow("Language code", self.language)
        form.addRow("Local model folder", model_row)
        form.addRow(self.reference)
        details = [f"{capabilities['logical_cores']} logical cores"] if capabilities.get("logical_cores") else []
        if capabilities.get("ram_gib"):
            details.append(f"{capabilities['ram_gib']:.1f} GB RAM")
        if capabilities.get("cuda_devices") is not None:
            details.append(f"{capabilities['cuda_devices']} CUDA devices")
        if details:
            label = QLabel(" · ".join(details))
            label.setObjectName("muted")
            label.setWordWrap(True)
            form.addRow(label)
        self.finish()

    def _browse(self):
        directory = QFileDialog.getExistingDirectory(self, "Choose a local Whisper model folder", self.model_dir.text())
        if directory:
            self.model_dir.setText(directory)

    def settings(self):
        return {
            "profile": self.profile.currentData(),
            "model": self.model.currentData(),
            "device": self.device.currentData(),
            "language": self.language.text().strip(),
            "model_dir": self.model_dir.text().strip(),
        }


class StyleDialog(FormDialog):
    def __init__(self, style, parent=None):
        super().__init__("Lyric video style", parent, "Apply style")
        self.original = dict(style)
        self.resize(520, 440)
        tabs = QTabWidget()
        self.body.addWidget(tabs)
        colors_tab = QWidget()
        type_tab = QWidget()
        canvas = QWidget()
        tabs.addTab(canvas, "Canvas")
        tabs.addTab(type_tab, "Type")
        tabs.addTab(colors_tab, "Color")
        canvas_form = QFormLayout(canvas)
        type_form = QFormLayout(type_tab)
        colors_form = QFormLayout(colors_tab)

        self.preset = choices(PRESETS, style.get("preset", "centered"))
        self.artwork = QLineEdit(style.get("artwork", ""))
        self.artwork.setPlaceholderText("Optional artwork file")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        artwork_row = QHBoxLayout()
        artwork_row.addWidget(self.artwork, 1)
        artwork_row.addWidget(browse)
        self.crop = choices((("Fill canvas", "cover"), ("Fit artwork", "contain")), style.get("artwork_crop", "cover"))
        self.safe = decimal(0, 25, float(style.get("safe_margin", 0.10)) * 100, 1, "%")
        self.fade = integer(0, 3000, int(style.get("fade_ms", 0)), " ms")
        self.entrance = choices((("Fade", "fade"), ("Slide", "slide"), ("None", "none")), style.get("entrance", "fade"))
        self.exit = choices((("Fade", "fade"), ("Slide", "slide"), ("None", "none")), style.get("exit", "fade"))
        canvas_form.addRow("Preset", self.preset)
        canvas_form.addRow("Artwork", artwork_row)
        canvas_form.addRow("Artwork crop", self.crop)
        canvas_form.addRow("Title-safe margin", self.safe)
        canvas_form.addRow("Fade duration", self.fade)
        canvas_form.addRow("Caption entrance", self.entrance)
        canvas_form.addRow("Caption exit", self.exit)

        self.font = self._fonts(style.get("font_family", "Segoe UI"))
        self.fallback = self._fonts(style.get("fallback_font", "Arial"))
        self.size = integer(12, 250, int(style.get("font_size", 62)), " px")
        self.weight = choices((("Regular", 400), ("Semibold", 600), ("Bold", 700), ("Black", 900)), style.get("font_weight", 700))
        self.alignment = choices((("Left", "left"), ("Center", "center"), ("Right", "right")), style.get("alignment", "center"))
        self.spacing = decimal(0.75, 2.50, float(style.get("line_spacing", 1.12)), 0.05)
        self.blur = decimal(0, 32, float(style.get("blur", 5)), 0.5)
        self.outline = decimal(0, 24, float(style.get("outline", 1)), 0.5)
        self.shadow = decimal(0, 32, float(style.get("shadow", 4)), 0.5)
        type_form.addRow("Font family", self.font)
        type_form.addRow("Fallback font", self.fallback)
        type_form.addRow("Font size at 1080p", self.size)
        type_form.addRow("Weight", self.weight)
        type_form.addRow("Alignment", self.alignment)
        type_form.addRow("Line spacing", self.spacing)
        type_form.addRow("Context blur", self.blur)
        type_form.addRow("Outline", self.outline)
        type_form.addRow("Shadow", self.shadow)

        color_defaults = {
            "foreground": "#f5f7fc", "active_color": "#ffffff",
            "context_color": "#9aa6bc", "background": "#0e1420",
        }
        self.colors = {}
        for title, key in (
            ("Lyrics", "foreground"), ("Active lyric", "active_color"),
            ("Context", "context_color"), ("Background", "background"),
        ):
            line = QLineEdit(style.get(key, color_defaults[key]))
            self.colors[key] = line
            picker = QPushButton("Pick…")
            picker.clicked.connect(lambda checked=False, target=line: self._choose_color(target))
            row = QHBoxLayout()
            row.addWidget(line, 1)
            row.addWidget(picker)
            colors_form.addRow(title, row)
        palette = QPushButton("Suggest from artwork")
        palette.clicked.connect(self._palette)
        reset = QPushButton("Reset colors")
        reset.clicked.connect(lambda: [self.colors[key].setText(value) for key, value in color_defaults.items()])
        palette_row = QHBoxLayout()
        palette_row.addWidget(palette)
        palette_row.addWidget(reset)
        colors_form.addRow(palette_row)
        self.finish()

    @staticmethod
    def _fonts(current: str):
        fonts = QComboBox()
        fonts.setEditable(True)
        fonts.addItems(QFontDatabase.families())
        fonts.setCurrentText(current)
        return fonts

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose artwork", self.artwork.text(), "Images (*.png *.jpg *.jpeg *.webp *.tif *.tiff *.bmp);;All files (*)")
        if path:
            self.artwork.setText(path)

    def _choose_color(self, target):
        color = QColorDialog.getColor(QColor(target.text()), self, "Choose color")
        if color.isValid():
            target.setText(color.name())

    def _palette(self):
        image = load_artwork(self.artwork.text())
        if image.isNull():
            return
        for key, value in artwork_theme(image).items():
            self.colors[key].setText(value)
        self.colors["foreground"].setText("#ffffff")

    def settings(self):
        result = dict(self.original)
        result.update(
            preset=self.preset.currentData(), artwork=self.artwork.text().strip(),
            artwork_crop=self.crop.currentData(), safe_margin=self.safe.value() / 100,
            fade_ms=self.fade.value(), font_family=self.font.currentText().strip(),
            fallback_font=self.fallback.currentText().strip(), font_size=self.size.value(),
            font_weight=self.weight.currentData(), alignment=self.alignment.currentData(),
            line_spacing=self.spacing.value(), blur=self.blur.value(), outline=self.outline.value(),
            shadow=self.shadow.value(), entrance=self.entrance.currentData(), exit=self.exit.currentData(),
        )
        result.update({key: field.text().strip() for key, field in self.colors.items() if QColor(field.text().strip()).isValid()})
        return result


class ExportDialog(FormDialog):
    def __init__(self, previous, exports_dir: Path, name: str, parent=None):
        super().__init__("Export", parent, "Export")
        self.exports_dir = exports_dir
        # Project names can come from an imported file and are never destinations.
        self.name = ''.join('_' if character in '<>:"/\\|?*' or ord(character) < 32 else character
                            for character in name).strip(' .') or 'lyrics'
        self.export_form = form = self.form()
        self.format = choices(((title, key) for title, key, suffix in FORMATS), previous.get("format", "srt"))
        self.canvas = choices(
            (("16:9 1080p", (1920, 1080)), ("16:9 4K", (3840, 2160)), ("9:16 1080p", (1080, 1920)), ("9:16 4K", (2160, 3840)), ("1:1", (1080, 1080)), ("Custom", None)),
            (previous.get("width", 1920), previous.get("height", 1080)),
        )
        if self.canvas.findData((previous.get("width", 1920), previous.get("height", 1080))) < 0:
            self.canvas.setCurrentIndex(self.canvas.count() - 1)
        self.width = integer(16, 7680, int(previous.get("width", 1920)), " px")
        self.height = integer(16, 7680, int(previous.get("height", 1080)), " px")
        self.fps = decimal(1, 120, float(previous.get("fps", 30)), 1)
        self.encoder = choices((("Automatic (hardware when supported)", "auto"), ("CPU", "cpu")), previous.get("encoder", "auto"))
        self.audio_codec = QComboBox()
        self.previous_codec = previous.get("audio_codec", "auto")
        self.audio_bitrate = integer(32, 512, int(previous.get("audio_bitrate", 192)), " kb/s")
        self.include_alpha = QCheckBox("Include transparent overlay")
        self.include_alpha.setChecked(bool(previous.get("include_alpha", False)))
        self.metadata = QCheckBox("Include an alignment metadata companion")
        self.metadata.setChecked(bool(previous.get("metadata", False)))
        self.marker_help = QLabel("Exports audio.wav with one marker per word and lyrics.txt in the same order.")
        self.marker_help.setObjectName("muted")
        self.marker_help.setWordWrap(True)
        self.output = QLineEdit()
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        output_row = QHBoxLayout()
        output_row.addWidget(self.output, 1)
        output_row.addWidget(browse)
        form.addRow("Format", self.format)
        form.addRow(self.marker_help)
        form.addRow("Canvas", self.canvas)
        form.addRow("Width", self.width)
        form.addRow("Height", self.height)
        form.addRow("Frame rate", self.fps)
        form.addRow("Video encoding", self.encoder)
        form.addRow("Audio codec", self.audio_codec)
        form.addRow("Audio bitrate", self.audio_bitrate)
        form.addRow(self.include_alpha)
        form.addRow(self.metadata)
        form.addRow("Destination", output_row)
        self.canvas.currentIndexChanged.connect(self._apply_canvas)
        self.format.currentIndexChanged.connect(self._apply_format)
        self._apply_format()
        self.finish()

    @property
    def selected(self):
        return next(item for item in FORMATS if item[1] == self.format.currentData())

    @property
    def is_directory_export(self):
        return self.selected[1] in DIRECTORY_FORMATS

    def _apply_canvas(self, index):
        canvas = self.canvas.currentData()
        if canvas:
            self.width.setValue(canvas[0])
            self.height.setValue(canvas[1])

    def _apply_format(self, index=None):
        _, key, suffix = self.selected
        is_markers = key == "typemonkey"
        uses_video = key not in SUBTITLES and not is_markers
        uses_audio = key in ("h264", "h265", "black", "prores")
        self.export_form.setRowVisible(self.marker_help, is_markers)
        for control in (self.canvas, self.width, self.height, self.fps, self.encoder, self.audio_codec, self.audio_bitrate):
            self.export_form.setRowVisible(control, not is_markers)
        for widget in (self.canvas, self.width, self.height, self.fps):
            widget.setEnabled(uses_video)
        for widget in (self.audio_codec, self.audio_bitrate):
            widget.setEnabled(uses_audio)
        self.encoder.setEnabled(key in ("black", "h264", "h265", "ae"))
        self.include_alpha.setVisible(key == "ae")
        self.metadata.setVisible(key == "srt")
        selected_codec = self.audio_codec.currentData() or self.previous_codec
        self.audio_codec.clear()
        self.audio_codec.addItem("Automatic", "auto")
        if uses_audio:
            self.audio_codec.addItem("AAC", "aac")
            self.audio_codec.addItem("PCM" if key == "prores" else "ALAC", "pcm_s16le" if key == "prores" else "alac")
        self.audio_codec.setCurrentIndex(max(0, self.audio_codec.findData(selected_codec)))
        if self.is_directory_export:
            folder = {"ae": "after-effects", "png-sequence": "frames", "typemonkey": "word-markers"}[key]
            filename = f"{self.name}-{folder}"
        else:
            filename = f"{self.name}{suffix}"
        self.output.setText(str(self.exports_dir / filename))

    def _browse(self):
        title, key, suffix = self.selected
        if self.is_directory_export:
            parent = QFileDialog.getExistingDirectory(self, "Choose a parent directory", str(self.exports_dir))
            if parent:
                self.output.setText(str(Path(parent) / Path(self.output.text()).name))
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export", self.output.text(), f"{title} (*{suffix})")
        if path:
            self.output.setText(path)

    def settings(self):
        return {
            "format": self.format.currentData(), "width": self.width.value(), "height": self.height.value(),
            "fps": self.fps.value(), "audio_codec": self.audio_codec.currentData(),
            "audio_bitrate": self.audio_bitrate.value(), "encoder": self.encoder.currentData(),
            "include_alpha": self.include_alpha.isChecked(),
            "metadata": self.metadata.isChecked(),
        }
