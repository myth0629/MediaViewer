"""작가 즐겨찾기: 저장, 작가 목록 맨 위 고정, '즐겨찾는 작가' 분류."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QMenu

from mangaviewer import icons, library
from mangaviewer.config import Settings
from mangaviewer.db import Database
from mangaviewer.library import LibraryWidget


@pytest.fixture
def lib(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "appdata"))
    db = Database(str(tmp_path / "lib.db"))
    for i, author in enumerate(("다작", "다작", "다작", "단권", "숨김", "")):
        db.upsert(f"/c/{i}.zip", "/c", f"책{i}", "", "zip", 10, 1.0,
                  {"author": author, "work": f"책{i}", "volume": 1, "source": "filename"})
    db.commit()
    s = Settings()
    s.extra["group_mode"] = "author"
    w = LibraryWidget(db, s)
    w.resize(1000, 700)
    w.show()
    w.reload()
    app.processEvents()
    yield w, db
    w.shutdown()
    w.close()
    db.close()


def _names(w):
    return [w.group_list.item(i).data(Qt.ItemDataRole.UserRole)[1] for i in range(w.group_list.count())]


def test_saved_across_reopen(tmp_path):
    path = str(tmp_path / "a.db")
    d = Database(path)
    d.set_author_favorite("가", True)
    d.set_author_favorite("가", True)
    d.set_author_favorite("나", True)
    d.set_author_favorite("나", False)
    d.close()
    d = Database(path)
    assert d.favorite_authors() == {"가"}
    d.close()


def test_favorite_is_pinned_even_with_single_volume(lib):
    w, _db = lib
    assert _names(w) == ["", "다작"]
    w.toggle_favorite_author("단권")
    assert _names(w) == ["단권", "", "다작"]
    assert w.group_list.item(0).data(icons.ICON_ROLE) == "star_filled"
    assert w.side_panel.singles_btn.text().startswith("단권 1개")
    w._jump_group("author", "단권")       # 이미 보이므로 단권 숨기기를 끄지 않는다
    assert w.side_panel.act_min2.isChecked() and w.proxy.rowCount() == 1


def test_category_follows_toggle(lib):
    w, _db = lib
    w.toggle_favorite_author("다작")
    w.side_panel.select_key(("cat", "fav_author"))
    w._on_side_selected(("cat", "fav_author"))
    assert w.proxy.rowCount() == 3
    w.toggle_favorite_author("단권")
    assert w.proxy.rowCount() == 4
    w.toggle_favorite_author("다작")
    w.toggle_favorite_author("단권")
    assert w.proxy.rowCount() == 0 and w.stack.currentIndex() == 3


def test_author_menu_toggles_but_not_for_unknown(lib, monkeypatch):
    w, db = lib
    shown = []
    class FakeMenu(QMenu):      # 메뉴를 띄우는 대신 첫 항목을 누른다
        def exec(self, *_):
            shown.append(self.actions()[0].text())
            self.actions()[0].trigger()

    monkeypatch.setattr(library, "QMenu", FakeMenu)

    def menu_at(row):
        w._group_context_menu(w.group_list.visualItemRect(w.group_list.item(row)).center())
    menu_at(0)
    assert shown == []
    menu_at(1)
    assert db.favorite_authors() == {"다작"}
    menu_at(0)
    assert db.favorite_authors() == frozenset() and len(shown) == 2
    w._group_context_menu(QPoint(5, 5000))
    assert len(shown) == 2
