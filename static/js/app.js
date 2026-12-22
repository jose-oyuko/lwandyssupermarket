const live = document.getElementById("live");
if (live) {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${scheme}://${location.host}/ws/ping/`);
  socket.onmessage = () => { live.textContent = "working"; };
  socket.onclose = () => { live.textContent = "disconnected"; };
}
