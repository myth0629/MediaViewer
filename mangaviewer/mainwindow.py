from PySide6.QtCore import QByteArray, Qt
from PySide6.QtWidgets import QMainWindow, QStackedWidget, QTabWidget

from .config import Settings
from .db import Database
from .library import LibraryWidget
from .pageworker import PageWorker
from .reader import ReaderWidget
from .scanner import Scanner
from .settings_dialog import SettingsDialog
from .videos import VideoLibraryWidget


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("만화 뷰어")
        self.resize(1400, 900)
        self.settings = Settings.load()
        self.db = Database()
        self.worker = PageWorker()
        self.upscale_status = "업스케일러 준비 중…"
        self.vsr_qualities: list[str] = []
        self.scanner: Scanner | None = None

        self.library = LibraryWidget(self.db, self.settings)
        self.videos = VideoLibraryWidget(self.db, self.settings)
        self.reader = ReaderWidget(self.db, self.settings, self.worker)
        self.tabs = QTabWidget(objectName="mainTabs")
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.addTab(self.library, "📚  만화")
        self.tabs.addTab(self.videos, "🎬  영상")
        self.tabs.setCurrentIndex(self.settings.last_tab if self.settings.last_tab in (0, 1) else 0)
        self.tabs.currentChanged.connect(lambda i: setattr(self.settings, "last_tab", i))
        self.stack = QStackedWidget()
        self.stack.addWidget(self.tabs)
        self.stack.addWidget(self.reader)
        self.setCentralWidget(self.stack)

        self.library.open_requested.connect(self.open_comic)
        self.library.status_message.connect(lambda m: self.statusBar().showMessage(m, 4000))
        self.library.rescan_requested.connect(self.rescan)
        self.library.roots_changed.connect(self.rescan)
        self.library.settings_requested.connect(self.open_settings)
        self.videos.status_message.connect(lambda m: self.statusBar().showMessage(m, 5000))
        self.reader.closed.connect(self.show_library)
        self.reader.progress_saved.connect(self.library.on_progress)
        self.reader.favorite_changed.connect(self.library.on_favorite_changed)
        self.reader.fullscreen_requested.connect(self.toggle_fullscreen)
        self.worker.status.connect(self._on_upscaler_status)

        self.worker.configure(self.settings.upscale_backend, self.settings.vsr_quality,
                              self.settings.vsr_strength, self.settings.max_upscale)
        if self.settings.window_geometry:
            self.restoreGeometry(QByteArray.fromBase64(self.settings.window_geometry.encode()))
        self.library.reload()
        self.videos.reload()
        self.rescan()
        self.videos.rescan()

    def _on_upscaler_status(self, msg, qualities):
        self.upscale_status = msg
        self.vsr_qualities = qualities
        self.reader.on_upscaler_status(msg)
        self.statusBar().showMessage(msg, 8000)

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
        # 스캔이 끝나면 표지를 뒤에서 조용히 미리 만들어 둔다 (이미 있으면 건너뜀)
        self.library.model.loader.prewarm(list(self.library.model.rows))
        n = len(self.library.model.rows)
        self.statusBar().showMessage(f"만화 {n}권" + (f" · {changed}건 갱신" if changed else ""), 5000)

    def open_comic(self, comic, from_start):
        self.stack.setCurrentWidget(self.reader)
        self.reader.open_comic(comic, from_start)
        if self.settings.extra.get("fullscreen_on_open"):
            self.toggle_fullscreen()

    def show_library(self):
        if self.isFullScreen():
            self.toggle_fullscreen()
        self.stack.setCurrentWidget(self.tabs)
        self.library.refresh_counts()
        self.library.grid.setFocus()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self.statusBar().show()
            self.reader.set_fullscreen(False)
        else:
            self.showFullScreen()
            self.statusBar().hide()
            self.reader.set_fullscreen(True)
        self.reader.setFocus()

    def open_settings(self):
        dlg = SettingsDialog(self.settings, self.upscale_status, self.vsr_qualities, self)
        if dlg.exec():
            if dlg.apply(self.settings):
                self.upscale_status = "업스케일러 다시 준비 중…"
            self.worker.configure(self.settings.upscale_backend, self.settings.vsr_quality,
                                  self.settings.vsr_strength, self.settings.max_upscale)
            self.videos.update_player_label()
            self.settings.save()

    def closeEvent(self, e):
        self.reader.save_progress()
        if self.scanner:
            self.scanner.stop()
        self.settings.window_geometry = bytes(self.saveGeometry().toBase64()).decode()
        self.settings.save()
        self.worker.shutdown()
        self.library.shutdown()
        self.videos.shutdown()
        super().closeEvent(e)
