"""영상 탭: 16:9 썸네일 격자 / 목록, 즐겨찾기, 본 것 표시, 외부 플레이어(팟플레이어 등)로 재생."""
from __future__ import annotations

import os
import random
import time
from datetime import datetime

from PySide6.QtCore import (QAbstractTableModel, QEvent, QModelIndex, QPoint, QRect, QRectF, QSize,
                            QSortFilterProxyModel, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QColor, QDesktopServices, QFont, QFontMetrics,
                           QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QPolygon, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QFrame, QHBoxLayout,
                               QHeaderView, QInputDialog, QLabel, QLineEdit, QListView, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QPushButton, QSizePolicy,
                               QSlider, QSplitter, QStackedWidget, QStyle, QStyledItemDelegate,
                               QTableView, QToolBar, QToolButton, QVBoxLayout, QWidget)

from . import icons, theme
from .cache import ByteLRU
from .db import Database
from .library import two_line_elide
from .sources import natural_key
from .thumbs import ThumbnailLoader
from .videotools import (STRIP_COUNT, STRIP_H, STRIP_POSITIONS, STRIP_W, PreviewStripLoader,
                         VideoScanner, make_video_thumb, play, resolve_player, video_thumb_path)
from .widgets import install_column_menu

ROLE = Qt.ItemDataRole.UserRole + 1
(C_FAV, C_TITLE, C_FOLDER, C_DUR, C_RES, C_SIZE, C_VIEWS, C_PLAYED, C_MTIME, C_ADDED, C_TAGS) = range(11)
HEADERS = ["★", "제목", "폴더", "길이", "해상도", "크기", "재생", "최근 재생", "수정일", "추가한 날", "태그"]
SORTS = [("title", "제목순"), ("mtime", "날짜순"), ("added", "최근 추가순"), ("played", "최근 재생순"),
         ("views", "많이 본 순"), ("duration", "길이순"), ("size", "크기순"), ("random", "랜덤순")]
DESC_DEFAULT_SORTS = {"mtime", "added", "played", "views", "duration", "size"}
HEADER_SORT = {C_FAV: "fav", C_TITLE: "title", C_FOLDER: "title", C_DUR: "duration",
               C_RES: "res", C_SIZE: "size", C_VIEWS: "views", C_PLAYED: "played", C_MTIME: "mtime",
               C_ADDED: "added", C_TAGS: "tags"}
VIDEO_GROUPS = [("folder", "폴더별"), ("tag", "태그별")]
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
        "mtime": lambda v: (v["mtime"] or 0, v["_kt"]),
        "added": lambda v: (v["added_at"], v["_kt"]),
        "played": lambda v: (v["last_played"] or 0, v["_kt"]),
        "views": lambda v: (v["play_count"], v["last_played"] or 0, v["_kt"]),
        "duration": lambda v: (v["duration"], v["_kt"]),
        "size": lambda v: (v["size"], v["_kt"]),
        "res": lambda v: (v["height"], v["_kt"]),
        "fav": lambda v: (-v["favorite"], v["_kt"]),
        "tags": lambda v: (not v.get("_tags"), ", ".join(v.get("_tags", ())), v["_kt"]),
        "random": lambda v: v.get("_rand", 0.0),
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
        self.strips = ByteLRU(24 * 1024 * 1024)
        self.strip_loader = PreviewStripLoader(self)
        self.strip_loader.ready.connect(self._strip_ready)
        self.sort_key, self.sort_desc = "title", False
        self.playlist_order: dict[int, int] | None = None

    @staticmethod
    def _prep(v):
        tags = v.get("_tags") or []
        v["_tags"] = tags
        v.setdefault("_rand", random.random())
        v["_kt"] = (natural_key(v["folder"]), natural_key(v["title"]))
        tag_str = " ".join(tags) + " " + " ".join("#" + t for t in tags) if tags else ""
        v["_fold"] = "\n".join((v["title"], v["folder"], tag_str)).casefold()
        return v

    def shuffle(self):
        for v in self.rows:
            v["_rand"] = random.random()
        if self.sort_key == "random" and self.playlist_order is None:
            self.resort()

    def _strip_ready(self, vid: int, img):
        r = self.row_of.get(vid)
        if r is None:
            return
        self.strips.put(vid, QPixmap.fromImage(img))
        idx = self.index(r, C_TITLE)
        self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])

    def _reindex(self):
        self.row_of = {v["id"]: i for i, v in enumerate(self.rows)}

    def _sort_rows(self):
        if self.playlist_order is not None:
            order = self.playlist_order
            self.rows.sort(key=lambda v: (order.get(v["id"], 1_000_000_000), v["_kt"]))
        else:
            self.rows.sort(key=_sort_key(self.sort_key), reverse=self.sort_desc)

    def reload(self):
        self.beginResetModel()
        tmap = self.db.tags_map("video")
        self.rows = []
        for v in self.db.all_videos():
            v["_tags"] = tmap.get(v["id"], [])
            self.rows.append(self._prep(v))
        self._sort_rows()
        self._reindex()
        self.endResetModel()

    def set_sort(self, key, desc):
        self.sort_key, self.sort_desc = key, desc
        if self.playlist_order is None:
            self.resort()

    def set_playlist_order(self, item_ids: list[int] | None):
        self.playlist_order = {iid: i for i, iid in enumerate(item_ids)} if item_ids is not None else None
        self.resort()

    def resort(self):
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        ids = [(self.rows[i.row()]["id"], i.column()) for i in old]
        self._sort_rows()
        self._reindex()
        self.changePersistentIndexList(old, [self.index(self.row_of[i], c) for i, c in ids])
        self.layoutChanged.emit()

    def upsert_rows(self, rows):
        new = []
        for v in rows:
            r = self.row_of.get(v["id"])
            if r is not None:
                v["_tags"] = self.rows[r].get("_tags", [])
            else:
                v.setdefault("_tags", [])
            self._prep(v)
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
        if fields.keys() & {"title", "folder", "_tags"}:
            self._prep(self.rows[r])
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
                C_PLAYED: _fmt_time(v["last_played"]), C_MTIME: _fmt_time(v["mtime"]),
                C_ADDED: _fmt_time(v["added_at"]),
                C_TAGS: " ".join(f"#{t}" for t in (v.get("_tags") or ())) if v.get("_tags") else "",
            }[col]
        if role == Qt.ItemDataRole.ForegroundRole:
            if col == C_FAV:
                return theme.ACCENT if v["favorite"] else theme.SUBTEXT
            if col == C_TAGS:
                return QColor("#d4a459")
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
        self.category, self.folder, self.tag, self.playlist_ids, self.text = "all", None, None, None, ""

    def set_filter(self, category=None, folder=..., tag=..., playlist_ids=..., text=None):
        changed = False
        if category is not None and category != self.category:
            self.category, changed = category, True
        if folder is not ... and folder != self.folder:
            self.folder, changed = folder, True
        if tag is not ... and tag != self.tag:
            self.tag, changed = tag, True
        if playlist_ids is not ... and playlist_ids != self.playlist_ids:
            self.playlist_ids, changed = playlist_ids, True
        if text is not None and text.strip().casefold() != self.text:
            self.text, changed = text.strip().casefold(), True
        if changed:
            self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        v = self.sourceModel().rows[row]
        if self.playlist_ids is not None and v["id"] not in self.playlist_ids:
            return False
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
        if self.tag is not None:
            tags = v.get("_tags") or ()
            if (self.tag == "" and tags) or (self.tag != "" and self.tag not in tags):
                return False
        return not self.text or self.text in v["_fold"]


class VideoDelegate(QStyledItemDelegate):
    TEXT_H = 52
    PAD = 10

    def __init__(self, view, model: VideoModel, on_star):
        super().__init__(view)
        self.view, self.model, self.on_star = view, model, on_star
        self.thumb_w = 260
        self._elide = {}
        base = QFont(view.font())
        self.f_title = QFont(base); self.f_title.setPixelSize(13); self.f_title.setWeight(QFont.Weight.Medium)
        self.f_info = QFont(base); self.f_info.setPixelSize(11)
        self.f_badge = QFont(base); self.f_badge.setPixelSize(10.5); self.f_badge.setWeight(QFont.Weight.DemiBold)
        self.f_star = QFont(base); self.f_star.setPixelSize(15)
        self.fm_title, self.fm_info = QFontMetrics(self.f_title), QFontMetrics(self.f_info)
        self.fm_badge = QFontMetrics(self.f_badge)
        self.c_border = QColor(255, 255, 255, 18)
        self.c_border_hover = QColor(255, 255, 255, 72)
        self.hover_vid: int | None = None
        self.hover_frac: float = 0.0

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
        clip.addRoundedRect(t, 8, 8)
        p.fillPath(clip, theme.CARD)
        p.setClipPath(clip)
        pm = self.model.thumb(v, tw, th)
        strip = self.model.strips.get(v["id"]) if (hover and self.hover_vid == v["id"]) else None
        scrubbing = strip is not None and strip.width() >= STRIP_W * STRIP_COUNT
        if scrubbing:
            frame_i = min(STRIP_COUNT - 1, max(0, int(self.hover_frac * STRIP_COUNT)))
            src_r = QRect(frame_i * STRIP_W, 0, STRIP_W, STRIP_H)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(t, strip, src_r)
        elif pm is not None:
            if pm.width() != tw:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(t, pm)
        else:
            p.setPen(theme.SUBTEXT)
            p.setFont(self.f_info)
            p.drawText(t, Qt.AlignmentFlag.AlignCenter,
                       "미리보기 없음" if self.model.loader.has_failed(v["id"]) else "썸네일 만드는 중")
        if v["play_count"] and not hover:
            p.fillRect(t, QColor(0, 0, 0, 65))   # 본 영상은 살짝 어둡게
        if hover and not scrubbing:
            p.fillRect(t, QColor(0, 0, 0, 52))
            r = max(16, min(t.width(), t.height()) // 6)
            c = t.center()
            p.setPen(QPen(QColor(255, 255, 255, 75), 1.5))
            p.setBrush(QColor(14, 16, 20, 175))
            p.drawEllipse(c, r, r)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 238))
            p.drawPolygon(QPolygon([QPoint(c.x() - r // 4, c.y() - r * 4 // 9),
                                    QPoint(c.x() - r // 4, c.y() + r * 4 // 9),
                                    QPoint(c.x() + r // 2, c.y())]))
        if scrubbing:
            # 유튜브식 하단 스크럽 바 (6구간 눈금 + 앰버 진행선)
            bar = QRect(t.left(), t.bottom() - 3, t.width(), 4)
            p.fillRect(bar, QColor(0, 0, 0, 185))
            p.fillRect(QRect(bar.left(), bar.top(), max(2, int(bar.width() * self.hover_frac)), bar.height()),
                       theme.ACCENT)
            p.setPen(QColor(0, 0, 0, 150))
            for seg in range(1, STRIP_COUNT):
                sx = bar.left() + int(bar.width() * seg / STRIP_COUNT)
                p.drawLine(sx, bar.top(), sx, bar.bottom())
        # 길이 배지 (스크러빙 중에는 현재 구간 시각 표시)
        dur = fmt_duration(v["duration"])
        if dur:
            if scrubbing:
                frame_i = min(STRIP_COUNT - 1, max(0, int(self.hover_frac * STRIP_COUNT)))
                cur_t = fmt_duration(v["duration"] * STRIP_POSITIONS[frame_i])
                badge_txt = f"{cur_t} / {dur}"
            else:
                badge_txt = dur
            p.setFont(self.f_badge)
            bw = self.fm_badge.horizontalAdvance(badge_txt) + 12
            br = QRect(t.right() - bw - 6, t.bottom() - (26 if scrubbing else 23), bw, 18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(12, 14, 18, 215))
            p.drawRoundedRect(br, 5, 5)
            p.setPen(theme.ACCENT if scrubbing else QColor("#f2f4f8"))
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, badge_txt)
        if v["play_count"]:
            er = QRectF(t.left() + 6, t.top() + 6, 26, 26)
            p.setPen(QPen(QColor(255, 255, 255, 26), 1))
            p.setBrush(QColor(12, 14, 18, 175))
            p.drawEllipse(er)
            icons.draw_eye(p, er, QColor(232, 237, 245, 215))
        p.setClipping(False)

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self.c_border_hover if hover else self.c_border, 1))
        p.drawRoundedRect(t, 8, 8)

        if v["favorite"] or hover:
            st = self._star_rect(t)
            p.setPen(QPen(QColor(255, 255, 255, 28), 1))
            p.setBrush(QColor(12, 14, 18, 175))
            p.drawEllipse(QRectF(st))
            icons.draw_star(p, QRectF(st), bool(v["favorite"]),
                            theme.ACCENT if v["favorite"] else QColor(255, 255, 255, 185), radius=7.4)
        if selected:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(theme.ACCENT, 2))
            p.drawRoundedRect(t.adjusted(-2, -2, 2, 2), 10, 10)

        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        x, y, w = t.left(), t.bottom() + 7, t.width()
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
    mpv_install_requested = Signal()
    update_requested = Signal()
    open_video_requested = Signal(dict, object)            # video, playlist
    open_video_background_requested = Signal(dict, object) # video, playlist
    videos_deleted = Signal(list)                          # video_ids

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
        tb.setIconSize(QSize(15, 15))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.act_sidebar = tb.addAction(icons.icon("panel_left"), "사이드바")
        self.act_sidebar.setCheckable(True)
        self.act_sidebar.setChecked(not settings.extra.get("video_sidebar_hidden", False))
        self.act_sidebar.setToolTip("사이드바 보이기/숨기기 (Ctrl+B)")
        self.act_sidebar.toggled.connect(self._set_sidebar_visible)
        sb_btn = tb.widgetForAction(self.act_sidebar)
        if sb_btn:
            sb_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        tb.addSeparator()
        add = QToolButton(text="영상 폴더 추가")
        add.setIcon(icons.icon("folder_plus"))
        add.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        add.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        add.clicked.connect(self.add_folder)
        self.roots_menu = QMenu(self)
        self.roots_menu.aboutToShow.connect(self._fill_roots_menu)
        add.setMenu(self.roots_menu)
        tb.addWidget(add)
        act_ref = tb.addAction(icons.icon("refresh"), "새로고침", self.rescan)
        act_ref.setToolTip("영상 폴더 새로고침")
        ref_btn = tb.widgetForAction(act_ref)
        if ref_btn:
            ref_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        tb.addSeparator()
        self.search = QLineEdit(placeholderText="제목·폴더 검색  (Ctrl+F)")
        self.search.addAction(icons.icon("search", "#7a8290", None, 14), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(180)
        self.search.setMaximumWidth(280)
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
        self.order_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.order_btn.setChecked(settings.video_sort_desc)
        self.order_btn.toggled.connect(self._apply_sort)
        tb.addWidget(self.order_btn)
        act_rand = tb.addAction(icons.icon("shuffle"), "랜덤", self.play_random)
        act_rand.setToolTip("현재 목록에서 랜덤 영상 재생 (Ctrl+R)")
        r_btn = tb.widgetForAction(act_rand)
        if r_btn:
            r_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        sp = QWidget()
        sp.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(sp)
        self.player_label = QLabel()
        self.player_label.setStyleSheet("color: #8c94a3; font-size: 12px; padding-right: 8px;")
        tb.addWidget(self.player_label)
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(160, 420)
        self.size_slider.setValue(settings.video_thumb_size)
        self.size_slider.setFixedWidth(96)
        self.size_slider.setToolTip("썸네일 크기 (Ctrl+휠)")
        self.size_slider.valueChanged.connect(self._set_thumb_size)
        tb.addWidget(self.size_slider)
        g = QActionGroup(self)
        self.act_grid = QAction(icons.icon("grid"), "썸네일", self, checkable=True)
        self.act_list = QAction(icons.icon("list"), "목록", self, checkable=True)
        for a in (self.act_grid, self.act_list):
            g.addAction(a)
            tb.addAction(a)
        self.act_grid.triggered.connect(lambda: self.set_view("grid"))
        self.act_list.triggered.connect(lambda: self.set_view("list"))
        tb.addSeparator()
        self.act_update = tb.addAction(icons.icon("update"), "업데이트", self.update_requested.emit)
        self.act_update.setToolTip("GitHub에서 새 버전 확인 및 업데이트")
        self._tb = tb
        tb.addAction(icons.icon("settings"), "설정", self.settings_requested.emit)

        self._playlists: dict[int, dict] = {}
        self._active_playlist_id: int | None = None
        self._cur_side_key: tuple = ("cat", "all")
        self._cached_folders: dict[str, int] = {}
        self._cached_tags: dict[str, int] = {}

        def _make_list():
            lw = QListWidget(objectName="sidebar")
            lw.setMouseTracking(True)
            lw.setItemDelegate(icons.SidebarDelegate(lw))
            lw.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            lw.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            return lw

        self.nav_list = _make_list()
        self.nav_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav_list.setFixedHeight(len(CATEGORIES) * 28 + 6)
        self.nav_list.itemClicked.connect(lambda it: self._select_side_item(self.nav_list, it))

        pl_head = QHBoxLayout()
        pl_head.setContentsMargins(6, 4, 4, 0)
        pl_head.setSpacing(4)
        pl_head.addWidget(QLabel("플레이리스트", objectName="sideSection"))
        pl_head.addStretch()
        add_pl_btn = QToolButton(objectName="sideIconBtn")
        add_pl_btn.setIcon(icons.icon("plus", "#8c94a3", "#e8a33d", 14))
        add_pl_btn.setIconSize(QSize(14, 14))
        add_pl_btn.setToolTip("새 플레이리스트 만들기")
        add_pl_btn.setFixedSize(24, 24)
        add_pl_btn.clicked.connect(lambda: self.create_playlist())
        pl_head.addWidget(add_pl_btn)

        self.pl_list = _make_list()
        self.pl_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.pl_list.customContextMenuRequested.connect(self._sidebar_context_menu)
        self.pl_list.itemClicked.connect(lambda it: self._select_side_item(self.pl_list, it))
        self.pl_list.hide()

        self.group_combo = QComboBox()
        for k, label in VIDEO_GROUPS:
            self.group_combo.addItem(label, k)
        self.group_combo.setCurrentIndex(
            max(0, self.group_combo.findData(settings.extra.get("video_group_mode", "folder")))
        )
        self.group_combo.setToolTip("분류 기준")
        self.group_combo.currentIndexChanged.connect(self._group_mode_changed)

        self.group_sort_btn = QToolButton(objectName="sideChip")
        self.group_sort_btn.setCheckable(True)
        self.group_sort_btn.setChecked(settings.extra.get("video_sidebar_sort_count", True))
        self.group_sort_btn.setToolTip("항목 수 많은 순 / 이름순 전환")
        self.group_sort_btn.toggled.connect(self._group_opts_changed)

        grp_ctrl = QHBoxLayout()
        grp_ctrl.setContentsMargins(6, 2, 6, 0)
        grp_ctrl.setSpacing(4)
        grp_ctrl.addWidget(self.group_combo, 1)
        grp_ctrl.addWidget(self.group_sort_btn)

        self.side_filter = QLineEdit(objectName="sideFilter", placeholderText="분류 필터…")
        self.side_filter.setClearButtonEnabled(True)
        self._side_filter_timer = QTimer(self, singleShot=True, interval=120)
        self._side_filter_timer.timeout.connect(self._populate_group_list)
        self.side_filter.textChanged.connect(lambda _: self._side_filter_timer.start())
        sf_wrap = QHBoxLayout()
        sf_wrap.setContentsMargins(6, 0, 6, 0)
        sf_wrap.addWidget(self.side_filter)

        self.group_list = _make_list()
        self.group_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.group_list.customContextMenuRequested.connect(self._group_context_menu)
        self.group_list.itemClicked.connect(lambda it: self._select_side_item(self.group_list, it))

        self.side_panel = QWidget(objectName="sidebarContainer")
        self.side_panel.setMinimumWidth(185)
        self.side_panel.setMaximumWidth(440)
        sl = QVBoxLayout(self.side_panel)
        sl.setContentsMargins(4, 8, 4, 4)
        sl.setSpacing(6)
        sl.addWidget(self.nav_list)
        sl.addLayout(pl_head)
        sl.addWidget(self.pl_list)
        sl.addWidget(QFrame(objectName="sideDivider"))
        sl.addLayout(grp_ctrl)
        sl.addLayout(sf_wrap)
        sl.addWidget(self.group_list, 1)
        self._sidebar_timer = QTimer(self, singleShot=True, interval=300)
        self._sidebar_timer.timeout.connect(self._rebuild_sidebar)
        self.group_sort_btn.setText("많은순" if self.group_sort_btn.isChecked() else "이름순")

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
        self.apply_scroll_speed()
        self.grid.setModel(self.proxy)
        self.grid.setModelColumn(C_TITLE)
        self.delegate = VideoDelegate(self.grid, self.model, self.toggle_favorite)
        self.delegate.thumb_w = settings.video_thumb_size
        self.grid.setItemDelegate(self.delegate)
        self.grid.viewport().installEventFilter(self)
        self._hover_target: dict | None = None
        self._hover_timer = QTimer(self, singleShot=True, interval=260)
        self._hover_timer.timeout.connect(self._request_hover_strip)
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
                       (C_VIEWS, 60), (C_PLAYED, 100), (C_MTIME, 100), (C_ADDED, 100), (C_TAGS, 140)):
            self.table.setColumnWidth(col, w)
        hh.sectionClicked.connect(self._header_clicked)
        install_column_menu(self.table, settings, "video_list_hidden_cols",
                            default_hidden={C_VIEWS, C_MTIME, C_TAGS}, locked={C_TITLE})
        self.table.clicked.connect(lambda i: i.column() == C_FAV and self.toggle_favorite(i.data(ROLE)))

        for view in (self.grid, self.table):
            # activated = 더블클릭 또는 Enter (doubleClicked 와 함께 연결하면 두 번 실행됨)
            view.activated.connect(self._activated)
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(self._context_menu)

        empty = QWidget()
        el = QVBoxLayout(empty)
        el.setSpacing(10)
        el.addStretch()
        emblem = QLabel()
        emblem.setPixmap(icons.app_pixmap(64))
        emblem.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_empty = QLabel("등록된 영상이 없습니다", objectName="emptyTitle")
        title_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # 두 번째 줄(재생 방식 안내)은 실제 설정에 맞춰 update_player_label() 이 채운다
        self.empty_msg = QLabel(objectName="empty")
        self.empty_msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btn = QPushButton("영상 폴더 추가")
        btn.setProperty("primary", True)
        btn.setFixedWidth(180)
        btn.clicked.connect(self.add_folder)
        self.empty_setup_btn = QPushButton("내장 플레이어 설치 (약 35MB)")
        self.empty_setup_btn.setFixedWidth(220)
        self.empty_setup_btn.clicked.connect(self.mpv_install_requested.emit)
        self.empty_setup_btn.hide()
        el.addWidget(emblem)
        el.addSpacing(4)
        el.addWidget(title_empty)
        el.addWidget(self.empty_msg)
        el.addSpacing(8)
        el.addWidget(btn, alignment=Qt.AlignmentFlag.AlignCenter)
        el.addWidget(self.empty_setup_btn, alignment=Qt.AlignmentFlag.AlignCenter)
        el.addStretch()

        self.stack = QStackedWidget()
        for wdg in (self.grid, self.table, empty):
            self.stack.addWidget(wdg)

        # 플레이리스트 선택 시에만 표시되는 컨텍스트 바
        self.pl_bar = QFrame(objectName="playlistBar")
        pbl = QHBoxLayout(self.pl_bar)
        pbl.setContentsMargins(14, 7, 14, 7)
        pbl.setSpacing(6)
        pl_ico = QLabel()
        pl_ico.setPixmap(icons.icon("playlist", "#e8a33d", None, 16).pixmap(16, 16))
        self.pl_title = QLabel()
        pf = self.pl_title.font(); pf.setWeight(QFont.Weight.DemiBold); self.pl_title.setFont(pf)
        self.pl_play_btn = QPushButton("전체 재생")
        self.pl_play_btn.setProperty("primary", True)
        self.pl_play_btn.clicked.connect(self._play_active_playlist)
        btn_up = QToolButton(text="위로")
        btn_up.setIcon(icons.icon("arrow_up"))
        btn_up.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        btn_up.clicked.connect(lambda: self._move_in_playlist(-1))
        btn_dn = QToolButton(text="아래로")
        btn_dn.setIcon(icons.icon("arrow_down"))
        btn_dn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        btn_dn.clicked.connect(lambda: self._move_in_playlist(+1))
        btn_rm = QToolButton(text="목록에서 제거")
        btn_rm.setIcon(icons.icon("trash"))
        btn_rm.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        btn_rm.clicked.connect(self._remove_selected_from_playlist)
        btn_ren = QToolButton(text="이름 변경")
        btn_ren.clicked.connect(lambda: self._active_playlist_id and self.rename_playlist(self._active_playlist_id))
        btn_del = QToolButton(text="삭제")
        btn_del.clicked.connect(lambda: self._active_playlist_id and self.delete_playlist(self._active_playlist_id))
        pbl.addWidget(pl_ico)
        pbl.addWidget(self.pl_title)
        pbl.addStretch()
        pbl.addWidget(self.pl_play_btn)
        pbl.addWidget(btn_up)
        pbl.addWidget(btn_dn)
        pbl.addWidget(btn_rm)
        pbl.addWidget(btn_ren)
        pbl.addWidget(btn_del)
        self.pl_bar.hide()

        right_wrap = QWidget()
        right_col = QVBoxLayout(right_wrap)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)
        right_col.addWidget(self.pl_bar)
        right_col.addWidget(self.stack, 1)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(3)
        self.splitter.addWidget(self.side_panel)
        self.splitter.addWidget(right_wrap)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        sw = int(settings.extra.get("video_sidebar_width", 240))
        self.splitter.setSizes([max(185, min(420, sw)), 1000])
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        self.side_panel.setVisible(self.act_sidebar.isChecked())

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addWidget(self.splitter, 1)

        QShortcut(QKeySequence.StandardKey.Find, self, self.search.setFocus)
        QShortcut(QKeySequence("Ctrl+B"), self, self.act_sidebar.toggle)
        QShortcut(QKeySequence("Ctrl+R"), self, self.play_random)
        QShortcut(QKeySequence("Ctrl+D"), self, lambda: self.toggle_favorite(self._current()))
        QShortcut(QKeySequence("Ctrl+T"), self, self.edit_tags)
        QShortcut(QKeySequence("Ctrl+Shift+D"), self, self.find_duplicates)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self, self.trash_selected)
        QShortcut(QKeySequence("Ctrl+A"), self, lambda: self._view_widget().selectAll())

        self._view = settings.video_view_mode
        self._apply_sort()
        self.set_view(self._view)
        self.update_player_label()

    def apply_scroll_speed(self):
        speed = max(0.5, min(5.0, float(getattr(self.s, "wheel_scroll_speed", 2.0))))
        self.grid.verticalScrollBar().setSingleStep(max(20, round(38 * speed)))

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

    def _set_sidebar_visible(self, vis: bool):
        self.side_panel.setVisible(vis)
        self.s.extra["video_sidebar_hidden"] = not vis

    def _on_splitter_moved(self, *_):
        w = self.splitter.sizes()[0]
        if w > 0:
            self.s.extra["video_sidebar_width"] = w

    def _group_mode(self) -> str:
        return self.group_combo.currentData()

    def _group_mode_changed(self, _i):
        self.s.extra["video_group_mode"] = self._group_mode()
        self.side_filter.clear()
        if self._cur_side_key[0] in ("folder", "tag"):
            self._cur_side_key = ("cat", "all")
        self._rebuild_sidebar()

    def _group_opts_changed(self, *_):
        self.s.extra["video_sidebar_sort_count"] = self.group_sort_btn.isChecked()
        self.group_sort_btn.setText("많은순" if self.group_sort_btn.isChecked() else "이름순")
        self._populate_group_list()

    def _rebuild_sidebar(self):
        self._sidebar_timer.stop()
        counts = {"all": 0, "fav": 0, "unwatched": 0, "watched": 0}
        folders: dict[str, int] = {}
        tags_cnt: dict[str, int] = {}
        valid_ids = set()
        for v in self.model.rows:
            valid_ids.add(v["id"])
            counts["all"] += 1
            counts["fav"] += bool(v["favorite"])
            counts["watched" if v["play_count"] else "unwatched"] += 1
            if v["folder"]:
                top = v["folder"].split("/")[0]
                folders[top] = folders.get(top, 0) + 1
            vtags = v.get("_tags") or ()
            if not vtags:
                tags_cnt[""] = tags_cnt.get("", 0) + 1
            else:
                for t in vtags:
                    tags_cnt[t] = tags_cnt.get(t, 0) + 1
        self._cached_folders = folders
        self._cached_tags = tags_cnt
        pls = self.db.playlists("video")
        self._playlists = {p["id"]: p for p in pls}

        self.nav_list.setUpdatesEnabled(False)
        self.nav_list.clear()
        for k, label in CATEGORIES:
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, ("cat", k))
            it.setData(icons.COUNT_ROLE, counts[k])
            self.nav_list.addItem(it)
        self.nav_list.setUpdatesEnabled(True)

        self.pl_list.setUpdatesEnabled(False)
        self.pl_list.clear()
        for p in pls:
            cnt = sum(1 for iid in p["item_ids"] if iid in valid_ids)
            it = QListWidgetItem(p["name"])
            it.setData(Qt.ItemDataRole.UserRole, ("playlist", p["id"]))
            it.setData(icons.COUNT_ROLE, cnt)
            self.pl_list.addItem(it)
        self.pl_list.setUpdatesEnabled(True)
        if pls:
            self.pl_list.setMaximumHeight(min(150, len(pls) * 28 + 6))
            self.pl_list.setMinimumHeight(min(150, len(pls) * 28 + 6))
            self.pl_list.show()
        else:
            self.pl_list.hide()

        self._populate_group_list()
        self._restore_side_selection()

    def _populate_group_list(self):
        mode = self._group_mode()
        data_map = self._cached_tags if mode == "tag" else self._cached_folders
        flt = self.side_filter.text().strip().casefold()
        by_count = self.group_sort_btn.isChecked()

        names = [g for g in data_map if g and (not flt or flt in g.casefold())]
        if by_count:
            names.sort(key=lambda g: (-data_map[g], natural_key(g)))
        else:
            names.sort(key=natural_key)
        if mode == "tag" and "" in data_map and (not flt or flt in "태그 없음"):
            names.insert(0, "")

        self.group_list.setUpdatesEnabled(False)
        self.group_list.clear()
        for name in names:
            it = QListWidgetItem(name or "태그 없음")
            it.setData(Qt.ItemDataRole.UserRole, (mode, name))
            it.setData(icons.COUNT_ROLE, data_map[name])
            if not name:
                it.setForeground(theme.SUBTEXT)
            self.group_list.addItem(it)
            if self._cur_side_key == (mode, name):
                self.group_list.setCurrentItem(it)
        self.group_list.setUpdatesEnabled(True)

    def _restore_side_selection(self):
        target = self._cur_side_key
        found = False
        for lw in (self.nav_list, self.pl_list, self.group_list):
            lw.blockSignals(True)
            lw.clearSelection()
            lw.setCurrentRow(-1)
            for i in range(lw.count()):
                it = lw.item(i)
                if it.data(Qt.ItemDataRole.UserRole) == target:
                    lw.setCurrentItem(it)
                    found = True
                    break
            lw.blockSignals(False)
        if not found:
            self._cur_side_key = ("cat", "all")
            if self.nav_list.count():
                self.nav_list.setCurrentRow(0)
        self._apply_sidebar_key(*self._cur_side_key)

    def _select_side_item(self, src_list: QListWidget, item: QListWidgetItem):
        if not item:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        for lw in (self.nav_list, self.pl_list, self.group_list):
            if lw is not src_list:
                lw.clearSelection()
                lw.setCurrentRow(-1)
        self._cur_side_key = data
        self._apply_sidebar_key(*data)

    def _apply_sidebar_key(self, kind: str, key):
        if kind == "playlist":
            p = self._playlists.get(key)
            if not p:
                return
            self._active_playlist_id = key
            self.model.set_playlist_order(p["item_ids"])
            self.proxy.set_filter(category="all", folder=None, tag=None, playlist_ids=set(p["item_ids"]))
            self._update_playlist_bar()
            return
        self._active_playlist_id = None
        self.pl_bar.hide()
        if self.model.playlist_order is not None:
            self.model.set_playlist_order(None)
        if kind == "cat":
            self.proxy.set_filter(category=key, folder=None, tag=None, playlist_ids=None)
        elif kind == "tag":
            self.proxy.set_filter(category="all", folder=None, tag=key, playlist_ids=None)
        else:
            self.proxy.set_filter(category="all", folder=key, tag=None, playlist_ids=None)

    def _update_playlist_bar(self):
        p = self._playlists.get(self._active_playlist_id) if self._active_playlist_id else None
        if not p:
            self.pl_bar.hide()
            return
        vids = self._active_playlist_videos()
        total_dur = sum(v.get("duration") or 0 for v in vids)
        dur_txt = f" · {fmt_duration(total_dur)}" if total_dur else ""
        self.pl_title.setText(f"{p['name']}   ·   {len(vids)}개{dur_txt}")
        self.pl_play_btn.setEnabled(bool(vids))
        self.pl_bar.show()

    def _active_playlist_videos(self) -> list[dict]:
        p = self._playlists.get(self._active_playlist_id) if self._active_playlist_id else None
        if not p:
            return []
        return [v for iid in p["item_ids"] if (v := self.model.get(iid))]

    def _sort_combo_changed(self, _idx):
        key = self.sort_combo.currentData()
        if key == "random":
            self.model.shuffle()
        want_desc = key in DESC_DEFAULT_SORTS
        if self.order_btn.isChecked() != want_desc:
            self.order_btn.blockSignals(True)
            self.order_btn.setChecked(want_desc)
            self.order_btn.blockSignals(False)
        self._apply_sort()

    def _apply_sort(self, *_):
        key, desc = self.sort_combo.currentData(), self.order_btn.isChecked()
        self.order_btn.setText("내림차순" if desc else "오름차순")
        self.order_btn.setIcon(icons.icon("sort_desc" if desc else "sort_asc"))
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

    def _request_hover_strip(self):
        if self._hover_target is not None:
            self.model.strip_loader.request(self._hover_target)

    def eventFilter(self, obj, ev):
        if obj is self.grid.viewport():
            et = ev.type()
            if et == QEvent.Type.MouseButtonRelease and ev.button() == Qt.MouseButton.MiddleButton:
                idx = self.grid.indexAt(ev.position().toPoint())
                if idx.isValid():
                    v = idx.data(ROLE)
                    if v and self.s.video_use_builtin:
                        self.open_video_background_requested.emit(v, self.visible_videos())
                        return True
            if et == QEvent.Type.Wheel and ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.size_slider.setValue(self.size_slider.value() + (16 if ev.angleDelta().y() > 0 else -16))
                return True
            if et == QEvent.Type.MouseMove:
                pt = ev.position().toPoint()
                idx = self.grid.indexAt(pt)
                v = idx.data(ROLE) if idx.isValid() else None
                if v is not None:
                    vrect = self.grid.visualRect(idx)
                    trect = self.delegate._thumb_rect(vrect)
                    if trect.contains(pt):
                        frac = max(0.0, min(0.999, (pt.x() - trect.left()) / max(1, trect.width())))
                        changed = (self.delegate.hover_vid != v["id"] or abs(self.delegate.hover_frac - frac) > 0.015)
                        if self.delegate.hover_vid != v["id"]:
                            self.delegate.hover_vid = v["id"]
                            self._hover_target = v
                            if v["id"] not in self.model.strips:
                                self._hover_timer.start()
                            else:
                                self._hover_timer.stop()
                        self.delegate.hover_frac = frac
                        if changed:
                            self.grid.viewport().update(vrect)
                        return super().eventFilter(obj, ev)
                if self.delegate.hover_vid is not None:
                    self.delegate.hover_vid = None
                    self._hover_target = None
                    self._hover_timer.stop()
                    self.model.strip_loader.cancel()
                    self.grid.viewport().update()
            elif et == QEvent.Type.Leave:
                if self.delegate.hover_vid is not None:
                    self.delegate.hover_vid = None
                    self._hover_target = None
                    self._hover_timer.stop()
                    self.model.strip_loader.cancel()
                    self.grid.viewport().update()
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

    def play_random(self):
        n = self.proxy.rowCount()
        if n <= 0:
            self.status_message.emit("재생할 영상이 없습니다")
            return
        r = random.randrange(n)
        idx = self.proxy.index(r, C_TITLE)
        v = idx.data(ROLE)
        if v:
            view = self._view_widget()
            view.setCurrentIndex(idx)
            view.scrollTo(idx)
            self.play_items([v])

    def visible_videos(self) -> list[dict]:
        """현재 필터·정렬된 화면 표시 순서 그대로 영상 목록을 반환."""
        out = []
        for r in range(self.proxy.rowCount()):
            v = self.proxy.index(r, C_TITLE).data(ROLE)
            if v:
                out.append(v)
        return out

    def on_video_played(self, vid: int, play_count: int, last_played: float):
        self.model.update(vid, play_count=play_count, last_played=last_played)
        if self.model.sort_key in ("played", "views"):
            self.model.resort()
        self._sidebar_timer.start()

    def on_video_position(self, vid: int, pos: float):
        self.model.update(vid, last_position=pos)

    def on_video_favorite(self, vid: int, fav: bool):
        self.model.update(vid, favorite=int(fav))
        self._sidebar_timer.start()

    def _on_trashed_paths(self, paths: list[str]):
        if not paths:
            return
        pset = set(paths)
        gone_ids = [v["id"] for v in self.model.rows if v["path"] in pset]
        self.db.delete_video_paths(paths)
        self.db.commit()
        self.model.remove_paths(paths)
        self._rebuild_sidebar()
        self._update_stack()
        if gone_ids:
            self.videos_deleted.emit(gone_ids)

    def trash_selected(self, items: list[dict] | None = None):
        from .fileops import move_to_trash
        if items is None:
            if not self._view_widget().hasFocus():
                return
            items = self._selected()
        if not items:
            return
        label = f"'{items[0]['title']}'" if len(items) == 1 else f"선택한 {len(items)}개 영상"
        ans = QMessageBox.question(
            self, "휴지통으로 삭제", f"{label}을(를) 휴지통으로 보낼까요?\n(휴지통에서 복원할 수 있습니다)"
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        # 재생 중인 탭을 먼저 닫아야 Windows 에서 파일 삭제가 막히지 않는다
        self.videos_deleted.emit([v["id"] for v in items])
        ok_paths, failed = [], []
        for v in items:
            try:
                move_to_trash(v["path"])
                ok_paths.append(v["path"])
            except OSError as e:
                failed.append(f"{v['title']}: {e}")
        if ok_paths:
            self._on_trashed_paths(ok_paths)
            self.status_message.emit(f"{len(ok_paths)}개를 휴지통으로 보냈습니다")
        if failed:
            QMessageBox.warning(self, "일부 삭제 실패", "\n".join(failed[:5]))

    def find_duplicates(self):
        from .fileops import DuplicatesDialog
        dlg = DuplicatesDialog(
            "video",
            self.model.rows,
            self._on_trashed_paths,
            self,
            on_before_trash=lambda items: self.videos_deleted.emit([v["id"] for v in items]),
        )
        dlg.exec()

    def _activated(self, idx):
        v = idx.data(ROLE)
        sel = self._selected()
        self.play_items(sel if v in sel and len(sel) > 1 else [v])

    def update_player_label(self):
        """툴바의 '재생: …' 표시와 빈 화면 안내 문구를 실제 재생 방식에 맞춘다."""
        first = "영상 폴더를 추가하거나 창에 끌어다 놓으세요."
        need_install = False
        if self.s.video_use_builtin:
            from .mpv_runtime import is_mpv_installed
            if is_mpv_installed():
                tag = f"내장 · RTX VSR ×{self.s.video_vsr_scale:g}" if self.s.video_vsr_enabled else "내장 (libmpv)"
                self.player_label.setText(f"재생: {tag}")
                self.player_label.setToolTip("앱 내장 libmpv 플레이어로 탭에서 바로 재생합니다 (설정에서 변경 가능)")
                how = "영상은 앱 안의 탭에서 내장 플레이어로 재생됩니다."
            else:
                need_install = True
                self.player_label.setText("재생: 내장 (설치 필요)")
                self.player_label.setToolTip("영상을 열거나 설정 → 영상에서 libmpv 를 1회 설치하세요")
                how = ("내장 플레이어(libmpv · RTX VSR 지원)를 한 번 설치하면 앱 안에서 바로 재생됩니다.\n"
                       "설치하지 않으면 영상을 열 때 외부 플레이어로 열지 고를 수 있습니다.")
        else:
            player = resolve_player(self.s.video_player)
            name = os.path.basename(player) if player else "기본 프로그램"
            self.player_label.setText(f"재생: {name}")
            self.player_label.setToolTip(player or "윈도우에 연결된 기본 동영상 프로그램으로 엽니다")
            how = (f"영상은 {name}(으)로 열립니다. 설정 → 영상에서 바꿀 수 있습니다." if player
                   else "영상은 윈도우 기본 동영상 프로그램으로 열립니다. 설정 → 영상에서 바꿀 수 있습니다.")
        self.empty_msg.setText(f"{first}\n{how}")
        self.empty_setup_btn.setVisible(need_install)

    def play_items(self, items: list[dict], force_external: bool = False):
        items = [v for v in items if v]
        if not items:
            return
        missing = [v for v in items if not os.path.exists(v["path"])]
        if missing:
            self.status_message.emit(f"파일이 없습니다: {missing[0]['path']}")
            return
        if not force_external and self.s.video_use_builtin:
            pl = items if len(items) > 1 else self.visible_videos()
            self.open_video_requested.emit(items[0], pl)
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

    # ── 태그 & 플레이리스트 ──────────────────────────
    def _sync_all_tags_from_db(self):
        tmap = self.db.tags_map("video")
        for v in self.model.rows:
            fresh = tmap.get(v["id"], [])
            if v.get("_tags") != fresh:
                self.model.update(v["id"], _tags=fresh)
        self._rebuild_sidebar()

    def edit_tags(self, items: list[dict] | None = None):
        from .tag_dialog import TagEditDialog
        items = items or self._selected()
        if not items:
            return
        header = items[0]["title"] if len(items) == 1 else f"선택한 {len(items)}개 영상"
        dlg = TagEditDialog(
            header,
            [v.get("_tags") or [] for v in items],
            self.db.all_tags(),
            self,
            on_delete_tag=lambda name: self.db.delete_tag(name, None),
        )
        accepted = bool(dlg.exec())
        if dlg.deleted_tags:
            self._sync_all_tags_from_db()
        if not accepted:
            return
        to_add, to_rem = dlg.result_diff()
        if not to_add and not to_rem:
            return
        ids = [v["id"] for v in items]
        self.db.set_item_tags("video", ids, to_add, to_rem)
        tmap = self.db.tags_map("video")
        for vid in ids:
            self.model.update(vid, _tags=tmap.get(vid, []))
        self._rebuild_sidebar()
        self.status_message.emit(f"{len(ids)}개 영상의 태그를 업데이트했습니다")

    def _group_context_menu(self, pos: QPoint):
        if self._group_mode() != "tag":
            return
        item = self.group_list.itemAt(pos)
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not data or data[0] != "tag" or not data[1]:
            return
        tag = data[1]
        m = QMenu(self)
        m.addAction("태그 이름 바꾸기…", lambda: self._rename_tag(tag))
        m.addAction("태그 삭제", lambda: self._delete_tag(tag))
        m.exec(self.group_list.viewport().mapToGlobal(pos))

    def _rename_tag(self, old_name: str):
        new_name, ok = QInputDialog.getText(self, "태그 이름 변경", "새 태그 이름:", text=old_name)
        new_name = new_name.strip().lstrip("#").strip()
        if not ok or not new_name or new_name == old_name:
            return
        self.db.rename_tag(old_name, new_name)
        if self._cur_side_key == ("tag", old_name):
            self._cur_side_key = ("tag", new_name)
        self._sync_all_tags_from_db()
        self.status_message.emit(f"태그 '{old_name}' → '{new_name}'")

    def _delete_tag(self, name: str):
        ans = QMessageBox.question(self, "태그 삭제", f"'{name}' 태그를 모든 영상에서 삭제할까요?")
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.db.delete_tag(name, "video")
        self._sync_all_tags_from_db()
        self.status_message.emit(f"'{name}' 태그를 삭제했습니다")

    def create_playlist(self, initial_items: list[dict] | None = None) -> int | None:
        name, ok = QInputDialog.getText(self, "새 플레이리스트", "플레이리스트 이름:")
        name = name.strip()
        if not ok or not name:
            return None
        pid = self.db.create_playlist("video", name)
        if initial_items:
            added = self.db.add_to_playlist(pid, [v["id"] for v in initial_items])
            self.status_message.emit(f"'{name}' 플레이리스트에 {added}개를 추가했습니다")
        else:
            self.status_message.emit(f"'{name}' 플레이리스트를 만들었습니다")
        self._rebuild_sidebar()
        self._select_playlist(pid)
        return pid

    def _select_playlist(self, pid: int):
        self._cur_side_key = ("playlist", pid)
        self._restore_side_selection()

    def _add_items_to_playlist(self, pid: int, items: list[dict]):
        p = self._playlists.get(pid)
        added = self.db.add_to_playlist(pid, [v["id"] for v in items])
        self._rebuild_sidebar()
        pname = p["name"] if p else "플레이리스트"
        if added:
            self.status_message.emit(f"'{pname}'에 {added}개 추가")
        else:
            self.status_message.emit(f"선택한 영상이 이미 '{pname}'에 있습니다")

    def _play_active_playlist(self):
        vids = self._active_playlist_videos()
        if vids:
            self.play_items(vids)

    def _move_in_playlist(self, delta: int):
        if not self._active_playlist_id:
            return
        sel = self._selected()
        if not sel:
            return
        new_ids = self.db.move_playlist_items(self._active_playlist_id, [v["id"] for v in sel], delta)
        self._playlists[self._active_playlist_id]["item_ids"] = new_ids
        self.model.set_playlist_order(new_ids)

    def _remove_selected_from_playlist(self, items: list[dict] | None = None):
        if not self._active_playlist_id:
            return
        items = items or self._selected()
        if not items:
            return
        self.db.remove_from_playlist(self._active_playlist_id, [v["id"] for v in items])
        self._rebuild_sidebar()
        self.status_message.emit(f"플레이리스트에서 {len(items)}개를 제거했습니다")

    def rename_playlist(self, pid: int):
        p = self._playlists.get(pid)
        if not p:
            return
        name, ok = QInputDialog.getText(self, "플레이리스트 이름 변경", "새 이름:", text=p["name"])
        name = name.strip()
        if ok and name and name != p["name"]:
            self.db.rename_playlist(pid, name)
            self._rebuild_sidebar()

    def delete_playlist(self, pid: int):
        p = self._playlists.get(pid)
        if not p:
            return
        ans = QMessageBox.question(self, "플레이리스트 삭제", f"'{p['name']}' 플레이리스트를 삭제할까요?\n(실제 영상 파일은 지워지지 않습니다)")
        if ans == QMessageBox.StandardButton.Yes:
            self.db.delete_playlist(pid)
            self._rebuild_sidebar()
            self.status_message.emit(f"'{p['name']}' 플레이리스트를 삭제했습니다")

    def _sidebar_context_menu(self, pos: QPoint):
        item = self.pl_list.itemAt(pos)
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        m = QMenu(self)
        if data and data[0] == "playlist":
            pid = data[1]
            m.addAction("▶ 전체 재생", lambda: (self._select_playlist(pid), self._play_active_playlist()))
            m.addSeparator()
            m.addAction("이름 바꾸기…", lambda: self.rename_playlist(pid))
            m.addAction("삭제", lambda: self.delete_playlist(pid))
            m.addSeparator()
        m.addAction("새 플레이리스트 만들기…", lambda: self.create_playlist())
        m.exec(self.pl_list.viewport().mapToGlobal(pos))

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
            if self.s.video_use_builtin:
                m.addAction(f"외부 플레이어로 {len(items)}개 재생", lambda: self.play_items(items, force_external=True))
        else:
            m.addAction("재생", lambda: self.play_items(items))
            if self.s.video_use_builtin:
                m.addAction("백그라운드 새 탭에서 열기",
                            lambda: self.open_video_background_requested.emit(clicked, self.visible_videos()))
                m.addAction("외부 플레이어(팟플레이어)로 열기",
                            lambda: self.play_items(items, force_external=True))
            else:
                m.addAction("내장 플레이어로 재생 (RTX VSR)",
                            lambda: self.open_video_requested.emit(clicked, self.visible_videos()))
            m.addAction("윈도우 기본 프로그램으로 열기",
                        lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(clicked["path"])))
        m.addSeparator()
        if len(items) == 1:
            m.addAction("즐겨찾기 해제" if clicked["favorite"] else "★ 즐겨찾기 추가",
                        lambda: self.toggle_favorite(clicked))
        m.addAction(f"태그 편집…  ({len(items)}개)\tCtrl+T", lambda: self.edit_tags(items))
        pl_menu = m.addMenu("플레이리스트에 추가")
        tids = {x["id"] for x in items}
        for pid, p in self._playlists.items():
            in_all = tids.issubset(p["item_ids"])
            label = f"✓ {p['name']}" if in_all else p["name"]
            pl_menu.addAction(label, lambda _=False, _pid=pid: self._add_items_to_playlist(_pid, items))
        if self._playlists:
            pl_menu.addSeparator()
        pl_menu.addAction("+ 새 플레이리스트에 추가…", lambda: self.create_playlist(items))
        if self._active_playlist_id:
            m.addAction("위로 이동", lambda: self._move_in_playlist(-1))
            m.addAction("아래로 이동", lambda: self._move_in_playlist(+1))
            m.addAction("이 플레이리스트에서 제거", lambda: self._remove_selected_from_playlist(items))
        m.addSeparator()
        watched_all = all(v["play_count"] for v in items)
        m.addAction("안 본 것으로 표시" if watched_all else "본 것으로 표시",
                    lambda: self._set_watched(items, not watched_all))
        m.addAction("썸네일을 다른 장면으로", lambda: self._next_thumb(items))
        m.addSeparator()
        m.addAction("파일 위치 열기",
                    lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(clicked["path"]))))
        m.addAction(f"휴지통으로 삭제…  ({len(items)}개)\tDel", lambda: self.trash_selected(items))
        m.exec(view.viewport().mapToGlobal(pos))

    # ── 폴더 관리 ───────────────────────────────────
    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "영상이 들어 있는 폴더 선택")
        if path:
            covered = self.db.add_video_root(path)
            if covered:
                self.status_message.emit(f"이미 등록된 폴더 안에 있어요: {covered}")
                return
            self.rescan()

    def _fill_roots_menu(self):
        self.roots_menu.clear()
        self.roots_menu.addAction("폴더 추가…", self.add_folder)
        self.roots_menu.addAction("중복 의심 영상 찾기…\tCtrl+Shift+D", self.find_duplicates)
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
                covered = self.db.add_video_root(p)
                if covered:
                    self.status_message.emit(f"이미 등록된 폴더 안에 있어요: {covered}")
                else:
                    added = True
        if added:
            self.rescan()

    def set_update_available(self, tag: str):
        self.act_update.setText(f"{tag} 업데이트")
        self.act_update.setIcon(icons.icon("update", "#e8a33d"))
        self.act_update.setToolTip(f"새 버전 {tag} 을 사용할 수 있습니다")
        btn = self._tb.widgetForAction(self.act_update)
        if btn:
            btn.setProperty("updateBadge", True)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def shutdown(self):
        self._hover_timer.stop()
        if self.scanner:
            self.scanner.stop()
        self._flush_meta()
        self.model.strip_loader.shutdown()
        self.model.loader.shutdown()
