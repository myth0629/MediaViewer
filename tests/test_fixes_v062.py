"""v0.6.2 리뷰에서 나온 중복 찾기·폴더·libmpv·영상 플레이어 수정의 회귀 테스트."""
import io
import json
import os
import random
import time
import zipfile
from types import SimpleNamespace

from PIL import Image


def _noise_cover(path, seed=1):
    rnd = random.Random(seed)
    im = Image.new("L", (16, 16))
    im.putdata([rnd.randrange(256) for _ in range(256)])
    im.resize((200, 280), Image.Resampling.NEAREST).convert("RGB").save(path, "JPEG", quality=92)


def test_title_numbers():
    from mangaviewer.fileops import _numbers_conflict, _title_numbers

    assert _title_numbers("[Group] Show [01][1080p]") == {1.0}
    assert _title_numbers("clip_raw_720p") == frozenset()
    assert _numbers_conflict(_title_numbers("Show [01]"), _title_numbers("Show [02]"))
    # 연도만 더 붙은 같은 권은 충돌이 아니다
    assert not _numbers_conflict(_title_numbers("원피스 01권 (2020)"), _title_numbers("One Piece v01"))


def test_visual_stage_keeps_different_volumes_apart(tmp_path):
    from mangaviewer.fileops import find_comic_duplicates_detailed, find_video_duplicates_detailed

    cover = tmp_path / "credit.jpg"
    _noise_cover(cover)
    # 같은 크레딧 표지를 쓰는 서로 다른 화 9개: 예전엔 한 그룹으로 묶여 8개가 자동 선택됐다
    comics = [
        {"id": i, "title": f"Show [{i:02d}]", "work": "", "author": "", "volume": None, "kind": "folder",
         "path": f"/s{i}", "page_count": 20 + i % 3, "_thumb_path": cover}
        for i in range(1, 10)
    ]
    assert find_comic_duplicates_detailed(comics, use_exact=False, use_title=False) == []

    # 같은 템플릿 표지, 같은 작품의 1·2·3권
    vols = [
        {"id": 20 + v, "title": f"Foo {v}", "work": "Foo", "author": "", "volume": float(v), "kind": "folder",
         "path": f"/f{v}", "page_count": 30, "_thumb_path": cover}
        for v in (1, 2, 3)
    ]
    assert find_comic_duplicates_detailed(vols, use_exact=False, use_title=False) == []

    # 번호가 같은 이름만 다른 사본은 여전히 찾는다
    same = [
        {"id": 31, "title": "원피스 01권", "work": "원피스", "author": "", "volume": 1.0, "kind": "folder",
         "path": "/a", "page_count": 200, "_thumb_path": cover},
        {"id": 32, "title": "One Piece v01", "work": "One Piece", "author": "", "volume": 1.0, "kind": "folder",
         "path": "/b", "page_count": 198, "_thumb_path": cover},
    ]
    groups = find_comic_duplicates_detailed(same, use_exact=False, use_title=False)
    assert [sorted(x["id"] for x in g.items) for g in groups] == [[31, 32]]

    videos = [
        {"id": 40 + i, "title": f"[Sub] Show - {i:02d} [1080p]", "size": 0, "duration": 1420.0,
         "path": f"/v{i}.mkv", "_thumb_path": cover}
        for i in (1, 2, 3)
    ]
    assert find_video_duplicates_detailed(videos, use_exact=False, use_title=False) == []


def test_group_labelled_by_weakest_reason(tmp_path):
    from mangaviewer.fileops import find_comic_duplicates_detailed

    payload = b"ZIPDATA" * 1200
    a, b = tmp_path / "a.cbz", tmp_path / "b.cbz"
    a.write_bytes(payload)
    b.write_bytes(payload)
    comics = [
        {"id": 1, "title": "Same", "work": "Same", "author": "", "volume": None, "kind": "zip", "path": str(a), "page_count": 10},
        {"id": 2, "title": "Copy", "work": "Copy", "author": "", "volume": None, "kind": "zip", "path": str(b), "page_count": 10},
        {"id": 3, "title": "Same", "work": "Same", "author": "", "volume": None, "kind": "folder", "path": "/c", "page_count": 10},
    ]
    groups = find_comic_duplicates_detailed(comics)
    assert len(groups) == 1 and sorted(x["id"] for x in groups[0].items) == [1, 2, 3]
    # 제목만 비슷한 항목이 섞였으므로 "완전 동일"로 표시하면 안 된다
    assert groups[0].reason == "title"


def test_title_stage_does_not_chain_through_unknowns():
    from mangaviewer.fileops import find_comic_duplicates_detailed, find_video_duplicates_detailed

    comics = [
        {"id": i, "title": "단편집", "work": "단편집", "author": a, "volume": None, "kind": "folder",
         "path": f"/{i}", "page_count": 20}
        for i, a in ((1, "Kim"), (2, ""), (3, "Lee"))
    ]
    assert find_comic_duplicates_detailed(comics, use_exact=False, use_visual=False) == []

    videos = [
        {"id": i, "title": "Movie", "size": 0, "duration": d, "path": f"/{i}.mp4"}
        for i, d in ((1, 600.0), (2, 0.0), (3, 7200.0))
    ]
    assert find_video_duplicates_detailed(videos, use_exact=False, use_visual=False) == []


def test_nested_roots_are_merged_not_duplicated(tmp_path):
    from mangaviewer.db import Database

    outer = os.path.normpath(str(tmp_path / "Manga"))
    inner = os.path.join(outer, "X")
    db = Database(str(tmp_path / "r.db"))
    try:
        assert db.add_root(inner) is None
        db.upsert(os.path.join(inner, "a.cbz"), inner, "a", "", "zip", 10, 1.0)
        db.commit()
        cid = db.get_by_path(os.path.join(inner, "a.cbz"))["id"]
        db.set_progress(cid, 5)

        # 바깥 폴더를 추가하면 안쪽 폴더를 합치고, 기록은 그대로 남는다
        assert db.add_root(outer) is None
        assert db.roots() == [outer]
        row = db.get_by_path(os.path.join(inner, "a.cbz"))
        assert row["id"] == cid and row["root"] == outer and row["series"] == "X" and row["last_page"] == 5

        # 이미 등록된 폴더 안쪽은 따로 추가하지 않는다
        assert db.add_root(inner) == outer
        assert db.roots() == [outer]
    finally:
        db.close()


def test_removing_legacy_inner_root_keeps_rows(tmp_path):
    from mangaviewer.db import Database

    outer = os.path.normpath(str(tmp_path / "V"))
    inner = os.path.join(outer, "sub")
    db = Database(str(tmp_path / "v.db"))
    try:
        # 예전 버전에서 이미 겹쳐서 등록된 상태
        db.conn.execute("INSERT INTO video_roots(path) VALUES (?)", (outer,))
        db.conn.execute("INSERT INTO video_roots(path) VALUES (?)", (inner,))
        db.upsert_video(os.path.join(inner, "a.mp4"), inner, "a", "", 1000, 1.0)
        db.commit()
        vid = db.get_video_by_path(os.path.join(inner, "a.mp4"))["id"]

        db.remove_video_root(inner)
        row = db.get_video(vid)
        assert row is not None and row["root"] == outer and row["folder"] == "sub"
        assert db.video_roots() == [outer]
    finally:
        db.close()


def test_mpv_remove_and_cleanup(tmp_path, monkeypatch):
    from mangaviewer import mpv_runtime as mr

    d = tmp_path / "mpv"
    d.mkdir()
    (d / "libmpv-2.dll").write_bytes(b"MZ...mpv_client_api_version...mpv_create")
    monkeypatch.setattr(mr, "mpv_dir", lambda: d)
    assert mr._looks_like_libmpv(d / "libmpv-2.dll")
    assert mr.remove_mpv_runtime() is True and not d.exists()

    d.mkdir()
    (d / "libmpv-2.dll.old").write_bytes(b"x")
    (d / "libmpv-2.dll.delete-pending1").write_bytes(b"x")
    (d / "libmpv-2.dll").write_bytes(b"keep")
    mr.cleanup_stale_mpv_files()
    assert sorted(p.name for p in d.iterdir()) == ["libmpv-2.dll"]


def test_mpv_build_matches_cpu(monkeypatch):
    from mangaviewer import mpv_runtime as mr

    rel = {"assets": [
        {"name": "mpv-dev-x86_64-v3-20261201.7z", "browser_download_url": "u-v3", "size": 1},
        {"name": "mpv-dev-x86_64-20261201.7z", "browser_download_url": "u-base", "size": 1},
    ]}

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(mr.urllib.request, "urlopen", lambda *a, **k: _Resp(json.dumps(rel).encode()))
    monkeypatch.setattr(mr, "_cpu_has_avx2", lambda: False)
    assert mr._find_mpv_release_asset()[0] == "u-base"
    monkeypatch.setattr(mr, "_cpu_has_avx2", lambda: True)
    assert mr._find_mpv_release_asset()[0] == "u-v3"


def test_play_counted_only_after_file_loads():
    from mangaviewer.video_player import VideoPlayerWidget as VideoPlayer

    marked, emitted = [], []
    fake = SimpleNamespace(
        _pending_play_count=7,
        video={"id": 7, "path": "/x.mp4", "title": "x", "play_count": 2},
        db=SimpleNamespace(mark_video_played=marked.append),
        played_counted=SimpleNamespace(emit=lambda *a: emitted.append(a)),
        title=SimpleNamespace(setText=lambda t: None),
        show_toast=lambda *a, **k: None,
    )
    # 열기 실패(오류 4) → 재생 횟수를 올리지 않는다
    VideoPlayer._on_end_file(fake, 4, -13)
    VideoPlayer._count_pending_play(fake)
    assert marked == [] and fake.video["play_count"] == 2

    # 실제로 열린 뒤에만 올린다
    fake._pending_play_count = 7
    VideoPlayer._count_pending_play(fake)
    assert marked == [7] and fake.video["play_count"] == 3 and fake._pending_play_count is None


def test_pageworker_wait_closed(tmp_path):
    from mangaviewer.pageworker import PageWorker

    p = tmp_path / "a.cbz"
    buf = io.BytesIO()
    Image.new("L", (10, 10)).save(buf, "PNG")
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("1.png", buf.getvalue())
    w = PageWorker()
    try:
        w.open(str(p), 0)
        deadline = time.monotonic() + 3
        while w._source is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert w._source is not None
        w.close()
        assert w.wait_closed(3)
        assert w._source is None
        os.remove(p)   # 핸들이 닫혔으므로 지울 수 있다
    finally:
        w.shutdown()
