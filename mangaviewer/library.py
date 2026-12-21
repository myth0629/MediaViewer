"""라이브러리 화면: 책방형 표지 격자 + 제목 목록 + 즐겨찾기/검색/정렬/분류.

수천 권에서도 버벅이지 않도록:
- 정렬은 파이썬 list.sort 한 번 (프록시 lessThan 을 쓰지 않음), 정렬 키는 미리 계산
- 검색은 입력이 멈춘 뒤 한 번만 필터링, 비교용 소문자 문자열도 미리 계산
- 표지는 '그릴 크기'로만 메모리에 올리고 바이트 상한 LRU 로 관리
- 스캔 결과는 통째로 다시 읽지 않고 들어온 만큼만 추가
"""
from __future__ import annotations

import os
import random
import time
from datetime import datetime

from PySide6.QtCore import (QAbstractTableModel, QEvent, QModelIndex, QPoint, QRect, QRectF, QSize,
                            QSortFilterProxyModel, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QColor, QDesktopServices, QFont, QFontMetrics,
                           QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QFrame, QHBoxLayout,
                               QHeaderView, QInputDialog, QLabel, QLineEdit, QListView, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QPushButton, QSizePolicy,
                               QSlider, QSplitter, QStackedWidget, QStyle, QStyledItemDelegate,
                               QTableView, QToolBar, QToolButton, QVBoxLayout, QWidget)

from . import icons, theme
from .cache import ByteLRU
from .db import Database
from .sources import natural_key
from .thumbs import ThumbnailLoader
from .widgets import install_column_menu

COMIC_ROLE = Qt.ItemDataRole.UserRole + 1

(COL_FAV, COL_TITLE, COL_AUTHOR, COL_WORK, COL_VOL, COL_PAGES, COL_PROGRESS, COL_VIEWS, COL_READ,
 COL_MTIME, COL_ADDED, COL_TAGS, COL_KIND) = range(13)
HEADERS = ["★", "제목", "작가", "작품", "권", "페이지", "진행률", "조회", "최근 읽음", "수정일", "추가한 날", "태그", "형식"]

SORTS = [("title", "작품·권순"), ("author", "작가순"), ("mtime", "날짜순"), ("added", "최근 추가순"),
         ("read", "최근 읽은순"), ("views", "많이 본 순"), ("progress", "진행률순"), ("random", "랜덤순")]
DESC_DEFAULT_SORTS = {"mtime", "added", "read", "views", "progress"}
GROUP_MODES = [("work", "작품별"), ("author", "작가별"), ("folder", "폴더별"), ("tag", "태그별")]
UNKNOWN = {"work": "작품 정보 없음", "author": "작가 미상", "folder": "(최상위 폴더)", "tag": "태그 없음"}
HEADER_SORT = {COL_FAV: "fav", COL_TITLE: "title", COL_AUTHOR: "author", COL_WORK: "title",
               COL_VOL: "title", COL_PAGES: "pages",
               COL_PROGRESS: "progress", COL_VIEWS: "views", COL_READ: "read", COL_MTIME: "mtime",
               COL_ADDED: "added", COL_TAGS: "tags", COL_KIND: "kind"}

CATEGORIES = [("all", "전체"), ("reading", "읽는 중"), ("fav", "즐겨찾기"),
              ("unread", "안 읽음"), ("done", "다 읽음")]

THUMB_CACHE_BYTES = 128 * 1024 * 1024


def progress_of(c: dict) -> float:
    if not c.get("last_read") or not c["page_count"]:
        return 0.0
    return min(1.0, (c["last_page"] + 1) / c["page_count"])


def is_done(c: dict) -> bool:
    return bool(c.get("last_read")) and c["last_page"] >= c["page_count"] - 1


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


def group_value(c: dict, mode: str) -> str:
    """사이드바 분류 기준 값 ('' 이면 미상)."""
    if mode == "author":
        return c["author"]
    if mode == "folder":
        return c["series"]
    return c["work"] or c["series"]


def display_name(c: dict) -> str:
    """사람에게 보여 줄 이름: 작품을 알면 "작품 N권", 모르면 파일 이름."""
    work, vol = c.get("work"), c.get("volume")
    if not work:
        return c.get("title") or ""
    return f"{work} {vol:g}권" if vol is not None else work


def fmt_vol(v) -> str:
    return "" if v is None else f"{v:g}"


def _sort_key(key: str):
    if key == "author":
        return lambda c: (c["author"] == "", natural_key(c["author"]), c["_kt"])
    if key == "mtime":
        return lambda c: (c["mtime"] or 0, c["_kt"])
    if key == "added":
        return lambda c: (c["added_at"], c["_kt"])
    if key == "read":
        return lambda c: (c["last_read"] or 0, c["_kt"])
    if key == "views":
        return lambda c: (c.get("read_count", 0), c["last_read"] or 0, c["_kt"])
    if key == "progress":
        return lambda c: (progress_of(c), c["_kt"])
    if key == "pages":
        return lambda c: (c["page_count"], c["_kt"])
    if key == "fav":
        return lambda c: (-c["favorite"], c["_kt"])
    if key == "tags":
        return lambda c: (not c.get("_tags"), ", ".join(c.get("_tags", ())), c["_kt"])
    if key == "random":
        return lambda c: c.get("_rand", 0.0)
    if key == "kind":
        return lambda c: (c["kind"], c["_kt"])
    return lambda c: c["_kt"]


# ── 모델 ─────────────────────────────────────────────────
class ComicModel(QAbstractTableModel):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.rows: list[dict] = []
        self.row_of: dict[int, int] = {}
        self.thumbs = ByteLRU(THUMB_CACHE_BYTES)
        self.loader = ThumbnailLoader(self)
        self.loader.ready.connect(self._thumb_ready)
        self.sort_key = "title"
        self.sort_desc = False
        self.playlist_order: dict[int, int] | None = None

    @staticmethod
    def _prep(c: dict) -> dict:
        work = c["work"] or c["series"] or c["title"]
        vol = c.get("volume")
        tags = c.get("_tags") or []
        c["_tags"] = tags
        c.setdefault("_rand", random.random())
        c["_kt"] = (natural_key(work), vol is None, vol or 0, natural_key(c["title"]))
        tag_str = " ".join(tags) + " " + " ".join("#" + t for t in tags) if tags else ""
        c["_fold"] = "\n".join((c["title"], c["series"], c["author"], c["work"], tag_str)).casefold()
        # 표지 아래 이름: 작품을 알면 "작품 N권", 모르면 파일 이름
        c["_disp"] = display_name(c)
        return c

    def _reindex(self):
        self.row_of = {c["id"]: i for i, c in enumerate(self.rows)}

    def _sort_rows(self):
        if self.playlist_order is not None:
            order = self.playlist_order
            self.rows.sort(key=lambda c: (order.get(c["id"], 1_000_000_000), c["_kt"]))
        else:
            self.rows.sort(key=_sort_key(self.sort_key), reverse=self.sort_desc)

    def reload(self):
        self.beginResetModel()
        tmap = self.db.tags_map("comic")
        self.rows = []
        for c in self.db.all():
            c["_tags"] = tmap.get(c["id"], [])
            self.rows.append(self._prep(c))
        self._sort_rows()
        self._reindex()
        self.endResetModel()

    def set_sort(self, key: str, desc: bool):
        self.sort_key, self.sort_desc = key, desc
        if self.playlist_order is None:
            self.resort()

    def shuffle(self):
        for c in self.rows:
            c["_rand"] = random.random()
        if self.sort_key == "random" and self.playlist_order is None:
            self.resort()

    def set_playlist_order(self, item_ids: list[int] | None):
        self.playlist_order = {iid: i for i, iid in enumerate(item_ids)} if item_ids is not None else None
        self.resort()

    def resort(self):
        """정렬하되 선택·스크롤 위치(퍼시스턴트 인덱스)는 유지."""
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        old_ids = [(self.rows[i.row()]["id"], i.column()) for i in old]
        self._sort_rows()
        self._reindex()
        self.changePersistentIndexList(old, [self.index(self.row_of[cid], col) for cid, col in old_ids])
        self.layoutChanged.emit()

    def upsert_rows(self, rows: list[dict]):
        """스캔으로 들어온 권만 추가/갱신 (전체 리셋 없음)."""
        new = []
        for c in rows:
            r = self.row_of.get(c["id"])
            if r is not None:
                c["_tags"] = self.rows[r].get("_tags", [])
            else:
                c.setdefault("_tags", [])
            self._prep(c)
            if r is None:
                new.append(c)
            else:
                if c["mtime"] != self.rows[r]["mtime"]:
                    self.thumbs.pop(c["id"])
                    self.loader.forget(c["id"])
                self.rows[r].update(c)
                self.dataChanged.emit(self.index(r, 0), self.index(r, len(HEADERS) - 1))
        if new:
            first = len(self.rows)
            self.beginInsertRows(QModelIndex(), first, first + len(new) - 1)
            self.rows.extend(new)
            for i, c in enumerate(new, first):
                self.row_of[c["id"]] = i
            self.endInsertRows()
            self.resort()

    def remove_paths(self, paths: list[str]):
        gone = set(paths)
        if not any(c["path"] in gone for c in self.rows):
            return
        self.beginResetModel()
        for c in self.rows:
            if c["path"] in gone:
                self.thumbs.pop(c["id"])
        self.rows = [c for c in self.rows if c["path"] not in gone]
        self._reindex()
        self.endResetModel()

    def comic(self, comic_id: int) -> dict | None:
        r = self.row_of.get(comic_id)
        return self.rows[r] if r is not None else None

    def update(self, comic_id: int, **fields):
        r = self.row_of.get(comic_id)
        if r is None:
            return
        self.rows[r].update(fields)
        if fields.keys() & {"author", "work", "volume", "title", "series", "_tags"}:
            self._prep(self.rows[r])
        self.dataChanged.emit(self.index(r, 0), self.index(r, len(HEADERS) - 1))

    def thumb(self, c: dict, tw: int, th: int) -> QPixmap | None:
        pm = self.thumbs.get(c["id"])
        if pm is None or pm.width() != tw or pm.height() != th:
            self.loader.request(c, tw, th)   # 크기가 바뀌었으면 새로 요청, 그동안은 기존 것 확대/축소
        return pm

    def _thumb_ready(self, cid, tw, img):
        r = self.row_of.get(cid)
        if r is None:
            return
        self.thumbs.put(cid, QPixmap.fromImage(img))
        idx = self.index(r, COL_TITLE)
        self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])

    # Qt 모델 인터페이스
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
        c = self.rows[index.row()]
        col = index.column()
        if role == COMIC_ROLE:
            return c
        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_FAV:
                return "★" if c["favorite"] else "☆"
            if col == COL_TITLE:
                return c["title"]
            if col == COL_AUTHOR:
                return c["author"]
            if col == COL_WORK:
                return c["work"]
            if col == COL_VOL:
                return fmt_vol(c.get("volume"))
            if col == COL_PAGES:
                return f"{c['page_count']}쪽"
            if col == COL_PROGRESS:
                if not c["last_read"]:
                    return "안 읽음"
                if is_done(c):
                    return "다 읽음"
                return f"{c['last_page'] + 1}/{c['page_count']} ({progress_of(c):.0%})"
            if col == COL_VIEWS:
                return f"{c.get('read_count', 0)}회" if c.get("read_count") else ""
            if col == COL_READ:
                return _fmt_time(c["last_read"])
            if col == COL_MTIME:
                return _fmt_time(c["mtime"])
            if col == COL_ADDED:
                return _fmt_time(c["added_at"])
            if col == COL_TAGS:
                tags = c.get("_tags") or []
                return " ".join(f"#{t}" for t in tags) if tags else ""
            if col == COL_KIND:
                return "압축" if c["kind"] == "zip" else "폴더"
        if role == Qt.ItemDataRole.ForegroundRole:
            if col == COL_FAV:
                return theme.ACCENT if c["favorite"] else theme.SUBTEXT
            if col == COL_TAGS:
                return QColor("#d4a459")
            if col in (COL_WORK, COL_VOL, COL_PAGES, COL_VIEWS, COL_READ, COL_MTIME, COL_ADDED, COL_KIND):
                return theme.SUBTEXT
        if role == Qt.ItemDataRole.TextAlignmentRole and col in (COL_FAV, COL_VOL, COL_PAGES, COL_VIEWS, COL_KIND):
            return Qt.AlignmentFlag.AlignCenter
        if role == Qt.ItemDataRole.ToolTipRole:
            return c["path"]
        return None


class ComicFilter(QSortFilterProxyModel):
    """필터 전용 (정렬은 원본 모델이 담당)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.category = "all"
        self.group: tuple[str, str] | None = None    # (분류 방식, 값)
        self.playlist_ids: set[int] | None = None
        self.text = ""

    def set_filter(self, category=None, group=..., playlist_ids=..., text=None):
        changed = False
        if category is not None and category != self.category:
            self.category, changed = category, True
        if group is not ... and group != self.group:
            self.group, changed = group, True
        if playlist_ids is not ... and playlist_ids != self.playlist_ids:
            self.playlist_ids, changed = playlist_ids, True
        if text is not None:
            t = text.strip().casefold()
            if t != self.text:
                self.text, changed = t, True
        if changed:
            self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        c = self.sourceModel().rows[row]
        if self.playlist_ids is not None and c["id"] not in self.playlist_ids:
            return False
        cat = self.category
        if cat != "all":
            if cat == "fav":
                if not c["favorite"]:
                    return False
            elif cat == "reading":
                if not c["last_read"] or is_done(c):
                    return False
            elif cat == "unread":
                if c["last_read"]:
                    return False
            elif cat == "done" and not is_done(c):
                return False
        if self.group is not None:
            mode, val = self.group
            if mode == "tag":
                tags = c.get("_tags") or ()
                if (val == "" and tags) or (val != "" and val not in tags):
                    return False
            elif group_value(c, mode) != val:
                return False
        return not self.text or self.text in c["_fold"]


# ── 격자(책장) 표지 그리기 ─────────────────────────────
def two_line_elide(fm: QFontMetrics, text: str, width: int) -> list[str]:
    if fm.horizontalAdvance(text) <= width:
        return [text]
    lo, hi = 1, len(text)        # 첫 줄에 들어가는 최대 글자 수 (이진 탐색)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fm.horizontalAdvance(text[:mid]) <= width:
            lo = mid
        else:
            hi = mid - 1
    cut = lo
    space = text.rfind(" ", 0, cut)   # 가능하면 공백에서 줄바꿈
    if space > cut * 0.5:
        cut = space + 1
    first, rest = text[:cut].rstrip(), text[cut:].lstrip()
    return [first, fm.elidedText(rest, Qt.TextElideMode.ElideRight, width)]


class CoverDelegate(QStyledItemDelegate):
    TEXT_H = 52
    PAD = 10

    def __init__(self, view: QListView, model: ComicModel, on_star):
        super().__init__(view)
        self.view = view
        self.model = model
        self.on_star = on_star
        self.cover_w = 160
        self._elide: dict = {}
        base = QFont(view.font())
        self.f_title = QFont(base); self.f_title.setPixelSize(13); self.f_title.setWeight(QFont.Weight.Medium)
        self.f_info = QFont(base); self.f_info.setPixelSize(11)
        self.f_badge = QFont(base); self.f_badge.setPixelSize(10.5); self.f_badge.setWeight(QFont.Weight.DemiBold)
        self.f_star = QFont(base); self.f_star.setPixelSize(15)
        self.fm_title = QFontMetrics(self.f_title)
        self.fm_info = QFontMetrics(self.f_info)
        self.c_overlay = QColor(12, 14, 18, 175)
        self.c_hover = QColor(255, 255, 255, 10)
        self.c_border = QColor(255, 255, 255, 18)
        self.c_border_hover = QColor(255, 255, 255, 68)
        self.c_star_off = QColor(255, 255, 255, 185)
        self.pen_sel = QPen(theme.ACCENT, 2)

    def cover_h(self):
        return int(self.cover_w * 1.42)

    def sizeHint(self, option, index):
        return QSize(self.cover_w + self.PAD * 2, self.cover_h() + self.TEXT_H + self.PAD)

    def _cover_rect(self, rect: QRect) -> QRect:
        return QRect(rect.x() + self.PAD, rect.y() + self.PAD, self.cover_w, self.cover_h())

    @staticmethod
    def _star_rect(cover: QRect) -> QRect:
        return QRect(cover.right() - 31, cover.top() + 6, 26, 26)

    def _lines(self, title: str, width: int):
        key = (title, width)
        lines = self._elide.get(key)
        if lines is None:
            if len(self._elide) > 6000:
                self._elide.clear()
            lines = self._elide[key] = two_line_elide(self.fm_title, title, width)
        return lines

    def paint(self, p: QPainter, option, index):
        c = index.data(COMIC_ROLE)
        if c is None:
            return
        p.save()
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        cover = self._cover_rect(option.rect)
        dpr = self.view.devicePixelRatioF()
        tw, th = round(cover.width() * dpr), round(cover.height() * dpr)

        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(cover, 8, 8)
        p.fillPath(path, theme.CARD)
        p.setClipPath(path)
        pm = self.model.thumb(c, tw, th)
        if pm is not None:
            if pm.width() != tw:   # 크기 조절 직후 잠깐만 보간
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(cover, pm)
        else:
            p.setPen(theme.SUBTEXT)
            p.setFont(self.f_info)
            p.drawText(cover, Qt.AlignmentFlag.AlignCenter,
                       "표지 없음" if self.model.loader.has_failed(c["id"]) else "불러오는 중")
        if hover:
            p.fillRect(cover, self.c_hover)

        if c["last_read"]:
            bar = QRect(cover.left(), cover.bottom() - 3, cover.width(), 4)
            p.fillRect(bar, QColor(0, 0, 0, 175))
            p.fillRect(QRect(bar.left(), bar.top(), int(bar.width() * progress_of(c)), bar.height()), theme.ACCENT)
        if is_done(c):
            badge = QRect(cover.left() + 7, cover.top() + 7, 38, 20)
            p.setPen(QPen(QColor(255, 255, 255, 24), 1))
            p.setBrush(QColor(14, 16, 20, 205))
            p.drawRoundedRect(badge, 5, 5)
            p.setPen(QColor("#e8edf5"))
            p.setFont(self.f_badge)
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, "완독")
        p.setClipping(False)

        # 미세한 카드 테두리 (어두운 표지가 배경에 묻히지 않도록)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self.c_border_hover if hover else self.c_border, 1))
        p.drawRoundedRect(cover, 8, 8)

        if c["favorite"] or hover:
            star = self._star_rect(cover)
            p.setPen(QPen(QColor(255, 255, 255, 28), 1))
            p.setBrush(self.c_overlay)
            p.drawEllipse(QRectF(star))
            icons.draw_star(p, QRectF(star), bool(c["favorite"]),
                            theme.ACCENT if c["favorite"] else self.c_star_off, radius=7.4)

        if selected:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(self.pen_sel)
            p.drawRoundedRect(cover.adjusted(-2, -2, 2, 2), 10, 10)

        # 제목 2줄 + 부가 정보
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        x, y, w = cover.left(), cover.bottom() + 7, cover.width()
        lh = self.fm_title.height()
        lines = self._lines(c["_disp"], w)
        p.setFont(self.f_title)
        p.setPen(theme.TEXT)
        for line in lines:
            p.drawText(QRect(x, y, w, lh), Qt.AlignmentFlag.AlignLeft, line)
            y += lh
        if len(lines) == 1:
            p.setFont(self.f_info)
            p.setPen(theme.SUBTEXT)
            if c["last_read"] and not is_done(c):
                info = (c["author"] + " · " if c["author"] else "") + f"{c['last_page'] + 1} / {c['page_count']}쪽"
            else:
                info = (c["author"] + " · " if c["author"] else "") + f"{c['page_count']}쪽"
            p.drawText(QRect(x, y + 1, w, lh), Qt.AlignmentFlag.AlignLeft,
                       self.fm_info.elidedText(info, Qt.TextElideMode.ElideRight, w))
        p.restore()

    def editorEvent(self, event, model, option, index):
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if self._star_rect(self._cover_rect(option.rect)).contains(event.position().toPoint()):
                self.on_star(index.data(COMIC_ROLE))
                return True
        return False


# ── 라이브러리 위젯 ──────────────────────────────────────
class LibraryWidget(QWidget):
    open_requested = Signal(dict, bool, object)   # comic, 처음부터 읽기 여부, playlist(list[dict] | None)
    open_background_requested = Signal(dict, object)  # comic, playlist(list[dict] | None)
    comics_deleted = Signal(list)                 # 삭제된 comic_id 목록 (열린 탭 닫기용)
    status_message = Signal(str)
    rescan_requested = Signal()
    settings_requested = Signal()
    update_requested = Signal()
    roots_changed = Signal()

    def __init__(self, db: Database, settings, parent=None):
        super().__init__(parent)
        self.db = db
        self.settings = settings
        self.model = ComicModel(db, self)
        self.model.sort_key, self.model.sort_desc = settings.sort_key, settings.sort_desc
        self.proxy = ComicFilter(self)
        self.proxy.setSourceModel(self.model)
        self.setAcceptDrops(True)

        # 툴바
        tb = QToolBar()
        tb.setIconSize(QSize(15, 15))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.act_sidebar = tb.addAction(icons.icon("panel_left"), "사이드바")
        self.act_sidebar.setCheckable(True)
        self.act_sidebar.setChecked(not settings.extra.get("sidebar_hidden", False))
        self.act_sidebar.setToolTip("사이드바 보이기/숨기기 (Ctrl+B)")
        self.act_sidebar.toggled.connect(self._set_sidebar_visible)
        sb_btn = tb.widgetForAction(self.act_sidebar)
        if sb_btn:
            sb_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        tb.addSeparator()
        self.add_btn = QToolButton(text="폴더 추가")
        self.add_btn.setIcon(icons.icon("folder_plus"))
        self.add_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.add_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.add_btn.clicked.connect(self.add_folder)
        self.roots_menu = QMenu(self)
        self.roots_menu.aboutToShow.connect(self._fill_roots_menu)
        self.add_btn.setMenu(self.roots_menu)
        tb.addWidget(self.add_btn)
        act_ref = tb.addAction(icons.icon("refresh"), "새로고침", self.rescan_requested.emit)
        act_ref.setToolTip("라이브러리 새로고침")
        ref_btn = tb.widgetForAction(act_ref)
        if ref_btn:
            ref_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        tb.addSeparator()

        self.search = QLineEdit(placeholderText="제목·작가·작품 검색  (Ctrl+F)")
        self.search.addAction(icons.icon("search", "#7a8290", None, 14), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(180)
        self.search.setMaximumWidth(280)
        self._search_timer = QTimer(self, singleShot=True, interval=150)
        self._search_timer.timeout.connect(lambda: self.proxy.set_filter(text=self.search.text()))
        self.search.textChanged.connect(lambda _: self._search_timer.start())
        tb.addWidget(self.search)

        self.sort_combo = QComboBox()
        for key, label in SORTS:
            self.sort_combo.addItem(label, key)
        idx = self.sort_combo.findData(settings.sort_key)
        self.sort_combo.setCurrentIndex(max(0, idx))
        self.sort_combo.currentIndexChanged.connect(self._sort_combo_changed)
        tb.addWidget(self.sort_combo)
        self.order_btn = QToolButton()
        self.order_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.order_btn.setCheckable(True)
        self.order_btn.setChecked(settings.sort_desc)
        self.order_btn.toggled.connect(self._apply_sort)
        tb.addWidget(self.order_btn)
        act_rand = tb.addAction(icons.icon("shuffle"), "랜덤", self.open_random)
        act_rand.setToolTip("현재 목록에서 랜덤으로 열기 (Ctrl+R)")
        r_btn = tb.widgetForAction(act_rand)
        if r_btn:
            r_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(spacer)

        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(100, 280)
        self.size_slider.setValue(settings.thumb_size)
        self.size_slider.setFixedWidth(96)
        self.size_slider.setToolTip("표지 크기 (Ctrl+휠)")
        self.size_slider.valueChanged.connect(self._set_thumb_size)
        tb.addWidget(self.size_slider)

        group = QActionGroup(self)
        self.act_grid = QAction(icons.icon("grid"), "표지", self, checkable=True)
        self.act_list = QAction(icons.icon("list"), "목록", self, checkable=True)
        for a in (self.act_grid, self.act_list):
            group.addAction(a)
            tb.addAction(a)
        self.act_grid.triggered.connect(lambda: self.set_view("grid"))
        self.act_list.triggered.connect(lambda: self.set_view("list"))
        tb.addSeparator()
        self.act_update = tb.addAction(icons.icon("update"), "업데이트", self.update_requested.emit)
        self.act_update.setToolTip("GitHub에서 새 버전 확인 및 업데이트")
        self._tb = tb
        tb.addAction(icons.icon("settings"), "설정", self.settings_requested.emit)

        # 사이드바 (상단 고정: 기본 분류·플레이리스트 / 하단 스크롤: 작품·작가·폴더·태그)
        self._playlists: dict[int, dict] = {}
        self._active_playlist_id: int | None = None
        self._cur_side_key: tuple = ("cat", "all")
        self._cached_groups: dict[str, int] = {}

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
        for k, label in GROUP_MODES:
            self.group_combo.addItem(label, k)
        self.group_combo.setCurrentIndex(max(0, self.group_combo.findData(settings.extra.get("group_mode", "work"))))
        self.group_combo.setToolTip("분류 기준")
        self.group_combo.currentIndexChanged.connect(self._group_mode_changed)

        self.min2_btn = QToolButton(text="2+", objectName="sideChip")
        self.min2_btn.setCheckable(True)
        self.min2_btn.setChecked(settings.extra.get("sidebar_min2", True))
        self.min2_btn.setToolTip("2권 이상인 시리즈·작가만 표시 (1권 단권 숨김)")
        self.min2_btn.toggled.connect(self._group_opts_changed)

        self.group_sort_btn = QToolButton(objectName="sideChip")
        self.group_sort_btn.setCheckable(True)
        self.group_sort_btn.setChecked(settings.extra.get("sidebar_sort_count", True))
        self.group_sort_btn.setToolTip("권수 많은 순 / 이름순 전환")
        self.group_sort_btn.toggled.connect(self._group_opts_changed)

        grp_ctrl = QHBoxLayout()
        grp_ctrl.setContentsMargins(6, 2, 6, 0)
        grp_ctrl.setSpacing(4)
        grp_ctrl.addWidget(self.group_combo, 1)
        grp_ctrl.addWidget(self.min2_btn)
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

        self.singles_btn = QPushButton(objectName="sideFooterLink")
        self.singles_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.singles_btn.clicked.connect(lambda: self.min2_btn.setChecked(False))
        self.singles_btn.hide()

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
        sl.addWidget(self.singles_btn)
        self._sidebar_timer = QTimer(self, singleShot=True, interval=300)
        self._sidebar_timer.timeout.connect(self._rebuild_sidebar)
        self._sync_group_opt_labels()

        # 격자 보기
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
        self.grid.setModelColumn(COL_TITLE)
        self.delegate = CoverDelegate(self.grid, self.model, self.toggle_favorite)
        self.delegate.cover_w = settings.thumb_size
        self.grid.setItemDelegate(self.delegate)
        self.grid.viewport().installEventFilter(self)
        self._relayout_timer = QTimer(self, singleShot=True, interval=60)
        self._relayout_timer.timeout.connect(self.grid.doItemsLayout)

        # 목록 보기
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
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(COL_TITLE, QHeaderView.ResizeMode.Stretch)
        for col, w in ((COL_FAV, 36), (COL_AUTHOR, 140), (COL_WORK, 180), (COL_VOL, 50),
                       (COL_PAGES, 70), (COL_PROGRESS, 140), (COL_VIEWS, 60),
                       (COL_READ, 100), (COL_MTIME, 100), (COL_ADDED, 100), (COL_TAGS, 140), (COL_KIND, 60)):
            self.table.setColumnWidth(col, w)
        hh.setSectionsClickable(True)
        hh.sectionClicked.connect(self._header_clicked)
        # 기본으로는 자주 보는 열만, 나머지는 머리글 오른쪽 클릭으로 켠다 (제목 열이 잘리지 않도록)
        install_column_menu(self.table, settings, "list_hidden_cols",
                            default_hidden={COL_PAGES, COL_VIEWS, COL_MTIME, COL_TAGS, COL_KIND},
                            locked={COL_TITLE})
        self.table.clicked.connect(self._table_clicked)
        self.table.viewport().installEventFilter(self)

        for v in (self.grid, self.table):
            v.activated.connect(lambda idx: self._open_index(idx, False))
            v.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            v.customContextMenuRequested.connect(self._context_menu)

        # 빈 화면
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.setSpacing(10)
        el.addStretch()
        emblem = QLabel()
        emblem.setPixmap(icons.app_pixmap(64))
        emblem.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_empty = QLabel("등록된 만화가 없습니다", objectName="emptyTitle")
        title_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        msg = QLabel("만화 폴더를 추가하거나 창에 끌어다 놓으세요.\nzip/cbz 파일이나 이미지가 들어 있는 폴더를 한 권으로 인식합니다.",
                     objectName="empty")
        msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btn = QPushButton("만화 폴더 추가")
        btn.setProperty("primary", True)
        btn.clicked.connect(self.add_folder)
        btn.setFixedWidth(180)
        el.addWidget(emblem)
        el.addSpacing(4)
        el.addWidget(title_empty)
        el.addWidget(msg)
        el.addSpacing(8)
        el.addWidget(btn, alignment=Qt.AlignmentFlag.AlignCenter)
        el.addStretch()

        self.stack = QStackedWidget()
        self.stack.addWidget(self.grid)
        self.stack.addWidget(self.table)
        self.stack.addWidget(empty)

        # 플레이리스트 선택 시에만 표시되는 컨텍스트 바
        self.pl_bar = QFrame(objectName="playlistBar")
        pbl = QHBoxLayout(self.pl_bar)
        pbl.setContentsMargins(14, 7, 14, 7)
        pbl.setSpacing(6)
        pl_ico = QLabel()
        pl_ico.setPixmap(icons.icon("playlist", "#e8a33d", None, 16).pixmap(16, 16))
        self.pl_title = QLabel()
        pf = self.pl_title.font(); pf.setWeight(QFont.Weight.DemiBold); self.pl_title.setFont(pf)
        self.pl_play_btn = QPushButton("처음부터 읽기")
        self.pl_play_btn.setProperty("primary", True)
        self.pl_play_btn.clicked.connect(self._read_active_playlist)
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
        sw = int(settings.extra.get("sidebar_width", 240))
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
        QShortcut(QKeySequence("Ctrl+R"), self, self.open_random)
        QShortcut(QKeySequence("Ctrl+D"), self, self._toggle_current_favorite)
        QShortcut(QKeySequence("Ctrl+E"), self, self.edit_meta)
        QShortcut(QKeySequence("Ctrl+T"), self, self.edit_tags)
        QShortcut(QKeySequence("Ctrl+Shift+D"), self, self.find_duplicates)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self, self.trash_selected)
        QShortcut(QKeySequence("Ctrl+A"), self, lambda: self._current_view().selectAll())

        self._view = settings.view_mode
        self._apply_sort()
        self.set_view(self._view)

    def apply_scroll_speed(self):
        speed = max(0.5, min(5.0, float(getattr(self.settings, "wheel_scroll_speed", 2.0))))
        self.grid.verticalScrollBar().setSingleStep(max(20, round(38 * speed)))

    # ── 데이터 ─────────────────────────────────────
    def reload(self):
        self.model.reload()
        self._rebuild_sidebar()
        self._update_stack()

    def add_rows(self, rows: list[dict]):
        self.model.upsert_rows(rows)
        self._update_stack()
        self._sidebar_timer.start()

    def remove_paths(self, paths: list[str]):
        self.model.remove_paths(paths)
        self._update_stack()
        self._sidebar_timer.start()

    def _set_sidebar_visible(self, vis: bool):
        self.side_panel.setVisible(vis)
        self.settings.extra["sidebar_hidden"] = not vis

    def _on_splitter_moved(self, *_):
        w = self.splitter.sizes()[0]
        if w > 0:
            self.settings.extra["sidebar_width"] = w

    def _group_mode(self) -> str:
        return self.group_combo.currentData()

    def _sync_group_opt_labels(self):
        mode = self._group_mode()
        self.min2_btn.setVisible(mode in ("work", "author"))
        self.group_sort_btn.setText("많은순" if self.group_sort_btn.isChecked() else "이름순")

    def _group_mode_changed(self, _i):
        self.settings.extra["group_mode"] = self._group_mode()
        self.side_filter.clear()
        self._sync_group_opt_labels()
        if self._cur_side_key[0] == "group":
            self._cur_side_key = ("cat", "all")
        self._rebuild_sidebar()

    def _group_opts_changed(self, *_):
        self.settings.extra["sidebar_min2"] = self.min2_btn.isChecked()
        self.settings.extra["sidebar_sort_count"] = self.group_sort_btn.isChecked()
        self._sync_group_opt_labels()
        self._populate_group_list()

    def _rebuild_sidebar(self):
        self._sidebar_timer.stop()
        mode = self._group_mode()
        counts = dict.fromkeys(("all", "reading", "fav", "unread", "done"), 0)
        groups: dict[str, int] = {}
        valid_ids = set()
        for c in self.model.rows:
            valid_ids.add(c["id"])
            counts["all"] += 1
            if c["favorite"]:
                counts["fav"] += 1
            if not c["last_read"]:
                counts["unread"] += 1
            elif is_done(c):
                counts["done"] += 1
            else:
                counts["reading"] += 1
            if mode == "tag":
                tags = c.get("_tags") or ()
                if not tags:
                    groups[""] = groups.get("", 0) + 1
                else:
                    for t in tags:
                        groups[t] = groups.get(t, 0) + 1
            else:
                g = group_value(c, mode)
                groups[g] = groups.get(g, 0) + 1
        self._cached_groups = groups
        pls = self.db.playlists("comic")
        self._playlists = {p["id"]: p for p in pls}

        # 1) 상단 기본 분류
        self.nav_list.setUpdatesEnabled(False)
        self.nav_list.clear()
        for key, label in CATEGORIES:
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, ("cat", key))
            it.setData(icons.COUNT_ROLE, counts[key])
            self.nav_list.addItem(it)
        self.nav_list.setUpdatesEnabled(True)

        # 2) 플레이리스트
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

        # 3) 하단 그룹 목록
        self._sync_group_opt_labels()
        self._populate_group_list()
        self._restore_side_selection()

    def _populate_group_list(self):
        mode = self._group_mode()
        groups = self._cached_groups
        flt = self.side_filter.text().strip().casefold()
        min2 = mode in ("work", "author") and self.min2_btn.isChecked() and not flt
        by_count = self.group_sort_btn.isChecked()

        hidden_singles = 0
        names = []
        for g, cnt in groups.items():
            if not g:
                continue
            if flt and flt not in g.casefold():
                continue
            if min2 and cnt < 2:
                hidden_singles += 1
                continue
            names.append(g)

        if by_count:
            names.sort(key=lambda g: (-groups[g], natural_key(g)))
        else:
            names.sort(key=natural_key)

        if "" in groups and (not flt or flt in UNKNOWN[mode].casefold()):
            names.insert(0, "")

        self.group_list.setUpdatesEnabled(False)
        self.group_list.clear()
        for name in names:
            it = QListWidgetItem(name or UNKNOWN[mode])
            it.setData(Qt.ItemDataRole.UserRole, ("group", name))
            it.setData(icons.COUNT_ROLE, groups[name])
            if not name:
                it.setForeground(theme.SUBTEXT)
                if mode != "tag":
                    it.setToolTip("선택한 뒤 Ctrl+A → Ctrl+E 로 한꺼번에 정리할 수 있습니다")
            self.group_list.addItem(it)
            if self._cur_side_key == ("group", name):
                self.group_list.setCurrentItem(it)
        self.group_list.setUpdatesEnabled(True)

        if hidden_singles:
            self.singles_btn.setText(f"단권 {hidden_singles:,}개 숨김  ·  모두 보기")
            self.singles_btn.show()
        else:
            self.singles_btn.hide()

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
            self.proxy.set_filter(category="all", group=None, playlist_ids=set(p["item_ids"]))
            self._update_playlist_bar()
            return
        self._active_playlist_id = None
        self.pl_bar.hide()
        if self.model.playlist_order is not None:
            self.model.set_playlist_order(None)
        if kind == "cat":
            self.proxy.set_filter(category=key, group=None, playlist_ids=None)
        else:
            self.proxy.set_filter(category="all", group=(self._group_mode(), key), playlist_ids=None)

    def _update_playlist_bar(self):
        p = self._playlists.get(self._active_playlist_id) if self._active_playlist_id else None
        if not p:
            self.pl_bar.hide()
            return
        comics = self._active_playlist_comics()
        self.pl_title.setText(f"{p['name']}   ·   {len(comics)}권")
        self.pl_play_btn.setEnabled(bool(comics))
        self.pl_bar.show()

    def _active_playlist_comics(self) -> list[dict]:
        p = self._playlists.get(self._active_playlist_id) if self._active_playlist_id else None
        if not p:
            return []
        return [c for iid in p["item_ids"] if (c := self.model.comic(iid))]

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
        key = self.sort_combo.currentData()
        desc = self.order_btn.isChecked()
        self.order_btn.setText("내림차순" if desc else "오름차순")
        self.order_btn.setIcon(icons.icon("sort_desc" if desc else "sort_asc"))
        self.settings.sort_key, self.settings.sort_desc = key, desc
        self.model.set_sort(key, desc)

    def _header_clicked(self, col):
        key = HEADER_SORT[col]
        i = self.sort_combo.findData(key)
        if i >= 0:
            if self.sort_combo.currentIndex() == i:
                self.order_btn.toggle()
            else:
                self.sort_combo.setCurrentIndex(i)
        else:   # 콤보에 없는 열(페이지 수 등)은 바로 정렬
            same = self.model.sort_key == key
            self.model.set_sort(key, not self.model.sort_desc if same else False)

    # ── 보기 전환 ───────────────────────────────────
    def set_view(self, mode: str):
        self._view = mode
        self.settings.view_mode = mode
        (self.act_grid if mode == "grid" else self.act_list).setChecked(True)
        self.size_slider.setVisible(mode == "grid")
        self._update_stack()

    def _update_stack(self):
        if not self.model.rows:
            self.stack.setCurrentIndex(2)
        else:
            self.stack.setCurrentIndex(0 if self._view == "grid" else 1)

    def _set_thumb_size(self, v):
        self.delegate.cover_w = v
        self.settings.thumb_size = v
        self.model.loader.cancel_all()     # 이전 크기 요청은 버린다
        self._relayout_timer.start()

    def eventFilter(self, obj, ev):
        if obj is self.grid.viewport() and ev.type() == QEvent.Type.Wheel \
                and ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.size_slider.setValue(self.size_slider.value() + (12 if ev.angleDelta().y() > 0 else -12))
            return True
        if obj in (self.grid.viewport(), self.table.viewport()) \
                and ev.type() == QEvent.Type.MouseButtonRelease \
                and ev.button() == Qt.MouseButton.MiddleButton:
            view = self.grid if obj is self.grid.viewport() else self.table
            c = self._comic_at(view.indexAt(ev.position().toPoint()))
            if c:
                self.open_background_requested.emit(c, self._open_context_list())
                return True
        return super().eventFilter(obj, ev)

    # ── 동작 ─────────────────────────────────────────
    def _current_view(self):
        return self.grid if self._view == "grid" else self.table

    @staticmethod
    def _comic_at(idx) -> dict | None:
        return idx.data(COMIC_ROLE) if idx.isValid() else None

    def visible_comics(self) -> list[dict]:
        """현재 필터·정렬된 화면 순서 그대로의 만화 목록."""
        return [
            c for r in range(self.proxy.rowCount())
            if (c := self._comic_at(self.proxy.index(r, COL_TITLE))) is not None
        ]

    def _open_context_list(self) -> list[dict] | None:
        if self._active_playlist_id:
            return self._active_playlist_comics()
        return self.visible_comics() or None

    def _open_index(self, idx, from_start):
        c = self._comic_at(idx)
        if c:
            self.open_requested.emit(c, from_start, self._open_context_list())

    def open_random(self):
        n = self.proxy.rowCount()
        if n <= 0:
            self.status_message.emit("열 수 있는 만화가 없습니다")
            return
        r = random.randrange(n)
        idx = self.proxy.index(r, COL_TITLE)
        c = self._comic_at(idx)
        if c:
            view = self._current_view()
            view.setCurrentIndex(idx)
            view.scrollTo(idx)
            pl = self._active_playlist_comics() if self._active_playlist_id else self.visible_comics()
            if not self._active_playlist_id and self.model.sort_key != "random":
                random.shuffle(pl)
            self.open_requested.emit(c, False, pl or None)

    def _on_trashed_paths(self, paths: list[str]):
        if not paths:
            return
        gone_set = set(paths)
        gone_ids = [c["id"] for c in self.model.rows if c["path"] in gone_set]
        if gone_ids:
            self.comics_deleted.emit(gone_ids)
        self.db.delete_paths(paths)
        self.db.commit()
        self.model.remove_paths(paths)
        self._rebuild_sidebar()
        self._update_stack()

    def trash_selected(self, items: list[dict] | None = None):
        from .fileops import move_to_trash
        if items is None:
            if not self._current_view().hasFocus():
                return
            items = self._selected()
        if not items:
            return
        label = f"'{items[0]['title']}'" if len(items) == 1 else f"선택한 {len(items)}권"
        ans = QMessageBox.question(
            self, "휴지통으로 삭제", f"{label}을(를) 휴지통으로 보낼까요?\n(휴지통에서 복원할 수 있습니다)"
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        # 열린 탭의 zip 핸들을 먼저 닫아야 Windows 에서 파일 삭제가 막히지 않는다
        self.comics_deleted.emit([c["id"] for c in items])
        ok_paths, failed = [], []
        for c in items:
            try:
                move_to_trash(c["path"])
                ok_paths.append(c["path"])
            except OSError as e:
                failed.append(f"{c['title']}: {e}")
        if ok_paths:
            self._on_trashed_paths(ok_paths)
            self.status_message.emit(f"{len(ok_paths)}권을 휴지통으로 보냈습니다")
        if failed:
            QMessageBox.warning(self, "일부 삭제 실패", "\n".join(failed[:5]))

    def find_duplicates(self):
        from .fileops import DuplicatesDialog
        dlg = DuplicatesDialog(
            "comic",
            self.model.rows,
            self._on_trashed_paths,
            self,
            on_before_trash=lambda items: self.comics_deleted.emit([c["id"] for c in items]),
        )
        dlg.exec()

    def _table_clicked(self, idx):
        if idx.column() == COL_FAV:
            self.toggle_favorite(self._comic_at(idx))

    def toggle_favorite(self, c):
        if not c:
            return
        fav = not c["favorite"]
        self.db.set_favorite(c["id"], fav)
        self.model.update(c["id"], favorite=int(fav))
        self._sidebar_timer.start()
        self.status_message.emit(("★ 즐겨찾기에 추가: " if fav else "즐겨찾기에서 제거: ") + c["title"])

    def _toggle_current_favorite(self):
        self.toggle_favorite(self._comic_at(self._current_view().currentIndex()))

    def _selected(self) -> list[dict]:
        view = self._current_view()
        rows = sorted({i.row() for i in view.selectionModel().selectedIndexes()})
        return [self.proxy.index(r, COL_TITLE).data(COMIC_ROLE) for r in rows]

    def edit_meta(self, items: list[dict] | None = None):
        from .meta import auto_meta
        from .meta_dialog import MetaEditDialog
        from .sources import open_source
        items = items or self._selected()
        if not items:
            return
        rows = self.model.rows
        dlg = MetaEditDialog(items, [c["author"] for c in rows], [c["work"] for c in rows], self)
        if not dlg.exec():
            return
        mode, data = dlg.result_action()
        if mode == "auto":
            known = self.db.known_authors()
            upd = []
            for cid in data:
                c = self.model.comic(cid)
                try:
                    with open_source(c["path"]) as src:
                        m = auto_meta(c["path"], c["kind"], c["root"], src, known)
                except Exception:
                    m = auto_meta(c["path"], c["kind"], c["root"], None, known)
                upd.append((cid, m["author"], m["work"], m["volume"], m["source"]))
            for src_kind in ("comicinfo", "filename"):
                part = [(i, a, w, v) for i, a, w, v, s in upd if s == src_kind]
                if part:
                    self.db.set_meta_many(part, src_kind)
            items_upd = [(i, a, w, v, s) for i, a, w, v, s in upd]
        else:
            self.db.set_meta_many(data, "manual")
            items_upd = [(i, a, w, v, "manual") for i, a, w, v in data]
        for cid, a, w, v, src in items_upd:
            self.model.update(cid, author=a, work=w, volume=v, meta_source=src)
        self.model.resort()
        self._rebuild_sidebar()
        self.status_message.emit(f"{len(items_upd)}권의 작가/작품 정보를 바꿨습니다")

    # ── 태그 & 플레이리스트 ──────────────────────────
    def _sync_all_tags_from_db(self):
        tmap = self.db.tags_map("comic")
        for c in self.model.rows:
            fresh = tmap.get(c["id"], [])
            if c.get("_tags") != fresh:
                self.model.update(c["id"], _tags=fresh)
        self._rebuild_sidebar()

    def edit_tags(self, items: list[dict] | None = None):
        from .tag_dialog import TagEditDialog
        items = items or self._selected()
        if not items:
            return
        header = items[0]["title"] if len(items) == 1 else f"선택한 {len(items)}권"
        dlg = TagEditDialog(
            header,
            [c.get("_tags") or [] for c in items],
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
        ids = [c["id"] for c in items]
        self.db.set_item_tags("comic", ids, to_add, to_rem)
        tmap = self.db.tags_map("comic")
        for cid in ids:
            self.model.update(cid, _tags=tmap.get(cid, []))
        self._rebuild_sidebar()
        self.status_message.emit(f"{len(ids)}권의 태그를 업데이트했습니다")

    def _group_context_menu(self, pos: QPoint):
        if self._group_mode() != "tag":
            return
        item = self.group_list.itemAt(pos)
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not data or data[0] != "group" or not data[1]:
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
        if self._cur_side_key == ("group", old_name):
            self._cur_side_key = ("group", new_name)
        self._sync_all_tags_from_db()
        self.status_message.emit(f"태그 '{old_name}' → '{new_name}'")

    def _delete_tag(self, name: str):
        ans = QMessageBox.question(self, "태그 삭제", f"'{name}' 태그를 모든 만화에서 삭제할까요?")
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.db.delete_tag(name, "comic")
        self._sync_all_tags_from_db()
        self.status_message.emit(f"'{name}' 태그를 삭제했습니다")

    def create_playlist(self, initial_items: list[dict] | None = None) -> int | None:
        name, ok = QInputDialog.getText(self, "새 플레이리스트", "플레이리스트 이름:")
        name = name.strip()
        if not ok or not name:
            return None
        pid = self.db.create_playlist("comic", name)
        if initial_items:
            added = self.db.add_to_playlist(pid, [c["id"] for c in initial_items])
            self.status_message.emit(f"'{name}' 플레이리스트에 {added}권을 추가했습니다")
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
        added = self.db.add_to_playlist(pid, [c["id"] for c in items])
        self._rebuild_sidebar()
        pname = p["name"] if p else "플레이리스트"
        if added:
            self.status_message.emit(f"'{pname}'에 {added}권 추가")
        else:
            self.status_message.emit(f"선택한 권이 이미 '{pname}'에 있습니다")

    def _read_active_playlist(self):
        comics = self._active_playlist_comics()
        if comics:
            self.open_requested.emit(comics[0], False, comics)

    def _move_in_playlist(self, delta: int):
        if not self._active_playlist_id:
            return
        sel = self._selected()
        if not sel:
            return
        new_ids = self.db.move_playlist_items(self._active_playlist_id, [c["id"] for c in sel], delta)
        self._playlists[self._active_playlist_id]["item_ids"] = new_ids
        self.model.set_playlist_order(new_ids)

    def _remove_selected_from_playlist(self, items: list[dict] | None = None):
        if not self._active_playlist_id:
            return
        items = items or self._selected()
        if not items:
            return
        self.db.remove_from_playlist(self._active_playlist_id, [c["id"] for c in items])
        self._rebuild_sidebar()
        self.status_message.emit(f"플레이리스트에서 {len(items)}권을 제거했습니다")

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
        ans = QMessageBox.question(self, "플레이리스트 삭제", f"'{p['name']}' 플레이리스트를 삭제할까요?\n(실제 만화 파일은 지워지지 않습니다)")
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
            m.addAction("처음부터 읽기", lambda: (self._select_playlist(pid), self._read_active_playlist()))
            m.addSeparator()
            m.addAction("이름 바꾸기…", lambda: self.rename_playlist(pid))
            m.addAction("삭제", lambda: self.delete_playlist(pid))
            m.addSeparator()
        m.addAction("새 플레이리스트 만들기…", lambda: self.create_playlist())
        m.exec(self.pl_list.viewport().mapToGlobal(pos))

    def _context_menu(self, pos: QPoint):
        view = self.sender()
        c = self._comic_at(view.indexAt(pos))
        if not c:
            return
        sel = self._selected()
        targets = sel if any(x is c for x in sel) else [c]
        pl_ctx = self._open_context_list()
        m = QMenu(self)
        m.addAction("이어 읽기" if c["last_read"] else "읽기",
                    lambda: self.open_requested.emit(c, False, pl_ctx))
        if c["last_read"]:
            m.addAction("처음부터 읽기", lambda: self.open_requested.emit(c, True, pl_ctx))
        if len(targets) > 1:
            m.addAction(f"선택한 {len(targets)}권 새 탭으로 열기",
                        lambda: [self.open_background_requested.emit(x, pl_ctx) for x in targets])
        else:
            m.addAction("새 탭으로 열기 (백그라운드)",
                        lambda: self.open_background_requested.emit(c, pl_ctx))
        m.addSeparator()
        m.addAction("즐겨찾기 해제" if c["favorite"] else "★ 즐겨찾기 추가", lambda: self.toggle_favorite(c))
        m.addAction(f"태그 편집…  ({len(targets)}권)\tCtrl+T", lambda: self.edit_tags(targets))
        pl_menu = m.addMenu("플레이리스트에 추가")
        tids = {x["id"] for x in targets}
        for pid, p in self._playlists.items():
            in_all = tids.issubset(p["item_ids"])
            label = f"✓ {p['name']}" if in_all else p["name"]
            pl_menu.addAction(label, lambda _=False, _pid=pid: self._add_items_to_playlist(_pid, targets))
        if self._playlists:
            pl_menu.addSeparator()
        pl_menu.addAction("+ 새 플레이리스트에 추가…", lambda: self.create_playlist(targets))
        if self._active_playlist_id:
            m.addAction("위로 이동", lambda: self._move_in_playlist(-1))
            m.addAction("아래로 이동", lambda: self._move_in_playlist(+1))
            m.addAction("이 플레이리스트에서 제거", lambda: self._remove_selected_from_playlist(targets))
        if c["last_read"]:
            m.addAction("읽은 기록 지우기", lambda: self._reset_progress(c))
        m.addSeparator()
        m.addAction(f"작가/작품 정보 편집…  ({len(targets)}권)\tCtrl+E", lambda: self.edit_meta(targets))
        if c["work"]:
            m.addAction(f"'{c['work']}' 전체 보기", lambda: self._jump_group("work", c["work"]))
        if c["author"]:
            m.addAction(f"작가 '{c['author']}' 작품 보기", lambda: self._jump_group("author", c["author"]))
        m.addSeparator()
        target = c["path"] if c["kind"] == "folder" else os.path.dirname(c["path"])
        m.addAction("파일 위치 열기", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(target)))
        m.addAction(f"휴지통으로 삭제…  ({len(targets)}권)\tDel", lambda: self.trash_selected(targets))
        m.exec(view.viewport().mapToGlobal(pos))

    def _jump_group(self, mode, value):
        self.group_combo.setCurrentIndex(self.group_combo.findData(mode))
        if self.min2_btn.isChecked() and self._cached_groups.get(value, 0) < 2:
            self.min2_btn.setChecked(False)
        self._cur_side_key = ("group", value)
        self._restore_side_selection()

    def _reset_progress(self, c):
        self.db.reset_progress(c["id"])
        self.model.update(c["id"], last_page=0, last_read=None, read_count=0)
        if self.model.sort_key in ("read", "progress", "views"):
            self.model.resort()
        self._sidebar_timer.start()

    def on_progress(self, comic_id: int, page: int):
        self.model.update(comic_id, last_page=page, last_read=time.time())

    def on_read_count_changed(self, comic_id: int, count: int):
        self.model.update(comic_id, read_count=count)

    def refresh_counts(self):
        self._rebuild_sidebar()
        if self.model.sort_key in ("read", "progress", "views"):
            self.model.resort()

    def on_favorite_changed(self, comic_id: int, fav: bool):
        self.model.update(comic_id, favorite=int(fav))
        self._sidebar_timer.start()

    # ── 폴더 관리 ───────────────────────────────────
    def add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "만화가 들어 있는 폴더 선택")
        if path:
            covered = self.db.add_root(path)
            if covered:
                self.status_message.emit(f"이미 등록된 폴더 안에 있어요: {covered}")
                return
            self.roots_changed.emit()

    def _fill_roots_menu(self):
        self.roots_menu.clear()
        self.roots_menu.addAction("폴더 추가…", self.add_folder)
        self.roots_menu.addAction("중복 의심 만화 찾기…\tCtrl+Shift+D", self.find_duplicates)
        roots = self.db.roots()
        if roots:
            self.roots_menu.addSeparator()
            sub = self.roots_menu.addMenu("라이브러리에서 폴더 빼기")
            for r in roots:
                sub.addAction(r, lambda r=r: self._remove_root(r))

    def _remove_root(self, path):
        self.db.remove_root(path)
        self.reload()
        self.status_message.emit(f"라이브러리에서 뺐습니다: {path} (파일은 그대로)")

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        added = False
        for url in e.mimeData().urls():
            p = url.toLocalFile()
            if os.path.isdir(p):
                covered = self.db.add_root(p)
                if covered:
                    self.status_message.emit(f"이미 등록된 폴더 안에 있어요: {covered}")
                else:
                    added = True
        if added:
            self.roots_changed.emit()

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
        self.model.loader.shutdown()
