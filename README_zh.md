# GhostHand —— 拟人浏览器自动化

**让 AI 操作浏览器时像人：不规则节奏、长按拖动、反检测、批量但限速。**

针对三个核心痛点设计：

| 痛点 | GhostHand 的做法 | 在哪 |
|---|---|---|
| 操作间隔太规律（统一 3 秒一眼假） | 1s/2s/3s/5s 模式循环 + 幅度抖动 + 偶发分心长停 | `ghosthand/human.py` `HumanRhythm` |
| 长按拖动过不去（点一下很快不行） | 按住 1~2s（微动保活）→ 分段变速拖动 → 微调松手 | `plan_hold_drag` + `SliderSolver` |
| AI 批量浏览太快/太像机器 | 批量队列 + human 档限速（2~3 页/分钟）+ 断点续传 | `ghosthand/queue.py` |

## 快速开始

```bash
# 1. Edge/Chrome 以调试端口启动（复用真实登录态）
msedge --remote-debugging-port=9222

# 2. 自检（本地测试页，真实验证长按/trusted/不规则/中文输入，11 项检查）
python -m ghosthand selftest

# 3. Agent 命令面（v5，2026-12-01）：一条命令一件事，JSON 进 JSON 出
```bash
ghosthand open https://example.com      # 建会话（或复用当前会话）+ 导航 + @eN 快照
ghosthand snapshot                      # 重新出 @eN 快照（主文档 + iframe 元素，带引用）
ghosthand click '@e3'                  # 拟人点击（引用→元素中心；PowerShell 里 @eN 要加引号）
ghosthand fill '@e1' --value "你好"     # 聚焦+拟人打字；中文走 insertText，不报 Unknown key
ghosthand drag '@e2' --dx 134          # 长按 1.2s 拟人分段拖（滑块；--to @e5 也行）
ghosthand eval "window.x()"             # 跑页面 JS 读状态（判定反馈闭环）
ghosthand shot --path s.png             # 截图存证
ghosthand wait --text "结果出现"         # 等元素/文字/URL，不再拿不到加载信号就报失败
ghosthand logs --clear                  # console/页面报错/失败请求/对话框记录
ghosthand upload file.png --selector "input[type=file]"   # 协议级上传
ghosthand download --url https://... --path out.bin       # 协议级下载
ghosthand dialog --action accept                          # alert/confirm/prompt 自动处理
ghosthand scroll --delta 600                              # 拟人滚动，或滚动到元素
ghosthand launch <user-data-dir>                          # 网关里起独立浏览器实例
ghosthand read / sessions / close / doctor
```
- `read`：正文；`sessions`：看网关里的会话；`close`：关当前标签并清理会话；
  `doctor`：自检（含网关在线与会话隔离）。
- 网关模式（推荐）：`ghosthand serve` 常驻后，引用带选择器和 `frame_path`，**执行前重新定位坐标**；
  副作用命令结果未知时不会自动回放。网关不在时自动回落一次性 attach。
- 导航默认 `commit`：页面 JS 很重时不再干等“加载完成”，要等内容用 `wait`。
- 多 Agent 同目录隔离：`GH_SESSION_ID=a` 各自用 `.gh_current-a.json` / `.gh_refs-a.json`。

# 3.5 发布插件（微信/小红书/掘金）
公众号封面框、发表按钮这类常检查 `isTrusted`。页面里 JS 的合成点击过不了。
GhostHand 走 Playwright/CDP Input 域，浏览器协议级事件，微信认。

```bash
ghosthand recipe recipes/weixin-mp-article.json --profile "C:\path\to\msedge-profile" --screenshot weixin.png
```

- 默认 dry-run：会真实填内容、上传文件、截图，但**不点最终发表**。
- recipe 里 `{{title}}`/`{{desc}}`/`{{tags}}` 可自动读审核包 `title.txt/desc.txt/tags.txt`。
- 真发布必须同时给 `--execute --yes-real-publish`；缺一个不执行。
- 选择器集中在 recipe JSON 的 `fields/clicks/file_uploads`，页面改版只改这几处。

# 4. 无人值守安装（另一台机器上）
```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
# 本地复制（NAS 导入实测 60s→本地 <1s）+ venv + playwright/websockets + .local\bin 垫片 + doctor
```
# 5. 演示
python examples/01_slider_hold_drag.py     # 长按拖滑块
python examples/02_irregular_rhythm.py     # 不规则间隔序列 + --live 实测
python examples/03_batch_browse.py --n 6 --pace human   # 批量浏览限速
python examples/04_ai_dispatch.py          # AI 派单 WS 全链路
python examples/05_browser_use_agent.py    # browser-use 拟人中间件
```

## 架构

```
┌─────────────────────────────────────────────┐
│ AI（本地 Agent / LLM / 你）                  │
│   ├─ WS 网关协议（server.py, :8765；多会话） │
│   └─ browser-use 中间件（agent.py, 可选）     │
├─────────────────────────────────────────────┤
│ 拟人引擎 human.py（框架无关，只产"计划"）      │
│   不规则节奏 / 贝塞尔轨迹 / 长按 / 打字 / 滚动 │
├─────────────────────────────────────────────┤
│ 驱动器 driver.py                             │
│   attach 模式：CDP 连已开浏览器(9222)         │
│   launch 模式：自带 persistent context       │
│   执行 = CDP Input 域 = trusted 事件          │
├─────────────────────────────────────────────┤
│ 反检测 stealth.py + 浏览器扩展 extension/     │
│   webdriver 抹除 / 指纹一致 / 插件 stealth 注入│
└─────────────────────────────────────────────┘
```

### 为什么必须走 CDP Input 域

现代前端（React 受控输入、滑块验证码）只认真实输入事件：页面内 JS
`dispatchEvent` 是 untrusted，React 的 onChange 经常不响应（本地踩坑：
Fiverr 站 JS 点击"候选消失了但状态没进"）。Playwright 的 `mouse/keyboard`
底层就是 CDP `Input.dispatchMouseEvent`——trusted，且轨迹/节奏完全可控。

### 浏览器扩展（`extension/`）

MV3 插件，两种模式二选一：

1. **AI 网关模式**：本地 `python -m ghosthand serve`，扩展作 WS 客户端透传指令；
2. **纯插件模式**：popup 点"附加当前标签"，扩展用 `chrome.debugger` 自己发
   trusted 输入（内置同款贝塞尔轨迹/长按 JS 实现），没有 Python 也能跑。

安装：Edge/Chrome → `edge://extensions` → 开开发者模式 → 加载已解压的扩展 →
选 `ghosthand/extension`。

## 拟人细节

- **轨迹**：三次贝塞尔 + 控制点垂直随机偏移 + ease-in-out 变速（慢-快-慢）
  + 平滑手抖噪声 + 22% 概率过冲回拉
- **长按**：mousedown 后每 80~150ms 微动 ±1px（保活 + 生理抖动），
  拖动分 3~6 段、段间停顿，速度"启动摩擦→中段快→接近减速"
- **打字**：每键 35~150ms 三角分布、词间稍慢、4% 概率长停顿（想一下）、
  6% 概率打错邻键→停顿→Backspace 改正（真人从不出错反而可疑）
- **滚动**：分段滚 + 阅读停顿 + 18% 概率回滚（刚才没看清）
- **节奏**：`(1,2,3,5)` 循环 × `0.55~1.5` 抖动 + 15% 概率分心长停 2~8s，
  档位倍率 cautious 1.6 / normal 1.0 / brisk 0.55

## 反爬边界（诚实声明）

**做**：抹除自动化自报家门特征（webdriver、空 plugins、缺 chrome 对象）、
指纹一致化（UA/语言/时区，不再伪造 WebGL 显卡串）、行为拟人（轨迹/节奏/滚动/
打字）、批量限速与断点续传。

**不做**：
- 不破解验证码**识别**（打码平台/ML 模型的事，与"像人"是两条线；
  GhostHand 只负责"像人地把滑块拖过去"，拖多远由 AI 看图量出）；
- 不对抗设备级风控（账号风控、硬件指纹绑定、IP 信誉）；
- 不承诺 100% 绕过任何站点——拟人化是**降低触发概率**，不是免疫。

## 已验证（本机 Edge 158 + CDP 9222）

`python -m ghosthand selftest` 11/11 通过：

- trusted 事件 `isTrusted=true`
- 长按 2877ms（目标 ≥1200ms）
- 拖动终点误差 1px
- 82 个 move 采样点，轨迹长 342px > 直线 303px（非瞬移）
- 中文打字入框（`"中文 test"`，走 insertText）
- ASCII 拟人打字入框、击键间隔 26 个不同值
- `navigator.webdriver` 已抹除
- 真实点击 8 次总间隔 `[1.21, 7.88, 8.13, 3.28, 5.5, 6.36, 3.8]s`（7 个间隔 5 个不同值）
- AI 派单 WS 全链路（attach→goto→screenshot→hold_drag→read）通过

v0.4.0 追加（本机实测）：中文 `fill` 得到 `"中文 test"`、本地滑块页 `passed=true`、
两个 `GH_SESSION_ID` 同时 open/read 互不干扰、`close` 后网关会话清零。

## 已知限制与自适应

**CDP 实时性依赖机器负载**。实测本机：空闲时单次 `Input.dispatchMouseEvent`
约 5ms；CPU 满载时劣化到 100~264ms（ Edge CDP 通道被拖慢，非本项目代码问题）。
不自适应时，"按住 1.5s"的计划会录成 9s+，拟人节奏全部失真。

驱动器的对策（`driver._event_cost` / `_auto_points`）：每次会话启动时实测
单事件成本，按"目标人类时长"反推轨迹点数与按住步长——
- 快机器：60+ 采样点，轨迹丝滑；
- 慢机器（264ms/事件）：8 个拖动点、150ms 按住步长，实测按住录得 2.60s，
  仍落在"按住一两秒"的人类范围，终点精度不变（误差 1px）。

**窗口必须可见**：Edge 最小化/后台时 CDP 输入被浏览器节流。驱动器已自动
还原最小化窗口 + `Emulation.setFocusEmulationEnabled`，但请勿手动最小化
正在跑自动化的 Edge 窗口。

**CDP 实例可能卡死**：Edge 跑太久或被别的调试客户端占住时，
`connect_over_cdp` 会停在 "ws connected" 不返回。这是浏览器侧状态问题，
重启那个带 `--remote-debugging-port=9222` 的 Edge 实例即可，不用改代码。

## 与现有工具的关系

- **browser-use**（已装 0.12.6）：中间件 monkey patch 其 `Mouse.click/move`、
  `Keyboard.type`，Agent 决策不改，"手"变人手（`ghosthand/agent.py`）
- **Playwright**：本项目的驱动层（`connect_over_cdp` 复用本地 Edge 工作流）
- **BrowserSkill / Kimi 扩展**：可继续用；GhostHand 补它们缺的"拟人"层

## 目录

```
ghosthand/          # Python 包
  human.py          # 拟人引擎（计划生成，框架无关）
  driver.py         # CDP 驱动器（trusted 输入）
  stealth.py        # 反检测补丁
  slider.py         # 滑块专项
  queue.py          # 批量队列（限速+断点续传）
  server.py         # WS 网关
  agent.py          # browser-use 中间件
  cli.py            # 命令行
  selftest.py       # 本地自检
extension/          # MV3 浏览器插件
examples/           # 5 个演示
tests/              # 单元测试（14 项：拟人引擎 11 + 网关隔离/引用/中文通道 3）
```