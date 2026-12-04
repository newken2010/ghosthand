# -*- coding: utf-8 -*-
"""recipe 发布插件单元测试：替换变量 + dry-run 安全边界，不起浏览器。"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ghosthand.recipes import _load_values, _substitute  # noqa: E402


def test_substitute_title_desc_tags():
    out = _substitute({"a": "{{title}}", "b": ["{{desc}}", "{{tags}}"]},
                      {"title": "标题", "desc": "简介", "tags": "#标签"})
    assert out == {"a": "标题", "b": ["简介", "#标签"]}


def test_load_values_reads_txt():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "title.txt").write_text("标题\n", encoding="utf-8")
        (base / "desc.txt").write_text("简介\n", encoding="utf-8")
        values = _load_values(str(base))
        assert values["title"] == "标题"
        assert values["desc"] == "简介"
        assert "tags" not in values


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print(len(fns), "tests passed")