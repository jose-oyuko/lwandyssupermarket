// Live status for one payment (AGENTS.md 10.1).
// The websocket says "something changed"; the page then reloads its panel from the server,
// because the database is the truth. While the socket is down it polls every 3 seconds
// and keeps trying to reconnect.
(() => {
  const panel = document.getElementById("panel");
  if (!panel) return;
  const note = document.getElementById("live-note");
  const { socketPath, statusUrl, panelUrl } = panel.dataset;
  const background = { "X-Smpay-Background": "1" };  // not user activity (screen lock)

  const current = () => {
    const section = panel.querySelector(".payment");
    return section ? `${section.dataset.status}/${section.dataset.claimed}` : "";
  };
  // Only a settled payment can no longer change (a FAILED one can still become PAID).
  const isFinal = () => current() === "PAID/1";

  let refreshing = false;
  const refresh = async (status, claimed) => {
    if (`${status}/${claimed ? 1 : 0}` === current() || refreshing) return;
    refreshing = true;
    try {
      const response = await fetch(panelUrl, { headers: background, credentials: "same-origin" });
      if (response.redirected || !response.ok) { location.reload(); return; }
      panel.innerHTML = await response.text();
      if (window.htmx) htmx.process(panel);
    } finally {
      refreshing = false;
    }
  };

  let pollTimer = null;
  let refused = false;
  const poll = async () => {
    try {
      const response = await fetch(statusUrl, { headers: background, credentials: "same-origin" });
      if (response.status === 404) { refused = true; stopPolling(); return; }
      if (response.ok) {
        const data = await response.json();
        await refresh(data.status, data.claimed);
      }
    } catch { /* offline: try again */ }
  };
  const startPolling = () => {
    if (!pollTimer) pollTimer = setInterval(poll, 3000);
    if (note) note.textContent = "Live updates paused, checking every 3 seconds…";
  };
  const stopPolling = () => {
    clearInterval(pollTimer);
    pollTimer = null;
    if (note) note.textContent = "";
  };

  let retry = 1000;
  const connect = () => {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const socket = new WebSocket(`${scheme}://${location.host}${socketPath}`);
    socket.onopen = () => { retry = 1000; stopPolling(); };
    socket.onmessage = (event) => {
      const data = JSON.parse(event.data);
      refresh(data.status, data.claimed);
    };
    socket.onclose = (event) => {
      if (event.code === 4403) return;  // refused: not this user's payment
      if (refused || isFinal()) { stopPolling(); return; }
      startPolling();
      setTimeout(connect, retry);
      retry = Math.min(retry * 2, 30000);
    };
  };
  connect();
})();
