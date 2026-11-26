"""Shared Qt lyric composition for preview and final rendering."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QImage, QImageReader, QPainter, QPen,
    QTextCharFormat, QTextLayout, QTextOption,
)

from .project import Cue, local_path


DEFAULT_STYLE = {
    'preset': 'centered', 'font_family': 'Segoe UI', 'fallback_font': 'Arial',
    'font_size': 62, 'font_weight': 700, 'foreground': '#F5F7FC', 'active_color': '#FFFFFF',
    'context_color': '#9AA6BC', 'background': '#0E1420', 'artwork': '', 'alignment': 'center',
    'blur': 1.0, 'shadow': True, 'outline': False, 'fade_ms': 0, 'line_spacing': 1.15,
    'safe_margin': 0.08, 'artwork_crop': 'cover', 'animation': 'none',
}


def load_artwork(path: str | Path) -> QImage:
    if not path:
        return QImage()
    try:
        source = local_path(Path(path))
    except ValueError:
        return QImage()
    reader = QImageReader(str(source))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > 4096:
        size.scale(QSize(4096, 4096), Qt.AspectRatioMode.KeepAspectRatio)
        reader.setScaledSize(size)
    return reader.read()


def artwork_theme(image: QImage) -> dict[str, str]:
    if image.isNull():
        return {name: DEFAULT_STYLE[name] for name in ('background', 'active_color', 'context_color')}
    sample = image.scaled(32, 32, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    colors = Counter(
        tuple((component // 24) * 24 + 12 for component in sample.pixelColor(x, y).getRgb()[:3])
        for x in range(sample.width()) for y in range(sample.height()) if sample.pixelColor(x, y).alpha() > 160
    )
    accent = next((rgb for rgb, _ in colors.most_common(16) if max(rgb) - min(rgb) > 48), (104, 144, 188))
    return {
        'background': QColor(*(round(component * 0.22) for component in accent)).name(),
        'active_color': QColor(*(round(178 + component * 0.3) for component in accent)).name(),
        'context_color': QColor(*(round(96 + component * 0.4) for component in accent)).name(),
    }


def font_report(style: dict) -> dict:
    style = DEFAULT_STYLE | style
    available = set(QFontDatabase.families())
    requested = [style['font_family'], style['fallback_font']]
    return {
        'requested_families': list(dict.fromkeys(requested)),
        'missing_families': sorted(set(requested) - available),
        'pixel_size_at_1080p': style['font_size'], 'weight': style['font_weight'],
        'font_files_included': False,
    }


def _color(value, fallback: str) -> QColor:
    color = QColor(str(value))
    return color if color.isValid() else QColor(fallback)


def _float(style: dict, key: str, lower: float, upper: float) -> float:
    try:
        return max(lower, min(upper, float(style[key])))
    except (TypeError, ValueError):
        return float(DEFAULT_STYLE[key])


def _layout_text(text: str, font: QFont, width: float, spacing: float, alignment, formats=()) -> tuple[QTextLayout, float]:
    layout = QTextLayout(text.replace('\n', '\u2028'), font)
    options = QTextOption()
    options.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    options.setAlignment(alignment)
    layout.setTextOption(options)
    if formats:
        layout.setFormats(formats)
    layout.beginLayout()
    height = 0.0
    while (line := layout.createLine()).isValid():
        line.setLineWidth(width)
        line.setPosition(QPointF(0, height))
        height += line.height() * spacing
    layout.endLayout()
    return layout, height


def _foreground_range(start: int, length: int, color: QColor) -> QTextLayout.FormatRange:
    entry = QTextLayout.FormatRange()
    entry.start = start
    entry.length = length
    entry.format = QTextCharFormat()
    entry.format.setForeground(color)
    return entry


def _word_highlight(cue: Cue, time_ms: int, color: QColor) -> list:
    cursor = 0
    for word in cue.words:
        position = cue.text.lower().find(word.text.strip().lower(), cursor)
        if position < 0:
            continue
        cursor = position + len(word.text.strip())
        if word.start_ms <= time_ms < word.end_ms:
            start = len(cue.text[:position].encode('utf-16-le')) // 2
            length = len(cue.text[position:cursor].encode('utf-16-le')) // 2
            return [_foreground_range(start, length, color)]
    return []


def _draw_caption(painter: QPainter, cue: Cue, box: QRectF, size: int, color: QColor, style: dict, time_ms: int, active: bool) -> None:
    font = QFont()
    font.setFamilies([str(style['font_family']), str(style['fallback_font']), 'Sans Serif'])
    font.setWeight(QFont.Weight.Bold if _float(style, 'font_weight', 100, 900) >= 600 else QFont.Weight.Normal)
    alignment = {'left': Qt.AlignmentFlag.AlignLeft, 'right': Qt.AlignmentFlag.AlignRight}.get(
        style['alignment'], Qt.AlignmentFlag.AlignHCenter,
    )
    spacing = _float(style, 'line_spacing', 0.8, 2.4)
    formats = _word_highlight(cue, time_ms, _color(style.get('karaoke_color', '#67E8C5'), '#67E8C5')) if (
        active and style['preset'] == 'karaoke') else []
    for _ in range(12):
        font.setPixelSize(max(6, size))
        layout, height = _layout_text(cue.text, font, box.width(), spacing, alignment, formats)
        if height <= box.height() or size <= 6:
            break
        size = max(6, int(size * 0.81))
    painter.save()
    painter.setClipRect(box)
    point = QPointF(box.x(), box.y() + max(0.0, (box.height() - height) / 2))
    fade = _float(style, 'fade_ms', 0, 5000)
    if fade and active:
        entrance, exit_mode = style.get('entrance', 'fade'), style.get('exit', 'fade')
        entering = min(1.0, max(0.0, (time_ms - cue.start_ms) / fade))
        leaving = min(1.0, max(0.0, (cue.end_ms - time_ms) / fade))
        opacity = min(entering if entrance != 'none' else 1.0, leaving if exit_mode != 'none' else 1.0)
        painter.setOpacity(opacity)
        if entrance == 'slide' or style['animation'] == 'rise':
            point += QPointF(0, (1.0 - entering) * size * 0.48)
        if exit_mode == 'slide':
            point -= QPointF(0, (1.0 - leaving) * size * 0.48)
    if active and (style['shadow'] or style['outline']):
        shadow, _ = _layout_text(cue.text, font, box.width(), spacing, alignment)
        painter.setPen(QColor(0, 0, 0, 175))
        distance = max(1, size // 24)
        offsets = ((-distance, 0), (distance, 0), (0, -distance), (0, distance)) if style['outline'] else (
            (distance, distance), (distance * 2, distance * 2),
        )
        for x, y in offsets:
            shadow.draw(painter, point + QPointF(x, y))
    if not active and style['preset'] == 'context' and (blur := _float(style, 'blur', 0, 12)):
        radius = blur * size / 26
        mist = QColor(color)
        mist.setAlpha(30)
        painter.setPen(mist)
        for x, y in ((-radius, 0), (radius, 0), (0, -radius), (0, radius)):
            layout.draw(painter, point + QPointF(x, y))
    painter.setPen(color)
    layout.draw(painter, point)
    painter.restore()


def render_frame(cues: list[Cue], time_ms: int, width: int, height: int, style: dict, *,
                 transparent: bool = False, artwork: QImage | None = None, overlay_only: bool = False) -> QImage:
    style = DEFAULT_STYLE | style
    preset = style['preset']
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise ValueError('The requested render canvas is too large.')
    transparent = transparent or preset == 'transparent'
    background = Qt.GlobalColor.black if preset == 'black' or overlay_only else _color(style['background'], '#0E1420')
    image.fill(Qt.GlobalColor.transparent if transparent else background)
    if preset == 'black':
        return image
    artwork = QImage() if overlay_only or transparent else (artwork if artwork is not None else load_artwork(style['artwork']))
    painter = QPainter(image)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing |
                           QPainter.RenderHint.SmoothPixmapTransform)
    margin = _float(style, 'safe_margin', 0.02, 0.32)
    box = QRectF(width * margin, height * margin, width * (1 - 2 * margin), height * (1 - 2 * margin))
    if not artwork.isNull():
        target = QRectF(0, 0, width, height)
        if preset == 'playlist' and width >= height:
            side = min(box.width() * 0.38, box.height() * 0.86)
            target = QRectF(box.x(), (height - side) / 2, side, side)
            box.setLeft(target.right() + width * 0.045)
        fit = Qt.AspectRatioMode.KeepAspectRatio if style['artwork_crop'] == 'contain' else (
            Qt.AspectRatioMode.KeepAspectRatioByExpanding)
        fitted = artwork.size().scaled(target.size().toSize(), fit)
        destination = QRectF(0, 0, fitted.width(), fitted.height())
        destination.moveCenter(target.center())
        painter.save()
        painter.setClipRect(target)
        painter.drawImage(destination, artwork)
        if preset != 'playlist':
            painter.fillRect(target, QColor(0, 0, 0, 114))
        painter.restore()
    index = bisect_right(cues, time_ms, key=lambda cue: cue.start_ms) - 1
    active_index = next((i for i in range(index, -1, -1) if time_ms < cues[i].end_ms), None)
    if active_index is None:
        painter.end()
        return image
    cue = cues[active_index]
    size = round(_float(style, 'font_size', 10, 360) * height / 1080)
    if preset == 'full-screen':
        size = round(size * 1.45)
    centered = QRectF(box.x(), box.y() + box.height() * 0.24, box.width(), box.height() * 0.52)
    context = _color(style['context_color'], '#9AA6BC')
    if preset in ('context', 'playlist') and active_index > 0:
        upper = QRectF(box.x(), box.y(), box.width(), box.height() * 0.22)
        _draw_caption(painter, cues[active_index - 1], upper, max(10, int(size * 0.63)), context, style, time_ms, False)
    if preset in ('context', 'playlist', 'active-next') and active_index + 1 < len(cues):
        lower = QRectF(box.x(), box.y() + box.height() * 0.78, box.width(), box.height() * 0.22)
        _draw_caption(painter, cues[active_index + 1], lower, max(10, int(size * 0.63)), context, style, time_ms, False)
    _draw_caption(painter, cue, centered, max(8, size), _color(style['active_color'], '#FFFFFF'), style, time_ms, True)
    painter.end()
    return image
