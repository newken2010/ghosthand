# -*- coding: utf-8 -*-
"""GhostHand MCP server —— 把 GhostDriver 暴露成 MCP 工具给 Kimi 调用。

用法（Kimi 的 mcp.json）::

    "ghosthand": {
        "command": "P:\\Vol_Workbench\\venv\\Scripts\\python.exe",
        "args": ["Z:\\GhostHand\\ghosthand\\mcp_server.py"]
    }

设计要点
========
- 一个 MCP 进程 = 一个长-lived GhostDriver（会话内复用浏览器连接）。
- 默认 **attach**：连到已开浏览器的 CDP 调试端口（默认 9222，本地 Edge 工作流），
  直接复用你真实登录态。Edge 需以 --remote-debugging-port=9222 启动。
- **launch**：不满足 9222 时，可自带 persistent context 启动（需 user_data_dir 才能带登录态）。
- 截图写入临时文件并返回路径，方便调用方（Kimi）直接作为图片读取 + 量滑块缺口。
"""

from __future__ import annotations

import base64
import os
import tempfile
from pathlib import Path
from typing import Optional

# queue.py 与本脚本同目录，运行 __main__ 时该目录被前置进 sys.path[0]，
# 会把标准库 queue 遮蔽 → queue.py 里的相对导入（from .driver）崩溃。
# 把脚本目录移出 sys.path，让标准库 queue 生效；ghosthand 走可编辑安装，不受影响。
import sys as _sys

if __name__ == "__main__":
    _script_dir = os.path.dirname(os.path.abspath(__file__))
    _sys.path[:] = [p for p in _sys.path if os.path.abspath(p or ".") != _script_dir]

from fastmcp import FastMCP

# 绝对导入：MCP 以文件路径启动本脚本（__main__），相对导入会失败。
from ghosthand.driver import GhostDriver
from ghosthand.slider import SliderSolver

CDP_URL = os.environ.get("GHOSTHAND_CDP_URL", "http://127.0.0.1:9222")
STATE_DIR = Path(os.environ.get("GHOSTHAND_STATE_DIR", os.path.join(os.getcwd(), ".state")))
STATE_DIR.mkdir(parents=True, exist_ok=True)

mcp = FastMCP("ghosthand")

# 会话内持有单一驱动；首次 attach/launch 时创建。
_driver: Optional[GhostDriver] = None
_screenshot_n = 0


def _ensure_driver() -> GhostDriver:
    global _driver
    if _driver is None:
        raise RuntimeError("未初始化：先调用 attach() 或 launch()")
    return _driver


@mcp.tool()
def attach(cdp_url: str = CDP_URL, pace: str = "normal", url_match: Optional[str] = None) -> dict:
    """连到已开浏览器的调试端口（复用真实登录态）。Edge 需以 --remote-debugging-port=9222 启动。url_match 非空时接管含该子串的已开标签页，否则开新标签页。"""
    global _driver
    _driver = GhostDriver(cdp_url=cdp_url, pace=pace)
    if url_match:
        page = _driver.attach(url_match=url_match)
    else:
        page = _driver.attach(new_tab=True)
    return {"ok": True, "url": page.url, "cdp_url": cdp_url}


@mcp.tool()
def launch(user_data_dir: str, headless: bool = False, channel: Optional[str] = None) -> dict:
    """自带 persistent context 启动（登录态存于 user_data_dir）。未开 9222 时的回退方案。"""
    global _driver
    _driver = GhostDriver()
    page = _driver.launch(user_data_dir, headless=headless, channel=channel)
    return {"ok": True, "url": page.url, "user_data_dir": user_data_dir}


@mcp.tool()
def goto(url: str, wait_until: str = "domcontentloaded", timeout: int = 30000) -> dict:
    """导航到指定 URL。"""
    d = _ensure_driver()
    d.page.goto(url, wait_until=wait_until, timeout=timeout)
    return {"ok": True, "url": d.page.url}


@mcp.tool()
def read() -> dict:
    """返回当前页面的标题、URL 和正文（innerText，截断到 5 万字符）。抓取案卷正文用这个。"""
    d = _ensure_driver()
    text = d.page.evaluate("() => document.body ? document.body.innerText : ''")
    text = (text or "")[:50000]
    return {"ok": True, "title": d.page.title(), "url": d.page.url, "text": text}


@mcp.tool()
def screenshot(full_page: bool = False) -> dict:
    """当前页面截图，写入临时 PNG 并返回路径（可用图片读取）。full_page=True 截整页。"""
    global _screenshot_n
    d = _ensure_driver()
    _screenshot_n += 1
    path = STATE_DIR / f"screenshot_{_screenshot_n:04d}.png"
    d.page.screenshot(path=str(path), full_page=full_page)
    return {"ok": True, "path": str(path)}


@mcp.tool()
def click(x: float, y: float) -> dict:
    """拟人单击（贝塞尔轨迹 + 瞄准停顿）。"""
    d = _ensure_driver()
    d.human_click(x, y)
    return {"ok": True, "x": x, "y": y}


@mcp.tool()
def type(text: str, x: Optional[float] = None, y: Optional[float] = None, clear: bool = True) -> dict:
    """拟人打字（先点聚焦，可选 x/y）。React 受控输入优先用它而非 fill。"""
    d = _ensure_driver()
    d.human_type(text, x=x, y=y, clear=clear)
    return {"ok": True, "len": len(text)}


@mcp.tool()
def scroll(delta: float = 800) -> dict:
    """拟人滚动（分段 + 阅读停顿 + 偶发回滚）。delta 为滚动像素（负值向上）。"""
    d = _ensure_driver()
    d.human_scroll(delta)
    return {"ok": True, "delta": delta}


@mcp.tool()
def hold_drag(x0: float, y0: float, x1: float, y1: float, hold: float = 1.5) -> dict:
    """长按拖动（滑块验证码）：按住 hold 秒激活，再分段拖过去。坐标为视口坐标。"""
    d = _ensure_driver()
    d.hold_drag(x0, y0, x1, y1, hold_seconds=hold)
    return {"ok": True, "x0": x0, "y0": y0, "x1": x1, "y1": y1}


@mcp.tool()
def slider_solve(gap_x: Optional[float] = None, hold: float = 1.5, max_attempts: int = 4) -> dict:
    """解滑块验证码。先 find_handle 找柄，目标 x 默认自动检测，否则需传入 gap_x（看截图量出的缺口 x）。失败自动换轨迹重试。"""
    d = _ensure_driver()
    solver = SliderSolver(d)
    ok = solver.solve(gap_x=gap_x, hold_seconds=hold, max_attempts=max_attempts)
    return {"ok": True, "solved": ok}


@mcp.tool()
def slider_solve_ai(max_rounds: int = 3, gap_x: Optional[float] = None, hold: float = 1.6, drag_speed: float = 1.6) -> dict:
    """AI 解滑块：截图 → 本机 VLM(MiniCPM-V) 定位缺口 → 拟人拖动 → 失败检测重试。全程本地，不经过第三方。返回每轮明细和最后截图路径。"""
    d = _ensure_driver()
    solver = SliderSolver(d)
    return solver.solve_ai(screenshot_dir=str(STATE_DIR), max_rounds=max_rounds,
                           gap_x=gap_x, hold_seconds=hold, drag_speed=drag_speed)


@mcp.tool()
def ask_vision(question: str) -> dict:
    """看当前页面截图并回答（本机 MiniCPM-V）：页面报错了吗？验证码容器长什么样？输入框填对没有？"""
    global _screenshot_n
    d = _ensure_driver()
    from ghosthand import vision

    _screenshot_n += 1
    path = STATE_DIR / ("ask_%04d.png" % _screenshot_n)
    d.page.screenshot(path=str(path), full_page=False)
    try:
        answer = vision.vlm_ask(str(path), question)
    except vision.VisionError as e:
        return {"ok": False, "error": str(e), "screenshot": str(path)}
    return {"ok": True, "answer": answer, "screenshot": str(path)}


@mcp.tool()
def read_captcha_img(image_path: str) -> dict:
    """识别本地图片里的字符验证码（VLM）。image_path 为本机路径。"""
    from ghosthand import vision

    try:
        code = vision.read_captcha(image_path)
    except vision.VisionError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": code is not None, "code": code, "image": image_path}


@mcp.tool()
def download_wait(url_substr: str = "", timeout: int = 60000, download_dir: Optional[str] = None) -> dict:
    """等待并捕获一次浏览器下载（点完"下载"按钮后调用）。返回文件路径。"""
    import time as _time

    from pathlib import Path as _Path

    d = _ensure_driver()
    target_dir = _Path(download_dir) if download_dir else _Path.cwd() / "Downloads"
    target_dir.mkdir(parents=True, exist_ok=True)

    before = set(p.name for p in target_dir.iterdir())
    got = {}

    def on_download(dl):
        try:
            path = dl.path()
            url = (dl.url or "")
            if url_substr and url_substr not in url:
                return
            dest = target_dir / Path(dl.suggested_filename or "download.bin").name
            dl.save_as(str(dest))
            got["path"] = str(dest)
            got["url"] = url
            got["suggested"] = dl.suggested_filename
        except Exception as e:
            got.setdefault("error", str(e))

    d.page.on("download", on_download)
    t0 = _time.time()
    while _time.time() - t0 < timeout / 1000.0 and not got.get("path") and not got.get("error"):
        _time.sleep(0.4)
    d.page.remove_listener("download", on_download)
    if "path" in got:
        return {"ok": True, **got}
    return {"ok": False, "error": got.get("error", "timeout: 未捕获到下载事件"), "timeout_ms": timeout}


@mcp.tool()
def status() -> dict:
    """返回驱动状态与当前 URL（用于确认连接是否建立）。"""
    if _driver is None:
        return {"ok": True, "initialized": False, "cdp_url": CDP_URL}
    try:
        return {"ok": True, "initialized": True, "url": _driver.page.url, "cdp_url": _driver.cdp_url}
    except Exception as e:
        return {"ok": True, "initialized": True, "error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def queue_add(urls: list, action: str = "read", state_path: Optional[str] = None) -> dict:
    """批量入队页面（一次加多个）。"""
    d = _ensure_driver()
    from ghosthand.queue import TaskQueue

    q = d.queue if hasattr(d, "queue") else None
    if q is None:
        q = TaskQueue(d, state_path=state_path or str(STATE_DIR / "queue.jsonl"), pace="normal")
        d.queue = q  # type: ignore[attr-defined]
    q.add_many(urls, action)
    return {"ok": True, "pending": len(q.pending)}


@mcp.tool()
def queue_run(limit: int = 10, pace: str = "human") -> dict:
    """执行入队队列（限速 human 档）。返回每条结果摘要。"""
    d = _ensure_driver()
    q = d.queue  # type: ignore[attr-defined]
    return {"ok": True, "result": q.run(limit=limit, pace=pace)}


@mcp.tool()
def queue_status() -> dict:
    """查看队列状态。"""
    d = _ensure_driver()
    q = d.queue  # type: ignore[attr-defined]
    if q is None:
        return {"ok": True, "tasks": 0}
    return {
        "ok": True,
        "tasks": len(q.tasks),
        "pending": len(q.pending),
        "done": sum(1 for t in q.tasks if t.status == "done"),
        "failed": sum(1 for t in q.tasks if t.status == "failed"),
    }


@mcp.tool()
def close() -> dict:
    """关闭当前浏览器连接（会话结束/换源时调用）。"""
    global _driver
    if _driver is not None:
        _driver.close()
        _driver = None
    return {"ok": True, "closed": True}


def main() -> None:
    # stdio 传输，供 MCP 客户端（Kimi）调用。
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
