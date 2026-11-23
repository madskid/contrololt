const terminal = document.querySelector("#web-terminal");
const outputEl = document.querySelector("#terminal-output");
const cursorEl = document.createElement("span");
cursorEl.className = "terminal-cursor";
cursorEl.setAttribute("aria-hidden", "true");
outputEl.append(cursorEl);
const wsUrl = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/olts/${window.OLT_TELNET_ID}/telnet`;
const socket = new WebSocket(wsUrl);
window.opener = null;

function appendOutput(text) {
  const clean = text
    .replace(/\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))/g, "")
    .replace(/\r\n?/g, "\n");
  outputEl.textContent += clean;
  if (outputEl.textContent.length > 100000) outputEl.textContent = outputEl.textContent.slice(-80000);
  outputEl.append(cursorEl);
  outputEl.scrollTop = outputEl.scrollHeight;
}

function sendKey(data) {
  if (socket.readyState === WebSocket.OPEN) socket.send(data);
}

socket.onmessage = event => {
  const message = JSON.parse(event.data);
  if (message.type === "connected") {
    appendOutput(`${message.prompt} `);
    terminal.focus();
  } else if (message.type === "output") {
    appendOutput(message.text);
  } else if (message.type === "notice" || message.type === "error") {
    appendOutput(`\r\n[${message.message}]\r\n`);
  }
};
socket.onclose = () => {
  if (outputEl.textContent) appendOutput("\r\n[Disconnected]\r\n");
};
socket.onerror = () => appendOutput("\r\n[Web Telnet connection failed]\r\n");

terminal.addEventListener("keydown", event => {
  if (event.isComposing || event.metaKey || event.altKey) return;
  if (event.ctrlKey && event.key.toLowerCase() === "v") return;
  event.preventDefault();
  if (event.ctrlKey) {
    const control = event.key.toLowerCase();
    if (control >= "a" && control <= "z") sendKey(String.fromCharCode(control.charCodeAt(0) - 96));
    return;
  }
  const keys = {
    Enter: "\r\n",
    Backspace: "\x7f",
    Tab: "\t",
    Escape: "\x1b",
    ArrowUp: "\x1b[A",
    ArrowDown: "\x1b[B",
    ArrowRight: "\x1b[C",
    ArrowLeft: "\x1b[D",
    Home: "\x1b[H",
    End: "\x1b[F",
    Delete: "\x1b[3~",
    PageUp: "\x1b[5~",
    PageDown: "\x1b[6~",
  };
  if (keys[event.key]) sendKey(keys[event.key]);
  else if (event.key.length === 1) sendKey(event.key);
});
terminal.addEventListener("paste", event => {
  event.preventDefault();
  const text = event.clipboardData.getData("text").replace(/\r?\n/g, "\r\n");
  if (text.length <= 4096) sendKey(text);
});
terminal.addEventListener("click", () => terminal.focus());
window.addEventListener("beforeunload", () => socket.close());
