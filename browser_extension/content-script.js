(() => {
  if (globalThis.__ffInjected) return;
  globalThis.__ffInjected = true;

  // 内存 WeakRef 索引表：O(1) 定位交互元素，避免写满屏 data-ff-id 触发 DOM 重排
  const nodeIndex = new Map();
  let lastElements = [];

  function flashEl(el) {
    if (!el || !el.getBoundingClientRect) return;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return;
    const box = document.createElement("div");
    box.style.cssText = [
      "position:fixed",
      `left:${Math.max(0, r.left - 3)}px`,
      `top:${Math.max(0, r.top - 3)}px`,
      `width:${r.width + 6}px`,
      `height:${r.height + 6}px`,
      "border:2px solid #38bdf8",
      "border-radius:6px",
      "background:rgba(56,189,248,0.16)",
      "pointer-events:none",
      "z-index:2147483645",
      "transition:opacity 0.28s ease-out, transform 0.28s ease-out",
    ].join(";");
    (document.body || document.documentElement).appendChild(box);
    requestAnimationFrame(() => {
      box.style.opacity = "0";
      box.style.transform = "scale(1.06)";
    });
    setTimeout(() => box.remove(), 300);
  }

  // MutationObserver 智能 DOM 稳定门：有变动后静默 settleMs 即返回，最长 waitMaxMs
  function waitDomSettle(settleMs = 55, waitMaxMs = 420) {
    return new Promise((resolve) => {
      const root = document.body || document.documentElement;
      if (!root) return resolve();
      let done = false;
      let timer = null;
      const finish = () => {
        if (done) return;
        done = true;
        obs.disconnect();
        clearTimeout(maxT);
        clearTimeout(timer);
        resolve();
      };
      const bump = () => {
        clearTimeout(timer);
        timer = setTimeout(finish, settleMs);
      };
      const obs = new MutationObserver(bump);
      obs.observe(root, { childList: true, subtree: true, attributes: true, characterData: true });
      const maxT = setTimeout(finish, waitMaxMs);
      // 初始若页面本身完全静止，55ms 内无变动立刻放行
      timer = setTimeout(finish, settleMs);
    });
  }

  function buildSnapshot() {
    nodeIndex.clear();
    lastElements = [];
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const els = [];
    const seen = new Set();
    const sel = "a[href],button,input,textarea,select,[role='button'],[role='link'],[role='textbox'],[role='menuitem'],[role='tab'],[contenteditable='true']";
    const nodes = document.querySelectorAll(sel);
    for (const el of nodes) {
      if (els.length >= 65) break;
      if (el.closest && el.closest("#__ff_control_overlay")) continue;
      if (el.disabled || el.getAttribute("aria-disabled") === "true" || el.getAttribute("aria-hidden") === "true") continue;
      const r = el.getBoundingClientRect();
      if (r.width < 6 || r.height < 6 || r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw) continue;
      const st = getComputedStyle(el);
      if (st.visibility === "hidden" || st.display === "none" || parseFloat(st.opacity || "1") === 0) continue;

      const id = "w" + (els.length + 1);
      nodeIndex.set(id, new WeakRef(el));
      lastElements.push(new WeakRef(el));

      const tag = el.tagName.toLowerCase();
      const role = el.getAttribute("role") || (tag === "a" ? "link" : tag === "button" ? "btn" : tag);
      let txt = (el.innerText || el.value || el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.title || "")
        .trim()
        .replace(/\s+/g, " ");
      if (el.type === "password") txt = "(密码)";
      const key = role + "|" + txt.slice(0, 40) + "|" + Math.round(r.left) + "|" + Math.round(r.top);
      if (seen.has(key)) continue;
      seen.add(key);
      els.push(`${id} [${role}] ${JSON.stringify(txt.slice(0, 45))}`);
    }
    const text = (document.body ? document.body.innerText : "").replace(/\s+/g, " ").trim().slice(0, 1400);
    return { url: location.href, title: document.title, elements: els, text };
  }

  function resolveEl(target) {
    const ref = nodeIndex.get(target);
    if (ref) {
      const el = ref.deref();
      if (el && el.isConnected) return el;
    }
    const q = (target || "").toLowerCase();
    if (!q) return null;
    for (const r of lastElements) {
      const el = r.deref();
      if (!el || !el.isConnected) continue;
      const t = (el.innerText || el.value || el.getAttribute("aria-label") || el.getAttribute("placeholder") || "").trim().toLowerCase();
      if (t && (t === q || t.includes(q))) return el;
    }
    for (const n of document.querySelectorAll("a,button,[role='button'],[role='link'],input,textarea,[contenteditable='true']")) {
      if (n.closest && n.closest("#__ff_control_overlay")) continue;
      const t = (n.innerText || n.value || n.getAttribute("aria-label") || n.getAttribute("placeholder") || "").trim().toLowerCase();
      if (t && (t === q || t.includes(q))) return n;
    }
    return null;
  }

  async function doClick(target) {
    const el = resolveEl(target);
    if (!el) return "not_found";
    el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    flashEl(el);
    // 完整模拟 Pointer/Mouse 序列以兼容现代 React/Vue 监听
    el.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
    el.focus && el.focus({ preventScroll: true });
    el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true }));
    el.click();
    await waitDomSettle(55, 380);
    return "ok";
  }

  async function doType(target, text, submit, replace) {
    const el = resolveEl(target) || document.activeElement;
    if (!el) return "not_found";
    el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    flashEl(el);
    el.focus();

    if (el.isContentEditable) {
      // 兼容 Lexical / ProseMirror / TipTap / ChatGPT 富文本编辑框
      if (replace) {
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(el);
        sel.removeAllRanges();
        sel.addRange(range);
      } else {
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(el);
        range.collapse(false);
        sel.removeAllRanges();
        sel.addRange(range);
      }
      let ok = false;
      try {
        ok = document.execCommand("insertText", false, text);
      } catch {}
      if (!ok) {
        el.innerText = replace ? text : (el.innerText || "") + text;
        el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
      }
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
      await new Promise((r) => setTimeout(r, 25));
      el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
      el.dispatchEvent(new KeyboardEvent("keypress", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
      el.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
      const form = el.closest && el.closest("form");
      if (form && typeof form.requestSubmit === "function") {
        try { form.requestSubmit(); } catch {}
      }
    }
    await waitDomSettle(45, 250);
    return "ok";
  }

  function doScroll(direction, amount) {
    const d = (direction || "down").toLowerCase();
    const px = Number(amount) || Math.round(window.innerHeight * 0.72);
    if (d === "top") window.scrollTo({ top: 0, behavior: "instant" });
    else if (d === "bottom") window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "instant" });
    else if (d === "up") window.scrollBy({ top: -px, behavior: "instant" });
    else window.scrollBy({ top: px, behavior: "instant" });
    return "ok";
  }

  function doWaitFor(target, timeoutMs = 5000) {
    const hit = () => {
      if (resolveEl(target)) return true;
      const body = (document.body ? document.body.innerText : "").toLowerCase();
      return body.includes((target || "").toLowerCase());
    };
    if (hit()) return Promise.resolve("ok");
    return new Promise((resolve) => {
      const root = document.body || document.documentElement;
      if (!root) return resolve("timeout");
      let done = false;
      const obs = new MutationObserver(() => {
        if (!done && hit()) {
          done = true;
          obs.disconnect();
          clearTimeout(t);
          resolve("ok");
        }
      });
      obs.observe(root, { childList: true, subtree: true, characterData: true });
      const t = setTimeout(() => {
        if (!done) {
          done = true;
          obs.disconnect();
          resolve("timeout");
        }
      }, timeoutMs);
    });
  }

  function doKey(key) {
    const el = document.activeElement || document.body || document.documentElement;
    if (!el) return "no_target";
    const k = String(key || "Enter");
    el.dispatchEvent(new KeyboardEvent("keydown", { key: k, code: k, bubbles: true, cancelable: true }));
    el.dispatchEvent(new KeyboardEvent("keyup", { key: k, code: k, bubbles: true }));
    return "ok";
  }

  function setControlOverlay(active, label) {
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
        "position:fixed", "inset:0", "z-index:2147483646", "pointer-events:none",
        "box-sizing:border-box", "border:3px solid rgba(56,189,248,0.95)",
        "animation:__ff_border_pulse 1.3s ease-in-out infinite",
        "display:flex", "justify-content:center", "align-items:flex-start",
      ].join(";");
      const pill = document.createElement("div");
      pill.style.cssText = [
        "margin-top:6px", "padding:4px 14px", "border-radius:999px",
        "background:linear-gradient(90deg, rgba(14,165,233,0.92), rgba(37,99,235,0.92))",
        "color:#fff", "font:600 12px/1.4 'Microsoft YaHei UI',system-ui,sans-serif",
        "box-shadow:0 4px 14px rgba(14,165,233,0.45)",
        "display:flex", "align-items:center", "gap:7px", "letter-spacing:0.3px",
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

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    (async () => {
      if (!msg || !msg.op) return;
      if (msg.op === "snapshot") {
        sendResponse(buildSnapshot());
      } else if (msg.op === "click") {
        sendResponse(await doClick(msg.target));
      } else if (msg.op === "type_text") {
        sendResponse(await doType(msg.target, msg.text, msg.submit, msg.replace));
      } else if (msg.op === "scroll") {
        sendResponse(doScroll(msg.direction, msg.amount));
      } else if (msg.op === "wait_for") {
        sendResponse(await doWaitFor(msg.target, msg.timeoutMs));
      } else if (msg.op === "press_key") {
        sendResponse(doKey(msg.key));
      } else if (msg.op === "back") {
        history.back();
        await waitDomSettle(60, 450);
        sendResponse("ok");
      } else if (msg.op === "set_control_overlay") {
        sendResponse(setControlOverlay(msg.active, msg.label));
      }
    })();
    return true;
  });
})();
