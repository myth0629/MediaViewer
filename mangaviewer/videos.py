"""영상 탭: 16:9 썸네일 격자 / 목록, 즐겨찾기, 본 것 표시, 외부 플레이어(팟플레이어 등)로 재생."""
from __future__ import annotations

import os
import time
from datetime import datetime

from PySide6.QtCore import (QAbstractTableModel, QEvent, QModelIndex, QPoint, QRect, QSize,
                            QSortFilterProxyModel, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QColor, QDesktopServices, QFont, QFontMetrics,
                           QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QPolygon, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem, QMenu,
                               QPushButton, QSizePolicy, QSlider, QStackedWidget, QStyle,
                               QStyledItemDelegate, QTableView, QToolBar, QToolButton, QVBoxLayout,
                               QWidget)

from . import theme
from .cache import ByteLRU
from .db import Database
from .library import two_line_elide
from .sources import natural_key
from .thumbs import ThumbnailLoader
from .videotools import VideoScanner, make_video_thumb, play, resolve_player, video_thumb_path

ROLE = Qt.ItemDataRole.UserRole + 1
(C_FAV, C_TITLE, C_FOLDER, C_DUR, C_RES, C_SIZE, C_VIEWS, C_PLAYED, C_ADDED) = range(9)
HEADERS = ["★", "제목", "폴더", "길이", "해상도", "크기", "재생", "최근 재생", "추가한 날"]
SORTS = [("title", "제목순"), ("added", "최근 추가순"), ("played", "최근 재생순"),
         ("views", "많이 본 순"), ("duration", "길이순"), ("size", "크기순")]
HEADER_SORT = {C_FAV: "fav", C_TITLE: "title", C_FOLDER: "title", C_DUR: "duration",
               C_RES: "res", C_SIZE: "size", C_VIEWS: "views", C_PLAYED: "played", C_ADDED: "added"}
CATEGORIES = [("all", "전체"), ("fav", "즐겨찾기"), ("unwatched", "안 본 영상"), ("watched", "본 영상")]
THUMB_POSITIONS = (0.12, 0.28, 0.45, 0.62, 0.8)


def fmt_duration(sec: float) -> str:
    if not sec:
        return ""
    s = int(round(sec))
    h, m, s = s // 3600, s // 60 % 60, s % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_size(b: int) -> str:
    if b >= 1 << 30:
        return f"{b / (1 << 30):.1f}GB"
    if b >= 1 << 20:
        return f"{b / (1 << 20):.0f}MB"
    return f"{b / 1024:.0f}KB"


def fmt_res(v: dict) -> str:
    h = v["height"]
    if not h:
        return ""
    for name, lim in (("8K", 4320), ("4K", 2160), ("1440p", 1440), ("1080p", 1080), ("720p", 720)):
        if min(v["width"], h) >= lim * 0.95:
            return name
    return f"{min(v['width'], h)}p"


def _fmt_time(ts) -> str:
    if not ts:
        return ""
    d = datetime.fromtimestamp(ts)
    days = (datetime.now().date() - d.date()).days
    if days == 0:
        return d.strftime("오늘 %H:%M")
    if days == 1:
        return "어제"
    if days < 7:
        return f"{days}일 전"
    return d.strftime("%Y-%m-%d")


def _sort_key(key: str):
    return {
        "added": lambda v: (v["added_at"], v["_kt"]),
        "played": lambda v: (v["last_played"] or 0, v["_kt"]),
        "views": lambda v: (v["play_count"], v["last_played"] or 0, v["_kt"]),
        "duration": lambda v: (v["duration"], v["_kt"]),
        "size": lambda v: (v["size"], v["_kt"]),
        "res": lambda v: (v["height"], v["_kt"]),
        "fav": lambda v: (-v["favorite"], v["_kt"]),
    }.get(key, lambda v: v["_kt"])


class VideoModel(QAbstractTableModel):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.rows: list[dict] = []
        self.row_of: dict[int, int] = {}
        self.thumbs = ByteLRU(128 * 1024 * 1024)
        self.loader = ThumbnailLoader(self, maker=make_video_thumb, path_fn=video_thumb_path)
        self.loader.ready.connect(self._thumb_ready)
        self.sort_key, self.sort_desc = "title", False

    @staticmethod
    def _prep(v):
        v["_kt"] = (natural_key(v["folder"]), natural_key(v["title"]))
        v["_fold"] = (v["title"] + "\n" + v["folder"]).casefold()
        return v

    def _reindex(self):
        self.row_of = {v["id"]: i for i, v in enumerate(self.rows)}

    def reload(self):
        self.beginResetModel()
        self.rows = [self._prep(v) for v in self.db.all_videos()]
        self.rows.sort(key=_sort_key(self.sort_key), reverse=self.sort_desc)
        self._reindex()
        self.endResetModel()

    def set_sort(self, key, desc):
        self.sort_key, self.sort_desc = key, desc
        self.resort()

    def resort(self):
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        ids = [(self.rows[i.row()]["id"], i.column()) for i in old]
        self.rows.sort(key=_sort_key(self.sort_key), reverse=self.sort_desc)
        self._reindex()
        self.changePersistentIndexList(old, [self.index(self.row_of[i], c) for i, c in ids])
        self.layoutChanged.emit()

    def upsert_rows(self, rows):
        new = []
        for v in rows:
            self._prep(v)
            r = self.row_of.get(v["id"])
            if r is None:
                new.append(v)
            else:
                if v["mtime"] != self.rows[r]["mtime"]:
                    self.thumbs.pop(v["id"])
                    self.loader.forget(v["id"])
                self.rows[r].update(v)
                self.dataChanged.emit(self.index(r, 0), self.index(r, len(HEADERS) - 1))
        if new:
            first = len(self.rows)
            self.beginInsertRows(QModelIndex(), first, first + len(new) - 1)
            self.rows.extend(new)
            for i, v in enumerate(new, first):
                self.row_of[v["id"]] = i
            self.endInsertRows()
            self.resort()

    def remove_paths(self, paths):
        gone = set(paths)
        if not any(v["path"] in gone for v in self.rows):
            return
        self.beginResetModel()
        self.rows = [v for v in self.rows if v["path"] not in gone]
        self._reindex()
        self.endResetModel()

    def update(self, vid, **fields):
        r = self.row_of.get(vid)
        if r is None:
            return
        self.rows[r].update(fields)
        self.dataChanged.emit(self.index(r, 0), self.index(r, len(HEADERS) - 1))

    def get(self, vid):
        r = self.row_of.get(vid)
        return self.rows[r] if r is not None else None

    def thumb(self, v, tw, th):
        pm = self.thumbs.get(v["id"])
        if pm is None or pm.width() != tw or pm.height() != th:
            self.loader.request(v, tw, th)
        return pm

    def _thumb_ready(self, vid, tw, img):
        r = self.row_of.get(vid)
        if r is None:
            return
        self.thumbs.put(vid, QPixmap.fromImage(img))
        idx = self.index(r, C_TITLE)
        self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        v = self.rows[index.row()]
        col = index.column()
        if role == ROLE:
            return v
        if role == Qt.ItemDataRole.DisplayRole:
            return {
                C_FAV: "★" if v["favorite"] else "☆", C_TITLE: v["title"], C_FOLDER: v["folder"],
                C_DUR: fmt_duration(v["duration"]), C_RES: fmt_res(v), C_SIZE: fmt_size(v["size"]),
                C_VIEWS: f"{v['play_count']}회" if v["play_count"] else "",
                C_PLAYED: _fmt_time(v["last_played"]), C_ADDED: _fmt_time(v["added_at"]),
            }[col]
        if role == Qt.ItemDataRole.ForegroundRole:
            if col == C_FAV:
                return theme.ACCENT if v["favorite"] else theme.SUBTEXT
            if col != C_TITLE:
                return theme.SUBTEXT
            if v["play_count"]:
                return QColor("#b8bcc4")
        if role == Qt.ItemDataRole.TextAlignmentRole and col in (C_FAV, C_DUR, C_RES, C_SIZE, C_VIEWS):
            return Qt.AlignmentFlag.AlignCenter
        if role == Qt.ItemDataRole.ToolTipRole:
            return v["path"]
        return None


class VideoFilter(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.category, self.folder, self.text = "all", None, ""

    def set_filter(self, category=None, folder=..., text=None):
        changed = False
        if category is not None and category != self.category:
            self.category, changed = category, True
        if folder is not ... and folder != self.folder:
            self.folder, changed = folder, True
        if text is not None and text.strip().casefold() != self.text:
            self.text, changed = text.strip().casefold(), True
        if changed:
            self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        v = self.sourceModel().rows[row]
        c = self.category
        if c == "fav" and not v["favorite"]:
            return False
        if c == "unwatched" and v["play_count"]:
            return False
        if c == "watched" and not v["play_count"]:
            return False
        if self.folder is not None and v["folder"] != self.folder \
                and not v["folder"].startswith(self.folder + "/"):
            return False
        return not self.text or self.text in v["_fold"]


class VideoDelegate(QStyledItemDelegate):
    TEXT_H = 50
    PAD = 8

    def __init__(self, view, model: VideoModel, on_star):
        super().__init__(view)
        self.view, self.model, self.on_star = view, model, on_star
        self.thumb_w = 260
        self._elide = {}
        base = QFont(view.font())
        self.f_title = QFont(base); self.f_title.setPixelSize(13)
        self.f_info = QFont(base); self.f_info.setPixelSize(11)
        self.f_badge = QFont(base); self.f_badge.setPixelSize(11); self.f_badge.setBold(True)
        self.f_star = QFont(base); self.f_star.setPixelSize(16)
        self.fm_title, self.fm_info = QFontMetrics(self.f_title), QFontMetrics(self.f_info)
        self.fm_badge = QFontMetrics(self.f_badge)

    def thumb_h(self):
        return round(self.thumb_w * 9 / 16)

    def sizeHint(self, option, index):
        return QSize(self.thumb_w + self.PAD * 2, self.thumb_h() + self.TEXT_H + self.PAD)

    def _thumb_rect(self, rect):
        return QRect(rect.x() + self.PAD, rect.y() + self.PAD, self.thumb_w, self.thumb_h())

    @staticmethod
    def _star_rect(t):
        return QRect(t.right() - 31, t.top() + 6, 26, 26)

    def paint(self, p: QPainter, option, index):
        v = index.data(ROLE)
        if v is None:
            return
        p.save()
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        t = self._thumb_rect(option.rect)
        dpr = self.view.devicePixelRatioF()
        tw, th = round(t.width() * dpr), round(t.height() * dpr)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(t, 6, 6)
        p.fillPath(clip, theme.CARD)
        p.setClipPath(clip)
        pm = self.model.thumb(v, tw, th)
        if pm is not None:
            if pm.width() != tw:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(t, pm)
        else:
            p.setPen(theme.SUBTEXT)
            p.setFont(self.f_info)
            p.drawText(t, Qt.AlignmentFlag.AlignCenter,
                       "미리보기 없음" if self.model.loader.has_failed(v["id"]) else "썸네일 만드는 중")
        if v["play_count"] and not hover:
            p.fillRect(t, QColor(0, 0, 0, 70))   # 본 영상은 살짝 어둡게
        if hover:
            p.fillRect(t, QColor(0, 0, 0, 60))
            r = min(t.width(), t.height()) // 6
            c = t.center()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawEllipse(c, r, r)
            p.setBrush(QColor(255, 255, 255, 230))
            p.drawPolygon(QPolygon([QPoint(c.x() - r // 3, c.y() - r // 2),
                                    QPoint(c.x() - r // 3, c.y() + r // 2),
                                    QPoint(c.x() + r // 2, c.y())]))
        # 길이 배지
        dur = fmt_duration(v["duration"])
        if dur:
            p.setFont(self.f_badge)
            bw = self.fm_badge.horizontalAdvance(dur) + 10
            br = QRect(t.right() - bw - 5, t.bottom() - 22, bw, 18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawRoundedRect(br, 4, 4)
            p.setPen(QColor("#f0f0f0"))
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, dur)
        if v["play_count"]:
            p.setFont(self.f_badge)
            br = QRect(t.left() + 6, t.top() + 6, 42, 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawRoundedRect(br, 4, 4)
            p.setPen(QColor("#d0d0d0"))
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, "✓ 봄")
        p.setClipping(False)
        if v["favorite"] or hover:
            st = self._star_rect(t)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawEllipse(st)
            p.setPen(theme.ACCENT if v["favorite"] else QColor(255, 255, 255, 170))
            p.setFont(self.f_star)
            p.drawText(st, Qt.AlignmentFlag.AlignCenter, "★" if v["favorite"] else "☆")
        if selected:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(theme.ACCENT, 2))
            p.drawRoundedRect(t.adjusted(-2, -2, 2, 2), 8, 8)

        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        x, y, w = t.left(), t.bottom() + 6, t.width()
        lh = self.fm_title.height()
        key = (v["title"], w)
        lines = self._elide.get(key)
        if lines is None:
            if len(self._elide) > 6000:
                self._elide.clear()
            lines = self._elide[key] = two_line_elide(self.fm_title, v["title"], w)
        p.setFont(self.f_title)
        p.setPen(theme.TEXT)
        for line in lines:
            p.drawText(QRect(x, y, w, lh), Qt.AlignmentFlag.AlignLeft, line)
            y += lh
        if len(lines) == 1:
            p.setFont(self.f_info)
            p.setPen(theme.SUBTEXT)
            parts = [s for s in (v["folder"], fmt_res(v), fmt_size(v["size"])) if s]
            p.drawText(QRect(x, y + 1, w, lh), Qt.AlignmentFlag.AlignLeft,
                       self.fm_info.elidedText(" · ".join(parts), Qt.TextElideMode.ElideRight, w))
        p.restore()

    def editorEvent(self, event, model, option, index):
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if self._star_rect(self._thumb_rect(option.rect)).contains(event.position().toPoint()):
                self.on_star(index.data(ROLE))
                return True
        return False


class VideoLibraryWidget(QWidget):
    status_message = Signal(str)
    settings_requested = Signal()
    update_requested = Signal()

    def __init__(self, db: Database, settings, parent=None):
        super().__init__(parent)
        self.db, self.s = db, settings
        self.model = VideoModel(db, self)
        self.model.sort_key, self.model.sort_desc = settings.video_sort_key, settings.video_sort_desc
        self.model.loader.meta.connect(self._on_meta)
        self.proxy = VideoFilter(self)
        self.proxy.setSourceModel(self.model)
        self.scanner: VideoScanner | None = None
        self._meta: dict[int, dict] = {}
        self._meta_timer = QTimer(self, singleShot=True, interval=800)
        self._meta_timer.timeout.connect(self._flush_meta)
        self.setAcceptDrops(True)

        tb = QToolBar()
        add = QToolButton(text="＋ 영상 폴더 추가")
        add.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        add.clicked.connect(self.add_folder)
        self.roots_menu = QMenu(self)
        self.roots_menu.aboutToShow.connect(self._fill_roots_menu)
        add.setMenu(self.roots_menu)
        tb.addWidget(add)
        tb.addAction("⟳ 새로고침", self.rescan)
        tb.addSeparator()
        self.search = QLineEdit(placeholderText="제목·폴더 검색  (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(320)
        self._search_timer = QTimer(self, singleShot=True, interval=150)
        self._search_timer.timeout.connect(lambda: self.proxy.set_filter(text=self.search.text()))
        self.search.textChanged.connect(lambda _: self._search_timer.start())
        tb.addWidget(self.search)
        self.sort_combo = QComboBox()
        for k, label in SORTS:
            self.sort_combo.addItem(label, k)
        self.sort_combo.setCurrentIndex(max(0, self.sort_combo.findData(settings.video_sort_key)))
        self.sort_combo.currentIndexChanged.connect(self._sort_combo_changed)
        tb.addWidget(self.sort_combo)
        self.order_btn = QToolButton(checkable=True)
        self.order_btn.setChecked(settings.video_sort_desc)
        self.order_btn.toggled.connect(self._apply_sort)
        tb.addWidget(self.order_btn)
        sp = QWidget()
        sp.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(sp)
        self.player_label = QLabel()
        self.player_label.setStyleSheet("color: #9aa0a8; padding-right: 8px;")
        tb.addWidget(self.player_label)
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(160, 420)
        self.size_slider.setValue(settings.video_thumb_size)
        self.size_slider.setFixedWidth(120)
        self.size_slider.setToolTip("썸네일 크기 (Ctrl+휠)")
        self.size_slider.valueChanged.connect(self._set_thumb_size)
        tb.addWidget(self.size_slider)
        g = QActionGroup(self)
        self.act_grid = QAction("▦ 썸네일", self, checkable=True)
        self.act_list = QAction("☰ 목록", self, checkable=True)
        for a in (self.act_grid, self.act_list):
            g.addAction(a)
            tb.addAction(a)
        self.act_grid.triggered.connect(lambda: self.set_view("grid"))
        self.act_list.triggered.connect(lambda: self.set_view("list"))
        tb.addSeparator()
        self.act_update = tb.addAction("⬆ 업데이트", self.update_requested.emit)
        self.act_update.setToolTip("GitHub에서 새 버전 확인 및 업데이트")
        tb.addAction("⚙ 설정", self.settings_requested.emit)

        self.sidebar = QListWidget(objectName="sidebar")
        self.sidebar.setFixedWidth(210)
        self.sidebar.currentItemChanged.connect(self._sidebar_changed)
        self._sidebar_timer = QTimer(self, singleShot=True, interval=300)
        self._sidebar_timer.timeout.connect(self._rebuild_sidebar)

        self.grid = QListView(objectName="grid")
        self.grid.setViewMode(QListView.ViewMode.IconMode)
        self.grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid.setMovement(QListView.Movement.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setLayoutMode(QListView.LayoutMode.Batched)
        self.grid.setBatchSize(500)
        self.grid.setSpacing(6)
        self.grid.setMouseTracking(True)
        self.grid.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.grid.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.grid.verticalScrollBar().setSingleStep(30)
        self.grid.setModel(self.proxy)
        self.grid.setModelColumn(C_TITLE)
        self.delegate = VideoDelegate(self.grid, self.model, self.toggle_favorite)
        self.delegate.thumb_w = settings.video_thumb_size
        self.grid.setItemDelegate(self.delegate)
        self.grid.viewport().installEventFilter(self)
        self._relayout = QTimer(self, singleShot=True, interval=60)
        self._relayout.timeout.connect(self.grid.doItemsLayout)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(C_TITLE, QHeaderView.ResizeMode.Stretch)
        for col, w in ((C_FAV, 36), (C_FOLDER, 200), (C_DUR, 80), (C_RES, 70), (C_SIZE, 80),
                       (C_VIEWS, 60), (C_PLAYED, 100), (C_ADDED, 100)):
            self.table.setColumnWidth(col, w)
        hh.sectionClicked.connect(self._header_clicked)
        self.table.clicked.connect(lambda i: i.column() == C_FAV and self.toggle_favorite(i.data(ROLE)))

        for view in (self.grid, self.table):
            # activated = 더블클릭 또는 Enter (doubleClicked 와 함께 연결하면 두 번 실행됨)
            view.activated.connect(self._activated)
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(self._context_menu)

        empty = QWidget()
        el = QVBoxLayout(empty)
        el.addStretch()
        msg = QLabel("등록된 영상이 없습니다.\n영상 폴더를 추가하거나 창에 끌어다 놓으세요.\n"
                     "재생은 팟플레이어(설정에서 다른 프로그램 지정 가능)로 열립니다.", objectName="empty")
        msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btn = QPushButton("영상 폴더 추가")
        btn.setFixedWidth(180)
        btn.clicked.connect(self.add_folder)
        el.addWidget(msg)
        el.addSpacing(12)
        el.addWidget(btn, alignment=Qt.AlignmentFlag.AlignCenter)
        el.addStretch()

        self.stack = QStackedWidget()
        for wdg in (self.grid, self.table, empty):
            self.stack.addWidget(wdg)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.sidebar)
        body.addWidget(self.stack, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addLayout(body)

        QShortcut(QKeySequence.StandardKey.Find, self, self.search.setFocus)
        QShortcut(QKeySequence("Ctrl+D"), self, lambda: self.toggle_favorite(self._current()))

        self._view = settings.video_view_mode
        self._apply_sort()
        self.set_view(self._view)
        self.update_player_label()

    # ── 데이터 ─────────────────────────────────────
    def reload(self):
        self.model.reload()
        self._rebuild_sidebar()
        self._update_stack()

    def rescan(self):
        roots = self.db.video_roots()
        if not roots:
            self.reload()
            return
        if self.scanner:
            self.scanner.stop()
        self.scanner = VideoScanner(roots)
        self.scanner.progress.connect(self.status_message.emit)
        self.scanner.batch.connect(self._add_rows)
        self.scanner.removed.connect(self._remove_paths)
        self.scanner.finished.connect(self._scan_done)
        self.scanner.start()

    def _add_rows(self, rows):
        self.model.upsert_rows(rows)
        self._update_stack()
        self._sidebar_timer.start()

    def _remove_paths(self, paths):
        self.model.remove_paths(paths)
        self._update_stack()
        self._sidebar_timer.start()

    def _scan_done(self, changed):
        self._rebuild_sidebar()
        self.status_message.emit(f"영상 {len(self.model.rows)}개" + (f" · {changed}건 갱신" if changed else ""))
        # 길이 정보와 썸네일은 쉬는 시간에 미리 만들어 둔다
        self.model.loader.prewarm(list(self.model.rows))

    def _on_meta(self, vid, info):
        self._meta[vid] = info
        if not self._meta_timer.isActive():
            self._meta_timer.start()

    def _flush_meta(self):
        items, self._meta = self._meta, {}
        if not items:
            return
        self.db.set_video_meta_many([(vid, m["duration"], m["width"], m["height"]) for vid, m in items.items()])
        for vid, m in items.items():
            self.model.update(vid, **m)
        if self.model.sort_key in ("duration", "res"):
            self.model.resort()

    def _rebuild_sidebar(self):
        self._sidebar_timer.stop()
        cur = self.sidebar.currentItem()
        cur_key = cur.data(Qt.ItemDataRole.UserRole) if cur else ("cat", "all")
        counts = {"all": 0, "fav": 0, "unwatched": 0, "watched": 0}
        folders: dict[str, int] = {}
        for v in self.model.rows:
            counts["all"] += 1
            counts["fav"] += bool(v["favorite"])
            counts["watched" if v["play_count"] else "unwatched"] += 1
            if v["folder"]:
                top = v["folder"].split("/")[0]
                folders[top] = folders.get(top, 0) + 1
        self.sidebar.setUpdatesEnabled(False)
        self.sidebar.blockSignals(True)
        self.sidebar.clear()
        select = None
        for k, label in CATEGORIES:
            it = QListWidgetItem(f"{label}   {counts[k]}")
            it.setData(Qt.ItemDataRole.UserRole, ("cat", k))
            self.sidebar.addItem(it)
            if cur_key == ("cat", k):
                select = it
        if folders:
            head = QListWidgetItem("폴더")
            head.setFlags(Qt.ItemFlag.NoItemFlags)
            head.setForeground(theme.SUBTEXT)
            f = head.font(); f.setPixelSize(11); head.setFont(f)
            self.sidebar.addItem(head)
            for name in sorted(folders, key=natural_key):
                it = QListWidgetItem(f"{name}   {folders[name]}")
                it.setData(Qt.ItemDataRole.UserRole, ("folder", name))
                self.sidebar.addItem(it)
                if cur_key == ("folder", name):
                    select = it
        self.sidebar.setCurrentItem(select or self.sidebar.item(0))
        self.sidebar.blockSignals(False)
        self.sidebar.setUpdatesEnabled(True)
        self._sidebar_changed(self.sidebar.currentItem(), None)

    def _sidebar_changed(self, item, _prev):
        if not item:
            return
        kind, key = item.data(Qt.ItemDataRole.UserRole)
        if kind == "cat":
            self.proxy.set_filter(category=key, folder=None)
        else:
            self.proxy.set_filter(category="all", folder=key)

    def _sort_combo_changed(self, _idx):
        if self.sort_combo.currentData() == "views" and not self.order_btn.isChecked():
            self.order_btn.blockSignals(True)
            self.order_btn.setChecked(True)
            self.order_btn.blockSignals(False)
        self._apply_sort()

    def _apply_sort(self, *_):
        key, desc = self.sort_combo.currentData(), self.order_btn.isChecked()
        self.order_btn.setText("↓ 내림차순" if desc else "↑ 오름차순")
        self.s.video_sort_key, self.s.video_sort_desc = key, desc
        self.model.set_sort(key, desc)

    def _header_clicked(self, col):
        key = HEADER_SORT[col]
        i = self.sort_combo.findData(key)
        if i >= 0:
            if i == self.sort_combo.currentIndex():
                self.order_btn.toggle()
            else:
                self.sort_combo.setCurrentIndex(i)
        else:
            same = self.model.sort_key == key
            self.model.set_sort(key, not self.model.sort_desc if same else False)

    def set_view(self, mode):
        self._view = self.s.video_view_mode = mode
        (self.act_grid if mode == "grid" else self.act_list).setChecked(True)
        self.size_slider.setVisible(mode == "grid")
        self._update_stack()

    def _update_stack(self):
        self.stack.setCurrentIndex(2 if not self.model.rows else (0 if self._view == "grid" else 1))

    def _set_thumb_size(self, v):
        self.delegate.thumb_w = self.s.video_thumb_size = v
        self.model.loader.cancel_all()
        self._relayout.start()

    def eventFilter(self, obj, ev):
        if obj is self.grid.viewport() and ev.type() == QEvent.Type.Wheel \
                and ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.size_slider.setValue(self.size_slider.value() + (16 if ev.angleDelta().y() > 0 else -16))
            return True
        return super().eventFilter(obj, ev)

    # ── 동작 ─────────────────────────────────────────
    def _view_widget(self):
        return self.grid if self._view == "grid" else self.table

    def _current(self):
        i = self._view_widget().currentIndex()
        return i.data(ROLE) if i.isValid() else None

    def _selected(self) -> list[dict]:
        view = self._view_widget()
        rows = sorted({i.row() for i in view.selectionModel().selectedIndexes()})
        return [self.proxy.index(r, C_TITLE).data(ROLE) for r in rows]

    def _activated(self, idx):
        v = idx.data(ROLE)
        sel = self._selected()
        self.play_items(sel if v in sel and len(sel) > 1 else [v])

    def update_player_label(self):
        player = resolve_player(self.s.video_player)
        self.player_label.setText(f"재생: {os.path.basename(player) if player else '기본 프로그램'}")
        self.player_label.setToolTip(player or "윈도우에 연결된 기본 동영상 프로그램으로 엽니다")

    def play_items(self, items: list[dict]):
        items = [v for v in items if v]
        if not items:
            return
        missing = [v for v in items if not os.path.exists(v["path"])]
        if missing:
            self.status_message.emit(f"파일이 없습니다: {missing[0]['path']}")
            return
        try:
            how = play([v["path"] for v in items], self.s.video_player)
        except OSError as e:
            self.status_message.emit(f"플레이어를 실행하지 못했습니다: {e}")
            return
        now = time.time()
        for v in items:
            self.db.mark_video_played(v["id"])
            self.model.update(v["id"], play_count=v["play_count"] + 1, last_played=now)
        if self.model.sort_key in ("played", "views"):
            self.model.resort()
        self._sidebar_timer.start()
        title = items[0]["title"] + (f" 외 {len(items) - 1}개" if len(items) > 1 else "")
        self.status_message.emit(f"▶ {how}(으)로 재생: {title}")

    def toggle_favorite(self, v):
        if not v:
            return
        fav = not v["favorite"]
        self.db.set_video_favorite(v["id"], fav)
        self.model.update(v["id"], favorite=int(fav))
        self._sidebar_timer.start()

    def _set_watched(self, items, watched):
        for v in items:
            self.db.set_video_watched(v["id"], watched)
            fresh = {"play_count": max(1, v["play_count"]), "last_played": v["last_played"] or time.time()} \
                if watched else {"play_count": 0, "last_played": None}
            self.model.update(v["id"], **fresh)
        if self.model.sort_key in ("played", "views"):
            self.model.resort()
        self._sidebar_timer.start()

    def _next_thumb(self, items):
        for v in items:
            cur = v.get("thumb_pos") or 0
            nxt = next((p for p in THUMB_POSITIONS if p > cur + 1e-6), THUMB_POSITIONS[0])
            try:
                os.remove(video_thumb_path(v))
            except OSError:
                pass
            self.db.set_video_thumb_pos(v["id"], nxt)
            self.model.thumbs.pop(v["id"])
            self.model.loader.forget(v["id"])
            self.model.update(v["id"], thumb_pos=nxt)
        self.status_message.emit("다른 장면으로 썸네일을 다시 만듭니다")

    def _context_menu(self, pos: QPoint):
        view = self.sender()
        idx = view.indexAt(pos)
        if not idx.isValid():
            return
        sel = self._selected()
        clicked = idx.data(ROLE)
        items = sel if clicked in sel else [clicked]
        m = QMenu(self)
        if len(items) > 1:
            m.addAction(f"선택한 {len(items)}개 재생 (재생목록)", lambda: self.play_items(items))
        else:
            m.addAction("재생", lambda: self.play_items(items))
            m.addAction("다른 기본 프로그램으로 열기",
                        lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(clicked["path"])))
        m.addSeparator()
        if len(items) == 1:
            m.addAction("즐겨찾기 해제" if clicked["favorite"] else "★ 즐겨찾기 추가",
                        lambda: self.toggle_favorite(clicked))
        watched_all = all(v["play_count"] for v in items)
        m.addAction("안 본 것으로 표시" if watched_all else "본 것으로 표시",
                    lambda: self._set_watched(items, not watched_all))
        m.addAction("썸네일을 다른 장면으로", lambda: self._next_thumb(items))
        m.addSeparator()
        m.addAction("파일 위치 열기",
                    lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(clicked["path"]))))
        m.exec(view.viewport().mapToGlobal(pos))

    # ── 폴더 관리 ───────────────────────────────────
    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "영상이 들어 있는 폴더 선택")
        if path:
            self.db.add_video_root(path)
            self.rescan()

    def _fill_roots_menu(self):
        self.roots_menu.clear()
        self.roots_menu.addAction("폴더 추가…", self.add_folder)
        roots = self.db.video_roots()
        if roots:
            self.roots_menu.addSeparator()
            sub = self.roots_menu.addMenu("목록에서 폴더 빼기")
            for r in roots:
                sub.addAction(r, lambda r=r: (self.db.remove_video_root(r), self.reload()))

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        added = False
        for url in e.mimeData().urls():
            p = url.toLocalFile()
            if os.path.isdir(p):
                self.db.add_video_root(p)
                added = True
        if added:
            self.rescan()

    def set_update_available(self, tag: str):
        self.act_update.setText(f"⬆ {tag} 업데이트")
        self.act_update.setToolTip(f"새 버전 {tag} 을 사용할 수 있습니다")

    def shutdown(self):
        if self.scanner:
            self.scanner.stop()
        self._flush_meta()
        self.model.loader.shutdown()
