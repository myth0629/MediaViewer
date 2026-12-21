"""휴지통 이동(Windows SHFileOperationW) 및 중복 의심 파일 찾기 다이얼로그."""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from . import theme


# ── 휴지통으로 안전 삭제 ─────────────────────────────────
def move_to_trash(path: str) -> None:
    """파일 또는 폴더를 OS 휴지통으로 보낸다 (복원 가능)."""
    abs_path = os.path.abspath(os.path.normpath(path))
    if not os.path.exists(abs_path):
        return
    if sys.platform == "win32":
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", wintypes.UINT),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", wintypes.WORD),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", wintypes.LPVOID),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        FO_DELETE = 3
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400
        FOF_WANTNUKEWARNING = 0x4000   # 휴지통을 못 쓰는 위치(네트워크 드라이브·용량 초과)면 영구 삭제 전에 경고

        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = abs_path + "\0\0"
        # FOF_NOCONFIRMATION 만 있으면 휴지통을 못 쓰는 파일은 묻지 않고 영구 삭제된다.
        # FOF_WANTNUKEWARNING 을 함께 주면 그 경우에만 Windows 가 확인 창을 띄운다.
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if op.fAnyOperationsAborted:
            raise OSError("삭제를 취소했습니다")
        if res != 0:
            raise OSError(f"휴지통 이동 실패 (오류 코드 {res})")
        return

    # macOS / Linux 대체 경로
    trash_dir = Path.home() / (".Trash" if sys.platform == "darwin" else ".local/share/Trash/files")
    trash_dir.mkdir(parents=True, exist_ok=True)
    base = os.path.basename(abs_path)
    dst = trash_dir / base
    stem, ext = os.path.splitext(base)
    i = 1
    while dst.exists():
        dst = trash_dir / f"{stem} ({i}){ext}"
        i += 1
    shutil.move(abs_path, str(dst))


# ── 중복 의심 파일 탐색 ──────────────────────────────────
_BRACKET_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)|【[^】]*】|（[^）]*）|〔[^〕]*〕")
_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)
# 괄호 안이 화·권·연도 같은 번호뿐이면 그 번호는 남긴다: "[01]" "(2019)" "(제3권)" "[ep 12]"
_NUMBER_ONLY_RE = re.compile(
    r"^\s*(?:#|ep\.?|e|vol\.?|v|제)?\s*(\d+(?:\.\d+)?)\s*(?:화|권|편|기|회|부|話|巻)?\s*$",
    re.IGNORECASE,
)


def _strip_bracket(m: re.Match) -> str:
    inner = m.group(0)[1:-1]
    num = _NUMBER_ONLY_RE.match(inner)
    return f" {num.group(1)} " if num else " "


def _compact_title(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").casefold()
    # 괄호를 통째로 지우면 "Show [01]" 과 "Show [02]" 가 같은 제목이 되므로 번호는 남긴다
    stripped = _BRACKET_RE.sub(_strip_bracket, s)
    compact = _NON_WORD_RE.sub("", stripped)
    return compact if len(compact) >= 2 else _NON_WORD_RE.sub("", s)


def find_comic_duplicates(comics: list[dict]) -> list[tuple[str, list[dict]]]:
    """제목·작품+권 유사성 기준으로 중복 의심 만화 그룹을 찾는다."""
    buckets: dict[tuple, list[dict]] = {}
    labels: dict[tuple, str] = {}
    for c in comics:
        work = (c.get("work") or "").strip()
        vol = c.get("volume")
        if work and vol is not None:
            key = ("wv", _compact_title(work), float(vol))
            label = f"{work} {vol:g}권"
        else:
            norm = _compact_title(work or c["title"])
            if not norm:
                continue
            key = ("t", norm)
            label = work or c["title"]
        buckets.setdefault(key, []).append(c)
        labels.setdefault(key, label)

    groups = [(labels[k], items) for k, items in buckets.items() if len(items) > 1]
    groups.sort(key=lambda g: (-len(g[1]), g[0].casefold()))
    return groups


def find_video_duplicates(videos: list[dict]) -> list[tuple[str, list[dict]]]:
    """정규화 제목 또는 동일한 파일 크기+길이 기준으로 중복 의심 영상 그룹을 찾는다."""
    # Union-Find 로 제목 중복과 크기+길이 중복을 깔끔하게 합친다
    n = len(videos)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_title: dict[str, int] = {}
    by_size: dict[tuple[int, int], int] = {}
    for i, v in enumerate(videos):
        tk = _compact_title(v["title"])
        if tk:
            if tk in by_title:
                union(by_title[tk], i)
            else:
                by_title[tk] = i
        sz = int(v.get("size") or 0)
        dur = int(round(v.get("duration") or 0))
        if sz >= 1_048_576:
            sk = (sz, dur)
            if sk in by_size:
                union(by_size[sk], i)
            else:
                by_size[sk] = i

    grouped: dict[int, list[dict]] = {}
    for i, v in enumerate(videos):
        grouped.setdefault(find(i), []).append(v)

    groups = [(items[0]["title"], items) for items in grouped.values() if len(items) > 1]
    groups.sort(key=lambda g: (-len(g[1]), g[0].casefold()))
    return groups


def _fmt_size(b: int) -> str:
    if b <= 0:
        return ""
    if b >= 1 << 30:
        return f"{b / (1 << 30):.1f}GB"
    if b >= 1 << 20:
        return f"{b / (1 << 20):.0f}MB"
    return f"{b / 1024:.0f}KB"


def _fmt_date(ts: float) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _file_size_fast(item: dict, kind: str) -> int:
    if kind == "video":
        return int(item.get("size") or 0)
    if item.get("kind") == "zip":
        try:
            return os.path.getsize(item["path"])
        except OSError:
            return 0
    return 0


def _keep_score(item: dict, kind: str) -> tuple:
    """자동 선택 시 남길(유지할) 항목 우선순위 점수 (높을수록 유지)."""
    if kind == "comic":
        return (
            1 if item.get("favorite") else 0,
            1 if item.get("last_read") else 0,
            int(item.get("page_count") or 0),
            _file_size_fast(item, kind),
            float(item.get("mtime") or 0),
        )
    return (
        1 if item.get("favorite") else 0,
        int(item.get("play_count") or 0),
        int(item.get("height") or 0),
        int(item.get("size") or 0),
        float(item.get("mtime") or 0),
    )


# ── 중복 파일 정리 다이얼로그 ────────────────────────────
class DuplicatesDialog(QDialog):
    def __init__(self, kind: str, items: list[dict], on_trash_paths, parent=None, on_before_trash=None):
        super().__init__(parent)
        self.kind = kind
        self._on_trash_paths = on_trash_paths
        self._on_before_trash = on_before_trash
        self.deleted_paths: list[str] = []
        unit = "권" if kind == "comic" else "개"
        self.setWindowTitle(f"중복 의심 {'만화' if kind == 'comic' else '영상'} 찾기")
        self.resize(860, 560)
        theme.apply_dark_titlebar(self)

        groups = find_comic_duplicates(items) if kind == "comic" else find_video_duplicates(items)
        total_dups = sum(len(g[1]) for g in groups)

        self.summary = QLabel(
            f"중복 의심 <b>{len(groups)}그룹</b> (총 {total_dups}{unit}) — "
            "체크한 항목을 Windows 휴지통으로 보냅니다. 더블클릭하면 파일 위치를 엽니다."
            if groups else "중복으로 의심되는 항목이 없습니다."
        )
        self.summary.setWordWrap(True)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["제목", "정보", "수정일", "경로"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(True)
        self.tree.itemDoubleClicked.connect(self._open_item_location)
        hh = self.tree.header()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(0, 280)
        self.tree.setColumnWidth(1, 145)
        self.tree.setColumnWidth(2, 92)

        self._populate(groups)

        auto_btn = QPushButton("자동 선택 (그룹당 1개 남기기)")
        auto_btn.setToolTip("즐겨찾기·읽은 기록·해상도/페이지 수가 높은 1개만 남기고 나머지를 자동 체크합니다")
        auto_btn.setEnabled(bool(groups))
        auto_btn.clicked.connect(self._auto_select)

        clear_btn = QPushButton("선택 해제")
        clear_btn.setEnabled(bool(groups))
        clear_btn.clicked.connect(self._clear_checks)

        self.del_btn = QPushButton("선택 항목 휴지통으로 삭제")
        self.del_btn.setProperty("primary", True)
        self.del_btn.setEnabled(bool(groups))
        self.del_btn.clicked.connect(self._delete_checked)

        close_btn = QPushButton("닫기")
        close_btn.clicked.connect(self.accept)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        btn_row.addWidget(auto_btn)
        btn_row.addWidget(clear_btn)
        btn_row.addStretch()
        btn_row.addWidget(self.del_btn)
        btn_row.addWidget(close_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(10)
        lay.addWidget(self.summary)
        lay.addWidget(self.tree, 1)
        lay.addLayout(btn_row)

    def _populate(self, groups: list[tuple[str, list[dict]]]):
        self.tree.clear()
        for label, items in groups:
            top = QTreeWidgetItem([f"{label}  ({len(items)}개)", "", "", ""])
            f = top.font(0); f.setBold(True); top.setFont(0, f)
            top.setForeground(0, theme.ACCENT)
            top.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.tree.addTopLevelItem(top)
            ordered = sorted(items, key=lambda x: _keep_score(x, self.kind), reverse=True)
            for it in ordered:
                if self.kind == "comic":
                    parts = [f"{it['page_count']}쪽"]
                    sz = _file_size_fast(it, "comic")
                    if sz:
                        parts.append(_fmt_size(sz))
                    if it.get("last_read"):
                        parts.append("읽음")
                    if it.get("favorite"):
                        parts.append("★")
                else:
                    parts = []
                    if it.get("height"):
                        parts.append(f"{min(it['width'], it['height'])}p")
                    if it.get("size"):
                        parts.append(_fmt_size(it["size"]))
                    if it.get("play_count"):
                        parts.append("봄")
                    if it.get("favorite"):
                        parts.append("★")
                child = QTreeWidgetItem([
                    it["title"], " · ".join(parts), _fmt_date(it.get("mtime") or 0), it["path"]
                ])
                child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                child.setCheckState(0, Qt.CheckState.Unchecked)
                child.setData(0, Qt.ItemDataRole.UserRole, it)
                child.setForeground(1, theme.SUBTEXT)
                child.setForeground(2, theme.SUBTEXT)
                child.setForeground(3, QColor("#747c8a"))
                top.addChild(child)
            top.setExpanded(True)

    def _auto_select(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                # 첫 번째 항목이 최고 점수(남길 항목), 나머지를 체크
                top.child(j).setCheckState(0, Qt.CheckState.Unchecked if j == 0 else Qt.CheckState.Checked)

    def _clear_checks(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                top.child(j).setCheckState(0, Qt.CheckState.Unchecked)

    def _open_item_location(self, item: QTreeWidgetItem, _col: int):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        p = data["path"]
        target = p if os.path.isdir(p) else os.path.dirname(p)
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _delete_checked(self):
        checked: list[tuple[QTreeWidgetItem, dict]] = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                ch = top.child(j)
                if ch.checkState(0) == Qt.CheckState.Checked:
                    checked.append((ch, ch.data(0, Qt.ItemDataRole.UserRole)))
        if not checked:
            QMessageBox.information(self, "안내", "삭제할 항목을 먼저 체크하세요.")
            return
        # 한 그룹을 전부 체크하면 사본이 하나도 남지 않는다
        all_checked = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            n = top.childCount()
            if n and all(top.child(j).checkState(0) == Qt.CheckState.Checked for j in range(n)):
                all_checked.append(top.text(0))
        if all_checked:
            names = "\n".join(f"· {t}" for t in all_checked[:5])
            more = f"\n외 {len(all_checked) - 5}개" if len(all_checked) > 5 else ""
            ans = QMessageBox.warning(
                self,
                "모두 삭제 확인",
                f"아래 그룹은 모든 항목이 체크되어 하나도 남지 않습니다.\n{names}{more}\n\n그래도 진행할까요?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        ans = QMessageBox.question(
            self,
            "휴지통으로 삭제",
            f"체크한 {len(checked)}개 항목을 휴지통으로 보낼까요?\n(휴지통에서 복원할 수 있습니다)",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if self._on_before_trash:
            self._on_before_trash([data for _, data in checked])
        ok_paths: list[str] = []
        failed: list[str] = []
        for ch, data in checked:
            try:
                move_to_trash(data["path"])
                ok_paths.append(data["path"])
                parent = ch.parent()
                if parent:
                    parent.removeChild(ch)
            except OSError as e:
                failed.append(f"{data['title']}: {e}")
        # 1개 이하로 줄어든 그룹은 목록에서 정리
        for i in range(self.tree.topLevelItemCount() - 1, -1, -1):
            if self.tree.topLevelItem(i).childCount() <= 1:
                self.tree.takeTopLevelItem(i)
        if ok_paths:
            self.deleted_paths.extend(ok_paths)
            self._on_trash_paths(ok_paths)
        if failed:
            QMessageBox.warning(self, "일부 삭제 실패", "\n".join(failed[:5]))
        rem = self.tree.topLevelItemCount()
        self.summary.setText(
            f"{len(ok_paths)}개를 휴지통으로 보냈습니다. 남은 중복 의심 그룹: <b>{rem}개</b>"
            if rem else f"{len(ok_paths)}개를 휴지통으로 보냈습니다. 남은 중복 의심 항목이 없습니다."
        )
