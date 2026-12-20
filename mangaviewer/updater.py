"""GitHub Releases 연동 업데이트 확인 · 다운로드 · 자동 설치 (설치 버전 / 소스 실행 모두 지원)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QVBoxLayout)

from . import GITHUB_REPO, __version__, icons, theme


@dataclass
class ReleaseInfo:
    version: str          # "0.2.0" (앞의 v 제거)
    tag: str              # "v0.2.0"
    title: str
    notes: str
    html_url: str
    published_at: str = ""
    installer_url: str = ""
    installer_name: str = ""
    installer_size: int = 0
    zip_url: str = ""


def parse_version(v: str) -> tuple[int, ...]:
    """'v0.2.1' / '0.2.0-beta.1' 같은 버전 문자열을 비교 가능한 숫자 튜플로 변환."""
    s = (v or "").strip().lstrip("vV")
    core = re.split(r"[-+]", s, maxsplit=1)[0]
    nums = [int(p) for p in re.findall(r"\d+", core)]
    return tuple(nums) if nums else (0,)


def is_newer(remote: str, current: str = __version__) -> bool:
    rv, cv = parse_version(remote), parse_version(current)
    n = max(len(rv), len(cv))
    rv = rv + (0,) * (n - len(rv))
    cv = cv + (0,) * (n - len(cv))
    return rv > cv


def is_frozen() -> bool:
    """PyInstaller 로 빌드된 exe 로 실행 중인지 여부."""
    return bool(getattr(sys, "frozen", False))


def git_repo_root() -> Path | None:
    """소스 실행 중이고 프로젝트 루트에 .git 이 있으면 그 경로를 돌려준다."""
    if is_frozen():
        return None
    root = Path(__file__).resolve().parent.parent
    return root if (root / ".git").exists() else None


def parse_release(data: dict) -> ReleaseInfo:
    tag = (data.get("tag_name") or "").strip()
    version = tag.lstrip("vV") or "0.0.0"
    installer_url = ""
    installer_name = ""
    installer_size = 0
    zip_url = ""

    assets = data.get("assets") or []
    # 1순위: 이름에 setup 이 들어간 .exe, 2순위: 아무 .exe
    exe_assets = [a for a in assets if str(a.get("name", "")).lower().endswith(".exe")]
    preferred = [a for a in exe_assets if "setup" in str(a.get("name", "")).lower()]
    chosen = (preferred or exe_assets or [None])[0]
    if chosen:
        installer_url = chosen.get("browser_download_url") or ""
        installer_name = chosen.get("name") or f"MangaViewer-Setup-v{version}.exe"
        installer_size = int(chosen.get("size") or 0)

    for a in assets:
        if str(a.get("name", "")).lower().endswith(".zip"):
            zip_url = a.get("browser_download_url") or ""
            break

    return ReleaseInfo(
        version=version,
        tag=tag or f"v{version}",
        title=(data.get("name") or tag or f"v{version}").strip(),
        notes=(data.get("body") or "").strip(),
        html_url=(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases").strip(),
        published_at=(data.get("published_at") or "")[:10],
        installer_url=installer_url,
        installer_name=installer_name,
        installer_size=installer_size,
        zip_url=zip_url,
    )


def fetch_latest_release(repo: str = GITHUB_REPO, timeout: float = 10.0) -> ReleaseInfo:
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"MediaViewer/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise RuntimeError("아직 GitHub에 배포된 릴리스가 없습니다.") from e
        if e.code == 403:
            raise RuntimeError("GitHub API 요청 한도를 초과했습니다. 잠시 후 다시 시도하세요.") from e
        raise RuntimeError(f"GitHub 릴리스 조회 실패 (HTTP {e.code})") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"네트워크 연결에 실패했습니다: {e.reason}") from e
    except (OSError, ValueError) as e:
        raise RuntimeError(f"업데이트 정보를 읽지 못했습니다: {e}") from e
    return parse_release(data)


def download_file(url: str, dest: Path, on_progress=None, cancel_event: threading.Event | None = None,
                  timeout: float = 30.0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": f"MediaViewer/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            with open(part, "wb") as f:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("cancelled")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if on_progress:
                        on_progress(done, total)
        os.replace(part, dest)
        return dest
    except Exception:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
        raise


def launch_installer(installer_path: Path, silent: bool = True) -> None:
    args = [str(installer_path)]
    if silent:
        args.extend(["/SILENT", "/CLOSEAPPLICATIONS", "/FORCECLOSEAPPLICATIONS"])
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        args,
        close_fds=True,
        creationflags=flags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def run_git_pull(repo_dir: Path) -> tuple[bool, str]:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        p = subprocess.run(
            ["git", "pull", "--ff-only"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
            timeout=60,
        )
    except FileNotFoundError:
        return False, "git 명령을 찾을 수 없습니다."
    except subprocess.TimeoutExpired:
        return False, "git pull 시간이 초과되었습니다."
    except OSError as e:
        return False, f"git 실행 실패: {e}"
    out = (p.stdout or "").strip()
    err = (p.stderr or "").strip()
    combined = "\n".join(x for x in (out, err) if x) or ("완료" if p.returncode == 0 else "실패")
    return p.returncode == 0, combined


def restart_source_app() -> None:
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([sys.executable, *sys.argv], close_fds=True, creationflags=flags)


def _fmt_mb(size: int) -> str:
    if size <= 0:
        return ""
    return f"{size / (1024 * 1024):.1f}MB"


# ── 백그라운드 Qt 작업자 ─────────────────────────────────
class UpdateChecker(QObject):
    found = Signal(object)       # ReleaseInfo (새 버전 있음)
    up_to_date = Signal(object)  # ReleaseInfo (최신 버전)
    failed = Signal(str)

    def __init__(self, repo: str = GITHUB_REPO, parent=None):
        super().__init__(parent)
        self.repo = repo
        self._thread: threading.Thread | None = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="UpdateChecker", daemon=True)
        self._thread.start()

    def _run(self):
        try:
            info = fetch_latest_release(self.repo)
        except Exception as e:
            self.failed.emit(str(e))
            return
        if is_newer(info.version, __version__):
            self.found.emit(info)
        else:
            self.up_to_date.emit(info)


class InstallerDownloader(QObject):
    progress = Signal(int, int)  # done, total
    finished = Signal(str)       # downloaded path
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, url: str, filename: str, parent=None):
        super().__init__(parent)
        self.url = url
        self.filename = filename
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="UpdateDownload", daemon=True)
        self._thread.start()

    def cancel(self):
        self._cancel.set()

    def _run(self):
        dest = Path(tempfile.gettempdir()) / "MangaViewerUpdate" / self.filename
        try:
            path = download_file(
                self.url,
                dest,
                on_progress=lambda d, t: self.progress.emit(d, t),
                cancel_event=self._cancel,
            )
            self.finished.emit(str(path))
        except InterruptedError:
            self.cancelled.emit()
        except Exception as e:
            self.failed.emit(f"다운로드 실패: {e}")


class GitPullWorker(QObject):
    finished = Signal(bool, str)

    def __init__(self, repo_dir: Path, parent=None):
        super().__init__(parent)
        self.repo_dir = repo_dir

    def start(self):
        threading.Thread(target=self._run, name="GitPull", daemon=True).start()

    def _run(self):
        ok, msg = run_git_pull(self.repo_dir)
        self.finished.emit(ok, msg)


# ── 업데이트 창 ──────────────────────────────────────────
class UpdateDialog(QDialog):
    quit_requested = Signal()

    def __init__(self, release: ReleaseInfo | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("업데이트 확인")
        self.setMinimumWidth(520)
        theme.apply_dark_titlebar(self)
        self.release: ReleaseInfo | None = release
        self._checker: UpdateChecker | None = None
        self._downloader: InstallerDownloader | None = None
        self._git_worker: GitPullWorker | None = None
        self._silent_install = True
        self._repo_dir = git_repo_root()

        mode_text = "설치 버전" if is_frozen() else ("소스 실행 (Git)" if self._repo_dir else "소스 실행")
        head_row = QHBoxLayout()
        head_row.setSpacing(12)
        logo = QLabel()
        logo.setPixmap(icons.app_pixmap(44))
        head_row.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)
        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        self.ver_label = QLabel(f"MediaViewer v{__version__}  ·  {mode_text}")
        self.ver_label.setStyleSheet("color: #8c94a3; font-size: 12px;")

        self.status_label = QLabel("최신 버전을 확인하는 중…")
        self.status_label.setWordWrap(True)
        f = self.status_label.font()
        f.setBold(True)
        f.setPixelSize(14)
        self.status_label.setFont(f)
        title_col.addWidget(self.status_label)
        title_col.addWidget(self.ver_label)
        head_row.addLayout(title_col, 1)

        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.notes.setMinimumHeight(150)
        self.notes.setPlaceholderText("릴리스 노트가 없습니다.")
        self.notes.hide()

        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.hide()

        # 버튼 영역
        self.update_btn = QPushButton("지금 업데이트")
        self.update_btn.setProperty("primary", True)
        self.update_btn.clicked.connect(self._start_installer_update)
        self.update_btn.hide()

        self.git_btn = QPushButton("Git 업데이트")
        self.git_btn.setToolTip("git pull --ff-only 로 최신 코드를 내려받습니다")
        self.git_btn.clicked.connect(self._start_git_pull)
        self.git_btn.hide()

        self.restart_btn = QPushButton("지금 재시작")
        self.restart_btn.setProperty("primary", True)
        self.restart_btn.clicked.connect(self._restart_source)
        self.restart_btn.hide()

        self.open_btn = QPushButton("릴리스 페이지")
        self.open_btn.clicked.connect(self._open_release_page)
        self.open_btn.hide()

        self.recheck_btn = QPushButton("다시 확인")
        self.recheck_btn.clicked.connect(self.check_now)

        self.close_btn = QPushButton("닫기")
        self.close_btn.clicked.connect(self.reject)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        btn_row.addWidget(self.recheck_btn)
        btn_row.addWidget(self.open_btn)
        btn_row.addStretch()
        btn_row.addWidget(self.git_btn)
        btn_row.addWidget(self.update_btn)
        btn_row.addWidget(self.restart_btn)
        btn_row.addWidget(self.close_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)
        lay.addLayout(head_row)
        lay.addWidget(self.notes)
        lay.addWidget(self.progress)
        lay.addLayout(btn_row)

        if release is not None:
            if is_newer(release.version, __version__):
                self._on_found(release)
            else:
                self._on_up_to_date(release)
        else:
            self.check_now()

    def _set_busy(self, busy: bool, indeterminate: bool = False):
        self.recheck_btn.setEnabled(not busy)
        self.update_btn.setEnabled(not busy)
        self.git_btn.setEnabled(not busy)
        if busy:
            self.progress.setRange(0, 0 if indeterminate else 100)
            self.progress.show()
        else:
            self.progress.hide()

    def check_now(self):
        self.update_btn.hide()
        self.git_btn.hide()
        self.restart_btn.hide()
        self.open_btn.hide()
        self.notes.hide()
        self.status_label.setText("GitHub에서 최신 버전을 확인하는 중…")
        self._set_busy(True, indeterminate=True)

        self._checker = UpdateChecker(GITHUB_REPO)
        self._checker.found.connect(self._on_found)
        self._checker.up_to_date.connect(self._on_up_to_date)
        self._checker.failed.connect(self._on_check_failed)
        self._checker.start()

    def _on_found(self, info: ReleaseInfo):
        self.release = info
        self._set_busy(False)
        date = f" ({info.published_at})" if info.published_at else ""
        self.status_label.setText(f"새 버전 {info.tag}{date} 을 사용할 수 있습니다!")
        self.notes.setPlainText(info.notes or "변경 내역이 등록되지 않았습니다.")
        self.notes.show()
        self.open_btn.show()

        if is_frozen():
            if info.installer_url and sys.platform == "win32":
                size_txt = f" ({_fmt_mb(info.installer_size)})" if info.installer_size else ""
                self.update_btn.setText(f"지금 업데이트{size_txt}")
                self._silent_install = True
                self.update_btn.show()
        else:
            if self._repo_dir:
                self.git_btn.show()
            if info.installer_url and sys.platform == "win32":
                self.update_btn.setText("설치 파일 실행")
                self._silent_install = False
                self.update_btn.show()

    def _on_up_to_date(self, info: ReleaseInfo):
        self.release = info
        self._set_busy(False)
        self.status_label.setText(f"현재 최신 버전입니다 (v{__version__}).")
        if info.notes:
            self.notes.setPlainText(f"[{info.tag}]\n{info.notes}")
            self.notes.show()
        self.open_btn.show()
        if self._repo_dir:
            self.git_btn.setText("Git 업데이트")
            self.git_btn.show()

    def _on_check_failed(self, msg: str):
        self._set_busy(False)
        self.status_label.setText(msg)
        self.open_btn.show()
        if self._repo_dir:
            self.git_btn.setText("Git 업데이트")
            self.git_btn.show()

    def _open_release_page(self):
        url = self.release.html_url if self.release else f"https://github.com/{GITHUB_REPO}/releases"
        QDesktopServices.openUrl(QUrl(url))

    def _start_installer_update(self):
        if not self.release or not self.release.installer_url:
            self._open_release_page()
            return
        self.status_label.setText(f"{self.release.installer_name} 다운로드 중…")
        self._set_busy(True, indeterminate=False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.close_btn.setText("취소")

        self._downloader = InstallerDownloader(self.release.installer_url, self.release.installer_name)
        self._downloader.progress.connect(self._on_download_progress)
        self._downloader.finished.connect(self._on_download_done)
        self._downloader.failed.connect(self._on_download_failed)
        self._downloader.cancelled.connect(self._on_download_cancelled)
        self._downloader.start()

    def _on_download_progress(self, done: int, total: int):
        if total > 0:
            pct = min(100, int(done * 100 / total))
            self.progress.setRange(0, 100)
            self.progress.setValue(pct)
            self.progress.setFormat(f"{pct}%  ({_fmt_mb(done)} / {_fmt_mb(total)})")
        else:
            self.progress.setRange(0, 0)

    def _on_download_done(self, path_str: str):
        self._downloader = None
        self.close_btn.setText("닫기")
        self._set_busy(False)
        try:
            launch_installer(Path(path_str), silent=self._silent_install)
        except OSError as e:
            QMessageBox.warning(self, "설치 실행 실패", f"설치 파일을 실행하지 못했습니다:\n{e}")
            return
        if self._silent_install:
            self.status_label.setText("업데이트를 설치합니다. 프로그램이 자동으로 재실행됩니다…")
            self.accept()
            self.quit_requested.emit()
        else:
            self.status_label.setText("설치 프로그램을 실행했습니다.")

    def _on_download_failed(self, msg: str):
        self._downloader = None
        self.close_btn.setText("닫기")
        self._set_busy(False)
        self.status_label.setText(msg)

    def _on_download_cancelled(self):
        self._downloader = None
        self.close_btn.setText("닫기")
        self._set_busy(False)
        self.status_label.setText("다운로드를 취소했습니다.")

    def _start_git_pull(self):
        if not self._repo_dir:
            return
        self.status_label.setText("git pull 실행 중…")
        self._set_busy(True, indeterminate=True)
        self._git_worker = GitPullWorker(self._repo_dir)
        self._git_worker.finished.connect(self._on_git_done)
        self._git_worker.start()

    def _on_git_done(self, ok: bool, output: str):
        self._git_worker = None
        self._set_busy(False)
        self.notes.setPlainText(output)
        self.notes.show()
        if ok:
            if "Already up to date" in output or "이미 최신" in output:
                self.status_label.setText("이미 최신 코드입니다.")
            else:
                self.status_label.setText("업데이트를 받았습니다. 재시작하면 적용됩니다.")
                self.restart_btn.show()
        else:
            self.status_label.setText("git pull 에 실패했습니다. 아래 내용을 확인하세요.")

    def _restart_source(self):
        try:
            restart_source_app()
        except OSError as e:
            QMessageBox.warning(self, "재시작 실패", f"프로그램을 다시 실행하지 못했습니다:\n{e}")
            return
        self.accept()
        self.quit_requested.emit()

    def done(self, r):
        for worker, sigs in (
            (self._checker, ("found", "up_to_date", "failed")),
            (self._downloader, ("progress", "finished", "failed", "cancelled")),
            (self._git_worker, ("finished",)),
        ):
            if worker is not None:
                for name in sigs:
                    try:
                        getattr(worker, name).disconnect()
                    except RuntimeError:
                        pass
        super().done(r)

    def reject(self):
        if self._downloader is not None:
            self._downloader.cancel()
            return
        super().reject()
