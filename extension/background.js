// Передаёт состояние вкладки островку на этом же компьютере и возвращает его команды.
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  fetch("http://127.0.0.1:47823/state", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Island": "1" },  // без этого заголовка островок не ответит
    body: JSON.stringify({ tab: sender.tab ? sender.tab.id : null, state: msg.state }),
  })
    .then((r) => r.json())
    .then(reply)
    .catch(() => reply({ commands: [] }));
  return true;  // ответ придёт асинхронно
});
