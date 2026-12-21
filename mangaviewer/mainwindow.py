"""메인 윈도우: 브라우저형 멀티 탭(만화·영상 고정 탭 + 열린 만화 탭들), 전체 화면, 업데이터 연결."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QByteArray, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu,
                               QMessageBox, QStackedWidget, QTabBar, QToolButton, QVBoxLayout,
                               QWidget)

from . import icons, theme
from .config import Settings
from .db import Database
from .library import LibraryWidget
from .pageworker import PageWorker
from .reader import ReaderWidget
from .scanner import Scanner
from .settings_dialog import SettingsDialog
from .updater import ReleaseInfo, UpdateChecker, UpdateDialog, is_newer
from .video_player import VideoPlayerWidget
from .videos import VideoLibraryWidget

PINNED_COUNT = 2   # 0: 만화, 1: 영상


@dataclass
class ReaderTabState:
    comic: dict
    page: int
    zoom: float = 1.0
    playlist: list[dict] | None = None
    counted: bool = False


@dataclass
class VideoTabState:
    video: dict
    position: float = 0.0
    playlist: list[dict] | None = None
    counted: bool = False


class BrowserTabBar(QTabBar):
    middle_clicked = Signal(int)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.MiddleButton:
            idx = self.tabAt(e.position().toPoint())
            if idx >= PINNED_COUNT:
                self.middle_clicked.emit(idx)
                e.accept()
                return
        super().mouseReleaseEvent(e)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("MediaViewer")
        self.setWindowIcon(icons.app_icon())
        self.resize(1400, 900)
        theme.apply_dark_titlebar(self)
        self.settings = Settings.load()
        try:
            from .mpv_runtime import cleanup_stale_mpv_files
            cleanup_stale_mpv_files()   # 지난번에 교체·삭제하고 남겨 둔 libmpv 파일 정리
        except Exception:
            pass
        self.db = Database()
        self.worker = PageWorker()
        self.upscale_status = "업스케일러 준비 중…"
        self.vsr_qualities: list[str] = []
        self.scanner: Scanner | None = None
        self._latest_release: ReleaseInfo | None = None
        self._update_checker: UpdateChecker | None = None
        self._settings_dlg: SettingsDialog | None = None

        # 멀티 만화·영상 탭 상태 (단일 ReaderWidget / VideoPlayerWidget 공유 → 메모리·GPU 안전)
        self._next_tab_id = 1
        self._comic_tabs: dict[int, ReaderTabState] = {}
        self._active_tab_id: int | None = None       # 현재 보고 있는 만화 탭 id
        self._loaded_tab_id: int | None = None       # ReaderWidget 에 현재 로드된 탭 id
        self._video_tabs: dict[int, VideoTabState] = {}
        self._active_video_tab_id: int | None = None
        self._loaded_video_tab_id: int | None = None

        self.library = LibraryWidget(self.db, self.settings)
        self.videos = VideoLibraryWidget(self.db, self.settings)
        self.reader = ReaderWidget(
            self.db, self.settings, self.worker, pool_provider=self.library.visible_comics
        )
        self.video_player = VideoPlayerWidget(
            self.db, self.settings, pool_provider=self.videos.visible_videos
        )

        # 상단 브라우저형 탭 스트립
        self.tab_strip = QFrame(objectName="mainTabStrip")
        ts_lay = QHBoxLayout(self.tab_strip)
        ts_lay.setContentsMargins(6, 0, 6, 0)
        ts_lay.setSpacing(0)
        self.tab_bar = BrowserTabBar(objectName="mainTabBar")
        self.tab_bar.setDrawBase(False)
        self.tab_bar.setExpanding(False)
        self.tab_bar.setUsesScrollButtons(True)
        self.tab_bar.setElideMode(Qt.TextElideMode.ElideRight)
        self.tab_bar.setIconSize(QSize(15, 15))
        self.tab_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tab_bar.customContextMenuRequested.connect(self._tab_context_menu)
        self.tab_bar.middle_clicked.connect(self._close_tab_at)

        idx_c = self.tab_bar.addTab(icons.icon("book"), "만화")
        self.tab_bar.setTabData(idx_c, ("fixed", "comics"))
        idx_v = self.tab_bar.addTab(icons.icon("film"), "영상")
        self.tab_bar.setTabData(idx_v, ("fixed", "videos"))
        ts_lay.addWidget(self.tab_bar, 1)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.library)
        self.stack.addWidget(self.videos)
        self.stack.addWidget(self.reader)
        self.stack.addWidget(self.video_player)

        root = QWidget()
        rl = QVBoxLayout(root)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(self.tab_strip)
        rl.addWidget(self.stack, 1)
        self.setCentralWidget(root)

        # 알림: 늘 비어 있는 하단 상태 표시줄 대신, 메시지가 있을 때만 화면 아래쪽에 잠깐 뜨는 토스트.
        # 기존 statusBar().showMessage() 호출은 그대로 두고, 숨긴 상태 표시줄의 messageChanged 로 받아 보여 준다.
        self._toast = QLabel(root, objectName="toast")
        self._toast.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._toast.hide()
        self._toast_timer = QTimer(self, singleShot=True)
        self._toast_timer.timeout.connect(self._toast.hide)
        self.statusBar().hide()
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().messageChanged.connect(self._on_status_message)
        self._upscaler_status_seen = False

        init_tab = self.settings.last_tab if self.settings.last_tab in (0, 1) else 0
        self.tab_bar.setCurrentIndex(init_tab)
        self.stack.setCurrentWidget(self.library if init_tab == 0 else self.videos)
        self.tab_bar.currentChanged.connect(self._on_tab_changed)

        # 단축키 (브라우저 스타일 탭 탐색/닫기 + 단축키 안내)
        QShortcut(QKeySequence("Ctrl+W"), self, self.close_current_tab)
        QShortcut(QKeySequence("Ctrl+Tab"), self, lambda: self._cycle_tab(+1))
        QShortcut(QKeySequence("Ctrl+Shift+Tab"), self, lambda: self._cycle_tab(-1))
        QShortcut(QKeySequence(Qt.Key.Key_F1), self, self.open_help)
        QShortcut(QKeySequence("?"), self, self._open_help_if_not_typing)
        for n in range(1, 10):
            QShortcut(QKeySequence(f"Ctrl+{n}"), self, lambda i=n - 1: self._jump_tab(i))

        self.library.open_requested.connect(self.open_comic)
        self.library.open_background_requested.connect(
            lambda comic, pl: self.open_comic(comic, False, playlist=pl, activate=False)
        )
        self.library.comics_deleted.connect(self._on_comics_deleted)
        self.library.status_message.connect(lambda m: self.statusBar().showMessage(m, 4000))
        self.library.rescan_requested.connect(self.rescan)
        self.library.roots_changed.connect(self.rescan)
        self.library.settings_requested.connect(self.open_settings)
        self.library.update_requested.connect(self.open_updater)
        self.videos.status_message.connect(lambda m: self.statusBar().showMessage(m, 5000))
        self.videos.settings_requested.connect(self.open_settings)
        self.videos.mpv_install_requested.connect(self._install_mpv)
        self.videos.update_requested.connect(self.open_updater)
        self.videos.open_video_requested.connect(lambda v, pl: self.open_video(v, playlist=pl, activate=True))
        self.videos.open_video_background_requested.connect(lambda v, pl: self.open_video(v, playlist=pl, activate=False))
        self.videos.videos_deleted.connect(self._on_videos_deleted)
        self.reader.closed.connect(self.show_library)
        self.reader.comic_changed.connect(self._on_reader_comic_changed)
        self.reader.progress_saved.connect(self.library.on_progress)
        self.reader.read_count_changed.connect(self.library.on_read_count_changed)
        self.reader.favorite_changed.connect(self.library.on_favorite_changed)
        self.reader.fullscreen_requested.connect(self.toggle_fullscreen)
        self.video_player.closed.connect(self.show_videos)
        self.video_player.video_changed.connect(self._on_video_player_changed)
        self.video_player.played_counted.connect(self.videos.on_video_played)
        self.video_player.position_saved.connect(self.videos.on_video_position)
        self.video_player.favorite_changed.connect(self.videos.on_video_favorite)
        self.video_player.fullscreen_requested.connect(self.toggle_fullscreen)
        self.video_player.status_message.connect(lambda m: self.statusBar().showMessage(m, 4000))
        self.worker.status.connect(self._on_upscaler_status)

        self.worker.configure(self.settings.upscale_backend, self.settings.vsr_quality,
                              self.settings.vsr_strength, self.settings.max_upscale,
                              self.settings.vsr_enhance_all)
        if self.settings.window_geometry:
            self.restoreGeometry(QByteArray.fromBase64(self.settings.window_geometry.encode()))
        self.library.reload()
        self.videos.reload()
        self.rescan()
        self.videos.rescan()
        if self.settings.check_updates_on_start:
            QTimer.singleShot(2500, self._check_updates_silently)

    def _on_upscaler_status(self, msg, qualities):
        self.upscale_status = msg
        self.vsr_qualities = qualities
        self.reader.on_upscaler_status(msg)
        if self._settings_dlg is not None:
            self._settings_dlg.refresh_vsr_state(msg, qualities)
        # 앱을 켤 때마다 뜨는 첫 상태는 알리지 않는다 (설정 → 업스케일 → 현재 상태에서 볼 수 있음)
        if self._upscaler_status_seen:
            self.statusBar().showMessage(msg, 6000)
        self._upscaler_status_seen = True

    # ── 토스트 알림 ─────────────────────────────────────
    def _on_status_message(self, msg: str):
        if not msg:
            self._toast.hide()
            return
        self._toast.setWordWrap(False)
        self._toast.setMinimumWidth(0)
        self._toast.setMaximumWidth(16777215)
        self._toast.setText(msg)
        self._toast.adjustSize()
        self._place_toast()
        self._toast.raise_()
        self._toast.show()
        # 시간 제한 없는 메시지(스캔 진행 등)도 화면에 오래 남지 않도록 상한을 둔다
        self._toast_timer.start(10000)

    def _place_toast(self):
        parent = self._toast.parentWidget()
        if parent is None:
            return
        margin = 22
        cur = self.stack.currentWidget()
        bottom_bar = getattr(cur, "bottom", None)
        if cur in (self.reader, self.video_player) and bottom_bar is not None and bottom_bar.isVisible():
            # 리더·플레이어 자체 토스트와 겹치지 않도록 그보다 위에 띄운다
            margin += bottom_bar.height() + 56
        max_w = max(200, parent.width() - 80)
        if self._toast.width() > max_w:
            self._toast.setFixedWidth(max_w)  # 다음 메시지에서 위 _on_status_message 가 되돌림
            self._toast.setWordWrap(True)
            self._toast.adjustSize()
        x = (parent.width() - self._toast.width()) // 2
        y = parent.height() - self._toast.height() - margin
        self._toast.move(max(0, x), max(0, y))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._toast.isVisible():
            self._place_toast()

    def rescan(self):
        roots = self.db.roots()
        if not roots:
            self.library.reload()
            return
        if self.scanner:
            self.scanner.stop()
        self.scanner = Scanner(roots)
        self.scanner.progress.connect(lambda m: self.statusBar().showMessage(m))
        self.scanner.batch.connect(self.library.add_rows)
        self.scanner.removed.connect(self.library.remove_paths)
        self.scanner.finished.connect(self._scan_done)
        self.statusBar().showMessage("라이브러리 스캔 중…")
        self.scanner.start()

    def _scan_done(self, changed):
        self.library.refresh_counts()
        self.library.model.loader.prewarm(list(self.library.model.rows))
        n = len(self.library.model.rows)
        self.statusBar().showMessage(f"만화 {n}권" + (f" · {changed}건 갱신" if changed else ""), 5000)

    # ── 멀티 탭 관리 ──────────────────────────────────
    @staticmethod
    def _tab_label(comic: dict) -> str:
        return comic.get("_disp") or comic.get("title") or "만화"

    @staticmethod
    def _tab_tooltip(comic: dict, page: int | None = None) -> str:
        title = comic.get("title") or ""
        parts = [title]
        if comic.get("author"):
            parts.append(comic["author"])
        if page is not None and comic.get("page_count"):
            parts.append(f"{page + 1} / {comic['page_count']}쪽")
        return "  ·  ".join(p for p in parts if p)

    def _find_tab_index(self, tab_id: int, kind: str = "comic") -> int:
        for i in range(PINNED_COUNT, self.tab_bar.count()):
            if self.tab_bar.tabData(i) == (kind, tab_id):
                return i
        return -1

    def _find_comic_tab(self, comic_id: int) -> tuple[int, int] | None:
        for i in range(PINNED_COUNT, self.tab_bar.count()):
            data = self.tab_bar.tabData(i)
            if data and data[0] == "comic":
                st = self._comic_tabs.get(data[1])
                if st and st.comic["id"] == comic_id:
                    return i, data[1]
        return None

    def _find_video_tab(self, video_id: int) -> tuple[int, int] | None:
        for i in range(PINNED_COUNT, self.tab_bar.count()):
            data = self.tab_bar.tabData(i)
            if data and data[0] == "video":
                st = self._video_tabs.get(data[1])
                if st and st.video["id"] == video_id:
                    return i, data[1]
        return None

    def _save_active_reader_state(self):
        if self._active_tab_id is not None and self._loaded_tab_id == self._active_tab_id:
            st = self._comic_tabs.get(self._active_tab_id)
            if st and self.reader.comic:
                self.reader.save_progress()
                self.reader.stop_slideshow(quiet=True)
                st.comic = dict(self.reader.comic)
                st.page = self.reader.page
                st.zoom = self.reader.zoom
                st.playlist = self.reader.playlist
                idx = self._find_tab_index(self._active_tab_id, "comic")
                if idx >= 0:
                    self.tab_bar.setTabToolTip(idx, self._tab_tooltip(st.comic, st.page))
        if self._active_video_tab_id is not None and self._loaded_video_tab_id == self._active_video_tab_id:
            vst = self._video_tabs.get(self._active_video_tab_id)
            if vst and self.video_player.video:
                self.video_player.pause_for_tab_switch()
                vst.video = dict(self.video_player.video)
                vst.position = self.video_player.current_position()
                vst.playlist = self.video_player.playlist

    def open_comic(self, comic, from_start=False, playlist=None, activate=True):
        existing = self._find_comic_tab(comic["id"])
        if existing is not None:
            idx, tid = existing
            st = self._comic_tabs[tid]
            if playlist is not None:
                st.playlist = list(playlist)
            if from_start:
                st.page = 0
                if self._loaded_tab_id == tid:
                    self.reader.goto_page(0)
            if activate:
                if self.tab_bar.currentIndex() == idx:
                    self.stack.setCurrentWidget(self.reader)
                    self.reader.setFocus()
                else:
                    self.tab_bar.setCurrentIndex(idx)
                if self.settings.extra.get("fullscreen_on_open") and not self.isFullScreen():
                    self.toggle_fullscreen()
            else:
                self.statusBar().showMessage(f"이미 열린 탭입니다: {self._tab_label(comic)}", 3000)
            return

        n = comic.get("page_count") or 0
        done = bool(comic.get("last_read")) and n > 0 and comic.get("last_page", 0) >= n - 1
        start = 0 if (from_start or done) else int(comic.get("last_page") or 0)
        if n > 0:
            start = max(0, min(start, n - 1))

        tid = self._next_tab_id
        self._next_tab_id += 1
        st = ReaderTabState(
            comic=dict(comic),
            page=start,
            zoom=1.0,
            playlist=list(playlist) if playlist else None,
            counted=False,
        )
        self._comic_tabs[tid] = st

        idx = self.tab_bar.addTab(self._tab_label(comic))
        self.tab_bar.setTabData(idx, ("comic", tid))
        self.tab_bar.setTabToolTip(idx, self._tab_tooltip(comic, start))
        close_btn = QToolButton(objectName="tabCloseBtn")
        close_btn.setIcon(icons.icon("close", "#7b8494", "#f4f6fa", 11))
        close_btn.setIconSize(QSize(11, 11))
        close_btn.setFixedSize(18, 18)
        close_btn.setToolTip("탭 닫기 (Ctrl+W)")
        close_btn.clicked.connect(lambda _=False, t=tid: self.close_tab_by_id(t))
        self.tab_bar.setTabButton(idx, QTabBar.ButtonPosition.RightSide, close_btn)

        if activate:
            self.tab_bar.setCurrentIndex(idx)
            if self.settings.extra.get("fullscreen_on_open") and not self.isFullScreen():
                self.toggle_fullscreen()
        else:
            self.statusBar().showMessage(f"새 탭에 열림: {self._tab_label(comic)}", 3000)

    def _ensure_mpv_or_prompt(self, video: dict, playlist) -> bool:
        from .mpv_runtime import MpvInstallDialog, is_mpv_installed
        if is_mpv_installed():
            return True
        box = QMessageBox(self)
        box.setWindowTitle("내장 영상 플레이어 설치 필요")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText("내장 플레이어(libmpv · NVIDIA RTX VSR 지원)가 아직 설치되지 않았습니다.")
        box.setInformativeText("지금 libmpv 를 설치하면 앱 안의 탭에서 RTX VSR 로 영상을 바로 재생할 수 있습니다. (다운로드 약 35MB)")
        btn_install = box.addButton("지금 설치", QMessageBox.ButtonRole.AcceptRole)
        btn_ext = box.addButton("외부 플레이어로 열기", QMessageBox.ButtonRole.ActionRole)
        box.addButton("취소", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_ext:
            self.videos.play_items([video], force_external=True)
            return False
        if clicked is not btn_install:
            return False
        dlg = MpvInstallDialog(self, auto_start=True)
        dlg.installed.connect(self._on_mpv_installed)
        dlg.exec()
        return is_mpv_installed()

    def open_video(self, video: dict, playlist=None, activate: bool = True):
        if not self._ensure_mpv_or_prompt(video, playlist):
            return
        existing = self._find_video_tab(video["id"])
        if existing is not None:
            idx, tid = existing
            st = self._video_tabs[tid]
            if playlist is not None:
                st.playlist = list(playlist)
            if activate:
                if self.tab_bar.currentIndex() == idx:
                    self.stack.setCurrentWidget(self.video_player)
                    self.video_player.setFocus()
                else:
                    self.tab_bar.setCurrentIndex(idx)
            else:
                self.statusBar().showMessage(f"이미 열린 탭입니다: {video['title']}", 3000)
            return

        fresh = self.db.get_video(video["id"]) or video
        dur = float(fresh.get("duration") or 0.0)
        pos = float(fresh.get("last_position") or 0.0)
        if dur > 0 and pos >= dur * 0.95:
            pos = 0.0

        tid = self._next_tab_id
        self._next_tab_id += 1
        st = VideoTabState(
            video=dict(fresh),
            position=pos,
            playlist=list(playlist) if playlist else None,
            counted=False,
        )
        self._video_tabs[tid] = st

        idx = self.tab_bar.addTab(icons.icon("film", "#9aa3b2", "#e8a33d", 13), fresh.get("title") or "영상")
        self.tab_bar.setTabData(idx, ("video", tid))
        self.tab_bar.setTabToolTip(idx, fresh.get("title") or fresh.get("path") or "")
        close_btn = QToolButton(objectName="tabCloseBtn")
        close_btn.setIcon(icons.icon("close", "#7b8494", "#f4f6fa", 11))
        close_btn.setIconSize(QSize(11, 11))
        close_btn.setFixedSize(18, 18)
        close_btn.setToolTip("탭 닫기 (Ctrl+W)")
        close_btn.clicked.connect(lambda _=False, t=tid: self.close_video_tab_by_id(t))
        self.tab_bar.setTabButton(idx, QTabBar.ButtonPosition.RightSide, close_btn)

        if activate:
            self.tab_bar.setCurrentIndex(idx)
        else:
            self.statusBar().showMessage(f"새 탭에 열림: {fresh.get('title', '영상')}", 3000)

    def _on_tab_changed(self, idx: int):
        self._save_active_reader_state()
        if idx < 0:
            return
        data = self.tab_bar.tabData(idx)
        if not data:
            return
        kind, key = data
        if kind == "fixed":
            self._active_tab_id = None
            self._active_video_tab_id = None
            if self.isFullScreen():
                self.toggle_fullscreen()
            if key == "comics":
                self.settings.last_tab = 0
                self.stack.setCurrentWidget(self.library)
                self.library.refresh_counts()
            else:
                self.settings.last_tab = 1
                self.stack.setCurrentWidget(self.videos)
            return

        if kind == "video":
            tid = key
            st = self._video_tabs.get(tid)
            if not st:
                return
            self._active_tab_id = None
            self._active_video_tab_id = tid
            self.stack.setCurrentWidget(self.video_player)
            if self._loaded_video_tab_id != tid:
                fresh = self.db.get_video(st.video["id"]) or st.video
                count_play = not st.counted
                ok = self.video_player.open_video(
                    fresh, start_sec=st.position, playlist=st.playlist, count_play=count_play
                )
                # 열기에 실패하면 이 탭을 '불러온 탭'으로 표시하지 않는다. 그러지 않으면 다음 탭 전환 때
                # 이전 탭의 영상 정보가 이 탭 상태에 덮어써지고, 이 탭은 다시 열기를 시도하지 않는다.
                if ok:
                    self._loaded_video_tab_id = tid
                    st.counted = True
                elif self._loaded_video_tab_id is not None:
                    # 이전 탭의 영상이 이 탭 화면에 남지 않도록 놓아 준다 (돌아가면 다시 열림)
                    self.video_player.release()
                    self._loaded_video_tab_id = None
            self.video_player.setFocus()
            return

        tid = key
        st = self._comic_tabs.get(tid)
        if not st:
            return
        self._active_video_tab_id = None
        self._active_tab_id = tid
        self.stack.setCurrentWidget(self.reader)
        if self._loaded_tab_id != tid:
            self._loaded_tab_id = tid
            fresh = self.db.get(st.comic["id"]) or st.comic
            if "_disp" in st.comic and "_disp" not in fresh:
                fresh["_disp"] = st.comic["_disp"]
            count_read = not st.counted
            st.counted = True
            self.reader.open_comic(
                fresh, start=st.page, playlist=st.playlist, count_read=count_read, zoom=st.zoom
            )
        self.reader.setFocus()

    def _on_video_player_changed(self, video: dict):
        if self._loaded_video_tab_id is None:
            return
        st = self._video_tabs.get(self._loaded_video_tab_id)
        if not st:
            return
        st.video = dict(video)
        idx = self._find_tab_index(self._loaded_video_tab_id, "video")
        if idx >= 0:
            self.tab_bar.setTabText(idx, video.get("title") or "영상")
            self.tab_bar.setTabToolTip(idx, video.get("title") or video.get("path") or "")

    def _on_reader_comic_changed(self, comic: dict):
        if self._loaded_tab_id is None:
            return
        st = self._comic_tabs.get(self._loaded_tab_id)
        if not st:
            return
        disp = self.library.model.comic(comic["id"])
        if disp and "_disp" in disp:
            comic = dict(comic, _disp=disp["_disp"])
        st.comic = dict(comic)
        st.page = self.reader.page
        idx = self._find_tab_index(self._loaded_tab_id)
        if idx >= 0:
            self.tab_bar.setTabText(idx, self._tab_label(comic))
            self.tab_bar.setTabToolTip(idx, self._tab_tooltip(comic, st.page))

    def _close_tab_at(self, idx: int):
        if idx < PINNED_COUNT or idx >= self.tab_bar.count():
            return
        data = self.tab_bar.tabData(idx)
        if data and data[0] == "comic":
            self.close_tab_by_id(data[1])
        elif data and data[0] == "video":
            self.close_video_tab_by_id(data[1])

    def close_video_tab_by_id(self, tab_id: int):
        idx = self._find_tab_index(tab_id, "video")
        if idx < 0:
            return
        was_current = (self.tab_bar.currentIndex() == idx)
        if self._loaded_video_tab_id == tab_id:
            self.video_player.release()
            self._loaded_video_tab_id = None
        if self._active_video_tab_id == tab_id:
            self._active_video_tab_id = None
        self._video_tabs.pop(tab_id, None)

        self.tab_bar.blockSignals(True)
        self.tab_bar.removeTab(idx)
        if was_current:
            if self.tab_bar.count() <= PINNED_COUNT:
                target = 1   # 영상 탭으로 복귀
            else:
                target = min(idx, self.tab_bar.count() - 1)
                if target < PINNED_COUNT:
                    target = PINNED_COUNT
            self.tab_bar.setCurrentIndex(target)
        self.tab_bar.blockSignals(False)
        if was_current:
            self._on_tab_changed(self.tab_bar.currentIndex())

    def close_tab_by_id(self, tab_id: int):
        idx = self._find_tab_index(tab_id, "comic")
        if idx < 0:
            return
        was_current = (self.tab_bar.currentIndex() == idx)
        if self._loaded_tab_id == tab_id:
            self.reader.save_progress()
            self.reader.release()
            self._loaded_tab_id = None
        if self._active_tab_id == tab_id:
            self._active_tab_id = None
        self._comic_tabs.pop(tab_id, None)

        # 마지막 만화 탭을 닫을 때 '영상' 탭이 아닌 '만화' 탭(0)으로 자연스럽게 복귀
        self.tab_bar.blockSignals(True)
        self.tab_bar.removeTab(idx)
        if was_current:
            if self.tab_bar.count() <= PINNED_COUNT:
                target = 0
            else:
                target = min(idx, self.tab_bar.count() - 1)
                if target < PINNED_COUNT:
                    target = PINNED_COUNT
            self.tab_bar.setCurrentIndex(target)
        self.tab_bar.blockSignals(False)
        if was_current:
            self._on_tab_changed(self.tab_bar.currentIndex())

    def close_current_tab(self):
        idx = self.tab_bar.currentIndex()
        if idx >= PINNED_COUNT:
            self._close_tab_at(idx)

    def close_other_tabs(self, keep_kind: str, keep_tab_id: int):
        for tid in list(self._comic_tabs):
            if not (keep_kind == "comic" and tid == keep_tab_id):
                self.close_tab_by_id(tid)
        for tid in list(self._video_tabs):
            if not (keep_kind == "video" and tid == keep_tab_id):
                self.close_video_tab_by_id(tid)

    def close_all_media_tabs(self):
        for tid in list(self._comic_tabs):
            self.close_tab_by_id(tid)
        for tid in list(self._video_tabs):
            self.close_video_tab_by_id(tid)

    def _on_comics_deleted(self, comic_ids: list[int]):
        gone = set(comic_ids)
        for tid, st in list(self._comic_tabs.items()):
            if st.comic["id"] in gone:
                self.close_tab_by_id(tid)
        # 탭을 닫아도 zip 핸들은 작업자 스레드가 조금 뒤에 닫는다. 휴지통으로 보내기 전에 기다린다.
        self.reader.wait_released(2.0)

    def _on_videos_deleted(self, video_ids: list[int]):
        gone = set(video_ids)
        for tid, st in list(self._video_tabs.items()):
            if st.video["id"] in gone:
                self.close_video_tab_by_id(tid)
        # mpv 도 stop 뒤에 파일을 비동기로 놓으므로 실제로 놓을 때까지 기다린다
        self.video_player.wait_released(2.0)

    def _open_help_if_not_typing(self):
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit
        if isinstance(QApplication.focusWidget(), (QLineEdit, QPlainTextEdit)):
            return
        self.open_help()

    def open_help(self):
        from .help_dialog import HelpDialog
        HelpDialog(self).exec()

    def _cycle_tab(self, step: int):
        n = self.tab_bar.count()
        if n > 1:
            self.tab_bar.setCurrentIndex((self.tab_bar.currentIndex() + step) % n)

    def _jump_tab(self, idx: int):
        if 0 <= idx < self.tab_bar.count():
            self.tab_bar.setCurrentIndex(idx)

    def _tab_context_menu(self, pos: QPoint):
        idx = self.tab_bar.tabAt(pos)
        if idx < PINNED_COUNT:
            return
        data = self.tab_bar.tabData(idx)
        if not data or data[0] not in ("comic", "video"):
            return
        kind, tid = data
        total_open = len(self._comic_tabs) + len(self._video_tabs)
        m = QMenu(self)
        close_fn = (lambda: self.close_tab_by_id(tid)) if kind == "comic" else (lambda: self.close_video_tab_by_id(tid))
        m.addAction("탭 닫기\tCtrl+W", close_fn)
        if total_open > 1:
            m.addAction("다른 열린 탭 모두 닫기", lambda: self.close_other_tabs(kind, tid))
        m.addAction("열린 탭 모두 닫기", self.close_all_media_tabs)
        m.exec(self.tab_bar.mapToGlobal(pos))

    def show_library(self):
        """리더에서 '← 서재' 또는 Esc: 열린 만화 탭은 유지한 채 서재 탭으로 전환."""
        if self.isFullScreen():
            self.toggle_fullscreen()
        self.tab_bar.setCurrentIndex(0)
        self.library.grid.setFocus()

    def show_videos(self):
        """영상 플레이어에서 '← 영상' 또는 Esc: 영상 탭으로 전환."""
        if self.isFullScreen():
            self.toggle_fullscreen()
        self.tab_bar.setCurrentIndex(1)
        self.videos._view_widget().setFocus()

    def toggle_fullscreen(self):
        cur = self.stack.currentWidget()
        if self.isFullScreen():
            self.showNormal()
            self.tab_strip.show()
            self.reader.set_fullscreen(False)
            self.video_player.set_fullscreen(False)
        else:
            self.showFullScreen()
            self.tab_strip.hide()
            self.reader.set_fullscreen(True)
            self.video_player.set_fullscreen(True)
        if cur in (self.reader, self.video_player):
            cur.setFocus()

    def open_settings(self, page: str | None = None):
        dlg = SettingsDialog(self.settings, self.upscale_status, self.vsr_qualities, self,
                             page=page if isinstance(page, str) else None)
        dlg.update_requested.connect(self.open_updater)
        dlg.help_requested.connect(self.open_help)
        dlg.vsr_install_requested.connect(self._install_vsr)
        dlg.vsr_remove_requested.connect(self._remove_vsr)
        dlg.mpv_install_requested.connect(self._install_mpv)
        dlg.mpv_remove_requested.connect(self._remove_mpv)
        self._settings_dlg = dlg
        try:
            if dlg.exec():
                prev_up = (self.settings.upscale_enabled, self.settings.max_upscale,
                           self.settings.vsr_enhance_all)
                reconfig = dlg.apply(self.settings)
                if reconfig:
                    self.upscale_status = "업스케일러 다시 준비 중…"
                    self.worker.configure(self.settings.upscale_backend, self.settings.vsr_quality,
                                          self.settings.vsr_strength, self.settings.max_upscale,
                                          self.settings.vsr_enhance_all)
                elif prev_up != (self.settings.upscale_enabled, self.settings.max_upscale,
                                 self.settings.vsr_enhance_all):
                    self.worker.max_upscale = self.settings.max_upscale
                    self.worker.vsr_enhance_all = self.settings.vsr_enhance_all
                    self.reader._sync_controls()
                    self.reader.on_upscaler_status(self.upscale_status)
                else:
                    self.reader._sync_controls()
                self.video_player.apply_vsr_settings()
                self.library.apply_scroll_speed()
                self.videos.apply_scroll_speed()
                self.videos.update_player_label()
                self.settings.save()
        finally:
            self._settings_dlg = None

    def _install_mpv(self):
        from .mpv_runtime import MpvInstallDialog
        parent = self._settings_dlg or self
        dlg = MpvInstallDialog(parent)
        dlg.installed.connect(self._on_mpv_installed)
        dlg.exec()

    def _on_mpv_installed(self):
        self.settings.video_use_builtin = True
        self.settings.save()
        if self._settings_dlg is not None:
            self._settings_dlg.refresh_mpv_state()
        self.videos.update_player_label()
        self.statusBar().showMessage("libmpv 내장 영상 플레이어 설치 완료 (RTX VSR 지원)", 6000)

    def _remove_mpv(self):
        from .mpv_runtime import remove_mpv_runtime
        parent = self._settings_dlg or self
        ans = QMessageBox.question(
            parent,
            "libmpv 삭제",
            "설치된 libmpv 내장 플레이어 런타임을 삭제할까요?\n"
            "(열린 영상 탭은 닫히며, 이후 언제든 다시 설치할 수 있습니다)",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        for tid in list(self._video_tabs):
            self.close_video_tab_by_id(tid)
        self.video_player.shutdown_engine()
        try:
            done_now = remove_mpv_runtime()
        except OSError as e:
            QMessageBox.warning(parent, "삭제 실패", f"파일이 사용 중이거나 삭제할 수 없습니다:\n{e}")
            return
        if self._settings_dlg is not None:
            self._settings_dlg.refresh_mpv_state()
        self.videos.update_player_label()
        if done_now:
            self.statusBar().showMessage("libmpv 런타임을 삭제했습니다", 5000)
        else:
            # 이번 실행에서 불러온 DLL 은 앱을 끌 때까지 지울 수 없어, 다음 실행 때 마저 지운다
            self.statusBar().showMessage("libmpv 런타임을 삭제했습니다 (남은 파일은 앱을 다시 켤 때 정리돼요)", 8000)

    def _install_vsr(self):
        from .vsr_runtime import VsrInstallDialog
        parent = self._settings_dlg or self
        dlg = VsrInstallDialog(parent)
        dlg.installed.connect(self._on_vsr_installed)
        dlg.exec()

    def _on_vsr_installed(self):
        self.settings.upscale_enabled = True
        if self.settings.upscale_backend == "lanczos":
            self.settings.upscale_backend = "auto"
        self.settings.save()
        self.upscale_status = "RTX VSR 초기화 중…"
        if self._settings_dlg is not None:
            self._settings_dlg.refresh_vsr_state(self.upscale_status, [])
        self.worker.configure(self.settings.upscale_backend, self.settings.vsr_quality,
                              self.settings.vsr_strength, self.settings.max_upscale,
                              self.settings.vsr_enhance_all)

    def _remove_vsr(self):
        from .vsr_runtime import remove_vsr_env
        parent = self._settings_dlg or self
        ans = QMessageBox.question(
            parent,
            "RTX VSR 삭제",
            "설치된 RTX VSR 전용 런타임을 삭제할까요?\n"
            "(디스크 공간 약 4~5GB가 확보되며, 이후 언제든 다시 설치할 수 있습니다)",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.worker.release_upscaler()
        try:
            remove_vsr_env()
        except OSError as e:
            QMessageBox.warning(parent, "삭제 실패", f"일부 파일을 삭제하지 못했습니다:\n{e}")
            return
        self.worker.configure(self.settings.upscale_backend, self.settings.vsr_quality,
                              self.settings.vsr_strength, self.settings.max_upscale,
                              self.settings.vsr_enhance_all)
        self.statusBar().showMessage("RTX VSR 런타임을 삭제했습니다", 5000)

    def _check_updates_silently(self):
        self._update_checker = UpdateChecker()
        self._update_checker.found.connect(self._on_update_found)
        self._update_checker.start()

    def _on_update_found(self, info: ReleaseInfo):
        self._latest_release = info
        self.library.set_update_available(info.tag)
        self.videos.set_update_available(info.tag)
        self.statusBar().showMessage(
            f"새 버전 {info.tag} 이 출시되었습니다 · 상단 '업데이트' 버튼으로 설치할 수 있습니다", 10000
        )

    def open_updater(self):
        dlg = UpdateDialog(release=self._latest_release, parent=self)
        dlg.quit_requested.connect(self._quit_for_update)
        dlg.exec()
        if dlg.release and is_newer(dlg.release.version):
            self._latest_release = dlg.release
            self.library.set_update_available(dlg.release.tag)
            self.videos.set_update_available(dlg.release.tag)

    def _quit_for_update(self):
        self.close()
        app = QApplication.instance()
        if app:
            app.quit()

    def closeEvent(self, e):
        if self._update_checker:
            try:
                self._update_checker.found.disconnect()
            except RuntimeError:
                pass
        self._save_active_reader_state()
        self.reader.save_progress()
        self.reader.shutdown()
        self.video_player.shutdown_engine()
        if self.scanner:
            self.scanner.stop()
        self.settings.window_geometry = bytes(self.saveGeometry().toBase64()).decode()
        self.settings.save()
        self.worker.shutdown()
        self.library.shutdown()
        self.videos.shutdown()
        super().closeEvent(e)
