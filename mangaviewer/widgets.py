"""여러 화면이 함께 쓰는 작은 위젯과 도우미: 말줄임 라벨, 세그먼트 버튼, 툴바 구분선, 표 열 표시 메뉴."""
from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (QAbstractButton, QFrame, QHBoxLayout, QLabel, QMenu, QSizePolicy,
                               QTableView)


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
