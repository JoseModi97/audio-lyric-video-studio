"""Verify desktop theme choices without changing Windows settings."""

import os

import pytest


@pytest.mark.skipif(os.name != 'nt', reason='Windows Qt theme notification path')
def test_studio_theme_is_persisted_and_independent_of_windows(tmp_path):
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop import StudioWindow
    from lyric_studio.desktop_theme import PALETTES

    app = QApplication.instance() or QApplication([])
    if app.platformName() != 'windows':
        pytest.skip('The Windows Qt platform plugin is required to exercise theme notifications')
    hints = app.styleHints()
    original_palette = app.palette()
    settings = QSettings(str(tmp_path / 'test-settings.ini'), QSettings.Format.IniFormat)
    hints.setColorScheme(Qt.ColorScheme.Light)
    windows = []
    try:
        window = StudioWindow(settings=settings)
        windows.append(window)
        assert set(window.theme_actions) == {'Dark', 'Light'}
        assert window.theme_actions['Dark'].isChecked()
        assert window.theme_picker.currentData() == 'Dark'
        assert settings.value('themePreference') == 'Dark'
        assert app.palette().color(QPalette.ColorRole.Window).name() == PALETTES['Dark'].shell

        window.theme_actions['Light'].trigger()
        assert window.theme_picker.currentData() == 'Light'
        hints.setColorScheme(Qt.ColorScheme.Dark)
        app.processEvents()
        assert window.theme_actions['Light'].isChecked()
        assert window.timeline.palette == PALETTES['Light']
        assert window.preview.palette == PALETTES['Light']
        assert window.cue_delegate.palette == PALETTES['Light']
        assert settings.value('themePreference') == 'Light'
        assert app.palette().color(QPalette.ColorRole.Window).name() == PALETTES['Light'].shell

        reopened = StudioWindow(settings=settings)
        windows.append(reopened)
        assert reopened.theme_actions['Light'].isChecked()
        index = reopened.theme_picker.findData('Dark')
        reopened.theme_picker.setCurrentIndex(index)
        reopened.theme_picker.activated.emit(index)
        assert reopened.theme_actions['Dark'].isChecked()
        assert settings.value('themePreference') == 'Dark'

        for obsolete_theme in ('System', 'High contrast'):
            settings.setValue('themePreference', obsolete_theme)
            migrated = StudioWindow(settings=settings)
            windows.append(migrated)
            assert migrated.theme_actions['Dark'].isChecked()
            assert settings.value('themePreference') == 'Dark'
    finally:
        for window in windows:
            window.close()
            window.deleteLater()
        hints.unsetColorScheme()
        app.setPalette(original_palette)
