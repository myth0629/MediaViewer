"""단축키 안내 치트시트 (F1 또는 ?)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from . import theme

SECTIONS: list[tuple[str, list[tuple[str, str]]]] = [
    ("서재 · 영상 공통", [
        ("Ctrl + F", "제목 · 작가 · 작품 · 태그 검색"),
        ("Ctrl + B", "왼쪽 사이드바 펼치기 / 접기 (접으면 아이콘만 표시)"),
        ("Ctrl + R", "현재 목록에서 랜덤으로 열기 / 재생"),
        ("Ctrl + D", "즐겨찾기 켜기 / 끄기"),
        ("Ctrl + T", "선택 항목 태그 편집"),
        ("Ctrl + E", "선택 만화 작가 / 작품 일괄 편집"),
        ("Ctrl + Shift + D", "중복 의심 파일 찾기"),
        ("Delete", "선택 항목 휴지통으로 삭제"),
        ("Ctrl + 휠", "표지 / 썸네일 크기 조절"),
        ("가운데 클릭", "만화를 백그라운드 새 탭으로 열기"),
    ]),
    ("브라우저 멀티 탭", [
        ("Ctrl + Tab", "다음 탭으로 전환"),
        ("Ctrl + Shift + Tab", "이전 탭으로 전환"),
        ("Ctrl + 1 ~ 9", "해당 번호 탭으로 바로 이동"),
        ("Ctrl + W", "현재 만화 · 영상 탭 닫기"),
        ("탭 가운데 클릭", "해당 탭 닫기"),
    ]),
    ("내장 영상 플레이어 (libmpv)", [
        ("Space / K", "재생 / 일시정지"),
        ("← / → (Shift + ←/→)", "5초 / 30초 앞·뒤 탐색"),
        (", / .", "한 프레임 뒤 / 앞 (일시정지 시)"),
        ("↑ / ↓ · 마우스 휠", "볼륨 조절 (Shift+휠: 5초 탐색)"),
        ("M", "음소거 토글"),
        ("U", "NVIDIA RTX VSR 켜기 / 끄기"),
        ("Z / X / C · - / 0 / +", "재생 배속 느리게 / 1× / 빠르게"),
        ("L / R", "한 영상 반복 / 랜덤 다음 영상"),
        ("[ / ] · 마우스 사이드", "이전 / 다음 영상"),
        ("Enter / F11 / 더블클릭", "전체 화면 전환"),
        ("Tab / 가운데 클릭", "상·하단 바 숨기기 / 보이기"),
        ("Esc", "전체 화면 해제 → 영상 탭으로 이동"),
    ]),
    ("만화 리더", [
        ("← / → · 좌우 클릭", "쪽 넘김 (읽기 방향 설정 따름)"),
        ("Space / Shift+Space", "아래로 스크롤 → 끝이면 다음 쪽 / 위로"),
        ("1 / 2 / 3", "단면 / 양면 / 웹툰 모드 전환"),
        ("D / F", "넘김 방향 전환 / 맞춤 방식 순환"),
        ("+ / - / 0", "확대 / 축소 / 원래 크기"),
        ("U", "AI 업스케일 켜기 / 끄기"),
        ("B / Shift + B", "현재 쪽 북마크 토글 / 북마크 목록"),
        ("G", "쪽 번호로 바로 이동"),
        ("T", "모든 페이지 미리보기 사이드바 토글"),
        ("P · , / .", "슬라이드쇼 시작·멈춤 · 간격 1초 조절"),
        ("R", "랜덤 권 넘기기 (셔플) 켜기 / 끄기"),
        ("[ / ] · 마우스 사이드", "이전 권 / 다음 권 (랜덤·플레이리스트 지원)"),
        ("S", "즐겨찾기 토글"),
        ("Enter / F11 / 더블클릭", "전체 화면 전환"),
        ("Tab / 가운데 클릭", "상·하단 바 숨기기 / 보이기"),
        ("Esc", "전체 화면 해제 → 서재 탭으로 이동"),
    ]),
]


class HelpDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("단축키 안내")
        self.resize(840, 640)
        theme.apply_dark_titlebar(self)

        title = QLabel("MediaViewer 단축키")
        tf = title.font(); tf.setBold(True); tf.setPixelSize(15); title.setFont(tf)
        sub = QLabel("언제든 F1 또는 ? 키로 이 창을 다시 열 수 있습니다.")
        sub.setStyleSheet("color: #8c94a3; font-size: 12px;")

        content = QWidget()
        content.setStyleSheet("background: transparent;")
        cols = QHBoxLayout(content)
        cols.setContentsMargins(2, 2, 2, 2)
        cols.setSpacing(12)

        left_col = QVBoxLayout()
        left_col.setSpacing(12)
        left_col.addWidget(self._make_card(*SECTIONS[0]))
        left_col.addWidget(self._make_card(*SECTIONS[1]))
        left_col.addStretch()

        right_col = QVBoxLayout()
        right_col.setSpacing(12)
        right_col.addWidget(self._make_card(*SECTIONS[3]))
        right_col.addWidget(self._make_card(*SECTIONS[2]))
        right_col.addStretch()

        cols.addLayout(left_col, 1)
        cols.addLayout(right_col, 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.setWidget(content)

        close_btn = QPushButton("닫기")
        close_btn.setProperty("primary", True)
        close_btn.clicked.connect(self.accept)
        foot = QHBoxLayout()
        foot.addStretch()
        foot.addWidget(close_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addWidget(scroll, 1)
        lay.addLayout(foot)

    @staticmethod
    def _make_card(heading: str, rows: list[tuple[str, str]]) -> QFrame:
        card = QFrame()
        card.setStyleSheet(
            "QFrame { background: #1b1f27; border: 1px solid #282d38; border-radius: 10px; }"
            "QLabel { border: none; background: transparent; }"
        )
        vl = QVBoxLayout(card)
        vl.setContentsMargins(14, 12, 14, 12)
        vl.setSpacing(8)
        h = QLabel(heading)
        hf = h.font(); hf.setBold(True); hf.setPixelSize(13); h.setFont(hf)
        h.setStyleSheet("color: #f2b75c;")
        vl.addWidget(h)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        for r, (key, desc) in enumerate(rows):
            kbd = QLabel(key)
            kbd.setAlignment(Qt.AlignmentFlag.AlignCenter)
            kbd.setStyleSheet(
                "background: #242934; color: #eceef2; border: 1px solid #343b4a; "
                "border-radius: 5px; padding: 2px 7px; font-size: 11.5px; font-weight: 600;"
            )
            lbl = QLabel(desc)
            lbl.setStyleSheet("color: #c9cfd9; font-size: 12.5px;")
            lbl.setWordWrap(True)
            grid.addWidget(kbd, r, 0, Qt.AlignmentFlag.AlignLeft)
            grid.addWidget(lbl, r, 1)
        grid.setColumnStretch(1, 1)
        vl.addLayout(grid)
        return card
