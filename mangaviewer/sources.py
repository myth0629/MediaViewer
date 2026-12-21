"""만화 한 권(이미지 폴더 또는 zip/cbz)에서 페이지를 읽는 계층."""
from __future__ import annotations

import io
import os
import re
import zipfile
from pathlib import Path

from PIL import Image, ImageOps

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".jfif"}
ARCHIVE_EXTS = {".zip", ".cbz"}

Image.MAX_IMAGE_PIXELS = 300_000_000  # 긴 웹툰 이미지 허용

_num_re = re.compile(r"(\d+)")


def natural_key(s: str):
    """'10화' 가 '2화' 뒤에 오도록 숫자를 숫자로 비교."""
    # isdigit() 은 ①·² 같은 글자도 True 라서 int() 가 실패한다. \d 와 같은 범위인 isdecimal() 사용.
    return [int(t) if t.isdecimal() else t.casefold() for t in _num_re.split(s)]


def is_under(path: str, dirs) -> bool:
    """path 가 dirs 중 하나이거나 그 아래에 있으면 True (대소문자·구분자 정규화)."""
    p = os.path.normcase(os.path.normpath(path))
    for d in dirs:
        d = os.path.normcase(os.path.normpath(d))
        if p == d or p.startswith(d.rstrip(os.sep) + os.sep):
            return True
    return False


def is_image_name(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in IMAGE_EXTS


def _fix_zip_name(info: zipfile.ZipInfo) -> str:
    """UTF-8 플래그 없는 zip(윈도우 한글 압축)의 cp949 파일명 복원."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        return name.encode("cp437").decode("cp949")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


class ComicSource:
    pages: list[str]

    def read(self, index: int) -> bytes:
        raise NotImplementedError

    def open_stream(self, index: int):
        return io.BytesIO(self.read(index))

    def close(self) -> None:
        pass

    def __len__(self) -> int:
        return len(self.pages)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FolderSource(ComicSource):
    def __init__(self, path: str):
        self.path = path
        names = [n for n in os.listdir(path)
                 if not n.startswith(".") and is_image_name(n) and os.path.isfile(os.path.join(path, n))]
        names.sort(key=natural_key)
        self.pages = names

    def read(self, index: int) -> bytes:
        with open(os.path.join(self.path, self.pages[index]), "rb") as f:
            return f.read()

    def open_stream(self, index: int):
        return open(os.path.join(self.path, self.pages[index]), "rb")


class ZipSource(ComicSource):
    def __init__(self, path: str):
        self.path = path
        self.zf = zipfile.ZipFile(path)
        entries = []
        for info in self.zf.infolist():
            if info.is_dir():
                continue
            display = _fix_zip_name(info)
            base = display.replace("\\", "/")
            if "__MACOSX/" in base or os.path.basename(base).startswith("."):
                continue
            if is_image_name(base):
                entries.append((natural_key(base), info))
        entries.sort(key=lambda e: e[0])
        self._infos = [e[1] for e in entries]
        self.pages = [_fix_zip_name(i) for i in self._infos]

    def read(self, index: int) -> bytes:
        return self.zf.read(self._infos[index])

    def open_stream(self, index: int):
        return self.zf.open(self._infos[index])

    def close(self) -> None:
        self.zf.close()


def open_source(path: str) -> ComicSource:
    if os.path.isdir(path):
        return FolderSource(path)
    if Path(path).suffix.lower() in ARCHIVE_EXTS:
        return ZipSource(path)
    raise ValueError(f"지원하지 않는 형식: {path}")


def decode(data: bytes) -> Image.Image:
    """바이트 → PIL 이미지. 흑백은 L 로 유지해 메모리를 아낀다."""
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P", "PA"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    elif img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    if img.mode == "RGB" and _looks_gray(img):
        img = img.convert("L")
    img.load()
    return img


def _looks_gray(img: Image.Image) -> bool:
    """흑백 원고가 RGB 로 저장된 경우를 감지 (작은 샘플로 판정)."""
    small = img.resize((48, 48), Image.Resampling.NEAREST)
    r, g, b = small.split()
    from PIL import ImageChops
    diff = ImageChops.add(ImageChops.difference(r, g), ImageChops.difference(g, b))
    return diff.getextrema()[1] <= 12


def measure(source: ComicSource, index: int) -> tuple[int, int]:
    """이미지 헤더만 읽어 크기를 얻는다."""
    try:
        with source.open_stream(index) as f:
            with Image.open(f) as im:
                w, h = im.size
                try:
                    orient = im.getexif().get(0x0112, 1)
                except Exception:
                    orient = 1
                return (h, w) if orient in (5, 6, 7, 8) else (w, h)
    except Exception:
        return (0, 0)
