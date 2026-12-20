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
