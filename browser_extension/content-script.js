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

  function elShortName(el, fallback) {
    if (!el) return String(fallback || "").slice(0, 18);
    const t = (el.innerText || el.value || el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.title || fallback || "").trim().replace(/\s+/g, " ");
    return t.slice(0, 18) || String(fallback || "元素").slice(0, 18);
  }

  function moveVirtualCursorTo(x, y, ripple = true) {
    setControlOverlay(true);
    const cur = document.getElementById("__ff_virtual_cursor");
    if (!cur) return;
    const cx = Math.max(8, Math.min(window.innerWidth - 24, Math.round(x)));
    const cy = Math.max(8, Math.min(window.innerHeight - 24, Math.round(y)));
    cur.style.opacity = "1";
    cur.style.transform = `translate3d(${cx}px, ${cy}px, 0)`;
    if (ripple) {
      const rp = document.createElement("div");
      rp.style.cssText = [
        "position:fixed",
        `left:${cx - 12}px`,
        `top:${cy - 12}px`,
        "width:24px", "height:24px", "border-radius:50%",
        "border:2px solid #38bdf8",
        "background:rgba(56,189,248,0.22)",
        "pointer-events:none", "z-index:2147483647",
        "animation:__ff_cursor_ripple 0.42s ease-out forwards",
      ].join(";");
      (document.body || document.documentElement).appendChild(rp);
      setTimeout(() => rp.remove(), 440);
    }
  }

  function moveVirtualCursorToEl(el, ripple = true) {
    if (!el || !el.getBoundingClientRect) return;
    const r = el.getBoundingClientRect();
    moveVirtualCursorTo(r.left + r.width / 2, r.top + r.height / 2, ripple);
  }

  function updateActionHint(hint) {
    if (hint) setControlOverlay(true, hint);
  }

  async function doClick(target) {
    const el = resolveEl(target);
    if (!el) return "not_found";
    el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    updateActionHint(`freefall-win · 正在点击「${elShortName(el, target)}」`);
    moveVirtualCursorToEl(el, true);
    flashEl(el);
    await new Promise((r) => setTimeout(r, 85));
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
    const preview = String(text || "").replace(/\s+/g, " ").slice(0, 16);
    updateActionHint(`freefall-win · 正在输入「${preview}${String(text || "").length > 16 ? "…" : ""}」`);
    moveVirtualCursorToEl(el, true);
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
    const map = { down: "向下滚动页面", up: "向上滚动页面", top: "回到页面顶部", bottom: "滚动到页面底部" };
    updateActionHint(`freefall-win · 正在${map[d] || "滚动页面"}`);
    const px = Number(amount) || Math.round(window.innerHeight * 0.72);
    if (d === "top") window.scrollTo({ top: 0, behavior: "instant" });
    else if (d === "bottom") window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "instant" });
    else if (d === "up") window.scrollBy({ top: -px, behavior: "instant" });
    else window.scrollBy({ top: px, behavior: "instant" });
    return "ok";
  }

  function doWaitFor(target, timeoutMs = 5000) {
    updateActionHint(`freefall-win · 正在等待「${String(target || "").slice(0, 16)}」`);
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
    updateActionHint(`freefall-win · 正在按键 ${k}`);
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
        @keyframes __ff_cursor_ripple {
          0% { transform: scale(0.45); opacity: 0.95; }
          100% { transform: scale(1.75); opacity: 0; }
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

      // 网页内虚拟鼠标：丝滑飞行 + 青蓝光晕箭头
      const cur = document.createElement("div");
      cur.id = "__ff_virtual_cursor";
      cur.style.cssText = [
        "position:fixed", "left:0", "top:0", "width:26px", "height:26px",
        "pointer-events:none", "z-index:2147483647",
        `transform:translate3d(${Math.round(window.innerWidth / 2)}px, ${Math.round(window.innerHeight / 2)}px, 0)`,
        "transition:transform 0.22s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.2s",
        "filter:drop-shadow(0 3px 8px rgba(14,165,233,0.65))",
        "opacity:0.9",
      ].join(";");
      const svgNS = "http://www.w3.org/2000/svg";
      const svg = document.createElementNS(svgNS, "svg");
      svg.setAttribute("viewBox", "0 0 24 24");
      svg.setAttribute("width", "24");
      svg.setAttribute("height", "24");
      const path = document.createElementNS(svgNS, "path");
      path.setAttribute("d", "M3 2L20 11L12 13.5L9.5 21L3 2Z");
      path.setAttribute("fill", "#22d3ee");
      path.setAttribute("stroke", "#ffffff");
      path.setAttribute("stroke-width", "1.6");
      path.setAttribute("stroke-linejoin", "round");
      svg.appendChild(path);
      cur.appendChild(svg);
      root.appendChild(cur);

      (document.body || document.documentElement).appendChild(root);
    }
    const txtEl = document.getElementById("__ff_control_text");
    if (txtEl && label) txtEl.textContent = label;
    else if (txtEl && !txtEl.textContent) txtEl.textContent = "freefall-win 正在控制...";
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
