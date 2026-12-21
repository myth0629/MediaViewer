import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QPushButton, QScrollArea, QSpinBox, QStackedWidget,
                               QVBoxLayout, QWidget)

from . import __version__, icons, theme
from .mpv_runtime import is_mpv_installed
from .updater import is_frozen
from .videotools import find_potplayer
from .vsr_runtime import is_vsr_env_installed

# (키, 이름, 아이콘) — 왼쪽 목록 순서
PAGES = (("upscale", "업스케일", "sparkle"), ("reader", "리더", "book"),
         ("video", "영상", "film"), ("about", "정보 및 업데이트", "update"))


def _hint(text: str) -> QLabel:
    lbl = QLabel(text, objectName="hint")
    lbl.setWordWrap(True)
    return lbl


def _form(box: QGroupBox) -> QFormLayout:
    f = QFormLayout(box)
    f.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
    f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    f.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    f.setHorizontalSpacing(14)
    f.setVerticalSpacing(9)
    return f


def _status_text(status: str) -> str:
    # 설정 창 안에서 "설정 → 업스케일에서 설치" 안내는 같은 자리를 가리키므로 뺀다
    return status.replace(" (설정 → 업스케일에서 설치 가능)", "")


class SettingsDialog(QDialog):
    update_requested = Signal()
    help_requested = Signal()
    vsr_install_requested = Signal()
    vsr_remove_requested = Signal()
    mpv_install_requested = Signal()
    mpv_remove_requested = Signal()

    def __init__(self, settings, status: str, qualities: list[str], parent=None, page: str | None = None):
        super().__init__(parent)
        self.setWindowTitle("설정")
        self.setMinimumSize(620, 420)
        self.resize(780, 560)
        theme.apply_dark_titlebar(self)
        s = settings

        # ── 업스케일 ──
        up = QGroupBox("페이지 업스케일")
        f = _form(up)
        self.enabled = QCheckBox("표시 크기보다 작은 페이지를 AI로 업스케일")
        self.enabled.setChecked(s.upscale_enabled)
        f.addRow(self.enabled)
        self.enhance_all = QCheckBox("원본·축소 페이지에도 RTX VSR 화질 보정 적용")
        self.enhance_all.setToolTip("노이즈 제거·선명화. 확대가 필요 없는 페이지에도 VSR 을 거칩니다.")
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

        vsr_box = QGroupBox("RTX VSR 런타임")
        fv = _form(vsr_box)
        self.status_lbl = QLabel(_status_text(status))
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #9aa0a8;")
        fv.addRow("현재 상태", self.status_lbl)
        vsr_row = QHBoxLayout()
        vsr_row.setSpacing(6)
        self.vsr_install_btn = QPushButton()
        self.vsr_install_btn.clicked.connect(self.vsr_install_requested.emit)
        self.vsr_remove_btn = QPushButton("VSR 삭제")
        self.vsr_remove_btn.clicked.connect(self.vsr_remove_requested.emit)
        vsr_row.addWidget(self.vsr_install_btn)
        vsr_row.addWidget(self.vsr_remove_btn)
        vsr_row.addStretch()
        fv.addRow("설치", vsr_row)
        fv.addRow(_hint("Windows + NVIDIA RTX 20 시리즈 이상에서 동작합니다. 앱을 업데이트해도 유지됩니다."))
        self._sync_vsr_buttons()

        # ── 리더 ──
        rd = QGroupBox("보기")
        g = _form(rd)
        self.cover = QCheckBox("양면 보기에서 첫 쪽(표지)은 혼자 표시")
        self.cover.setChecked(s.cover_alone)
        g.addRow(self.cover)
        self.pin_bars = QCheckBox("상·하단 바 항상 고정")
        self.pin_bars.setToolTip("켜면 전체 화면이나 가운데 클릭에도 바를 숨기지 않습니다.")
        self.pin_bars.setChecked(s.pin_reader_bars)
        g.addRow(self.pin_bars)
        self.webtoon_w = QSpinBox(minimum=300, maximum=3000, singleStep=50, value=s.webtoon_width)
        self.webtoon_w.setSuffix(" px")
        g.addRow("웹툰 모드 폭", self.webtoon_w)
        rd2 = QGroupBox("넘김과 성능")
        g2 = _form(rd2)
        self.prefetch = QSpinBox(minimum=0, maximum=6, value=s.prefetch)
        self.prefetch.setSuffix(" 화면")
        g2.addRow("미리 읽기", self.prefetch)
        self.scroll_speed = QDoubleSpinBox(minimum=0.5, maximum=5.0, singleStep=0.5, value=s.wheel_scroll_speed)
        self.scroll_speed.setSuffix(" 배")
        self.scroll_speed.setToolTip("리더 휠 넘김·스크롤과 서재 그리드 스크롤 감도 (기본 2.0배)")
        g2.addRow("휠 스크롤 감도", self.scroll_speed)

        # ── 영상 ──
        vd = QGroupBox("내장 플레이어")
        h = _form(vd)
        self.video_builtin = QCheckBox("앱 내장 플레이어 사용 (libmpv · NVIDIA RTX VSR 지원)")
        self.video_builtin.setChecked(s.video_use_builtin)
        h.addRow(self.video_builtin)
        mpv_row = QHBoxLayout()
        mpv_row.setSpacing(6)
        self.mpv_install_btn = QPushButton()
        self.mpv_install_btn.clicked.connect(self.mpv_install_requested.emit)
        self.mpv_remove_btn = QPushButton("libmpv 삭제")
        self.mpv_remove_btn.clicked.connect(self.mpv_remove_requested.emit)
        self.mpv_status_lbl = QLabel()
        self.mpv_status_lbl.setStyleSheet("color: #9aa0a8;")
        mpv_row.addWidget(self.mpv_status_lbl)
        mpv_row.addSpacing(4)
        mpv_row.addWidget(self.mpv_install_btn)
        mpv_row.addWidget(self.mpv_remove_btn)
        mpv_row.addStretch()
        h.addRow("libmpv", mpv_row)
        self._sync_mpv_buttons()
        vvsr_row = QHBoxLayout()
        vvsr_row.setSpacing(8)
        self.video_vsr = QCheckBox("사용")
        self.video_vsr.setChecked(s.video_vsr_enabled)
        self.video_vsr_scale = QComboBox()
        self.video_vsr_scale.addItem("1.5× (가벼움)", 1.5)
        self.video_vsr_scale.addItem("2.0× (추천)", 2.0)
        self.video_vsr_scale.setCurrentIndex(0 if s.video_vsr_scale < 1.75 else 1)
        self.video_vsr_scale.setEnabled(self.video_vsr.isChecked())
        self.video_vsr.toggled.connect(self.video_vsr_scale.setEnabled)
        vvsr_row.addWidget(self.video_vsr)
        vvsr_row.addWidget(self.video_vsr_scale)
        vvsr_row.addStretch()
        h.addRow("RTX VSR", vvsr_row)
        self.video_auto_next = QCheckBox("영상이 끝나면 다음 영상 자동 재생")
        self.video_auto_next.setChecked(s.video_auto_next)
        h.addRow(self.video_auto_next)

        ext = QGroupBox("외부 플레이어")
        e = _form(ext)
        row = QHBoxLayout()
        self.player = QLineEdit(s.video_player)
        detected = find_potplayer()
        self.player.setPlaceholderText(f"자동: {detected}" if detected else "자동 (팟플레이어 → 기본 프로그램)")
        self.player.setToolTip("비워 두면 팟플레이어를 찾고, 없으면 윈도우 기본 프로그램으로 엽니다.")
        browse = QPushButton("찾아보기…")
        browse.clicked.connect(self._browse_player)
        row.addWidget(self.player, 1)
        row.addWidget(browse)
        e.addRow("프로그램", row)
        e.addRow(_hint("내장 플레이어를 끄거나, 영상을 오른쪽 클릭해 '외부 플레이어로 열기'를 고르면 사용됩니다."))

        # ── 정보 ──
        info = QGroupBox("버전")
        u = _form(info)
        mode = "설치 버전" if is_frozen() else "소스 실행"
        u.addRow("현재 버전", QLabel(f"v{__version__} ({mode})"))
        ver_row = QHBoxLayout()
        check_btn = QPushButton("업데이트 확인…")
        check_btn.clicked.connect(self.update_requested.emit)
        help_btn = QPushButton("단축키 안내 (F1)")
        help_btn.clicked.connect(self.help_requested.emit)
        ver_row.addWidget(check_btn)
        ver_row.addWidget(help_btn)
        ver_row.addStretch()
        u.addRow(ver_row)
        self.check_updates = QCheckBox("시작할 때 새 버전 자동 확인")
        self.check_updates.setChecked(s.check_updates_on_start)
        u.addRow(self.check_updates)

        # ── 왼쪽 분류 목록 + 오른쪽 페이지 (페이지마다 스크롤) ──
        groups = {"upscale": (up, vsr_box), "reader": (rd, rd2), "video": (vd, ext), "about": (info,)}
        self.nav = QListWidget(objectName="settingsNav")
        self.nav.setFixedWidth(176)
        self.pages = QStackedWidget()
        self._page_keys: list[str] = []
        for key, label, icon_name in PAGES:
            self.nav.addItem(label)
            self.nav.item(self.nav.count() - 1).setIcon(icons.icon(icon_name))
            self.pages.addWidget(self._make_page(label, groups[key]))
            self._page_keys.append(key)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(self._page_keys.index(page) if page in self._page_keys else 0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(14)
        body.addWidget(self.nav)
        body.addWidget(self.pages, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("저장")
        ok_btn.setProperty("primary", True)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("취소")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 16, 14)
        lay.setSpacing(12)
        lay.addLayout(body, 1)
        lay.addWidget(buttons)

    @staticmethod
    def _make_page(title: str, boxes) -> QScrollArea:
        inner = QWidget(objectName="settingsPage")
        v = QVBoxLayout(inner)
        v.setContentsMargins(2, 0, 10, 4)
        v.setSpacing(6)
        v.addWidget(QLabel(title, objectName="pageTitle"))
        for b in boxes:
            v.addWidget(b)
        v.addStretch()
        area = QScrollArea(objectName="settingsScroll")
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(inner)
        return area

    def show_page(self, key: str):
        if key in self._page_keys:
            self.nav.setCurrentRow(self._page_keys.index(key))

    def _sync_vsr_buttons(self):
        installed = is_vsr_env_installed()
        self.vsr_install_btn.setText("VSR 재설치…" if installed else "RTX VSR 설치 (~2.8GB)…")
        self.vsr_remove_btn.setVisible(installed)

    def _sync_mpv_buttons(self):
        installed = is_mpv_installed()
        self.mpv_install_btn.setText("libmpv 업데이트/재설치…" if installed else "libmpv 설치 (~35MB)…")
        self.mpv_remove_btn.setVisible(installed)
        self.mpv_status_lbl.setText("설치됨" if installed else "미설치")

    def refresh_mpv_state(self):
        self._sync_mpv_buttons()

    def refresh_vsr_state(self, status: str, qualities: list[str]):
        self.status_lbl.setText(_status_text(status))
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
        s.video_use_builtin = self.video_builtin.isChecked()
        s.video_vsr_enabled = self.video_vsr.isChecked()
        s.video_vsr_scale = float(self.video_vsr_scale.currentData() or 2.0)
        s.video_auto_next = self.video_auto_next.isChecked()
        s.video_player = self.player.text().strip().strip('"')
        s.check_updates_on_start = self.check_updates.isChecked()
        return before != (s.upscale_backend, s.vsr_quality, s.vsr_strength)
