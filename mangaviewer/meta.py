"""작가 / 작품 / 권 정보 추출.

우선순위: 직접 지정(manual) > ComicInfo.xml > 파일 이름 분석 > 폴더 이름.
파일 이름 형식이 제각각이라 '흔한 형식'을 휴리스틱으로 잡고, 애매하면 비워 둔 뒤
사용자가 일괄 편집 창(규칙 + 미리보기)으로 고치도록 한다.
"""
from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET

OPEN = "[(【〔［（「『<"
CLOSE = "])】〕］）」』>"
_PAIRS = dict(zip(OPEN, CLOSE))

# 작가가 아니라 '태그'로 볼 단어들 (대괄호 안에 자주 붙는 것)
_TAG = re.compile(
    r"^(?:완결|완|完結|完|미완|연재중|단행본|전권|전\s*\d+권|\d+\s*권\s*완결|스캔|스캔본|고화질|저화질|"
    r"원본|번역|번역본|정발|정식\s*발매|한국어|한글|일본어|일어|영어|중국어|韓国語|日本語|"
    r"digital|dl版|デジタル版?|raw|jpn?|kor?|eng|chn|chinese|english|korean|japanese|"
    r"애장판|완전판|합본|합본판|소장판|개정판|신장판|完全版|愛蔵版|新装版|컬러|칼라|color|colour|カラー|"
    r"epub|pdf|zip|cbz|webp|jpe?g|png|\d{3,5}(?:p|px)|\d{3,4}\s*[x×]\s*\d{3,4}|"
    r"c\d{2,3}|\d{4}(?:[.\-]\d{1,2}){0,2}|\d{2}\.\d{2}|"
    r"성인|19금|r-?18|18\+|무수정|수정)$",
    re.IGNORECASE)

# 권/화 번호 (오른쪽에서부터 찾는다)
_VOL_PATTERNS = [
    re.compile(r"제?\s*(\d+(?:\.\d+)?)(?:\s*[-~]\s*\d+)?\s*(?:권|화|부|편|장)(?:\s*(?:완결|完))?"),
    re.compile(r"第?\s*(\d+(?:\.\d+)?)\s*[巻卷話话冊]"),
    re.compile(r"\b(?:vol(?:ume)?|v|ep(?:isode)?|ch(?:apter)?|no|#)\s*\.?\s*(\d+(?:\.\d+)?)", re.IGNORECASE),
    re.compile(r"(?<![\d.])(\d{1,4}(?:\.\d)?)(?:\s*[-~]\s*\d{1,4})?\s*$"),   # 끝에 붙은 숫자
]
_UPPER_LOWER = {"상": 1, "중": 2, "하": 3, "上": 1, "中": 2, "下": 3, "前": 1, "後": 2, "전편": 1, "후편": 2}

_SEP = re.compile(r"\s+[-–—|/]\s+|\s*[|｜]\s*")


def _clean(s: str) -> str:
    if " " not in s and s.count("_") >= 1:
        s = s.replace("_", " ")
    s = s.replace("　", " ")
    return re.sub(r"\s+", " ", s).strip()


def _strip_edges(s: str) -> str:
    return s.strip(" -_.,~·:;").strip()


def is_tag(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    parts = re.split(r"[,\s/+]+", t)
    return all(_TAG.match(p) for p in parts if p)


def _take_leading_group(s: str):
    s = s.lstrip()
    if not s or s[0] not in _PAIRS:
        return None, s
    close = _PAIRS[s[0]]
    depth, i = 0, 0
    for i, ch in enumerate(s):
        if ch == s[0]:
            depth += 1
        elif ch == close:
            depth -= 1
            if depth == 0:
                return s[1:i].strip(), s[i + 1:]
    return None, s


def _take_trailing_group(s: str):
    s = s.rstrip()
    if not s or s[-1] not in CLOSE:
        return None, s
    close = s[-1]
    opener = OPEN[CLOSE.index(close)]
    depth = 0
    for i in range(len(s) - 1, -1, -1):
        ch = s[i]
        if ch == close:
            depth += 1
        elif ch == opener:
            depth -= 1
            if depth == 0:
                return s[i + 1:-1].strip(), s[:i]
    return None, s


def _author_from_group(inner: str) -> str:
    # 동인지 형식 "[서클명 (작가명)]" → 작가명
    m = re.match(r"^(.+?)\s*[(（](.+?)[)）]$", inner)
    return (m.group(2) if m else inner).strip()


def extract_volume(s: str):
    """문자열 끝쪽의 권/화 번호를 떼어낸다 → (번호 또는 None, 나머지)."""
    best = None
    for pat in _VOL_PATTERNS:
        for m in pat.finditer(s):
            if best is None or m.end() > best.end() or (m.end() == best.end() and m.start() < best.start()):
                best = m
        if best is not None and best.end() >= len(s.rstrip()) - 1:
            break
    if best is not None:
        # 번호 뒤에 글자가 많이 남으면 부제일 가능성 → 번호만 떼고 뒤는 유지
        vol = float(best.group(1))
        rest = (s[:best.start()] + " " + s[best.end():]).strip()
        return vol, rest
    m = re.search(r"(?:^|\s)(상|중|하|上|中|下|前|後|전편|후편)\s*$", s)
    if m:
        return float(_UPPER_LOWER[m.group(1)]), s[:m.start()]
    return None, s


def parse_name(stem: str, known_authors: frozenset | set = frozenset()) -> dict:
    """파일/폴더 이름 → {'author', 'work', 'volume'} (모르면 빈 값)."""
    s = _clean(stem)
    author = ""
    vol_from_group = None

    # 1) 앞쪽 괄호 묶음: 태그는 버리고, 처음 나온 것은 작가로 본다
    while True:
        inner, rest = _take_leading_group(s)
        if inner is None:
            break
        s = rest
        if not inner or is_tag(inner):
            continue
        v, left = extract_volume(inner)
        if v is not None and not _strip_edges(left):
            vol_from_group = v
            continue
        if not author:
            author = _author_from_group(inner)

    # 2) 뒤쪽 괄호 묶음: 태그는 버리고, '아는 작가'이거나 앞에서 작가를 못 찾았으면 작가로
    trailing_candidates = []
    while True:
        inner, rest = _take_trailing_group(s)
        if inner is None:
            break
        s = rest
        if not inner or is_tag(inner):
            continue
        v, left = extract_volume(inner)
        if v is not None and not _strip_edges(left):
            vol_from_group = vol_from_group or v
            continue
        trailing_candidates.append(_author_from_group(inner))
    for cand in trailing_candidates:
        if cand in known_authors or (not author and _looks_like_name(cand)):
            author = author or cand
            break

    # 3) "작품 - 작가" / "작가 - 작품": 아는 작가 목록으로 판단 (모르면 건드리지 않음)
    parts = [p for p in _SEP.split(s) if p.strip()]
    if len(parts) >= 2:
        if parts[-1].strip() in known_authors or _strip_edges(extract_volume(parts[-1])[1]) in known_authors:
            cand = parts[-1].strip()
            v, left = extract_volume(cand)
            if not author:
                author = _strip_edges(left) if v is not None else cand
            s = " - ".join(parts[:-1]) + (f" {v:g}" if v is not None else "")
        elif parts[0].strip() in known_authors:
            if not author:
                author = parts[0].strip()
            s = " - ".join(parts[1:])

    # 4) 권 번호
    vol, s = extract_volume(s)
    if vol is None:
        vol = vol_from_group
    work = _strip_edges(re.sub(r"\s+", " ", s))
    # 아는 작가 이름이 작품명 앞/뒤에 붙어 있는 경우 ("오다 에이치로 원피스 01")
    if not author and work:
        for a in known_authors:
            if len(a) >= 2 and (work.startswith(a + " ") or work.endswith(" " + a)):
                author = a
                work = _strip_edges(work[len(a):] if work.startswith(a + " ") else work[:-len(a)])
                break
    return {"author": author, "work": work, "volume": vol}


def _looks_like_name(s: str) -> bool:
    """뒤쪽 괄호 안 글자가 작가 이름처럼 보이는지 (짧고, 숫자로 시작하지 않음)."""
    s = s.strip()
    return 1 < len(s) <= 24 and not s[0].isdigit() and not re.search(r"\d{2,}", s)


def from_folders(path: str, root: str, known_authors=frozenset()) -> dict:
    """상위 폴더 이름에서 작품/작가를 얻는다. root 바로 아래까지만 본다."""
    parent = os.path.dirname(path)
    if os.path.normcase(os.path.normpath(parent)) == os.path.normcase(os.path.normpath(root)):
        return {"author": "", "work": "", "volume": None}
    info = parse_name(os.path.basename(parent), known_authors)
    return info


# ── ComicInfo.xml ────────────────────────────────────────
def parse_comicinfo(data: bytes) -> dict | None:
    if not data or len(data) > 1_000_000:
        return None
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None

    def get(tag):
        el = root.find(tag)
        return (el.text or "").strip() if el is not None and el.text else ""

    writer = get("Writer") or get("Penciller") or get("Artist")
    work = get("Series") or get("Title")
    vol = None
    for tag in ("Volume", "Number"):
        try:
            vol = float(get(tag))
            break
        except ValueError:
            pass
    if not (writer or work):
        return None
    writer = re.split(r"\s*[,;]\s*", writer)[0] if writer else ""
    return {"author": writer, "work": work, "volume": vol}


def read_comicinfo(source) -> dict | None:
    """ComicSource 에서 ComicInfo.xml 을 찾아 읽는다 (zip 은 내부, 폴더는 같은 폴더)."""
    try:
        zf = getattr(source, "zf", None)
        if zf is not None:
            for info in zf.infolist():
                if os.path.basename(info.filename).lower() == "comicinfo.xml" and info.file_size < 1_000_000:
                    return parse_comicinfo(zf.read(info))
            return None
        path = getattr(source, "path", None)
        if path and os.path.isdir(path):
            for name in os.listdir(path):
                if name.lower() == "comicinfo.xml":
                    with open(os.path.join(path, name), "rb") as f:
                        return parse_comicinfo(f.read(1_000_001))
    except Exception:
        return None
    return None


def auto_meta(path: str, kind: str, root: str, source=None, known_authors=frozenset()) -> dict:
    """자동 분석 결과 + 출처('comicinfo' | 'filename')."""
    if source is not None:
        ci = read_comicinfo(source)
        if ci:
            if not ci["work"] or not ci["author"]:
                fb = parse_name(_stem(path, kind), known_authors)
                ci["work"] = ci["work"] or fb["work"]
                ci["author"] = ci["author"] or fb["author"]
                if ci["volume"] is None:
                    ci["volume"] = fb["volume"]
            ci["source"] = "comicinfo"
            return ci
    info = parse_name(_stem(path, kind), known_authors)
    if not info["work"] or not info["author"]:
        folder = from_folders(path, root, known_authors)
        if not info["work"]:
            info["work"] = folder["work"]
        if not info["author"]:
            info["author"] = folder["author"]
    info["source"] = "filename"
    return info


def _stem(path: str, kind: str) -> str:
    base = os.path.basename(os.path.normpath(path))
    return os.path.splitext(base)[0] if kind == "zip" else base


# ── 사용자 규칙 ("[{작가}] {작품} {권}권") ────────────────────
TOKENS = {"{작가}": r"(?P<author>.+?)", "{작품}": r"(?P<work>.+?)", "{권}": r"(?P<vol>\d+(?:\.\d+)?)",
          "{무시}": r".*?", "*": r".*?"}


def compile_rule(rule: str):
    rule = rule.strip()
    if not rule:
        return None
    out, i = [], 0
    keys = sorted(TOKENS, key=len, reverse=True)
    while i < len(rule):
        for k in keys:
            if rule.startswith(k, i):
                out.append(r"\s*" + TOKENS[k] + r"\s*")   # 토큰 앞뒤 띄어쓰기는 자유
                i += len(k)
                break
        else:
            ch = rule[i]
            out.append(r"\s*" if ch == " " else re.escape(ch))
            i += 1
    try:
        return re.compile(r"^\s*" + "".join(out) + r"\s*$", re.IGNORECASE)
    except re.error:
        return None


def apply_rule(rx, stem: str) -> dict | None:
    m = rx.match(_clean(stem)) if rx else None
    if not m:
        return None
    g = m.groupdict()
    vol = g.get("vol")
    return {"author": _strip_edges(g.get("author") or ""), "work": _strip_edges(g.get("work") or ""),
            "volume": float(vol) if vol else None}
