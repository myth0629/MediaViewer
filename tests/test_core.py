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
