async function refresh() {
  const res = await chrome.runtime.sendMessage({ action: "status" });
  const st = document.getElementById("status");
  st.textContent = res?.connected ? "已连接" : "未连接";
  st.className = "pill" + (res?.connected ? " ok" : "");

  const box = document.getElementById("tabs");
  box.innerHTML = "";
  const tabs = res?.tabs || [];
  if (!tabs.length) {
    box.textContent = "暂无可操作的普通网页标签页";
    return;
  }
  for (const t of tabs) {
    const div = document.createElement("div");
    div.className = "item" + (t.active ? " active" : "");
    div.textContent = `${t.active ? "✓ " : ""}[${t.index}] ${t.title || "未命名"}`;
    div.title = t.title || "";
    div.addEventListener("click", async () => {
      await chrome.runtime.sendMessage({ action: "lock_tab", tabId: t.id });
      await refresh();
    });
    box.appendChild(div);
  }
}

document.getElementById("reconnect").addEventListener("click", async () => {
  await chrome.runtime.sendMessage({ action: "reconnect" });
  setTimeout(refresh, 300);
});

refresh();
