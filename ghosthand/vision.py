# -*- coding: utf-8 -*-
"""GhostHand 视觉层 —— 用本机 VLM（AMD 接口 MiniCPM-V）当眼睛。

设计原则
========
- **不依赖第三方打码平台**。endpoint / key / model 全部走环境变量可覆盖，
  默认值是本机 AMD 开发接口（自己的算力，不是别人的服务）。
- **只回传结构化结果**：坐标百分比 / 验证码字符串。决策（拖哪、试几次、
  失败怎么办）由调用方（driver / solver / Kimi）负责，视觉层不掺和。
- **诚实边界**：VLM 定位有 ±1~3% 误差，行为型滑块（轨迹打分）单靠它
  不保证通过；它负责"看准"，拟人层负责"像人"，两者叠加才是完整答案。

用法::

    from .vision import vlm_ask, locate_gap, read_captcha, VisionError

    answer = vlm_ask(png_path, "这张登录页上有什么报错？")
    pct    = locate_gap(png_path)     # 缺口中心 x 占背景图宽度百分比 (0-100)
    code   = read_captcha(png_path)   # 字符验证码（去空格/标点）
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.request
from typing import Optional, Tuple

BASE = os.environ.get(
    "GHOSTHAND_VLM_BASE", "https://developer.amd.com.cn/radeon/api/v1/chat/completions"
)
KEY = os.environ.get("GHOSTHAND_VLM_KEY", "rc-228473f515674c80446a2dd45c4cb50bd5d50dce53153cbd")
# 模型优先级：Qwen3.8-27B（原生多模态，更强）→ MiniCPM-V（快 30 倍，兜底）。
# 设 GHOSTHAND_VLM_MODEL 为单个模型名则只用它。
_DEFAULT_MODELS = ["Qwen3.8-27B", "MiniCPM-V-4.7-35B-A3B"]
_model_env = os.environ.get("GHOSTHAND_VLM_MODEL", "")
MODELS = [_model_env] if _model_env else _DEFAULT_MODELS
MODEL = MODELS[0]  # 兼容旧引用
TIMEOUT = int(os.environ.get("GHOSTHAND_VLM_TIMEOUT", "180"))

_NUM_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)")


class VisionError(RuntimeError):
    """VLM 请求失败或返回无法解析。"""


def _post_once(body: dict) -> str:
    req = urllib.request.Request(
        BASE,
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = json.loads(r.read())
    except Exception as e:
        raise VisionError("VLM 请求失败: %s" % e)
    try:
        content = data["choices"][0]["message"]["content"]
    except Exception:
        raise VisionError("VLM 返回结构异常: %s" % str(data)[:200])
    if isinstance(content, list):
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
    return (content or "").strip()


def _post(body_template: dict) -> str:
    """按 MODELS 顺序逐个尝试，第一个成功（非空）的模型胜出。"""
    errs = []
    for m in MODELS:
        try:
            out = _post_once(dict(body_template, model=m))
            if out:
                return out
            errs.append("%s: empty" % m)
        except VisionError as e:
            errs.append("%s: %s" % (m, e))
    raise VisionError("所有 VLM 模型失败: " + " | ".join(errs))


def vlm_ask(image_path: str, prompt: str) -> str:
    """通用看图问答：图 + 提示 → 文本答案。"""
    with open(image_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    return _post({
        "model": MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
        ]}],
    })


def _to_number(text: str, lo: float = 0.0, hi: float = 100.0) -> Optional[float]:
    nums = [float(x) for x in _NUM_RE.findall(text or "")]
    nums = [n for n in nums if lo <= n <= hi]
    return nums[-1] if nums else None


def locate_gap(image_path: str) -> Optional[float]:
    """滑块缺口定位：返回缺口水平中心占背景图宽度的百分比 (0-100)，识别不出返回 None。"""
    prompt = (
        "这是一张滑块验证码的背景图，图中有一个缺口（颜色/纹理不同的一块）。"
        "请估计缺口水平中心位于图片宽度从左到右的百分之多少（0=最左边缘，100=最右边缘）。"
        "只输出一个数字，不要其他内容。"
    )
    return _to_number(vlm_ask(image_path, prompt))


def locate_target_xy(image_path: str) -> Optional[Tuple[float, float]]:
    """通用目标定位：返回 (x%, y%)。用于点选类/图形类验证码。"""
    prompt = (
        "这张图片中需要点击的目标位置，请输出其水平中心占图片宽度的百分比和垂直中心占图片高度的百分比，"
        "严格用格式 x=数字,y=数字 回答，只输出这一行。"
    )
    out = vlm_ask(image_path, prompt)
    m = re.search(r"x\s*=\s*(\d{1,3}(?:\.\d+)?)\s*,\s*y\s*=\s*(\d{1,3}(?:\.\d+)?)", out)
    if not m:
        return None
    return float(m.group(1)), float(m.group(2))


def read_captcha(image_path: str) -> Optional[str]:
    """字符验证码识别：返回纯内容（去空格/引号），无数字/字母则 None。"""
    prompt = "请识别图中的验证码文字或数字。只输出验证码内容本身，不要标点、空格、引号或其他说明。"
    out = vlm_ask(image_path, prompt)
    out = re.sub(r"[\s`\"'\u3000]", "", out)
    if not out or not re.search(r"[0-9A-Za-z]", out):
        return None
    return out
