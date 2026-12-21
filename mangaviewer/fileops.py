"""안전한 파일 삭제(Windows 휴지통)와 다중 신호 기반 중복 의심 파일 정리 다이얼로그.

중복 탐지 3단계:
1. exact  : 파일 크기 + 앞·중간·끝 64KB SHA-256 부분 해시 완전 일치
2. visual : 캐시된 표지/영상 썸네일 지각 해시(64-bit dHash) + 쪽수/재생 시간 근접
3. title  : 정규화 제목 · 작품+권 일치 (다른 작가 · 크게 다른 영상 길이는 오탐 방지)
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import unicodedata
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QObject, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QProgressBar, QPushButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout)

from . import theme
from .thumbs import thumb_path
from .videotools import video_thumb_path


def _fmt_dur(sec: float) -> str:
    s = int(sec or 0)
    if s <= 0:
        return ""
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ── Windows 휴지통으로 삭제 ────────────────────────────────
def move_to_trash(path: str) -> None:
    """파일 또는 폴더를 휴지통으로 이동. 실패하면 OSError."""
    abs_path = os.path.abspath(path)
    if not os.path.exists(abs_path):
        return
    if sys.platform == "win32":
        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", wintypes.UINT),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", wintypes.WORD),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", wintypes.LPVOID),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        FO_DELETE = 3
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400
        FOF_WANTNUKEWARNING = 0x4000   # 휴지통을 못 쓰는 위치(네트워크 드라이브·용량 초과)면 영구 삭제 전에 경고

        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = abs_path + "\0\0"
        # FOF_NOCONFIRMATION 만 있으면 휴지통을 못 쓰는 파일은 묻지 않고 영구 삭제된다.
        # FOF_WANTNUKEWARNING 을 함께 주면 그 경우에만 Windows 가 확인 창을 띄운다.
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if op.fAnyOperationsAborted:
            raise OSError("삭제를 취소했습니다")
        if res != 0:
            raise OSError(f"휴지통 이동 실패 (오류 코드 {res})")
        return

    # 비윈도우 환경 폴백: FreeDesktop Trash 또는 ~/.Trash 로 이동
    trash_dir = Path.home() / (".Trash" if sys.platform == "darwin" else ".local/share/Trash/files")
    trash_dir.mkdir(parents=True, exist_ok=True)
    name = os.path.basename(abs_path)
    dst = trash_dir / name
    i = 1
    stem, ext = os.path.splitext(name)
    while dst.exists():
        dst = trash_dir / f"{stem} ({i}){ext}"
        i += 1
    shutil.move(abs_path, str(dst))


# ── 중복 의심 파일 탐색 ──────────────────────────────────
_BRACKET_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)|【[^】]*】|（[^）]*）|〔[^〕]*〕")
_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)
# 괄호 안이 화·권·연도 같은 번호뿐이면 그 번호는 남긴다: "[01]" "(2019)" "(제3권)" "[ep 12]"
_NUMBER_ONLY_RE = re.compile(
    r"^\s*(?:#|ep\.?|e|vol\.?|v|제)?\s*(\d+(?:\.\d+)?)\s*(?:화|권|편|기|회|부|話|巻)?\s*$",
    re.IGNORECASE,
)

REASON_ORDER = {"exact": 0, "visual": 1, "title": 2}


@dataclass
class DuplicateGroup:
    label: str
    items: list[dict]
    reason: str          # "exact" | "visual" | "title"
    reason_label: str    # 사용자 표시 문구


def _strip_bracket(m: re.Match) -> str:
    inner = m.group(0)[1:-1]
    num = _NUMBER_ONLY_RE.match(inner)
    return f" {num.group(1)} " if num else " "


def _compact_title(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").casefold()
    # 괄호를 통째로 지우면 "Show [01]" 과 "Show [02]" 가 같은 제목이 되므로 번호는 남긴다
    stripped = _BRACKET_RE.sub(_strip_bracket, s)
    compact = _NON_WORD_RE.sub("", stripped)
    return compact if len(compact) >= 2 else _NON_WORD_RE.sub("", s)


# 화질·코덱·용량 같은 숫자는 화·권 번호가 아니므로 번호 비교에서 뺀다
_NUM_NOISE_RE = re.compile(
    r"(?<!\d)\d{3,4}[pi](?![a-z0-9])"
    r"|(?<![\d.])\d+(?:\.\d+)?\s*(?:bit|fps|k|kbps|mbps|mb|gb|hz|ch)(?![a-z])"
    r"|(?<![a-z0-9])[xh]\.?26[45](?!\d)"
    r"|(?<![0-9a-z])[0-9a-f]{8}(?![0-9a-z])",
    re.IGNORECASE,
)
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def _title_numbers(text: str) -> frozenset[float]:
    """제목에 들어 있는 화·권·연도 번호 집합 ("[Group] Show [01][1080p]" -> {1})."""
    s = unicodedata.normalize("NFKC", text or "").casefold()
    s = _NUM_NOISE_RE.sub(" ", s)
    return frozenset(float(m) for m in _NUM_RE.findall(s))


def _comic_numbers(c: dict) -> frozenset[float]:
    vol = c.get("volume")
    if vol is not None:
        try:
            return frozenset({float(vol)})
        except (TypeError, ValueError):
            pass
    return _title_numbers(c.get("title") or "")


def _numbers_conflict(a: frozenset[float], b: frozenset[float]) -> bool:
    """서로 상대에게 없는 번호를 갖고 있으면 다른 화·권으로 본다.
    ({1} vs {2} -> 충돌, {1, 2020} vs {1} -> 충돌 아님: 연도만 붙은 같은 권)"""
    return bool(a - b) and bool(b - a)


def _norm_author(text: str) -> str:
    return _NON_WORD_RE.sub("", unicodedata.normalize("NFKC", text or "").casefold())


def _quick_file_hash(path: str, size: int) -> str | None:
    """앞·중간·끝 64KB 샘플로 빠른 파일 동일성 지문(SHA-256)을 계산."""
    chunk = 65536
    try:
        h = hashlib.sha256()
        h.update(str(size).encode("ascii"))
        with open(path, "rb") as f:
            if size <= chunk * 3:
                h.update(f.read())
            else:
                h.update(f.read(chunk))
                f.seek(size // 2 - chunk // 2)
                h.update(f.read(chunk))
                f.seek(size - chunk)
                h.update(f.read(chunk))
        return h.hexdigest()
    except OSError:
        return None


def compute_dhash(img_path: str | Path) -> tuple[int, int] | None:
    """캐시된 JPEG 썸네일에서 128-bit 양방향 dHash(수평 64bit + 수직 64bit)를 계산."""
    try:
        with Image.open(img_path) as im:
            try:
                im.draft("L", (64, 64))
            except Exception:
                pass
            gray = im.convert("L")
            # 수평 그래디언트 (9x8) + 수직 그래디언트 (8x9)
            h_px = list(gray.resize((9, 8), Image.Resampling.BILINEAR).getdata())
            v_px = list(gray.resize((8, 9), Image.Resampling.BILINEAR).getdata())
    except Exception:
        return None
    h_bits = 0
    for row in range(8):
        off = row * 9
        for col in range(8):
            if h_px[off + col] > h_px[off + col + 1]:
                h_bits |= 1 << (row * 8 + col)
    v_bits = 0
    for row in range(8):
        off = row * 8
        for col in range(8):
            if v_px[off + col] > v_px[off + 8 + col]:
                v_bits |= 1 << (row * 8 + col)
    # 단색·여백 위주·단순 줄무늬 표지(낮은 엔트로피)는 오탐 방지를 위해 제외
    hp, vp = h_bits.bit_count(), v_bits.bit_count()
    if hp < 8 or hp > 56 or vp < 8 or vp > 56:
        return None
    return (h_bits, v_bits)


def _hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _dhash_bands(h: int) -> tuple[int, ...]:
    """64-bit 해시를 8개 8-bit 대역으로 분할 (해밍 거리 ≤7 을 100% 후보 포착)."""
    return tuple((h >> (b * 8)) & 0xFF for b in range(8))


def _compute_dhashes_parallel(paths: list[tuple[int, str | Path]],
                              stop_flag: threading.Event | None = None) -> dict[int, tuple[int, int]]:
    """썸네일 dHash 를 멀티스레드로 빠르게 계산."""
    if not paths:
        return {}
    out: dict[int, tuple[int, int]] = {}
    if len(paths) < 32:
        for idx, tp in paths:
            if stop_flag and stop_flag.is_set():
                return {}
            dh = compute_dhash(tp)
            if dh is not None:
                out[idx] = dh
        return out

    def _work(item):
        if stop_flag and stop_flag.is_set():
            return None
        idx, tp = item
        dh = compute_dhash(tp)
        return (idx, dh) if dh is not None else None

    workers = min(8, (os.cpu_count() or 4))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(_work, paths):
            if stop_flag and stop_flag.is_set():
                return {}
            if res is not None:
                out[res[0]] = res[1]
    return out


class _UnionFind:
    def __init__(self, n: int):
        self.parent = list(range(n))
        self.reason: dict[int, str] = {}   # root -> 가장 신뢰도 높은 매칭 사유

    def find(self, x: int) -> int:
        p = self.parent
        while p[x] != x:
            p[x] = p[p[x]]
            x = p[x]
        return x

    def union(self, a: int, b: int, reason: str):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return   # 이미 같은 그룹이면 근거를 바꾸지 않는다
        # 그룹 표시는 가장 약한 근거로 한다. A·B 가 완전 동일이고 C 는 제목만 비슷하면
        # 그룹 전체가 "완전 동일"로 보이면 안 되기 때문 (자동 선택이 C 를 지울 수 있음)
        weakest = reason
        for r in (ra, rb):
            prev = self.reason.get(r)
            if prev and REASON_ORDER[prev] > REASON_ORDER[weakest]:
                weakest = prev
        self.parent[rb] = ra
        self.reason[ra] = weakest


def _pages_close(p1: int, p2: int) -> bool:
    if p1 <= 0 or p2 <= 0:
        return True
    diff = abs(p1 - p2)
    return diff <= max(3, int(max(p1, p2) * 0.12))


def find_comic_duplicates_detailed(
    comics: list[dict],
    *,
    use_exact: bool = True,
    use_visual: bool = True,
    use_title: bool = True,
    stop_flag: threading.Event | None = None,
) -> list[DuplicateGroup]:
    """파일 해시 + 표지 dHash/쪽수 + 제목(작가 검증)으로 중복 의심 만화 그룹을 찾는다."""
    n = len(comics)
    if n < 2:
        return []
    uf = _UnionFind(n)

    # 1단계: 파일 크기 + 부분 SHA-256 완전 일치 (zip/cbz)
    if use_exact:
        by_size: dict[int, list[int]] = {}
        for i, c in enumerate(comics):
            if stop_flag and stop_flag.is_set():
                return []
            if c.get("kind") == "zip":
                sz = _file_size_fast(c, "comic")
                if sz >= 4096:
                    by_size.setdefault(sz, []).append(i)
        for sz, idxs in by_size.items():
            if len(idxs) < 2:
                continue
            by_hash: dict[str, int] = {}
            for i in idxs:
                if stop_flag and stop_flag.is_set():
                    return []
                fh = _quick_file_hash(comics[i]["path"], sz)
                if not fh:
                    continue
                if fh in by_hash:
                    uf.union(by_hash[fh], i, "exact")
                else:
                    by_hash[fh] = i

    # 2단계: 캐시된 표지 썸네일 128-bit 양방향 dHash + 쪽수 근접 (번역본·원제·리네임·재압축본 포착)
    if use_visual:
        thumb_inputs: list[tuple[int, str | Path]] = []
        for i, c in enumerate(comics):
            if stop_flag and stop_flag.is_set():
                return []
            tp = c.get("_thumb_path")
            if tp is None and c.get("mtime"):
                cand = thumb_path(c["path"], c["mtime"])
                if cand.is_file():
                    tp = cand
            if tp:
                thumb_inputs.append((i, tp))

        dmap = _compute_dhashes_parallel(thumb_inputs, stop_flag)
        # 12권 이상에서 똑같이 나오는 표지(번역팀 크레딧·공통 안내 페이지 등)는 표지 비교에서 제외
        dh_freq: dict[tuple[int, int], int] = {}
        for dh in dmap.values():
            dh_freq[dh] = dh_freq.get(dh, 0) + 1
        hashes: list[tuple[int, int, int, int]] = [
            (idx, dh[0], dh[1], int(comics[idx].get("page_count") or 0))
            for idx, dh in dmap.items()
            if dh_freq[dh] < 12
        ]

        # 수평 해시 8-band 인덱스로 O(N) 후보 추출 후 수평·수직 양축 동시 검증
        bands: list[dict[int, list[int]]] = [{} for _ in range(8)]
        checked_pairs: set[tuple[int, int]] = set()
        visual_edges: list[tuple[int, int]] = []
        degree: dict[int, int] = {}
        for pos, (idx, hh, vh, pc) in enumerate(hashes):
            if stop_flag and stop_flag.is_set():
                return []
            bvals = _dhash_bands(hh)
            cands: set[int] = set()
            for bi, bv in enumerate(bvals):
                prev = bands[bi].get(bv)
                if prev:
                    cands.update(prev)
                bands[bi].setdefault(bv, []).append(pos)
            for opos in cands:
                oidx, ohh, ovh, opc = hashes[opos]
                pair = (oidx, idx) if oidx < idx else (idx, oidx)
                if pair in checked_pairs:
                    continue
                checked_pairs.add(pair)
                if not _pages_close(pc, opc):
                    continue
                # 같은 템플릿 표지라도 권·화 번호가 다르면 다른 책이다
                if _numbers_conflict(_comic_numbers(comics[idx]), _comic_numbers(comics[oidx])):
                    continue
                dh_dist = _hamming(hh, ohh)
                if dh_dist <= 5:
                    dv_dist = _hamming(vh, ovh)
                    if dv_dist <= 5 and (dh_dist + dv_dist) <= 8:
                        visual_edges.append(pair)
                        degree[oidx] = degree.get(oidx, 0) + 1
                        degree[idx] = degree.get(idx, 0) + 1
        # 공통 배너/템플릿 표지처럼 10권 이상과 동시 매칭되는 허브 노드는 연쇄 오탐 방지를 위해 제외
        for a, b in visual_edges:
            if degree.get(a, 0) < 10 and degree.get(b, 0) < 10:
                uf.union(a, b, "visual")

    # 3단계: 제목 · 작품+권 유사 (서로 다른 작가가 명시된 경우 오탐 제외)
    if use_title:
        title_buckets: dict[tuple, list[int]] = {}
        for i, c in enumerate(comics):
            work = (c.get("work") or "").strip()
            vol = c.get("volume")
            if work and vol is not None:
                key = ("wv", _compact_title(work), float(vol))
            else:
                norm = _compact_title(work or c["title"])
                if not norm:
                    continue
                key = ("t", norm)
            title_buckets.setdefault(key, []).append(i)

        for idxs in title_buckets.values():
            if len(idxs) < 2:
                continue
            authors = {i: _norm_author(comics[i].get("author") or "") for i in idxs}
            # 작가가 둘 이상 섞인 제목이면 작가 미상 권이 양쪽을 이어 붙이지 않도록 한다
            mixed = len({a for a in authors.values() if a}) > 1
            for pos_a in range(len(idxs)):
                ia = idxs[pos_a]
                aa = authors[ia]
                for pos_b in range(pos_a + 1, len(idxs)):
                    ib = idxs[pos_b]
                    ab = authors[ib]
                    # 둘 다 작가 정보가 있고 서로 다르면 동명 이작으로 보고 묶지 않음
                    if aa and ab and aa != ab:
                        continue
                    if mixed and not (aa and ab):
                        continue
                    uf.union(ia, ib, "title")

    grouped: dict[int, list[int]] = {}
    for i in range(n):
        grouped.setdefault(uf.find(i), []).append(i)

    reason_names = {
        "exact": "완전 동일",
        "visual": "표지·쪽수 일치",
        "title": "제목 유사",
    }
    out: list[DuplicateGroup] = []
    for root, idxs in grouped.items():
        if len(idxs) < 2:
            continue
        items = [comics[i] for i in idxs]
        reason = uf.reason.get(root, "title")
        first = items[0]
        work = (first.get("work") or "").strip()
        vol = first.get("volume")
        label = f"{work} {vol:g}권" if (work and vol is not None) else (work or first["title"])
        out.append(DuplicateGroup(label=label, items=items, reason=reason, reason_label=reason_names[reason]))

    out.sort(key=lambda g: (REASON_ORDER[g.reason], -len(g.items), g.label.casefold()))
    return out


def find_comic_duplicates(comics: list[dict]) -> list[tuple[str, list[dict]]]:
    """중복 의심 만화 그룹 (하위 호환 튜플 반환)."""
    return [(g.label, g.items) for g in find_comic_duplicates_detailed(comics)]


def find_video_duplicates_detailed(
    videos: list[dict],
    *,
    use_exact: bool = True,
    use_visual: bool = True,
    use_title: bool = True,
    stop_flag: threading.Event | None = None,
) -> list[DuplicateGroup]:
    """파일 해시 + 재생시간/썸네일 dHash + 제목(길이 검증)으로 중복 의심 영상 그룹을 찾는다."""
    n = len(videos)
    if n < 2:
        return []
    uf = _UnionFind(n)

    # 1단계: 같은 파일 크기 → 부분 해시 완전 일치 (파일이 없거나 테스트용 가짜 경로면 크기+길이로 폴백)
    if use_exact:
        by_size: dict[int, list[int]] = {}
        for i, v in enumerate(videos):
            if stop_flag and stop_flag.is_set():
                return []
            sz = int(v.get("size") or 0)
            if sz >= 1_048_576:
                by_size.setdefault(sz, []).append(i)
        for sz, idxs in by_size.items():
            if len(idxs) < 2:
                continue
            by_hash: dict[str, int] = {}
            by_dur: dict[int, int] = {}
            for i in idxs:
                if stop_flag and stop_flag.is_set():
                    return []
                fh = _quick_file_hash(videos[i]["path"], sz)
                if fh:
                    if fh in by_hash:
                        uf.union(by_hash[fh], i, "exact")
                    else:
                        by_hash[fh] = i
                else:
                    # 실제 파일 접근 불가(테스트·네트워크 미연결 등) 시 크기+길이(초) 일치 폴백
                    dur = int(round(videos[i].get("duration") or 0))
                    if dur in by_dur:
                        uf.union(by_dur[dur], i, "exact")
                    else:
                        by_dur[dur] = i

    # 2단계: 재생 시간(±2.0초) + 썸네일 장면 128-bit 양방향 dHash 유사
    if use_visual:
        thumb_inputs: list[tuple[int, str | Path]] = []
        for i, v in enumerate(videos):
            if stop_flag and stop_flag.is_set():
                return []
            dur = float(v.get("duration") or 0.0)
            if dur <= 1.0:
                continue
            tp = v.get("_thumb_path")
            if tp is None and v.get("mtime"):
                cand = video_thumb_path(v)
                if cand.is_file():
                    tp = cand
            if tp:
                thumb_inputs.append((i, tp))

        dmap = _compute_dhashes_parallel(thumb_inputs, stop_flag)
        entries: list[tuple[float, int, int, int]] = [
            (float(videos[idx].get("duration") or 0.0), idx, dh[0], dh[1])
            for idx, dh in dmap.items()
        ]
        entries.sort(key=lambda x: x[0])
        m = len(entries)
        visual_edges: list[tuple[int, int]] = []
        degree: dict[int, int] = {}
        for a in range(m):
            if stop_flag and stop_flag.is_set():
                return []
            da, ia, ha, va = entries[a]
            for b in range(a + 1, m):
                db_, ib, hb, vb = entries[b]
                if db_ - da > 2.0:
                    break
                # 같은 오프닝 장면이라도 화 번호가 다르면 다른 영상이다
                if _numbers_conflict(_title_numbers(videos[ia]["title"]), _title_numbers(videos[ib]["title"])):
                    continue
                dh_dist = _hamming(ha, hb)
                if dh_dist <= 6:
                    dv_dist = _hamming(va, vb)
                    if dv_dist <= 6 and (dh_dist + dv_dist) <= 10:
                        visual_edges.append((ia, ib))
                        degree[ia] = degree.get(ia, 0) + 1
                        degree[ib] = degree.get(ib, 0) + 1
        # 시리즈 공통 오프닝/타이틀 카드처럼 8개 이상과 동시에 겹치는 허브는 제외
        for a, b in visual_edges:
            if degree.get(a, 0) < 8 and degree.get(b, 0) < 8:
                uf.union(a, b, "visual")

    # 3단계: 정규화 제목 유사 (둘 다 길이가 있고 차이가 크면 오탐 방지)
    if use_title:
        title_buckets: dict[str, list[int]] = {}
        for i, v in enumerate(videos):
            tk = _compact_title(v["title"])
            if tk:
                title_buckets.setdefault(tk, []).append(i)
        for idxs in title_buckets.values():
            if len(idxs) < 2:
                continue
            durs = {i: float(videos[i].get("duration") or 0.0) for i in idxs}

            def _dur_ok(da: float, db_: float) -> bool:
                return abs(da - db_) <= max(5.0, min(da, db_) * 0.15)

            known = [d for d in durs.values() if d > 0]
            # 길이가 서로 맞지 않는 영상이 섞여 있으면 길이 미상 영상이 양쪽을 이어 붙이지 않도록 한다
            mixed = any(not _dur_ok(known[x], known[y])
                        for x in range(len(known)) for y in range(x + 1, len(known)))
            for pa in range(len(idxs)):
                ia = idxs[pa]
                da = durs[ia]
                for pb in range(pa + 1, len(idxs)):
                    ib = idxs[pb]
                    db_ = durs[ib]
                    if da > 0 and db_ > 0:
                        if not _dur_ok(da, db_):
                            continue
                    elif mixed:
                        continue
                    uf.union(ia, ib, "title")

    grouped: dict[int, list[int]] = {}
    for i in range(n):
        grouped.setdefault(uf.find(i), []).append(i)

    reason_names = {
        "exact": "완전 동일",
        "visual": "장면·길이 일치",
        "title": "제목 유사",
    }
    out: list[DuplicateGroup] = []
    for root, idxs in grouped.items():
        if len(idxs) < 2:
            continue
        items = [videos[i] for i in idxs]
        reason = uf.reason.get(root, "title")
        out.append(DuplicateGroup(label=items[0]["title"], items=items, reason=reason, reason_label=reason_names[reason]))

    out.sort(key=lambda g: (REASON_ORDER[g.reason], -len(g.items), g.label.casefold()))
    return out


def find_video_duplicates(videos: list[dict]) -> list[tuple[str, list[dict]]]:
    """중복 의심 영상 그룹 (하위 호환 튜플 반환)."""
    return [(g.label, g.items) for g in find_video_duplicates_detailed(videos)]


def _fmt_size(b: int) -> str:
    if b <= 0:
        return ""
    if b >= 1 << 30:
        return f"{b / (1 << 30):.1f}GB"
    if b >= 1 << 20:
        return f"{b / (1 << 20):.0f}MB"
    return f"{b / 1024:.0f}KB"


def _fmt_date(ts: float) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _file_size_fast(item: dict, kind: str) -> int:
    if kind == "video":
        return int(item.get("size") or 0)
    if item.get("kind") == "zip":
        try:
            return os.path.getsize(item["path"])
        except OSError:
            return 0
    return 0


def _keep_score(item: dict, kind: str) -> tuple:
    """자동 선택 시 남길(유지할) 항목 우선순위 점수 (높을수록 유지)."""
    if kind == "comic":
        return (
            1 if item.get("favorite") else 0,
            1 if item.get("last_read") else 0,
            int(item.get("page_count") or 0),
            _file_size_fast(item, kind),
            float(item.get("mtime") or 0),
        )
    return (
        1 if item.get("favorite") else 0,
        int(item.get("play_count") or 0),
        int(item.get("height") or 0),
        int(item.get("size") or 0),
        float(item.get("mtime") or 0),
    )


def _item_thumb_icon(item: dict, kind: str) -> QIcon | None:
    if not item.get("mtime"):
        return None
    cand = thumb_path(item["path"], item["mtime"]) if kind == "comic" else video_thumb_path(item)
    if not cand.is_file():
        return None
    pm = QPixmap(str(cand))
    if pm.isNull():
        return None
    sz = QSize(36, 50) if kind == "comic" else QSize(60, 34)
    return QIcon(pm.scaled(sz, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))


class _DupScanWorker(QObject):
    done = Signal(list)

    def __init__(self, kind: str, items: list[dict]):
        super().__init__()
        self._kind = kind
        self._items = list(items)
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, name="DupScanner", daemon=True).start()

    def cancel(self):
        self._stop.set()

    def _run(self):
        if self._kind == "comic":
            groups = find_comic_duplicates_detailed(self._items, stop_flag=self._stop)
        else:
            groups = find_video_duplicates_detailed(self._items, stop_flag=self._stop)
        if not self._stop.is_set():
            self.done.emit(groups)


# ── 중복 파일 정리 다이얼로그 ────────────────────────────
class DuplicatesDialog(QDialog):
    def __init__(self, kind: str, items: list[dict], on_trash_paths, parent=None, on_before_trash=None):
        super().__init__(parent)
        self.kind = kind
        self._on_trash_paths = on_trash_paths
        self._on_before_trash = on_before_trash
        self.deleted_paths: list[str] = []
        self._all_groups: list[DuplicateGroup] = []
        self._worker: _DupScanWorker | None = None
        self._unit = "권" if kind == "comic" else "개"

        self.setWindowTitle(f"중복 의심 {'만화' if kind == 'comic' else '영상'} 찾기")
        self.resize(940, 620)
        theme.apply_dark_titlebar(self)

        self.summary = QLabel("파일 해시 · 표지/장면 유사도 · 제목을 분석하는 중…")
        self.summary.setWordWrap(True)

        # 판정 사유 필터 바
        filter_row = QHBoxLayout()
        filter_row.setSpacing(14)
        self.chk_exact = QCheckBox("완전 동일 (파일 해시)")
        self.chk_visual = QCheckBox("표지·쪽수 일치" if kind == "comic" else "장면·길이 일치")
        self.chk_title = QCheckBox("제목 유사")
        for chk in (self.chk_exact, self.chk_visual, self.chk_title):
            chk.setChecked(True)
            chk.toggled.connect(self._apply_filters)
            filter_row.addWidget(chk)
        filter_row.addStretch()

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(5)
        self.progress.setTextVisible(False)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["제목 (썸네일 비교)", "정보", "수정일", "경로"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setIconSize(QSize(36, 50) if kind == "comic" else QSize(60, 34))
        self.tree.itemDoubleClicked.connect(self._open_item_location)
        hh = self.tree.header()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(0, 340)
        self.tree.setColumnWidth(1, 165)
        self.tree.setColumnWidth(2, 92)

        self.auto_btn = QPushButton("자동 선택 (그룹당 1개 남기기)")
        self.auto_btn.setToolTip("즐겨찾기·읽은 기록·해상도/페이지 수가 높은 1개만 남기고 나머지를 자동 체크합니다")
        self.auto_btn.setEnabled(False)
        self.auto_btn.clicked.connect(self._auto_select)

        self.clear_btn = QPushButton("선택 해제")
        self.clear_btn.setEnabled(False)
        self.clear_btn.clicked.connect(self._clear_checks)

        self.del_btn = QPushButton("선택 항목 휴지통으로 삭제")
        self.del_btn.setProperty("primary", True)
        self.del_btn.setEnabled(False)
        self.del_btn.clicked.connect(self._delete_checked)

        close_btn = QPushButton("닫기")
        close_btn.clicked.connect(self.accept)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        btn_row.addWidget(self.auto_btn)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch()
        btn_row.addWidget(self.del_btn)
        btn_row.addWidget(close_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(9)
        lay.addWidget(self.summary)
        lay.addLayout(filter_row)
        lay.addWidget(self.progress)
        lay.addWidget(self.tree, 1)
        lay.addLayout(btn_row)

        self._worker = _DupScanWorker(kind, items)
        self._worker.done.connect(self._on_scan_done)
        self._worker.start()

    def _on_scan_done(self, groups: list[DuplicateGroup]):
        self._worker = None
        self.progress.hide()
        self._all_groups = groups
        counts = {"exact": 0, "visual": 0, "title": 0}
        for g in groups:
            counts[g.reason] = counts.get(g.reason, 0) + 1
        self.chk_exact.setText(f"완전 동일 ({counts['exact']})")
        v_lbl = "표지·쪽수 일치" if self.kind == "comic" else "장면·길이 일치"
        self.chk_visual.setText(f"{v_lbl} ({counts['visual']})")
        self.chk_title.setText(f"제목 유사 ({counts['title']})")
        self._apply_filters()

    def _apply_filters(self):
        allowed = set()
        if self.chk_exact.isChecked():
            allowed.add("exact")
        if self.chk_visual.isChecked():
            allowed.add("visual")
        if self.chk_title.isChecked():
            allowed.add("title")
        shown = [g for g in self._all_groups if g.reason in allowed]
        self._populate(shown)
        has_any = bool(shown)
        self.auto_btn.setEnabled(has_any)
        self.clear_btn.setEnabled(has_any)
        self.del_btn.setEnabled(has_any)
        total_dups = sum(len(g.items) for g in shown)
        if shown:
            self.summary.setText(
                f"중복 의심 <b>{len(shown)}그룹</b> (총 {total_dups}{self._unit}) — "
                "체크한 항목을 Windows 휴지통으로 보냅니다. 더블클릭하면 파일 위치를 엽니다."
            )
        elif self._all_groups:
            self.summary.setText("선택한 조건에 해당하는 중복 그룹이 없습니다.")
        else:
            self.summary.setText("중복으로 의심되는 항목이 없습니다.")

    def _populate(self, groups: list[DuplicateGroup]):
        self.tree.clear()
        reason_colors = {
            "exact": QColor("#56c88a"),   # 확실: 에메랄드
            "visual": theme.ACCENT,       # 매우 높음: 앰버
            "title": QColor("#8ea4c8"),   # 참고: 소프트 블루그레이
        }
        for g in groups:
            top = QTreeWidgetItem([f"[{g.reason_label}]  {g.label}  ({len(g.items)}개)", "", "", ""])
            f = top.font(0); f.setBold(True); top.setFont(0, f)
            top.setForeground(0, reason_colors.get(g.reason, theme.ACCENT))
            top.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.tree.addTopLevelItem(top)
            ordered = sorted(g.items, key=lambda x: _keep_score(x, self.kind), reverse=True)
            for it in ordered:
                if self.kind == "comic":
                    parts = [f"{it['page_count']}쪽"]
                    sz = _file_size_fast(it, "comic")
                    if sz:
                        parts.append(_fmt_size(sz))
                    if it.get("last_read"):
                        parts.append("읽음")
                    if it.get("favorite"):
                        parts.append("★")
                else:
                    parts = []
                    if it.get("height"):
                        parts.append(f"{min(it['width'], it['height'])}p")
                    dur = _fmt_dur(it.get("duration") or 0)
                    if dur:
                        parts.append(dur)
                    if it.get("size"):
                        parts.append(_fmt_size(it["size"]))
                    if it.get("favorite"):
                        parts.append("★")
                child = QTreeWidgetItem([
                    it["title"], " · ".join(parts), _fmt_date(it.get("mtime") or 0), it["path"]
                ])
                ic = _item_thumb_icon(it, self.kind)
                if ic:
                    child.setIcon(0, ic)
                child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                child.setCheckState(0, Qt.CheckState.Unchecked)
                child.setData(0, Qt.ItemDataRole.UserRole, it)
                child.setForeground(1, theme.SUBTEXT)
                child.setForeground(2, theme.SUBTEXT)
                child.setForeground(3, QColor("#747c8a"))
                top.addChild(child)
            top.setExpanded(True)

    def _auto_select(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                # 첫 번째 항목이 최고 점수(남길 항목), 나머지를 체크
                top.child(j).setCheckState(0, Qt.CheckState.Unchecked if j == 0 else Qt.CheckState.Checked)

    def _clear_checks(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                top.child(j).setCheckState(0, Qt.CheckState.Unchecked)

    def _open_item_location(self, item: QTreeWidgetItem, _col: int):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        p = data["path"]
        target = p if os.path.isdir(p) else os.path.dirname(p)
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _delete_checked(self):
        checked: list[tuple[QTreeWidgetItem, dict]] = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                ch = top.child(j)
                if ch.checkState(0) == Qt.CheckState.Checked:
                    checked.append((ch, ch.data(0, Qt.ItemDataRole.UserRole)))
        if not checked:
            QMessageBox.information(self, "안내", "삭제할 항목을 먼저 체크하세요.")
            return
        # 한 그룹을 전부 체크하면 사본이 하나도 남지 않는다
        all_checked = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            n = top.childCount()
            if n and all(top.child(j).checkState(0) == Qt.CheckState.Checked for j in range(n)):
                all_checked.append(top.text(0))
        if all_checked:
            names = "\n".join(f"· {t}" for t in all_checked[:5])
            more = f"\n외 {len(all_checked) - 5}개" if len(all_checked) > 5 else ""
            ans = QMessageBox.warning(
                self,
                "모두 삭제 확인",
                f"아래 그룹은 모든 항목이 체크되어 하나도 남지 않습니다.\n{names}{more}\n\n그래도 진행할까요?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        ans = QMessageBox.question(
            self,
            "휴지통으로 삭제",
            f"체크한 {len(checked)}개 항목을 휴지통으로 보낼까요?\n(휴지통에서 복원할 수 있습니다)",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if self._on_before_trash:
            self._on_before_trash([data for _, data in checked])
        ok_paths: list[str] = []
        failed: list[str] = []
        for ch, data in checked:
            try:
                move_to_trash(data["path"])
                ok_paths.append(data["path"])
                parent = ch.parent()
                if parent:
                    parent.removeChild(ch)
            except OSError as e:
                failed.append(f"{data['title']}: {e}")
        # 1개 이하로 줄어든 그룹은 목록에서 정리
        for i in range(self.tree.topLevelItemCount() - 1, -1, -1):
            if self.tree.topLevelItem(i).childCount() <= 1:
                self.tree.takeTopLevelItem(i)
        if ok_paths:
            gone = set(ok_paths)
            self._all_groups = [
                DuplicateGroup(g.label, [x for x in g.items if x["path"] not in gone], g.reason, g.reason_label)
                for g in self._all_groups
            ]
            self._all_groups = [g for g in self._all_groups if len(g.items) > 1]
            self.deleted_paths.extend(ok_paths)
            self._on_trash_paths(ok_paths)
        if failed:
            QMessageBox.warning(self, "일부 삭제 실패", "\n".join(failed[:5]))
        rem = self.tree.topLevelItemCount()
        self.summary.setText(
            f"{len(ok_paths)}개를 휴지통으로 보냈습니다. 남은 중복 의심 그룹: <b>{rem}개</b>"
            if rem else f"{len(ok_paths)}개를 휴지통으로 보냈습니다. 남은 중복 의심 항목이 없습니다."
        )

    def done(self, r):
        if self._worker is not None:
            self._worker.cancel()
            try:
                self._worker.done.disconnect()
            except RuntimeError:
                pass
            self._worker = None
        super().done(r)
