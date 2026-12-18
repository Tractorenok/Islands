// Мост между страницей (page.js) и фоном расширения: состояние — туда, команды кнопок — обратно.
window.addEventListener("message", (e) => {
  if (e.source !== window || !e.data || e.data.__island !== "state") return;
  chrome.runtime.sendMessage({ state: e.data.state }, (reply) => {
    if (chrome.runtime.lastError || !reply) return;  // островок не запущен — просто ждём
    for (const cmd of reply.commands || []) window.postMessage({ __island: "cmd", cmd }, location.origin);
  });
});
