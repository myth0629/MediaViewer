import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QSplitter, QWidget

from mangaviewer import sidebar

MODES = [("work", "작품별", "작품"), ("author", "작가별", "작가"), ("tag", "태그별", "태그")]


@pytest.fixture
def panel():
    app = QApplication.instance() or QApplication([])
    sp = QSplitter()
    p = sidebar.SidePanel(MODES, "work", True, "많은 순", min2=True)
    p.set_nav([("all", "전체", 1284, "books"), ("fav", "즐겨찾기", 3, "star")])
    sp.addWidget(p)
    sp.addWidget(QWidget())
    sp.resize(1000, 700)
    sp.show()
    app.processEvents()
    yield p, sp, app
    sp.close()


def _groups(p, n):
    p.set_groups([p.make_item(f"g{i}", ("group", f"g{i}"), i, "folder") for i in range(n)])


def test_collapse_leaves_rail_with_footer_buttons(panel):
    p, sp, app = panel
    p.set_collapsed(True, sp, 260)
    app.processEvents()
    assert sp.sizes()[0] == sidebar.RAIL_W == p.width()
    assert p.settings_btn.isVisible() and p.update_btn.isVisible() and p.nav_list.isVisible()
    assert not p.group_list.isVisible()
    p.set_collapsed(False, sp, 260)
    app.processEvents()
    assert sp.sizes()[0] == 260 and p.group_list.isVisible()


def test_filter_only_for_long_lists(panel):
    p, _sp, _app = panel
    _groups(p, sidebar.FILTER_MIN_ITEMS - 1)
    assert not p.side_filter.isVisible()
    _groups(p, sidebar.FILTER_MIN_ITEMS)
    assert p.side_filter.isVisible()
    p.side_filter.setText("g1")   # 찾는 중에는 결과가 적어도 입력칸이 사라지지 않는다
    _groups(p, 2)
    assert p.side_filter.isVisible()


def test_group_mode_and_selection(panel):
    p, _sp, _app = panel
    seen = []
    p.group_mode_changed.connect(lambda: seen.append(p.group_mode()))
    p.set_group_mode("tag")
    p.set_group_mode("tag")
    assert seen == ["tag"] and p.group_title.text() == "태그" and not p.act_min2.isVisible()
    _groups(p, 3)
    assert p.select_key(("group", "g1")) and p.nav_list.currentRow() == -1
    assert not p.select_key(("group", "없음")) and p.nav_list.currentRow() == 0


def test_add_button_opens_menu_when_collapsed(panel):
    p, sp, _app = panel
    added, opened = [], []
    p.add_folder_requested.connect(lambda: added.append(1))
    p.roots_menu.aboutToShow.connect(lambda: (p.roots_menu.clear(), p.roots_menu.addAction("폴더 추가…")))
    p.add_btn.click()
    assert added == [1]
    p.set_collapsed(True, sp, 240)
    QTimer.singleShot(50, lambda: (opened.append(p.roots_menu.isVisible()), p.roots_menu.close()))
    p.add_btn.click()
    assert opened == [True] and added == [1]
