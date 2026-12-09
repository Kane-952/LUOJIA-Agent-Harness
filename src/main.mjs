import { settings, connect } from './service.mjs';
import { httpServer } from './http.mjs';
import { tick } from './evolution.mjs';

const config = settings();
const svc = await connect(config);
const server = httpServer(svc, config.principals);
server.listen(config.PORT, '127.0.0.1', () => console.log('LUOJIA listening on 127.0.0.1:' + config.PORT));
let running = false;
const timer = setInterval(async () => {
  if (running) return;
  running = true;
  try { await tick(svc); } catch (err) { console.error('Feedback worker:', err.name); }
  finally { running = false; }
}, 15000);
async function stop() {
  clearInterval(timer);
  server.close();
  await svc.close();
}
process.once('SIGINT', stop);
process.once('SIGTERM', stop);
