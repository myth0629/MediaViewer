"""태그 편집 다이얼로그 (만화·영상 공통, 단일/다중 선택 지원)."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import (QCompleter, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
                               QLayout, QLineEdit, QMenu, QMessageBox, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from . import theme
from .sources import natural_key


class FlowLayout(QLayout):
    """칩(태그 버튼)이 폭에 맞춰 자연스럽게 줄바꿈되는 레이아웃."""

    def __init__(self, parent=None, hspacing: int = 6, vspacing: int = 6):
        super().__init__(parent)
        self._items = []
        self._h = hspacing
        self._v = vspacing

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), dry_run=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, dry_run=False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect: QRect, dry_run: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = eff.x(), eff.y(), 0
        for item in self._items:
            sz = item.sizeHint()
            nxt_x = x + sz.width() + self._h
            if nxt_x - self._h > eff.right() and line_h > 0:
                x = eff.x()
                y += line_h + self._v
                nxt_x = x + sz.width() + self._h
                line_h = 0
            if not dry_run:
                item.setGeometry(QRect(QPoint(x, y), sz))
            x = nxt_x
            line_h = max(line_h, sz.height())
        return y + line_h - rect.y() + m.bottom()


class TagEditDialog(QDialog):
    def __init__(self, header: str, item_tags_list: list[list[str]], all_tags: list[str],
                 parent=None, on_delete_tag=None):
        super().__init__(parent)
        self.setWindowTitle("태그 편집")
        self.setMinimumSize(460, 340)
        theme.apply_dark_titlebar(self)
        self._on_delete_tag = on_delete_tag
        self.deleted_tags: list[str] = []

        n_items = len(item_tags_list)
        # 태그별 초기 상태 계산 (대소문자 무관 정규화, 표시 이름은 기존 이름 우선)
        canon: dict[str, str] = {}
        for t in all_tags:
            canon.setdefault(t.casefold(), t)
        counts: dict[str, int] = {}
        for tags in item_tags_list:
            seen_item = set()
            for t in tags:
                k = t.casefold()
                canon.setdefault(k, t)
                if k not in seen_item:
                    seen_item.add(k)
                    counts[k] = counts.get(k, 0) + 1

        self._initial: dict[str, str] = {}
        self._state: dict[str, str] = {}
        self._display: dict[str, str] = dict(canon)
        self._buttons: dict[str, QPushButton] = {}

        for k in sorted(canon, key=lambda x: natural_key(canon[x])):
            cnt = counts.get(k, 0)
            st = "all" if cnt == n_items and n_items > 0 else ("some" if cnt > 0 else "none")
            self._initial[k] = st
            self._state[k] = st

        head = QLabel(header)
        f = head.font()
        f.setBold(True)
        f.setPixelSize(14)
        head.setFont(f)

        # 새 태그 입력 줄
        input_row = QHBoxLayout()
        input_row.setSpacing(6)
        self.input = QLineEdit(placeholderText="새 태그 입력 (쉼표로 여러 개 추가 가능)…")
        comp = QCompleter(sorted(canon.values(), key=natural_key), self.input)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        self.input.setCompleter(comp)
        self.input.returnPressed.connect(self._add_from_input)
        add_btn = QPushButton("추가")
        add_btn.clicked.connect(self._add_from_input)
        input_row.addWidget(self.input, 1)
        input_row.addWidget(add_btn)

        # 태그 칩 영역
        self._chip_host = QWidget()
        self._chip_host.setStyleSheet("background: transparent;")
        self._flow = FlowLayout(self._chip_host, hspacing=7, vspacing=7)
        self._flow.setContentsMargins(10, 10, 10, 10)

        self._empty_lbl = QLabel("아직 등록된 태그가 없습니다. 위에서 새 태그를 추가해 보세요.")
        self._empty_lbl.setStyleSheet("color: #7c8494;")
        self._empty_lbl.setWordWrap(True)
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: #1b1f27; border: 1px solid #282d38; border-radius: 8px; }")
        scroll.setWidget(self._chip_host)

        for k in sorted(self._state, key=lambda x: natural_key(self._display[x])):
            self._create_chip(k)

        hint_text = "클릭해서 태그를 켜고 끌 수 있습니다."
        if n_items > 1:
            hint_text += "  점선 테두리는 일부 항목에만 적용된 태그입니다."
        if on_delete_tag is not None:
            hint_text += "  (태그 우클릭: 완전 삭제)"
        hint = QLabel(hint_text)
        hint.setStyleSheet("color: #8c94a3; font-size: 12px;")
        hint.setWordWrap(True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("적용")
        ok_btn.setProperty("primary", True)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("취소")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(10)
        lay.addWidget(head)
        lay.addLayout(input_row)
        lay.addWidget(scroll, 1)
        lay.addWidget(self._empty_lbl)
        lay.addWidget(hint)
        lay.addWidget(buttons)
        self._sync_empty()
        self.input.setFocus()

    def _sync_empty(self):
        self._empty_lbl.setVisible(not self._buttons)

    def _create_chip(self, key: str):
        btn = QPushButton()
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setProperty("tagChip", True)
        btn.clicked.connect(lambda _=False, k=key: self._toggle_chip(k))
        if self._on_delete_tag is not None:
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(lambda pos, k=key, b=btn: self._chip_menu(k, b, pos))
        self._buttons[key] = btn
        self._flow.addWidget(btn)
        self._refresh_chip(key)

    def _chip_menu(self, key: str, btn: QPushButton, pos: QPoint):
        name = self._display.get(key)
        if not name:
            return
        m = QMenu(self)
        m.addAction(f"'{name}' 태그 완전 삭제", lambda: self._delete_chip_tag(key))
        m.exec(btn.mapToGlobal(pos))

    def _delete_chip_tag(self, key: str):
        name = self._display.get(key)
        if not name:
            return
        ans = QMessageBox.question(
            self, "태그 삭제", f"'{name}' 태그를 라이브러리 전체에서 삭제할까요?"
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if self._on_delete_tag:
            self._on_delete_tag(name)
        self.deleted_tags.append(name)
        btn = self._buttons.pop(key, None)
        if btn is not None:
            self._flow.removeWidget(btn)
            btn.deleteLater()
        self._state.pop(key, None)
        self._initial.pop(key, None)
        self._display.pop(key, None)
        self._sync_empty()

    def _refresh_chip(self, key: str):
        btn = self._buttons[key]
        st = self._state[key]
        name = self._display[key]
        prefix = "• " if st == "all" else ("- " if st == "some" else "# ")
        btn.setText(prefix + name)
        btn.setProperty("chipState", st)
        btn.style().unpolish(btn)
        btn.style().polish(btn)

    def _toggle_chip(self, key: str):
        cur = self._state[key]
        self._state[key] = "none" if cur == "all" else "all"
        self._refresh_chip(key)

    def _add_from_input(self):
        raw = self.input.text().strip()
        if not raw:
            return
        for part in raw.split(","):
            name = part.strip().lstrip("#").strip()
            if not name:
                continue
            key = name.casefold()
            if key not in self._state:
                self._display[key] = name
                self._initial[key] = "none"
                self._state[key] = "all"
                self._create_chip(key)
            else:
                self._state[key] = "all"
                self._refresh_chip(key)
        self.input.clear()
        self._sync_empty()

    def _accept(self):
        # 입력창에 남아 있는 텍스트도 자동으로 반영
        if self.input.text().strip():
            self._add_from_input()
        self.accept()

    def result_diff(self) -> tuple[list[str], list[str]]:
        """(추가할 태그 이름 목록, 제거할 태그 이름 목록) 반환."""
        to_add, to_remove = [], []
        for k, st in self._state.items():
            init = self._initial.get(k, "none")
            if st == init:
                continue
            if st == "all":
                to_add.append(self._display[k])
            elif st == "none":
                to_remove.append(self._display[k])
        return to_add, to_remove
