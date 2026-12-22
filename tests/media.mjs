// Локальный видеоисточник для автотеста: не зависит от чужих серверов и скорости интернета.
//   node tests/media.mjs [порт]        ролик создаётся один раз в tests/.media (нужен ffmpeg)
// Отвечает за /watch/sources, /watch/source, /watch/stream и куски HLS. Один и тот же лёгкий ролик на 24:30 отдаётся
// тремя качествами: куски дополняются пустыми пакетами MPEG-TS до настоящего битрейта (3 / 1,3 / 0,6 Мбит/с).
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const PORT = Number(process.argv[2] || 8900);
const DIR = path.join(path.dirname(fileURLToPath(import.meta.url)), '.media');
const BITRATE = { 1080: 3_000_000, 720: 1_300_000, 480: 600_000 };
const EPISODES = Array.from({ length: 28 }, (_, i) => String(i + 1));
// anime365 стоит первым и отдаёт только чужой плеер: приложение должно его обойти
const VOICES = { anime365: ['Crunchyroll'], anilibria: ['AniLibria', 'Studio Band'], kodik: ['AniDUB', 'Субтитры'] };

if (!fs.existsSync(path.join(DIR, 'index.m3u8'))) {
  fs.mkdirSync(DIR, { recursive: true });
  console.log('Создаю тестовый ролик, около минуты...');
  const r = spawnSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=256x144:rate=8:duration=1470',
    '-f', 'lavfi', '-i', 'sine=frequency=220:sample_rate=44100:duration=1470', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '38',
    '-pix_fmt', 'yuv420p', '-g', '80', '-keyint_min', '80', '-sc_threshold', '0', '-c:a', 'aac', '-b:a', '48k', '-ac', '1',
    '-f', 'hls', '-hls_time', '10', '-hls_list_size', '0', '-hls_segment_filename', path.join(DIR, 'seg%03d.ts'), path.join(DIR, 'index.m3u8')], { stdio: 'inherit' });
  if (r.status !== 0) { console.error('ffmpeg не справился'); process.exit(1); }
}
const NULL_PACKET = Buffer.alloc(188, 0xff); NULL_PACKET.set([0x47, 0x1f, 0xff, 0x10]);
const segs = new Map();
function segment(q, name) {
  const key = q + name;
  if (!segs.has(key)) {
    const raw = fs.readFileSync(path.join(DIR, name)), want = BITRATE[q] / 8 * 10;
    segs.set(key, [raw, Math.max(0, Math.ceil((want - raw.length) / 188))]);
  }
  const [raw, pad] = segs.get(key);
  return Buffer.concat([raw, Buffer.alloc(pad * 188, NULL_PACKET)]);
}

http.createServer(async (req, res) => {
  const u = new URL(req.url, `http://127.0.0.1:${PORT}`), q = u.searchParams;
  // Тест просит задержать ответ (delay, мс), отказать (fail=1), дать меньше серий (eps=5) или прямой путь, где куски
  // не приходят (mute=1)
  if (q.get('delay')) await new Promise((r) => setTimeout(r, Number(q.get('delay'))));
  if (q.get('fail')) { res.writeHead(500, { 'Access-Control-Allow-Origin': '*', 'Content-Type': 'application/json' }); return res.end('{"error":"отказ по просьбе теста"}'); }
  const send = (body, type = 'application/json; charset=utf-8') => {
    const data = Buffer.isBuffer(body) ? body : Buffer.from(typeof body === 'string' ? body : JSON.stringify(body));
    res.writeHead(200, { 'Content-Type': type, 'Content-Length': data.length, 'Access-Control-Allow-Origin': '*', 'Cache-Control': 'no-store' });
    res.end(data);
  };
  if (u.pathname === '/watch/sources') return send({ order: Object.keys(VOICES), titles: { anime365: 'Anime365', anilibria: 'AniLibria', kodik: 'Kodik' } });
  if (u.pathname === '/watch/source') {
    const src = q.get('src');
    return setTimeout(() => send({ id: src, title: src, lang: 'ru', episodes: EPISODES.slice(0, Number(q.get('eps')) || 28),
      voices: VOICES[src].map((title) => ({ id: title, title, type: title === 'Субтитры' ? 'sub' : 'voice', episodes: 28 })) }), src === 'anime365' ? 20 : 300);
  }
  if (u.pathname === '/watch/stream' && q.get('src') === 'anime365') return send({ iframe: 'about:blank', skips: [], streams: [] });
  if (u.pathname === '/watch/stream') {
    const id = [q.get('src'), q.get('ep'), encodeURIComponent(q.get('voice') || '')].join('/');
    return setTimeout(() => send({ iframe: null, skips: [{ type: 'op', start: 157, end: 242 }],
      streams: Object.keys(BITRATE).sort((a, b) => b - a).map((h) => ({
        quality: h + 'p', hls: true, urls: q.get('mute')
          ? { direct: `http://127.0.0.1:${PORT}/media/${h}/mute/index.m3u8`, server: `http://127.0.0.1:${PORT}/media/${h}/${id}/index.m3u8` }
          : { direct: `http://127.0.0.1:${PORT}/media/${h}/${id}/index.m3u8` } })) }), 250);
  }
  const m = u.pathname.match(/^\/media\/(\d+)\/.+\/(index\.m3u8|seg\d{3}\.ts)$/);
  if (!m || !BITRATE[m[1]] || !fs.existsSync(path.join(DIR, m[2]))) { res.writeHead(404, { 'Access-Control-Allow-Origin': '*' }); return res.end(); }
  if (m[2].endsWith('.m3u8')) return send(fs.readFileSync(path.join(DIR, 'index.m3u8')), 'application/vnd.apple.mpegurl');
  if (u.pathname.includes('/mute/')) return;  // соединение открыто, байтов нет
  // Задержка и скорость (24 Мбит/с), как у живого сервера: мгновенная отдача занимала весь процессор разбором кусков
  const body = segment(m[1], m[2]), STEP = 150_000;
  res.writeHead(200, { 'Content-Type': 'video/mp2t', 'Content-Length': body.length, 'Access-Control-Allow-Origin': '*', 'Cache-Control': 'no-store' });
  let at = 0;
  const push = () => {
    if (res.destroyed) return;
    res.write(body.subarray(at, at += STEP));
    if (at < body.length) setTimeout(push, 50); else res.end();
  };
  setTimeout(push, 60);
}).listen(PORT, '127.0.0.1', () => console.log(`Источник для теста: http://127.0.0.1:${PORT}`));
