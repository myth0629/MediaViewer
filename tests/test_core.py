import io
import zipfile

from PIL import Image

from mangaviewer.cache import ByteLRU
from mangaviewer.sources import ZipSource, natural_key


def test_natural_sort():
    names = ["10화", "2화", "1화"]
    assert sorted(names, key=natural_key) == ["1화", "2화", "10화"]


def test_byte_lru_limit():
    lru = ByteLRU(100, sizeof=len)
    for i in range(10):
        lru.put(i, b"x" * 30)
    assert lru.bytes <= 100 and 9 in lru and 0 not in lru


def test_zip_source(tmp_path):
    p = tmp_path / "a.cbz"
    buf = io.BytesIO()
    Image.new("L", (10, 10)).save(buf, "PNG")
    with zipfile.ZipFile(p, "w") as z:
        for n in ("10.png", "2.png", "__MACOSX/._2.png", "note.txt"):
            z.writestr(n, buf.getvalue())
    with ZipSource(str(p)) as src:
        assert src.pages == ["2.png", "10.png"]


def test_db_read_count(tmp_path):
    from mangaviewer.db import Database

    db = Database(str(tmp_path / "lib.db"))
    try:
        db.upsert("/a.cbz", "/", "a", "", "zip", 10, 1.0)
        db.commit()
        c = db.get_by_path("/a.cbz")
        assert c["read_count"] == 0
        db.increment_read_count(c["id"])
        db.increment_read_count(c["id"])
        assert db.get(c["id"])["read_count"] == 2
        db.reset_progress(c["id"])
        after = db.get(c["id"])
        assert after["read_count"] == 0 and after["last_read"] is None and after["last_page"] == 0
    finally:
        db.close()


def test_db_migrate_read_count(tmp_path):
    import sqlite3
    from mangaviewer.db import Database

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE comics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT UNIQUE NOT NULL,
            root TEXT NOT NULL,
            title TEXT NOT NULL,
            series TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL,
            page_count INTEGER NOT NULL DEFAULT 0,
            mtime REAL NOT NULL DEFAULT 0,
            added_at REAL NOT NULL,
            favorite INTEGER NOT NULL DEFAULT 0,
            last_page INTEGER NOT NULL DEFAULT 0,
            last_read REAL
        )
    """)
    conn.execute(
        "INSERT INTO comics(path, root, title, kind, page_count, added_at, last_read) "
        "VALUES ('/read.cbz', '/', 'read', 'zip', 10, 1.0, 123.0)"
    )
    conn.execute(
        "INSERT INTO comics(path, root, title, kind, page_count, added_at, last_read) "
        "VALUES ('/unread.cbz', '/', 'unread', 'zip', 10, 1.0, NULL)"
    )
    conn.commit()
    conn.close()

    db = Database(str(db_path))
    try:
        assert db.get_by_path("/read.cbz")["read_count"] == 1
        assert db.get_by_path("/unread.cbz")["read_count"] == 0
    finally:
        db.close()


def test_sort_key_views():
    from mangaviewer.library import _sort_key as comic_sort_key
    from mangaviewer.videos import _sort_key as video_sort_key

    comics = [
        {"title": "a", "read_count": 2, "last_read": 10.0, "_kt": ("a",)},
        {"title": "b", "read_count": 5, "last_read": 5.0, "_kt": ("b",)},
        {"title": "c", "read_count": 2, "last_read": 20.0, "_kt": ("c",)},
        {"title": "d", "read_count": 0, "last_read": None, "_kt": ("d",)},
    ]
    comics.sort(key=comic_sort_key("views"), reverse=True)
    assert [c["title"] for c in comics] == ["b", "c", "a", "d"]

    videos = [
        {"title": "a", "play_count": 1, "last_played": 10.0, "_kt": ("a",)},
        {"title": "b", "play_count": 3, "last_played": 5.0, "_kt": ("b",)},
        {"title": "c", "play_count": 1, "last_played": 20.0, "_kt": ("c",)},
        {"title": "d", "play_count": 0, "last_played": None, "_kt": ("d",)},
    ]
    videos.sort(key=video_sort_key("views"), reverse=True)
    assert [v["title"] for v in videos] == ["b", "c", "a", "d"]

    by_mtime = [
        {"title": "old", "mtime": 100.0, "_kt": ("old",)},
        {"title": "new", "mtime": 300.0, "_kt": ("new",)},
        {"title": "mid", "mtime": 200.0, "_kt": ("mid",)},
    ]
    assert [x["title"] for x in sorted(by_mtime, key=comic_sort_key("mtime"), reverse=True)] == ["new", "mid", "old"]
    assert [x["title"] for x in sorted(by_mtime, key=video_sort_key("mtime"), reverse=True)] == ["new", "mid", "old"]


def test_version_sync():
    import pathlib
    import re
    import mangaviewer

    text = pathlib.Path("pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert m and m.group(1) == mangaviewer.__version__


def test_updater_version_and_release():
    from mangaviewer.updater import is_newer, parse_release, parse_version

    assert parse_version("v0.2.1") == (0, 2, 1)
    assert parse_version("1.10.0-rc1") == (1, 10, 0)
    assert is_newer("v0.2.0", "0.1.0")
    assert is_newer("v0.10.0", "0.2.0")
    assert not is_newer("v0.1.0", "0.1.0")
    assert not is_newer("0.1", "0.1.0")
    assert not is_newer("v0.0.9", "0.1.0")

    rel = parse_release({
        "tag_name": "v0.2.0",
        "name": "v0.2.0",
        "body": "- 많이 본 순 정렬 추가",
        "html_url": "https://github.com/myth0629/MediaViewer/releases/tag/v0.2.0",
        "published_at": "2026-12-21T00:00:00Z",
        "assets": [
            {"name": "MangaViewer-v0.2.0-win64.zip", "browser_download_url": "https://example/z.zip", "size": 100},
            {"name": "other.exe", "browser_download_url": "https://example/other.exe", "size": 50},
            {"name": "MangaViewer-Setup-v0.2.0.exe", "browser_download_url": "https://example/setup.exe", "size": 200},
        ],
    })
    assert rel.version == "0.2.0" and rel.tag == "v0.2.0"
    assert rel.installer_url == "https://example/setup.exe"
    assert rel.installer_name == "MangaViewer-Setup-v0.2.0.exe"
    assert rel.installer_size == 200
    assert rel.zip_url == "https://example/z.zip"
    assert rel.published_at == "2026-12-21"


def test_db_tags_and_playlists(tmp_path):
    from mangaviewer.db import Database

    db = Database(str(tmp_path / "tp.db"))
    try:
        for name in ("a", "b", "c"):
            db.upsert(f"/{name}.cbz", "/", name, "", "zip", 10, 1.0)
            db.upsert_video(f"/{name}.mp4", "/", name, "", 1000, 1.0)
        db.commit()
        c_ids = [db.get_by_path(f"/{n}.cbz")["id"] for n in ("a", "b", "c")]
        v_ids = [db.get_video_by_path(f"/{n}.mp4")["id"] for n in ("a", "b", "c")]

        # 태그 추가/중복/제거/고아 정리
        db.set_item_tags("comic", c_ids[:2], ["#액션", "컬러", "액션"])
        db.set_item_tags("video", v_ids[:1], ["4K", "액션"])
        assert db.tags_map("comic")[c_ids[0]] == ["액션", "컬러"]
        assert db.tags_map("video")[v_ids[0]] == ["4K", "액션"]
        assert db.all_tags("comic") == ["액션", "컬러"]
        assert db.all_tags("video") == ["4K", "액션"]

        db.set_item_tags("comic", c_ids[:2], remove=["컬러"])
        assert "컬러" not in db.all_tags()
        assert db.tags_map("comic")[c_ids[0]] == ["액션"]

        # 태그 이름 변경(병합 포함) 및 일괄 삭제
        db.set_item_tags("comic", [c_ids[2]], ["명작"])
        db.rename_tag("명작", "액션")
        assert "명작" not in db.all_tags()
        assert db.tags_map("comic")[c_ids[2]] == ["액션"]

        db.delete_tag("액션", "comic")
        assert "액션" not in db.all_tags("comic")
        assert "액션" in db.all_tags("video")   # 영상 태그는 유지됨
        db.delete_tag("액션", None)
        assert "액션" not in db.all_tags()

        # 플레이리스트 생성/추가/순서 이동/제거/삭제
        pid = db.create_playlist("comic", "정주행")
        assert db.add_to_playlist(pid, [c_ids[0], c_ids[1], c_ids[2], c_ids[0]]) == 3
        assert db.playlists("comic")[0]["item_ids"] == c_ids

        moved = db.move_playlist_items(pid, [c_ids[2]], -1)
        assert moved == [c_ids[0], c_ids[2], c_ids[1]]
        moved = db.move_playlist_items(pid, [c_ids[0]], +1)
        assert moved == [c_ids[2], c_ids[0], c_ids[1]]

        db.rename_playlist(pid, "최애 모음")
        assert db.playlists("comic")[0]["name"] == "최애 모음"

        db.remove_from_playlist(pid, [c_ids[0]])
        assert db.playlists("comic")[0]["item_ids"] == [c_ids[2], c_ids[1]]

        # 항목 삭제 시 태그·플레이리스트 참조도 정리
        db.delete_paths(["/c.cbz"])
        db.commit()
        assert db.playlists("comic")[0]["item_ids"] == [c_ids[1]]

        db.delete_playlist(pid)
        assert db.playlists("comic") == []
    finally:
        db.close()


def test_bookmarks_and_duplicates(tmp_path):
    from mangaviewer.db import Database
    from mangaviewer.fileops import find_comic_duplicates, find_video_duplicates

    db = Database(str(tmp_path / "bm.db"))
    try:
        db.upsert("/a.cbz", "/", "a", "", "zip", 30, 1.0)
        db.commit()
        cid = db.get_by_path("/a.cbz")["id"]
        assert db.toggle_bookmark(cid, 12) is True
        assert db.toggle_bookmark(cid, 3) is True
        assert [b["page"] for b in db.bookmarks(cid)] == [3, 12]
        assert db.toggle_bookmark(cid, 3) is False
        assert [b["page"] for b in db.bookmarks(cid)] == [12]
        db.clear_bookmarks(cid)
        assert db.bookmarks(cid) == []
    finally:
        db.close()

    comics = [
        {"id": 1, "title": "1_5 no Renai Kanjou", "work": "1_5 no Renai Kanjou", "volume": None, "path": "/1.cbz", "page_count": 20},
        {"id": 2, "title": "1 / 5 no Renai Kanjou", "work": "1 / 5 no Renai Kanjou", "volume": None, "path": "/2.cbz", "page_count": 20},
        {"id": 3, "title": "[작가] 원피스 01권 [고화질]", "work": "원피스", "volume": 1.0, "path": "/3.cbz", "page_count": 200},
        {"id": 4, "title": "원피스 1권", "work": "원피스", "volume": 1.0, "path": "/4.cbz", "page_count": 190},
        {"id": 5, "title": "원피스 2권", "work": "원피스", "volume": 2.0, "path": "/5.cbz", "page_count": 195},
    ]
    c_groups = find_comic_duplicates(comics)
    assert len(c_groups) == 2
    grouped_ids = [sorted(c["id"] for c in g[1]) for g in c_groups]
    assert [1, 2] in grouped_ids and [3, 4] in grouped_ids

    videos = [
        {"id": 1, "title": "Demo_Clip [1080p]", "size": 5_000_000, "duration": 60.0, "path": "/a.mp4"},
        {"id": 2, "title": "Demo Clip", "size": 4_500_000, "duration": 60.0, "path": "/b.mp4"},
        {"id": 3, "title": "Completely Different Name", "size": 5_000_000, "duration": 60.2, "path": "/c.mp4"},
        {"id": 4, "title": "Unique Video", "size": 9_000_000, "duration": 120.0, "path": "/d.mp4"},
    ]
    v_groups = find_video_duplicates(videos)
    assert len(v_groups) == 1
    assert sorted(v["id"] for v in v_groups[0][1]) == [1, 2, 3]


def test_remote_vsr_protocol(tmp_path):
    import sys
    from mangaviewer.upscale import RemoteVsrUpscaler

    mock_helper = tmp_path / "mock_vsr.py"
    mock_helper.write_text(
        "import json, struct, sys\n"
        "from PIL import Image\n"
        "out = sys.stdout.buffer\n"
        "inp = sys.stdin.buffer\n"
        "out.write((json.dumps({'ok': True, 'gpu': 'Mock RTX', 'quality': 'HIGH', 'qualities': ['HIGH']}) + '\\n').encode())\n"
        "out.flush()\n"
        "while True:\n"
        "    hdr = inp.read(20)\n"
        "    if not hdr or len(hdr) < 20: break\n"
        "    sw, sh, dw, dh, g = struct.unpack('<5I', hdr)\n"
        "    if sw == 0: break\n"
        "    ch = 1 if g else 3\n"
        "    raw = inp.read(sw * sh * ch)\n"
        "    im = Image.frombytes('L' if g else 'RGB', (sw, sh), raw).resize((dw, dh))\n"
        "    out.write(struct.pack('<3I', im.width, im.height, ch))\n"
        "    out.write(im.tobytes())\n"
        "    out.flush()\n",
        encoding="utf-8",
    )
    up = RemoteVsrUpscaler(sys.executable, str(mock_helper), "HIGH", 1.0)
    try:
        assert up.gpu_name == "Mock RTX" and up.quality == "HIGH" and up.qualities == ["HIGH"]
        # 저해상도(560x420 등)와 고해상도 세로 원고(2400x3400)는 지원, 극단 크기만 제외
        assert up.supports(Image.new("RGB", (560, 420)))
        assert up.supports(Image.new("RGB", (320, 240)))
        assert up.supports(Image.new("RGB", (2400, 3400)))
        assert not up.supports(Image.new("RGB", (16, 16)))
        assert not up.supports(Image.new("RGB", (800, 12000)))
        rgb_out = up.upscale(Image.new("RGB", (64, 48), (10, 20, 30)), 128, 96)
        assert rgb_out.mode == "RGB" and rgb_out.size == (128, 96)
        gray_out = up.upscale(Image.new("L", (64, 48), 120), 128, 96)
        assert gray_out.mode == "L" and gray_out.size == (128, 96)
    finally:
        up.close()


def test_video_position_and_vsr_filter(tmp_path):
    from mangaviewer.db import Database
    from mangaviewer.mpv_runtime import build_vsr_vf

    assert build_vsr_vf(2.0) == "d3d11vpp=scale=2:scaling-mode=nvidia"
    assert build_vsr_vf(1.5) == "d3d11vpp=scale=1.5:scaling-mode=nvidia"

    db = Database(str(tmp_path / "vp.db"))
    try:
        db.upsert_video("/v.mp4", "/", "v", "", 1000, 1.0)
        db.commit()
        v = db.get_video_by_path("/v.mp4")
        assert v["last_position"] == 0
        db.set_video_position(v["id"], 123.5)
        assert db.get_video(v["id"])["last_position"] == 123.5
        db.set_video_watched(v["id"], False)
        assert db.get_video(v["id"])["last_position"] == 0
    finally:
        db.close()


def test_multitier_duplicates(tmp_path):
    from PIL import ImageDraw
    from mangaviewer.fileops import find_comic_duplicates_detailed, find_video_duplicates_detailed

    # 1. Exact file hash match despite completely different filenames
    payload = b"ZIPDATA" * 1200
    f1 = tmp_path / "orig.cbz"
    f2 = tmp_path / "renamed_copy.cbz"
    f1.write_bytes(payload)
    f2.write_bytes(payload)

    # 2. Visual cover dHash + page count match (Japanese vs Korean title, no shared title tokens)
    cover = Image.new("RGB", (200, 280), (240, 240, 240))
    d = ImageDraw.Draw(cover)
    d.rectangle([20, 20, 180, 140], fill=(30, 70, 160))
    d.ellipse([40, 150, 160, 260], fill=(220, 90, 40))
    t1 = tmp_path / "c1.jpg"
    t2 = tmp_path / "c2.jpg"
    cover.save(t1, "JPEG", quality=90)
    cover.resize((180, 252)).save(t2, "JPEG", quality=65)   # 약간 다른 해상도·압축률

    comics = [
        {"id": 1, "title": "Alpha", "work": "Alpha", "author": "A", "volume": None, "kind": "zip", "path": str(f1), "page_count": 30},
        {"id": 2, "title": "CompletelyDifferent", "work": "CompletelyDifferent", "author": "A", "volume": None, "kind": "zip", "path": str(f2), "page_count": 30},
        {"id": 3, "title": "日本語タイトル", "work": "日本語タイトル", "author": "", "volume": None, "kind": "folder", "path": "/jp", "page_count": 48, "_thumb_path": t1},
        {"id": 4, "title": "한국어 번역판", "work": "한국어 번역판", "author": "", "volume": None, "kind": "folder", "path": "/kr", "page_count": 50, "_thumb_path": t2},
        # 같은 제목이지만 다른 작가 -> 오탐 제외되어야 함
        {"id": 5, "title": "단편집", "work": "단편집", "author": "작가A", "volume": None, "kind": "folder", "path": "/a", "page_count": 20},
        {"id": 6, "title": "단편집", "work": "단편집", "author": "작가B", "volume": None, "kind": "folder", "path": "/b", "page_count": 22},
    ]
    c_groups = find_comic_duplicates_detailed(comics)
    by_reason = {g.reason: sorted(x["id"] for x in g.items) for g in c_groups}
    assert by_reason == {"exact": [1, 2], "visual": [3, 4]}, by_reason

    # 3. Video duration + thumbnail dHash match (720p vs 1080p with different names)
    #    and title false-positive guard (vastly different duration)
    videos = [
        {"id": 10, "title": "clip_raw_720p", "size": 50_000_000, "duration": 600.2, "path": "/v1.mp4", "_thumb_path": t1},
        {"id": 11, "title": "완전다른이름_1080p", "size": 120_000_000, "duration": 601.0, "path": "/v2.mkv", "_thumb_path": t2},
        {"id": 12, "title": "Trailer", "size": 5_000_000, "duration": 30.0, "path": "/t1.mp4"},
        {"id": 13, "title": "Trailer", "size": 500_000_000, "duration": 1800.0, "path": "/t2.mp4"},
    ]
    v_groups = find_video_duplicates_detailed(videos)
    assert len(v_groups) == 1 and v_groups[0].reason == "visual"
    assert sorted(x["id"] for x in v_groups[0].items) == [10, 11]


def test_fix_vsr_env_home_resolves_junction(tmp_path, monkeypatch):
    """업데이트 직후 RedirectionGuard 로 junction 을 못 지나가도 VSR 이 뜨도록 home 을 실제 경로로 바꾼다."""
    import sys

    import pytest

    if sys.platform != "win32":
        pytest.skip("Windows junction 전용")
    import _winapi

    from mangaviewer import vsr_runtime

    monkeypatch.setattr(vsr_runtime, "data_dir", lambda: tmp_path)
    real = tmp_path / "uv_python" / "cpython-3.12.16-windows-x86_64-none"
    real.mkdir(parents=True)
    (real / "python.exe").write_bytes(b"")
    link = tmp_path / "uv_python" / "cpython-3.12-windows-x86_64-none"
    _winapi.CreateJunction(str(real), str(link))
    env = tmp_path / "vsr_env"
    env.mkdir()
    cfg = env / "pyvenv.cfg"
    cfg.write_text(f"home = {link}\nimplementation = CPython\nversion_info = 3.12\n", encoding="utf-8")

    assert vsr_runtime.fix_vsr_env_home() is True
    text = cfg.read_text(encoding="utf-8")
    assert f"home = {real}\n" in text
    assert "implementation = CPython\nversion_info = 3.12\n" in text
    assert vsr_runtime.fix_vsr_env_home() is False  # 이미 실제 경로면 그대로

    # 트램펄린(junction 경로가 박힘) 대신 실제 python.exe 를 venv 런처 환경변수와 함께 띄운다
    cfg.write_text(f"home = {link}\n", encoding="utf-8")
    exe, extra = vsr_runtime.vsr_launch()
    assert exe == str(real / "python.exe")
    assert extra == {"__PYVENV_LAUNCHER__": str(env / "Scripts" / "python.exe")}

    # home 을 읽을 수 없으면 기존 트램펄린으로 되돌아간다
    cfg.unlink()
    assert vsr_runtime.vsr_launch() == (str(env / "Scripts" / "python.exe"), {})
