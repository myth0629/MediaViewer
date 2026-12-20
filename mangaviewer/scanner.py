"""라이브러리 폴더를 훑어 만화(압축 파일 / 이미지 폴더)를 DB 에 등록."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .db import Database
from .meta import auto_meta
from .sources import ARCHIVE_EXTS, is_image_name, open_source


def _iter_comics(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "__MACOSX"]
        has_images = False
        for name in filenames:
            if name.startswith("."):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext in ARCHIVE_EXTS:
                yield os.path.join(dirpath, name), "zip"
            elif not has_images and is_image_name(name):
                has_images = True
        if has_images:  # 이미지가 직접 들어 있는 폴더 = 한 권
            yield dirpath, "folder"


def _title_and_series(path: str, kind: str, root: str) -> tuple[str, str]:
    p = Path(path)
    title = p.stem if kind == "zip" else p.name
    parent = p.parent
    series = "" if os.path.normpath(parent) == os.path.normpath(root) else parent.name
    return title, series


class Scanner(QObject):
    progress = Signal(str)
    batch = Signal(list)     # 새로 추가/갱신된 권 (dict 목록) — 화면에 점진적으로 추가
    removed = Signal(list)   # 사라진 경로
    finished = Signal(int)   # 새로 추가/갱신된 수

    def __init__(self, roots: list[str]):
        super().__init__()
        self.roots = roots
        self._thread: threading.Thread | None = None
        self._stop = False

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop = True

    def _run(self):
        db = Database()
        changed = 0
        pending: list[str] = []
        last_flush = time.monotonic()

        def flush():
            nonlocal last_flush
            if pending:
                db.commit()
                rows = [r for r in (db.get_by_path(p) for p in pending) if r]
                pending.clear()
                self.batch.emit(rows)
            last_flush = time.monotonic()

        try:
            for root in self.roots:
                if not os.path.isdir(root):
                    continue
                known = db.scan_state_under(root)
                authors = db.known_authors()
                seen = set()
                for path, kind in _iter_comics(root):
                    if self._stop:
                        return
                    seen.add(path)
                    try:
                        mtime = os.path.getmtime(path)
                    except OSError:
                        continue
                    state = known.get(path)
                    # 바뀌지 않았고 작가/작품 분석도 끝난 권은 건너뜀
                    if state and state[0] == mtime and state[1]:
                        continue
                    try:
                        with open_source(path) as src:
                            count = len(src)
                            meta = auto_meta(path, kind, root, src, authors)
                    except Exception:
                        continue
                    if count == 0:
                        continue
                    title, series = _title_and_series(path, kind, root)
                    db.upsert(path, root, title, series, kind, count, mtime, meta)
                    pending.append(path)
                    changed += 1
                    if time.monotonic() - last_flush > 0.4:   # 0.4초마다 화면에 반영
                        flush()
                        self.progress.emit(f"스캔 중… {changed}권 ({title})")
                flush()
                gone = [p for p in known if p not in seen]
                if gone:
                    db.delete_paths(gone)
                    db.commit()
                    changed += len(gone)
                    self.removed.emit(gone)
        finally:
            db.close()
            self.finished.emit(changed)
