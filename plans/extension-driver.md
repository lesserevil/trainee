# Extension Driver

## Problem

`trainee` drives a training course page with Playwright over the Chrome DevTools
Protocol. On hosts that mandate a single approved browser, and that browser
rejects developer command-line options, CDP is not available:

- `--remote-debugging-port` and `--remote-debugging-pipe` are stripped from the
  command line before Chromium starts, and the browser shows
  "You are trying to use unsupported command-line flags".
- `--load-extension` and `--disable-extensions-except` are refused for
  policy-managed users.
- A debugger attach is denied by the browser's guard process.

An approved browser is still a browser, and it still runs extensions. A
user-installed (or policy force-installed) extension has DOM access to the
training page, can capture the tab it runs in, and needs no DevTools endpoint.
That is the driver implemented here.

## Decision

Introduce a driver-neutral `PageBackend` interface with two implementations:

| Driver | Transport | Status |
| --- | --- | --- |
| `playwright` | CDP, launches Chromium/Chrome itself | default, unchanged behaviour |
| `extension` | WebSocket from an MV3 extension to a local bridge | new |

The rest of the pipeline (audio capture, transcription, context accumulation,
VLM prompting, knowledge base) is untouched: audio is a Core Audio process tap
and never involved the browser.

```mermaid
flowchart LR
    subgraph host["Managed host"]
        direction TB
        BROWSER["Approved browser"]
        CS["content.js<br/>every frame"]
        SW["sw.js<br/>service worker"]
        BROWSER --> CS
        CS -- "runtime port" --> SW
    end

    subgraph py["trainee"]
        direction TB
        TB["ExtensionBackend"]
        BR["ExtensionBridge<br/>ws server 127.0.0.1:8917"]
        LOOP["trainee run loop"]
        SOLVE["quiz solver"]
        AUD["Core Audio tap"]
        LOOP --> TB
        SOLVE --> TB
        TB --> BR
        AUD --> LOOP
    end

    SW <-- "WebSocket: JSON requests / replies" --> BR
```

## Why the socket lives in the service worker

Content scripts inherit the page's Content Security Policy origin for network
access, so a page that sets a restrictive `connect-src` can block a WebSocket
from a content script. Extension service workers have their own origin and are
not subject to page CSP. Content scripts therefore only use `chrome.runtime`
ports, and all network activity happens in `sw.js`.

MV3 service workers are killed when idle. Two keepalives hold it open:

1. each frame posts a `ping` over its port every 20 seconds;
2. `chrome.alarms` re-arms a five-minute check that reconnects the socket.

The content script reconnects its port if the worker restarts, and the worker
reconnects the socket with capped exponential backoff.

## Protocol

Both directions carry JSON objects over one WebSocket.

`trainee` → extension:

```json
{"id": 12, "method": "detect_quiz", "params": {}}
```

extension → `trainee`:

```json
{"id": 12, "ok": true, "result": {"detected": true, "selector": "#quiz", "count": 1, "questionType": "multiple_choice", "frameKey": "9A3C..."}}
{"id": 12, "ok": false, "error": "no target tab"}
```

On connect the extension sends an unsolicited event:

```json
{"event": "ready", "version": "0.1.0", "frames": [{"frameKey": "9A3C...", "tabId": 41, "top": true, "url": "https://lms.example/module/1"}]}
```

| Method | Params | Result |
| --- | --- | --- |
| `ping` | – | `{"pong": true}` |
| `tabs` | – | `{"frames": [...]}` |
| `set_target` | `tabId` | `{"tabId": n}` |
| `capture` | `quality`, `tabId?`, `activate?` | `{"jpeg": "<base64>", "tabId": n, "url": "..."}` |
| `detect_quiz` | `tabId?` | detection dict or `null` |
| `extract_quiz` | `frameKey`, `questionType` | `{"questionText": "...", "options": [...]}` |
| `video_state` | `tabId?` | `{"currentTime", "duration", "paused", "ended", ...}` or `null` |
| `advance` | `tabId?` | `{"clicked": bool, "selector": "..."}` |
| `click_option` | `frameKey`, `option` | `{"ok": bool, "via": "label"}` |
| `type_answer` | `frameKey`, `option`, `text` | `{"ok": bool, "via": "id"}` |
| `submit` | `frameKey` | `{"clicked": bool, "selector": "..."}` |

Frames are addressed by Chrome's `sender.documentId`. Dom queries
(`detect_quiz`, `video_state`, `advance`) are broadcast to every frame in the
target tab and the first positive answer wins, top frame first; mutations
(`extract_quiz`, `click_option`, `type_answer`, `submit`) target one frame.

The target tab defaults to the tab that most recently registered a top-frame
content script. `ExtensionBackend.start()` narrows it further by matching the
requested course URL against the registered frames, and `capture` activates the
target tab first because `chrome.tabs.captureVisibleTab` always captures the
active tab of a window.

## Capture and DLP

`chrome.tabs.captureVisibleTab` is the browser capturing its own surface, not an
OS screen capture, so it is the least likely path to be affected by a
confidential-content capture policy. It is rate limited to two calls per second
by Chrome; the pipeline captures one frame every three seconds.

If a tenant policy does blank the frames, the code degrades the same way the
Playwright driver does when `page.screenshot()` fails: `capture_jpeg` returns
`None` and the loop waits instead of crashing.

## Scope of phase 1

In scope: everything the Playwright driver does for quiz detection, extraction,
answering, video probing, page advancement, and screenshots.

Out of scope (documented, not implemented):

- tab audio via `chrome.tabCapture` replacing the Core Audio process tap;
- selecting among multiple browser windows;
- shadow DOM and closed shadow roots;
- any mutation inside cross-origin frames the extension is not allowed to run in.

## Selector parity

The content script carries the same selector lists as the Python modules it
replaces. `tests/test_extension_assets.py` asserts that every selector in
`quiz/detector.py`, `browser/navigator.py`'s advance list, and the quiz
extraction entry points appears in `extension/content.js`, so the two cannot
drift apart silently.

## Acceptance Criteria

- [ ] `--driver extension` starts no browser and prints the extension directory:
      `tests/test_extension_backend.py::ExtensionBackendLifecycleTest` and the
      `--help` output.
- [ ] Every bridge method the Python backend calls is dispatched by the worker:
      `tests/test_extension_assets.py::ProtocolParityTest`.
- [ ] The JavaScript selector lists match the Python lists they replace:
      `tests/test_extension_assets.py::SelectorParityTest`.
- [ ] The extension parses and declares no `debugger` permission:
      `tests/test_extension_assets.py::JavaScriptSyntaxTest` and `ManifestTest`.
- [ ] Request/reply, error, timeout, and reconnect behaviour:
      `tests/test_extension_bridge.py`.
- [ ] A real browser loads `extension/`, detects a quiz, extracts the question
      and options, ticks an answer, submits it, captures a JPEG, and clicks a
      next control: `tests/test_extension_integration.py` (skips when the
      full Chromium build is absent).
- [ ] The Playwright driver is unchanged and still passes:
      `tests/test_browser_controller.py` plus `make test`.
- [ ] `make build` compiles every module, including the new drivers.

## Rollout

1. Load `extension/` unpacked in the approved browser (Developer mode → Load
   unpacked), or force-install a packed CRX later.
2. `trainee --driver extension --url <course>`.
3. `trainee` prints bridge instructions, waits for the extension to connect,
   then behaves exactly as before.

The Playwright driver stays the default and keeps its existing tests, so the
Chrome path does not regress.
