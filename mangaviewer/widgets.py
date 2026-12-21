"""여러 화면이 함께 쓰는 작은 위젯과 도우미: 말줄임 라벨, 세그먼트 버튼, 툴바 구분선, 표 열 표시 메뉴."""
from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QAbstractItemModel, Qt, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (QAbstractButton, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
                               QSizePolicy, QTableView, QVBoxLayout, QWidget)


class ElidedLabel(QLabel):
    """폭이 모자라면 끝을 …로 줄여 보여 주고, 전체 글자는 툴팁으로 보여 주는 한 줄 라벨."""

    def __init__(self, text: str = "", parent=None, mode=Qt.TextElideMode.ElideRight):
        super().__init__(parent)
        self._full = ""
        self._tip = ""
        self._mode = mode
        # 줄어든 폭에 맞춰 줄이도록 최소 폭을 0 으로 둔다 (Ignored 와 달리 레이아웃이 크기를 제대로 준다)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self.setText(text)

    def setText(self, text: str, tooltip: str | None = None):  # noqa: N802 (Qt 이름 유지)
        self._full = text or ""
        self._tip = tooltip if tooltip is not None else ""
        self._refresh()

    def text(self) -> str:  # noqa: D401
        return self._full

    def minimumSizeHint(self):  # noqa: N802
        hint = super().minimumSizeHint()
        hint.setWidth(0)
        return hint

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._refresh()

    def _refresh(self):
        shown = self.fontMetrics().elidedText(self._full, self._mode, max(0, self.width()))
        super().setText(shown)
        if self._tip:
            self.setToolTip(self._tip)
        else:
            self.setToolTip(self._full if shown != self._full else "")


class NoResultPage(QWidget):
    """등록된 항목은 있지만 지금 검색·분류에 맞는 것이 없을 때 목록 자리에 보여 주는 안내."""

    clear_requested = Signal()   # '검색어 지우기'

    def __init__(self, noun: str, parent=None):
        super().__init__(parent)
        self._noun = noun        # 조사까지 붙인 이름: "만화가", "영상이"
        self.title = QLabel(objectName="emptyTitle")
        self.msg = QLabel(objectName="empty")
        for lb in (self.title, self.msg):
            lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lb.setTextFormat(Qt.TextFormat.PlainText)   # 검색어의 <b> 등을 태그로 읽지 않도록
            lb.setWordWrap(True)
        self.clear_btn = QPushButton("검색어 지우기")
        self.clear_btn.setFixedWidth(180)
        self.clear_btn.clicked.connect(self.clear_requested)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        lay.addStretch()
        lay.addWidget(self.title)
        lay.addWidget(self.msg)
        lay.addSpacing(8)
        lay.addWidget(self.clear_btn, alignment=Qt.AlignmentFlag.AlignCenter)
        lay.addStretch()

    def describe(self, query: str, scoped: bool):
        """query: 검색어 (없으면 ''), scoped: '전체'가 아닌 분류·플레이리스트를 보는 중."""
        query = query.strip()
        if query:
            shown = query if len(query) <= 40 else query[:40] + "…"
            self.title.setText(f"'{shown}' 검색 결과가 없습니다")
            self.msg.setText("지금 고른 분류 안에서만 찾았습니다. 모두 찾으려면 왼쪽에서 '전체'를 고르세요."
                             if scoped else "다른 단어로 찾아보세요. 띄어 쓴 단어는 모두 들어 있는 것만 찾습니다.")
        else:
            self.title.setText(f"여기에 해당하는 {self._noun} 없습니다")
            self.msg.setText("왼쪽에서 다른 분류를 골라 보세요.")
        self.clear_btn.setVisible(bool(query))


def on_rows_changed(model: QAbstractItemModel, slot) -> QTimer:
    """행 수가 달라지면 slot 을 부른다. 필터가 한 번에 여러 번 알리므로 한 번으로 모은다."""
    timer = QTimer(model, singleShot=True, interval=0)
    timer.timeout.connect(slot)
    for sig in (model.rowsInserted, model.rowsRemoved, model.modelReset):
        sig.connect(lambda *_: timer.start())
    return timer


def bar_separator() -> QFrame:
    """툴바 안에서 버튼 묶음을 나누는 세로 1px 구분선."""
    sep = QFrame(objectName="barSep")
    sep.setFixedSize(1, 18)
    return sep


def segmented(buttons: Iterable[QAbstractButton]) -> QFrame:
    """버튼들을 붙여서 '셋 중 하나'로 보이는 세그먼트 컨트롤로 묶는다 (모양은 theme 의 QFrame#segmented)."""
    buttons = list(buttons)
    box = QFrame(objectName="segmented")
    lay = QHBoxLayout(box)
    lay.setContentsMargins(2, 2, 2, 2)
    lay.setSpacing(2)
    for b in buttons:
        b.setProperty("segment", True)
        lay.addWidget(b)
    return box


def install_column_menu(table: QTableView, settings, key: str, default_hidden: Iterable[int],
                        locked: Iterable[int] = ()) -> None:
    """표 머리글 오른쪽 클릭으로 열을 켜고 끄는 메뉴를 붙이고, 숨긴 열을 settings.extra[key] 에 저장한다.

    저장 형식은 열 번호가 아닌 머리글 이름 목록이라, 열 순서가 바뀌어도 설정이 엉뚱한 열로 가지 않는다.
    """
    model = table.model()
    header = table.horizontalHeader()
    locked = set(locked)

    def name(col: int) -> str:
        return str(model.headerData(col, Qt.Orientation.Horizontal) or "")

    saved = settings.extra.get(key)
    if isinstance(saved, list):
        hidden_names = set(saved)
        hidden = {c for c in range(model.columnCount()) if name(c) in hidden_names}
    else:
        hidden = set(default_hidden)
    for col in range(model.columnCount()):
        table.setColumnHidden(col, col in hidden and col not in locked)

    def save():
        settings.extra[key] = [name(c) for c in range(model.columnCount()) if table.isColumnHidden(c)]
        settings.save()

    def reset():
        for col in range(model.columnCount()):
            table.setColumnHidden(col, col in set(default_hidden) and col not in locked)
        save()

    def show_menu(pos):
        menu = QMenu(table)
        title = QAction("표시할 열", menu)
        title.setEnabled(False)
        menu.addAction(title)
        for col in range(model.columnCount()):
            label = name(col)
            if col in locked or not label:
                continue
            act = QAction(label, menu, checkable=True)
            act.setChecked(not table.isColumnHidden(col))
            act.toggled.connect(lambda on, c=col: (table.setColumnHidden(c, not on), save()))
            menu.addAction(act)
        menu.addSeparator()
        menu.addAction("기본 열로 되돌리기", reset)
        menu.exec(header.mapToGlobal(pos))

    header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    header.customContextMenuRequested.connect(show_menu)
    header.setToolTip("오른쪽 클릭: 표시할 열 고르기")
