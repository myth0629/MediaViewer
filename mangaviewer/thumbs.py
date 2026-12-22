"""표지 썸네일: 디스크 캐시 + 화면 우선(LIFO) 로딩.

- 디스크에는 400x580 JPEG 로 한 번만 만들어 둔다 (다음 실행부터는 디코딩만).
- 메모리에는 '지금 그릴 크기'로 잘라 둔 QImage 만 올리고, 상한은 라이브러리 쪽 LRU 가 관리.
- 요청은 스택(LIFO): 빠르게 스크롤하면 방금 보이는 표지가 먼저 처리되고, 지나간 표지 요청은 버려진다.
"""
from __future__ import annotations

import hashlib
import os
import threading

from PIL import Image
from PySide6.QtCore import QObject, QRect, QSize, Qt, Signal
from PySide6.QtGui import QImage, QImageReader

from .config import data_dir
from .sources import open_source

THUMB_W, THUMB_H = 400, 580
MAX_PENDING = 160   # 이보다 오래된 요청은 버린다 (이미 화면에서 지나감)


def thumb_dir():
    d = data_dir() / "thumbs"
    d.mkdir(exist_ok=True)
    return d


def thumb_path(path: str, mtime: float):
    key = hashlib.sha1(f"{path}|{mtime}".encode("utf-8")).hexdigest()
    return thumb_dir() / key[:2] / f"{key}.jpg"   # 한 폴더에 수천 개가 몰리지 않도록 분산


def _make_disk_thumb(comic: dict, out) -> None:
    with open_source(comic["path"]) as src:
        with src.open_stream(0) as f:
            im = Image.open(f)
            w, h = im.size
            wide = w > h * 1.2
            # JPEG 는 1/2, 1/4, 1/8 크기로 바로 디코딩 → 큰 표지도 몇 ms
            im.draft("RGB", (THUMB_W * 2 if wide else THUMB_W, THUMB_H))
            im.load()
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    w, h = im.size
    if wide:   # 펼침면 표지는 오른쪽 절반
        im = im.crop((w // 2, 0, w, h))
    im = im.convert("RGB")
    im.thumbnail((THUMB_W, THUMB_H), Image.Resampling.LANCZOS)
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_name(out.name + f".{threading.get_ident()}.tmp")
    im.save(tmp, "JPEG", quality=86)
    os.replace(tmp, out)


def _load_cover(path, tw: int, th: int) -> QImage:
    """디스크 썸네일을 표지 칸(tw x th)에 꽉 차게 잘라 정확히 그 크기로 만든다."""
    reader = QImageReader(str(path))
    src = reader.size()
    if not src.isValid():
        return QImage()
    scale = max(tw / src.width(), th / src.height())
    sw, sh = max(1, round(src.width() * scale)), max(1, round(src.height() * scale))
    reader.setScaledSize(QSize(sw, sh))
    img = reader.read()
    if img.isNull():
        return img
    x, y = (sw - tw) // 2, (sh - th) // 2
    return img.copy(QRect(x, y, tw, th)).convertToFormat(QImage.Format.Format_RGB32)


def _comic_thumb_path(c: dict):
    return thumb_path(c["path"], c["mtime"])


class ThumbnailLoader(QObject):
    ready = Signal(int, int, QImage)   # item id, 요청 폭, 이미지
    meta = Signal(int, dict)           # 썸네일을 만들며 알아낸 정보 (영상 길이 등)

    def __init__(self, parent=None, threads: int | None = None, maker=None, path_fn=None):
        super().__init__(parent)
        self._maker = maker or _make_disk_thumb
        self._path_fn = path_fn or _comic_thumb_path
        self._cond = threading.Condition()
        self._stack: dict[int, tuple] = {}     # 삽입 순서 = 요청 순서, 끝이 최신
        self._busy: set[int] = set()
        self._failed: set[int] = set()
        self._stop = False
        # 화면 요청이 없을 때 디스크 썸네일을 미리 만들어 두는 목록 (스레드 1개만 사용)
        self._prewarm: list[dict] = []
        self._prewarming: int | None = None    # 미리 만드는 중인 항목 id
        n = threads or max(2, min(4, (os.cpu_count() or 4) - 1))
        self._threads = [threading.Thread(target=self._run, daemon=True, name=f"thumb{i}") for i in range(n)]
        for t in self._threads:
            t.start()

    def request(self, comic: dict, tw: int, th: int):
        cid = comic["id"]
        if cid in self._failed:
            return
        with self._cond:
            if cid in self._busy:
                return
            self._stack.pop(cid, None)              # 다시 요청되면 맨 위로
            self._stack[cid] = (comic, tw, th)
            while len(self._stack) > MAX_PENDING:   # 가장 오래된 요청 폐기
                self._stack.pop(next(iter(self._stack)))
            self._cond.notify()

    def prewarm(self, comics: list[dict]):
        """디스크 썸네일이 없는 권을 쉬는 시간에 미리 만든다. 다음 스크롤부터는 디코딩만 하면 됨."""
        with self._cond:
            self._prewarm = list(reversed(comics))   # pop() 이 앞쪽(정렬 순서)부터 꺼내도록
            self._cond.notify_all()

    def cancel_all(self):
        with self._cond:
            self._stack.clear()

    def shutdown(self):
        with self._cond:
            self._stop = True
            self._stack.clear()
            self._prewarm.clear()
            self._cond.notify_all()

    def has_failed(self, cid: int) -> bool:
        return cid in self._failed

    def forget(self, cid: int):
        self._failed.discard(cid)

    def _next_request(self) -> int | None:
        """가장 최신 요청. 미리 만드는 중인 항목은 끝날 때까지 미룬다 (같은 파일을 둘이 쓰면 실패한다)."""
        return next((cid for cid in reversed(self._stack) if cid != self._prewarming), None)

    def _run(self):
        while True:
            with self._cond:
                while not self._stop and (cid := self._next_request()) is None and (
                        self._prewarming is not None or not self._prewarm):
                    self._cond.wait()
                if self._stop:
                    return
                if cid is None:                # 화면 요청이 없을 때만 미리 만들기
                    comic = self._prewarm.pop()
                    if comic["id"] in self._busy:   # 화면 요청으로 이미 만드는 중
                        continue
                    self._prewarming = comic["id"]
                else:
                    comic = None
                    req, tw, th = self._stack.pop(cid)
                    self._busy.add(cid)
            if comic is not None:
                try:
                    out = self._path_fn(comic)
                    if not out.exists():
                        info = self._maker(comic, out)
                        if isinstance(info, dict):
                            self.meta.emit(comic["id"], info)
                except Exception:
                    self._failed.add(comic["id"])
                finally:
                    with self._cond:
                        self._prewarming = None
                        self._cond.notify_all()
                continue
            comic = req
            try:
                out = self._path_fn(comic)
                if not out.exists():
                    info = self._maker(comic, out)
                    if isinstance(info, dict):
                        self.meta.emit(cid, info)
                img = _load_cover(out, tw, th)
                if img.isNull():
                    raise ValueError("thumbnail decode failed")
                self._failed.discard(cid)
                self.ready.emit(cid, tw, img)
            except Exception:
                self._failed.add(cid)
            finally:
                with self._cond:
                    self._busy.discard(cid)
