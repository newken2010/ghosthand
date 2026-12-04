# GhostHand — Human-Like Browser Automation

**Make AI operate a browser like a human: irregular rhythm, long-press dragging, anti-detection, batch crawling with rate limits.**

Built for three core pain points:

| Pain point | What GhostHand does | Where |
|---|---|---|
| Fixed intervals (uniform 3s is a dead giveaway) | `(1,2,3,5)` cycling pattern + amplitude jitter + occasional distracted long pauses | `ghosthand/human.py` `HumanRhythm` |
| Long-press drag fails (a quick tap is not enough) | Hold 1–2s (micro-movements keep it alive) → segmented variable-speed drag → fine-tune release | `plan_hold_drag` + `SliderSolver` |
| AI browses too fast / too machine-like | Batch queue + human pace limiting (2–3 pages/min) + resumable | `ghosthand/queue.py` |

## Quick start

```bash
# 1. Start Edge/Chrome with a debug port (reuses your real logged-in profile)
msedge --remote-debugging-port=9222

# 2. Self-test (local test page; verifies long-press / trusted / irregularity / Unicode typing, 11 checks)
python -m ghosthand selftest

# 3. Agent command line (v5, 2026-12-01): one command = one thing, JSON in/out
ghosthand open https://example.com      # create/reuse a session + navigate + @eN snapshot
ghosthand snapshot                      # fresh @eN snapshot (main doc + iframe) with selectors
ghosthand click '@e3'                   # human click (PowerShell: quote @eN)
ghosthand fill '@e1' --value "你好"      # focus + human typing; Chinese goes through insertText
ghosthand drag '@e2' --dx 134          # long-press segmented drag (sliders; --to @e5 works too)
ghosthand eval "window.x()"             # run page JS to read state (feedback loop)
ghosthand shot --path s.png             # screenshot evidence
ghosthand wait --text "result ready"    # wait for element/text/url; no more blind load wait
ghosthand logs --clear                  # console/pageerror/requestfailed/dialog records
ghosthand upload file.png --selector "input[type=file]"  # protocol-level upload
ghosthand download --url https://... --path out.bin      # protocol-level download
ghosthand dialog --action accept                          # auto-handle alert/confirm/prompt
ghosthand scroll --delta 600                              # human scroll, or scroll to element
ghosthand launch <user-data-dir>                          # start a standalone browser in gateway
ghosthand read / sessions / close / doctor
```
Notes:
- Gateway mode (recommended): run `ghosthand serve` once; refs carry selectors and `frame_path`, and are
  re-resolved before execution. Side-effect commands are never replayed when the result
  is unknown. If the gateway is down, the CLI falls back to one-shot attach.
- Navigation defaults to `commit`: heavy JS pages no longer wait for `load`; use `wait` for content.
- Multi-agent isolation in the same directory: use a different `GH_SESSION_ID` so each
  gets its own state/ref files.

# 3.5 Publish plugin (WeChat / Xiaohongshu / Juejin)
Some platforms (e.g. WeChat) require real trusted clicks on cover/publish buttons.
In-page JS `dispatchEvent` has `isTrusted=false` and fails. GhostHand drives the CDP
Input domain, which is browser-protocol trusted input.

```bash
ghosthand recipe recipes/weixin-mp-article.json --profile "C:\path\to\msedge-profile" --screenshot weixin.png
```

- Dry-run by default: fills fields/upload files/takes screenshots, but does **not** click final publish.
- `{{title}}`/`{{desc}}`/`{{tags}}` can be filled from a review pack (`title.txt`, `desc.txt`, `tags.txt`).
- Real publishing requires both `--execute --yes-real-publish`.
- Platform selectors are centralized in the recipe JSON (`fields`/`clicks`/`file_uploads`).

# 4. Demos
python examples/01_slider_hold_drag.py     # long-press drag a slider
python examples/02_irregular_rhythm.py     # irregular interval sequence + --live
python examples/03_batch_browse.py --n 6 --pace human   # rate-limited batch browsing
python examples/04_ai_dispatch.py          # AI dispatch over WS, full chain
python examples/05_browser_use_agent.py    # browser-use humanization middleware

Install: `pip install -e .` (Python 3.10+, playwright). See [INSTALL.md](INSTALL.md) for the per-machine checklist (Python package + MV3 extension).

## Architecture

```
┌─────────────────────────────────────────────┐
│ AI (local agent / LLM / you)                │
│   ├─ WS gateway protocol (server.py, :8765) │
│   └─ browser-use middleware (agent.py, opt.)│
├─────────────────────────────────────────────┤
│ Humanization engine human.py (framework-    │
│   agnostic; produces "plans" only)          │
│   irregular rhythm / bezier paths / hold /  │
│   typing / scrolling                        │
├─────────────────────────────────────────────┤
│ Driver driver.py                            │
│   attach mode: CDP to a running browser(9222│
│   launch mode: own persistent context       │
│   execution = CDP Input domain = trusted    │
├─────────────────────────────────────────────┤
│ Anti-detection stealth.py + extension/      │
│   webdriver wipe / fingerprint consistency /│
│   extension-side stealth injection          │
└─────────────────────────────────────────────┘
```

### Why the CDP Input domain is mandatory

Modern frontends (React controlled inputs, slider captchas) only accept real
input events: in-page JS `dispatchEvent` is untrusted and React's onChange
often ignores it (a local pitfall: on Fiverr, a JS click left the UI updated
but the state unchanged). Playwright's `mouse/keyboard` are CDP
`Input.dispatchMouseEvent` under the hood — trusted, with fully controllable
trajectory and rhythm.

### Browser extension (`extension/`)

MV3 extension, two modes (pick one):

1. **AI gateway mode**: run `python -m ghosthand serve` locally; the extension
   acts as a WS client relaying commands.
2. **Pure extension mode**: popup "attach current tab"; the extension uses
   `chrome.debugger` to send trusted inputs itself (same bezier/long-press JS
   built in), works without Python.

Install: Edge/Chrome → `edge://extensions` → enable Developer mode → Load
unpacked → select `ghosthand/extension`.

## Humanization details

- **Trajectory**: cubic bezier + random perpendicular control-point offset +
  ease-in-out speed (slow-fast-slow) + smooth hand-tremor noise + 22% chance
  of overshoot-and-correct
- **Long-press**: after mousedown, micro-movements of ±1px every 80–150ms
  (keep-alive + physiological tremor); drag in 3–6 segments with pauses
  between; speed profile "startup friction → fast middle → deceleration"
- **Typing**: 35–150ms per key (triangular), slightly slower between words,
  4% chance of a long pause (thinking), 6% chance of hitting a wrong
  neighbor key → pause → Backspace to fix it (a human who never typos is
  suspicious)
- **Scrolling**: segmented scroll + reading pauses + 18% chance of scrolling
  back (didn't catch that)
- **Rhythm**: `(1,2,3,5)` cycle × `0.55–1.5` jitter + 15% chance of a
  distracted 2–8s pause; pace multipliers cautious 1.6 / normal 1.0 /
  brisk 0.55

## Anti-bot boundaries (honest statement)

**What it does**: wipes automation self-reporting signals (webdriver, empty
plugins, missing chrome object), aligns fingerprints (UA/language/timezone — it
no longer spoofs the WebGL GPU string), humanizes behavior
(trajectory/rhythm/scrolling/typing), rate-limits batches and supports resumption.

**What it does NOT do**:
- Does not crack captcha *recognition* (that's for captcha-solving services /
  ML models — a separate line from "acting human"; GhostHand only drags the
  slider like a human would; how far to drag is measured by the AI from the
  image)
- Does not fight device-level risk control (account risk, hardware fingerprint
  binding, IP reputation)
- Does not promise 100% bypass of any site — humanization **lowers the
  trigger probability**, it is not immunity

## Verified (local Edge 157 + CDP 9222)

`python -m ghosthand selftest` 11/11 passed:

- trusted events with `isTrusted=true`
- long-press recorded 2877ms (target ≥1200ms)
- drag endpoint error 1px
- 82 move samples, path length 342px > straight-line 303px (no teleport)
- Chinese typing into fields (`"中文 test"`, through insertText)
- human-like ASCII typing into fields, 26 distinct inter-key intervals
- `navigator.webdriver` wiped
- 8 real clicks with total intervals `[1.21, 7.88, 8.13, 3.28, 5.5, 6.36, 3.8]s`
  (7 intervals, 5 distinct values)
- AI dispatch over WS full chain (attach→goto→screenshot→hold_drag→read) passed

v0.4.0 additionally verified locally: Chinese input produced `"中文 test"`,
the local slider page returned `passed=true`, two `GH_SESSION_ID`s ran
open/read simultaneously without interfering, and `close` emptied the gateway
session list.

## Known limitations & adaptation

**CDP real-time performance depends on machine load.** Measured locally: a
single `Input.dispatchMouseEvent` takes ~5ms when idle; it degrades to
100–264ms under full CPU load (the Edge CDP channel slows down; not a bug in
this project's code). Without adaptation, a planned "hold 1.5s" records as
9s+, and the human rhythm is completely distorted.

The driver's countermeasure (`driver._event_cost` / `_auto_points`): measure
the single-event cost at session start, then derive the number of trajectory
points and hold step size from the "target human duration" —
- fast machine: 60+ samples, silky-smooth trajectory;
- slow machine (264ms/event): 8 drag points, 150ms hold step; measured hold
  recorded 2.60s, still inside the "one to two seconds" human range, endpoint
  precision unchanged (1px error).

**The window must stay visible**: Edge throttles CDP input when minimized or
in the background. The driver automatically restores minimized windows and
enables `Emulation.setFocusEmulationEnabled`, but do not manually minimize an
Edge window while automation is running on it.

**A CDP instance can wedge**: after a long run or when another debug client has
grabbed it, `connect_over_cdp` may hang at "ws connected". That is a browser-side
state issue — restart the Edge instance started with `--remote-debugging-port=9222`.
No code change is needed.

## Relationship to existing tools

- **browser-use** (tested with 0.12.6): middleware monkey-patches its
  `Mouse.click/move` and `Keyboard.type`; the agent's decisions are
  untouched, only the "hand" becomes human (`ghosthand/agent.py`)
- **Playwright**: this project's driver layer (`connect_over_cdp` reuses your
  local Edge workflow)
- **BrowserSkill / Kimi extension**: keep using them; GhostHand adds the
  "human-like" layer they lack

## Layout

```
ghosthand/          # Python package
  human.py          # humanization engine (plan generation, framework-agnostic)
  driver.py         # CDP driver (trusted input)
  stealth.py        # anti-detection patches
  slider.py         # slider-specific solver
  queue.py          # batch queue (rate limit + resumable)
  server.py         # WS gateway
  agent.py          # browser-use middleware
  cli.py            # command line
  selftest.py       # local self-test
extension/          # MV3 browser extension
examples/           # 5 demos
tests/              # unit tests (14: humanization 11 + gateway isolation/refs/Unicode 3)
```

中文说明见 [README_zh.md](README_zh.md)。

## License

MIT, see [LICENSE](LICENSE).