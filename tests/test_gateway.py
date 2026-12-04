# -*- coding: utf-8 -*-
"""网关正确性单测：不需要浏览器/9222，用假 driver 验证隔离、引用重解析、close。"""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ghosthand.driver import GhostDriver
from ghosthand.human import KeyEvent
from ghosthand.server import Gateway, GatewaySession


class _FakeKeyboard:
    def __init__(self, log, name="kb"):
        self.log = log
        self.name = name

    def down(self, key):
        self.log.append(("down", key))

    def up(self, key):
        self.log.append(("up", key))

    def insert_text(self, text):
        self.log.append(("insert_text", text))


class _FakePage:
    def __init__(self, url="http://local/page", box=(10.0, 20.0, 100.0, 40.0)):
        self.url = url
        self.box = box
        self.scrolled = False
        self.locator_calls = 0
        self.log = []

    @property
    def keyboard(self):
        return _FakeKeyboard(self.log, name=self.url)

    def locator(self, selector):
        self.locator_calls += 1
        return _FakeLocator(self)


class _FakeLocator:
    def __init__(self, page):
        self.page = page

    @property
    def first(self):
        return self

    def scroll_into_view_if_needed(self, timeout=2000):
        # 页面在第一次 resolve 之后发生滚动：坐标在下一次 bounding_box 时更新
        if self.page.scrolled:
            self.page.box = (self.page.box[0], self.page.box[1] + 120, self.page.box[2], self.page.box[3])
        self.page.scrolled = True

    def bounding_box(self):
        return {"x": self.page.box[0], "y": self.page.box[1],
                "width": self.page.box[2], "height": self.page.box[3]}


class _FakeDriver:
    def __init__(self, url):
        self.closed = False
        self.detached = False
        self._page = _FakePage(url=url)

    @property
    def page(self):
        return self._page

    def close_page(self):
        self.closed = True
        return True

    def detach(self):
        self.detached = True

    def locator(self, frame_path, selector):
        assert not frame_path
        return self._page.locator(selector).first

    def start_logs(self):
        return {"enabled": True}


def test_execute_typing_unicode_via_insert_text():
    d = GhostDriver.__new__(GhostDriver)
    d._page = _FakePage()
    d.execute_typing([
        KeyEvent("down", "中", 0.0, text="中"),
        KeyEvent("up", "中", 0.01, text="中"),
        KeyEvent("down", "a", 0.02),
        KeyEvent("up", "a", 0.03),
    ])
    assert d._page.log == [("insert_text", "中"), ("down", "a"), ("up", "a")]


def test_gateway_resolves_selector_not_cached_coords():
    gw = Gateway()
    sess = GatewaySession(sid="s1")
    sess.driver = _FakeDriver(url="http://local/s1")
    gw.sessions["s1"] = sess

    r1 = gw.handle({"cmd": "resolve", "session_id": "s1", "selector": "#btn"})
    assert r1["ok"] is True
    first_y = r1["data"]["y"]
    r2 = gw.handle({"cmd": "resolve", "session_id": "s1", "selector": "#btn"})
    # 第二次按当前页面重新 scroll+bounding_box，y 已变化（不是缓存坐标）
    assert first_y == 40.0  # box.y=20 + height/2
    assert r2["data"]["y"] == 160.0
    assert sess.driver._page.locator_calls == 2


def test_gateway_sessions_are_isolated_and_close_cleans():
    gw = Gateway()
    s1, s2 = GatewaySession(sid="s1"), GatewaySession(sid="s2")
    s1.driver = _FakeDriver(url="http://local/s1")
    s2.driver = _FakeDriver(url="http://local/s2")
    gw.sessions.update({"s1": s1, "s2": s2})
    listed = gw.handle({"cmd": "sessions"})
    assert {x["url"] for x in listed["data"]["sessions"]} == {"http://local/s1", "http://local/s2"}

    closed = gw.handle({"cmd": "close", "session_id": "s1"})
    assert closed["data"]["closed"] == 1
    assert "s1" not in gw.sessions and "s2" in gw.sessions
    assert s1.driver.closed and s1.driver.detached
    assert not s2.driver.closed


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"\n{len(fns)} tests passed")