# -*- coding: utf-8 -*-
"""GhostHand WebSocket 网关 v5 —— 多会话隔离 + 通用浏览器自动化。

协议（JSON over WebSocket）
==========================
基础::

    {"cmd": "ping"}
    {"cmd": "attach", "session_id": "...", "url_match": "...", "new_tab": false, "fallback_new_tab": true}
    {"cmd": "launch", "session_id": "...", "user_data_dir": "..."}
    {"cmd": "goto", "session_id": "...", "url": "https://...", "wait_until": "commit"}
    {"cmd": "click", "session_id": "...", "selector": "#btn"}       # 引用当前解析，不用缓存坐标
    {"cmd": "type", "session_id": "...", "selector": "#inp", "text": "中文"}  # 同左
    {"cmd": "hold_drag", "session_id": "...", "selector": "#handle", "selector_to": "#target"}
    {"cmd": "resolve", "session_id": "...", "selector": "#btn", "frame_path": []}  # 只回当前坐标，不动作
    {"cmd": "wait", "session_id": "...", "selector": "#x", "text": "...", "url": "...", "timeout_ms": 10000}
    {"cmd": "logs", "session_id": "...", "clear": false}
    {"cmd": "dialog", "session_id": "...", "action": "accept|dismiss|off"}
    {"cmd": "upload", "session_id": "...", "path": "...", "selector": "input[type=file]"}
    {"cmd": "download", "session_id": "...", "path": "...", "url": "...", "click_selector": "..."}
    {"cmd": "scroll", "session_id": "...", "selector": "#x", "delta": 600}
    {"cmd": "sessions"}                                             # 列出会话（无副作用）
    {"cmd": "close", "session_id": "..."}                           # 关当前标签并清理会话

兼容：``click/type/hold_drag`` 仍接受 ``x/y/x0/y0/x1/y1`` 坐标，
但 CLI 已改为传 ``selector``——页面滚动/重排后由服务端在执行前重新定位。

会话隔离
=======
网关给每个 ``session_id`` 独立 ``GhostDriver`` / 队列 / 标签页。
CLI 每条命令进程退出后仍在本地 ``.gh_current.json`` 记住 ``session``，
下次命令用同一个 id 连回来；不同 Agent 用不同 ``GH_SESSION_ID`` 或不同工作目录。

响应::

    {"type": "result", "cmd": "...", "ok": true, "data": {...}}
    {"type": "error", "cmd": "...", "ok": false, "error": "..."}
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import json
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .driver import GhostDriver
from .queue import TaskQueue


@dataclass
class GatewaySession:
    """一个独立自动化会话：自己的 driver、队列、 stealth 状态。"""

    sid: str
    driver: Optional[GhostDriver] = None
    queue: Optional[TaskQueue] = None
    stealthed: bool = False
    created_at: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)

    def info(self) -> dict:
        url = None
        if self.driver is not None and self.driver._page is not None:
            try:
                url = self.driver.page.url
            except Exception:
                url = None
        return {
            "session_id": self.sid,
            "url": url,
            "created_at": round(self.created_at, 3),
            "last_used": round(self.last_used, 3),
            "has_queue": self.queue is not None,
        }


_SOLO: Optional[concurrent.futures.ThreadPoolExecutor] = (
    None  # 单线程执行器：Playwright sync 对象线程绑定，所有驱动调用必须落在同一线程
)


class Gateway:
    """网关核心：按 session 持有驱动器与队列，命令处理串行。"""

    def __init__(self, cdp_url: str = "http://127.0.0.1:9222", pace: str = "normal") -> None:
        self.cdp_url = cdp_url
        self.pace = pace
        self.sessions: Dict[str, GatewaySession] = {}
        self._lock = threading.RLock()
        self._sessions_lock = threading.RLock()

    # ---------------- 会话管理 ----------------

    @staticmethod
    def _clean_sid(sid: Optional[str]) -> str:
        s = str(sid or "default").strip()
        return s[:64] or "default"

    def _session(self, sid: Optional[str]) -> GatewaySession:
        key = self._clean_sid(sid)
        with self._sessions_lock:
            sess = self.sessions.get(key)
            if sess is None:
                sess = GatewaySession(sid=key)
                self.sessions[key] = sess
            return sess

    def list_sessions(self) -> List[dict]:
        with self._sessions_lock:
            return [s.info() for s in sorted(self.sessions.values(), key=lambda x: x.last_used)]

    def _close_session(self, sid: Optional[str]) -> bool:
        key = self._clean_sid(sid)
        with self._sessions_lock:
            sess = self.sessions.pop(key, None)
        if sess is None:
            return False
        try:
            if sess.driver is not None:
                sess.driver.close_page()
                sess.driver.detach()
        except Exception:
            pass
        return True

    def reap_idle_sessions(self, idle_seconds: float = 1800.0) -> List[str]:
        """关掉长时间无命令的会话，释放 CDP 连接/标签页。"""
        now = time.time()
        stale: List[str] = []
        with self._sessions_lock:
            items = list(self.sessions.items())
        for sid, sess in items:
            if now - sess.last_used >= idle_seconds:
                if self._close_session(sid):
                    stale.append(sid)
        return stale

    # ---------------- 命令处理 ----------------

    def handle(self, msg: dict) -> dict:
        cmd = msg.get("cmd", "")
        try:
            if cmd == "ping":
                return {"type": "result", "cmd": cmd, "ok": True, "data": {"pong": True}}
            if cmd == "sessions":
                return {"type": "result", "cmd": cmd, "ok": True, "data": {"sessions": self.list_sessions()}}
            sess = self._session(msg.get("session_id"))
            with self._lock:
                data = self._dispatch(cmd, msg, sess)
            if cmd != "close":
                sess.last_used = time.time()
            return {"type": "result", "cmd": cmd, "ok": True, "data": data}
        except Exception as e:
            return {"type": "error", "cmd": cmd, "ok": False, "error": f"{type(e).__name__}: {e}"}

    def _dispatch(self, cmd: str, msg: dict, sess: GatewaySession) -> dict:
        if cmd == "attach":
            return self._attach(msg, sess)
        if cmd == "launch":
            self._create_driver(sess, cdp_url=msg.get("cdp_url", self.cdp_url), pace=msg.get("pace", self.pace))
            sess.driver.launch(
                msg["user_data_dir"],
                headless=msg.get("headless", False),
                channel=msg.get("channel"),
            )
            self._ensure_stealth(sess)
            sess.driver.start_logs()
            return {"url": sess.driver.page.url, "session_id": sess.sid, "new_tab": True}
        if cmd == "close":
            closed = self._close_session(msg.get("session_id") or sess.sid)
            return {"closed": 1 if closed else 0, "session_id": sess.sid}

        self._require_driver(sess)
        driver = sess.driver
        assert driver is not None

        if cmd == "goto":
            pg = driver.page
            driver.start_logs()
            pg.goto(
                msg["url"],
                wait_until=msg.get("wait_until", "commit"),
                timeout=int(msg.get("timeout", 30000)),
            )
            return {"url": pg.url, "wait_until": msg.get("wait_until", "commit")}
        if cmd == "click":
            x, y = self._coords(msg, driver, msg.get("selector"), x_key="x", y_key="y")
            driver.human_click(x, y)
            return {"clicked": [round(x), round(y)], "via": "gateway"}
        if cmd == "type":
            if msg.get("selector"):
                x, y = self._coords(msg, driver, msg["selector"])
            else:
                x = msg.get("x")
                y = msg.get("y")
                if x is None or y is None:
                    raise RuntimeError("type 需要 selector 或 x/y")
            driver.human_type(msg["text"], x, y, clear=bool(msg.get("clear", True)))
            return {"typed_chars": len(msg["text"]), "at": [round(x), round(y)], "via": "gateway"}
        if cmd == "scroll":
            driver.human_scroll(msg["delta"])
            return {"delta": msg["delta"]}
        if cmd == "hold_drag":
            if msg.get("selector"):
                x0, y0 = self._coords(msg, driver, msg["selector"])
            else:
                x0, y0 = msg.get("x0"), msg.get("y0")
            if x0 is None or y0 is None:
                raise RuntimeError("hold_drag 需要 selector 或 x0/y0")
            if msg.get("selector_to"):
                msg_to = dict(msg)
                msg_to["frame_path"] = msg.get("frame_path_to") or []
                x1, y1 = self._coords(msg_to, driver, msg["selector_to"])
            elif msg.get("dx") is not None or msg.get("dy") is not None:
                # 相对位移：起点已按 selector 重新定位，位移作用在当前坐标上
                x1 = x0 + float(msg.get("dx", 0) or 0)
                y1 = y0 + float(msg.get("dy", 0) or 0)
            elif msg.get("x1") is not None and msg.get("y1") is not None:
                x1, y1 = msg["x1"], msg["y1"]
            else:
                raise RuntimeError("hold_drag 需要 selector_to / dx/dy / x1/y1")
            driver.hold_drag(x0, y0, x1, y1, msg.get("hold", 1.5), msg.get("drag_speed", 1.0))
            return {"from": [round(x0), round(y0)], "to": [round(x1), round(y1)],
                    "hold_s": msg.get("hold", 1.5), "via": "gateway"}
        if cmd == "resolve":
            x, y = self._coords(msg, driver, msg.get("selector"))
            return {"x": x, "y": y, "selector": msg.get("selector")}
        if cmd == "eval":
            expr = msg.get("expr") or msg.get("code") or ""
            return {"value": driver.page.evaluate(expr)}
        if cmd == "snapshot":
            data = driver.snapshot_data()
            return data
        if cmd == "read":
            pg = driver.page
            text = pg.evaluate("() => document.body ? document.body.innerText : ''")
            return {"title": pg.title(), "url": pg.url, "text": (text or "")[:20000]}
        if cmd == "screenshot":
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
                path = f.name
            driver.page.screenshot(path=path)
            b64 = base64.b64encode(Path(path).read_bytes()).decode()
            Path(path).unlink(missing_ok=True)
            return {"png_base64": b64}
        if cmd == "rhythm_gap":
            return {"gap": driver.rhythm_gap()}
        if cmd == "wait":
            driver.start_logs()
            return driver.wait_for(
                selector=msg.get("selector"),
                text=msg.get("text"),
                url=msg.get("url"),
                timeout_ms=int(msg.get("timeout_ms", 10000)),
            )
        if cmd == "logs":
            return driver.get_logs(clear=bool(msg.get("clear", False)))
        if cmd == "dialog":
            return driver.set_dialog_auto(msg.get("action", "accept"))
        if cmd == "scroll":
            return driver.scroll_to(
                selector=msg.get("selector"),
                delta=msg.get("delta"),
                frame_path=msg.get("frame_path") or [],
            )
        if cmd == "upload":
            return driver.upload_file(
                msg["path"],
                selector=msg.get("selector"),
                trigger_selector=msg.get("trigger_selector"),
                frame_path=msg.get("frame_path") or [],
            )
        if cmd == "download":
            return driver.download_file(
                msg["path"],
                url=msg.get("url"),
                click_selector=msg.get("click_selector"),
                frame_path=msg.get("frame_path") or [],
                timeout_ms=int(msg.get("timeout_ms", 60000)),
            )
        if cmd == "queue_add":
            sess.queue = sess.queue or TaskQueue(
                driver, state_path=msg.get("state_path", "ghosthand_queue.jsonl"), pace=msg.get("pace", self.pace)
            )
            sess.queue.add_many(msg["urls"], msg.get("action", "read"))
            return {"pending": len(sess.queue.pending)}
        if cmd == "queue_run":
            if not sess.queue:
                raise RuntimeError("先 queue_add")
            return sess.queue.run(limit=msg.get("limit"), pace=msg.get("pace", self.pace))
        if cmd == "queue_status":
            if not sess.queue:
                return {"tasks": 0}
            return {
                "tasks": len(sess.queue.tasks),
                "pending": len(sess.queue.pending),
                "done": sum(1 for t in sess.queue.tasks if t.status == "done"),
                "failed": sum(1 for t in sess.queue.tasks if t.status == "failed"),
            }
        raise ValueError(f"未知命令: {cmd}")

    # ---------------- 内部工具 ----------------

    def _create_driver(self, sess: GatewaySession, cdp_url: str, pace: str) -> GhostDriver:
        if sess.driver is None:
            sess.driver = GhostDriver(cdp_url=cdp_url, pace=pace)
            sess.stealthed = False
        return sess.driver

    def _ensure_stealth(self, sess: GatewaySession) -> None:
        if sess.stealthed or sess.driver is None:
            return
        from .stealth import apply_stealth

        try:
            apply_stealth(sess.driver)
        finally:
            sess.stealthed = True

    def _attach(self, msg: dict, sess: GatewaySession) -> dict:
        url_match = msg.get("url_match")
        new_tab = bool(msg.get("new_tab"))
        fallback_new_tab = bool(msg.get("fallback_new_tab", False))

        if sess.driver is None:
            self._create_driver(sess, cdp_url=msg.get("cdp_url", self.cdp_url), pace=msg.get("pace", self.pace))
            assert sess.driver is not None
            if new_tab or not url_match:
                sess.driver.attach(new_tab=True)
            else:
                try:
                    sess.driver.attach(url_match=url_match, new_tab=False)
                except Exception:
                    if not fallback_new_tab:
                        raise
                    sess.driver.attach(new_tab=True)
            self._ensure_stealth(sess)
            sess.driver.start_logs()
            return {"url": sess.driver.page.url, "session_id": sess.sid, "new_tab": bool(new_tab or not url_match)}

        driver = sess.driver
        if new_tab:
            driver.attach(new_tab=True)
            self._ensure_stealth(sess)
            return {"url": driver.page.url, "session_id": sess.sid, "new_tab": True}
        if url_match:
            try:
                driver.attach(url_match=url_match, new_tab=False)
            except Exception:
                if not fallback_new_tab:
                    raise
                driver.attach(new_tab=True)
            self._ensure_stealth(sess)
            return {"url": driver.page.url, "session_id": sess.sid, "reused": True}
        # 无 url_match：复用当前会话页面（不劫持别人的标签）
        self._ensure_stealth(sess)
        driver.start_logs()
        return {"url": driver.page.url, "session_id": sess.sid, "reused": True}

    def _coords(self, msg: dict, driver: GhostDriver, selector: Optional[str],
                x_key: str = "x", y_key: str = "y") -> tuple[float, float]:
        """执行前把选择器解析成当前坐标（修 v3 缓存坐标点击旧位置）。"""
        if not selector:
            if x_key in msg and y_key in msg and msg[x_key] is not None and msg[y_key] is not None:
                return float(msg[x_key]), float(msg[y_key])
            raise RuntimeError(f"需要 selector 或 {x_key}/{y_key}")
        pg = driver.page
        loc = driver.locator(msg.get("frame_path") or [], str(selector))
        try:
            loc.scroll_into_view_if_needed(timeout=2000)
        except Exception:
            pass
        box = loc.bounding_box()
        if not box or box["width"] < 0 or box["height"] < 0:
            raise RuntimeError(f"选择器 {selector!r} 现在不可见/拿不到盒子（页面可能变了，先 snapshot 刷新）")
        return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    @staticmethod
    def _require_driver(sess: GatewaySession) -> None:
        if sess.driver is None:
            raise RuntimeError("会话未 attach：先 open / attach")


async def serve(
    host: str = "127.0.0.1",
    port: int = 8765,
    cdp_url: str = "http://127.0.0.1:9222",
    pace: str = "normal",
    idle_timeout: float = 1800.0,
):
    """启动 WS 网关服务。"""
    import websockets

    global _SOLO
    _SOLO = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="gh-driver")
    gw = Gateway(cdp_url=cdp_url, pace=pace)
    loop = asyncio.get_running_loop()

    async def _call(msg: dict) -> dict:
        return await loop.run_in_executor(_SOLO, gw.handle, msg)

    async def _reaper():
        # 同一单线程执行器关门，避免和驱动调用并发
        while True:
            await asyncio.sleep(60)
            try:
                closed = await loop.run_in_executor(_SOLO, gw.reap_idle_sessions, idle_timeout)
                if closed:
                    print(f"[ghosthand] 回收空闲会话: {', '.join(closed)}", flush=True)
            except Exception as e:  # 回收失败不影响服务
                print(f"[ghosthand] 会话回收失败: {e}", flush=True)

    async def _handler(ws):
        ws_sid: Optional[str] = None
        async for raw in ws:
            try:
                msg = json.loads(raw)
                if not isinstance(msg, dict):
                    raise TypeError("消息必须是对象")
            except Exception:
                await ws.send(json.dumps({"type": "error", "ok": False, "error": "bad json"}, ensure_ascii=False))
                continue
            if not msg.get("session_id"):
                if ws_sid is None:
                    ws_sid = "ws-" + uuid.uuid4().hex[:12]
                msg["session_id"] = ws_sid
            resp = await _call(msg)
            await ws.send(json.dumps(resp, ensure_ascii=False))

    reaper_task = asyncio.create_task(_reaper())
    print(f"[ghosthand] WS 网关监听 ws://{host}:{port}  (CDP: {cdp_url}, pace: {pace}, idle_timeout={idle_timeout}s)")
    try:
        async with websockets.serve(_handler, host, port):
            await asyncio.Future()  # 永久运行
    finally:
        reaper_task.cancel()


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="GhostHand WS 网关")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--cdp", default="http://127.0.0.1:9222")
    ap.add_argument("--pace", default="normal", choices=["cautious", "normal", "brisk"])
    ap.add_argument("--idle-timeout", type=float, default=1800.0)
    a = ap.parse_args()
    asyncio.run(serve(a.host, a.port, a.cdp, a.pace, a.idle_timeout))


if __name__ == "__main__":
    main()