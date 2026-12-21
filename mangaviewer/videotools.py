"""영상: 스캔, 썸네일(PyAV), 외부 플레이어 실행."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from PIL import Image, ImageStat
from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage

from .db import Database
from .sources import is_under
from .thumbs import thumb_dir

VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".flv", ".m4v", ".ts", ".m2ts",
              ".mts", ".mpg", ".mpeg", ".3gp", ".ogv", ".rmvb", ".asf", ".vob"}
VTHUMB_W, VTHUMB_H = 640, 360
AUTO_POSITIONS = (0.12, 0.28, 0.45, 0.62)   # 검은/흰 화면이면 다음 위치로
STRIP_W, STRIP_H = 320, 180
STRIP_POSITIONS = (0.10, 0.25, 0.40, 0.55, 0.70, 0.85)
STRIP_COUNT = len(STRIP_POSITIONS)


def is_video_name(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in VIDEO_EXTS


# ── 썸네일 ───────────────────────────────────────────────
def video_thumb_path(v: dict):
    key = hashlib.sha1(f"v|{v['path']}|{v['mtime']}|{v.get('thumb_pos') or 0:.3f}".encode("utf-8")).hexdigest()
    return thumb_dir() / key[:2] / f"{key}.jpg"


def _boring(img: Image.Image) -> bool:
    """거의 단색(검은 화면, 페이드, 흰 화면)이면 True."""
    stat = ImageStat.Stat(img.convert("L").resize((64, 36)))
    mean, std = stat.mean[0], stat.stddev[0]
    return mean < 18 or mean > 240 or std < 8


def _grab(container, stream, seconds: float):
    tb = stream.time_base
    if seconds > 0 and tb:
        container.seek(int(seconds / tb), stream=stream, backward=True, any_frame=False)
    # 탐색 직후 첫 프레임(가장 가까운 키프레임)을 그대로 쓴다.
    # 정확한 시각까지 디코딩하면 4K 영상에서 수백 프레임을 풀어야 해서 느려진다.
    for frame in container.decode(stream):
        return frame
    return None


def make_video_thumb(v: dict, out: Path) -> dict:
    """영상에서 장면 하나를 뽑아 640x360 이하 JPEG 로 저장하고, 길이·해상도를 돌려준다."""
    import av   # PyAV (FFmpeg 포함 휠)

    with av.open(v["path"]) as c:
        if not c.streams.video:
            raise ValueError("영상 스트림 없음")
        s = c.streams.video[0]
        s.thread_type = "AUTO"
        if c.duration:
            dur = c.duration / 1_000_000
        elif s.duration and s.time_base:
            dur = float(s.duration * s.time_base)
        else:
            dur = 0.0
        w, h = s.codec_context.width, s.codec_context.height
        positions = [v["thumb_pos"]] if v.get("thumb_pos") else AUTO_POSITIONS
        img = None
        for pos in positions:
            try:
                frame = _grab(c, s, dur * pos if dur else 0)
            except Exception:
                frame = None
            if frame is None:
                continue
            tw = min(VTHUMB_W, frame.width)
            th = max(2, round(tw * frame.height / max(1, frame.width)))
            # 디코더 출력 단계에서 바로 줄여서 변환 (4K 영상도 가볍게)
            cand = frame.reformat(width=tw, height=th, format="rgb24").to_image()
            img = cand
            if not _boring(cand):
                break
        if img is None:
            raise ValueError("프레임을 읽지 못함")
    # 세로 영상 등 비율이 다르면 16:9 칸 안에 맞춰 레터박스
    img.thumbnail((VTHUMB_W, VTHUMB_H), Image.Resampling.LANCZOS)
    if abs(img.width / img.height - 16 / 9) > 0.05:
        canvas = Image.new("RGB", (VTHUMB_W, VTHUMB_H), (12, 12, 14))
        canvas.paste(img, ((VTHUMB_W - img.width) // 2, (VTHUMB_H - img.height) // 2))
        img = canvas
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_name(out.name + f".{threading.get_ident()}.tmp")
    img.save(tmp, "JPEG", quality=85)
    os.replace(tmp, out)
    return {"duration": dur, "width": w, "height": h}


# ── 호버 미리보기 스트립 (6컷 스프라이트 JPEG) ──────────────
def video_strip_path(v: dict) -> Path:
    key = hashlib.sha1(f"s|{v['path']}|{v['mtime']}".encode("utf-8")).hexdigest()
    return thumb_dir() / "strips" / key[:2] / f"{key}.jpg"


def make_video_strip(v: dict, out: Path) -> None:
    """영상 6개 구간 장면을 320x180 가로 스프라이트(1920x180) JPEG 한 장으로 저장."""
    import av

    frames: list[Image.Image] = []
    with av.open(v["path"]) as c:
        if not c.streams.video:
            raise ValueError("영상 스트림 없음")
        s = c.streams.video[0]
        s.thread_type = "AUTO"
        if c.duration:
            dur = c.duration / 1_000_000
        elif s.duration and s.time_base:
            dur = float(s.duration * s.time_base)
        else:
            dur = 0.0
        if dur < 1.5:
            raise ValueError("짧은 영상")
        last_img = None
        for pos in STRIP_POSITIONS:
            try:
                frame = _grab(c, s, dur * pos)
            except Exception:
                frame = None
            if frame is not None:
                tw = min(STRIP_W, frame.width)
                th = max(2, round(tw * frame.height / max(1, frame.width)))
                im = frame.reformat(width=tw, height=th, format="rgb24").to_image()
                im.thumbnail((STRIP_W, STRIP_H), Image.Resampling.LANCZOS)
                tile = Image.new("RGB", (STRIP_W, STRIP_H), (12, 12, 14))
                tile.paste(im, ((STRIP_W - im.width) // 2, (STRIP_H - im.height) // 2))
                last_img = tile
            if last_img is not None:
                frames.append(last_img)
    if not frames:
        raise ValueError("미리보기 프레임 없음")
    while len(frames) < STRIP_COUNT:
        frames.append(frames[-1])
    sheet = Image.new("RGB", (STRIP_W * STRIP_COUNT, STRIP_H), (12, 12, 14))
    for i, tile in enumerate(frames[:STRIP_COUNT]):
        sheet.paste(tile, (i * STRIP_W, 0))
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + f".{threading.get_ident()}.tmp")
    sheet.save(tmp, "JPEG", quality=80)
    os.replace(tmp, out)


class PreviewStripLoader(QObject):
    """호버 중인 영상 1개만 백그라운드에서 6컷 미리보기 스트립으로 준비."""

    ready = Signal(int, QImage)   # video id, sprite QImage

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cond = threading.Condition()
        self._pending: dict | None = None
        self._failed: set[int] = set()
        self._stop = False
        self._thread = threading.Thread(target=self._run, name="VideoStrip", daemon=True)
        self._thread.start()

    def request(self, v: dict):
        if v["id"] in self._failed:
            return
        with self._cond:
            self._pending = dict(v)
            self._cond.notify()

    def cancel(self):
        with self._cond:
            self._pending = None

    def shutdown(self):
        with self._cond:
            self._stop = True
            self._pending = None
            self._cond.notify_all()

    def _run(self):
        while True:
            with self._cond:
                while not self._stop and self._pending is None:
                    self._cond.wait()
                if self._stop:
                    return
                v = self._pending
                self._pending = None
            vid = v["id"]
            try:
                out = video_strip_path(v)
                if not out.exists():
                    make_video_strip(v, out)
                img = QImage(str(out))
                if img.isNull():
                    raise ValueError("strip decode failed")
                self.ready.emit(vid, img)
            except Exception:
                self._failed.add(vid)


# ── 스캔 ─────────────────────────────────────────────────
class VideoScanner(QObject):
    progress = Signal(str)
    batch = Signal(list)
    removed = Signal(list)
    finished = Signal(int)

    def __init__(self, roots: list[str]):
        super().__init__()
        self.roots = roots
        self._stop = False
        self._thread: threading.Thread | None = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop = True

    def is_running(self):
        return bool(self._thread and self._thread.is_alive())

    def _run(self):
        db = Database()
        changed = 0
        pending: list[str] = []
        last = time.monotonic()

        def flush():
            nonlocal last
            if pending:
                db.commit()
                rows = [r for r in (db.get_video_by_path(p) for p in pending) if r]
                pending.clear()
                self.batch.emit(rows)
            last = time.monotonic()

        try:
            for root in self.roots:
                if not os.path.isdir(root):
                    continue
                known = db.video_mtimes_under(root)
                seen = set()
                failed_dirs: list[str] = []

                def onerror(e: OSError, _root=root, _failed=failed_dirs):
                    _failed.append(e.filename or _root)

                for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
                    dirnames[:] = [d for d in dirnames if not d.startswith((".", "$"))]
                    for name in filenames:
                        if self._stop:
                            return
                        if name.startswith(".") or not is_video_name(name):
                            continue
                        path = os.path.join(dirpath, name)
                        seen.add(path)
                        try:
                            st = os.stat(path)
                        except OSError:
                            continue
                        if known.get(path) == st.st_mtime:
                            continue
                        rel = os.path.relpath(dirpath, root)
                        folder = "" if rel == "." else rel.replace("\\", "/")
                        db.upsert_video(path, root, Path(name).stem, folder, st.st_size, st.st_mtime)
                        pending.append(path)
                        changed += 1
                        if time.monotonic() - last > 0.4:
                            flush()
                            self.progress.emit(f"영상 스캔 중… {changed}개")
                flush()
                # 잠깐 못 읽은 폴더 아래 영상은 지우지 않는다 (태그·플레이리스트 보호)
                gone = [p for p in known if p not in seen and not is_under(p, failed_dirs)]
                if gone:
                    db.delete_video_paths(gone)
                    db.commit()
                    changed += len(gone)
                    self.removed.emit(gone)
        finally:
            db.close()
            self.finished.emit(changed)


# ── 외부 플레이어 ─────────────────────────────────────────
def find_potplayer() -> str:
    """팟플레이어 실행 파일 위치를 찾는다 (없으면 빈 문자열)."""
    if sys.platform != "win32":
        return ""
    cands = []
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for sub in (r"Software\DAUM\PotPlayer64", r"Software\DAUM\PotPlayer",
                        r"Software\WOW6432Node\DAUM\PotPlayer"):
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        p, _ = winreg.QueryValueEx(k, "ProgramPath")
                        cands.append(p)
                except OSError:
                    pass
    except ImportError:
        pass
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        for exe in ("PotPlayerMini64.exe", "PotPlayerMini.exe", "PotPlayer64.exe", "PotPlayer.exe"):
            cands.append(os.path.join(base, "DAUM", "PotPlayer", exe))
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return ""


def resolve_player(setting: str) -> str:
    if setting and os.path.isfile(setting):
        return setting
    return find_potplayer()


def play(paths: list[str], player_setting: str = "") -> str:
    """영상을 외부 플레이어로 연다. 실제로 쓴 방법을 문자열로 돌려준다."""
    player = resolve_player(player_setting)
    if player:
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([player, *paths], close_fds=True, creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return os.path.basename(player)
    for p in paths[:1]:   # 기본 프로그램은 한 번에 하나만
        QDesktopServices.openUrl(QUrl.fromLocalFile(p))
    return "기본 프로그램"
