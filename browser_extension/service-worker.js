const WS_URL = "ws://127.0.0.1:19222";
let ws = null;
let connecting = false;

async function updateBadge(connected) {
  await chrome.action.setBadgeText({ text: connected ? "ON" : "" });
  if (connected) {
    await chrome.action.setBadgeBackgroundColor({ color: "#06b6d4" });
  }
}

async function getLockedTabId() {
  const data = await chrome.storage.local.get("selectedTabId");
  return typeof data.selectedTabId === "number" ? data.selectedTabId : null;
}

async function setLockedTabId(tabId) {
  await chrome.storage.local.set({ selectedTabId: tabId });
}

function isNormalTab(tab) {
  const u = tab?.url || "";
  return u && !u.startsWith("chrome://") && !u.startsWith("edge://") && !u.startsWith("chrome-extension://") && !u.startsWith("devtools://");
}

async function resolveTargetTab() {
  const all = await chrome.tabs.query({});
  const lockedId = await getLockedTabId();
  if (lockedId !== null) {
    const hit = all.find((t) => t.id === lockedId);
    if (hit) return hit;
  }
  const active = all.find((t) => t.active && isNormalTab(t));
  if (active) return active;
  return all.find(isNormalTab) || all[0] || null;
}

// 极速消息通道：优先直接发给常驻 content-script（<2ms），未注入则按需注入一次
async function sendToTab(tabId, payload) {
  try {
    return await chrome.tabs.sendMessage(tabId, payload);
  } catch {
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content-script.js"],
    });
    return await chrome.tabs.sendMessage(tabId, payload);
  }
}

async function waitTabComplete(tabId, timeoutMs = 4500) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const t = await chrome.tabs.get(tabId);
    if (t.status === "complete") return;
    await new Promise((r) => setTimeout(r, 70));
  }
}

// ---------------- RPC 指令处理器 ----------------
async function handleRpc(method, params) {
  if (method === "ping") return { ok: true };

  if (method === "tabs") {
    const all = await chrome.tabs.query({});
    const lockedId = await getLockedTabId();
    const list = all.filter((t) => t.url && !t.url.startsWith("devtools://"));
    const cur = lockedId ?? (list.find((t) => t.active && isNormalTab(t))?.id ?? list[0]?.id ?? null);
    return {
      tabs: list.map((t, i) => ({
        id: String(t.id),
        index: i + 1,
        title: t.title || "",
        url: t.url || "",
        active: t.id === cur,
        source: "ext",
      })),
    };
  }

  if (method === "select_tab") {
    const q = String(params?.query || "").trim();
    const all = (await chrome.tabs.query({})).filter((t) => t.url && !t.url.startsWith("devtools://"));
    if (!all.length) throw new Error("未检测到已打开的浏览器标签页");
    const prevId = await getLockedTabId();
    let chosen = null;
    const idxStr = q.replace(/^[tT#]+/, "");
    if (/^\d+$/.test(idxStr)) {
      const idx = parseInt(idxStr, 10) - 1;
      if (idx >= 0 && idx < all.length) chosen = all[idx];
    }
    if (!chosen) {
      const ql = q.toLowerCase();
      chosen = all.find((t) => String(t.id) === q || `${t.title || ""} ${t.url || ""}`.toLowerCase().includes(ql));
    }
    if (!chosen) throw new Error(`未找到匹配的标签页: ${q}`);
    if (prevId !== null && prevId !== chosen.id) {
      try { await sendToTab(prevId, { op: "set_control_overlay", active: false, label: "" }); } catch {}
    }
    await setLockedTabId(chosen.id);
    await chrome.storage.local.set({ indicatorActive: true });
    await chrome.tabs.update(chosen.id, { active: true });
    if (typeof chosen.windowId === "number") {
      await chrome.windows.update(chosen.windowId, { focused: true });
    }
    try {
      await sendToTab(chosen.id, { op: "set_control_overlay", active: true, label: "freefall-win 正在控制..." });
      return await sendToTab(chosen.id, { op: "snapshot" });
    } catch {
      return { url: chosen.url || "", title: chosen.title || "", elements: [], text: "(当前页面受浏览器安全限制，无法读取 DOM)" };
    }
  }

  if (method === "set_control_indicator") {
    const active = Boolean(params?.active);
    const label = String(params?.label || "freefall-win 正在控制...");
    await chrome.storage.local.set({ indicatorActive: active });
    const tab = await resolveTargetTab();
    if (!tab) return "no_tab";
    try {
      return await sendToTab(tab.id, { op: "set_control_overlay", active, label });
    } catch {
      return "ok";
    }
  }

  if (method === "open_url") {
    let url = String(params?.url || "").trim();
    if (!/^(https?|about):/i.test(url)) url = "https://" + url;
    let tab = await resolveTargetTab();
    if (tab && isNormalTab(tab)) {
      tab = await chrome.tabs.update(tab.id, { url, active: true });
    } else {
      tab = await chrome.tabs.create({ url, active: true });
    }
    await setLockedTabId(tab.id);
    await waitTabComplete(tab.id, 4500);
    try {
      return await sendToTab(tab.id, { op: "snapshot" });
    } catch {
      return { url, title: tab.title || "", elements: [], text: "" };
    }
  }

  const tab = await resolveTargetTab();
  if (!tab) {
    return method === "snapshot" ? { url: "", title: "", elements: [], text: "" } : "no_tab";
  }
  await setLockedTabId(tab.id);

  if (method === "snapshot") return await sendToTab(tab.id, { op: "snapshot" });
  if (method === "click") return await sendToTab(tab.id, { op: "click", target: String(params?.target || "") });
  if (method === "type_text") {
    return await sendToTab(tab.id, {
      op: "type_text",
      target: String(params?.target || ""),
      text: String(params?.text || ""),
      submit: Boolean(params?.submit),
      replace: Boolean(params?.replace),
    });
  }
  if (method === "scroll") {
    return await sendToTab(tab.id, { op: "scroll", direction: params?.direction || "down", amount: params?.amount || 0 });
  }
  if (method === "wait_for") {
    return await sendToTab(tab.id, { op: "wait_for", target: String(params?.target || ""), timeoutMs: Number(params?.timeoutMs || 5000) });
  }
  if (method === "press_key") {
    return await sendToTab(tab.id, { op: "press_key", key: String(params?.key || "Enter") });
  }
  if (method === "back") return await sendToTab(tab.id, { op: "back" });
  throw new Error(`Unknown method: ${method}`);
}

// ---------------- WebSocket 连接与保活 ----------------
async function connectWs() {
  if (connecting || (ws && ws.readyState === WebSocket.OPEN)) return;
  connecting = true;
  try {
    const sock = new WebSocket(WS_URL);
    ws = sock;
    sock.addEventListener("open", async () => {
      connecting = false;
      await updateBadge(true);
      await chrome.storage.local.set({ wsConnected: true });
    });
    sock.addEventListener("close", async () => {
      connecting = false;
      if (ws === sock) ws = null;
      await updateBadge(false);
      await chrome.storage.local.set({ wsConnected: false });
    });
    sock.addEventListener("error", () => {
      connecting = false;
    });
    sock.addEventListener("message", async (ev) => {
      let req;
      try { req = JSON.parse(ev.data); } catch { return; }
      if (!req || typeof req.id === "undefined") return;
      try {
        const result = await handleRpc(req.method, req.params || {});
        if (sock.readyState === WebSocket.OPEN) {
          sock.send(JSON.stringify({ id: req.id, result }));
        }
      } catch (err) {
        if (sock.readyState === WebSocket.OPEN) {
          sock.send(JSON.stringify({ id: req.id, error: String(err?.message || err) }));
        }
      }
    });
  } catch {
    connecting = false;
  }
}

chrome.runtime.onInstalled.addListener(async () => {
  await chrome.alarms.create("ff_keepalive", { periodInMinutes: 0.4 });
  await connectWs();
});

chrome.runtime.onStartup.addListener(async () => {
  await chrome.alarms.create("ff_keepalive", { periodInMinutes: 0.4 });
  await connectWs();
});

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name === "ff_keepalive") {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      await connectWs();
    } else {
      try { ws.send(JSON.stringify({ type: "heartbeat" })); } catch { await connectWs(); }
    }
  }
});

chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  if (changeInfo.status !== "complete") return;
  const { selectedTabId = null, indicatorActive = false } = await chrome.storage.local.get(["selectedTabId", "indicatorActive"]);
  if (indicatorActive && selectedTabId === tabId) {
    try { await sendToTab(tabId, { op: "set_control_overlay", active: true, label: "freefall-win 正在控制..." }); } catch {}
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    if (msg?.action === "reconnect") {
      await connectWs();
      sendResponse({ ok: true, connected: Boolean(ws && ws.readyState === WebSocket.OPEN) });
    } else if (msg?.action === "status") {
      const { selectedTabId = null } = await chrome.storage.local.get("selectedTabId");
      const all = (await chrome.tabs.query({})).filter(isNormalTab);
      sendResponse({
        connected: Boolean(ws && ws.readyState === WebSocket.OPEN),
        selectedTabId,
        tabs: all.map((t, i) => ({ id: t.id, index: i + 1, title: t.title || t.url, active: t.id === selectedTabId })),
      });
    } else if (msg?.action === "lock_tab") {
      await handleRpc("select_tab", { query: String(msg.tabId) });
      sendResponse({ ok: true });
    }
  })();
  return true;
});

connectWs();
