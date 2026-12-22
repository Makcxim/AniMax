// Команда CDP на уровне браузера: node-модуль, порт аргументом.
export async function browserCommand(port, method, params = {}) {
  const info = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
  const socket = new WebSocket(info.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  const result = await new Promise((resolve, reject) => {
    socket.onmessage = (event) => {
      const message = JSON.parse(event.data);
      if (message.id !== 1) return;
      if (message.error) reject(new Error(message.error.message)); else resolve(message.result);
    };
    socket.send(JSON.stringify({ id: 1, method, params }));
  });
  socket.close();
  return result;
}
