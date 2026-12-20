"""SQLite 라이브러리 DB. 스레드마다 Database 인스턴스를 따로 만든다."""
from __future__ import annotations

import os
import sqlite3
import time

from .config import data_dir
from .sources import natural_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS roots (
    path TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS comics (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    path        TEXT UNIQUE NOT NULL,
    root        TEXT NOT NULL,
    title       TEXT NOT NULL,
    series      TEXT NOT NULL DEFAULT '',
    kind        TEXT NOT NULL,            -- folder | zip
    page_count  INTEGER NOT NULL DEFAULT 0,
    mtime       REAL NOT NULL DEFAULT 0,
    added_at    REAL NOT NULL,
    favorite    INTEGER NOT NULL DEFAULT 0,
    last_page   INTEGER NOT NULL DEFAULT 0,
    last_read   REAL                      -- NULL 이면 안 읽음
);
CREATE INDEX IF NOT EXISTS idx_comics_series ON comics(series);

CREATE TABLE IF NOT EXISTS video_roots (
    path TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS videos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    path        TEXT UNIQUE NOT NULL,
    root        TEXT NOT NULL,
    title       TEXT NOT NULL,
    folder      TEXT NOT NULL DEFAULT '',
    size        INTEGER NOT NULL DEFAULT 0,
    mtime       REAL NOT NULL DEFAULT 0,
    added_at    REAL NOT NULL,
    duration    REAL NOT NULL DEFAULT 0,    -- 초, 썸네일 만들 때 채움
    width       INTEGER NOT NULL DEFAULT 0,
    height      INTEGER NOT NULL DEFAULT 0,
    thumb_pos   REAL NOT NULL DEFAULT 0,    -- 0 이면 자동, 아니면 영상 길이 대비 위치(0~1)
    favorite    INTEGER NOT NULL DEFAULT 0,
    play_count  INTEGER NOT NULL DEFAULT 0,
    last_played REAL
);
CREATE INDEX IF NOT EXISTS idx_videos_root ON videos(root);
"""


class Database:
    def __init__(self, path: str | None = None):
        self.path = path or str(data_dir() / "library.db")
        self.conn = sqlite3.connect(self.path, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self):
        """이전 버전 DB 에 작가/작품 컬럼 추가."""
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(comics)")}
        for name, decl in (("author", "TEXT NOT NULL DEFAULT ''"), ("work", "TEXT NOT NULL DEFAULT ''"),
                           ("volume", "REAL"), ("meta_source", "TEXT NOT NULL DEFAULT ''")):
            if name not in cols:
                self.conn.execute(f"ALTER TABLE comics ADD COLUMN {name} {decl}")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_comics_work ON comics(work, author)")
        if "read_count" not in cols:
            self.conn.execute("ALTER TABLE comics ADD COLUMN read_count INTEGER NOT NULL DEFAULT 0")
            self.conn.execute("UPDATE comics SET read_count = 1 WHERE last_read IS NOT NULL")

    def close(self):
        self.conn.close()

    # ── roots ──────────────────────────────────────────
    def roots(self) -> list[str]:
        return [r["path"] for r in self.conn.execute("SELECT path FROM roots ORDER BY path")]

    def add_root(self, path: str):
        self.conn.execute("INSERT OR IGNORE INTO roots(path) VALUES (?)", (os.path.normpath(path),))
        self.conn.commit()

    def remove_root(self, path: str):
        self.conn.execute("DELETE FROM roots WHERE path=?", (path,))
        self.conn.execute("DELETE FROM comics WHERE root=?", (path,))
        self.conn.commit()

    # ── comics ─────────────────────────────────────────
    def scan_state_under(self, root: str) -> dict[str, tuple[float, str]]:
        return {r["path"]: (r["mtime"], r["meta_source"]) for r in
                self.conn.execute("SELECT path, mtime, meta_source FROM comics WHERE root=?", (root,))}

    def known_authors(self) -> frozenset:
        """직접 지정했거나 ComicInfo 에 있던 작가 (파일 이름 분석 때 참고)."""
        return frozenset(r[0] for r in self.conn.execute(
            "SELECT DISTINCT author FROM comics WHERE author != '' AND meta_source IN ('manual','comicinfo')"))

    def upsert(self, path, root, title, series, kind, page_count, mtime, meta: dict | None = None):
        meta = meta or {}
        # 직접 지정(manual)한 작가/작품/권은 재스캔해도 덮어쓰지 않는다
        self.conn.execute(
            """INSERT INTO comics(path, root, title, series, kind, page_count, mtime, added_at,
                                  author, work, volume, meta_source)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET
                 title=excluded.title, series=excluded.series, kind=excluded.kind,
                 page_count=excluded.page_count, mtime=excluded.mtime, root=excluded.root,
                 author=CASE WHEN comics.meta_source='manual' THEN comics.author ELSE excluded.author END,
                 work=CASE WHEN comics.meta_source='manual' THEN comics.work ELSE excluded.work END,
                 volume=CASE WHEN comics.meta_source='manual' THEN comics.volume ELSE excluded.volume END,
                 meta_source=CASE WHEN comics.meta_source='manual' THEN 'manual' ELSE excluded.meta_source END""",
            (path, root, title, series, kind, page_count, mtime, time.time(),
             meta.get("author", ""), meta.get("work", ""), meta.get("volume"), meta.get("source", "")))

    def set_meta_many(self, items, source="manual"):
        """items: [(id, author, work, volume), ...]"""
        self.conn.executemany("UPDATE comics SET author=?, work=?, volume=?, meta_source=? WHERE id=?",
                              [(a, w, v, source, cid) for cid, a, w, v in items])
        self.conn.commit()

    def delete_paths(self, paths):
        self.conn.executemany("DELETE FROM comics WHERE path=?", [(p,) for p in paths])

    def commit(self):
        self.conn.commit()

    def all(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM comics")]

    def get_by_path(self, path: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM comics WHERE path=?", (path,)).fetchone()
        return dict(r) if r else None

    def get(self, comic_id: int) -> dict | None:
        r = self.conn.execute("SELECT * FROM comics WHERE id=?", (comic_id,)).fetchone()
        return dict(r) if r else None

    def set_favorite(self, comic_id: int, fav: bool):
        self.conn.execute("UPDATE comics SET favorite=? WHERE id=?", (int(fav), comic_id))
        self.conn.commit()

    def set_progress(self, comic_id: int, page: int):
        self.conn.execute("UPDATE comics SET last_page=?, last_read=? WHERE id=?",
                          (page, time.time(), comic_id))
        self.conn.commit()

    def increment_read_count(self, comic_id: int):
        self.conn.execute("UPDATE comics SET read_count = read_count + 1 WHERE id=?", (comic_id,))
        self.conn.commit()

    def reset_progress(self, comic_id: int):
        self.conn.execute("UPDATE comics SET last_page=0, last_read=NULL, read_count=0 WHERE id=?", (comic_id,))
        self.conn.commit()

    def remove(self, comic_id: int):
        self.conn.execute("DELETE FROM comics WHERE id=?", (comic_id,))
        self.conn.commit()

    def siblings(self, comic: dict) -> list[dict]:
        """같은 작품의 권들 (작품 정보가 있으면 작품+작가 기준, 없으면 같은 폴더)."""
        if comic.get("work"):
            rows = [dict(r) for r in self.conn.execute(
                "SELECT * FROM comics WHERE work=? AND author=?", (comic["work"], comic.get("author", "")))]
            if len(rows) > 1:
                rows.sort(key=lambda r: (r["volume"] is None, r["volume"] or 0, natural_key(r["title"])))
                return rows
        parent = os.path.dirname(comic["path"])
        rows = [dict(r) for r in self.conn.execute(
            "SELECT * FROM comics WHERE root=? AND series=?", (comic["root"], comic["series"]))]
        rows = [r for r in rows if os.path.dirname(r["path"]) == parent]
        rows.sort(key=lambda r: natural_key(r["title"]))
        return rows

    # ── 영상 ─────────────────────────────────────────
    def video_roots(self) -> list[str]:
        return [r["path"] for r in self.conn.execute("SELECT path FROM video_roots ORDER BY path")]

    def add_video_root(self, path: str):
        self.conn.execute("INSERT OR IGNORE INTO video_roots(path) VALUES (?)", (os.path.normpath(path),))
        self.conn.commit()

    def remove_video_root(self, path: str):
        self.conn.execute("DELETE FROM video_roots WHERE path=?", (path,))
        self.conn.execute("DELETE FROM videos WHERE root=?", (path,))
        self.conn.commit()

    def video_mtimes_under(self, root: str) -> dict[str, float]:
        return {r["path"]: r["mtime"] for r in
                self.conn.execute("SELECT path, mtime FROM videos WHERE root=?", (root,))}

    def upsert_video(self, path, root, title, folder, size, mtime):
        # 파일이 바뀌면 길이/해상도는 썸네일을 다시 만들 때 새로 채운다
        self.conn.execute(
            """INSERT INTO videos(path, root, title, folder, size, mtime, added_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET
                 title=excluded.title, folder=excluded.folder, size=excluded.size,
                 duration=CASE WHEN videos.mtime=excluded.mtime THEN videos.duration ELSE 0 END,
                 mtime=excluded.mtime, root=excluded.root""",
            (path, root, title, folder, size, mtime, time.time()))

    def get_video_by_path(self, path: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM videos WHERE path=?", (path,)).fetchone()
        return dict(r) if r else None

    def delete_video_paths(self, paths):
        self.conn.executemany("DELETE FROM videos WHERE path=?", [(p,) for p in paths])

    def all_videos(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM videos")]

    def set_video_meta_many(self, items):
        """items: [(id, duration, width, height), ...]"""
        self.conn.executemany("UPDATE videos SET duration=?, width=?, height=? WHERE id=?",
                              [(d, w, h, vid) for vid, d, w, h in items])
        self.conn.commit()

    def set_video_favorite(self, vid: int, fav: bool):
        self.conn.execute("UPDATE videos SET favorite=? WHERE id=?", (int(fav), vid))
        self.conn.commit()

    def mark_video_played(self, vid: int):
        self.conn.execute("UPDATE videos SET play_count=play_count+1, last_played=? WHERE id=?",
                          (time.time(), vid))
        self.conn.commit()

    def set_video_watched(self, vid: int, watched: bool):
        if watched:
            self.conn.execute("UPDATE videos SET play_count=MAX(play_count,1), "
                              "last_played=COALESCE(last_played, ?) WHERE id=?", (time.time(), vid))
        else:
            self.conn.execute("UPDATE videos SET play_count=0, last_played=NULL WHERE id=?", (vid,))
        self.conn.commit()

    def set_video_thumb_pos(self, vid: int, pos: float):
        self.conn.execute("UPDATE videos SET thumb_pos=? WHERE id=?", (pos, vid))
        self.conn.commit()
