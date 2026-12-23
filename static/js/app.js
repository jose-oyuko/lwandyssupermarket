// Live connection check (Phase 0): proves websockets get through Caddy.
const live = document.getElementById("live");
if (live) {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${scheme}://${location.host}/ws/ping/`);
  socket.onmessage = () => { live.textContent = "working"; };
  socket.onclose = () => { live.textContent = "disconnected"; };
}

// Screen lock (AGENTS.md section 8): after 2 idle minutes the page locks and asks for the PIN.
// Activity in any tab counts, so an idle tab does not lock someone working in another.
// The server keeps its own idle timer as a backstop; this only makes the lock prompt and
// tells the server the user is still active.
(() => {
  const body = document.body;
  const { idleSeconds, lockUrl, activityUrl, unlockUrl } = body.dataset;
  if (!lockUrl) return;

  const idleMs = Number(idleSeconds) * 1000;
  const activityEveryMs = 30 * 1000;
  const key = "smpay-last-activity";
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  let lastActivity = Date.now();
  let lastReported = Date.now();
  let locking = false;

  const read = () => {
    try { return Math.max(lastActivity, Number(localStorage.getItem(key)) || 0); }
    catch { return lastActivity; }
  };
  const mark = () => {
    lastActivity = Date.now();
    try { localStorage.setItem(key, String(lastActivity)); } catch { /* private mode */ }
  };
  const post = (url) => fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: { "X-CSRFToken": csrf, "X-Smpay-Fetch": "1" },
  });
  const toUnlock = () => {
    location.href = `${unlockUrl}?next=${encodeURIComponent(location.pathname + location.search)}`;
  };

  for (const type of ["pointerdown", "keydown", "touchstart", "scroll", "input"]) {
    addEventListener(type, mark, { passive: true, capture: true });
  }
  mark();

  setInterval(async () => {
    if (locking) return;
    const now = Date.now();
    const seen = read();
    if (now - seen >= idleMs) {
      locking = true;
      try { await post(lockUrl); } catch { /* the server locks by itself as well */ }
      toUnlock();
      return;
    }
    if (seen > lastReported && now - lastReported >= activityEveryMs) {
      lastReported = now;
      try {
        const response = await post(activityUrl);
        if (response.status === 401 || response.status === 403) {
          const { redirect } = await response.json();
          locking = true;
          location.href = redirect || unlockUrl;
        }
      } catch { /* offline: try again on the next tick */ }
    }
  }, 5000);
})();
