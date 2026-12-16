// trainee bridge — extension service worker.
//
// Owns the only network connection: a WebSocket to the local trainee bridge.
// Content scripts never open sockets (page CSP cannot reach this worker), they
// register here over a runtime port and answer DOM calls relayed to them.
const DEFAULT_BRIDGE_PORTS = [8917, 8918, 8919, 8920, 8921];
let bridgePorts = DEFAULT_BRIDGE_PORTS.slice();
const RECONNECT_MIN_MS = 2000;
const RECONNECT_MAX_MS = 30000;
const CALL_TIMEOUT_MS = 15000;
const KEEPALIVE_ALARM = "trainee-keepalive";

const frames = new Map(); // frameKey -> {port, tabId, frameId, top, url}
const pendingCalls = new Map(); // callId -> {resolve, timer}

let socket = null;
let bridgePortIndex = 0;
let reconnectDelay = RECONNECT_MIN_MS;
let connectFailures = 0;
let reconnectTimer = null;
let nextCallId = 1;
let targetTabId = null;

// ------------------------------------------------------------------- sockets

function describeFrames() {
  const described = [];
  for (const [frameKey, entry] of frames) {
    described.push({
      frameKey,
      tabId: entry.tabId,
      frameId: entry.frameId,
      top: entry.top,
      url: entry.url,
    });
  }
  return described;
}

function send(payload) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return false;
  try {
    socket.send(JSON.stringify(payload));
    return true;
  } catch (error) {
    return false;
  }
}

function scheduleReconnect() {
  if (reconnectTimer !== null) return;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    reconnectDelay = Math.min(reconnectDelay * 2, RECONNECT_MAX_MS);
    connectSocket();
  }, reconnectDelay);
}

function connectSocket() {
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return;
  }
  const port = bridgePorts[bridgePortIndex % bridgePorts.length];
  let candidate;
  try {
    candidate = new WebSocket(`ws://127.0.0.1:${port}`);
  } catch (error) {
    bridgePortIndex += 1;
    scheduleReconnect();
    return;
  }
  socket = candidate;

  candidate.onopen = () => {
    reconnectDelay = RECONNECT_MIN_MS;
    connectFailures = 0;
    send({
      event: "ready",
      version: chrome.runtime.getManifest().version,
      frames: describeFrames(),
    });
  };

  candidate.onmessage = async (event) => {
    let message;
    try {
      message = JSON.parse(event.data);
    } catch (error) {
      return;
    }
    const reply = await dispatch(message);
    send({ id: message.id, ok: reply.ok, result: reply.result, error: reply.error });
  };

  candidate.onclose = () => {
    if (socket === candidate) socket = null;
    connectFailures += 1;
    // Only lengthen the wait after a full pass over the port list, so a bridge
    // on a fallback port is still found quickly.
    if (connectFailures % bridgePorts.length === 0) {
      reconnectDelay = Math.min(reconnectDelay * 2, RECONNECT_MAX_MS);
      console.debug(
        `[trainee] bridge not reachable; retrying every ${Math.round(reconnectDelay / 1000)}s`,
      );
    }
    scheduleReconnect();
  };

  candidate.onerror = () => {
    try {
      candidate.close();
    } catch (error) {
      // Already closing.
    }
  };
}

// -------------------------------------------------------------------- frames

function registerFrame(port) {
  const sender = port.sender || {};
  // MessageSender exposes the tab object, not a flat tabId.
  const tabId =
    sender.tab && typeof sender.tab.id === "number" ? sender.tab.id : null;
  const frameKey = sender.documentId || `${tabId}:${sender.frameId}`;
  const entry = {
    port,
    tabId,
    frameId: sender.frameId,
    top: sender.frameId === 0,
    url: sender.url || "",
  };
  frames.set(frameKey, entry);
  if (entry.top && typeof entry.tabId === "number") {
    targetTabId = entry.tabId;
  }
  return frameKey;
}

function callFrame(frameKey, method, params) {
  const entry = frames.get(frameKey);
  if (!entry) return Promise.reject(new Error(`unknown frame: ${frameKey}`));
  const callId = nextCallId++;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      pendingCalls.delete(callId);
      reject(new Error(`${method} timed out in frame ${frameKey}`));
    }, CALL_TIMEOUT_MS);
    pendingCalls.set(callId, { resolve, timer });
    try {
      entry.port.postMessage({ type: "call", id: callId, method, params: params || {} });
    } catch (error) {
      clearTimeout(timer);
      pendingCalls.delete(callId);
      reject(error);
    }
  });
}

function framesForTab(tabId) {
  const found = [];
  for (const [frameKey, entry] of frames) {
    if (entry.tabId === tabId) found.push({ frameKey, entry });
  }
  return found;
}

async function listTabs() {
  const tabs = await chrome.tabs.query({});
  return tabs
    .filter(
      (tab) => typeof tab.id === "number" && /^(https?|file):/.test(tab.url || ""),
    )
    .map((tab) => ({
      tabId: tab.id,
      url: tab.url || "",
      title: tab.title || "",
      active: Boolean(tab.active),
      windowId: tab.windowId,
    }));
}

// Tabs that were open before the extension was installed have no content
// script, so inject one on demand instead of asking the user to reload.
async function ensureFrames(tabId) {
  if (typeof tabId !== "number") return;
  if (framesForTab(tabId).length > 0) return;
  try {
    await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      files: ["content.js"],
    });
  } catch (error) {
    // Not injectable: chrome:// pages, the PDF viewer, disallowed hosts.
    return;
  }
  for (let attempt = 0; attempt < 20; attempt += 1) {
    if (framesForTab(tabId).length > 0) return;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}

async function broadcast(method, params, tabId) {
  const collect = (wantedTabId) => {
    const found = [];
    for (const [frameKey, entry] of frames) {
      if (typeof wantedTabId === "number" && entry.tabId !== wantedTabId) continue;
      found.push({ frameKey, entry });
    }
    return found;
  };

  if (typeof tabId === "number") await ensureFrames(tabId);

  let targets = collect(tabId);
  if (targets.length === 0 && typeof tabId === "number") {
    // Stale tab id (window reopened, tab moved): fall back to every frame.
    targets = collect(null);
  }
  targets.sort((left, right) => Number(right.entry.top) - Number(left.entry.top));

  const results = [];
  for (const target of targets) {
    try {
      const result = await callFrame(target.frameKey, method, params);
      results.push({ frameKey: target.frameKey, ok: true, result });
    } catch (error) {
      results.push({ frameKey: target.frameKey, ok: false, error: String(error) });
    }
  }
  return results;
}

function firstPositive(results) {
  for (const result of results) {
    if (!result.ok) continue;
    const value = result.result;
    if (value === null || value === undefined) continue;
    if (typeof value === "object" && value.detected === false) continue;
    if (typeof value === "object" && value.clicked === false) continue;
    return { frameKey: result.frameKey, value };
  }
  return null;
}

async function resolveTargetTab(explicitTabId) {
  if (typeof explicitTabId === "number") return explicitTabId;
  if (typeof targetTabId === "number") return targetTabId;
  const [active] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  return active ? active.id : null;
}

// ------------------------------------------------------------------- methods

async function capture(params) {
  const tabId = await resolveTargetTab(params.tabId);
  if (tabId === null || tabId === undefined) {
    return { ok: false, error: "no target tab available" };
  }
  const tab = await chrome.tabs.get(tabId);
  if (params.activate !== false && tab.active === false) {
    await chrome.tabs.update(tabId, { active: true });
  }
  const quality = typeof params.quality === "number" ? params.quality : 75;
  const grab = () =>
    chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg", quality });
  let dataUrl;
  let lastError = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      dataUrl = await grab();
      break;
    } catch (error) {
      // The tab may not be painted yet right after activation.
      lastError = error;
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
  }
  if (!dataUrl) throw lastError || new Error("capture failed");
  const comma = dataUrl.indexOf(",");
  return {
    ok: true,
    result: {
      jpeg: comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl,
      tabId,
      url: tab.url || "",
    },
  };
}

async function detectQuiz(params) {
  const tabId = await resolveTargetTab(params.tabId);
  const results = await broadcast("detect_quiz", {}, tabId);
  const hit = firstPositive(results);
  if (!hit) return { ok: true, result: null };
  return { ok: true, result: { ...hit.value, frameKey: hit.frameKey } };
}

async function videoState(params) {
  const tabId = await resolveTargetTab(params.tabId);
  const results = await broadcast("video_state", {}, tabId);
  // Several frames can each hold a <video>; a playing one always wins over a
  // paused preload element in another frame.
  const values = results
    .filter((result) => result.ok && result.result)
    .map((result) => result.result);
  if (values.length === 0) return { ok: true, result: null };
  const playing = values.find((value) => value.paused === false && value.ended === false);
  return { ok: true, result: playing || values[0] };
}

async function advance(params) {
  const tabId = await resolveTargetTab(params.tabId);
  const results = await broadcast("advance", {}, tabId);
  const hit = firstPositive(results);
  return { ok: true, result: hit ? hit.value : { clicked: false, selector: null } };
}

async function submit(params) {
  const result = await callFrame(params.frameKey, "submit", {});
  return { ok: true, result };
}

async function extractQuiz(params) {
  const result = await callFrame(params.frameKey, "extract_quiz", {
    questionType: params.questionType || "multiple_choice",
  });
  return { ok: true, result };
}

async function clickOption(params) {
  const result = await callFrame(params.frameKey, "click_option", {
    option: params.option || {},
  });
  return { ok: true, result };
}

async function typeAnswer(params) {
  const result = await callFrame(params.frameKey, "type_answer", {
    option: params.option || {},
    text: params.text || "",
  });
  return { ok: true, result };
}

async function dispatch(message) {
  try {
    switch (message.method) {
      case "ping":
        return { ok: true, result: { pong: true } };
      case "tabs":
        return {
          ok: true,
          result: { frames: describeFrames(), tabs: await listTabs() },
        };
      case "set_target":
        targetTabId = message.params && message.params.tabId;
        await ensureFrames(targetTabId);
        return {
          ok: true,
          result: { tabId: targetTabId, frames: framesForTab(targetTabId).length },
        };
      case "capture":
        return await capture(message.params || {});
      case "detect_quiz":
        return await detectQuiz(message.params || {});
      case "extract_quiz":
        return await extractQuiz(message.params || {});
      case "video_state":
        return await videoState(message.params || {});
      case "advance":
        return await advance(message.params || {});
      case "submit":
        return await submit(message.params || {});
      case "click_option":
        return await clickOption(message.params || {});
      case "type_answer":
        return await typeAnswer(message.params || {});
      default:
        return { ok: false, error: `unknown method: ${message.method}` };
    }
  } catch (error) {
    return { ok: false, error: String((error && error.message) || error) };
  }
}

// --------------------------------------------------------------------- wiring

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "trainee-frame") return;
  const frameKey = registerFrame(port);

  port.onMessage.addListener((message) => {
    if (!message) return;
    if (message.type === "register") {
      const entry = frames.get(frameKey);
      if (entry) {
        if (message.url) entry.url = message.url;
        if (message.top) entry.top = true;
      }
      connectSocket();
      return;
    }
    if (message.type === "result") {
      const pending = pendingCalls.get(message.id);
      if (!pending) return;
      clearTimeout(pending.timer);
      pendingCalls.delete(message.id);
      if (message.ok) {
        pending.resolve(message.result);
      } else {
        pending.reject(new Error(message.error || "frame call failed"));
      }
    }
  });

  port.onDisconnect.addListener(() => {
    frames.delete(frameKey);
  });
});

chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name !== KEEPALIVE_ALARM) return;
  if (!socket || socket.readyState !== WebSocket.OPEN) connectSocket();
});

// Exposed so a human can poke at the worker from chrome://extensions ->
// "service worker" and so integration tests can inspect live state.
globalThis.traineeDebug = { frames, broadcast, resolveTargetTab, pendingCalls, errors: [] };
self.addEventListener("error", (event) => {
  globalThis.traineeDebug.errors.push(String(event.message || event));
});

// `chrome.storage.local.set({bridgePorts: [9300]})` lets a deployment point the
// extension at a non-default --extension-port without editing sw.js.
async function loadBridgePorts() {
  try {
    const stored = await chrome.storage.local.get("bridgePorts");
    const configured = stored && stored.bridgePorts;
    if (
      Array.isArray(configured) &&
      configured.length > 0 &&
      configured.every((port) => typeof port === "number")
    ) {
      bridgePorts = configured;
    }
  } catch (error) {
    // Storage unavailable: keep the defaults.
  }
}

// "Finish run" in the popup asks the running trainee session to wrap up.
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || message.type !== "trainee-stop") return false;
  sendResponse({ sent: send({ event: "stop" }) });
  return true;
});

chrome.runtime.onStartup.addListener(connectSocket);
chrome.runtime.onInstalled.addListener(connectSocket);

loadBridgePorts().then(connectSocket);
