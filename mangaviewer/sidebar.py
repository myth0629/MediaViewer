"""만화·영상 탭이 함께 쓰는 왼쪽 사이드바.

위에서부터 기본 분류 / 플레이리스트 / 분류 목록(작품·작가·폴더·태그) / 하단 버튼(폴더 추가·업데이트·설정).
Ctrl+B 로 접으면 완전히 사라지지 않고 아이콘만 남은 좁은 줄이 되어 설정·업데이트에 계속 닿을 수 있다.
"""
from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMenu, QPushButton,
                               QSizePolicy, QSplitter, QToolButton, QVBoxLayout, QWidget)

from . import icons

RAIL_W = 48             # 접었을 때 폭
MIN_W, MAX_W = 185, 440
ROW_H = 28              # 모든 줄(분류·플레이리스트·하단 버튼) 공통 높이
SECTION_GAP = 6         # 섹션 사이·하단 구분선 위아래 공통 간격
MAX_PLAYLIST_ROWS = 5   # 이보다 많으면 플레이리스트 안에서 스크롤
FILTER_MIN_ITEMS = 15   # 분류 목록이 이보다 길 때만 필터 입력칸을 보여 준다

GROUP_ICONS = {"work": "folder", "author": "user", "folder": "folder", "tag": "tag"}


class SideButton(QAbstractButton):
    """사이드바 하단 버튼. 목록 줄(SidebarDelegate)과 같은 모양으로 그린다."""

    def __init__(self, text: str, icon_name: str, parent=None):
        super().__init__(parent)
        self.setText(text)
        self._icon = icon_name
        self._badge = False
        self._compact = False
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedHeight(ROW_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_compact(self, on: bool):
        self._compact = on
        self.update()

    def set_badge(self, on: bool):
        self._badge = on
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(RAIL_W - 8, ROW_H)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, ROW_H)

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pill = self.rect().adjusted(4, 1, -4, -1)
        hover = self.underMouse() and self.isEnabled()
        if hover or self.isDown():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#242934" if self.isDown() else "#1f242d"))
            p.drawRoundedRect(pill, 6, 6)
        if self.hasFocus():
            p.setPen(QPen(QColor(232, 163, 61, 150), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(pill, 6, 6)

        size = icons.SIDE_ICON_SIZE
        ix = pill.center().x() - size // 2 + 1 if self._compact else pill.left() + icons.SIDE_ICON_X
        iy = pill.top() + (pill.height() - size) // 2
        color = "#e8a33d" if self._badge else ("#c8ced8" if hover else "#8c94a3")
        icons.icon(self._icon, color, None, size).paint(p, QRect(ix, iy, size, size))

        if not self._compact:
            f = QFont(self.font())
            f.setPixelSize(12.5)
            if self._badge:
                f.setWeight(QFont.Weight.DemiBold)
            p.setFont(f)
            p.setPen(QColor("#f3bc65" if self._badge else "#d6dbe4"))
            tr = pill.adjusted(icons.SIDE_TEXT_X, 0, -20 if self._badge else -6, 0)
            p.drawText(tr, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       QFontMetrics(f).elidedText(self.text(), Qt.TextElideMode.ElideRight, tr.width()))
        if self._badge:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#e8a33d"))
            at = QPoint(ix + size + 1, iy + 1) if self._compact else QPoint(pill.right() - 11, pill.center().y() + 1)
            p.drawEllipse(at, 3, 3)


def _icon_btn(icon_name: str, tip: str) -> QToolButton:
    b = QToolButton(objectName="sideIconBtn")
    b.setIcon(icons.icon(icon_name, "#8c94a3", "#e8a33d", 14))
    b.setIconSize(QSize(14, 14))
    b.setToolTip(tip)
    b.setAccessibleName(tip)
    b.setFixedSize(24, 24)
    return b


class SidePanel(QWidget):
    item_selected = Signal(object)          # 선택한 줄의 키 ("cat"|"playlist"|…, 값)
    group_mode_changed = Signal()
    group_opts_changed = Signal()           # 정렬·단권 숨기기
    filter_changed = Signal()
    add_playlist_requested = Signal()
    playlist_menu_requested = Signal(QPoint)
    group_menu_requested = Signal(QPoint)
    add_folder_requested = Signal()
    update_requested = Signal()
    settings_requested = Signal()

    def __init__(self, group_modes: list[tuple[str, str, str]], group_mode: str, sort_count: bool,
                 sort_label: str, min2: bool | None = None, parent=None):
        """group_modes: (키, 메뉴 글자, 섹션 제목). min2 가 None 이면 '단권 숨기기'를 만들지 않는다."""
        super().__init__(parent, objectName="sidebarContainer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._collapsed = False
        self._titles = {k: title for k, _label, title in group_modes}

        # 1) 기본 분류
        self.nav_list = self._make_list()
        self.nav_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        # 2) 플레이리스트
        self.pl_list = self._make_list()
        self.pl_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.pl_list.customContextMenuRequested.connect(self.playlist_menu_requested)
        add_pl = _icon_btn("plus", "새 플레이리스트 만들기")
        add_pl.clicked.connect(self.add_playlist_requested)
        self._pl_section = self._section(self._head(QLabel("플레이리스트", objectName="sideSection"), add_pl),
                                         self.pl_list)

        # 3) 분류 목록: 기준·정렬은 제목 옆 메뉴 하나로
        self.group_menu = QMenu(self)
        self._mode_group = QActionGroup(self)
        self._mode_acts: dict[str, QAction] = {}
        for key, label, _title in group_modes:
            a = self.group_menu.addAction(label)
            a.setCheckable(True)
            a.setData(key)
            self._mode_group.addAction(a)
            self._mode_acts[key] = a
        self._mode_acts.get(group_mode, next(iter(self._mode_acts.values()))).setChecked(True)
        self._mode_group.triggered.connect(self._on_mode_triggered)
        self.group_menu.addSeparator()
        self.act_sort_count = self.group_menu.addAction(sort_label)
        self.act_sort_count.setCheckable(True)
        self.act_sort_count.setChecked(sort_count)
        self.act_sort_count.setToolTip("끄면 이름순")
        self.act_sort_count.toggled.connect(lambda _: self.group_opts_changed.emit())
        self.act_min2: QAction | None = None
        if min2 is not None:
            self.act_min2 = self.group_menu.addAction("단권 숨기기 (2권 이상만)")
            self.act_min2.setCheckable(True)
            self.act_min2.setChecked(min2)
            self.act_min2.toggled.connect(lambda _: self.group_opts_changed.emit())

        self.group_title = QLabel(objectName="sideSection")
        self.tune_btn = _icon_btn("tune", "분류 기준·정렬")
        self.tune_btn.clicked.connect(
            lambda: self.group_menu.exec(self.tune_btn.mapToGlobal(QPoint(0, self.tune_btn.height() + 2))))

        self.side_filter = QLineEdit(objectName="sideFilter")
        self.side_filter.setClearButtonEnabled(True)
        self._filter_timer = QTimer(self, singleShot=True, interval=120)
        self._filter_timer.timeout.connect(self.filter_changed)
        self.side_filter.textChanged.connect(lambda _: self._filter_timer.start())
        self._filter_wrap = QWidget()
        fl = QHBoxLayout(self._filter_wrap)
        fl.setContentsMargins(4, 0, 4, 2)
        fl.addWidget(self.side_filter)

        self.group_list = self._make_list()
        self.group_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.group_list.customContextMenuRequested.connect(self.group_menu_requested)

        self.singles_btn = QPushButton(objectName="sideFooterLink")
        self.singles_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.singles_btn.clicked.connect(lambda: self.act_min2.setChecked(False))
        self.singles_btn.hide()
        self._group_section = self._section(self._head(self.group_title, self.tune_btn), self._filter_wrap)
        self._group_section.layout().addWidget(self.group_list, 1)
        self._group_section.layout().addWidget(self.singles_btn)

        # 4) 하단 버튼
        self.roots_menu = QMenu(self)
        self.add_btn = SideButton("폴더 추가", "folder_plus")
        self.add_btn.setToolTip("라이브러리에 폴더 추가")
        self.add_btn.clicked.connect(self._on_add_clicked)
        self.add_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.add_btn.customContextMenuRequested.connect(lambda _: self._popup_roots())
        self.roots_btn = _icon_btn("more", "폴더 빼기·중복 찾기")
        self.roots_btn.clicked.connect(self._popup_roots)
        self.update_btn = SideButton("업데이트", "update")
        self.update_btn.setToolTip("GitHub에서 새 버전 확인 및 업데이트")
        self.update_btn.clicked.connect(self.update_requested)
        self.settings_btn = SideButton("설정", "settings")
        self.settings_btn.setToolTip("설정")
        self.settings_btn.clicked.connect(self.settings_requested)
        add_row = QHBoxLayout()
        add_row.setContentsMargins(0, 0, 0, 0)
        add_row.setSpacing(0)
        add_row.addWidget(self.add_btn, 1)
        add_row.addWidget(self.roots_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 8, 4, 6)
        lay.setSpacing(0)
        lay.addWidget(self.nav_list)
        lay.addSpacing(SECTION_GAP)
        lay.addWidget(self._pl_section)
        lay.addSpacing(SECTION_GAP)
        lay.addWidget(self._group_section, 1)
        self._rail_fill = QWidget()     # 접었을 때 하단 버튼을 바닥에 붙여 둔다
        self._rail_fill.hide()
        lay.addWidget(self._rail_fill, 1)
        lay.addSpacing(SECTION_GAP)
        lay.addWidget(QFrame(objectName="sideDivider"))
        lay.addSpacing(SECTION_GAP)
        lay.addLayout(add_row)
        lay.addWidget(self.update_btn)
        lay.addWidget(self.settings_btn)

        self.setMinimumWidth(MIN_W)
        self.setMaximumWidth(MAX_W)
        self._sync_group_head()

    # ── 만들기 도우미 ─────────────────────────────────
    def _make_list(self) -> QListWidget:
        lw = QListWidget(objectName="sidebar")
        lw.setMouseTracking(True)
        lw.setItemDelegate(icons.SidebarDelegate(lw, ROW_H))
        lw.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lw.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        lw.itemClicked.connect(lambda it: self._on_item_clicked(lw, it))
        return lw

    @staticmethod
    def _head(label: QLabel, btn: QToolButton) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(6, 0, 4, 2)
        h.setSpacing(4)
        h.addWidget(label)
        h.addStretch()
        h.addWidget(btn)
        return w

    @staticmethod
    def _section(*widgets: QWidget) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        for x in widgets:
            v.addWidget(x)
        return w

    # ── 분류 기준·정렬 ────────────────────────────────
    def group_mode(self) -> str:
        return self._mode_group.checkedAction().data()

    def set_group_mode(self, mode: str):
        if mode in self._mode_acts and mode != self.group_mode():
            self._mode_acts[mode].setChecked(True)
            self._on_mode_triggered()

    def _on_mode_triggered(self, *_):
        self.side_filter.blockSignals(True)
        self.side_filter.clear()
        self.side_filter.blockSignals(False)
        self._sync_group_head()
        self.group_mode_changed.emit()

    def _sync_group_head(self):
        mode = self.group_mode()
        self.group_title.setText(self._titles[mode])
        self.side_filter.setPlaceholderText(f"{self._titles[mode]} 찾기…")
        if self.act_min2 is not None:
            self.act_min2.setVisible(mode in ("work", "author"))

    def filter_text(self) -> str:
        return self.side_filter.text().strip().casefold()

    # ── 목록 채우기 ───────────────────────────────────
    @staticmethod
    def make_item(text: str, key: tuple, count: int, icon_name: str) -> QListWidgetItem:
        it = QListWidgetItem(text)
        it.setData(Qt.ItemDataRole.UserRole, key)
        it.setData(icons.COUNT_ROLE, count)
        it.setData(icons.ICON_ROLE, icon_name)
        return it

    @staticmethod
    def _fill(lw: QListWidget, items: Iterable[QListWidgetItem]):
        lw.setUpdatesEnabled(False)
        lw.clear()
        for it in items:
            lw.addItem(it)
        lw.setUpdatesEnabled(True)

    def set_nav(self, rows: list[tuple[str, str, int, str]]):
        """rows: (키, 이름, 개수, 아이콘)"""
        items = []
        for key, label, count, icon_name in rows:
            it = self.make_item(label, ("cat", key), count, icon_name)
            it.setToolTip(f"{label}  ·  {count:,}" if self._collapsed else "")
            items.append(it)
        self._fill(self.nav_list, items)
        self.nav_list.setFixedHeight(len(rows) * ROW_H + 6)

    def set_playlists(self, rows: list[tuple[int, str, int]]):
        """rows: (id, 이름, 개수)"""
        self._fill(self.pl_list, [self.make_item(name, ("playlist", pid), cnt, "playlist")
                                  for pid, name, cnt in rows])
        # 창이 낮으면 한 줄까지 줄어들어 스크롤된다 (창 최소 높이가 커지지 않도록)
        self.pl_list.setMinimumHeight(ROW_H + 6)
        self.pl_list.setMaximumHeight(max(1, min(MAX_PLAYLIST_ROWS, len(rows))) * ROW_H + 6)
        self.pl_list.setVisible(bool(rows))

    def set_groups(self, items: list[QListWidgetItem], hidden_singles: int = 0):
        self._fill(self.group_list, items)
        self._filter_wrap.setVisible(len(items) >= FILTER_MIN_ITEMS or bool(self.side_filter.text())
                                     or self.side_filter.hasFocus())
        self.singles_btn.setText(f"단권 {hidden_singles:,}개 숨김  ·  모두 보기")
        self.singles_btn.setVisible(hidden_singles > 0)

    # ── 선택 ─────────────────────────────────────────
    def _lists(self):
        return self.nav_list, self.pl_list, self.group_list

    def _on_item_clicked(self, src: QListWidget, item: QListWidgetItem):
        key = item.data(Qt.ItemDataRole.UserRole)
        for lw in self._lists():
            if lw is not src:
                lw.clearSelection()
                lw.setCurrentRow(-1)
        self.item_selected.emit(key)

    def select_key(self, key: tuple) -> bool:
        """key 에 해당하는 줄을 고른다 (신호 없음). 없으면 첫 분류를 고르고 False."""
        found = False
        for lw in self._lists():
            lw.blockSignals(True)
            lw.clearSelection()
            lw.setCurrentRow(-1)
            if not found:
                for i in range(lw.count()):
                    if lw.item(i).data(Qt.ItemDataRole.UserRole) == key:
                        lw.setCurrentRow(i)
                        found = True
                        break
            lw.blockSignals(False)
        if not found and self.nav_list.count():
            self.nav_list.setCurrentRow(0)
        return found

    # ── 하단 버튼 ─────────────────────────────────────
    def _on_add_clicked(self):
        # 접힌 상태에는 ⋯ 버튼이 없으므로 메뉴로 연다
        if self._collapsed:
            self._popup_roots()
        else:
            self.add_folder_requested.emit()

    def _popup_roots(self):
        # 화면 아래쪽 버튼이라 메뉴를 위로 연다 (aboutToShow 에서 항목을 채우므로 먼저 채워 크기를 잰다)
        self.roots_menu.aboutToShow.emit()
        top = self.add_btn.mapToGlobal(QPoint(4, 0))
        self.roots_menu.exec(QPoint(top.x(), top.y() - self.roots_menu.sizeHint().height() - 2))

    def set_update_available(self, tag: str):
        self.update_btn.setText(f"{tag} 업데이트")
        self.update_btn.setToolTip(f"새 버전 {tag} 을 사용할 수 있습니다")
        self.update_btn.set_badge(True)

    # ── 접기 ─────────────────────────────────────────
    def is_collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, on: bool, splitter: QSplitter, width: int):
        """접거나 펼치고, 이 패널이 첫 칸인 splitter 의 폭도 맞춘다 (width: 펼쳤을 때 폭)."""
        self._collapsed = on
        self._pl_section.setVisible(not on)
        self._group_section.setVisible(not on)
        self._rail_fill.setVisible(on)
        self.roots_btn.setVisible(not on)
        self.nav_list.itemDelegate().compact = on
        for i in range(self.nav_list.count()):
            it = self.nav_list.item(i)
            it.setToolTip(f"{it.text()}  ·  {it.data(icons.COUNT_ROLE):,}" if on else "")
        self.nav_list.viewport().update()
        for b in (self.add_btn, self.update_btn, self.settings_btn):
            b.set_compact(on)
        self.setMinimumWidth(RAIL_W if on else MIN_W)
        self.setMaximumWidth(RAIL_W if on else MAX_W)
        w = RAIL_W if on else max(MIN_W, min(MAX_W, width))
        splitter.setSizes([w, max(1, sum(splitter.sizes()) - w)])
