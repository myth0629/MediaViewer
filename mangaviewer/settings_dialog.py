import os

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QSpinBox, QVBoxLayout)

from . import __version__, theme
from .updater import is_frozen
from .videotools import find_potplayer


class SettingsDialog(QDialog):
    update_requested = Signal()
    help_requested = Signal()

    def __init__(self, settings, status: str, qualities: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("설정")
        self.setMinimumWidth(480)
        theme.apply_dark_titlebar(self)
        s = settings

        up = QGroupBox("업스케일")
        f = QFormLayout(up)
        self.enabled = QCheckBox("표시 크기보다 작은 페이지를 AI 로 업스케일")
        self.enabled.setChecked(s.upscale_enabled)
        f.addRow(self.enabled)
        self.backend = QComboBox()
        for key, label in (("auto", "자동 (RTX VSR → 안 되면 Lanczos)"), ("vsr", "RTX VSR"),
                           ("lanczos", "Lanczos (GPU 없이)")):
            self.backend.addItem(label, key)
        self.backend.setCurrentIndex(max(0, self.backend.findData(s.upscale_backend)))
        f.addRow("방식", self.backend)
        self.quality = QComboBox()
        self.quality.addItem("자동", "")
        for q in qualities:
            self.quality.addItem(q, q)
        self.quality.setCurrentIndex(max(0, self.quality.findData(s.vsr_quality)))
        self.quality.setEnabled(bool(qualities))
        f.addRow("VSR 품질", self.quality)
        self.strength = QDoubleSpinBox(minimum=0.0, maximum=1.0, singleStep=0.1, value=s.vsr_strength)
        f.addRow("VSR 강도", self.strength)
        self.max_up = QDoubleSpinBox(minimum=1.1, maximum=8.0, singleStep=0.5, value=s.max_upscale)
        self.max_up.setSuffix(" 배까지")
        f.addRow("최대 배율", self.max_up)
        st = QLabel(status)
        st.setWordWrap(True)
        st.setStyleSheet("color: #9aa0a8;")
        f.addRow("현재 상태", st)

        rd = QGroupBox("리더 기본값")
        g = QFormLayout(rd)
        self.cover = QCheckBox("양면 보기에서 첫 쪽(표지)은 혼자 표시")
        self.cover.setChecked(s.cover_alone)
        g.addRow(self.cover)
        self.webtoon_w = QSpinBox(minimum=300, maximum=3000, singleStep=50, value=s.webtoon_width)
        self.webtoon_w.setSuffix(" px")
        g.addRow("웹툰 모드 폭", self.webtoon_w)
        self.prefetch = QSpinBox(minimum=0, maximum=6, value=s.prefetch)
        self.prefetch.setSuffix(" 화면")
        g.addRow("미리 읽기", self.prefetch)

        vd = QGroupBox("영상")
        h = QFormLayout(vd)
        row = QHBoxLayout()
        self.player = QLineEdit(s.video_player)
        detected = find_potplayer()
        self.player.setPlaceholderText(f"자동: {detected}" if detected else "자동: 팟플레이어 → 없으면 윈도우 기본 프로그램")
        browse = QPushButton("찾아보기…")
        browse.clicked.connect(self._browse_player)
        row.addWidget(self.player, 1)
        row.addWidget(browse)
        h.addRow("재생 프로그램", row)
        hint = QLabel("비워 두면 팟플레이어를 자동으로 찾습니다. VLC·MPC 등 다른 플레이어 exe 를 지정해도 됩니다.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #9aa0a8;")
        h.addRow(hint)

        info = QGroupBox("정보 및 업데이트")
        u = QFormLayout(info)
        ver_row = QHBoxLayout()
        mode = "설치 버전" if is_frozen() else "소스 실행"
        ver_row.addWidget(QLabel(f"v{__version__} ({mode})"), 1)
        check_btn = QPushButton("업데이트 확인…")
        check_btn.clicked.connect(self.update_requested.emit)
        help_btn = QPushButton("단축키 안내 (F1)")
        help_btn.clicked.connect(self.help_requested.emit)
        ver_row.addWidget(help_btn)
        ver_row.addWidget(check_btn)
        u.addRow("현재 버전", ver_row)
        self.check_updates = QCheckBox("시작할 때 새 버전 자동 확인")
        self.check_updates.setChecked(s.check_updates_on_start)
        u.addRow(self.check_updates)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("저장")
        ok_btn.setProperty("primary", True)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("취소")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(10)
        lay.addWidget(up)
        lay.addWidget(rd)
        lay.addWidget(vd)
        lay.addWidget(info)
        lay.addSpacing(4)
        lay.addWidget(buttons)

    def _browse_player(self):
        start = os.path.dirname(self.player.text()) or os.environ.get("ProgramFiles", "")
        path, _ = QFileDialog.getOpenFileName(self, "재생 프로그램 선택", start, "프로그램 (*.exe);;모든 파일 (*)")
        if path:
            self.player.setText(path)

    def apply(self, s) -> bool:
        """설정을 반영하고, 업스케일러를 다시 만들어야 하면 True."""
        before = (s.upscale_backend, s.vsr_quality, s.vsr_strength)
        s.upscale_enabled = self.enabled.isChecked()
        s.upscale_backend = self.backend.currentData()
        s.vsr_quality = self.quality.currentData()
        s.vsr_strength = self.strength.value()
        s.max_upscale = self.max_up.value()
        s.cover_alone = self.cover.isChecked()
        s.webtoon_width = self.webtoon_w.value()
        s.prefetch = self.prefetch.value()
        s.video_player = self.player.text().strip().strip('"')
        s.check_updates_on_start = self.check_updates.isChecked()
        return before != (s.upscale_backend, s.vsr_quality, s.vsr_strength)
