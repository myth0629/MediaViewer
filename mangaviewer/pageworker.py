"""리더용 백그라운드 작업자: 페이지 디코딩, 크기 측정, 표시 크기에 맞춘 렌더링(업스케일 포함).

VSR(CUDA) 컨텍스트는 이 스레드 하나에서만 만들고 쓴다.
"""
from __future__ import annotations

import threading
import traceback
from collections import OrderedDict

from PIL import Image
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from .sources import decode, measure, open_source
from .upscale import LanczosUpscaler, VsrUpscaler, create_upscaler, resize_hq


def pil_to_qimage(img: Image.Image) -> QImage:
    w, h = img.size
    if img.mode == "L":
        q = QImage(img.tobytes(), w, h, w, QImage.Format.Format_Grayscale8)
    else:
        if img.mode != "RGB":
            img = img.convert("RGB")
        q = QImage(img.tobytes(), w, h, w * 3, QImage.Format.Format_RGB888)
    return q.copy()  # 파이썬 바이트 버퍼와 분리


def _pil_bytes(img: Image.Image) -> int:
    return img.width * img.height * len(img.getbands())


class PageWorker(QObject):
    CACHE_BYTES = 256 * 1024 * 1024

    opened = Signal(int, int)                       # token, page_count
    failed = Signal(int, str)                       # token, message
    sizes_ready = Signal(int, list)                 # token, [(w, h), ...]
    decoded = Signal(int, int, QImage)              # token, index, 원본
    rendered = Signal(int, int, int, int, QImage, str)  # token, index, w, h, 이미지, 방식
    status = Signal(str, list)                      # 업스케일러 상태, VSR 품질 목록

    def __init__(self):
        super().__init__()
        self._cond = threading.Condition()
        self._jobs: list[tuple] = []
        self._open_req: tuple | None = None
        self._config_req: tuple | None = None
        self._config_done = threading.Event()
        self._source_closed = threading.Event()   # 열린 권(zip 핸들)이 없을 때 set
        self._source_closed.set()
        self._stop = False
        self._running = None
        self._token = 0
        self._source = None
        self._cache: OrderedDict[int, Image.Image] = OrderedDict()
        self._cache_bytes = 0
        self._upscaler = None
        self._fallback = LanczosUpscaler()
        self.max_upscale = 4.0
        self.vsr_enhance_all = False
        self._thread = threading.Thread(target=self._loop, name="PageWorker", daemon=True)
        self._thread.start()

    # ── GUI 스레드에서 호출 ───────────────────────────
    def open(self, path: str, start: int = 0) -> int:
        with self._cond:
            self._token += 1
            self._open_req = (self._token, path, start)
            self._jobs = []
            self._cond.notify()
            return self._token

    def close(self):
        """현재 권을 닫는다 (zip 핸들, 디코딩 캐시 해제). 실제 닫기는 작업자 스레드에서 한다."""
        with self._cond:
            self._token += 1
            self._open_req = (self._token, None, 0)
            self._jobs = []
            if self._source is not None:
                self._source_closed.clear()
            self._cond.notify()

    def wait_closed(self, timeout: float = 2.0) -> bool:
        """close() 뒤 zip 핸들이 실제로 닫힐 때까지 기다린다 (파일 삭제 전에 호출)."""
        return self._source_closed.wait(timeout)

    def set_jobs(self, token: int, jobs: list[tuple]):
        """대기 중인 작업을 통째로 교체 (앞쪽이 우선)."""
        with self._cond:
            if token != self._token:
                return
            # 지금 처리 중인 작업은 다시 넣지 않는다 (중복 업스케일 방지)
            self._jobs = [j for j in jobs if j != self._running]
            self._cond.notify()

    def configure(self, backend: str, quality: str, strength: float, max_upscale: float,
                  vsr_enhance_all: bool = False):
        with self._cond:
            self._config_done.clear()
            self._config_req = (backend, quality, strength)
            self.max_upscale = max_upscale
            self.vsr_enhance_all = bool(vsr_enhance_all)
            self._cond.notify()

    def release_upscaler(self, timeout: float = 3.0):
        """VSR 프로세스를 즉시 종료해 파일 잠금을 해제 (VSR 삭제 전 호출)."""
        self.configure("lanczos", "", 1.0, self.max_upscale)
        self._config_done.wait(timeout=timeout)

    def shutdown(self):
        with self._cond:
            self._stop = True
            self._cond.notify()
        self._thread.join(timeout=2)

    # ── 작업자 스레드 ────────────────────────────────
    def _loop(self):
        while True:
            with self._cond:
                while not (self._stop or self._open_req or self._config_req or self._jobs):
                    self._cond.wait()
                if self._stop:
                    break
                config = open_req = job = None
                if self._config_req:
                    config, self._config_req = self._config_req, None
                elif self._open_req:
                    open_req, self._open_req = self._open_req, None
                elif self._jobs:
                    job = self._jobs.pop(0)
                self._running = job
                token = self._token
            # 설정과 열기 요청이 함께 쌓여 있으면 둘 다 처리한다.
            # (예전엔 elif 라서 열기/닫기 요청이 버려져 이전 권으로 작업하거나 zip 이 열린 채 남았다)
            try:
                if config:
                    try:
                        self._apply_config(*config)
                    except Exception:
                        traceback.print_exc()
                if open_req:
                    self._do_open(*open_req)
                elif job:
                    self._do_job(token, job)
            except Exception:
                traceback.print_exc()
            finally:
                with self._cond:
                    self._running = None
        if self._upscaler:
            self._upscaler.close()
        if self._source:
            self._source.close()

    def _apply_config(self, backend, quality, strength):
        if self._upscaler:
            self._upscaler.close()
        self._upscaler, msg, qualities = create_upscaler(backend, quality, strength)
        self._config_done.set()
        self.status.emit(msg, qualities)

    def _do_open(self, token, path, start):
        if self._source:
            self._source.close()
            self._source = None
        self._source_closed.set()
        self._cache.clear()
        self._cache_bytes = 0
        if path is None:   # close() 요청
            return
        try:
            self._source = open_source(path)
            self._source_closed.clear()
        except Exception as e:
            self.failed.emit(token, str(e))
            return
        n = len(self._source)
        self.opened.emit(token, n)
        if n == 0:
            return
        start = max(0, min(start, n - 1))
        img = self._get(start)
        self.decoded.emit(token, start, pil_to_qimage(img))
        sizes = []
        for i in range(n):
            if self._open_req or self._stop:   # 다른 권을 열었으면 중단
                return
            sizes.append(self._cache[i].size if i in self._cache else measure(self._source, i))
        self.sizes_ready.emit(token, sizes)

    def _get(self, index: int) -> Image.Image:
        img = self._cache.get(index)
        if img is not None:
            self._cache.move_to_end(index)
            return img
        img = decode(self._source.read(index))
        self._cache[index] = img
        self._cache_bytes += _pil_bytes(img)
        # 원본 캐시도 바이트로 제한 (긴 웹툰 이미지 대비)
        while self._cache_bytes > self.CACHE_BYTES and len(self._cache) > 1:
            _, old = self._cache.popitem(last=False)
            self._cache_bytes -= _pil_bytes(old)
        return img

    def _do_job(self, token, job):
        if self._source is None:
            return
        kind, index = job[0], job[1]
        if not (0 <= index < len(self._source)):
            return
        img = self._get(index)
        if kind == "decode":
            self.decoded.emit(token, index, pil_to_qimage(img))
            return
        _, _, w, h, allow_up = job
        scale = w / img.width
        method = "원본"
        if scale > 1.02 and allow_up and scale <= self.max_upscale:
            up = self._upscaler or self._fallback
            if hasattr(up, "supports") and not up.supports(img):
                up = self._fallback
            try:
                out = up.upscale(img, w, h)
                method = up.name
            except Exception:
                traceback.print_exc()
                out = self._fallback.upscale(img, w, h)
                method = self._fallback.name
        elif allow_up and self.vsr_enhance_all and getattr(self._upscaler, "supports_enhance", False):
            # 축소/원본 크기에서도 VSR 노이즈 제거·선명화 적용 (표시 크기에 맞춘 뒤 1:1 보정)
            src = resize_hq(img, w, h) if scale < 0.98 else img
            if self._upscaler.supports(src):
                try:
                    out = self._upscaler.upscale(src, w, h)
                    method = f"{self._upscaler.name} 보정"
                except Exception:
                    traceback.print_exc()
                    out = src if src.size == (w, h) else resize_hq(img, w, h)
                    method = "축소" if scale < 0.98 else ("원본" if scale <= 1.02 else "보간")
            else:
                out = src if src.size == (w, h) else resize_hq(img, w, h)
                method = "축소" if scale < 0.98 else ("원본" if scale <= 1.02 else "보간")
        else:
            out = resize_hq(img, w, h)
            method = "축소" if scale < 0.98 else ("원본" if scale <= 1.02 else "보간")
        self.rendered.emit(token, index, w, h, pil_to_qimage(out), method)
