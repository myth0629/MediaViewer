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
