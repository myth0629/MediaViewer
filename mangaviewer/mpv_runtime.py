"""앱 내 libmpv 런타임(%APPDATA%\\MangaViewer\\mpv\\libmpv-2.dll) 설치·제거 및 ctypes 래퍼.

외부 파이썬 패키지(python-mpv 등) 없이 표준 ctypes 만으로 libmpv-2.dll 을 직접 로드하고,
Windows Direct3D 11 파이프라인(d3d11vpp) 기반 NVIDIA RTX Video Super Resolution 을 지원한다.
"""
from __future__ import annotations

import ctypes
from ctypes import (POINTER, Structure, c_char_p, c_double, c_int, c_int64, c_uint32, c_uint64,
                    c_void_p)
import json
import locale
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QVBoxLayout)

from . import icons, theme
from .config import data_dir

MPV_REPOS = (
    "shinchiro/mpv-winbuild-cmake",
    "zhongfly/mpv-winbuild",
)

# ── libmpv C 상수 ──────────────────────────────────────────
MPV_FORMAT_NONE = 0
MPV_FORMAT_STRING = 1
MPV_FORMAT_OSD_STRING = 2
MPV_FORMAT_FLAG = 3
MPV_FORMAT_INT64 = 4
MPV_FORMAT_DOUBLE = 5

MPV_EVENT_NONE = 0
MPV_EVENT_SHUTDOWN = 1
MPV_EVENT_LOG_MESSAGE = 2
MPV_EVENT_START_FILE = 6
MPV_EVENT_END_FILE = 7
MPV_EVENT_FILE_LOADED = 8
MPV_EVENT_PROPERTY_CHANGE = 22


class _MpvEventProperty(Structure):
    _fields_ = [
        ("name", c_char_p),
        ("format", c_int),
        ("data", c_void_p),
    ]


class _MpvEventLogMessage(Structure):
    _fields_ = [
        ("prefix", c_char_p),
        ("level", c_char_p),
        ("text", c_char_p),
        ("log_level", c_int),
    ]


class _MpvEventEndFile(Structure):
    _fields_ = [
        ("reason", c_int),
        ("error", c_int),
    ]


class _MpvEvent(Structure):
    _fields_ = [
        ("event_id", c_int),
        ("error", c_int),
        ("reply_userdata", c_uint64),
        ("data", c_void_p),
    ]


# ── 경로 & 탐지 ────────────────────────────────────────────
def mpv_dir() -> Path:
    return data_dir() / "mpv"


def mpv_dll_path() -> Path:
    if sys.platform == "win32":
        return mpv_dir() / "libmpv-2.dll"
    return mpv_dir() / "libmpv.so"


def find_libmpv() -> str | None:
    """설치된 libmpv 공유 라이브러리 경로를 찾는다."""
    candidates: list[Path] = [mpv_dll_path()]
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "libmpv-2.dll")
    else:
        candidates.append(Path(__file__).resolve().parent.parent / "libmpv-2.dll")
    for p in candidates:
        if p.is_file():
            return str(p)
    if sys.platform == "win32":
        for name in ("libmpv-2.dll", "mpv-2.dll"):
            found = shutil.which(name)
            if found:
                return found
    return None


def is_mpv_installed() -> bool:
    return find_libmpv() is not None


def remove_mpv_runtime() -> None:
    d = mpv_dir()
    if d.exists():
        shutil.rmtree(d, ignore_errors=False)


# ── libmpv ctypes 바인딩 ───────────────────────────────────
def _load_dll(dll_path: str):
    if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(os.path.dirname(os.path.abspath(dll_path)))
        except OSError:
            pass
    lib = ctypes.CDLL(dll_path)

    lib.mpv_client_api_version.restype = c_uint64
    lib.mpv_client_api_version.argtypes = []

    lib.mpv_create.restype = c_void_p
    lib.mpv_create.argtypes = []

    lib.mpv_initialize.restype = c_int
    lib.mpv_initialize.argtypes = [c_void_p]

    lib.mpv_terminate_destroy.restype = None
    lib.mpv_terminate_destroy.argtypes = [c_void_p]

    lib.mpv_set_option_string.restype = c_int
    lib.mpv_set_option_string.argtypes = [c_void_p, c_char_p, c_char_p]

    lib.mpv_set_property_string.restype = c_int
    lib.mpv_set_property_string.argtypes = [c_void_p, c_char_p, c_char_p]

    lib.mpv_set_property.restype = c_int
    lib.mpv_set_property.argtypes = [c_void_p, c_char_p, c_int, c_void_p]

    lib.mpv_get_property.restype = c_int
    lib.mpv_get_property.argtypes = [c_void_p, c_char_p, c_int, c_void_p]

    lib.mpv_get_property_string.restype = c_void_p
    lib.mpv_get_property_string.argtypes = [c_void_p, c_char_p]

    lib.mpv_free.restype = None
    lib.mpv_free.argtypes = [c_void_p]

    lib.mpv_command.restype = c_int
    lib.mpv_command.argtypes = [c_void_p, POINTER(c_char_p)]

    lib.mpv_observe_property.restype = c_int
    lib.mpv_observe_property.argtypes = [c_void_p, c_uint64, c_char_p, c_int]

    lib.mpv_request_log_messages.restype = c_int
    lib.mpv_request_log_messages.argtypes = [c_void_p, c_char_p]

    lib.mpv_wait_event.restype = POINTER(_MpvEvent)
    lib.mpv_wait_event.argtypes = [c_void_p, c_double]

    lib.mpv_wakeup.restype = None
    lib.mpv_wakeup.argtypes = [c_void_p]

    lib.mpv_error_string.restype = c_char_p
    lib.mpv_error_string.argtypes = [c_int]
    return lib


def build_vsr_vf(scale: float = 2.0) -> str:
    """mpv d3d11vpp NVIDIA RTX VSR 필터 문자열."""
    sc = max(1.1, min(4.0, float(scale)))
    # format=nv12 를 명시하면 10bit SDR 영상에서도 RTX VSR 이 정상 동작
    return f"d3d11vpp=scale={sc:g}:scaling-mode=nvidia"


class MpvEngine(QObject):
    """Qt 시그널로 상태를 전달하는 내장 libmpv 재생 엔진."""

    position_changed = Signal(float)
    duration_changed = Signal(float)
    paused_changed = Signal(bool)
    volume_changed = Signal(float)
    mute_changed = Signal(bool)
    speed_changed = Signal(float)
    video_size_changed = Signal(int, int)
    file_loaded = Signal()
    eof_reached = Signal()
    end_file = Signal(int, int)        # reason, error
    tracks_changed = Signal(list)
    vsr_active_changed = Signal(bool, str)
    log_message = Signal(str, str)     # level, text

    def __init__(self, wid: int, dll_path: str | None = None, vsr_enabled: bool = True,
                 vsr_scale: float = 2.0, volume: int = 80, parent=None):
        super().__init__(parent)
        path = dll_path or find_libmpv()
        if not path:
            raise FileNotFoundError("libmpv-2.dll 을 찾을 수 없습니다.")
        try:
            locale.setlocale(locale.LC_NUMERIC, "C")
        except locale.Error:
            pass
        self._lib = _load_dll(path)
        self._lock = threading.RLock()
        self._closed = False
        self._vsr_enabled = bool(vsr_enabled)
        self._vsr_scale = float(vsr_scale)
        self._vw = 0
        self._vh = 0
        self._vsr_failed = False

        ctx = self._lib.mpv_create()
        if not ctx:
            raise RuntimeError("mpv_create 실패")
        self._ctx = ctx

        # 기본 렌더링/하드웨어 디코딩 설정 (Windows D3D11 + RTX VSR 호환)
        opts = [
            ("wid", str(int(wid))),
            ("vo", "gpu"),
            ("gpu-api", "d3d11"),
            ("gpu-context", "d3d11"),
            ("hwdec", "d3d11va"),
            ("hwdec-codecs", "all"),
            ("keep-open", "yes"),
            ("osc", "no"),
            ("osd-bar", "no"),
            ("osd-level", "0"),
            ("input-default-bindings", "no"),
            ("input-vo-keyboard", "no"),
            ("input-cursor", "no"),
            ("window-dragging", "no"),
            ("cursor-autohide", "no"),
            ("volume", str(max(0, min(130, int(volume))))),
            ("volume-max", "130"),
            ("sub-auto", "fuzzy"),
            ("audio-file-auto", "fuzzy"),
            ("screenshot-format", "png"),
            ("ytdl", "no"),
        ]
        if self._vsr_enabled:
            opts.append(("vf", build_vsr_vf(self._vsr_scale)))

        for k, v in opts:
            self._lib.mpv_set_option_string(ctx, k.encode("utf-8"), v.encode("utf-8"))

        rc = self._lib.mpv_initialize(ctx)
        if rc < 0:
            err = self._err_str(rc)
            self._lib.mpv_terminate_destroy(ctx)
            self._ctx = None
            raise RuntimeError(f"mpv 초기화 실패: {err}")

        self._lib.mpv_request_log_messages(ctx, b"warn")

        # 속성 변화 감시
        for name, fmt in (
            ("time-pos", MPV_FORMAT_DOUBLE),
            ("duration", MPV_FORMAT_DOUBLE),
            ("pause", MPV_FORMAT_FLAG),
            ("volume", MPV_FORMAT_DOUBLE),
            ("mute", MPV_FORMAT_FLAG),
            ("speed", MPV_FORMAT_DOUBLE),
            ("video-params/w", MPV_FORMAT_INT64),
            ("video-params/h", MPV_FORMAT_INT64),
            ("eof-reached", MPV_FORMAT_FLAG),
            ("track-list/count", MPV_FORMAT_INT64),
        ):
            self._lib.mpv_observe_property(ctx, 0, name.encode("utf-8"), fmt)

        self._thread = threading.Thread(target=self._event_loop, name="MpvEventLoop", daemon=True)

    def start(self):
        """시그널 연결이 끝난 뒤 이벤트 루프를 시작한다 (초기 속성 이벤트 유실 방지)."""
        if not self._thread.is_alive() and not self._closed:
            self._thread.start()

    def _err_str(self, code: int) -> str:
        raw = self._lib.mpv_error_string(code)
        return raw.decode("utf-8", "replace") if raw else str(code)

    # ── 제어 API ──────────────────────────────────────────
    def command(self, *args: str) -> int:
        with self._lock:
            if self._closed or not self._ctx:
                return -1
            arr = (c_char_p * (len(args) + 1))(*[str(a).encode("utf-8") for a in args], None)
            return self._lib.mpv_command(self._ctx, arr)

    def set_property_str(self, name: str, val: str) -> int:
        with self._lock:
            if self._closed or not self._ctx:
                return -1
            return self._lib.mpv_set_property_string(self._ctx, name.encode("utf-8"), str(val).encode("utf-8"))

    def set_flag(self, name: str, val: bool) -> int:
        with self._lock:
            if self._closed or not self._ctx:
                return -1
            v = c_int(1 if val else 0)
            return self._lib.mpv_set_property(self._ctx, name.encode("utf-8"), MPV_FORMAT_FLAG, ctypes.byref(v))

    def set_double(self, name: str, val: float) -> int:
        with self._lock:
            if self._closed or not self._ctx:
                return -1
            v = c_double(float(val))
            return self._lib.mpv_set_property(self._ctx, name.encode("utf-8"), MPV_FORMAT_DOUBLE, ctypes.byref(v))

    def get_property_str(self, name: str) -> str | None:
        with self._lock:
            if self._closed or not self._ctx:
                return None
            ptr = self._lib.mpv_get_property_string(self._ctx, name.encode("utf-8"))
            if not ptr:
                return None
            try:
                return ctypes.cast(ptr, c_char_p).value.decode("utf-8", "replace")
            finally:
                self._lib.mpv_free(ptr)

    def get_flag(self, name: str, default: bool = False) -> bool:
        with self._lock:
            if self._closed or not self._ctx:
                return default
            v = c_int(0)
            rc = self._lib.mpv_get_property(self._ctx, name.encode("utf-8"), MPV_FORMAT_FLAG, ctypes.byref(v))
            return bool(v.value) if rc >= 0 else default

    def get_double(self, name: str, default: float = 0.0) -> float:
        with self._lock:
            if self._closed or not self._ctx:
                return default
            v = c_double(0.0)
            rc = self._lib.mpv_get_property(self._ctx, name.encode("utf-8"), MPV_FORMAT_DOUBLE, ctypes.byref(v))
            return float(v.value) if rc >= 0 else default

    def get_tracks(self) -> list[dict]:
        raw = self.get_property_str("track-list")
        if not raw:
            return []
        try:
            data = json.loads(raw)
            return data if isinstance(data, list) else []
        except ValueError:
            return []

    def load_file(self, path: str, start_sec: float = 0.0, paused: bool = False):
        self._vsr_failed = False
        self.set_flag("pause", paused)
        if start_sec > 1.0:
            self.set_property_str("start", f"+{start_sec:.2f}")
        else:
            self.set_property_str("start", "none")
        self.command("loadfile", path, "replace")

    def stop(self):
        self.command("stop")

    def set_paused(self, paused: bool):
        self.set_flag("pause", paused)

    def seek(self, seconds: float, relative: bool = False):
        mode = "relative" if relative else "absolute"
        self.command("seek", f"{seconds:.3f}", mode)

    def frame_step(self, forward: bool = True):
        self.command("frame-step" if forward else "frame-back-step")

    def set_volume(self, vol: float):
        self.set_double("volume", max(0.0, min(130.0, vol)))

    def set_mute(self, muted: bool):
        self.set_flag("mute", muted)

    def set_speed(self, speed: float):
        self.set_double("speed", max(0.25, min(4.0, speed)))

    def set_loop_file(self, loop: bool):
        self.set_property_str("loop-file", "inf" if loop else "no")

    def set_vsr(self, enabled: bool, scale: float | None = None):
        self._vsr_enabled = bool(enabled)
        if scale is not None:
            self._vsr_scale = max(1.1, min(4.0, float(scale)))
        self._vsr_failed = False
        if self._vsr_enabled:
            rc = self.set_property_str("vf", build_vsr_vf(self._vsr_scale))
            if rc < 0:
                self._vsr_failed = True
                self.set_property_str("vf", "")
                self.vsr_active_changed.emit(False, f"VSR 적용 실패 ({self._err_str(rc)})")
                return
            self.vsr_active_changed.emit(True, f"RTX VSR ×{self._vsr_scale:g}")
        else:
            self.set_property_str("vf", "")
            self.vsr_active_changed.emit(False, "HW D3D11")

    def is_vsr_filter_active(self) -> bool:
        vf = self.get_property_str("vf") or ""
        return "d3d11vpp" in vf and not self._vsr_failed

    def shutdown(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            ctx = self._ctx
            if ctx:
                try:
                    self._lib.mpv_wakeup(ctx)
                except Exception:
                    pass
        if self._thread.is_alive():
            self._thread.join(timeout=2.5)
        with self._lock:
            ctx, self._ctx = self._ctx, None
        if ctx:
            try:
                self._lib.mpv_terminate_destroy(ctx)
            except Exception:
                pass

    # ── 이벤트 스레드 ──────────────────────────────────────
    def _event_loop(self):
        while not self._closed:
            ctx = self._ctx
            if not ctx:
                break
            ev_p = self._lib.mpv_wait_event(ctx, 0.2)
            if not ev_p:
                continue
            ev = ev_p.contents
            eid = ev.event_id
            if eid == MPV_EVENT_NONE:
                continue
            if eid == MPV_EVENT_SHUTDOWN:
                break
            if eid == MPV_EVENT_FILE_LOADED:
                self.file_loaded.emit()
                self.tracks_changed.emit(self.get_tracks())
                self._emit_vsr_status()
            elif eid == MPV_EVENT_END_FILE and ev.data:
                ef = ctypes.cast(ev.data, POINTER(_MpvEventEndFile)).contents
                self.end_file.emit(int(ef.reason), int(ef.error))
            elif eid == MPV_EVENT_LOG_MESSAGE and ev.data:
                lm = ctypes.cast(ev.data, POINTER(_MpvEventLogMessage)).contents
                lvl = lm.level.decode("utf-8", "replace") if lm.level else ""
                txt = lm.text.decode("utf-8", "replace").strip() if lm.text else ""
                pref = lm.prefix.decode("utf-8", "replace") if lm.prefix else ""
                if txt:
                    self.log_message.emit(lvl, f"[{pref}] {txt}")
                    # d3d11vpp 필터가 지원되지 않거나 실패하면 자동 폴백 알림
                    if "d3d11vpp" in pref.lower() or "d3d11vpp" in txt.lower():
                        if lvl in ("error", "fatal") and self._vsr_enabled:
                            self._vsr_failed = True
                            self.vsr_active_changed.emit(False, "VSR 미지원 (HW D3D11)")
            elif eid == MPV_EVENT_PROPERTY_CHANGE and ev.data:
                prop = ctypes.cast(ev.data, POINTER(_MpvEventProperty)).contents
                if not prop.name or not prop.data:
                    continue
                name = prop.name.decode("utf-8", "replace")
                fmt = prop.format
                if fmt == MPV_FORMAT_DOUBLE:
                    val = ctypes.cast(prop.data, POINTER(c_double)).contents.value
                    if name == "time-pos":
                        self.position_changed.emit(float(val))
                    elif name == "duration":
                        self.duration_changed.emit(float(val))
                    elif name == "volume":
                        self.volume_changed.emit(float(val))
                    elif name == "speed":
                        self.speed_changed.emit(float(val))
                elif fmt == MPV_FORMAT_FLAG:
                    val = bool(ctypes.cast(prop.data, POINTER(c_int)).contents.value)
                    if name == "pause":
                        self.paused_changed.emit(val)
                    elif name == "mute":
                        self.mute_changed.emit(val)
                    elif name == "eof-reached" and val:
                        self.eof_reached.emit()
                elif fmt == MPV_FORMAT_INT64:
                    val = int(ctypes.cast(prop.data, POINTER(c_int64)).contents.value)
                    if name == "video-params/w":
                        self._vw = val
                        if self._vw > 0 and self._vh > 0:
                            self.video_size_changed.emit(self._vw, self._vh)
                    elif name == "video-params/h":
                        self._vh = val
                        if self._vw > 0 and self._vh > 0:
                            self.video_size_changed.emit(self._vw, self._vh)
                    elif name == "track-list/count":
                        self.tracks_changed.emit(self.get_tracks())

    def _emit_vsr_status(self):
        if self._vsr_enabled and not self._vsr_failed:
            self.vsr_active_changed.emit(True, f"RTX VSR ×{self._vsr_scale:g}")
        else:
            self.vsr_active_changed.emit(False, "HW D3D11")


# ── Windows 창 마우스 투과 헬퍼 ─────────────────────────────
def make_child_windows_mouse_transparent(parent_hwnd: int) -> None:
    """mpv 가 생성한 네이티브 자식 창이 마우스 입력을 가로채지 않도록 비활성화.

    클릭·더블클릭·휠·마우스 사이드 버튼 이벤트가 Qt VideoSurface 로 그대로 전달된다.
    """
    if sys.platform != "win32" or not parent_hwnd:
        return
    user32 = ctypes.windll.user32
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, c_void_p, c_void_p)

    def _cb(hwnd, _lparam):
        user32.EnableWindow(hwnd, False)
        return True

    cb = WNDENUMPROC(_cb)
    user32.EnumChildWindows(c_void_p(parent_hwnd), cb, 0)


# ── libmpv 원클릭 설치 작업자 & 다이얼로그 ──────────────────
def _find_mpv_release_asset() -> tuple[str, str, int]:
    """(다운로드 URL, 파일명, 바이트 크기) 반환."""
    last_err = None
    for repo in MPV_REPOS:
        try:
            req = urllib.request.Request(
                f"https://api.github.com/repos/{repo}/releases/latest",
                headers={"User-Agent": "MediaViewer", "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                rel = json.loads(resp.read().decode("utf-8"))
            assets = rel.get("assets") or []
            # v3(AVX2) 우선, 없으면 기본 x86_64 dev 빌드 선택 (lgpl 제외하여 전체 코덱 포함)
            dev = [a for a in assets
                   if "mpv-dev-" in a["name"].lower()
                   and "x86_64" in a["name"].lower()
                   and "lgpl" not in a["name"].lower()
                   and a["name"].lower().endswith(".7z")]
            if not dev:
                dev = [a for a in assets
                       if "mpv-dev-" in a["name"].lower()
                       and "x86_64" in a["name"].lower()
                       and a["name"].lower().endswith(".7z")]
            if dev:
                v3 = [a for a in dev if "-v3-" in a["name"].lower()]
                pick = v3[0] if v3 else dev[0]
                return pick["browser_download_url"], pick["name"], int(pick.get("size") or 0)
        except Exception as e:
            last_err = e
    raise RuntimeError(f"libmpv 최신 릴리스를 찾지 못했습니다: {last_err}")


class MpvInstallWorker(QObject):
    step = Signal(str, int)
    log = Signal(str)
    finished = Signal(bool, str)

    def __init__(self):
        super().__init__()
        self._cancel = threading.Event()

    def start(self):
        threading.Thread(target=self._run, name="MpvInstaller", daemon=True).start()

    def cancel(self):
        self._cancel.set()

    def _run(self):
        tmp_dir = None
        try:
            if sys.platform != "win32":
                raise RuntimeError("자동 설치는 Windows 에서만 지원합니다. 시스템에 libmpv 를 설치해 주세요.")

            self.step.emit("1/3 · 최신 libmpv 릴리스 확인 중…", 5)
            url, name, size = _find_mpv_release_asset()
            mb = f" ({size / 1048576:.1f}MB)" if size else ""
            self.log.emit(f"패키지 발견: {name}{mb}")
            self.log.emit(f"URL: {url}")

            tmp_dir = Path(tempfile.mkdtemp(prefix="mediaviewer_mpv_"))
            archive = tmp_dir / name

            self.step.emit(f"2/3 · {name} 다운로드 중…", 10)
            req = urllib.request.Request(url, headers={"User-Agent": "MediaViewer"})
            with urllib.request.urlopen(req, timeout=45) as resp, open(archive, "wb") as f:
                total = int(resp.headers.get("Content-Length") or size or 0)
                done = 0
                while True:
                    if self._cancel.is_set():
                        raise InterruptedError("설치를 취소했습니다.")
                    chunk = resp.read(131072)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if total > 0:
                        pct = 10 + int(done * 65 / total)
                        self.step.emit(f"2/3 · 다운로드 중… ({done / 1048576:.1f} / {total / 1048576:.1f} MB)", pct)

            self.step.emit("3/3 · libmpv-2.dll 압축 해제 및 검증 중…", 80)
            self.log.emit("Windows 내장 tar 로 압축을 푸는 중…")
            extract_dir = tmp_dir / "extracted"
            extract_dir.mkdir()
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            p = subprocess.run(
                ["tar", "-xf", str(archive), "-C", str(extract_dir)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=flags, timeout=120,
            )
            if p.returncode != 0:
                raise RuntimeError(f"압축 해제 실패: {(p.stderr or p.stdout).strip()}")

            dll_src = next((cand for cand in extract_dir.rglob("libmpv-2.dll") if cand.is_file()), None)
            if dll_src is None:
                dll_src = next((cand for cand in extract_dir.rglob("mpv-2.dll") if cand.is_file()), None)
            if dll_src is None:
                raise RuntimeError("압축 파일 안에서 libmpv-2.dll 을 찾지 못했습니다.")

            dest = mpv_dll_path()
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp_dll = dest.with_suffix(".dll.tmp")
            shutil.copy2(dll_src, tmp_dll)
            os.replace(tmp_dll, dest)

            # DLL 로드 검증
            lib = _load_dll(str(dest))
            ver = lib.mpv_client_api_version()
            major, minor = (ver >> 16) & 0xFFFF, ver & 0xFFFF
            self.log.emit(f"설치 완료: {dest} (API v{major}.{minor}, {dest.stat().st_size / 1048576:.1f} MB)")

            self.step.emit("libmpv 설치 완료!", 100)
            self.finished.emit(True, f"libmpv 내장 플레이어 설치 완료 (API v{major}.{minor})")
        except InterruptedError as e:
            self.finished.emit(False, str(e))
        except Exception as e:
            self.finished.emit(False, f"설치 실패: {e}")
        finally:
            if tmp_dir and tmp_dir.exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)


class MpvInstallDialog(QDialog):
    installed = Signal()

    def __init__(self, parent=None, auto_start: bool = False):
        super().__init__(parent)
        self.setWindowTitle("내장 영상 플레이어 (libmpv) 설치")
        self.setMinimumSize(520, 360)
        theme.apply_dark_titlebar(self)
        self._worker: MpvInstallWorker | None = None

        head_row = QHBoxLayout()
        head_row.setSpacing(12)
        logo = QLabel()
        logo.setPixmap(icons.app_pixmap(42))
        head_row.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setSpacing(3)
        self.status = QLabel("libmpv 내장 영상 플레이어 런타임 설치")
        f = self.status.font(); f.setBold(True); f.setPixelSize(14); self.status.setFont(f)
        self.sub = QLabel("NVIDIA RTX VSR (D3D11) · ASS 자막 · 하드웨어 가속 지원  ·  다운로드 약 35MB (설치 약 120MB)")
        self.sub.setStyleSheet("color: #8c94a3; font-size: 12px;")
        self.sub.setWordWrap(True)
        col.addWidget(self.status)
        col.addWidget(self.sub)
        head_row.addLayout(col, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.hide()

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.log_view.setPlainText(
            "앱 전용 폴더(%APPDATA%\\MangaViewer\\mpv)에 최신 libmpv-2.dll 을 다운로드합니다.\n\n"
            "• 앱을 새 버전으로 업데이트해도 설치된 libmpv 는 그대로 유지됩니다.\n"
            "• NVIDIA 제어판 / NVIDIA App 에서 'RTX Video Super Resolution' 이 켜져 있으면\n"
            "  영상 재생 시 RTX VSR 업스케일이 자동으로 적용됩니다.\n"
            "• 언제든 설정에서 삭제하거나 외부 플레이어(팟플레이어)로 전환할 수 있습니다."
        )

        self.start_btn = QPushButton("설치 시작")
        self.start_btn.setProperty("primary", True)
        self.start_btn.clicked.connect(self._start)

        self.close_btn = QPushButton("닫기")
        self.close_btn.clicked.connect(self.reject)

        btns = QHBoxLayout()
        btns.addStretch()
        btns.addWidget(self.start_btn)
        btns.addWidget(self.close_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addLayout(head_row)
        lay.addWidget(self.progress)
        lay.addWidget(self.log_view, 1)
        lay.addLayout(btns)

        if auto_start:
            from PySide6.QtCore import QTimer
            QTimer.singleShot(100, self._start)

    def _start(self):
        self.start_btn.setEnabled(False)
        self.close_btn.setText("취소")
        self.log_view.clear()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.show()

        self._worker = MpvInstallWorker()
        self._worker.step.connect(self._on_step)
        self._worker.log.connect(self._on_log)
        self._worker.finished.connect(self._on_finished)
        self._worker.start()

    def _on_step(self, text: str, pct: int):
        self.status.setText(text)
        if pct < 0:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(pct)

    def _on_log(self, line: str):
        self.log_view.appendPlainText(line)

    def _on_finished(self, ok: bool, msg: str):
        self._worker = None
        self.close_btn.setText("닫기")
        self.status.setText(msg)
        if ok:
            self.progress.setRange(0, 100)
            self.progress.setValue(100)
            self.start_btn.hide()
            self.installed.emit()
        else:
            self.progress.hide()
            self.start_btn.setText("다시 시도")
            self.start_btn.setEnabled(True)

    def done(self, r):
        if self._worker is not None:
            for name in ("step", "log", "finished"):
                try:
                    getattr(self._worker, name).disconnect()
                except RuntimeError:
                    pass
        super().done(r)

    def reject(self):
        if self._worker is not None:
            ans = QMessageBox.question(self, "설치 취소", "진행 중인 libmpv 설치를 중단할까요?")
            if ans == QMessageBox.StandardButton.Yes:
                self._worker.cancel()
                self.close_btn.setEnabled(False)
                self.status.setText("설치 중단 중…")
            return
        super().reject()
