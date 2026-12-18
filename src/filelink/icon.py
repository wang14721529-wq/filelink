"""Programmatic FileLink application icon rendered with QPainter."""

from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPixmap

BG_TOP = QColor("#1B2A41")
BG_BOT = QColor("#273E63")
ACCENT = QColor("#4FC3F7")
ACCENT2 = QColor("#7BE39C")
WHITE = QColor("#F2F6FC")
DARK = QColor("#101A2B")


def make_pixmap(px: int = 256) -> QPixmap:
    """Render a ``px`` x ``px`` FileLink icon showing desktop/mobile transfer arrows."""
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    s = float(px)

    grad = QLinearGradient(0, 0, s, s)
    grad.setColorAt(0.0, BG_TOP)
    grad.setColorAt(1.0, BG_BOT)
    bg = QPainterPath()
    bg.addRoundedRect(QRectF(s * 0.02, s * 0.02, s * 0.96, s * 0.96), s * 0.20, s * 0.20)
    painter.fillPath(bg, QBrush(grad))
    painter.setPen(Qt.PenStyle.NoPen)

    # Desktop monitor (top)
    painter.setBrush(WHITE)
    painter.drawRoundedRect(QRectF(s * 0.17, s * 0.06, s * 0.66, s * 0.29), s * 0.045, s * 0.045)
    painter.setBrush(DARK)
    painter.drawRoundedRect(QRectF(s * 0.215, s * 0.09, s * 0.57, s * 0.21), s * 0.02, s * 0.02)
    painter.setBrush(ACCENT)
    painter.drawRect(QRectF(s * 0.38, s * 0.135, s * 0.085, s * 0.12))
    painter.setBrush(ACCENT2)
    painter.drawRect(QRectF(s * 0.505, s * 0.165, s * 0.085, s * 0.09))
    painter.setBrush(WHITE)
    painter.drawRoundedRect(QRectF(s * 0.45, s * 0.35, s * 0.10, s * 0.045), s * 0.015, s * 0.015)
    painter.drawRoundedRect(QRectF(s * 0.34, s * 0.395, s * 0.32, s * 0.032), s * 0.015, s * 0.015)

    # Mobile phone (bottom)
    painter.setBrush(WHITE)
    painter.drawRoundedRect(QRectF(s * 0.35, s * 0.68, s * 0.30, s * 0.27), s * 0.055, s * 0.055)
    painter.setBrush(DARK)
    painter.drawRoundedRect(QRectF(s * 0.375, s * 0.703, s * 0.25, s * 0.224), s * 0.032, s * 0.032)

    pen = painter.pen()
    pen.setColor(ACCENT2)
    pen.setWidthF(s * 0.030)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    check = QPainterPath()
    check.moveTo(s * 0.43, s * 0.795)
    check.lineTo(s * 0.472, s * 0.838)
    check.lineTo(s * 0.558, s * 0.752)
    painter.drawPath(check)
    painter.setPen(Qt.PenStyle.NoPen)

    # Bidirectional transfer arrows (middle)
    up = QPainterPath()
    up.moveTo(s * 0.31, s * 0.470)
    up.lineTo(s * 0.68, s * 0.470)
    up.lineTo(s * 0.68, s * 0.432)
    up.lineTo(s * 0.79, s * 0.500)
    up.lineTo(s * 0.68, s * 0.568)
    up.lineTo(s * 0.68, s * 0.530)
    up.lineTo(s * 0.31, s * 0.530)
    up.closeSubpath()
    painter.fillPath(up, QBrush(ACCENT))

    dn = QPainterPath()
    dn.moveTo(s * 0.69, s * 0.555)
    dn.lineTo(s * 0.32, s * 0.555)
    dn.lineTo(s * 0.32, s * 0.517)
    dn.lineTo(s * 0.21, s * 0.585)
    dn.lineTo(s * 0.32, s * 0.653)
    dn.lineTo(s * 0.32, s * 0.615)
    dn.lineTo(s * 0.69, s * 0.615)
    dn.closeSubpath()
    painter.fillPath(dn, QBrush(ACCENT2))

    painter.end()
    return pixmap
