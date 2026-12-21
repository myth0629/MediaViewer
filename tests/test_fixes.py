"""데이터 보호·리더 버그 수정에 대한 회귀 테스트."""
import os
import threading
from types import SimpleNamespace

from mangaviewer.sources import is_under, natural_key


def test_natural_key_unicode_digits():
    # ①·² 는 isdigit() 은 True 지만 int() 로는 못 바꿔서 시작할 때 앱이 죽었다
    assert natural_key("①") == ["①"]
    assert sorted(["2화", "①", "1²", "10화"], key=natural_key)


def test_is_under():
    base = os.path.join("lib", "sub")
    assert is_under(os.path.join(base, "a.cbz"), [base])
    assert is_under(base, [base])
    assert not is_under(os.path.join("lib", "subway", "a.cbz"), [base])
    assert not is_under(os.path.join("lib", "a.cbz"), [])


def test_duplicates_keep_episode_numbers():
    from mangaviewer.fileops import find_video_duplicates

    videos = [
        {"id": 1, "title": "[Group] Show [01][1080p]", "size": 0, "duration": 0, "path": "/1.mkv"},
        {"id": 2, "title": "[Group] Show [02][1080p]", "size": 0, "duration": 0, "path": "/2.mkv"},
        {"id": 3, "title": "[Other] Show [01][720p]", "size": 0, "duration": 0, "path": "/3.mkv"},
        {"id": 4, "title": "Movie (1990)", "size": 0, "duration": 0, "path": "/4.mkv"},
        {"id": 5, "title": "Movie (2019)", "size": 0, "duration": 0, "path": "/5.mkv"},
    ]
    groups = [sorted(v["id"] for v in g[1]) for g in find_video_duplicates(videos)]
    # 같은 화의 다른 화질만 묶이고, 다른 화·다른 연도는 묶이지 않는다
    assert groups == [[1, 3]]


def test_scan_keeps_rows_under_unreadable_folder(tmp_path, monkeypatch):
    from mangaviewer import scanner as scanner_mod
    from mangaviewer.db import Database

    root = str(tmp_path / "lib")
    sub = os.path.join(root, "sub")
    os.makedirs(sub)
    db_path = str(tmp_path / "lib.db")
    db = Database(db_path)
    db.upsert(os.path.join(sub, "a.cbz"), root, "a", "sub", "zip", 10, 1.0)
    db.upsert(os.path.join(root, "gone.cbz"), root, "gone", "", "zip", 10, 1.0)
    db.commit()
    db.close()

    def fake_walk(top, onerror=None, **_kw):
        # 루트는 읽었지만 하위 폴더는 읽지 못한 상황 (NAS 끊김, 권한 문제)
        if onerror:
            onerror(PermissionError(13, "denied", sub))
        yield top, [], []

    monkeypatch.setattr(scanner_mod.os, "walk", fake_walk)
    monkeypatch.setattr(scanner_mod, "Database", lambda: Database(db_path))
    removed = []
    s = scanner_mod.Scanner([root])
    s.removed.connect(removed.extend)
    s._run()

    db = Database(db_path)
    try:
        assert db.get_by_path(os.path.join(sub, "a.cbz")) is not None   # 못 읽은 폴더 아래는 유지
        assert db.get_by_path(os.path.join(root, "gone.cbz")) is None   # 진짜 사라진 권은 정리
    finally:
        db.close()
    assert removed == [os.path.join(root, "gone.cbz")]


def test_pageworker_handles_config_and_open_together():
    from mangaviewer.pageworker import PageWorker

    w = PageWorker()
    calls = []
    done = threading.Event()

    def fake_config(*a):
        calls.append("config")
        w._config_done.set()

    def fake_open(*a):
        calls.append("open")
        done.set()

    w._apply_config = fake_config
    w._do_open = fake_open
    try:
        # 작업자가 깨어나기 전에 두 요청이 동시에 쌓인 상황
        with w._cond:
            w._config_req = ("lanczos", "", 1.0)
            w._token += 1
            w._open_req = (w._token, "/x.cbz", 0)
            w._cond.notify()
        assert done.wait(2), calls
        assert calls == ["config", "open"]
    finally:
        w.shutdown()


def test_double_mode_last_spread_counts_as_finished():
    from mangaviewer.reader import ReaderWidget

    saved = []
    comic = {"id": 7, "page_count": 9, "last_page": 0}
    fake = SimpleNamespace(
        _save_timer=SimpleNamespace(stop=lambda: None),
        comic=comic,
        sizes=[(1, 1)] * 9,
        s=SimpleNamespace(page_mode="double"),
        spreads=[[0], [1, 2], [3, 4], [5, 6], [7, 8]],   # 마지막 펼침면이 [7, 8]
        cur_spread=4,
        page=7,
        db=SimpleNamespace(set_progress=lambda cid, p: saved.append(p)),
        progress_saved=SimpleNamespace(emit=lambda *a: None),
    )
    ReaderWidget.save_progress(fake)
    assert saved[-1] == 8 and comic["last_page"] >= comic["page_count"] - 1

    # 중간 펼침면에서는 그대로 왼쪽 쪽을 저장
    fake.cur_spread, fake.page = 2, 3
    ReaderWidget.save_progress(fake)
    assert saved[-1] == 3
