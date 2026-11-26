"""Verify desktop theme choices without changing Windows settings."""

import os

import pytest


@pytest.mark.skipif(os.name != 'nt', reason='Windows Qt theme notification path')
def test_system_theme_and_manual_override(tmp_path):
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtWidgets import QApplication

    from lyric_studio.desktop import StudioWindow
    from lyric_studio.desktop_theme import PALETTES

    app = QApplication.instance() or QApplication([])
    if app.platformName() != 'windows':
        pytest.skip('The Windows Qt platform plugin is required to exercise theme notifications')
    hints = app.styleHints()
    settings = QSettings(str(tmp_path / 'test-settings.ini'), QSettings.Format.IniFormat)
    settings.setValue('theme', 'Dark')  # Previous test builds wrote Dark automatically.
    hints.setColorScheme(Qt.ColorScheme.Light)
    windows = []
    try:
        window = StudioWindow(settings=settings)
        windows.append(window)
        assert window.theme_actions['System'].isChecked()
        assert window._palette_name == 'Light'

        hints.setColorScheme(Qt.ColorScheme.Dark)
        app.processEvents()
        assert window._palette_name == 'Dark'
        assert window.cue_delegate.palette == PALETTES['Dark']
        assert settings.value('themePreference') == 'System'

        window.theme_actions['High contrast'].trigger()
        hints.setColorScheme(Qt.ColorScheme.Light)
        app.processEvents()
        assert window._palette_name == 'High contrast'
        reopened = StudioWindow(settings=settings)
        windows.append(reopened)
        assert reopened.theme_actions['High contrast'].isChecked()

        reopened.theme_actions['System'].trigger()
        assert reopened._palette_name == 'Light'
        hints.setColorScheme(Qt.ColorScheme.Dark)
        app.processEvents()
        assert reopened._palette_name == 'Dark'
    finally:
        for window in windows:
            window.close()
            window.deleteLater()
        hints.unsetColorScheme()
