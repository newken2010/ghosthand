# -*- coding: utf-8 -*-
"""GhostHand 命令行入口 v5（2026-12-01：通用浏览器自动化 + 发布插件）。

v5 在 v4 基础上补齐“通用浏览器自动化”这条线：
- ``wait``：等元素/文字/URL，不再拿不到加载信号就报失败。
- ``logs``：console / pageerror / requestfailed / dialog 记录。
- ``upload`` / ``download``：协议级选文件、拿文件，宿主浏览器不拦。
- ``dialog``：alert/confirm/prompt 自动 accept/dismiss 可选。
- ``scroll``：拟人滚动或滚动到元素。
- ``launch``：自带 persistent context 启动，下载/上传/弹窗开箱可用。
- 快照覆盖主文档 + 同源 iframe；``@eN`` 引用带 ``frame_path``，能点 iframe。
- 网关 ``goto`` 默认 ``commit``：导航一发出就返回，要等内容用 ``wait``。
- ``recipe``：把上面的能力组成发布流程，默认 dry-run，不点最终发表。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

STATE_FILE = ".gh_current.json"
REFS_FILE = ".gh_refs.json"
GW_URL = os.environ.get("GHOSTHAND_GATEWAY", "ws://127.0.0.1:8765")


def _apply_env_session_files():
    """``GH_SESSION_ID`` 显式指定会话时，用会话专属状态/引用文件。

    同一工作目录跑多个 Agent 时，共用 ``.gh_current.json`` / ``.gh_refs.json``
    会互相覆盖；这里按 session 拆分文件。未设置环境变量时保持旧文件名。
    """
    sid = os.environ.get("GH_SESSION_ID")
    global STATE_FILE, REFS_FILE
    if not sid:
        STATE_FILE, REFS_FILE = ".gh_current.json", ".gh_refs.json"
        return
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", sid)[:40] or "session"
    STATE_FILE = f".gh_current-{safe}.json"
    REFS_FILE = f".gh_refs-{safe}.json"


# ---------------------------------------------------------------- 小工具
def _out(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(code)


def _read_state() -> dict:
    p = Path(STATE_FILE)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_state(d: dict):
    Path(STATE_FILE).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def _connect(url_match: str | None):
    """attach 到 9222 的浏览器；给了 url_match 就复用那个标签，否则开新标签。"""
    from .driver import GhostDriver

    d = GhostDriver(cdp_url=os.environ.get("GHOSTHAND_CDP", "http://127.0.0.1:9222"))
    try:
        d.attach(url_match=url_match, new_tab=not url_match)
        d.start_logs()
    except Exception as e:
        raise RuntimeError("attach 失败（确认 9222 上有开着的浏览器）：%s" % e)
    return d


def _new_session_id() -> str:
    return "gh-" + uuid.uuid4().hex[:12]


def _session_id(st: dict) -> str | None:
    """环境变量优先（多 Agent 同目录时用），否则用状态文件里的会话。"""
    sid = os.environ.get("GH_SESSION_ID") or st.get("session")
    return str(sid) if sid else None


def _require_session(st: dict, what: str) -> str:
    sid = _session_id(st)
    if not sid:
        raise RuntimeError("%s 需要一个会话：先在本目录跑 open；或用 GH_SESSION_ID 指定会话" % what)
    return sid


def _url_match(url: str) -> str:
    return url.split("?")[0]


# ---------------------------------------------------------------- 网关层
def _gw_disabled() -> bool:
    return os.environ.get("GHOSTHAND_DISABLE_GATEWAY", "") not in ("", "0", "false", "False", "no")


def _gw_alive() -> bool:
    """真 WS 握手探活（TCP 通不代表是 WS；8765 这类端口常被别的程序占）。"""
    if _gw_disabled():
        return False
    try:
        import websockets

        async def _ping():
            async with websockets.connect(GW_URL, open_timeout=2) as ws:
                await ws.send(json.dumps({"cmd": "ping"}))
                await asyncio.wait_for(ws.recv(), timeout=3)

        asyncio.run(_ping())
        return True
    except Exception:
        return False


def _gw(cmds: list, timeout: float = 90.0):
    """走网关按顺序发多条命令，返回最后一条的 data。

    调用方必须只在 ``_gw_alive()`` 为真时用；一旦把命令发出去，本函数失败
    一律当作“结果未知”，绝不让上层自动重放副作用命令。
    """
    if _gw_disabled():
        raise RuntimeError("GHOSTHAND_DISABLE_GATEWAY 已设置，不走网关")

    async def _run():
        import websockets

        async with websockets.connect(GW_URL) as ws:
            data = None
            for c in cmds:
                await ws.send(json.dumps(c, ensure_ascii=False))
                raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                r = json.loads(raw)
                if not r.get("ok"):
                    raise RuntimeError("gateway: %s" % json.dumps(r, ensure_ascii=False)[:300])
                data = r.get("data")
            return data

    try:
        return asyncio.run(_run())
    except Exception as e:
        raise RuntimeError("网关命令失败（命令可能已执行，结果未知；不自动回放一次性 attach）：%s" % e)


def _gw_attach_cmd(st: dict, sid: str, new_tab: bool = False, fallback_new_tab: bool = False) -> dict:
    um = st.get("url_match")
    cmd = {"cmd": "attach", "session_id": sid}
    if new_tab:
        cmd["new_tab"] = True
    elif um:
        cmd["url_match"] = um
        if fallback_new_tab:
            cmd["fallback_new_tab"] = True
    return cmd


# ---------------------------------------------------------------- 快照与引用
def _fmt_refs(items: list) -> list:
    return ["%s %s %r @(%d,%d)" % (it.get("ref"), it.get("tag"), (it.get("label") or "")[:34],
                                   it.get("x", 0), it.get("y", 0)) for it in items[:60]]


def _save_refs_from(data: dict):
    items = data.get("items") or []
    refs = {it["ref"]: it for it in items if "ref" in it}
    Path(REFS_FILE).write_text(json.dumps(refs, ensure_ascii=False), encoding="utf-8")


def _read_refs() -> dict:
    p = Path(REFS_FILE)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _selector_for_ref(ref: str | None) -> str | None:
    if not ref:
        return None
    refs = _read_refs()
    if ref not in refs:
        raise RuntimeError("引用 %s 不在表里（有：%s）；先跑 snapshot 刷新" % (ref, ",".join(list(refs)[:8])))
    return refs[ref].get("selector")


def _frame_path_for_ref(ref: str | None) -> list:
    if not ref:
        return []
    refs = _read_refs()
    return refs.get(ref, {}).get("frame_path") or []


def _resolve_ref(ref: str, d) -> tuple[float, float]:
    """一次性模式（或网关不可用）下重新查当前坐标；支持 iframe。"""
    sel = _selector_for_ref(ref)
    if not sel:
        raise RuntimeError("引用 %s 缺选择器信息，先跑 snapshot 刷新" % ref)
    box = d.locator(_frame_path_for_ref(ref), sel).bounding_box()
    if not box:
        raise RuntimeError("元素 %s 现在不可见/拿不到盒子（选择器 %s）" % (ref, sel))
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


# ---------------------------------------------------------------- 命令实现
def cmd_open(args):
    url = args.url
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _session_id(st) or _new_session_id()
        um = st.get("url_match")
        if args.new_tab or not um:
            attach = {"cmd": "attach", "session_id": sid, "new_tab": True}
        else:
            attach = {"cmd": "attach", "session_id": sid, "url_match": um, "fallback_new_tab": True}
        data = _gw([
            attach,
            {"cmd": "goto", "session_id": sid, "url": url, "timeout": args.timeout},
            {"cmd": "snapshot", "session_id": sid},
        ])
        final_url = data.get("url") or url
        _save_refs_from(data)
        _write_state({"url": final_url, "url_match": _url_match(final_url), "session": sid,
                      "gw": GW_URL, "at": time.time()})
        _out({"ok": True, "data": {"url": data.get("url"), "title": data.get("title"),
                                   "refs": _fmt_refs(data.get("items") or []), "n": data.get("n"),
                                   "session_id": sid, "via": "gateway",
                                   "note": "click/fill/drag 用 @eN 引用；引用会在执行前重新解析坐标"}})

    d = _connect(None)
    try:
        d.page.goto(url, wait_until="domcontentloaded", timeout=args.timeout)
        data = d.snapshot_data()
        refs = {it["ref"]: it for it in data["items"]}
        Path(REFS_FILE).write_text(json.dumps(refs, ensure_ascii=False), encoding="utf-8")
        _write_state({"url": data["url"], "url_match": _url_match(data["url"]), "at": time.time()})
        _out({"ok": True, "data": {"url": data["url"], "title": data["title"],
                                   "refs": _fmt_refs(data["items"]), "n": len(data["items"]),
                                   "via": "one-shot",
                                   "note": "click/fill/drag 用 @eN 引用；引用会在执行前重新解析坐标"}})
    except Exception as e:
        _out({"ok": False, "error": "open 失败: %s" % e}, 1)
    finally:
        d.detach()


def cmd_snapshot(args):
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "snapshot")
        data = _gw([_gw_attach_cmd(st, sid), {"cmd": "snapshot", "session_id": sid}])
        _save_refs_from(data)
        _out({"ok": True, "data": {"url": data.get("url"), "title": data.get("title"),
                                   "refs": _fmt_refs(data.get("items") or []), "n": data.get("n"),
                                   "via": "gateway",
                                   "note": "click/fill/drag 用 @eN 引用；引用会在执行前重新解析坐标"}})
    d = _connect(st.get("url_match"))
    try:
        data = d.snapshot_data()
        refs = {it["ref"]: it for it in data["items"]}
        Path(REFS_FILE).write_text(json.dumps(refs, ensure_ascii=False), encoding="utf-8")
        _out({"ok": True, "data": {"url": data["url"], "title": data["title"],
                                   "refs": _fmt_refs(data["items"]), "n": len(data["items"]),
                                   "via": "one-shot",
                                   "note": "click/fill/drag 用 @eN 引用；引用会在执行前重新解析坐标"}})
    except Exception as e:
        _out({"ok": False, "error": "snapshot 失败: %s" % e}, 1)
    finally:
        d.detach()


def cmd_read(args):
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "read")
        data = _gw([_gw_attach_cmd(st, sid), {"cmd": "read", "session_id": sid}])
        _out({"ok": True, "data": {"url": data.get("url"), "title": data.get("title"),
                                   "text": (data.get("text") or "")[:args.chars], "via": "gateway"}})
    d = _connect(st.get("url_match"))
    try:
        text = (d.page.evaluate("() => document.body ? document.body.innerText : ''") or "")[:args.chars]
        _out({"ok": True, "data": {"url": d.page.url, "title": d.page.title(), "text": text, "via": "one-shot"}})
    finally:
        d.detach()


def cmd_eval(args):
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "eval")
        data = _gw([_gw_attach_cmd(st, sid), {"cmd": "eval", "session_id": sid, "expr": args.expr}])
        _out({"ok": True, "data": {"value": data.get("value"), "via": "gateway"}})
    d = _connect(st.get("url_match"))
    try:
        _out({"ok": True, "data": {"value": d.page.evaluate(args.expr), "via": "one-shot"}})
    except Exception as e:
        _out({"ok": False, "error": "eval 失败: %s" % e}, 1)
    finally:
        d.detach()


def cmd_click(args):
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "click")
        sel = _selector_for_ref(args.ref) if args.ref else None
        msg = {"cmd": "click", "session_id": sid}
        if sel:
            msg["selector"] = sel
            msg["frame_path"] = _frame_path_for_ref(args.ref)
        elif args.x is not None and args.y is not None:
            msg["x"] = float(args.x)
            msg["y"] = float(args.y)
        else:
            raise RuntimeError("click 需要 @eN 引用或 --x --y")
        data = _gw([_gw_attach_cmd(st, sid), msg])
        _out({"ok": True, "data": {"clicked": data.get("clicked"), "pace": "human", "via": "gateway",
                                   "note": "执行前按选择器重新定位"}})
    d = _connect(st.get("url_match"))
    try:
        if args.ref:
            x, y = _resolve_ref(args.ref, d)
        else:
            x, y = args.x, args.y
        if x is None or y is None:
            raise RuntimeError("click 需要 @eN 引用或 --x --y")
        d.human_click(x, y)
        _out({"ok": True, "data": {"clicked": [round(x), round(y)], "pace": "human", "via": "one-shot",
                                   "note": "执行前按选择器重新定位"}})
    except Exception as e:
        _out({"ok": False, "error": str(e)}, 1)
    finally:
        d.detach()


def cmd_fill(args):
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "fill")
        sel = _selector_for_ref(args.ref) if args.ref else None
        msg = {"cmd": "type", "session_id": sid, "text": args.value, "clear": True}
        if sel:
            msg["selector"] = sel
            msg["frame_path"] = _frame_path_for_ref(args.ref)
        elif args.x is not None and args.y is not None:
            msg["x"] = float(args.x)
            msg["y"] = float(args.y)
        else:
            raise RuntimeError("fill 需要 @eN 引用或 --x --y")
        data = _gw([_gw_attach_cmd(st, sid), msg])
        _out({"ok": True, "data": {"typed_chars": len(args.value), "at": data.get("at"),
                                   "note": "聚焦后按选择器重新定位；中文走 insertText", "via": "gateway"}})
    d = _connect(st.get("url_match"))
    try:
        if args.ref:
            x, y = _resolve_ref(args.ref, d)
        elif args.x is not None and args.y is not None:
            x, y = args.x, args.y
        else:
            raise RuntimeError("fill 需要 @eN 引用或 --x --y")
        d.human_type(args.value, x, y, clear=True)
        _out({"ok": True, "data": {"typed_chars": len(args.value), "at": [round(x), round(y)],
                                   "note": "聚焦后按选择器重新定位；中文走 insertText", "via": "one-shot"}})
    except Exception as e:
        _out({"ok": False, "error": str(e)}, 1)
    finally:
        d.detach()


def cmd_drag(args):
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "drag")
        sel = _selector_for_ref(args.ref) if args.ref else None
        sel_to = _selector_for_ref(args.to) if args.to else None
        msg = {"cmd": "hold_drag", "session_id": sid, "hold": args.hold, "drag_speed": args.speed}
        if sel:
            msg["selector"] = sel
            msg["frame_path"] = _frame_path_for_ref(args.ref)
        elif args.x is not None and args.y is not None:
            msg["x0"] = float(args.x)
            msg["y0"] = float(args.y)
        else:
            raise RuntimeError("drag 需要起点：@eN 或 --x --y")
        if sel_to:
            msg["selector_to"] = sel_to
            msg["frame_path_to"] = _frame_path_for_ref(args.to)
        elif args.dx is not None or args.dy is not None:
            # 相对位移由网关在执行前按起点选择器定位后计算（不用缓存坐标）
            msg["dx"] = float(args.dx or 0)
            msg["dy"] = float(args.dy or 0)
        elif args.x is not None and args.y is not None:
            raise RuntimeError("坐标起点也要终点：--to @eN 或 --dx/--dy")
        else:
            raise RuntimeError("drag 需要终点：--to @eN 或 --dx/--dy")
        data = _gw([_gw_attach_cmd(st, sid), msg])
        _out({"ok": True, "data": {"from": data.get("from"), "to": data.get("to"),
                                   "hold_s": args.hold, "pace": "human 分段拖+贝塞尔", "via": "gateway",
                                   "note": "执行前把起/终点选择器重新定位"}})
    d = _connect(st.get("url_match"))
    try:
        if args.ref:
            x0, y0 = _resolve_ref(args.ref, d)
        elif args.x is not None and args.y is not None:
            x0, y0 = args.x, args.y
        else:
            raise RuntimeError("drag 需要起点：@eN 或 --x --y")
        if args.to:
            x1, y1 = _resolve_ref(args.to, d)
        else:
            x1, y1 = x0 + (args.dx or 0), y0 + (args.dy or 0)
        d.hold_drag(x0, y0, x1, y1, hold_seconds=args.hold, drag_speed=args.speed)
        _out({"ok": True, "data": {"from": [round(x0), round(y0)], "to": [round(x1), round(y1)],
                                   "hold_s": args.hold, "pace": "human 分段拖+贝塞尔", "via": "one-shot",
                                   "note": "执行前把起/终点选择器重新定位"}})
    except Exception as e:
        _out({"ok": False, "error": str(e)}, 1)
    finally:
        d.detach()


def cmd_shot(args):
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "shot")
        data = _gw([_gw_attach_cmd(st, sid), {"cmd": "screenshot", "session_id": sid}])
        path = args.path or ("gh-shot-%d.png" % int(time.time()))
        import base64

        Path(path).write_bytes(base64.b64decode(data.get("png_base64") or ""))
        _out({"ok": True, "data": {"path": str(Path(path).resolve()), "bytes": os.path.getsize(path),
                                   "via": "gateway"}})
    d = _connect(st.get("url_match"))
    try:
        path = args.path or ("gh-shot-%d.png" % int(time.time()))
        d.page.screenshot(path=path, full_page=args.full)
        _out({"ok": True, "data": {"path": str(Path(path).resolve()), "bytes": os.path.getsize(path),
                                   "via": "one-shot"}})
    except Exception as e:
        _out({"ok": False, "error": "shot 失败: %s" % e}, 1)
    finally:
        d.detach()


def cmd_wait(args):
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "wait")
        msg = {"cmd": "wait", "session_id": sid, "timeout_ms": args.timeout_ms}
        if args.selector:
            msg["selector"] = args.selector
        elif args.text:
            msg["text"] = args.text
        elif args.url:
            msg["url"] = args.url
        data = _gw([_gw_attach_cmd(st, sid), msg])
        _out({"ok": True, "data": data, "via": "gateway"})
    d = _connect(st.get("url_match"))
    try:
        d.start_logs()
        data = d.wait_for(selector=args.selector, text=args.text, url=args.url, timeout_ms=args.timeout_ms)
        _out({"ok": True, "data": data, "via": "one-shot"})
    finally:
        d.detach()


def cmd_logs(args):
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "logs")
        data = _gw([_gw_attach_cmd(st, sid), {"cmd": "logs", "session_id": sid, "clear": args.clear}])
        _out({"ok": True, "data": data, "via": "gateway"})
    d = _connect(st.get("url_match"))
    try:
        d.start_logs()
        if args.collect_ms:
            d.page.wait_for_timeout(int(args.collect_ms))
        data = d.get_logs(clear=args.clear)
        _out({"ok": True, "data": data, "via": "one-shot",
              "note": "一次性 attach 只能收集本次连接后的日志；常驻日志用网关"})
    finally:
        d.detach()


def cmd_dialog(args):
    st = _read_state()
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "dialog")
        data = _gw([_gw_attach_cmd(st, sid), {"cmd": "dialog", "session_id": sid, "action": args.action}])
        _out({"ok": True, "data": data, "via": "gateway"})
    d = _connect(st.get("url_match"))
    try:
        data = d.set_dialog_auto(args.action)
        _out({"ok": True, "data": data, "via": "one-shot"})
    finally:
        d.detach()


def cmd_upload(args):
    st = _read_state()
    selector = args.selector or (_selector_for_ref(args.ref) if args.ref else None)
    trigger = args.trigger_selector or (_selector_for_ref(args.trigger_ref) if args.trigger_ref else None)
    frame_path = _frame_path_for_ref(args.ref or args.trigger_ref)
    if not selector and not trigger:
        raise RuntimeError("upload 需要 --selector/--ref 或 --trigger-selector/--trigger-ref")
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "upload")
        msg = {"cmd": "upload", "session_id": sid, "path": args.path, "frame_path": frame_path}
        if selector:
            msg["selector"] = selector
        if trigger:
            msg["trigger_selector"] = trigger
        data = _gw([_gw_attach_cmd(st, sid), msg])
        _out({"ok": True, "data": data, "via": "gateway"})
    d = _connect(st.get("url_match"))
    try:
        data = d.upload_file(args.path, selector=selector, trigger_selector=trigger, frame_path=frame_path)
        _out({"ok": True, "data": data, "via": "one-shot"})
    finally:
        d.detach()


def cmd_download(args):
    st = _read_state()
    path = args.path or ("gh-download-%d" % int(time.time()))
    click_selector = None
    frame_path = []
    if args.ref:
        click_selector = _selector_for_ref(args.ref)
        frame_path = _frame_path_for_ref(args.ref)
    elif args.selector:
        click_selector = args.selector
    if not args.url and not click_selector:
        raise RuntimeError("download 需要 --url 或 --ref/--selector")
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "download")
        msg = {"cmd": "download", "session_id": sid, "path": path,
               "url": args.url, "click_selector": click_selector,
               "frame_path": frame_path, "timeout_ms": args.timeout_ms}
        data = _gw([_gw_attach_cmd(st, sid), msg])
        _out({"ok": True, "data": data, "via": "gateway"})
    d = _connect(st.get("url_match"))
    try:
        data = d.download_file(path, url=args.url, click_selector=click_selector,
                               frame_path=frame_path, timeout_ms=args.timeout_ms)
        _out({"ok": True, "data": data, "via": "one-shot"})
    finally:
        d.detach()


def cmd_scroll(args):
    st = _read_state()
    selector = args.selector or (_selector_for_ref(args.ref) if args.ref else None)
    frame_path = _frame_path_for_ref(args.ref) if args.ref else []
    if not selector and args.delta is None:
        raise RuntimeError("scroll 需要 --selector/--ref 或 --delta")
    use_gw = _gw_alive()
    if use_gw:
        sid = _require_session(st, "scroll")
        msg = {"cmd": "scroll", "session_id": sid, "delta": args.delta, "frame_path": frame_path}
        if selector:
            msg["selector"] = selector
        data = _gw([_gw_attach_cmd(st, sid), msg])
        _out({"ok": True, "data": data, "via": "gateway"})
    d = _connect(st.get("url_match"))
    try:
        data = d.scroll_to(selector=selector, delta=args.delta, frame_path=frame_path)
        _out({"ok": True, "data": data, "via": "one-shot"})
    finally:
        d.detach()


def cmd_launch(args):
    if not _gw_alive():
        _out({"ok": False, "error": "launch 需要 WS 网关在线（本地启动一个 ghosthand serve）"}, 1)
    st = _read_state()
    sid = _require_session(st, "launch")
    msg = {"cmd": "launch", "session_id": sid, "user_data_dir": args.user_data_dir,
           "headless": args.headless, "channel": args.channel}
    data = _gw([msg])
    _out({"ok": True, "data": data, "via": "gateway"})


def cmd_sessions(args):
    """列网关里的会话（只读，多 Agent 调试隔离用）。"""
    if not _gw_alive():
        _out({"ok": False, "error": "WS 网关不在线（GHOSTHAND_GATEWAY=%s）" % GW_URL}, 1)
    data = _gw([{"cmd": "sessions"}])
    _out({"ok": True, "data": {"sessions": data.get("sessions", []), "gateway": GW_URL}})


def cmd_close(args):
    st = _read_state()
    sid = _session_id(st)
    closed = 0
    via = "none"
    note = "没有当前标签"
    try:
        if sid and _gw_alive():
            data = _gw([{"cmd": "close", "session_id": sid}])
            closed = int(data.get("closed", 0))
            via = "gateway"
            note = "已关当前标签并清理会话"
        elif st.get("url_match"):
            via = "one-shot"
            note = "只关当前标签，不动浏览器"
            try:
                d = _connect(st["url_match"])
                try:
                    closed = 1 if d.close_page() else 0
                finally:
                    d.detach()
            except Exception as e:
                note = "没有可关的当前标签（%s）" % str(e)[:120]
    finally:
        Path(STATE_FILE).unlink(missing_ok=True)
        Path(REFS_FILE).unlink(missing_ok=True)
    _out({"ok": True, "data": {"closed": closed, "session_id": sid, "via": via, "note": note}})


def cmd_doctor(args):
    import subprocess

    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add("python 版本", sys.version_info >= (3, 9), "Python %d.%d.%d" % sys.version_info[:3])
    t0 = time.time()
    try:
        import playwright  # noqa: F401

        add("playwright 可导入", True, "import ok")
    except Exception as e:
        add("playwright 可导入", False, str(e))
    add("包导入耗时（NAS 装会 >5s）", time.time() - t0 < 5.0,
        "%.1fs（>5s 说明装在网络上，用 install.ps1 装本地）" % (time.time() - t0))
    try:
        with __import__("urllib.request", fromlist=["urlopen"]).urlopen("http://127.0.0.1:9222/json/version", timeout=4) as r:
            v = json.loads(r.read().decode())
            add("CDP 9222 浏览器在线", True, v.get("Browser", "?"))
    except Exception as e:
        add("CDP 9222 浏览器在线", False, "%s——用 Edge/Chrome --remote-debugging-port=9222 起一个" % e)
    try:
        import websockets  # noqa: F401

        add("websockets 可导入（WS 网关用）", True, "ok")
    except Exception:
        add("websockets 可导入（WS 网关用）", False, "pip install websockets")
    gw_ok = _gw_alive()
    add("WS 网关在线（常驻模式）", gw_ok, "%s——起着就走网关（快），没起走一次性 attach" % GW_URL)
    if gw_ok:
        try:
            data = _gw([{"cmd": "sessions"}])
            add("网关会话隔离可用", True, "sessions=%d" % len(data.get("sessions", [])))
        except Exception as e:
            add("网关会话隔离可用", False, str(e))
    else:
        add("网关会话隔离可用", False, "网关未启动，无法隔离")
    add("selftest 可用（冒烟）", (Path(__file__).parent / "selftest.py").exists(), "跑 python -m ghosthand selftest")
    n_ok = sum(1 for c in checks if c["ok"])
    _out({"ok": n_ok == len(checks), "data": {"checks": checks,
          "summary": "%d/%d ok" % (n_ok, len(checks)),
          "note": "ghosthand v5 CLI（多会话网关 + iframe/日志/上传/下载/等待/滚动/launch）"}})


# ---------------------------------------------------------------- 旧命令保留
def _old_serve(a):
    from .server import serve as _serve

    asyncio.run(_serve(a.host, a.port, a.cdp, a.pace, a.idle_timeout))


def _old_run(a):
    from .driver import GhostDriver
    from .stealth import apply_stealth

    d = GhostDriver(cdp_url=a.cdp, pace=a.pace, seed=a.seed)
    d.attach(new_tab=True)
    apply_stealth(d)
    d.page.goto(a.url, wait_until="domcontentloaded", timeout=30000)
    d.human_scroll(700)
    text = d.page.evaluate("() => document.body ? document.body.innerText : ''")
    print("TITLE:", d.page.title())
    print("URL:", d.page.url)
    print("TEXT:", (text or "")[:3000])
    d.detach()


def _old_queue(a):
    from .driver import GhostDriver
    from .stealth import apply_stealth
    from .queue import TaskQueue

    d = GhostDriver(cdp_url=a.cdp, pace=a.pace)
    d.attach(new_tab=True)
    apply_stealth(d)
    q = TaskQueue(d, state_path=a.state, pace=a.pace)
    urls = [l.strip() for l in Path(a.urls).read_text(encoding="utf-8").splitlines() if l.strip()]
    q.add_many(urls)
    print("STATS:", q.run(limit=a.limit))
    d.detach()


def _old_selftest(a):
    from .selftest import run_selftest

    sys.exit(0 if run_selftest() else 1)


def cmd_recipe(args):
    """发布插件：按 recipe 可信输入；默认 dry-run，不点最终发表。"""
    from .recipes import _load_recipe, run_recipe

    result = run_recipe(_load_recipe(args.recipe), args)
    print(json.dumps(result, ensure_ascii=False))
    if not result.get("ok"):
        sys.exit(1)


def main() -> None:
    _apply_env_session_files()
    ap = argparse.ArgumentParser(prog="ghosthand", description="GhostHand 拟人浏览器自动化（v5：通用浏览器自动化 + 发布插件）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("open", help="attach/建会话，导航到 url，出 @eN 快照")
    p.add_argument("url")
    p.add_argument("--timeout", type=int, default=30000)
    p.add_argument("--new-tab", action="store_true", help="强制开新标签（否则复用当前会话标签）")
    p.set_defaults(fn=cmd_open)

    p = sub.add_parser("snapshot", help="当前标签的交互元素 @eN 快照（写 .gh_refs.json）")
    p.set_defaults(fn=cmd_snapshot)

    p = sub.add_parser("read", help="标题+正文（JSON）")
    p.add_argument("--chars", type=int, default=4000)
    p.set_defaults(fn=cmd_read)

    p = sub.add_parser("eval", help="跑页面 JS，打印返回值（读状态/判定反馈就用它）")
    p.add_argument("expr")
    p.set_defaults(fn=cmd_eval)

    p = sub.add_parser("click", help="拟人点击：@eN 引用或 --x --y")
    p.add_argument("ref", nargs="?", default=None)
    p.add_argument("--x", type=float, default=None)
    p.add_argument("--y", type=float, default=None)
    p.set_defaults(fn=cmd_click)

    p = sub.add_parser("fill", help="聚焦+拟人打字：@eN 引用或 --x --y（中文走 insertText）")
    p.add_argument("ref", nargs="?", default=None)
    p.add_argument("--value", required=True)
    p.add_argument("--x", type=float, default=None)
    p.add_argument("--y", type=float, default=None)
    p.set_defaults(fn=cmd_fill)

    p = sub.add_parser("drag", help="长按拟人拖拽（滑块）：@eN 起点 + --to @eN 或 --dx --dy")
    p.add_argument("ref", nargs="?", default=None)
    p.add_argument("--to", default=None)
    p.add_argument("--dx", type=float, default=None)
    p.add_argument("--dy", type=float, default=None)
    p.add_argument("--x", type=float, default=None)
    p.add_argument("--y", type=float, default=None)
    p.add_argument("--hold", type=float, default=1.2)
    p.add_argument("--speed", type=float, default=1.0)
    p.set_defaults(fn=cmd_drag)

    p = sub.add_parser("shot", help="截图存证")
    p.add_argument("--path", default=None)
    p.add_argument("--full", action="store_true")
    p.set_defaults(fn=cmd_shot)

    p = sub.add_parser("wait", help="等元素/文字/URL 出现；不再拿不到加载信号就报失败")
    p.add_argument("--selector", default=None)
    p.add_argument("--text", default=None)
    p.add_argument("--url", default=None)
    p.add_argument("--timeout-ms", type=int, default=10000)
    p.set_defaults(fn=cmd_wait)

    p = sub.add_parser("logs", help="页面 console/报错/失败请求/对话框记录")
    p.add_argument("--clear", action="store_true")
    p.add_argument("--collect-ms", type=int, default=0, help="一次性 attach 模式下收集多久新日志")
    p.set_defaults(fn=cmd_logs)

    p = sub.add_parser("dialog", help="alert/confirm/prompt 自动处理")
    p.add_argument("--action", default="accept", choices=["accept", "dismiss", "off"])
    p.set_defaults(fn=cmd_dialog)

    p = sub.add_parser("upload", help="协议级上传文件")
    p.add_argument("path", help="本地文件路径")
    p.add_argument("--selector", default=None)
    p.add_argument("--ref", default=None)
    p.add_argument("--trigger-selector", default=None)
    p.add_argument("--trigger-ref", default=None)
    p.set_defaults(fn=cmd_upload)

    p = sub.add_parser("download", help="协议级下载文件")
    p.add_argument("--path", default=None)
    p.add_argument("--url", default=None)
    p.add_argument("--selector", default=None)
    p.add_argument("--ref", default=None)
    p.add_argument("--timeout-ms", type=int, default=60000)
    p.set_defaults(fn=cmd_download)

    p = sub.add_parser("scroll", help="拟人滚动，或滚动到元素")
    p.add_argument("--selector", default=None)
    p.add_argument("--ref", default=None)
    p.add_argument("--delta", type=float, default=None)
    p.set_defaults(fn=cmd_scroll)

    p = sub.add_parser("launch", help="网关里启动自带 persistent context；下载/上传/弹窗开箱可用")
    p.add_argument("user_data_dir")
    p.add_argument("--headless", action="store_true")
    p.add_argument("--channel", default=None)
    p.set_defaults(fn=cmd_launch)

    p = sub.add_parser("sessions", help="列网关会话（多 Agent 隔离调试）")
    p.set_defaults(fn=cmd_sessions)

    p = sub.add_parser("close", help="关当前标签并清状态/会话（不关用户浏览器）")
    p.set_defaults(fn=cmd_close)

    p = sub.add_parser("doctor", help="自检：python/playwright/导入耗时/CDP/websockets/网关/会话隔离/selftest")
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("recipe", help="发布插件：按 recipe 可信填内容/上传/点击；默认 dry-run，不点最终发表")
    p.add_argument("recipe", help="recipe JSON 路径")
    p.add_argument("--execute", action="store_true", help="允许执行 recipe 里的最终发表；默认只 dry-run")
    p.add_argument("--yes-real-publish", action="store_true", help="确认真实发布，必须和 --execute 同时给")
    p.add_argument("--profile", default=None, help="launch_persistent_context 的用户数据目录")
    p.add_argument("--pack", default=None, help="审核包目录，用于替换 recipe 里的 {{title}}/{{desc}}/{{tags}}")
    p.add_argument("--screenshot", default=None, help="dry-run 截图输出路径")
    p.set_defaults(fn=cmd_recipe)

    p = sub.add_parser("serve", help="启动 WS 网关（v4 CLI 优先走它）")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--cdp", default="http://127.0.0.1:9222")
    p.add_argument("--pace", default="normal", choices=["cautious", "normal", "brisk"])
    p.add_argument("--idle-timeout", type=float, default=1800.0)
    p.set_defaults(fn=_old_serve)

    p = sub.add_parser("run", help="attach 拟人浏览一个 URL 并读正文（旧）")
    p.add_argument("url")
    p.add_argument("--cdp", default="http://127.0.0.1:9222")
    p.add_argument("--pace", default="normal", choices=["cautious", "normal", "brisk"])
    p.add_argument("--seed", type=int, default=None)
    p.set_defaults(fn=_old_run)

    p = sub.add_parser("queue", help="批量跑 URL 队列（旧）")
    p.add_argument("urls")
    p.add_argument("--cdp", default="http://127.0.0.1:9222")
    p.add_argument("--pace", default="normal", choices=["cautious", "normal", "brisk"])
    p.add_argument("--state", default="ghosthand_queue.jsonl")
    p.add_argument("--limit", type=int, default=None)
    p.set_defaults(fn=_old_queue)

    sub.add_parser("selftest", help="本地测试页验证（旧）").set_defaults(fn=_old_selftest)

    a = ap.parse_args()
    a.fn(a)