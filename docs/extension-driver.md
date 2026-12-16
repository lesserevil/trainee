# Extension Driver

Use the extension driver when the course must be taken in a specific browser
that `trainee` cannot launch or attach a debugger to — for example a managed
enterprise browser that blocks DevTools remote debugging and command-line
extension loading.

In that mode `trainee` does **not** start a browser. It opens a local WebSocket
and waits for the `trainee bridge` extension to connect from the browser you are
already using.

## Setup

1. Open the extensions page in the approved browser
   (`chrome://extensions`, `edge://extensions`, or the equivalent).
2. Enable **Developer mode**.
3. Choose **Load unpacked** and select the `extension/` directory inside this
   repository. `trainee --driver extension` prints the absolute path for you.
4. Open the training course in a tab.

The extension needs no configuration. It ships with `<all_urls>` coverage so it
also works inside SCORM/H5P iframes served from other hosts.

Once an organization approves it, the same directory can be packed as a CRX and
force-installed through the browser's extension policy; no code changes are
required.

## Verify the setup first

`--probe` connects to the extension, reports what it can see, and exits without
loading the model or capturing audio:

```bash
trainee --driver extension --probe
# or, to check a specific tab:
trainee --driver extension --probe --url "https://lms.example/course/module1"
```

```text
Probe results
  capture : 1280x800, 23004 bytes, mean 214.3, stddev 46.8
  blank   : no
  quiz    : none detected on this page
  video   : none
```

`blank : YES` means the browser returned a near-uniform frame — a capture policy
is blocking screenshots, and only the DOM/audio paths will work. `capture :
unavailable` means no frame came back at all: check that the target tab is open
and active.

## Versions

The popup shows the loaded version (`trainee bridge v0.2.0`), and
`chrome://extensions` shows it on the card. Every change to `extension/` bumps
that number, so after updating the code: reload the extension and confirm the
version changed. `make ext-version-check` (also run by the pre-commit hook) fails
a commit that changes `extension/` without a bump.

## Finishing a run

Click the extension's toolbar icon and press **Finish run**. This works even
while trainee is still waiting at the "Press Enter to start" prompt. That ends the run
cleanly from the browser — the model writes the closing "Summary of Learnings"
into the knowledge base, the file is closed out, and audio capture stops. Pressing Enter in the terminal, or creating the stop file, does the same
thing.

## Running

```bash
trainee --url "https://lms.example/course/module1" --driver extension
```

What happens:

1. `trainee` starts the bridge on `ws://127.0.0.1:8917` and waits (five minutes
   by default, `--extension-timeout`) for the extension to connect.
2. When the extension connects, `trainee` selects the tab whose URL matches
   `--url` and prints which tab it is watching.
3. You log in, accept terms, and navigate to the start of the course as usual,
   then press Enter.
4. From there the run is identical to the Playwright driver: screenshots into
   the vision model, quiz detection and answering, video probing, page
   advancement, and the Markdown knowledge base.

Audio capture is unchanged: it taps system audio, so narration is transcribed
the same way in both drivers.

## Terminal output

```text
[bridge] Listening for the browser extension on ws://127.0.0.1:8917
[bridge] Extension connected (version 0.1.0), 4 frame(s) registered.
[extension] Watching tab 812: https://lms.example/course/module1
```

If nothing appears, the extension is not loaded, the browser is not running, or
a local firewall is blocking loopback connections.

## Options

| Flag | Default | Meaning |
|------|---------|---------|
| `--driver extension` | `playwright` | Select the extension driver |
| `--extension-port` | `8917` | Local port the extension dials |
| `--extension-timeout` | `300` | Seconds to wait for the extension to connect |

The extension tries ports `8917`–`8921` in rotation, so changing
`--extension-port` is only needed when loopback ports in that range are taken.
To use a port outside that range, set it once in the extension:

```js
// service worker console (chrome://extensions -> trainee bridge -> service worker)
chrome.storage.local.set({ bridgePorts: [9300] });
```

## Limitations

- **Screenshots come from the browser itself** (`chrome.tabs.captureVisibleTab`),
  which is rate limited to two per second. The default three-second capture
  interval is unaffected. If an administrator policy blanks the capture, frames
  arrive empty and `trainee` waits rather than failing.
- **The target tab must be the active tab** of its window for captures. The
  extension activates it before each capture, so avoid switching tabs while a
  run is in progress.
- **Shadow DOM and closed shadow roots** are not traversed.
- **Cross-origin frames** are only reachable where the browser allows the
  content script to run.
- **Tab audio capture is not implemented yet.** Narration is transcribed from
  the system audio tap, not from the tab.

## How it works

```mermaid
flowchart LR
    subgraph host["Managed host"]
        BROWSER["Approved browser"]
        CS["content.js<br/>every frame"]
        SW["sw.js<br/>service worker"]
        BROWSER --> CS
        CS -- "runtime port" --> SW
    end
    subgraph py["trainee"]
        BR["ExtensionBridge<br/>ws server 127.0.0.1:8917"]
        EB["ExtensionBackend"]
        LOOP["run loop"]
        LOOP --> EB --> BR
    end
    SW <-- "JSON requests / replies" --> BR
```

The service worker owns the only network connection so page Content Security
Policy can never block it; content scripts only use runtime ports. A 20-second
port ping plus a repeating alarm keeps the MV3 worker alive.

The design notes, protocol table, and rationale live in
[../plans/extension-driver.md](../plans/extension-driver.md).

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `the browser extension did not connect within Ns` | Load `extension/` unpacked in the browser, then reopen or reload a tab so the content script starts |
| `port 8917 is already in use (…, pid N): another trainee session is probably still running` | Finish that session (popup **Finish run**, Enter in its terminal, or the stop file) or run this one on another port with `--extension-port 8918` |
| `Extension disconnected — waiting for it to reconnect` | The browser or its service worker restarted; it reconnects on its own once a tab is open |
| `No tab matched the course URL` | Open the course in a tab, or pass the exact URL you are viewing to `--url` |
| `Screenshot failed` | The tab is not visible/active, or a capture policy is blocking it |
| Quiz detected but no options | The selectors in `extension/content.js` do not match this LMS; add the platform's selectors there and to the Python lists (a test keeps them in sync) |
