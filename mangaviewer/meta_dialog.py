"""작가/작품 정보 일괄 편집 창: 직접 입력 / 파일 이름 규칙(미리보기) / 자동 분석으로 되돌리기."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QCompleter, QDialog,
                               QDialogButtonBox, QFormLayout, QHeaderView, QLabel, QLineEdit,
                               QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from . import theme
from .meta import apply_rule, compile_rule, parse_name

PRESETS = [
    "[{작가}] {작품} {권}",
    "{작품} {권} ({작가})",
    "{작품} - {작가} {권}",
    "{작가} - {작품} {권}",
    "({작가}) {작품} {권}",
    "{작품} ({작가}) {권}",
    "[{무시}] [{작가}] {작품} {권}",
    "{작품} {권}",
]


def _fmt_vol(v):
    return "" if v is None else f"{v:g}"


class MetaEditDialog(QDialog):
    def __init__(self, comics: list[dict], authors: list[str], works: list[str], parent=None):
        super().__init__(parent)
        self.comics = comics
        self.setWindowTitle("작가 / 작품 정보 편집")
        self.resize(820, 560)
        theme.apply_dark_titlebar(self)
        multi = len(comics) > 1
        self._preview_timer = QTimer(self, singleShot=True, interval=120)
        self._preview_timer.timeout.connect(self._preview)
        self._rule_results: list[dict | None] = []

        head = QLabel(f"선택한 {len(comics)}권" + (f" · {comics[0]['title']}" if not multi else ""))
        f = head.font(); f.setBold(True); head.setFont(f)

        self.tabs = QTabWidget()

        # ── 직접 입력 ──
        direct = QWidget()
        form = QFormLayout(direct)
        self.author = QLineEdit()
        self.work = QLineEdit()
        self.volume = QLineEdit()
        for edit, values in ((self.author, authors), (self.work, works)):
            comp = QCompleter(sorted(set(v for v in values if v)), edit)
            comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            comp.setFilterMode(Qt.MatchFlag.MatchContains)
            edit.setCompleter(comp)
        for edit, key in ((self.author, "author"), (self.work, "work")):
            vals = {c[key] for c in comics}
            if len(vals) == 1:
                edit.setText(vals.pop())
            else:
                edit.setPlaceholderText("(권마다 다름 · 비워 두면 그대로)")
        if multi:
            self.volume.setEnabled(False)
            self.volume.setPlaceholderText("여러 권 선택 시 권 번호는 그대로 둡니다 (규칙 탭에서 일괄 추출 가능)")
        else:
            self.volume.setText(_fmt_vol(comics[0].get("volume")))
        form.addRow("작가", self.author)
        form.addRow("작품", self.work)
        form.addRow("권", self.volume)
        tip = QLabel("작가 이름을 한 번 지정해 두면, 이후 스캔할 때 다른 파일 이름에서도 그 이름을 작가로 인식합니다.")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #9aa0a8;")
        form.addRow(tip)
        self.tabs.addTab(direct, "직접 입력")

        # ── 파일 이름 규칙 ──
        rule = QWidget()
        rl = QVBoxLayout(rule)
        self.rule = QComboBox()
        self.rule.setEditable(True)
        self.rule.addItems(PRESETS)
        self.rule.setCurrentText(self._guess_preset())
        self.rule.currentTextChanged.connect(lambda _: self._preview_timer.start())
        help_ = QLabel("{작가} {작품} {권} 자리에 들어간 글자를 뽑아냅니다. {무시} 또는 * 는 아무 글자. "
                       "띄어쓰기는 몇 칸이든 상관없습니다.")
        help_.setWordWrap(True)
        help_.setStyleSheet("color: #9aa0a8;")
        self.use_folder_work = QCheckBox("작품이 비면 폴더 이름 사용")
        self.use_folder_author = QCheckBox("작가가 비면 상위 폴더 이름 사용  (작가/작품/권 폴더 구조일 때)")
        for cb in (self.use_folder_work, self.use_folder_author):
            cb.toggled.connect(lambda _: self._preview_timer.start())
        self.use_folder_work.setChecked(True)
        self.match_label = QLabel()
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["파일 이름", "작가", "작품", "권"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, w in ((1, 150), (2, 190), (3, 50)):
            self.table.setColumnWidth(col, w)
        rl.addWidget(QLabel("규칙"))
        rl.addWidget(self.rule)
        rl.addWidget(help_)
        rl.addWidget(self.use_folder_work)
        rl.addWidget(self.use_folder_author)
        rl.addWidget(self.match_label)
        rl.addWidget(self.table, 1)
        self.tabs.addTab(rule, "파일 이름 규칙")

        # ── 자동 분석으로 되돌리기 ──
        auto = QWidget()
        al = QVBoxLayout(auto)
        lab = QLabel("선택한 권의 직접 지정 값을 지우고, ComicInfo.xml → 파일 이름 → 폴더 이름 순서의 "
                     "자동 분석 결과로 되돌립니다.\n'적용'을 누르면 실행됩니다.")
        lab.setWordWrap(True)
        al.addWidget(lab)
        al.addStretch()
        self.tabs.addTab(auto, "자동 분석으로 되돌리기")


        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("적용")
        ok_btn.setProperty("primary", True)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("취소")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(10)
        lay.addWidget(head)
        lay.addWidget(self.tabs, 1)
        lay.addWidget(buttons)
        if multi:
            self.tabs.setCurrentIndex(1)
        self._preview()

    @staticmethod
    def _stem(c):
        base = os.path.basename(os.path.normpath(c["path"]))
        return os.path.splitext(base)[0] if c["kind"] == "zip" else base

    def _guess_preset(self) -> str:
        """선택한 파일들에 가장 많이 들어맞는 기본 규칙을 고른다."""
        sample = [self._stem(c) for c in self.comics[:200]]
        best, best_n = PRESETS[0], -1
        for p in PRESETS:
            rx = compile_rule(p)
            n = sum(1 for s in sample if (r := apply_rule(rx, s)) and r["work"])
            if n > best_n:
                best, best_n = p, n
        return best

    def _folder_values(self, c):
        parent = os.path.dirname(os.path.normpath(c["path"]))
        work = parse_name(os.path.basename(parent))["work"] if parent != os.path.normpath(c["root"]) else ""
        grand = os.path.dirname(parent)
        author = os.path.basename(grand) if os.path.normpath(grand).startswith(os.path.normpath(c["root"])) \
            and os.path.normpath(grand) != os.path.normpath(c["root"]) else ""
        return work, author

    def _preview(self):
        rx = compile_rule(self.rule.currentText())
        results = []
        for c in self.comics:
            r = apply_rule(rx, self._stem(c)) if rx else None
            if r is not None:
                fw, fa = self._folder_values(c)
                if not r["work"] and self.use_folder_work.isChecked():
                    r["work"] = fw
                if not r["author"] and self.use_folder_author.isChecked():
                    r["author"] = fa
            results.append(r)
        self._rule_results = results
        n_ok = sum(r is not None for r in results)
        self.match_label.setText(
            f"{len(results)}권 중 <b>{n_ok}권</b> 일치" +
            (" · 일치하지 않는 권(회색)은 그대로 둡니다" if n_ok < len(results) else "") if rx else
            "규칙이 올바르지 않습니다")
        t = self.table
        t.setUpdatesEnabled(False)
        t.setRowCount(len(results))
        gray = QColor("#6b7078")
        for i, (c, r) in enumerate(zip(self.comics, results)):
            vals = [self._stem(c)] + ([r["author"], r["work"], _fmt_vol(r["volume"])] if r else
                                      [c["author"], c["work"], _fmt_vol(c.get("volume"))])
            for j, v in enumerate(vals):
                item = QTableWidgetItem(v)
                if r is None:
                    item.setForeground(gray)
                elif j and v:
                    item.setForeground(theme.ACCENT if j == 1 else theme.TEXT)
                t.setItem(i, j, item)
        t.setUpdatesEnabled(True)

    def result_action(self):
        """('manual', [(id, author, work, volume)]) 또는 ('auto', [id ...])."""
        tab = self.tabs.currentIndex()
        if tab == 2:
            return "auto", [c["id"] for c in self.comics]
        if tab == 1:
            items = [(c["id"], r["author"], r["work"], r["volume"] if r["volume"] is not None else c.get("volume"))
                     for c, r in zip(self.comics, self._rule_results) if r is not None]
            return "manual", items
        a, w = self.author.text().strip(), self.work.text().strip()
        items = []
        for c in self.comics:
            vol = c.get("volume")
            if len(self.comics) == 1:
                try:
                    vol = float(self.volume.text()) if self.volume.text().strip() else None
                except ValueError:
                    pass
            items.append((c["id"], a or c["author"] if len(self.comics) > 1 else a,
                          w or c["work"] if len(self.comics) > 1 else w, vol))
        return "manual", items
