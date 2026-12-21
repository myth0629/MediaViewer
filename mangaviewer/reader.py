"""리더 화면: 단면 / 양면 / 웹툰(세로 스크롤), 오른쪽→왼쪽 넘김, 맞춤·확대, 업스케일 렌더링."""
from __future__ import annotations

import bisect
import random
import time
from PySide6.QtCore import (QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRect, QRectF,
                            QSize, QSizeF, Qt, QTimer, Signal)
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QFrame, QHBoxLayout,
                               QInputDialog, QLabel, QMenu, QScrollArea, QSlider,
                               QStyle, QStyleOptionSlider, QToolButton, QToolTip, QVBoxLayout,
                               QWidget)

from . import icons, theme
from .cache import ByteLRU
from .db import Database
from .pageworker import PageWorker
from .library import display_name
from .reader_thumbs import PageThumbSidebar
from .widgets import ElidedLabel, bar_separator, segmented

DEFAULT_SIZE = (1000, 1414)
DECODED_BYTES = 192 * 1024 * 1024    # 원본 픽스맵 캐시 상한
RENDERED_BYTES = 256 * 1024 * 1024   # 표시 크기 렌더 캐시 상한
READER_BG = QColor("#0b0c0f")
_KEEP_PLAYLIST = object()


class PageSlider(QSlider):
    """클릭한 위치의 페이지로 바로 이동하는 슬라이더 (오른쪽→왼쪽 반전 모드 정확히 지원)."""

    page_chosen = Signal(int)     # 1-based page number
    page_hovered = Signal(int)    # 드래그 중 미리보기 번호

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._dragging = False

    def _val_at(self, x: float) -> int:
        lo, hi = self.minimum(), self.maximum()
        if hi <= lo:
            return lo
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderGroove, self
        )
        w = max(1, groove.width())
        ratio = max(0.0, min(1.0, (x - groove.left()) / w))
        if self.invertedAppearance():
            ratio = 1.0 - ratio
        return lo + int(round(ratio * (hi - lo)))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            v = self._val_at(e.position().x())
            self.blockSignals(True)
            self.setValue(v)
            self.blockSignals(False)
            self.page_hovered.emit(v)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        v = self._val_at(e.position().x())
        if self.maximum() > self.minimum():
            QToolTip.showText(self.mapToGlobal(QPoint(int(e.position().x()), -28)),
                              f"{v} / {self.maximum()}쪽", self)
        if self._dragging:
            self.blockSignals(True)
            self.setValue(v)
            self.blockSignals(False)
            self.page_hovered.emit(v)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            v = self._val_at(e.position().x())
            self.blockSignals(True)
            self.setValue(v)
            self.blockSignals(False)
            self.page_chosen.emit(v)
            e.accept()
            return
        super().mouseReleaseEvent(e)


class PageCanvas(QWidget):
    def __init__(self, reader: "ReaderWidget"):
        super().__init__()
        self.r = reader
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._press: QPoint | None = None
        self._press_scroll = (0, 0)
        self._dragged = False
        self._click_timer = QTimer(self, singleShot=True)
        self._click_timer.timeout.connect(self.r._on_center_click)

    def paintEvent(self, ev):
        r = self.r
        p = QPainter(self)
        p.fillRect(ev.rect(), READER_BG)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        dpr = self.devicePixelRatioF()
        exposed = QRectF(ev.rect())
        for idx, rect in r.visible_rects(exposed):
            tw, th = round(rect.width() * dpr), round(rect.height() * dpr)
            hit = r.rendered.peek((idx, tw, th))
            if hit:
                pm = hit[0]
                p.drawPixmap(rect, pm, QRectF(0, 0, pm.width(), pm.height()))
                continue
            pm = r.decoded.peek(idx)
            if pm:
                p.drawPixmap(rect, pm, QRectF(0, 0, pm.width(), pm.height()))
            else:
                p.fillRect(rect, QColor("#1a1c20"))
                p.setPen(theme.SUBTEXT)
                p.drawText(rect, Qt.AlignmentFlag.AlignCenter, f"{idx + 1}쪽 불러오는 중…")

    # ── 마우스: 드래그로 이동, 좌/우 클릭으로 넘김, 가운데 클릭으로 메뉴 ──
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = e.globalPosition().toPoint()
            sa = self.r.scroll
            self._press_scroll = (sa.horizontalScrollBar().value(), sa.verticalScrollBar().value())
            self._dragged = False
        elif e.button() == Qt.MouseButton.MiddleButton:
            self.r.toggle_bars()
            e.accept()
        elif e.button() == Qt.MouseButton.BackButton:
            self.r.open_volume(-1)
            e.accept()
        elif e.button() == Qt.MouseButton.ForwardButton:
            self.r.open_volume(+1)
            e.accept()

    def mouseMoveEvent(self, e):
        if self._press is not None and e.buttons() & Qt.MouseButton.LeftButton:
            d = e.globalPosition().toPoint() - self._press
            if self._dragged or d.manhattanLength() > 6:
                self._dragged = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                sa = self.r.scroll
                sa.horizontalScrollBar().setValue(self._press_scroll[0] - d.x())
                sa.verticalScrollBar().setValue(self._press_scroll[1] - d.y())

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        self._press = None
        self.unsetCursor()
        if self._dragged:
            return
        vp = self.r.scroll.viewport()
        x = vp.mapFromGlobal(e.globalPosition().toPoint()).x() / max(1, vp.width())
        if x < 0.3:
            self.r.turn_side("left")
        elif x > 0.7:
            self.r.turn_side("right")
        else:
            self._click_timer.start(QApplication.doubleClickInterval())

    def mouseDoubleClickEvent(self, e):
        if e.button() in (Qt.MouseButton.BackButton, Qt.MouseButton.ForwardButton):
            self.mousePressEvent(e)   # 사이드 버튼 연타는 전체 화면이 아니라 이전/다음 권
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        vp = self.r.scroll.viewport()
        x = vp.mapFromGlobal(e.globalPosition().toPoint()).x() / max(1, vp.width())
        if 0.3 <= x <= 0.7:
            self._click_timer.stop()
            self.r.fullscreen_requested.emit()
        else:
            self.mousePressEvent(e)  # 빠른 연타는 넘김으로 처리

    def wheelEvent(self, e):
        if not self.r.handle_wheel(e):
            e.ignore()


class ReaderWidget(QWidget):
    closed = Signal()
    comic_changed = Signal(dict)            # 권이 바뀌었을 때 (탭 제목 갱신용)
    progress_saved = Signal(int, int)       # comic_id, page
    read_count_changed = Signal(int, int)   # comic_id, read_count
    favorite_changed = Signal(int, bool)
    fullscreen_requested = Signal()

    def __init__(self, db: Database, settings, worker: PageWorker, parent=None, pool_provider=None):
        super().__init__(parent)
        self.db = db
        self.s = settings
        self.worker = worker
        self._pool_provider = pool_provider
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.comic: dict | None = None
        self.playlist: list[dict] | None = None
        self._bookmarks: set[int] = set()
        self._count_next_open = True
        self._rand_history: list[int] = []
        self._rand_pos: int = -1
        self._rand_seen: set[int] = set()
        self._next_rand_id: int | None = None
        self.token = -1
        self.sizes: list[tuple[int, int]] = []
        self.spreads: list[list[int]] = []
        self.spread_of: list[int] = []
        self.cur_spread = 0
        self.page = 0
        self.zoom = 1.0
        # 개수가 아니라 실제 바이트로 제한 (큰 원본/4K 화면에서도 메모리 상한 고정)
        self.decoded = ByteLRU(DECODED_BYTES)
        self.rendered = ByteLRU(RENDERED_BYTES)
        self._stale: set[tuple] = set()   # 업스케일러가 바뀌어 다시 만들 렌더 (새것이 올 때까지 계속 보여 줌)
        self._default_size = DEFAULT_SIZE
        self.rects: list[tuple[int, QRectF]] = []
        self.tops: list[float] = []          # 웹툰 모드 페이지 시작 y
        self._pending_volume: tuple[int, float] | None = None
        self._edge_guard_until = 0.0
        self._wheel_accum = 0.0
        self._wheel_last = 0.0
        self._fullscreen = False
        self.upscale_status = ""

        # 상단 바
        self.top = QFrame(objectName="readerTop")
        tl = QHBoxLayout(self.top)
        tl.setContentsMargins(10, 6, 10, 6)
        tl.setSpacing(6)
        back = self._btn("서재", self.close_reader, "서재로 돌아가기 (Esc)", icon_name="arrow_left")
        tl.addWidget(back)
        self.title = ElidedLabel()
        f = self.title.font(); f.setPixelSize(13.5); f.setWeight(QFont.Weight.DemiBold); self.title.setFont(f)
        tl.addWidget(self.title, 1)

        # 보기 방식: 셋 중 하나를 고르는 세그먼트 컨트롤
        self.mode_group = QButtonGroup(self)
        mode_btns = []
        for key, label, tip in (("single", "단면", "한 쪽씩 (1)"), ("double", "양면", "두 쪽 펼침 (2)"),
                                ("webtoon", "웹툰", "세로 스크롤 (3)")):
            b = self._btn(label, None, tip, checkable=True)
            b.setProperty("mode", key)
            self.mode_group.addButton(b)
            mode_btns.append(b)
        self.mode_group.buttonClicked.connect(lambda b: self.set_mode(b.property("mode")))
        tl.addWidget(segmented(mode_btns))

        self.dir_btn = self._btn("", self.toggle_direction, "넘김 방향 전환 (D)")
        tl.addWidget(self.dir_btn)
        self.fit_combo = QComboBox()
        self.fit_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for key, label in (("page", "화면 맞춤"), ("width", "폭 맞춤"), ("original", "원본 크기")):
            self.fit_combo.addItem(label, key)
        self.fit_combo.setToolTip("맞춤 방식 (F 키로 순환)")
        self.fit_combo.currentIndexChanged.connect(lambda i: self.set_fit(self.fit_combo.itemData(i)))
        tl.addWidget(self.fit_combo)
        tl.addWidget(bar_separator())

        self.up_btn = self._btn("AI 업스케일", self.toggle_upscale, "업스케일 켜기/끄기 (U)",
                                checkable=True, icon_name="sparkle")
        tl.addWidget(self.up_btn)
        tl.addWidget(bar_separator())

        # 읽는 동안 자주 쓰는 동작
        self.slide_btn = self._btn("", self.toggle_slideshow, "자동 넘김 켜기/끄기 (P)  ·  간격 조절: , .",
                                   icon_name="play")
        self.slide_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.slide_menu = QMenu(self)
        self.slide_menu.aboutToShow.connect(self._fill_slide_menu)
        self.slide_btn.setMenu(self.slide_menu)
        tl.addWidget(self.slide_btn)
        self.bm_btn = self._btn("", self.toggle_bookmark, "현재 쪽 북마크 (B)  ·  목록 (Shift+B)",
                                icon_name="bookmark")
        self.bm_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.bm_menu = QMenu(self)
        self.bm_menu.aboutToShow.connect(self._fill_bookmark_menu)
        self.bm_btn.setMenu(self.bm_menu)
        tl.addWidget(self.bm_btn)
        self.fav_btn = self._btn("", self.toggle_favorite, "즐겨찾기 (S)", icon_name="star")
        tl.addWidget(self.fav_btn)
        self.thumbs_btn = self._btn("", self.toggle_thumbs, "모든 페이지 미리보기 사이드바 (T)",
                                    checkable=True, icon_name="grid")
        tl.addWidget(self.thumbs_btn)
        tl.addWidget(bar_separator())

        # 가끔 쓰는 켜기/끄기 옵션은 ⋯ 메뉴로
        self.act_shuffle = QAction("랜덤 권 넘기기  (R)", self, checkable=True)
        self.act_shuffle.triggered.connect(lambda _=False: self.toggle_random_volume())
        self.act_pin = QAction("상·하단 바 고정  (전체 화면·가운데 클릭에도 숨기지 않음)", self, checkable=True)
        self.act_pin.triggered.connect(lambda _=False: self.toggle_pin_bars())
        more_menu = QMenu(self)
        more_menu.addAction(self.act_shuffle)
        more_menu.addAction(self.act_pin)
        self.more_btn = self._btn("", None, "추가 옵션", icon_name="more")
        self.more_btn.setObjectName("moreBtn")
        self.more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_btn.setMenu(more_menu)
        tl.addWidget(self.more_btn)
        tl.addWidget(self._btn("", self.fullscreen_requested.emit,
                               "전체 화면 (Enter / 가운데 더블클릭)", icon_name="fullscreen"))

        # 페이지 영역
        self.canvas = PageCanvas(self)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.canvas)
        self.scroll.setWidgetResizable(False)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { background: #0b0c0f; }")
        self.scroll.verticalScrollBar().setSingleStep(80)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.scroll.horizontalScrollBar().valueChanged.connect(lambda _: self.schedule())
        self.scroll.viewport().installEventFilter(self)
        self._anim = QPropertyAnimation(self.scroll.verticalScrollBar(), b"value", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        # 하단 바
        self.bottom = QFrame(objectName="readerBottom")
        bl = QHBoxLayout(self.bottom)
        bl.setContentsMargins(12, 7, 12, 7)
        bl.setSpacing(8)
        self.prev_vol = self._btn("", lambda: self.open_volume(-1), "이전 권 ([ / 마우스 뒤로)", icon_name="prev_vol")
        self.next_vol = self._btn("", lambda: self.open_volume(+1), "다음 권 (] / 마우스 앞으로)", icon_name="next_vol")
        self.slider = PageSlider(self)
        self.slider.page_chosen.connect(lambda v: self.goto_page(v - 1))
        self.slider.page_hovered.connect(lambda v: self.page_label.setText(f"{v} / {len(self.sizes)}"))
        self.page_label = QLabel(objectName="pagePill")
        self.page_label.setMinimumWidth(84)
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page_label.setToolTip("클릭해서 쪽 이동 (G)")
        self.page_label.mousePressEvent = lambda e: self.ask_goto()
        self.method_label = QLabel(objectName="methodBadge")
        self.method_label.setMinimumWidth(130)
        self.method_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(self.prev_vol)
        bl.addWidget(self.slider, 1)
        bl.addWidget(self.next_vol)
        bl.addWidget(self.page_label)
        bl.addWidget(self.method_label)

        # 본문: 좌측 페이지 미리보기 사이드바(토글) + 페이지 캔버스
        self.thumb_panel = PageThumbSidebar(self)
        self.thumb_panel.setVisible(bool(self.s.reader_thumbs_open))
        self.thumb_panel.page_selected.connect(self._on_thumb_page_selected)
        self.thumb_panel.close_requested.connect(self.toggle_thumbs)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.thumb_panel)
        body.addWidget(self.scroll, 1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.top)
        lay.addLayout(body, 1)
        lay.addWidget(self.bottom)

        self.toast = QLabel(self, objectName="toast")
        self.toast.hide()
        self._toast_timer = QTimer(self, singleShot=True)
        self._toast_timer.timeout.connect(self.toast.hide)

        self._sched_timer = QTimer(self, singleShot=True)
        self._sched_timer.setInterval(40)
        self._sched_timer.timeout.connect(self._schedule_now)
        self._slide_timer = QTimer(self)
        self._slide_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._slide_timer.timeout.connect(self._slide_tick)
        self._slide_ticking = False
        self._save_timer = QTimer(self, singleShot=True)
        self._save_timer.setInterval(600)
        self._save_timer.timeout.connect(self.save_progress)

        worker.opened.connect(self._on_opened)
        worker.failed.connect(self._on_failed)
        worker.sizes_ready.connect(self._on_sizes)
        worker.decoded.connect(self._on_decoded)
        worker.rendered.connect(self._on_rendered)

        self._sync_controls()

    def _btn(self, text, slot, tip="", checkable=False, icon_name: str | None = None):
        b = QToolButton(text=text)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.setCheckable(checkable)
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.setIconSize(QSize(15, 15))
        if icon_name:
            b.setIcon(icons.icon(icon_name))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon if text
                                 else Qt.ToolButtonStyle.ToolButtonIconOnly)
        if slot:
            b.clicked.connect(slot)
        return b

    # ── 열기 / 닫기 ────────────────────────────────────
    def open_comic(self, comic: dict, from_start=False, start: int | None = None,
                   playlist=_KEEP_PLAYLIST, count_read: bool = True, zoom: float = 1.0,
                   _keep_rand_history: bool = False):
        self.save_progress()
        if playlist is not _KEEP_PLAYLIST:
            self.playlist = list(playlist) if playlist else None
        self.comic = dict(comic)
        if not _keep_rand_history:
            cid = comic["id"]
            self._rand_history = [cid]
            self._rand_pos = 0
            self._rand_seen = {cid}
            self._next_rand_id = None
        self._bookmarks = {b["page"] for b in self.db.bookmarks(comic["id"])}
        self._count_next_open = count_read
        n = comic["page_count"]
        if start is None:
            done = comic.get("last_read") and comic["last_page"] >= n - 1
            start = 0 if (from_start or done) else comic["last_page"]
        start = max(0, min(start, n - 1))
        self.sizes = [(0, 0)] * n
        self._default_size = DEFAULT_SIZE
        self.decoded.clear()
        self._clear_rendered()
        self.page = start
        self.zoom = max(0.2, min(5.0, float(zoom)))
        self._pending_volume = None
        self.token = self.worker.open(comic["path"], start)
        self._update_title()
        self._rebuild_spreads()
        self.cur_spread = self.spread_of[self.page] if self.spread_of else 0
        self.thumb_panel.set_comic(comic["path"], n, self.page, self._bookmarks)
        self.relayout(scroll_to="page")
        self._sync_controls()
        self.comic_changed.emit(self.comic)
        self.setFocus()

    def close_reader(self):
        self.save_progress()
        self.stop_slideshow(quiet=True)
        self.closed.emit()

    def release(self):
        """리더를 닫으면 페이지 캐시, 작업자의 원본 캐시·zip 핸들까지 모두 놓는다."""
        self._sched_timer.stop()
        self.stop_slideshow(quiet=True)
        self.token = -1
        self.comic = None
        self._bookmarks.clear()
        self.sizes = []
        self.worker.close()
        self.decoded.clear()
        self._clear_rendered()
        self.rects = []
        self.tops = []
        self.thumb_panel.release()
        self.canvas.setFixedSize(1, 1)

    def wait_released(self, timeout: float = 2.0) -> bool:
        """release() 뒤 zip 핸들(본문·미리보기 사이드바)이 실제로 닫힐 때까지 기다린다.
        Windows 는 열린 파일을 휴지통으로 보내지 못하므로 삭제 전에 호출한다."""
        ok = self.worker.wait_closed(timeout)
        return self.thumb_panel.wait_closed(timeout) and ok

    def shutdown(self):
        self.thumb_panel.shutdown()

    def save_progress(self):
        self._save_timer.stop()
        if self.comic and self.sizes:
            page = self.page
            # 양면 모드의 마지막 펼침면은 [n-2, n-1] 처럼 두 쪽이라, 왼쪽 쪽만 저장하면
            # '다 읽음'(last_page >= n-1) 판정에 걸리지 않는다. 마지막 펼침면에선 끝 쪽을 저장.
            if (self.s.page_mode == "double" and self.spreads
                    and self.cur_spread == len(self.spreads) - 1):
                page = max(page, max(self.spreads[-1]))
            self.db.set_progress(self.comic["id"], page)
            self.comic["last_page"] = page
            self.comic["last_read"] = time.time()
            self.progress_saved.emit(self.comic["id"], page)

    # ── 작업자 결과 ────────────────────────────────────
    def _on_opened(self, token, n):
        if token != self.token:
            return
        if self.comic and n > 0 and self._count_next_open:
            self._count_next_open = False
            self.db.increment_read_count(self.comic["id"])
            self.comic["read_count"] = self.comic.get("read_count", 0) + 1
            self.read_count_changed.emit(self.comic["id"], self.comic["read_count"])
        if n != len(self.sizes):   # 스캔 이후 파일이 바뀐 경우
            self.sizes = [(0, 0)] * n
            self.page = min(self.page, max(0, n - 1))
            self._rebuild_spreads()
            self.thumb_panel.set_page_count(n)
            self.relayout(scroll_to="page")
            self._sync_controls()

    def _on_failed(self, token, msg):
        if token == self.token:
            self.show_toast(f"열 수 없습니다: {msg}", 5000)

    def _on_sizes(self, token, sizes):
        if token != self.token:
            return
        self.sizes = [tuple(s) for s in sizes]
        self._update_default_size()
        self._rebuild_spreads()
        self.relayout(scroll_to="anchor")

    def _on_decoded(self, token, idx, img):
        if token != self.token:
            return
        self.decoded.put(idx, QPixmap.fromImage(img))
        if idx < len(self.sizes) and self.sizes[idx][0] == 0:
            self.sizes[idx] = (img.width(), img.height())
            self._update_default_size()
            if self.s.page_mode != "single":
                self._rebuild_spreads()
            self.relayout(scroll_to="anchor")
        else:
            self.canvas.update()
            self.schedule()

    def _on_rendered(self, token, idx, w, h, img, method):
        if token != self.token:
            return
        pm = QPixmap.fromImage(img)
        self.rendered.put((idx, w, h), (pm, method), size_of=pm)
        self._stale.discard((idx, w, h))
        self.canvas.update()
        self._update_method_label()
        self.schedule()

    # ── 펼침면 구성과 배치 ──────────────────────────────
    def _size(self, i) -> tuple[int, int]:
        s = self.sizes[i] if i < len(self.sizes) else (0, 0)
        if s[0] > 0:
            return s
        pm = self.decoded.peek(i)
        if pm:
            return pm.width(), pm.height()
        return self._default_size

    def _update_default_size(self):
        known = sorted((x for x in self.sizes if x[0] > 0), key=lambda x: x[1] / x[0])
        self._default_size = known[len(known) // 2] if known else DEFAULT_SIZE

    def _wide(self, i) -> bool:
        w, h = self._size(i)
        return w > h * 1.05

    def _rebuild_spreads(self):
        n = len(self.sizes)
        if self.s.page_mode != "double":
            self.spreads = [[i] for i in range(n)]
        else:
            sp, i = [], 0
            if self.s.cover_alone and n:
                sp.append([0]); i = 1
            while i < n:
                if self._wide(i) or i + 1 >= n or self._wide(i + 1):
                    sp.append([i]); i += 1
                else:
                    sp.append([i, i + 1]); i += 2
            self.spreads = sp
        self.spread_of = [0] * n
        for si, pages in enumerate(self.spreads):
            for p in pages:
                self.spread_of[p] = si
        if n:
            self.cur_spread = self.spread_of[min(self.page, n - 1)]

    def _viewport(self):
        vp = self.scroll.viewport()
        return vp.width(), vp.height()

    def layout_spread(self, si: int) -> tuple[list[tuple[int, QRectF]], QSizeF]:
        vw, vh = self._viewport()
        pages = self.spreads[si]
        aspects = [self._size(i)[0] / self._size(i)[1] for i in pages]
        A = sum(aspects)
        fit = self.s.fit_mode
        if fit == "page":
            H = min(vh, vw / A)
        elif fit == "width":
            H = vw / A
        else:
            H = max(self._size(i)[1] for i in pages) / self.canvas.devicePixelRatioF()
        H *= self.zoom
        W = A * H
        cw, ch = max(vw, W), max(vh, H)
        x, y = (cw - W) / 2, (ch - H) / 2
        order = list(zip(pages, aspects))
        if self.s.direction == "rtl":
            order.reverse()
        rects = []
        for i, a in order:
            w = a * H
            rects.append((i, QRectF(x, y, w, H)))
            x += w
        return rects, QSizeF(cw, ch)

    def _layout_webtoon(self):
        vw, vh = self._viewport()
        W = min(vw, self.s.webtoon_width) * self.zoom
        cw = max(vw, W)
        x = (cw - W) / 2
        y = 0.0
        rects, tops = [], []
        for i in range(len(self.sizes)):
            w, h = self._size(i)
            ph = W * h / w
            tops.append(y)
            rects.append((i, QRectF(x, y, W, ph)))
            y += ph
        return rects, tops, QSizeF(cw, max(vh, y))

    def relayout(self, scroll_to="anchor"):
        """scroll_to: 'page' 현재 쪽 맨 위로, 'anchor' 보던 위치 유지, 'end' 끝으로"""
        if not self.sizes:
            self.rects = []
            self.canvas.setFixedSize(*self._viewport())
            self.canvas.update()
            return
        vbar, hbar = self.scroll.verticalScrollBar(), self.scroll.horizontalScrollBar()
        if self.s.page_mode == "webtoon":
            frac = 0.0
            if scroll_to == "anchor" and self.tops and self.page < len(self.rects):
                r = self.rects[self.page][1]
                frac = (vbar.value() - r.top()) / max(1.0, r.height())
            self.rects, self.tops, size = self._layout_webtoon()
            self.canvas.setFixedSize(int(size.width()), int(size.height()))
            r = self.rects[self.page][1]
            vbar.setValue(int(r.top() + frac * r.height()))
            hbar.setValue((hbar.maximum()) // 2)
        else:
            cx = (hbar.value() + self._viewport()[0] / 2) / max(1, self.canvas.width())
            cy = vbar.value() / max(1, self.canvas.height())
            self.rects, size = self.layout_spread(self.cur_spread)
            self.canvas.setFixedSize(int(size.width()), int(size.height()))
            if scroll_to == "anchor":
                hbar.setValue(int(cx * self.canvas.width() - self._viewport()[0] / 2))
                vbar.setValue(int(cy * self.canvas.height()))
            else:
                # 오른쪽부터 읽는 만화는 확대 시 오른쪽 위에서 시작
                hbar.setValue(hbar.maximum() if self.s.direction == "rtl" else 0)
                vbar.setValue(vbar.maximum() if scroll_to == "end" else 0)
        self.canvas.update()
        self.schedule()

    def visible_rects(self, area: QRectF):
        if self.s.page_mode == "webtoon" and self.tops:
            start = max(0, bisect.bisect_right(self.tops, area.top()) - 1)
            out = []
            for i in range(start, len(self.rects)):
                idx, r = self.rects[i]
                if r.top() > area.bottom():
                    break
                if r.intersects(area):
                    out.append((idx, r))
            return out
        return [(i, r) for i, r in self.rects if r.intersects(area)]

    # ── 렌더 예약 (보이는 쪽 우선, 다음 쪽 미리 읽기) ───────────
    def schedule(self):
        self._sched_timer.start()

    def _schedule_now(self):
        if not self.comic or not self.sizes:
            return
        dpr = self.canvas.devicePixelRatioF()
        vw, vh = self._viewport()
        sx, sy = self.scroll.horizontalScrollBar().value(), self.scroll.verticalScrollBar().value()
        visible = QRectF(sx, sy, vw, vh)
        wanted: list[tuple[int, QRectF]] = list(self.visible_rects(visible))
        ahead: list[tuple[int, QRectF]] = []
        if self.s.page_mode == "webtoon":
            ahead += self.visible_rects(QRectF(sx, sy + vh, vw, vh * 2))
            ahead += self.visible_rects(QRectF(sx, max(0, sy - vh), vw, vh))
        else:
            for d in list(range(1, self.s.prefetch + 1)) + [-1]:
                si = self.cur_spread + d
                if 0 <= si < len(self.spreads):
                    ahead += self.layout_spread(si)[0]
        vis = dict(wanted)
        vis_ids = set(vis)
        pages = {}   # 겹치는 쪽은 한 번만, 보이는 쪽이 앞
        for idx, r in wanted + ahead:
            pages.setdefault(idx, r)

        def target(r):
            return round(r.width() * dpr), round(r.height() * dpr)

        def nbytes(w, h):
            return w * h * 4

        # 캐시에 다 못 담을 만큼 미리 읽으면 서로 밀어내며 끝없이 다시 읽는다. 보이는 쪽은 무조건 담고
        # (모자라면 상한을 늘림), 미리 읽는 쪽은 남은 자리만큼만 요청한다.
        self.decoded.max_bytes = max(DECODED_BYTES, sum(nbytes(*self._size(i)) for i in vis))
        self.rendered.max_bytes = max(RENDERED_BYTES, sum(nbytes(*target(r)) for r in vis.values()))
        dec_left, ren_left = self.decoded.max_bytes, self.rendered.max_bytes
        jobs = []
        allow = self.s.upscale_enabled
        for idx, r in pages.items():
            shown = idx in vis_ids
            tw, th = target(r)
            key = (idx, tw, th)
            sw, sh = self._size(idx)
            # 원본 크기 그대로 그리면 되는 쪽은 렌더하지 않는다
            native = tw < 8 or th < 8 or (self.sizes[idx][0] > 0 and abs(tw / sw - 1) <= 0.02
                                          and not (allow and self.s.vsr_enhance_all))
            if native and key in self._stale:   # 바꿔 끼울 새 렌더가 없으므로 지우고 원본을 그린다
                self.rendered.pop(key)
                self._stale.discard(key)
                self.canvas.update()
            # 원본: 렌더가 끝나기 전에 빠르게 보여 줄 용도라, 미리 읽는 쪽은 렌더가 있으면 필요 없다
            if shown or native or key not in self.rendered:
                size = nbytes(sw, sh)
                if shown or size <= dec_left:
                    dec_left -= size
                    if self.decoded.get(idx) is None:   # get: 최근 사용으로 표시해 밀려나지 않게
                        jobs.append(("decode", idx))
            # 표시 크기에 맞춘 고품질 렌더 / 업스케일
            if not native:
                size = nbytes(tw, th)
                if shown or size <= ren_left:
                    ren_left -= size
                    if self.rendered.get(key) is None or key in self._stale:
                        jobs.append(("render", idx, tw, th, allow))
        # 첫 화면의 디코딩 → 렌더 → 미리 읽기 순서가 되도록 정렬
        jobs.sort(key=lambda j: (0 if j[1] in vis_ids else 1, 0 if j[0] == "decode" else 1))
        self.worker.set_jobs(self.token, jobs)
        self._update_method_label()

    def _update_method_label(self):
        if not self.rects:
            self.method_label.setText("")
            return
        dpr = self.canvas.devicePixelRatioF()
        idx, r = next(((i, r) for i, r in self.rects if i == self.page), self.rects[0])
        tw, th = round(r.width() * dpr), round(r.height() * dpr)
        hit = self.rendered.get((idx, tw, th))
        sw = self._size(idx)[0]
        scale = tw / sw if sw else 1
        if hit:
            text = f"{hit[1]}  ×{scale:.2f}"
        elif abs(scale - 1) <= 0.02 and not (self.s.upscale_enabled and self.s.vsr_enhance_all):
            text = "원본  ×1.00"
        else:
            text = f"처리 중…  ×{scale:.2f}"
        self.method_label.setText(text)
        self.method_label.setToolTip(self.upscale_status)

    # ── 이동 ────────────────────────────────────────
    def _set_page(self, page: int):
        page = max(0, min(page, len(self.sizes) - 1))
        changed = page != self.page
        self.page = page
        self.slider.blockSignals(True)
        self.slider.setValue(page + 1)
        self.slider.blockSignals(False)
        pages = self.spreads[self.cur_spread] if self.s.page_mode == "double" and self.spreads else [page]
        label = "-".join(str(p + 1) for p in sorted(pages)) if self.s.page_mode == "double" else str(page + 1)
        self.page_label.setText(f"{label} / {len(self.sizes)}")
        self._sync_bookmark_btn()
        self.thumb_panel.set_current_page(page)
        if changed:
            self._save_timer.start()
            if self._slide_timer.isActive() and not self._slide_ticking:
                self._slide_timer.start()   # 직접 넘겼으면 그 쪽에서 다시 n초

    def go_spread(self, si: int, from_end=False):
        if not self.spreads:
            return
        si = max(0, min(si, len(self.spreads) - 1))
        self.cur_spread = si
        self._set_page(self.spreads[si][0])
        self.relayout(scroll_to="end" if from_end else "page")

    def goto_page(self, page: int):
        if not self.sizes:
            return
        page = max(0, min(page, len(self.sizes) - 1))
        if self.s.page_mode == "webtoon":
            self._set_page(page)
            self.scroll.verticalScrollBar().setValue(int(self.rects[page][1].top()))
        else:
            self.go_spread(self.spread_of[page])
            self._set_page(page)

    def next_page(self, allow_volume: bool = True):
        self._pending_volume = self._pending_volume if self._at_end() else None
        if self.s.page_mode == "webtoon":
            if self._at_end():
                if allow_volume:
                    self._volume_edge(+1)
            else:
                self._smooth_scroll(int(self._viewport()[1] * 0.9))
        elif self.cur_spread < len(self.spreads) - 1:
            self.go_spread(self.cur_spread + 1)
        elif allow_volume:
            self._volume_edge(+1)

    def prev_page(self, allow_volume: bool = True):
        if self.s.page_mode == "webtoon":
            if self.scroll.verticalScrollBar().value() <= 0:
                if allow_volume:
                    self._volume_edge(-1)
            else:
                self._smooth_scroll(-int(self._viewport()[1] * 0.9))
        elif self.cur_spread > 0:
            self.go_spread(self.cur_spread - 1)
        elif allow_volume:
            self._volume_edge(-1)

    def _at_end(self):
        if self.s.page_mode == "webtoon":
            vb = self.scroll.verticalScrollBar()
            return vb.value() >= vb.maximum()
        return self.cur_spread >= len(self.spreads) - 1

    def turn_side(self, side: str):
        """화면 왼쪽/오른쪽을 눌렀을 때. 오른쪽→왼쪽 만화는 왼쪽이 '다음'."""
        if self.s.page_mode == "webtoon":
            (self.next_page if side == "right" else self.prev_page)()
            return
        forward = (side == "left") if self.s.direction == "rtl" else (side == "right")
        (self.next_page if forward else self.prev_page)()

    def _smooth_scroll(self, dy: int):
        vb = self.scroll.verticalScrollBar()
        start = self._anim.endValue() if self._anim.state() == QPropertyAnimation.State.Running else vb.value()
        self._anim.stop()
        self._anim.setStartValue(vb.value())
        self._anim.setEndValue(max(0, min(vb.maximum(), int(start) + dy)))
        self._anim.start()

    def _on_scrolled(self, _v):
        if self.s.page_mode == "webtoon" and self.tops:
            y = self.scroll.verticalScrollBar().value() + self._viewport()[1] * 0.3
            self._set_page(max(0, bisect.bisect_right(self.tops, y) - 1))
            if self._at_end():
                self._set_page(len(self.sizes) - 1)
        self.schedule()

    # ── 권 이동 ───────────────────────────────────────
    def _random_pool(self) -> list[dict]:
        if self.playlist:
            return self.playlist
        if self._pool_provider:
            pool = self._pool_provider()
            if pool:
                return pool
        return self.db.all()

    def _pick_next_random(self) -> dict | None:
        if not self.comic:
            return None
        pool = self._random_pool()
        cur_id = self.comic["id"]
        if len(pool) <= 1:
            return None
        by_id = {c["id"]: c for c in pool}
        if self._next_rand_id is not None and self._next_rand_id != cur_id and self._next_rand_id in by_id:
            return by_id[self._next_rand_id]
        cands = [c for c in pool if c["id"] != cur_id and c["id"] not in self._rand_seen]
        if not cands:
            self._rand_seen = {cur_id}
            cands = [c for c in pool if c["id"] != cur_id]
        if not cands:
            return None
        chosen = random.choice(cands)
        self._next_rand_id = chosen["id"]
        return chosen

    def _sibling(self, step: int) -> dict | None:
        if not self.comic:
            return None
        if self.s.random_volume:
            if step < 0:
                if self._rand_pos > 0:
                    cid = self._rand_history[self._rand_pos - 1]
                    return self.db.get(cid)
                return None
            if self._rand_pos + 1 < len(self._rand_history):
                cid = self._rand_history[self._rand_pos + 1]
                return self.db.get(cid)
            return self._pick_next_random()
        sib = self.playlist if self.playlist else self.db.siblings(self.comic)
        ids = [c["id"] for c in sib]
        if self.comic["id"] not in ids:
            return None
        j = ids.index(self.comic["id"]) + step
        return sib[j] if 0 <= j < len(sib) else None

    def _volume_edge(self, step: int):
        sib = self._sibling(step)
        if sib is None:
            self.show_toast("마지막 페이지입니다." if step > 0 else "첫 페이지입니다.")
            return
        now = time.time()
        if self._pending_volume and self._pending_volume[0] == sib["id"] and now - self._pending_volume[1] < 4:
            self._pending_volume = None
            self.open_volume(step)
            return
        self._pending_volume = (sib["id"], now)
        word = "다음" if step > 0 else "이전"
        edge = "마지막" if step > 0 else "첫"
        self.show_toast(f"{edge} 페이지입니다. 한 번 더 넘기면 {word} 권: {sib['title']}", 4000)

    def open_volume(self, step: int):
        sib = self._sibling(step)
        if sib is None:
            if self.s.random_volume:
                self.show_toast("랜덤 이전 기록이 없습니다." if step < 0 else "이동할 다른 만화가 없습니다.")
            elif self.playlist:
                self.show_toast("목록의 " + ("마지막" if step > 0 else "첫") + " 권입니다.")
            else:
                self.show_toast("이 폴더에 " + ("다음" if step > 0 else "이전") + " 권이 없습니다.")
            return
        self.save_progress()
        sib = self.db.get(sib["id"]) or sib
        if self.s.random_volume:
            if step < 0:
                self._rand_pos -= 1
            elif self._rand_pos + 1 < len(self._rand_history):
                self._rand_pos += 1
            else:
                self._rand_history = self._rand_history[: self._rand_pos + 1]
                self._rand_history.append(sib["id"])
                self._rand_pos = len(self._rand_history) - 1
            self._rand_seen.add(sib["id"])
            self._next_rand_id = None
            # 랜덤·일반 모드 모두 이전/다음 권 이동 시 무조건 1쪽(표지)부터 연다
            self.open_comic(sib, from_start=True, _keep_rand_history=True)
        else:
            self.open_comic(sib, from_start=True)
        self.show_toast(sib["title"], 1500)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.BackButton:
            self.open_volume(-1)
            e.accept()
            return
        if e.button() == Qt.MouseButton.ForwardButton:
            self.open_volume(+1)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() in (Qt.MouseButton.BackButton, Qt.MouseButton.ForwardButton):
            self.mousePressEvent(e)
            return
        super().mouseDoubleClickEvent(e)

    # ── 입력 ────────────────────────────────────────
    def handle_wheel(self, e) -> bool:
        dy = e.angleDelta().y()
        if dy == 0:
            return False
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.set_zoom(self.zoom * (1.1 if dy > 0 else 1 / 1.1))
            return True

        speed = max(0.5, min(5.0, float(getattr(self.s, "wheel_scroll_speed", 2.0))))
        vb = self.scroll.verticalScrollBar()
        now = time.time()

        # 웹툰 모드: 배율에 비례한 빠른 픽셀 스크롤 (끝에 닿으면 멈춤, 권 이동 안 함)
        if self.s.page_mode == "webtoon":
            step_px = round((dy / 120.0) * 140.0 * speed)
            if step_px == 0:
                step_px = 1 if dy > 0 else -1
            vb.setValue(max(0, min(vb.maximum(), vb.value() - step_px)))
            return True

        # 단면·양면 모드: 화면에 다 들어오면 지연 없이 휠 한 칸당 즉시 넘김 (첫/끝 쪽에서 멈춤)
        if vb.maximum() == 0:
            if now - self._wheel_last > 0.35 or (self._wheel_accum * dy < 0):
                self._wheel_accum = 0.0
            self._wheel_last = now
            self._wheel_accum += dy
            # 감도(speed)에 따라 빠르게 넘길 수 있되 최소 한 칸(120)당 1페이지 보장
            threshold = max(40.0, 120.0 / max(1.0, speed * 0.5))
            steps = int(abs(self._wheel_accum) // threshold)
            if steps > 0:
                forward = self._wheel_accum < 0
                self._wheel_accum -= (-steps if forward else steps) * threshold
                for _ in range(steps):
                    before = self.cur_spread
                    if forward:
                        self.next_page(allow_volume=False)
                    else:
                        self.prev_page(allow_volume=False)
                    if self.cur_spread == before:
                        self._wheel_accum = 0.0
                        break
            return True

        # 확대/폭 맞춤 상태: 먼저 페이지 내부 스크롤, 끝에 닿으면 다음/이전 쪽 (첫/끝 쪽에서는 멈춤)
        at_edge = (dy < 0 and vb.value() >= vb.maximum()) or (dy > 0 and vb.value() <= 0)
        if at_edge:
            if now >= self._edge_guard_until:
                self._edge_guard_until = now + 0.08
                if dy < 0:
                    self.next_page(allow_volume=False)
                else:
                    self.prev_page(allow_volume=False)
            return True
        step_px = round((dy / 120.0) * 140.0 * speed)
        if step_px == 0:
            step_px = 1 if dy > 0 else -1
        vb.setValue(max(0, min(vb.maximum(), vb.value() - step_px)))
        self._edge_guard_until = now + 0.22   # 스크롤하다 끝에 닿은 직후 바로 넘어가지 않도록
        return True

    def keyPressEvent(self, e):
        k = e.key()
        mod = e.modifiers()
        K = Qt.Key
        vb = self.scroll.verticalScrollBar()
        step = int(self._viewport()[1] * 0.85)
        if k == K.Key_Escape:
            if self._fullscreen:
                self.fullscreen_requested.emit()
            else:
                self.close_reader()
        elif k in (K.Key_Right, K.Key_Left):
            self.turn_side("right" if k == K.Key_Right else "left")
        elif k in (K.Key_Space, K.Key_PageDown, K.Key_Down):
            if mod & Qt.KeyboardModifier.ShiftModifier and k == K.Key_Space:
                self.keyPressEvent_up(vb, step)
            elif self.s.page_mode != "webtoon" and vb.value() < vb.maximum():
                self._smooth_scroll(step if k != K.Key_Down else 120)
            elif self.s.page_mode == "webtoon" and k == K.Key_Down:
                self._smooth_scroll(160)
            else:
                self.next_page()
        elif k in (K.Key_PageUp, K.Key_Up, K.Key_Backspace):
            if self.s.page_mode == "webtoon" and k == K.Key_Up:
                self._smooth_scroll(-160)
            else:
                self.keyPressEvent_up(vb, step if k != K.Key_Up else 120)
        elif k == K.Key_Home:
            self.goto_page(0)
        elif k == K.Key_End:
            self.goto_page(len(self.sizes) - 1)
        elif k in (K.Key_Return, K.Key_Enter, K.Key_F11):
            self.fullscreen_requested.emit()
        elif k == K.Key_1:
            self.set_mode("single")
        elif k == K.Key_2:
            self.set_mode("double")
        elif k == K.Key_3:
            self.set_mode("webtoon")
        elif k == K.Key_D:
            self.toggle_direction()
        elif k == K.Key_F:
            keys = ["page", "width", "original"]
            self.set_fit(keys[(keys.index(self.s.fit_mode) + 1) % 3])
        elif k == K.Key_U:
            self.toggle_upscale()
        elif k == K.Key_S:
            self.toggle_favorite()
        elif k == K.Key_B:
            if mod & Qt.KeyboardModifier.ShiftModifier:
                self.show_bookmarks_menu()
            else:
                self.toggle_bookmark()
        elif k == K.Key_G:
            self.ask_goto()
        elif k == K.Key_T:
            self.toggle_thumbs()
        elif k == K.Key_P:
            self.toggle_slideshow()
        elif k == K.Key_R:
            self.toggle_random_volume()
        elif k in (K.Key_Comma, K.Key_Period):
            self.set_slide_interval(self.s.slideshow_interval + (1 if k == K.Key_Period else -1))
        elif k == K.Key_Tab:
            self.toggle_bars()
        elif k == K.Key_BracketLeft:
            self.open_volume(-1)
        elif k == K.Key_BracketRight:
            self.open_volume(+1)
        elif k in (K.Key_Plus, K.Key_Equal):
            self.set_zoom(self.zoom * 1.15)
        elif k == K.Key_Minus:
            self.set_zoom(self.zoom / 1.15)
        elif k == K.Key_0:
            self.set_zoom(1.0)
        else:
            super().keyPressEvent(e)

    def keyPressEvent_up(self, vb, step):
        if self.s.page_mode != "webtoon" and vb.value() > 0:
            self._smooth_scroll(-step)
        else:
            self.prev_page()

    def focusNextPrevChild(self, nxt):
        return False   # Tab 키를 메뉴 토글로 쓰기 위해

    def eventFilter(self, obj, ev):
        if obj is self.scroll.viewport() and ev.type() == ev.Type.Resize:
            QTimer.singleShot(0, lambda: self.relayout(scroll_to="anchor"))
        return super().eventFilter(obj, ev)

    # ── 설정 변경 ────────────────────────────────────
    def set_mode(self, mode: str):
        self.s.page_mode = mode
        page = self.page
        self.zoom = 1.0
        self._rebuild_spreads()
        if self.spread_of:
            self.cur_spread = self.spread_of[page]
        self.relayout(scroll_to="page")
        if mode == "webtoon" and self.rects:
            self.scroll.verticalScrollBar().setValue(int(self.rects[page][1].top()))
        self._set_page(page)
        self._sync_controls()

    def toggle_direction(self):
        self.s.direction = "ltr" if self.s.direction == "rtl" else "rtl"
        self.relayout(scroll_to="anchor")
        self._sync_controls()
        self.show_toast("왼쪽 → 오른쪽으로 넘김" if self.s.direction == "ltr" else "오른쪽 → 왼쪽으로 넘김 (일본 만화)")

    def set_fit(self, fit: str):
        if fit == self.s.fit_mode and self.zoom == 1.0:
            return
        self.s.fit_mode = fit
        self.zoom = 1.0
        self.relayout(scroll_to="page")
        self._sync_controls()

    def set_zoom(self, z: float):
        self.zoom = max(0.25, min(6.0, z))
        self.relayout(scroll_to="anchor")
        self.show_toast(f"확대 {self.zoom * 100:.0f}%", 800)

    def toggle_upscale(self):
        self.s.upscale_enabled = not self.s.upscale_enabled
        self._clear_rendered()
        self._sync_controls()
        self.canvas.update()
        self.schedule()
        self.show_toast("AI 업스케일 켬" if self.s.upscale_enabled else "AI 업스케일 끔 (일반 보간)")

    def toggle_random_volume(self):
        self.s.random_volume = not self.s.random_volume
        self._next_rand_id = None
        if self.s.random_volume and self.comic and not self._rand_history:
            cid = self.comic["id"]
            self._rand_history = [cid]
            self._rand_pos = 0
            self._rand_seen = {cid}
        self._sync_controls()
        self.show_toast("랜덤 권 넘기기 켬 (] / 마우스 앞으로: 랜덤, [ / 뒤로: 이전)"
                        if self.s.random_volume else "랜덤 권 넘기기 끔 (순서대로 넘김)")

    def toggle_favorite(self):
        if not self.comic:
            return
        fav = not self.comic["favorite"]
        self.comic["favorite"] = int(fav)
        self.db.set_favorite(self.comic["id"], fav)
        self.favorite_changed.emit(self.comic["id"], fav)
        self._sync_controls()
        self.show_toast("★ 즐겨찾기에 추가" if fav else "즐겨찾기에서 제거")

    def _sync_bookmark_btn(self):
        marked = self.page in self._bookmarks
        self.bm_btn.setIcon(icons.icon("bookmark_filled", "#e8a33d") if marked else icons.icon("bookmark"))

    def toggle_bookmark(self):
        if not self.comic or not self.sizes:
            return
        added = self.db.toggle_bookmark(self.comic["id"], self.page)
        if added:
            self._bookmarks.add(self.page)
        else:
            self._bookmarks.discard(self.page)
        self._sync_bookmark_btn()
        self.thumb_panel.set_bookmarks(self._bookmarks)
        self.show_toast(f"{self.page + 1}쪽 북마크 추가" if added else f"{self.page + 1}쪽 북마크 해제", 1500)

    def show_bookmarks_menu(self):
        if not self.comic:
            return
        pos = self.bm_btn.mapToGlobal(QPoint(0, self.bm_btn.height())) if self.top.isVisible() else \
            self.mapToGlobal(QPoint(self.width() // 2, 60))
        self._fill_bookmark_menu()
        self.bm_menu.exec(pos)

    def _fill_bookmark_menu(self):
        self.bm_menu.clear()
        if not self.comic:
            return
        marked = self.page in self._bookmarks
        self.bm_menu.addAction(
            f"{self.page + 1}쪽 북마크 해제\tB" if marked else f"{self.page + 1}쪽 북마크 추가\tB",
            self.toggle_bookmark,
        )
        if self._bookmarks:
            self.bm_menu.addSeparator()
            for pg in sorted(self._bookmarks):
                prefix = "• " if pg == self.page else "   "
                self.bm_menu.addAction(f"{prefix}{pg + 1}쪽", lambda _=False, p=pg: self.goto_page(p))
            self.bm_menu.addSeparator()
            self.bm_menu.addAction("북마크 모두 지우기", self._clear_bookmarks)

    def _clear_bookmarks(self):
        if not self.comic:
            return
        self.db.clear_bookmarks(self.comic["id"])
        self._bookmarks.clear()
        self._sync_bookmark_btn()
        self.thumb_panel.set_bookmarks(self._bookmarks)
        self.show_toast("이 권의 북마크를 모두 지웠습니다", 1500)

    def ask_goto(self):
        if not self.sizes:
            return
        v, ok = QInputDialog.getInt(self, "쪽 이동", f"이동할 쪽 (1 ~ {len(self.sizes)})",
                                    self.page + 1, 1, len(self.sizes))
        if ok:
            self.goto_page(v - 1)
        self.setFocus()

    def _clear_rendered(self):
        self.rendered.clear()
        self._stale.clear()

    def on_upscaler_status(self, msg: str):
        self.upscale_status = msg
        self._stale.update(self.rendered)   # 지우지 않고 새 렌더로 바꿔 끼운다 (깜빡임 방지)
        self.canvas.update()
        self.schedule()

    # ── 슬라이드쇼 (n초마다 자동 넘김) ──────────────────
    def toggle_slideshow(self):
        if self._slide_timer.isActive():
            self.stop_slideshow()
        else:
            self.start_slideshow()

    def start_slideshow(self):
        if not self.comic:
            return
        self._slide_timer.start(int(self.s.slideshow_interval * 1000))
        self._sync_controls()
        self.show_toast(f"▶ 자동 넘김 시작 · {self.s.slideshow_interval:g}초마다  (P: 멈춤, , . : 간격)")

    def stop_slideshow(self, quiet=False, reason=""):
        was = self._slide_timer.isActive()
        self._slide_timer.stop()
        self._sync_controls()
        if was and not quiet:
            self.show_toast(reason or "⏸ 자동 넘김 멈춤")

    def set_slide_interval(self, sec: float):
        self.s.slideshow_interval = max(1.0, min(120.0, float(sec)))
        if self._slide_timer.isActive():
            self._slide_timer.start(int(self.s.slideshow_interval * 1000))
        self._sync_controls()
        self.show_toast(f"자동 넘김 간격 {self.s.slideshow_interval:g}초", 1200)

    def _slide_tick(self):
        self._slide_ticking = True
        try:
            if not self._at_end():
                if self.s.page_mode == "webtoon":
                    self._smooth_scroll(int(self._viewport()[1] * 0.9))
                else:
                    self.go_spread(self.cur_spread + 1)
            elif self.s.slideshow_next_volume and self._sibling(+1):
                self.open_volume(+1)
            else:
                self.stop_slideshow(reason="마지막 페이지 · 자동 넘김을 멈췄습니다")
        finally:
            self._slide_ticking = False

    def _fill_slide_menu(self):
        m = self.slide_menu
        m.clear()
        group = QActionGroup(m)
        for sec in (2, 3, 5, 8, 10, 15, 20, 30):
            a = m.addAction(f"{sec}초마다")
            a.setCheckable(True)
            a.setChecked(abs(self.s.slideshow_interval - sec) < 1e-6)
            group.addAction(a)
            a.triggered.connect(lambda _=False, v=sec: self.set_slide_interval(v))
        m.addAction("직접 입력…", self._ask_slide_interval)
        m.addSeparator()
        nv = m.addAction("권이 끝나면 다음 권으로 이어서")
        nv.setCheckable(True)
        nv.setChecked(self.s.slideshow_next_volume)
        nv.toggled.connect(lambda v: setattr(self.s, "slideshow_next_volume", v))
        rv = m.addAction("랜덤으로 다음 권 넘기기 (R)")
        rv.setCheckable(True)
        rv.setChecked(self.s.random_volume)
        rv.triggered.connect(self.toggle_random_volume)

    def _ask_slide_interval(self):
        v, ok = QInputDialog.getDouble(self, "자동 넘김 간격", "몇 초마다 넘길까요?",
                                       self.s.slideshow_interval, 1.0, 120.0, 1)
        if ok:
            self.set_slide_interval(v)
        self.setFocus()

    def set_fullscreen(self, fs: bool):
        self._fullscreen = fs
        vis = True if self.s.pin_reader_bars else (not fs)
        self.top.setVisible(vis)
        self.bottom.setVisible(vis)

    def _on_center_click(self):
        if not self.s.pin_reader_bars:
            self.toggle_bars()

    def toggle_thumbs(self):
        self.s.reader_thumbs_open = not self.s.reader_thumbs_open
        self.thumb_panel.setVisible(self.s.reader_thumbs_open)
        self._sync_controls()
        self.setFocus()

    def _on_thumb_page_selected(self, page: int):
        self.goto_page(page)
        self.setFocus()

    def toggle_pin_bars(self):
        self.s.pin_reader_bars = not self.s.pin_reader_bars
        if self.s.pin_reader_bars:
            self.top.setVisible(True)
            self.bottom.setVisible(True)
        self._sync_controls()
        self.show_toast("상·하단 바 고정 켬" if self.s.pin_reader_bars else "상·하단 바 고정 끔 (전체 화면·클릭 시 자동 숨김)")

    def toggle_bars(self):
        if self.s.pin_reader_bars:
            self.top.setVisible(True)
            self.bottom.setVisible(True)
            self.show_toast("상·하단 바가 고정되어 있습니다 (우측 핀 버튼으로 해제)", 1500)
            return
        vis = not self.top.isVisible()
        self.top.setVisible(vis)
        self.bottom.setVisible(vis)

    def _sync_controls(self):
        for b in self.mode_group.buttons():
            b.setChecked(b.property("mode") == self.s.page_mode)
        self.dir_btn.setText("← 오른쪽부터" if self.s.direction == "rtl" else "왼쪽부터 →")
        self.fit_combo.blockSignals(True)
        self.fit_combo.setCurrentIndex(["page", "width", "original"].index(self.s.fit_mode))
        self.fit_combo.blockSignals(False)
        self.fit_combo.setEnabled(self.s.page_mode != "webtoon")
        self.up_btn.setChecked(self.s.upscale_enabled)
        self.act_shuffle.setChecked(self.s.random_volume)
        self.thumbs_btn.setChecked(bool(self.s.reader_thumbs_open))
        self.act_pin.setChecked(self.s.pin_reader_bars)
        on = [label for label, flag in (("랜덤 권 넘기기", self.s.random_volume),
                                        ("상·하단 바 고정", self.s.pin_reader_bars)) if flag]
        self.more_btn.setProperty("active", bool(on))
        self.more_btn.setToolTip("추가 옵션" + (f"  ·  켜짐: {', '.join(on)}" if on else ""))
        self.more_btn.style().unpolish(self.more_btn)
        self.more_btn.style().polish(self.more_btn)
        running = self._slide_timer.isActive()
        iv = f"{self.s.slideshow_interval:g}초"
        self.slide_btn.setText(f"자동 {iv}" if running else "자동 넘김")
        self.slide_btn.setIcon(icons.icon("pause", "#e8a33d") if running else icons.icon("play"))
        self.slide_btn.setStyleSheet(f"color: {theme.ACCENT.name()};" if running else "")
        fav = bool(self.comic and self.comic["favorite"])
        self.fav_btn.setIcon(icons.icon("star_filled", "#e8a33d") if fav else icons.icon("star"))
        self._sync_bookmark_btn()
        n = len(self.sizes)
        self.slider.blockSignals(True)
        self.slider.setRange(1, max(1, n))
        inverted = self.s.direction == "rtl" and self.s.page_mode != "webtoon"
        self.slider.setInvertedAppearance(inverted)
        # 오른쪽부터 읽을 때는 진행 막대도 오른쪽에서 채워지도록 색을 맞바꾼다
        done, rest = theme.ACCENT.name(), "#303644"
        if inverted:
            done, rest = rest, done
        self.slider.setStyleSheet(
            f"QSlider::sub-page:horizontal {{ background: {done}; border-radius: 2px; }}"
            f"QSlider::add-page:horizontal {{ background: {rest}; border-radius: 2px; }}")
        self.slider.blockSignals(False)
        if n:
            self._set_page(self.page)

    def _update_title(self):
        c = self.comic
        if not c:
            self.title.setText("")
            return
        name = display_name(c)
        shown = name + (f"  ·  {c['author']}" if c.get("author") else "")
        tip = c["title"] + (f"\n{c['path']}" if c.get("path") else "")
        self.title.setText(shown, tooltip=tip)

    def show_toast(self, text: str, ms: int = 2000):
        self.toast.setText(text)
        self.toast.adjustSize()
        area = self.scroll.geometry()
        self.toast.move(area.center().x() - self.toast.width() // 2, area.bottom() - self.toast.height() - 30)
        self.toast.raise_()
        self.toast.show()
        self._toast_timer.start(ms)
