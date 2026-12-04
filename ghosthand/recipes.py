# -*- coding: utf-8 -*-
"""GhostHand 发布插件（recipe 执行器）。

为什么有这一层
==============
小红书/公众号/掘金这些页面，"发表"按钮、封面框常常只信真实点击。
页面里 JS dispatchEvent 是 untrusted，isTrusted=false，过不了。
GhostHand 走 Playwright/CDP 的 Input 域，事件是 trusted，微信这类页面认。

本模块只提供"按配置驱动浏览器协议级输入"的能力：
- fill：真实键入，不用页面 JS 造假；中文走 Input.insertText。
- upload：set_input_files / expect_file_chooser，协议级选文件。
- click：先滚动到元素，再拟人点击，isTrusted=true。
- dry-run：填好内容、截图、检查页面状态，但**不点最终发表**。
- 真发布必须显式 `--execute --yes-real-publish` 两个参数同时给，缺一个不做。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .driver import GhostDriver


class RecipeError(RuntimeError):
    pass


def _load_recipe(path: str) -> Dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise RecipeError(f"recipe 不存在: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    for key in ("platform", "url"):
        if not str(data.get(key, "")).strip():
            raise RecipeError(f"recipe 缺字段: {key}")
    return data


def _first_locator(page, selectors: List[str]):
    """按顺序找第一个可见/存在的元素；找不到返回 None。"""
    for sel in selectors or []:
        try:
            loc = page.locator(sel)
            if loc.count():
                return loc.first
        except Exception:
            continue
    return None


def _require_locator(page, selectors: List[str], what: str):
    loc = _first_locator(page, selectors)
    if loc is None:
        raise RecipeError(f"找不到 {what}；选择器可能需要按当前页面校准: {selectors}")
    return loc


def _center(locator) -> Optional[Dict[str, float]]:
    try:
        locator.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass
    box = locator.bounding_box()
    if not box:
        return None
    return {"x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2}


def _trusted_click(driver: GhostDriver, locator) -> Dict[str, float]:
    center = _center(locator)
    if not center:
        raise RecipeError("目标元素拿不到可视位置（被挡住？尺寸为 0？）")
    driver.human_click(center["x"], center["y"])
    return center


def _clear_active(page) -> None:
    # 选中后删除：输入框和 contenteditable 通用
    page.keyboard.press("Control+a")
    time.sleep(0.05)
    page.keyboard.press("Backspace")
    time.sleep(0.05)


def _fill_field(driver: GhostDriver, step: Dict[str, Any]) -> Dict[str, Any]:
    page = driver.page
    locator = _require_locator(page, step.get("selectors") or [], step.get("name", "输入项"))
    center = _trusted_click(driver, locator)
    _clear_active(page)
    value = str(step.get("value", ""))
    if step.get("instant"):
        # 长文本可整段插入，仍是浏览器协议级 trusted 输入，不走页面 JS。
        page.keyboard.insert_text(value)
    else:
        driver.human_type(value)
    return {"name": step.get("name"), "chars": len(value), "at": [round(center["x"]), round(center["y"])],
            "mode": "insert" if step.get("instant") else "typed"}


def _upload_file(driver: GhostDriver, step: Dict[str, Any]) -> Dict[str, Any]:
    page = driver.page
    path = str(step.get("path", "")).strip()
    if not path or not os.path.isfile(path):
        raise RecipeError(f"上传文件不存在: {path}")

    input_selectors = step.get("input_selectors") or []
    locator = _first_locator(page, input_selectors) if input_selectors else None
    if locator is not None:
        locator.set_input_files(path)
        return {"name": step.get("name"), "path": path, "mode": "set_input_files", "bytes": os.path.getsize(path)}

    trigger = _first_locator(page, step.get("trigger_selectors") or [])
    if trigger is None:
        raise RecipeError(f"{step.get('name', '上传')} 既找不到 input 也找不到触发按钮")

    with page.expect_file_chooser() as chooser:
        _trusted_click(driver, trigger)
    chooser.value.set_files(path)
    return {"name": step.get("name"), "path": path, "mode": "file_chooser", "bytes": os.path.getsize(path)}


def _run_step(driver: GhostDriver, kind: str, step: Dict[str, Any]) -> Dict[str, Any]:
    if kind == "fill":
        return _fill_field(driver, step)
    if kind == "upload":
        return _upload_file(driver, step)
    if kind == "click":
        page = driver.page
        locator = _require_locator(page, step.get("selectors") or [], step.get("name", "点击"))
        center = _trusted_click(driver, locator)
        wait_ms = step.get("wait_ms", 0)
        if wait_ms:
            page.wait_for_timeout(int(wait_ms))
        return {"name": step.get("name"), "at": [round(center["x"]), round(center["y"])], "wait_ms": wait_ms}
    raise RecipeError(f"未知步骤类型: {kind}")


def _load_values(pack_dir: Optional[str]) -> Dict[str, str]:
    if not pack_dir:
        return {}
    base = Path(pack_dir)
    values: Dict[str, str] = {}
    for key, name in (("title", "title.txt"), ("desc", "desc.txt"), ("tags", "tags.txt")):
        f = base / name
        if f.exists():
            values[key] = f.read_text(encoding="utf-8").strip()
    return values


def _substitute(obj: Any, values: Dict[str, str]) -> Any:
    """把 recipe 里的 {{title}}/{{desc}}/{{tags}} 换成审核包文本。"""
    if isinstance(obj, str):
        out = obj
        for k, v in values.items():
            out = out.replace("{{" + k + "}}", v)
        return out
    if isinstance(obj, list):
        return [_substitute(x, values) for x in obj]
    if isinstance(obj, dict):
        return {k: _substitute(v, values) for k, v in obj.items()}
    return obj


def run_recipe(recipe: Dict[str, Any], args=None) -> Dict[str, Any]:
    """执行一条 recipe；默认 dry-run，最终发表不点。"""
    platform = recipe["platform"]
    dry_run = not (args and getattr(args, "execute", False))
    headless = bool(recipe.get("headless", True))
    profile = recipe.get("profile_dir") or (getattr(args, "profile", None) if args else None)
    pack_dir = recipe.get("pack_dir") or (getattr(args, "pack", None) if args else None)
    recipe = _substitute(recipe, _load_values(pack_dir))

    result: Dict[str, Any] = {
        "ok": False,
        "platform": platform,
        "url": recipe["url"],
        "dry_run": dry_run,
        "steps": [],
        "skipped_final": [],
        "errors": [],
    }

    driver = GhostDriver(cdp_url=recipe.get("cdp_url", "http://127.0.0.1:9222"),
                         pace=recipe.get("pace", "normal"))
    try:
        if profile:
            driver.launch(
                profile,
                headless=headless,
                channel=recipe.get("browser_channel"),
            )
        else:
            driver.attach(new_tab=True)

        page = driver.page
        page.goto(recipe["url"], wait_until=recipe.get("wait_until", "domcontentloaded"),
                 timeout=int(recipe.get("timeout_ms", 90000)))
        page.wait_for_timeout(int(recipe.get("settle_ms", 1500)))

        marker = recipe.get("logged_in_marker")
        if marker:
            loc = _first_locator(page, marker if isinstance(marker, list) else [marker])
            result["logged_in"] = loc is not None
            if loc is None:
                raise RecipeError("登录态标记没出现；请先在浏览器登录平台")

        kind_map = {"file_uploads": "upload", "fields": "fill", "clicks": "click"}
        for kind in ("file_uploads", "fields", "clicks"):
            steps = recipe.get(kind) or []
            for step in steps:
                try:
                    if dry_run and step.get("publish"):
                        result["skipped_final"].append(step.get("name") or kind)
                        continue
                    result["steps"].append(_run_step(driver, kind_map[kind], step))
                except Exception as e:
                    err = {"step": step.get("name"), "kind": kind, "error": f"{type(e).__name__}: {e}"}
                    result["errors"].append(err)
                    if not step.get("continue_on_error"):
                        raise

        checks = recipe.get("checks") or []
        result["checks"] = []
        for chk in checks:
            try:
                value = page.evaluate(chk["expression"])
            except Exception as e:
                value = f"error: {type(e).__name__}: {e}"
            result["checks"].append({"name": chk.get("name"), "value": value})

        shot = recipe.get("screenshot") or (getattr(args, "screenshot", None) if args else None)
        if shot:
            shot_path = Path(shot)
            shot_path.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shot_path), full_page=False)
            result["screenshot"] = str(shot_path.resolve())

        result["ok"] = not result["errors"]
        return result
    finally:
        try:
            driver.close_page()
            driver.detach()
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser(prog="ghosthand-recipe",
                                 description="按 recipe 执行可信输入；默认 dry-run，不点最终发表")
    ap.add_argument("recipe")
    ap.add_argument("--execute", action="store_true", help="允许执行最终发表；默认只 dry-run")
    ap.add_argument("--yes-real-publish", action="store_true", help="确认真实发布，必须和 --execute 同时给")
    ap.add_argument("--profile", default=None, help="launch_persistent_context 的用户数据目录")
    ap.add_argument("--pack", default=None, help="审核包目录，替换 recipe 里的 {{title}}/{{desc}}/{{tags}}")
    ap.add_argument("--screenshot", default=None)
    a = ap.parse_args()

    if (a.execute and not a.yes_real_publish) or (a.yes_real_publish and not a.execute):
        print(json.dumps({"ok": False, "error": "真实发布必须同时给 --execute --yes-real-publish"},
                         ensure_ascii=False))
        return 2

    try:
        recipe = _load_recipe(a.recipe)
        result = run_recipe(recipe, a)
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        return 1

    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())