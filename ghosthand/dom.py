# -*- coding: utf-8 -*-
"""DOM 快照与路径工具：主文档 + iframe 一视同仁。"""

# 取交互元素 + 稳定 CSS 路径；x/y 用元素中心
SNAP_JS = r"""
() => {
  const out = [];
  const els = document.querySelectorAll(
    'a[href], button, input, select, textarea, [role=button], [role=link], [role=textbox],' +
    ' [onclick], [role=slider], [role=checkbox], [role=tab], [role=menuitem], [draggable=true],' +
    " [class*=slide i], [class*=slider i], [class*=handle i], [class*=drag i], [class*=btn i]," +
    " [id*=handle i], [id*=slider i], [id*=btn i]");
  els.forEach((el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return;
    function cssPath(n) {
      if (n.id) return '#' + CSS.escape(n.id);
      const parts = [];
      let cur = n;
      for (let up = 0; cur && cur !== document.body && up < 8; up++) {
        const tag = cur.tagName.toLowerCase();
        const parent = cur.parentElement;
        if (!parent) break;
        const same = [...parent.children].filter(c => c.tagName === cur.tagName);
        parts.unshift(same.length > 1 ? tag + ':nth-of-type(' + (same.indexOf(cur) + 1) + ')' : tag);
        cur = parent;
      }
      return parts.join(' > ');
    }
    const label = (el.getAttribute('aria-label') || el.innerText || el.getAttribute('placeholder') || el.getAttribute('name') || '').trim().slice(0, 60);
    out.push({selector: cssPath(el), tag: el.tagName.toLowerCase(), label: label,
              x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)});
  });
  return {url: location.href, title: document.title, items: out};
}
"""

# 给元素本身算 CSS 路径（给 iframe 定位用，深度放到 12 级）
CSS_PATH_JS = r"""
(n) => {
  if (!n) return '';
  if (n.id) return '#' + CSS.escape(n.id);
  const parts = [];
  let cur = n;
  for (let up = 0; cur && cur !== document.body && up < 12; up++) {
    const tag = cur.tagName.toLowerCase();
    const parent = cur.parentElement;
    if (!parent) break;
    const same = [...parent.children].filter(c => c.tagName === cur.tagName);
    parts.unshift(same.length > 1 ? tag + ':nth-of-type(' + (same.indexOf(cur) + 1) + ')' : tag);
    cur = parent;
  }
  return parts.join(' > ');
}
"""