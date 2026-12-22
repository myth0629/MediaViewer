"""앱 아이콘 로더, 벡터 UI 아이콘(QPainter), 사이드바 델리게이트."""
from __future__ import annotations

import math
import sys
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QStyle, QStyledItemDelegate

COUNT_ROLE = Qt.ItemDataRole.UserRole + 2
HEADER_ROLE = Qt.ItemDataRole.UserRole + 3
ICON_ROLE = Qt.ItemDataRole.UserRole + 4   # 사이드바 줄 앞에 그릴 아이콘 이름

_ICON_CACHE: dict[tuple, QIcon] = {}
_APP_ICON: QIcon | None = None


def _asset_path(name: str) -> Path:
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        cand = base / "mangaviewer" / "assets" / name
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent / "assets" / name


def app_icon() -> QIcon:
    global _APP_ICON
    if _APP_ICON is None:
        ic = QIcon()
        for fname in ("icon.ico", "icon.png"):
            p = _asset_path(fname)
            if p.exists():
                ic.addFile(str(p))
        _APP_ICON = ic
    return _APP_ICON


def app_pixmap(size: int = 64) -> QPixmap:
    p = _asset_path("icon.png")
    if p.exists():
        pm = QPixmap(str(p))
        if not pm.isNull():
            return pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    return QPixmap()


def draw_star(p: QPainter, rect: QRectF, filled: bool, color: QColor, radius: float | None = None):
    """사각형의 시각적 정중앙에 5각 별을 그린다 (폰트 글리프 오프셋 제거)."""
    r_out = radius if radius is not None else min(rect.width(), rect.height()) * 0.34
    r_in = r_out * 0.44
    cx = rect.center().x()
    # 5각 별은 위 꼭짓점(-r_out)과 아래 두 꼭짓점(+r_out*cos36°)의 비대칭을 보정해야 정중앙으로 보임
    cy = rect.center().y() + r_out * 0.095
    pts = []
    for i in range(10):
        r = r_out if i % 2 == 0 else r_in
        a = -math.pi / 2 + i * math.pi / 5
        pts.append(QPointF(cx + r * math.cos(a), cy + r * math.sin(a)))
    path = QPainterPath()
    path.moveTo(pts[0])
    for pt in pts[1:]:
        path.lineTo(pt)
    path.closeSubpath()
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(color, max(1.2, r_out * 0.2), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(color if filled else Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    p.restore()


def draw_eye(p: QPainter, rect: QRectF, color: QColor):
    """사각형 정중앙에 미니멀한 눈 아이콘을 그린다 (본 영상 표시용)."""
    cx, cy = rect.center().x(), rect.center().y()
    rx = rect.width() * 0.29
    ry = rect.height() * 0.19
    path = QPainterPath()
    path.moveTo(cx - rx, cy)
    path.quadTo(cx, cy - ry * 1.9, cx + rx, cy)
    path.quadTo(cx, cy + ry * 1.9, cx - rx, cy)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(color, 1.45, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawEllipse(QPointF(cx, cy), max(1.9, rx * 0.28), max(1.9, rx * 0.28))
    p.restore()


# ── 벡터 아이콘 (24×24 좌표계, 1.75px 스트로크) ─────────────
def _draw_glyph(p: QPainter, name: str, color: QColor):
    pen = QPen(color, 1.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if name == "book":
        # 열린 책
        path = QPainterPath()
        path.moveTo(12, 6.5)
        path.cubicTo(9.5, 5.2, 6.2, 5.2, 3.5, 6.2)
        path.lineTo(3.5, 18.2)
        path.cubicTo(6.2, 17.2, 9.5, 17.2, 12, 18.8)
        path.cubicTo(14.5, 17.2, 17.8, 17.2, 20.5, 18.2)
        path.lineTo(20.5, 6.2)
        path.cubicTo(17.8, 5.2, 14.5, 5.2, 12, 6.5)
        p.drawPath(path)
        p.drawLine(QPointF(12, 6.5), QPointF(12, 18.8))

    elif name == "film":
        # 미니멀 비디오 프레임 + 재생 삼각형
        p.drawRoundedRect(QRectF(3.2, 4.8, 17.6, 14.4), 3.0, 3.0)
        tri = QPainterPath()
        tri.moveTo(10.0, 8.8)
        tri.lineTo(15.6, 12.0)
        tri.lineTo(10.0, 15.2)
        tri.closeSubpath()
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(tri)

    elif name in ("folder", "folder_plus"):
        path = QPainterPath()
        path.moveTo(3.2, 7.2)
        path.lineTo(3.2, 18.2)
        path.quadTo(3.2, 19.5, 4.5, 19.5)
        path.lineTo(19.5, 19.5)
        path.quadTo(20.8, 19.5, 20.8, 18.2)
        path.lineTo(20.8, 9.2)
        path.quadTo(20.8, 7.9, 19.5, 7.9)
        path.lineTo(11.8, 7.9)
        path.lineTo(9.8, 5.5)
        path.lineTo(4.5, 5.5)
        path.quadTo(3.2, 5.5, 3.2, 7.2)
        p.drawPath(path)
        if name == "folder_plus":
            p.drawLine(QPointF(12, 11.2), QPointF(12, 16.2))
            p.drawLine(QPointF(9.5, 13.7), QPointF(14.5, 13.7))

    elif name == "refresh":
        p.drawArc(QRectF(4.5, 4.5, 15.0, 15.0), 35 * 16, 290 * 16)
        p.drawLine(QPointF(17.2, 4.6), QPointF(18.5, 8.4))
        p.drawLine(QPointF(14.5, 8.2), QPointF(18.5, 8.4))

    elif name == "search":
        p.drawEllipse(QPointF(10.5, 10.5), 6.0, 6.0)
        p.drawLine(QPointF(15.0, 15.0), QPointF(19.8, 19.8))

    elif name == "grid":
        for x in (4.2, 13.3):
            for y in (4.2, 13.3):
                p.drawRoundedRect(QRectF(x, y, 6.5, 6.5), 1.6, 1.6)

    elif name == "list":
        for y in (6.5, 12.0, 17.5):
            p.drawLine(QPointF(8.2, y), QPointF(19.8, y))
            p.drawPoint(QPointF(4.6, y))

    elif name == "sort_asc":
        p.drawLine(QPointF(8.0, 18.5), QPointF(8.0, 5.5))
        p.drawLine(QPointF(4.8, 8.7), QPointF(8.0, 5.5))
        p.drawLine(QPointF(11.2, 8.7), QPointF(8.0, 5.5))
        p.drawLine(QPointF(14.2, 7.5), QPointF(19.5, 7.5))
        p.drawLine(QPointF(14.2, 12.0), QPointF(18.0, 12.0))
        p.drawLine(QPointF(14.2, 16.5), QPointF(16.5, 16.5))

    elif name == "sort_desc":
        p.drawLine(QPointF(8.0, 5.5), QPointF(8.0, 18.5))
        p.drawLine(QPointF(4.8, 15.3), QPointF(8.0, 18.5))
        p.drawLine(QPointF(11.2, 15.3), QPointF(8.0, 18.5))
        p.drawLine(QPointF(14.2, 7.5), QPointF(19.5, 7.5))
        p.drawLine(QPointF(14.2, 12.0), QPointF(18.0, 12.0))
        p.drawLine(QPointF(14.2, 16.5), QPointF(16.5, 16.5))

    elif name == "update":
        p.drawEllipse(QPointF(12.0, 12.0), 8.2, 8.2)
        p.drawLine(QPointF(12.0, 15.8), QPointF(12.0, 8.2))
        p.drawLine(QPointF(8.8, 11.2), QPointF(12.0, 8.2))
        p.drawLine(QPointF(15.2, 11.2), QPointF(12.0, 8.2))

    elif name == "settings":
        p.drawEllipse(QPointF(12.0, 12.0), 3.1, 3.1)
        for i in range(8):
            a = i * math.pi / 4.0
            r1, r2 = 6.2, 8.4
            p.drawLine(QPointF(12 + math.cos(a) * r1, 12 + math.sin(a) * r1),
                       QPointF(12 + math.cos(a) * r2, 12 + math.sin(a) * r2))
        p.drawEllipse(QPointF(12.0, 12.0), 6.3, 6.3)

    elif name == "arrow_left":
        p.drawLine(QPointF(18.5, 12.0), QPointF(5.5, 12.0))
        p.drawLine(QPointF(10.8, 6.8), QPointF(5.5, 12.0))
        p.drawLine(QPointF(10.8, 17.2), QPointF(5.5, 12.0))

    elif name in ("star", "star_filled"):
        pts = []
        for i in range(10):
            r = 8.4 if i % 2 == 0 else 3.7
            a = -math.pi / 2 + i * math.pi / 5
            pts.append(QPointF(12.0 + r * math.cos(a), 12.8 + r * math.sin(a)))
        path = QPainterPath()
        path.moveTo(pts[0])
        for pt in pts[1:]:
            path.lineTo(pt)
        path.closeSubpath()
        if name == "star_filled":
            p.setBrush(color)
        p.drawPath(path)

    elif name == "fullscreen":
        for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            cx, cy = 12 + sx * 7.2, 12 + sy * 7.2
            p.drawLine(QPointF(cx, cy), QPointF(cx - sx * 4.0, cy))
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy - sy * 4.0))

    elif name == "prev_vol":
        p.drawLine(QPointF(6.2, 6.2), QPointF(6.2, 17.8))
        tri = QPainterPath()
        tri.moveTo(17.8, 6.6)
        tri.lineTo(10.0, 12.0)
        tri.lineTo(17.8, 17.4)
        tri.closeSubpath()
        p.drawPath(tri)

    elif name == "next_vol":
        p.drawLine(QPointF(17.8, 6.2), QPointF(17.8, 17.8))
        tri = QPainterPath()
        tri.moveTo(6.2, 6.6)
        tri.lineTo(14.0, 12.0)
        tri.lineTo(6.2, 17.4)
        tri.closeSubpath()
        p.drawPath(tri)

    elif name == "sparkle":
        path = QPainterPath()
        path.moveTo(12, 3.8)
        path.quadTo(12.6, 11.4, 20.2, 12)
        path.quadTo(12.6, 12.6, 12, 20.2)
        path.quadTo(11.4, 12.6, 3.8, 12)
        path.quadTo(11.4, 11.4, 12, 3.8)
        path.closeSubpath()
        p.drawPath(path)

    elif name == "play":
        tri = QPainterPath()
        tri.moveTo(7.5, 5.5)
        tri.lineTo(18.5, 12.0)
        tri.lineTo(7.5, 18.5)
        tri.closeSubpath()
        p.drawPath(tri)

    elif name == "pause":
        p.drawRoundedRect(QRectF(6.4, 5.5, 3.6, 13.0), 1.0, 1.0)
        p.drawRoundedRect(QRectF(14.0, 5.5, 3.6, 13.0), 1.0, 1.0)

    elif name == "tag":
        path = QPainterPath()
        path.moveTo(4.2, 4.2)
        path.lineTo(11.6, 4.2)
        path.lineTo(19.8, 12.4)
        path.quadTo(20.6, 13.2, 19.8, 14.0)
        path.lineTo(14.0, 19.8)
        path.quadTo(13.2, 20.6, 12.4, 19.8)
        path.lineTo(4.2, 11.6)
        path.closeSubpath()
        p.drawPath(path)
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(8.4, 8.4), 1.3, 1.3)

    elif name == "playlist":
        p.drawLine(QPointF(4.2, 6.5), QPointF(19.0, 6.5))
        p.drawLine(QPointF(4.2, 11.5), QPointF(14.5, 11.5))
        p.drawLine(QPointF(4.2, 16.5), QPointF(11.5, 16.5))
        tri = QPainterPath()
        tri.moveTo(15.2, 13.2)
        tri.lineTo(20.4, 16.2)
        tri.lineTo(15.2, 19.2)
        tri.closeSubpath()
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(tri)

    elif name == "plus":
        p.drawLine(QPointF(12.0, 5.5), QPointF(12.0, 18.5))
        p.drawLine(QPointF(5.5, 12.0), QPointF(18.5, 12.0))

    elif name == "arrow_up":
        p.drawLine(QPointF(12.0, 18.5), QPointF(12.0, 5.5))
        p.drawLine(QPointF(6.8, 10.7), QPointF(12.0, 5.5))
        p.drawLine(QPointF(17.2, 10.7), QPointF(12.0, 5.5))

    elif name == "arrow_down":
        p.drawLine(QPointF(12.0, 5.5), QPointF(12.0, 18.5))
        p.drawLine(QPointF(6.8, 13.3), QPointF(12.0, 18.5))
        p.drawLine(QPointF(17.2, 13.3), QPointF(12.0, 18.5))

    elif name == "trash":
        p.drawLine(QPointF(4.8, 6.8), QPointF(19.2, 6.8))
        p.drawLine(QPointF(9.2, 4.4), QPointF(14.8, 4.4))
        p.drawRoundedRect(QRectF(6.5, 6.8, 11.0, 12.8), 1.8, 1.8)
        p.drawLine(QPointF(10.0, 10.2), QPointF(10.0, 16.2))
        p.drawLine(QPointF(14.0, 10.2), QPointF(14.0, 16.2))

    elif name == "panel_left":
        p.drawRoundedRect(QRectF(3.5, 4.5, 17.0, 15.0), 2.5, 2.5)
        p.drawLine(QPointF(9.2, 4.5), QPointF(9.2, 19.5))

    elif name == "close":
        p.drawLine(QPointF(7.0, 7.0), QPointF(17.0, 17.0))
        p.drawLine(QPointF(17.0, 7.0), QPointF(7.0, 17.0))

    elif name == "shuffle":
        path1 = QPainterPath()
        path1.moveTo(3.8, 17.0)
        path1.cubicTo(9.5, 17.0, 11.5, 7.0, 19.2, 7.0)
        p.drawPath(path1)
        path2 = QPainterPath()
        path2.moveTo(3.8, 7.0)
        path2.cubicTo(9.5, 7.0, 11.5, 17.0, 19.2, 17.0)
        p.drawPath(path2)
        p.drawLine(QPointF(16.6, 4.6), QPointF(19.5, 7.0))
        p.drawLine(QPointF(16.6, 9.4), QPointF(19.5, 7.0))
        p.drawLine(QPointF(16.6, 14.6), QPointF(19.5, 17.0))
        p.drawLine(QPointF(16.6, 19.4), QPointF(19.5, 17.0))

    elif name in ("bookmark", "bookmark_filled"):
        path = QPainterPath()
        path.moveTo(6.5, 4.2)
        path.lineTo(17.5, 4.2)
        path.quadTo(18.5, 4.2, 18.5, 5.2)
        path.lineTo(18.5, 19.8)
        path.lineTo(12.0, 15.6)
        path.lineTo(5.5, 19.8)
        path.lineTo(5.5, 5.2)
        path.quadTo(5.5, 4.2, 6.5, 4.2)
        path.closeSubpath()
        if name == "bookmark_filled":
            p.setBrush(color)
        p.drawPath(path)

    elif name == "help":
        p.drawEllipse(QPointF(12.0, 12.0), 8.4, 8.4)
        arc = QPainterPath()
        arc.moveTo(9.5, 9.5)
        arc.cubicTo(9.5, 7.2, 14.5, 7.2, 14.5, 9.6)
        arc.cubicTo(14.5, 11.5, 12.0, 11.6, 12.0, 13.5)
        p.drawPath(arc)
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(12.0, 16.5), 1.05, 1.05)

    elif name == "pin":
        # 미니멀 압정 (대각선)
        p.drawLine(QPointF(14.5, 4.5), QPointF(19.5, 9.5))
        p.drawLine(QPointF(15.5, 5.5), QPointF(10.5, 10.5))
        p.drawLine(QPointF(18.5, 8.5), QPointF(13.5, 13.5))
        p.drawLine(QPointF(8.0, 9.5), QPointF(14.5, 16.0))
        p.drawLine(QPointF(11.0, 13.0), QPointF(5.0, 19.0))

    elif name == "volume":
        path = QPainterPath()
        path.moveTo(4.5, 9.5)
        path.lineTo(8.5, 9.5)
        path.lineTo(13.2, 5.5)
        path.lineTo(13.2, 18.5)
        path.lineTo(8.5, 14.5)
        path.lineTo(4.5, 14.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawArc(QRectF(14.0, 8.2, 4.2, 7.6), -55 * 16, 110 * 16)
        p.drawArc(QRectF(15.6, 5.8, 5.6, 12.4), -55 * 16, 110 * 16)

    elif name == "volume_mute":
        path = QPainterPath()
        path.moveTo(4.5, 9.5)
        path.lineTo(8.5, 9.5)
        path.lineTo(13.2, 5.5)
        path.lineTo(13.2, 18.5)
        path.lineTo(8.5, 14.5)
        path.lineTo(4.5, 14.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(16.0, 9.2), QPointF(20.6, 14.8))
        p.drawLine(QPointF(20.6, 9.2), QPointF(16.0, 14.8))

    elif name == "repeat":
        p.drawArc(QRectF(4.6, 5.5, 14.8, 13.0), 30 * 16, 145 * 16)
        p.drawLine(QPointF(16.5, 4.2), QPointF(19.4, 6.8))
        p.drawLine(QPointF(16.2, 8.6), QPointF(19.4, 6.8))
        p.drawArc(QRectF(4.6, 5.5, 14.8, 13.0), 210 * 16, 145 * 16)
        p.drawLine(QPointF(7.5, 19.8), QPointF(4.6, 17.2))
        p.drawLine(QPointF(7.8, 15.4), QPointF(4.6, 17.2))

    elif name == "subtitles":
        p.drawRoundedRect(QRectF(3.5, 5.5, 17.0, 13.0), 2.5, 2.5)
        p.drawLine(QPointF(7.0, 13.0), QPointF(11.5, 13.0))
        p.drawLine(QPointF(14.0, 13.0), QPointF(17.0, 13.0))
        p.drawLine(QPointF(7.0, 15.8), QPointF(10.0, 15.8))
        p.drawLine(QPointF(12.2, 15.8), QPointF(17.0, 15.8))

    elif name == "more":
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        for x in (6.0, 12.0, 18.0):
            p.drawEllipse(QPointF(x, 12.0), 1.7, 1.7)

    elif name == "external":
        p.drawLine(QPointF(14.0, 5.0), QPointF(19.0, 5.0))
        p.drawLine(QPointF(19.0, 5.0), QPointF(19.0, 10.0))
        p.drawLine(QPointF(11.5, 12.5), QPointF(19.0, 5.0))
        path = QPainterPath()
        path.moveTo(11.5, 6.0)
        path.lineTo(6.5, 6.0)
        path.quadTo(5.0, 6.0, 5.0, 7.5)
        path.lineTo(5.0, 17.5)
        path.quadTo(5.0, 19.0, 6.5, 19.0)
        path.lineTo(16.5, 19.0)
        path.quadTo(18.0, 19.0, 18.0, 17.5)
        path.lineTo(18.0, 12.5)
        p.drawPath(path)

    elif name == "books":
        # 책장에 꽂힌 책 세 권 (마지막 권은 기울어짐)
        p.drawRoundedRect(QRectF(3.8, 4.5, 4.8, 15.0), 1.2, 1.2)
        p.drawRoundedRect(QRectF(8.6, 4.5, 4.8, 15.0), 1.2, 1.2)
        p.save()
        p.translate(17.2, 12.2)
        p.rotate(-14)
        p.drawRoundedRect(QRectF(-2.2, -7.3, 4.4, 14.6), 1.2, 1.2)
        p.restore()

    elif name == "user":
        p.drawEllipse(QPointF(12, 8.4), 3.7, 3.7)
        path = QPainterPath()
        path.moveTo(4.8, 19.5)
        path.cubicTo(5.4, 15.8, 8.2, 14.6, 12, 14.6)
        path.cubicTo(15.8, 14.6, 18.6, 15.8, 19.2, 19.5)
        p.drawPath(path)

    elif name == "circle_dot":
        p.drawEllipse(QPointF(12, 12), 8.0, 8.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(12, 12), 2.5, 2.5)

    elif name == "circle_check":
        p.drawEllipse(QPointF(12, 12), 8.0, 8.0)
        p.drawPolyline([QPointF(8.4, 12.3), QPointF(11.0, 14.8), QPointF(15.7, 9.6)])

    elif name == "tune":
        # 가로 슬라이더 두 줄 (분류 기준·정렬)
        for y, x in ((8.0, 15.2), (16.0, 8.8)):
            p.drawLine(QPointF(4.0, y), QPointF(x - 2.3, y))
            p.drawLine(QPointF(x + 2.3, y), QPointF(20.0, y))
            p.drawEllipse(QPointF(x, y), 2.3, 2.3)


def _render_pm(name: str, color: str, size: int) -> QPixmap:
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    scale = size / 24.0
    p.scale(scale, scale)
    _draw_glyph(p, name, QColor(color))
    p.end()
    return pm


def icon(name: str, color: str = "#c8ced8", active_color: str | None = "#e8a33d", size: int = 16) -> QIcon:
    key = (name, color, active_color, size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    ic = QIcon()
    normal = _render_pm(name, color, size)
    ic.addPixmap(normal, QIcon.Mode.Normal, QIcon.State.Off)
    ic.addPixmap(_render_pm(name, "#5a6270", size), QIcon.Mode.Disabled, QIcon.State.Off)
    if active_color:
        active = _render_pm(name, active_color, size)
        ic.addPixmap(active, QIcon.Mode.Normal, QIcon.State.On)
        ic.addPixmap(active, QIcon.Mode.Selected, QIcon.State.Off)
        ic.addPixmap(active, QIcon.Mode.Selected, QIcon.State.On)
    _ICON_CACHE[key] = ic
    return ic


# ── 사이드바 델리게이트 (아이콘 + 이름 + 우측 카운트 정렬) ───────
SIDE_ICON_X = 11      # 알약 배경 왼쪽 끝에서 아이콘까지
SIDE_ICON_SIZE = 16
SIDE_TEXT_X = 36      # 아이콘이 있을 때 글자 시작 위치


class SidebarDelegate(QStyledItemDelegate):
    def __init__(self, parent=None, row_h: int = 28):
        super().__init__(parent)
        self.row_h = row_h
        self.compact = False   # True 면 아이콘만 가운데에 (접힌 사이드바)
        self._c_sel_bg = QColor("#242934")
        self._c_hover_bg = QColor("#1f242d")
        self._c_accent = QColor("#e8a33d")
        self._c_text = QColor("#d6dbe4")
        self._c_muted = QColor("#6b7484")
        self._c_muted_hover = QColor("#8e97a8")
        self._c_zero = QColor("#4a5260")
        self._c_header = QColor("#6b7382")
        self._c_divider = QColor("#262b36")
        self._c_pill_sel = QColor(232, 163, 61, 34)

    def sizeHint(self, option, index):
        if index.data(HEADER_ROLE):
            return QSize(0, 28)
        return QSize(0, self.row_h)

    def paint(self, p: QPainter, option, index):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = option.rect

        if index.data(HEADER_ROLE):
            p.setPen(QPen(self._c_divider, 1))
            p.drawLine(rect.left() + 10, rect.top() + 4, rect.right() - 10, rect.top() + 4)
            f = QFont(option.font)
            f.setPixelSize(11)
            f.setWeight(QFont.Weight.DemiBold)
            p.setFont(f)
            p.setPen(self._c_header)
            p.drawText(rect.adjusted(12, 8, -10, 0),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       str(index.data(Qt.ItemDataRole.DisplayRole) or ""))
            p.restore()
            return

        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        pill = rect.adjusted(4, 1, -4, -1)

        if selected:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._c_sel_bg)
            p.drawRoundedRect(pill, 6, 6)
            p.setBrush(self._c_accent)
            p.drawRoundedRect(QRectF(pill.left() + 2, pill.top() + 5, 3, pill.height() - 10), 1.5, 1.5)
        elif hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._c_hover_bg)
            p.drawRoundedRect(pill, 6, 6)

        icon_name = index.data(ICON_ROLE)
        if icon_name:
            ix = pill.center().x() - SIDE_ICON_SIZE // 2 + 1 if self.compact else pill.left() + SIDE_ICON_X
            iy = pill.top() + (pill.height() - SIDE_ICON_SIZE) // 2
            c = "#e8a33d" if selected or icon_name == "star_filled" else ("#c8ced8" if hover else "#8c94a3")
            icon(icon_name, c, None, SIDE_ICON_SIZE).paint(p, QRect(ix, iy, SIDE_ICON_SIZE, SIDE_ICON_SIZE))
        if self.compact:
            p.restore()
            return

        label = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        count = index.data(COUNT_ROLE)
        count_w = 0
        if count is not None:
            cnt_text = f"{count:,}"
            fc = QFont(option.font)
            fc.setPixelSize(11)
            if selected:
                fc.setWeight(QFont.Weight.DemiBold)
            fmc = QFontMetrics(fc)
            tw = fmc.horizontalAdvance(cnt_text)
            if selected:
                bw = max(22, tw + 12)
                bh = 18
                bx = pill.right() - bw - 6
                by = pill.center().y() - bh // 2
                br = QRect(bx, by, bw, bh)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self._c_pill_sel)
                p.drawRoundedRect(br, 9, 9)
                p.setFont(fc)
                p.setPen(self._c_accent)
                p.drawText(br, Qt.AlignmentFlag.AlignCenter, cnt_text)
                count_w = bw + 10
            else:
                # 비선택 항목은 알약 배경 없이 깔끔한 우측 정렬 숫자만 표시
                bx = pill.right() - tw - 8
                br = QRect(bx, pill.top(), tw + 2, pill.height())
                p.setFont(fc)
                if count == 0:
                    p.setPen(self._c_zero)
                else:
                    p.setPen(self._c_muted_hover if hover else self._c_muted)
                p.drawText(br, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, cnt_text)
                count_w = tw + 12

        fg = index.data(Qt.ItemDataRole.ForegroundRole)
        ft = QFont(option.font)
        ft.setPixelSize(12.5)
        if selected:
            ft.setWeight(QFont.Weight.DemiBold)
            p.setPen(QColor("#f5f7fa"))
        elif isinstance(fg, QColor):
            p.setPen(fg)
        else:
            p.setPen(self._c_text)
        p.setFont(ft)
        tx = SIDE_TEXT_X if icon_name else 11
        text_rect = QRect(pill.left() + tx, pill.top(), pill.width() - tx - 5 - count_w, pill.height())
        elided = QFontMetrics(ft).elidedText(label, Qt.TextElideMode.ElideRight, max(10, text_rect.width()))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        p.restore()
