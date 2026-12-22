"""SQLite 라이브러리 DB. 스레드마다 Database 인스턴스를 따로 만든다."""
from __future__ import annotations

import os
import sqlite3
import time

from .config import data_dir
from .sources import is_under, natural_key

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

CREATE TABLE IF NOT EXISTS favorite_authors (
    name TEXT PRIMARY KEY
);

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

CREATE TABLE IF NOT EXISTS tags (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS comic_tags (
    comic_id INTEGER NOT NULL,
    tag_id   INTEGER NOT NULL,
    PRIMARY KEY (comic_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_comic_tags_tag ON comic_tags(tag_id);

CREATE TABLE IF NOT EXISTS video_tags (
    video_id INTEGER NOT NULL,
    tag_id   INTEGER NOT NULL,
    PRIMARY KEY (video_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_video_tags_tag ON video_tags(tag_id);

CREATE TABLE IF NOT EXISTS playlists (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL,               -- comic | video
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_playlists_kind ON playlists(kind);

CREATE TABLE IF NOT EXISTS playlist_items (
    playlist_id INTEGER NOT NULL,
    item_id     INTEGER NOT NULL,
    position    INTEGER NOT NULL,
    PRIMARY KEY (playlist_id, item_id)
);
CREATE INDEX IF NOT EXISTS idx_playlist_items_pos ON playlist_items(playlist_id, position);

CREATE TABLE IF NOT EXISTS bookmarks (
    comic_id   INTEGER NOT NULL,
    page       INTEGER NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    PRIMARY KEY (comic_id, page)
);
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
        vcols = {r["name"] for r in self.conn.execute("PRAGMA table_info(videos)")}
        if "last_position" not in vcols:
            self.conn.execute("ALTER TABLE videos ADD COLUMN last_position REAL NOT NULL DEFAULT 0")

    def close(self):
        self.conn.close()

    # ── roots ──────────────────────────────────────────
    def roots(self) -> list[str]:
        return [r["path"] for r in self.conn.execute("SELECT path FROM roots ORDER BY path")]

    def add_root(self, path: str) -> str | None:
        """폴더를 추가한다. 이미 등록된 폴더이거나 그 안에 있으면 추가하지 않고 그 폴더를 돌려준다.
        새 폴더가 기존 폴더들을 품으면 기존 폴더를 새 폴더로 합친다 (기록은 그대로 유지)."""
        return self._add_root_merged("roots", "comics", path)

    def remove_root(self, path: str):
        self._remove_root_safe("roots", "comics", "comic", path)

    # 같은 파일을 두 폴더가 함께 품으면 스캔마다 root 가 뒤바뀌고, 안쪽 폴더를 빼면
    # 바깥 폴더에 남아 있는 권의 진행률·태그·북마크까지 지워졌다. 겹치는 폴더는 하나로 관리한다.
    def _add_root_merged(self, roots_table: str, items_table: str, path: str) -> str | None:
        path = os.path.normpath(path)
        existing = [r[0] for r in self.conn.execute(f"SELECT path FROM {roots_table}")]
        for r in existing:
            if is_under(path, [r]):
                return r
        self.conn.execute(f"INSERT OR IGNORE INTO {roots_table}(path) VALUES (?)", (path,))
        for inner in existing:
            if is_under(inner, [path]):
                self._reassign_root(items_table, inner, path)
                self.conn.execute(f"DELETE FROM {roots_table} WHERE path=?", (inner,))
        self.conn.commit()
        return None

    def _remove_root_safe(self, roots_table: str, items_table: str, kind: str, path: str):
        others = [r[0] for r in self.conn.execute(f"SELECT path FROM {roots_table} WHERE path<>?", (path,))]
        outer = [r for r in others if is_under(path, [r])]
        self.conn.execute(f"DELETE FROM {roots_table} WHERE path=?", (path,))
        if outer:
            # 바깥 폴더가 여전히 품고 있는 파일이므로 기록을 지우지 않고 바깥 폴더로 넘긴다
            self._reassign_root(items_table, path, min(outer, key=len))
        else:
            ids = [r[0] for r in self.conn.execute(f"SELECT id FROM {items_table} WHERE root=?", (path,))]
            self.conn.execute(f"DELETE FROM {items_table} WHERE root=?", (path,))
            self._cleanup_refs(kind, ids)
        self.conn.commit()

    def _reassign_root(self, items_table: str, old_root: str, new_root: str):
        rows = list(self.conn.execute(f"SELECT id, path FROM {items_table} WHERE root=?", (old_root,)))
        for item_id, p in rows:
            parent = os.path.dirname(p)
            if items_table == "comics":
                series = "" if os.path.normpath(parent) == os.path.normpath(new_root) else os.path.basename(parent)
                self.conn.execute("UPDATE comics SET root=?, series=? WHERE id=?", (new_root, series, item_id))
            else:
                rel = os.path.relpath(parent, new_root)
                folder = "" if rel == "." else rel.replace("\\", "/")
                self.conn.execute("UPDATE videos SET root=?, folder=? WHERE id=?", (new_root, folder, item_id))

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
        paths = list(paths)
        if not paths:
            return
        ids = [r[0] for p in paths for r in self.conn.execute("SELECT id FROM comics WHERE path=?", (p,))]
        self.conn.executemany("DELETE FROM comics WHERE path=?", [(p,) for p in paths])
        self._cleanup_refs("comic", ids)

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

    def favorite_authors(self) -> frozenset:
        """즐겨찾는 작가 이름. 폴더를 뺐다 다시 넣어도 남도록 만화가 없어져도 지우지 않는다."""
        return frozenset(r[0] for r in self.conn.execute("SELECT name FROM favorite_authors"))

    def set_author_favorite(self, name: str, fav: bool):
        if fav:
            self.conn.execute("INSERT OR IGNORE INTO favorite_authors(name) VALUES (?)", (name,))
        else:
            self.conn.execute("DELETE FROM favorite_authors WHERE name=?", (name,))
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
        self._cleanup_refs("comic", [comic_id])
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

    def add_video_root(self, path: str) -> str | None:
        return self._add_root_merged("video_roots", "videos", path)

    def remove_video_root(self, path: str):
        self._remove_root_safe("video_roots", "videos", "video", path)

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

    def get_video(self, video_id: int) -> dict | None:
        r = self.conn.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()
        return dict(r) if r else None

    def set_video_position(self, vid: int, pos: float):
        self.conn.execute("UPDATE videos SET last_position=? WHERE id=?", (max(0.0, float(pos)), vid))
        self.conn.commit()

    def delete_video_paths(self, paths):
        paths = list(paths)
        if not paths:
            return
        ids = [r[0] for p in paths for r in self.conn.execute("SELECT id FROM videos WHERE path=?", (p,))]
        self.conn.executemany("DELETE FROM videos WHERE path=?", [(p,) for p in paths])
        self._cleanup_refs("video", ids)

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
            self.conn.execute("UPDATE videos SET play_count=0, last_played=NULL, last_position=0 WHERE id=?", (vid,))
        self.conn.commit()

    def set_video_thumb_pos(self, vid: int, pos: float):
        self.conn.execute("UPDATE videos SET thumb_pos=? WHERE id=?", (pos, vid))
        self.conn.commit()

    # ── 태그 ─────────────────────────────────────────
    @staticmethod
    def _tag_table(kind: str) -> tuple[str, str]:
        if kind == "comic":
            return "comic_tags", "comic_id"
        if kind == "video":
            return "video_tags", "video_id"
        raise ValueError(f"알 수 없는 kind: {kind}")

    def _cleanup_refs(self, kind: str, item_ids: list[int]):
        if not item_ids:
            return
        tbl, col = self._tag_table(kind)
        self.conn.executemany(f"DELETE FROM {tbl} WHERE {col}=?", [(i,) for i in item_ids])
        self.conn.executemany(
            "DELETE FROM playlist_items WHERE item_id=? AND playlist_id IN "
            "(SELECT id FROM playlists WHERE kind=?)",
            [(i, kind) for i in item_ids],
        )
        if kind == "comic":
            self.conn.executemany("DELETE FROM bookmarks WHERE comic_id=?", [(i,) for i in item_ids])
        self._prune_unused_tags()

    def _prune_unused_tags(self):
        self.conn.execute(
            "DELETE FROM tags WHERE id NOT IN (SELECT tag_id FROM comic_tags UNION SELECT tag_id FROM video_tags)"
        )

    def all_tags(self, kind: str | None = None) -> list[str]:
        if kind is None:
            rows = self.conn.execute("SELECT name FROM tags").fetchall()
        else:
            tbl, _ = self._tag_table(kind)
            rows = self.conn.execute(
                f"SELECT DISTINCT t.name FROM tags t JOIN {tbl} j ON t.id = j.tag_id"
            ).fetchall()
        return sorted((r[0] for r in rows), key=natural_key)

    def tags_map(self, kind: str) -> dict[int, list[str]]:
        tbl, col = self._tag_table(kind)
        out: dict[int, list[str]] = {}
        for item_id, name in self.conn.execute(
            f"SELECT j.{col}, t.name FROM {tbl} j JOIN tags t ON t.id = j.tag_id"
        ):
            out.setdefault(item_id, []).append(name)
        for v in out.values():
            v.sort(key=natural_key)
        return out

    def _ensure_tag_id(self, name: str) -> int:
        self.conn.execute("INSERT OR IGNORE INTO tags(name) VALUES (?)", (name,))
        row = self.conn.execute("SELECT id FROM tags WHERE name=?", (name,)).fetchone()
        return int(row[0])

    def set_item_tags(self, kind: str, item_ids: list[int], add: list[str] = (), remove: list[str] = ()):
        """선택한 항목들에 태그를 일괄 추가/제거."""
        if not item_ids:
            return
        tbl, col = self._tag_table(kind)
        clean_add = []
        seen = set()
        for raw in add:
            n = raw.strip().lstrip("#").strip()
            if n and n.casefold() not in seen:
                seen.add(n.casefold())
                clean_add.append(n)
        clean_rem = [raw.strip().lstrip("#").strip() for raw in remove if raw.strip().lstrip("#").strip()]

        for name in clean_add:
            tid = self._ensure_tag_id(name)
            self.conn.executemany(
                f"INSERT OR IGNORE INTO {tbl}({col}, tag_id) VALUES (?, ?)",
                [(iid, tid) for iid in item_ids],
            )
        for name in clean_rem:
            row = self.conn.execute("SELECT id FROM tags WHERE name=?", (name,)).fetchone()
            if row:
                tid = int(row[0])
                self.conn.executemany(
                    f"DELETE FROM {tbl} WHERE {col}=? AND tag_id=?",
                    [(iid, tid) for iid in item_ids],
                )
        if clean_rem:
            self._prune_unused_tags()
        self.conn.commit()

    def rename_tag(self, old_name: str, new_name: str):
        """태그 이름 변경 (이미 같은 이름의 태그가 있으면 하나로 병합)."""
        new_name = new_name.strip().lstrip("#").strip()
        if not new_name:
            return
        old_row = self.conn.execute("SELECT id, name FROM tags WHERE name=?", (old_name,)).fetchone()
        if not old_row:
            return
        old_id = int(old_row["id"])
        existing = self.conn.execute("SELECT id FROM tags WHERE name=?", (new_name,)).fetchone()
        if existing and int(existing["id"]) != old_id:
            new_id = int(existing["id"])
            for tbl, col in (("comic_tags", "comic_id"), ("video_tags", "video_id")):
                self.conn.execute(
                    f"INSERT OR IGNORE INTO {tbl}({col}, tag_id) SELECT {col}, ? FROM {tbl} WHERE tag_id=?",
                    (new_id, old_id),
                )
                self.conn.execute(f"DELETE FROM {tbl} WHERE tag_id=?", (old_id,))
            self.conn.execute("DELETE FROM tags WHERE id=?", (old_id,))
        else:
            self.conn.execute("UPDATE tags SET name=? WHERE id=?", (new_name, old_id))
        self.conn.commit()

    def delete_tag(self, name: str, kind: str | None = None):
        """태그 삭제. kind('comic'|'video')를 주면 해당 탭 항목에서만 제거 후 미사용 시 정리, None 이면 전체 삭제."""
        row = self.conn.execute("SELECT id FROM tags WHERE name=?", (name,)).fetchone()
        if not row:
            return
        tid = int(row[0])
        if kind is None:
            self.conn.execute("DELETE FROM comic_tags WHERE tag_id=?", (tid,))
            self.conn.execute("DELETE FROM video_tags WHERE tag_id=?", (tid,))
            self.conn.execute("DELETE FROM tags WHERE id=?", (tid,))
        else:
            tbl, _ = self._tag_table(kind)
            self.conn.execute(f"DELETE FROM {tbl} WHERE tag_id=?", (tid,))
            self._prune_unused_tags()
        self.conn.commit()

    # ── 플레이리스트 ──────────────────────────────────
    def playlists(self, kind: str) -> list[dict]:
        pls = [dict(r) for r in self.conn.execute(
            "SELECT * FROM playlists WHERE kind=? ORDER BY created_at, id", (kind,)
        )]
        by_id = {p["id"]: p for p in pls}
        for p in pls:
            p["item_ids"] = []
        if by_id:
            for pid, iid in self.conn.execute(
                "SELECT pi.playlist_id, pi.item_id FROM playlist_items pi "
                "JOIN playlists p ON p.id = pi.playlist_id "
                "WHERE p.kind=? ORDER BY pi.playlist_id, pi.position, pi.item_id",
                (kind,),
            ):
                if pid in by_id:
                    by_id[pid]["item_ids"].append(iid)
        return pls

    def create_playlist(self, kind: str, name: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO playlists(name, kind, created_at) VALUES (?, ?, ?)",
            (name.strip(), kind, time.time()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def rename_playlist(self, playlist_id: int, name: str):
        self.conn.execute("UPDATE playlists SET name=? WHERE id=?", (name.strip(), playlist_id))
        self.conn.commit()

    def delete_playlist(self, playlist_id: int):
        self.conn.execute("DELETE FROM playlist_items WHERE playlist_id=?", (playlist_id,))
        self.conn.execute("DELETE FROM playlists WHERE id=?", (playlist_id,))
        self.conn.commit()

    def add_to_playlist(self, playlist_id: int, item_ids: list[int]) -> int:
        if not item_ids:
            return 0
        existing = {r[0] for r in self.conn.execute(
            "SELECT item_id FROM playlist_items WHERE playlist_id=?", (playlist_id,)
        )}
        pos_row = self.conn.execute(
            "SELECT COALESCE(MAX(position), -1) FROM playlist_items WHERE playlist_id=?", (playlist_id,)
        ).fetchone()
        pos = int(pos_row[0]) + 1
        added = 0
        for iid in item_ids:
            if iid not in existing:
                existing.add(iid)
                self.conn.execute(
                    "INSERT INTO playlist_items(playlist_id, item_id, position) VALUES (?, ?, ?)",
                    (playlist_id, iid, pos),
                )
                pos += 1
                added += 1
        self.conn.commit()
        return added

    def remove_from_playlist(self, playlist_id: int, item_ids: list[int]):
        if not item_ids:
            return
        self.conn.executemany(
            "DELETE FROM playlist_items WHERE playlist_id=? AND item_id=?",
            [(playlist_id, iid) for iid in item_ids],
        )
        self._compact_playlist(playlist_id)
        self.conn.commit()

    def _compact_playlist(self, playlist_id: int):
        ids = [r[0] for r in self.conn.execute(
            "SELECT item_id FROM playlist_items WHERE playlist_id=? ORDER BY position, item_id",
            (playlist_id,),
        )]
        self.conn.executemany(
            "UPDATE playlist_items SET position=? WHERE playlist_id=? AND item_id=?",
            [(idx, playlist_id, iid) for idx, iid in enumerate(ids)],
        )

    def move_playlist_items(self, playlist_id: int, item_ids: list[int], delta: int) -> list[int]:
        """선택한 항목들을 플레이리스트 안에서 위(delta<0) 또는 아래(delta>0)로 한 칸 이동."""
        ids = [r[0] for r in self.conn.execute(
            "SELECT item_id FROM playlist_items WHERE playlist_id=? ORDER BY position, item_id",
            (playlist_id,),
        )]
        sel = set(item_ids)
        if not ids or not sel or delta == 0:
            return ids
        if delta < 0:
            for i in range(1, len(ids)):
                if ids[i] in sel and ids[i - 1] not in sel:
                    ids[i - 1], ids[i] = ids[i], ids[i - 1]
        else:
            for i in range(len(ids) - 2, -1, -1):
                if ids[i] in sel and ids[i + 1] not in sel:
                    ids[i], ids[i + 1] = ids[i + 1], ids[i]
        self.conn.executemany(
            "UPDATE playlist_items SET position=? WHERE playlist_id=? AND item_id=?",
            [(idx, playlist_id, iid) for idx, iid in enumerate(ids)],
        )
        self.conn.commit()
        return ids

    # ── 페이지 북마크 ──────────────────────────────────
    def bookmarks(self, comic_id: int) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT page, note, created_at FROM bookmarks WHERE comic_id=? ORDER BY page",
            (comic_id,),
        )]

    def toggle_bookmark(self, comic_id: int, page: int, note: str = "") -> bool:
        """북마크 토글 → 추가되었으면 True, 해제되었으면 False."""
        exists = self.conn.execute(
            "SELECT 1 FROM bookmarks WHERE comic_id=? AND page=?", (comic_id, page)
        ).fetchone()
        if exists:
            self.conn.execute("DELETE FROM bookmarks WHERE comic_id=? AND page=?", (comic_id, page))
            self.conn.commit()
            return False
        self.conn.execute(
            "INSERT INTO bookmarks(comic_id, page, note, created_at) VALUES (?, ?, ?, ?)",
            (comic_id, page, note, time.time()),
        )
        self.conn.commit()
        return True

    def clear_bookmarks(self, comic_id: int):
        self.conn.execute("DELETE FROM bookmarks WHERE comic_id=?", (comic_id,))
        self.conn.commit()
