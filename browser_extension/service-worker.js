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

// ---------------- 注入页面的纯 DOM 函数（符合 MV3 CSP，无 eval） ----------------
function domSnapshot() {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const els = [];
  const seen = new Set();
  const nodes = document.querySelectorAll(
    "a[href],button,input,textarea,select,[role='button'],[role='link'],[role='textbox'],[contenteditable='true']"
  );
  for (const el of nodes) {
    if (els.length >= 60) break;
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6 || r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw) continue;
    const st = getComputedStyle(el);
    if (st.visibility === "hidden" || st.display === "none") continue;
    const id = "w" + (els.length + 1);
    el.setAttribute("data-ff-id", id);
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute("role") || (tag === "a" ? "link" : tag === "button" ? "btn" : tag);
    let txt = (el.innerText || el.value || el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.title || "").trim().replace(/\s+/g, " ");
    if (el.type === "password") txt = "(密码)";
    const key = role + "|" + txt.slice(0, 40) + "|" + Math.round(r.left) + "|" + Math.round(r.top);
    if (seen.has(key)) continue;
    seen.add(key);
    els.push(`${id} [${role}] ${JSON.stringify(txt.slice(0, 45))}`);
  }
  const text = (document.body ? document.body.innerText : "").replace(/\s+/g, " ").trim().slice(0, 1400);
  return { url: location.href, title: document.title, elements: els, text };
}

function domClick(target) {
  let el = document.querySelector(`[data-ff-id="${CSS.escape(target)}"]`);
  if (!el) {
    const q = target.toLowerCase();
    for (const n of document.querySelectorAll("a,button,[role='button'],[role='link'],input[type='submit'],input[type='button']")) {
      const t = (n.innerText || n.value || n.getAttribute("aria-label") || "").trim().toLowerCase();
      if (t && (t === q || t.includes(q))) {
        el = n;
        break;
      }
    }
  }
  if (!el) return "not_found";
  el.scrollIntoView({ block: "center", inline: "center" });
  el.click();
  return "ok";
}

function domType(target, text, submit, replace) {
  const el = document.querySelector(`[data-ff-id="${CSS.escape(target)}"]`) || document.activeElement;
  if (!el) return "not_found";
  el.focus();
  if (el.isContentEditable) {
    if (replace) el.innerText = "";
    el.innerText = replace ? text : (el.innerText || "") + text;
    el.dispatchEvent(new InputEvent("input", { bubbles: true }));
  } else {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    const next = replace ? text : (el.value || "") + text;
    if (setter) setter.call(el, next);
    else el.value = next;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }
  if (submit) {
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true }));
    el.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true }));
    if (el.form && typeof el.form.requestSubmit === "function") el.form.requestSubmit();
  }
  return "ok";
}

function domBack() {
  history.back();
  return "ok";
}

function domSetControlOverlay(active, label) {
  const ID = "__ff_control_overlay";
  const STYLE_ID = "__ff_control_style";
  let root = document.getElementById(ID);
  if (!active) {
    if (root) root.remove();
    return "off";
  }
  if (!document.getElementById(STYLE_ID)) {
    const st = document.createElement("style");
    st.id = STYLE_ID;
    st.textContent = `
      @keyframes __ff_border_pulse {
        0%, 100% { border-color: rgba(56, 189, 248, 0.95); box-shadow: inset 0 0 18px rgba(37, 99, 235, 0.65); }
        50% { border-color: rgba(37, 99, 235, 0.45); box-shadow: inset 0 0 8px rgba(56, 189, 248, 0.28); }
      }
      @keyframes __ff_dot_blink {
        0%, 100% { opacity: 1; transform: scale(1); }
        50% { opacity: 0.45; transform: scale(0.8); }
      }
    `;
    (document.head || document.documentElement).appendChild(st);
  }
  if (!root) {
    root = document.createElement("div");
    root.id = ID;
    root.style.cssText = [
      "position:fixed",
      "inset:0",
      "z-index:2147483646",
      "pointer-events:none",
      "box-sizing:border-box",
      "border:3px solid rgba(56,189,248,0.95)",
      "animation:__ff_border_pulse 1.3s ease-in-out infinite",
      "display:flex",
      "justify-content:center",
      "align-items:flex-start",
    ].join(";");
    const pill = document.createElement("div");
    pill.id = "__ff_control_pill";
    pill.style.cssText = [
      "margin-top:6px",
      "padding:4px 14px",
      "border-radius:999px",
      "background:linear-gradient(90deg, rgba(14,165,233,0.92), rgba(37,99,235,0.92))",
      "color:#fff",
      "font:600 12px/1.4 'Microsoft YaHei UI',system-ui,sans-serif",
      "box-shadow:0 4px 14px rgba(14,165,233,0.45)",
      "display:flex",
      "align-items:center",
      "gap:7px",
      "letter-spacing:0.3px",
    ].join(";");
    const dot = document.createElement("span");
    dot.style.cssText = "width:7px;height:7px;border-radius:50%;background:#e0f2fe;animation:__ff_dot_blink 1s ease-in-out infinite;";
    const txt = document.createElement("span");
    txt.id = "__ff_control_text";
    pill.appendChild(dot);
    pill.appendChild(txt);
    root.appendChild(pill);
    (document.body || document.documentElement).appendChild(root);
  }
  const txtEl = document.getElementById("__ff_control_text");
  if (txtEl) txtEl.textContent = label || "freefall-win 正在控制...";
  return "on";
}

async function runInTab(tabId, func, args = []) {
  const res = await chrome.scripting.executeScript({
    target: { tabId },
    func,
    args,
  });
  return res?.[0]?.result;
}

async function waitTabComplete(tabId, timeoutMs = 6000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const t = await chrome.tabs.get(tabId);
    if (t.status === "complete") return;
    await new Promise((r) => setTimeout(r, 150));
  }
}

// ---------------- RPC 指令处理器 ----------------
async function handleRpc(method, params) {
  if (method === "ping") {
    return { ok: true };
  }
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
      try {
        await runInTab(prevId, domSetControlOverlay, [false, ""]);
      } catch {}
    }
    await setLockedTabId(chosen.id);
    await chrome.storage.local.set({ indicatorActive: true });
    await chrome.tabs.update(chosen.id, { active: true });
    if (typeof chosen.windowId === "number") {
      await chrome.windows.update(chosen.windowId, { focused: true });
    }
    try {
      await runInTab(chosen.id, domSetControlOverlay, [true, "freefall-win 正在控制..."]);
      return await runInTab(chosen.id, domSnapshot);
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
      return await runInTab(tab.id, domSetControlOverlay, [active, label]);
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
    await waitTabComplete(tab.id, 6000);
    try {
      return await runInTab(tab.id, domSnapshot);
    } catch {
      return { url, title: tab.title || "", elements: [], text: "" };
    }
  }
  if (method === "snapshot") {
    const tab = await resolveTargetTab();
    if (!tab) return { url: "", title: "", elements: [], text: "" };
    await setLockedTabId(tab.id);
    return await runInTab(tab.id, domSnapshot);
  }
  if (method === "click") {
    const tab = await resolveTargetTab();
    if (!tab) return "no_tab";
    return await runInTab(tab.id, domClick, [String(params?.target || "")]);
  }
  if (method === "type_text") {
    const tab = await resolveTargetTab();
    if (!tab) return "no_tab";
    return await runInTab(tab.id, domType, [
      String(params?.target || ""),
      String(params?.text || ""),
      Boolean(params?.submit),
      Boolean(params?.replace),
    ]);
  }
  if (method === "back") {
    const tab = await resolveTargetTab();
    if (!tab) return "no_tab";
    return await runInTab(tab.id, domBack);
  }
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
      try {
        req = JSON.parse(ev.data);
      } catch {
        return;
      }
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
  await chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  if (changeInfo.status !== "complete") return;
  const { selectedTabId = null, indicatorActive = false } = await chrome.storage.local.get(["selectedTabId", "indicatorActive"]);
  if (indicatorActive && selectedTabId === tabId) {
    try {
      await runInTab(tabId, domSetControlOverlay, [true, "freefall-win 正在控制..."]);
    } catch {}
  }
});

connectWs();
});

chrome.runtime.onStartup.addListener(async () => {
  await chrome.alarms.create("ff_keepalive", { periodInMinutes: 0.4 });
  await chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  if (changeInfo.status !== "complete") return;
  const { selectedTabId = null, indicatorActive = false } = await chrome.storage.local.get(["selectedTabId", "indicatorActive"]);
  if (indicatorActive && selectedTabId === tabId) {
    try {
      await runInTab(tabId, domSetControlOverlay, [true, "freefall-win 正在控制..."]);
    } catch {}
  }
});

connectWs();
});

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name === "ff_keepalive") {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      await chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  if (changeInfo.status !== "complete") return;
  const { selectedTabId = null, indicatorActive = false } = await chrome.storage.local.get(["selectedTabId", "indicatorActive"]);
  if (indicatorActive && selectedTabId === tabId) {
    try {
      await runInTab(tabId, domSetControlOverlay, [true, "freefall-win 正在控制..."]);
    } catch {}
  }
});

connectWs();
    } else {
      try {
        ws.send(JSON.stringify({ type: "heartbeat" }));
      } catch {
        await chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  if (changeInfo.status !== "complete") return;
  const { selectedTabId = null, indicatorActive = false } = await chrome.storage.local.get(["selectedTabId", "indicatorActive"]);
  if (indicatorActive && selectedTabId === tabId) {
    try {
      await runInTab(tabId, domSetControlOverlay, [true, "freefall-win 正在控制..."]);
    } catch {}
  }
});

connectWs();
      }
    }
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    if (msg?.action === "reconnect") {
      await chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  if (changeInfo.status !== "complete") return;
  const { selectedTabId = null, indicatorActive = false } = await chrome.storage.local.get(["selectedTabId", "indicatorActive"]);
  if (indicatorActive && selectedTabId === tabId) {
    try {
      await runInTab(tabId, domSetControlOverlay, [true, "freefall-win 正在控制..."]);
    } catch {}
  }
});

connectWs();
      sendResponse({ ok: true, connected: Boolean(ws && ws.readyState === WebSocket.OPEN) });
      return;
    }
    if (msg?.action === "status") {
      const { selectedTabId = null } = await chrome.storage.local.get("selectedTabId");
      const all = (await chrome.tabs.query({})).filter(isNormalTab);
      sendResponse({
        connected: Boolean(ws && ws.readyState === WebSocket.OPEN),
        selectedTabId,
        tabs: all.map((t, i) => ({ id: t.id, index: i + 1, title: t.title || t.url, active: t.id === selectedTabId })),
      });
      return;
    }
    if (msg?.action === "lock_tab") {
      await handleRpc("select_tab", { query: String(msg.tabId) });
      sendResponse({ ok: true });
      return;
    }
  })();
  return true;
});

chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  if (changeInfo.status !== "complete") return;
  const { selectedTabId = null, indicatorActive = false } = await chrome.storage.local.get(["selectedTabId", "indicatorActive"]);
  if (indicatorActive && selectedTabId === tabId) {
    try {
      await runInTab(tabId, domSetControlOverlay, [true, "freefall-win 正在控制..."]);
    } catch {}
  }
});

connectWs();
