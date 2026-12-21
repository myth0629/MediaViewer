"""만화 리더 좌측 페이지 미리보기 사이드바 (토글 가능, 보이는 항목만 백그라운드 지연 로딩)."""
from __future__ import annotations

import io
import threading
from collections import OrderedDict

from PIL import Image, ImageOps
from PySide6.QtCore import QAbstractListModel, QModelIndex, QObject, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListView, QStyle,
                               QStyledItemDelegate, QToolButton, QVBoxLayout, QWidget)

from . import icons, theme
from .pageworker import pil_to_qimage
from .sources import open_source

THUMB_W = 112
THUMB_H = 152
ITEM_W = 136
ITEM_H = 182


class _ThumbWorker(QObject):
    """리더 PageWorker 와 별도로 동작하는 경량 페이지 썸네일 로더."""

    ready = Signal(int, int, QImage)   # token, page_index, thumbnail

    def __init__(self):
        super().__init__()
        self._cond = threading.Condition()
        self._stop = False
        self._token = 0
        self._path: str | None = None
        self._source = None
        self._source_path: str | None = None
        self._queue: list[tuple[int, int]] = []
        self._queued: set[tuple[int, int]] = set()
        self._source_closed = threading.Event()   # 열린 권(zip 핸들)이 없을 때 set
        self._source_closed.set()
        self._thread = threading.Thread(target=self._loop, name="PageThumbLoader", daemon=True)
        self._thread.start()

    def reset(self, path: str | None) -> int:
        with self._cond:
            self._token += 1
            self._path = path
            self._queue.clear()
            self._queued.clear()
            self._cond.notify()
            return self._token

    def wait_closed(self, timeout: float = 2.0) -> bool:
        """reset(None) 뒤 zip 핸들이 실제로 닫힐 때까지 기다린다 (파일 삭제 전에 호출)."""
        return self._source_closed.wait(timeout)

    def request(self, token: int, page: int):
        with self._cond:
            if token != self._token or self._path is None:
                return
            key = (token, page)
            if key in self._queued:
                return
            self._queued.add(key)
            # 최근 요청(현재 화면에 보이는 쪽)을 앞쪽에 배치 (LIFO)
            self._queue.append(key)
            if len(self._queue) > 80:
                old = self._queue.pop(0)
                self._queued.discard(old)
            self._cond.notify()

    def shutdown(self):
        with self._cond:
            self._stop = True
            self._queue.clear()
            self._queued.clear()
            self._cond.notify()
        self._thread.join(timeout=2.0)

    def _close_source(self):
        if self._source is not None:
            try:
                self._source.close()
            except Exception:
                pass
            self._source = None
            self._source_path = None
        self._source_closed.set()

    def _loop(self):
        while True:
            with self._cond:
                while not (self._stop or self._queue or (self._path is None and self._source is not None)):
                    self._cond.wait()
                if self._stop:
                    break
                if self._path is None:
                    self._close_source()
                    continue
                token, page = self._queue.pop()
                self._queued.discard((token, page))
                path = self._path
                if token != self._token:
                    continue

            try:
                if self._source_path != path:
                    self._close_source()
                    self._source = open_source(path)
                    self._source_path = path
                    self._source_closed.clear()
                if self._source is None or not (0 <= page < len(self._source)):
                    continue
                raw = self._source.read(page)
                img = Image.open(io.BytesIO(raw))
                try:
                    img.draft("RGB", (THUMB_W * 2, THUMB_H * 2))
                except Exception:
                    pass
                img = ImageOps.exif_transpose(img)
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                img.thumbnail((THUMB_W * 2, THUMB_H * 2), Image.Resampling.BILINEAR)
                img.load()
                if token == self._token and not self._stop:
                    self.ready.emit(token, page, pil_to_qimage(img))
            except Exception:
                pass
        self._close_source()


class _PageThumbModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.count = 0
        self.thumbs: OrderedDict[int, QPixmap] = OrderedDict()
        self.max_cache = 240

    def reset_count(self, n: int):
        self.beginResetModel()
        self.count = max(0, int(n))
        self.thumbs.clear()
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.count

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < self.count):
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return str(index.row() + 1)
        return None

    def put_thumb(self, page: int, pm: QPixmap):
        if not (0 <= page < self.count):
            return
        self.thumbs[page] = pm
        self.thumbs.move_to_end(page)
        while len(self.thumbs) > self.max_cache:
            self.thumbs.popitem(last=False)
        idx = self.index(page)
        self.dataChanged.emit(idx, idx)

    def get_thumb(self, page: int) -> QPixmap | None:
        pm = self.thumbs.get(page)
        if pm is not None:
            self.thumbs.move_to_end(page)
        return pm


class _PageThumbDelegate(QStyledItemDelegate):
    def __init__(self, sidebar: "PageThumbSidebar"):
        super().__init__(sidebar)
        self.sb = sidebar
        self.f_num = QFont(sidebar.font())
        self.f_num.setPixelSize(11)
        self.f_num.setWeight(QFont.Weight.DemiBold)

    def sizeHint(self, option, index):
        return QSize(ITEM_W, ITEM_H)

    def paint(self, p: QPainter, option, index):
        page = index.row()
        r = option.rect
        is_cur = (page == self.sb.current_page)
        is_hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        is_bm = page in self.sb.bookmarks

        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        card = QRect(r.x() + 8, r.y() + 5, r.width() - 16, r.height() - 10)
        thumb_box = QRect(card.x() + 4, card.y() + 4, card.width() - 8, THUMB_H)

        # 배경 카드
        if is_cur:
            p.setBrush(QColor(232, 163, 61, 24))
            p.setPen(QPen(theme.ACCENT, 1.8))
        elif is_hover:
            p.setBrush(QColor(255, 255, 255, 14))
            p.setPen(QPen(QColor(255, 255, 255, 45), 1))
        else:
            p.setBrush(QColor("#161920"))
            p.setPen(QPen(QColor("#232833"), 1))
        p.drawRoundedRect(QRectF(card), 7, 7)

        # 썸네일
        pm = self.sb.model.get_thumb(page)
        if pm is None:
            self.sb.request_thumb(page)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#1c2029"))
            p.drawRoundedRect(QRectF(thumb_box), 4, 4)
            p.setPen(QColor("#626b7b"))
            p.setFont(self.f_num)
            p.drawText(thumb_box, Qt.AlignmentFlag.AlignCenter, f"{page + 1}")
        else:
            scaled = pm.size().scaled(thumb_box.size(), Qt.AspectRatioMode.KeepAspectRatio)
            tx = thumb_box.x() + (thumb_box.width() - scaled.width()) // 2
            ty = thumb_box.y() + (thumb_box.height() - scaled.height()) // 2
            dst = QRect(tx, ty, scaled.width(), scaled.height())
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(dst), 4, 4)
            p.setClipPath(clip)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.drawPixmap(dst, pm)
            p.setClipping(False)

        # 북마크 표시
        if is_bm:
            dot = QRectF(thumb_box.right() - 10, thumb_box.top() + 3, 7, 7)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.ACCENT)
            p.drawEllipse(dot)

        # 페이지 번호
        num_rect = QRect(card.x(), thumb_box.bottom() + 2, card.width(), card.bottom() - thumb_box.bottom() - 2)
        p.setFont(self.f_num)
        p.setPen(theme.ACCENT if is_cur else QColor("#9aa3b2"))
        p.drawText(num_rect, Qt.AlignmentFlag.AlignCenter, str(page + 1))

        p.restore()


class PageThumbSidebar(QFrame):
    """리더 좌측에 도킹되는 모든 페이지 썸네일 미리보기 사이드바."""

    page_selected = Signal(int)
    close_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("readerThumbPanel")
        self.setFixedWidth(154)
        self.setStyleSheet(
            "#readerThumbPanel { background: #101217; border-right: 1px solid #222733; }"
            "#readerThumbPanel QListView { background: transparent; border: none; outline: none; }"
            "#readerThumbPanel QLabel { background: transparent; color: #9aa3b2; font-size: 12px; font-weight: 600; }"
        )
        self.current_page = 0
        self.bookmarks: set[int] = set()
        self._path: str | None = None
        self._token = 0

        self.worker = _ThumbWorker()
        self.worker.ready.connect(self._on_thumb_ready)

        head = QHBoxLayout()
        head.setContentsMargins(10, 7, 6, 6)
        head.setSpacing(4)
        self.head_lbl = QLabel("페이지")
        close_btn = QToolButton()
        close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close_btn.setAutoRaise(True)
        close_btn.setIcon(icons.icon("close", "#7b8494", "#eceef2", 12))
        close_btn.setIconSize(QSize(12, 12))
        close_btn.setToolTip("미리보기 닫기 (T)")
        close_btn.clicked.connect(self.close_requested.emit)
        head.addWidget(self.head_lbl, 1)
        head.addWidget(close_btn)

        self.model = _PageThumbModel(self)
        self.list_view = QListView()
        self.list_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_view.setModel(self.model)
        self.list_view.setItemDelegate(_PageThumbDelegate(self))
        self.list_view.setUniformItemSizes(True)
        self.list_view.setMouseTracking(True)
        self.list_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list_view.verticalScrollBar().setSingleStep(54)
        self.list_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_view.clicked.connect(self._on_clicked)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(head)
        lay.addWidget(self.list_view, 1)

    def set_comic(self, path: str | None, page_count: int, current_page: int, bookmarks: set[int]):
        self._path = path
        self.current_page = max(0, min(current_page, max(0, page_count - 1)))
        self.bookmarks = set(bookmarks)
        self._token = self.worker.reset(path if self.isVisible() else None)
        self.model.reset_count(page_count)
        self.head_lbl.setText(f"페이지 ({page_count})" if page_count else "페이지")
        if page_count > 0 and self.isVisible():
            self.scroll_to_page(self.current_page)

    def set_page_count(self, page_count: int):
        if page_count != self.model.count:
            self.model.reset_count(page_count)
            self.head_lbl.setText(f"페이지 ({page_count})" if page_count else "페이지")

    def set_current_page(self, page: int):
        old = self.current_page
        self.current_page = page
        if old != page:
            if 0 <= old < self.model.count:
                i = self.model.index(old)
                self.model.dataChanged.emit(i, i)
            if 0 <= page < self.model.count:
                i = self.model.index(page)
                self.model.dataChanged.emit(i, i)
                if self.isVisible():
                    self.scroll_to_page(page)

    def set_bookmarks(self, bookmarks: set[int]):
        self.bookmarks = set(bookmarks)
        self.list_view.viewport().update()

    def scroll_to_page(self, page: int):
        if 0 <= page < self.model.count:
            self.list_view.scrollTo(
                self.model.index(page),
                QAbstractItemView.ScrollHint.PositionAtCenter,
            )

    def setVisible(self, visible: bool):
        was = self.isVisible()
        super().setVisible(visible)
        if visible and not was:
            self._token = self.worker.reset(self._path)
            self.scroll_to_page(self.current_page)
            self.list_view.viewport().update()
        elif not visible and was:
            self._token = self.worker.reset(None)

    def request_thumb(self, page: int):
        if self.isVisible() and self._path:
            self.worker.request(self._token, page)

    def _on_thumb_ready(self, token: int, page: int, img: QImage):
        if token != self._token:
            return
        self.model.put_thumb(page, QPixmap.fromImage(img))

    def _on_clicked(self, idx: QModelIndex):
        if idx.isValid():
            self.page_selected.emit(idx.row())

    def release(self):
        self._path = None
        self._token = self.worker.reset(None)
        self.model.reset_count(0)
        self.head_lbl.setText("페이지")

    def wait_closed(self, timeout: float = 2.0) -> bool:
        return self.worker.wait_closed(timeout)

    def shutdown(self):
        self.worker.shutdown()
