"""Branded desktop startup screen."""

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QSplashScreen


def startup_splash(title: str, icon: QIcon) -> QSplashScreen:
    size = QSize(460, 216)
    screen = QGuiApplication.primaryScreen()
    scale = screen.devicePixelRatio() if screen else 1
    artwork = QPixmap(size * scale)
    artwork.setDevicePixelRatio(scale)
    artwork.fill(Qt.GlobalColor.transparent)

    painter = QPainter(artwork)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.setPen(QPen(QColor("#3a3a43"), 1))
    painter.setBrush(QColor("#191a21"))
    painter.drawRoundedRect(QRectF(0.5, 0.5, size.width() - 1, size.height() - 1), 19, 19)
    icon.paint(painter, QRect((size.width() - 76) // 2, 21, 76, 76))

    font = QFont("Segoe UI")
    font.setPixelSize(24)
    font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(font)
    painter.setPen(QColor("#f6f5f9"))
    painter.drawText(QRect(20, 103, size.width() - 40, 41), Qt.AlignmentFlag.AlignCenter, title)

    font.setPixelSize(14)
    font.setWeight(QFont.Weight.Normal)
    painter.setFont(font)
    painter.setPen(QColor("#bfbfca"))
    painter.drawText(QRect(20, 151, size.width() - 40, 30), Qt.AlignmentFlag.AlignCenter, "Starting Studio…")
    painter.end()

    splash = QSplashScreen(screen, artwork) if screen else QSplashScreen(artwork)
    splash.setAccessibleName(f"{title} startup")
    return splash
