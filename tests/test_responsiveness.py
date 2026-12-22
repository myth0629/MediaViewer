"""열자마자 첫 쪽이 나오는지, 가만히 있을 때 일을 멈추는지, 검색 결과 안내가 맞는지."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import subprocess
import sys
import threading
import time

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from mangaviewer import pageworker, reader
from mangaviewer.config import Settings
from mangaviewer.db import Database
from mangaviewer.pageworker import PageWorker
from mangaviewer.upscale import LanczosUpscaler

DIRECT = Qt.ConnectionType.DirectConnection


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "appdata"))
    d = Database(str(tmp_path / "lib.db"))
    yield d
    d.close()


def _pages(path, n, size=(120, 170)):
    path.mkdir()
    for i in range(n):
        Image.new("RGB", size, (i * 9 % 255, 80, 160)).save(path / f"{i:03}.png")
    return str(path)


def _pump(app, seconds, until=lambda: False):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        app.processEvents()
        time.sleep(0.003)
    return until()


# ── VSR 준비 중에도 페이지가 먼저 ─────────────────────────
class FakeVsr(LanczosUpscaler):
    name = "RTX VSR"

    def __init__(self):
        self.closed = threading.Event()

    def close(self):
        self.closed.set()


def test_first_page_does_not_wait_for_vsr(tmp_path, monkeypatch):
    gate, up = threading.Event(), FakeVsr()

    def slow(backend, *_a):
        gate.wait(5)
        return up, "ready", ["HIGH"]

    monkeypatch.setattr(pageworker, "create_upscaler", slow)
    w = PageWorker()
    decoded, ready, methods = threading.Event(), threading.Event(), []
    rendered = threading.Event()
    w.decoded.connect(lambda *_: decoded.set(), DIRECT)
    w.status.connect(lambda *_: ready.set(), DIRECT)
    w.rendered.connect(lambda *a: (methods.append(a[-1]), rendered.set()), DIRECT)
    try:
        w.configure("vsr", "", 1.0, 4.0)
        token = w.open(_pages(tmp_path / "b", 3), 0)
        assert decoded.wait(3) and not ready.is_set()
        w.set_jobs(token, [("render", 0, 240, 340, True)])
        assert rendered.wait(3) and methods == ["Lanczos"]
        gate.set()
        assert ready.wait(3)
        rendered.clear()
        w.set_jobs(token, [("render", 0, 240, 340, True)])
        assert rendered.wait(3) and methods[-1] == "RTX VSR"
    finally:
        gate.set()
        w.shutdown()


def test_outdated_vsr_init_is_discarded(monkeypatch):
    gate, started, old = threading.Event(), threading.Event(), FakeVsr()

    def slow(backend, *_a):
        if backend == "lanczos":
            return LanczosUpscaler(), "lanczos", []
        started.set()
        gate.wait(5)
        return old, "old", []

    monkeypatch.setattr(pageworker, "create_upscaler", slow)
    w = PageWorker()
    msgs = []
    w.status.connect(lambda m, _q: msgs.append(m), DIRECT)
    try:
        w.configure("vsr", "", 1.0, 4.0)
        assert started.wait(3)
        w.configure("lanczos", "", 1.0, 4.0)
        gate.set()
        assert w._config_done.wait(3) and old.closed.wait(3)
        end = time.monotonic() + 2            # 상태 알림은 _config_done 바로 뒤에 온다
        while not msgs and time.monotonic() < end:
            time.sleep(0.01)
        assert msgs == ["lanczos"]
    finally:
        gate.set()
        w.shutdown()


def test_release_kills_vsr_process_still_starting(monkeypatch):
    """VSR 삭제: 준비 중이던 프로세스도 끝나 있어야 파일을 지울 수 있다."""
    spawned = threading.Event()
    procs = []

    def slow(backend, _q="", _s=1.0, on_spawn=None):
        if backend == "lanczos":
            return LanczosUpscaler(), "lanczos", []
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        procs.append(proc)
        on_spawn(proc)
        spawned.set()
        proc.wait()
        raise RuntimeError("killed")

    monkeypatch.setattr(pageworker, "create_upscaler", slow)
    w = PageWorker()
    try:
        w.configure("vsr", "", 1.0, 4.0)
        assert spawned.wait(5)
        w.release_upscaler()
        assert w._config_done.is_set() and procs[0].poll() is not None
    finally:
        for p in procs:
            p.kill()
        w.shutdown()


# ── 캐시보다 큰 권을 펼쳐 두어도 일을 멈추는지 ────────────────
@pytest.mark.parametrize("mode,zoom", [("single", 1.0), ("double", 1.0), ("double", 3.0), ("webtoon", 1.0)])
def test_reader_goes_idle_when_pages_exceed_cache(app, db, tmp_path, monkeypatch, mode, zoom):
    # 원본 3쪽, 화면 크기 렌더 2쪽 정도만 들어가는 작은 캐시
    monkeypatch.setattr(reader, "DECODED_BYTES", 3 * 300 * 420 * 4)
    monkeypatch.setattr(reader, "RENDERED_BYTES", 2 * 430 * 600 * 4)
    path = _pages(tmp_path / "b", 12, (300, 420))
    db.upsert(path, str(tmp_path), "b", "", "folder", 12, 1.0)
    db.commit()
    jobs = []
    orig = PageWorker._do_job
    monkeypatch.setattr(PageWorker, "_do_job", lambda self, t, j: (jobs.append(j), orig(self, t, j)))
    w = PageWorker()
    r = reader.ReaderWidget(db, Settings(page_mode=mode, prefetch=3), w)
    try:
        r.resize(900, 700)
        r.show()
        r.open_comic(db.get_by_path(path), start=4)
        if zoom != 1.0:
            r.set_zoom(zoom)
        assert _pump(app, 5, lambda: r.page in r.decoded and r.rendered)
        _pump(app, 1.0)
        jobs.clear()
        _pump(app, 0.6)
        assert jobs == []
        shown = [i for i, _ in r.visible_rects(r.canvas.visibleRegion().boundingRect().toRectF())]
        assert shown and all(i in r.decoded for i in shown)
    finally:
        r.shutdown()
        w.shutdown()
        r.close()


def test_new_upscaler_replaces_render_without_blanking(app, db, tmp_path):
    path = _pages(tmp_path / "b", 3)
    db.upsert(path, str(tmp_path), "b", "", "folder", 3, 1.0)
    db.commit()
    w = PageWorker()
    r = reader.ReaderWidget(db, Settings(), w)
    try:
        r.resize(900, 700)
        r.show()
        r.open_comic(db.get_by_path(path), start=0)

        def method():
            return next((v[0][1] for k, v in r.rendered._d.items() if k[0] == 0), None)
        assert _pump(app, 5, lambda: method() == "Lanczos")
        w._upscaler = FakeVsr()
        r.on_upscaler_status("ready")
        assert method() == "Lanczos"          # 새 렌더가 오기 전까지 기존 화면 유지
        assert _pump(app, 5, lambda: method() == "RTX VSR" and not r._stale)
    finally:
        r.shutdown()
        w.shutdown()
        r.close()


def test_turning_off_enhance_restores_original(app, db, tmp_path):
    """원본 크기 쪽은 새 렌더가 오지 않으므로, 보정을 끄면 보정된 화면이 남지 않고 지워져야 한다."""
    path = _pages(tmp_path / "b", 3)
    db.upsert(path, str(tmp_path), "b", "", "folder", 3, 1.0)
    db.commit()
    w = PageWorker()
    s = Settings(fit_mode="original", vsr_enhance_all=True)
    r = reader.ReaderWidget(db, s, w)
    try:
        up = FakeVsr()
        up.supports_enhance, up.supports = True, lambda img: True
        w._upscaler, w.vsr_enhance_all = up, True
        r.resize(900, 700)
        r.show()
        r.open_comic(db.get_by_path(path), start=0)

        def shown():
            return [v[0][1] for k, v in r.rendered._d.items() if k[0] == 0]
        assert _pump(app, 5, lambda: shown() == ["RTX VSR 보정"])
        s.vsr_enhance_all = w.vsr_enhance_all = False
        r.on_upscaler_status("off")
        assert _pump(app, 2, lambda: not shown()) and 0 in r.decoded
    finally:
        r.shutdown()
        w.shutdown()
        r.close()


# ── 검색 ────────────────────────────────────────────
def _check_search(app, w, hit, miss):
    def search(q):
        w.search.setText(q)
        _pump(app, 0.3)
        return w.proxy.rowCount(), w.stack.currentIndex()
    assert search(hit) == (1, 0)
    assert search(miss) == (0, 3) and miss in w.no_result.title.text()
    assert search("없는말") == (0, 3) and "없는말" in w.no_result.title.text()   # 0건 → 0건도 문구 갱신
    assert not w.no_result.clear_btn.isHidden()
    w.no_result.clear_btn.click()
    _pump(app, 0.3)
    assert w.search.text() == "" and w.stack.currentIndex() == 0
    w.proxy.set_filter(category="fav")        # 즐겨찾기가 하나도 없음
    _pump(app, 0.1)
    assert w.stack.currentIndex() == 3 and w.no_result.clear_btn.isHidden()


def test_comic_search_words_and_empty_state(app, db):
    from mangaviewer.library import LibraryWidget
    for i, (author, work) in enumerate((("홍길동", "바다 이야기"), ("홍길동", "산 이야기"), ("김철수", "바다"))):
        db.upsert(f"/c/{i}.zip", "/c", f"{work} 1권", "", "zip", 10, 1.0,
                  {"author": author, "work": work, "volume": 1, "source": "filename"})
    db.commit()
    w = LibraryWidget(db, Settings())
    w.show()
    w.reload()
    try:
        _check_search(app, w, "이야기  홍길동 바다", "김철수 산")
    finally:
        w.shutdown()
        w.close()


def test_video_search_words_and_empty_state(app, db):
    from mangaviewer.videos import VideoLibraryWidget
    for i, (title, folder) in enumerate((("여행 1일차", "제주"), ("여행 2일차", "부산"))):
        db.upsert_video(f"/v/{i}.mp4", "/v", title, folder, 1, 1.0)
    db.commit()
    w = VideoLibraryWidget(db, Settings())
    w.show()
    w.reload()
    try:
        _check_search(app, w, "부산 여행", "부산 1일차")
    finally:
        w.shutdown()
        w.close()


@pytest.mark.parametrize("prewarm_first", [True, False])
def test_cover_is_never_made_twice_at_once(app, tmp_path, prewarm_first):
    """미리 만드는 표지와 화면이 요청한 표지가 겹쳐도 한 번만 만들고, 화면에는 반드시 나온다."""
    from mangaviewer.thumbs import ThumbnailLoader

    started, release, made, shown = threading.Event(), threading.Event(), [], threading.Event()

    def maker(comic, out):
        made.append(comic["id"])
        started.set()
        release.wait(5)
        Image.new("RGB", (40, 58)).save(out, "JPEG")

    loader = ThumbnailLoader(threads=3, maker=maker, path_fn=lambda c: tmp_path / f"{c['id']}.jpg")
    loader.ready.connect(lambda *_: shown.set(), DIRECT)
    comic = {"id": 1}
    steps = [lambda: loader.prewarm([comic]), lambda: loader.request(comic, 20, 29)]
    if not prewarm_first:
        steps.reverse()
    try:
        steps[0]()
        assert started.wait(5)
        steps[1]()
        time.sleep(0.2)          # 다른 스레드가 같은 표지를 집어 갈 시간
        assert made == [1]
        release.set()
        assert shown.wait(5)
        assert made == [1] and not loader.has_failed(1)
    finally:
        release.set()
        loader.shutdown()
