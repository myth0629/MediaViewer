import os

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QSpinBox, QVBoxLayout)

from . import __version__, theme
from .updater import is_frozen
from .videotools import find_potplayer
from .vsr_runtime import is_vsr_env_installed


class SettingsDialog(QDialog):
    update_requested = Signal()
    help_requested = Signal()
    vsr_install_requested = Signal()
    vsr_remove_requested = Signal()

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
        self.enhance_all = QCheckBox("원본·축소 페이지에도 RTX VSR 화질 보정 적용 (노이즈 제거·선명화)")
        self.enhance_all.setChecked(s.vsr_enhance_all)
        f.addRow(self.enhance_all)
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
        self.status_lbl = QLabel(status)
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setMinimumHeight(34)
        self.status_lbl.setStyleSheet("color: #9aa0a8;")
        f.addRow("현재 상태", self.status_lbl)

        vsr_row = QHBoxLayout()
        vsr_row.setSpacing(6)
        self.vsr_install_btn = QPushButton()
        self.vsr_install_btn.clicked.connect(self.vsr_install_requested.emit)
        self.vsr_remove_btn = QPushButton("VSR 삭제")
        self.vsr_remove_btn.clicked.connect(self.vsr_remove_requested.emit)
        vsr_row.addWidget(self.vsr_install_btn)
        vsr_row.addWidget(self.vsr_remove_btn)
        vsr_row.addStretch()
        f.addRow("RTX VSR", vsr_row)
        self._sync_vsr_buttons()

        rd = QGroupBox("리더 기본값")
        g = QFormLayout(rd)
        self.cover = QCheckBox("양면 보기에서 첫 쪽(표지)은 혼자 표시")
        self.cover.setChecked(s.cover_alone)
        g.addRow(self.cover)
        self.pin_bars = QCheckBox("리더 상·하단 바 항상 고정 (전체 화면·클릭 시 숨기지 않음)")
        self.pin_bars.setChecked(s.pin_reader_bars)
        g.addRow(self.pin_bars)
        self.webtoon_w = QSpinBox(minimum=300, maximum=3000, singleStep=50, value=s.webtoon_width)
        self.webtoon_w.setSuffix(" px")
        g.addRow("웹툰 모드 폭", self.webtoon_w)
        self.prefetch = QSpinBox(minimum=0, maximum=6, value=s.prefetch)
        self.prefetch.setSuffix(" 화면")
        g.addRow("미리 읽기", self.prefetch)
        self.scroll_speed = QDoubleSpinBox(minimum=0.5, maximum=5.0, singleStep=0.5, value=s.wheel_scroll_speed)
        self.scroll_speed.setSuffix(" 배")
        self.scroll_speed.setToolTip("리더 휠 넘김·스크롤과 서재 그리드 스크롤 감도 (기본 2.0배)")
        g.addRow("휠 스크롤 감도", self.scroll_speed)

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

    def _sync_vsr_buttons(self):
        installed = is_vsr_env_installed()
        self.vsr_install_btn.setText("VSR 재설치…" if installed else "RTX VSR 설치 (~2.8GB)…")
        self.vsr_remove_btn.setVisible(installed)

    def refresh_vsr_state(self, status: str, qualities: list[str]):
        self.status_lbl.setText(status)
        cur = self.quality.currentData()
        self.quality.blockSignals(True)
        self.quality.clear()
        self.quality.addItem("자동", "")
        for q in qualities:
            self.quality.addItem(q, q)
        idx = self.quality.findData(cur)
        self.quality.setCurrentIndex(max(0, idx))
        self.quality.setEnabled(bool(qualities))
        self.quality.blockSignals(False)
        self._sync_vsr_buttons()

    def _browse_player(self):
        start = os.path.dirname(self.player.text()) or os.environ.get("ProgramFiles", "")
        path, _ = QFileDialog.getOpenFileName(self, "재생 프로그램 선택", start, "프로그램 (*.exe);;모든 파일 (*)")
        if path:
            self.player.setText(path)

    def apply(self, s) -> bool:
        """설정을 반영하고, 업스케일러를 다시 만들어야 하면 True."""
        before = (s.upscale_backend, s.vsr_quality, s.vsr_strength)
        s.upscale_enabled = self.enabled.isChecked()
        s.vsr_enhance_all = self.enhance_all.isChecked()
        s.upscale_backend = self.backend.currentData()
        s.vsr_quality = self.quality.currentData()
        s.vsr_strength = self.strength.value()
        s.max_upscale = self.max_up.value()
        s.cover_alone = self.cover.isChecked()
        s.pin_reader_bars = self.pin_bars.isChecked()
        s.webtoon_width = self.webtoon_w.value()
        s.prefetch = self.prefetch.value()
        s.wheel_scroll_speed = self.scroll_speed.value()
        s.video_player = self.player.text().strip().strip('"')
        s.check_updates_on_start = self.check_updates.isChecked()
        return before != (s.upscale_backend, s.vsr_quality, s.vsr_strength)
