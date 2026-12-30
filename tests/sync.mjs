// Автотест синхронного просмотра AniMax по списку cases.md.
// Запуск: node run.mjs [номера кейсов через запятую]. Без аргументов - все кейсы.
// BASE - адрес сервиса (по умолчанию http://127.0.0.1:8797/anime/). Если BASE задан в env, свой сервер не
// запускается и кейсы 79/80 пропускаются; без BASE сервер поднимается на 8797 из корня репозитория.
// Участники - независимые браузерные контексты Edge (CDP, порт 9334): A хозяин и ведущий, B и C гости.
import { spawn, spawnSync } from 'node:child_process';
import { AsyncLocalStorage } from 'node:async_hooks';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { browserCommand } from './browser.mjs';

const P = Number(process.env.CDP_PORT || 9334);
const EXTERNAL = !!process.env.BASE;
const BASE = process.env.BASE || 'http://127.0.0.1:8797/anime/';
const ANIME = process.env.ANIME || '52991', EP = process.env.EP || '5';
const HERE = path.dirname(fileURLToPath(import.meta.url));
const DATA = path.join(HERE, '.data').replace(/\\/g, '/');
const SRV_DIR = path.resolve(HERE, '..');
const CASE_TIMEOUT = 120000;
const ALS = new AsyncLocalStorage();

const sleep = (ms) => new Promise((res, rej) => setTimeout(() => (ALS.getStore()?.dead ? rej(new Error('прервано')) : res()), ms));
const fx = (x, d = 2) => (Number.isFinite(x) ? Number(x).toFixed(d) : String(x));
const sec = (ms) => (ms / 1000).toFixed(1);

// ---------- сервер ----------
let srv = null;
function serverEnv() {
  return { ...process.env, MSYS_NO_PATHCONV: '1', NO_PROXY: '*', ANIMAX_DATA_DIR: DATA, ANIMAX_PORT: '8797',
    ANIMAX_SHIKIMORI_NICK: '', ANIMAX_PASSWORD: '', ANIME_PASSWORD: '' };
}
async function waitHttp(ms = 40000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    try { const r = await fetch(BASE + 'api/me'); if (r.status < 500) return true; } catch {}
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error('сервер не поднялся за ' + ms / 1000 + ' с');
}
function killServer() {
  if (!srv) return;
  const pid = srv.pid; srv = null;
  try { spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true }); } catch {}
}
async function startServer() {
  if (EXTERNAL) throw new Error('внешний BASE: свой сервер не управляется');
  killServer();
  fs.mkdirSync(DATA, { recursive: true });
  srv = spawn('uv', ['run', 'animax.py'], { cwd: SRV_DIR, env: serverEnv(), stdio: 'ignore', windowsHide: true, shell: false });
  srv.on('error', (e) => console.log('сервер: ошибка запуска', e.message));
  await waitHttp();
}
async function restartServer() { killServer(); await new Promise((r) => setTimeout(r, 1500)); await startServer(); }

// ---------- браузерные участники ----------
function bootScript(name, o) {
  const cfg = JSON.stringify({ name, member: o.member || null, autoSkip: !!o.autoSkip, autoNext: o.autoNext !== false,
    unmuted: !!o.unmuted, skips: o.skips || null, media: o.media || '' });
  return `(()=>{ if(window.top!==window) return; const C=${cfg};
  try{ if(!sessionStorage.getItem('__booted')){ sessionStorage.setItem('__booted','1');
    if(C.member) sessionStorage.setItem('anime_member',C.member);
    localStorage.setItem('anime_guest_name',C.name); localStorage.setItem('anime_auto_skip',C.autoSkip?'1':'0');
    localStorage.setItem('anime_auto_next',C.autoNext?'1':'0');
    if(${JSON.stringify(process.env.QUALITY || '')}) localStorage.setItem('anime_def_quality',${JSON.stringify(process.env.QUALITY || '')}); } }catch(e){}
  window.prompt=()=>C.name;
  if(!C.unmuted){ HTMLMediaElement.prototype._p=HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play=function(){ this.muted=true; return this._p() }; }
  window.__posts={}; window.__postLog=[]; window.__toasts=[];
  const F=window.fetch; window.fetch=function(u,op){ try{ if(op&&op.method==='POST'&&/\\/room\\/[^/]+\\/event/.test(String(u))){
    let ty='?'; try{ ty=JSON.parse(op.body).type }catch(e){} window.__posts[ty]=(window.__posts[ty]||0)+1;
    window.__postLog.push([Date.now(),ty]); } }catch(e){}
    // MEDIA - локальный источник (tests/media.mjs) вместо настоящих
    const M=${JSON.stringify(process.env.MEDIA || '')}, w=M&&/\\/api(\\/watch\\/(sources|source|stream)\\b.*)$/.exec(String(u));
    if(w) return F.call(this, M+w[1]+(C.media?new Function('u','return ('+C.media+')')(w[1]):''), {credentials:'omit'});
    return F.apply(this,arguments) };
  new MutationObserver(rs=>{ for(const r of rs){ if(r.target&&r.target.id==='toast'&&r.target.textContent)
    window.__toasts.push([Date.now(),r.target.textContent]); } }).observe(document,{subtree:true,childList:true,characterData:true});
  // Размытие без видеокарты считает процессор
  document.addEventListener('DOMContentLoaded',()=>{ const st=document.createElement('style'); st.textContent='*{backdrop-filter:none!important}'; document.head.appendChild(st); });
  document.addEventListener('canplay',()=>{ window.__canplayAt=window.__canplayAt||Date.now() },true);
  (function inst(){
    try{ if(typeof videoEl==='undefined'||typeof state==='undefined'||typeof startStreamPlayback!=='function'
      ||typeof fetchStream!=='function') throw 0; }catch(e){ return setTimeout(inst,30); }
    if(window.__inst) return;
    const I=window.__inst={reload:0,ev:[],s:[]};
    ['pause','play','seeking','seeked','ratechange','waiting','playing','canplay','ended'].forEach(k=>videoEl.addEventListener(k,()=>{
      I.ev.push([Date.now(),k,+videoEl.currentTime.toFixed(2),videoEl.playbackRate]); if(I.ev.length>4000) I.ev.shift(); }));
    setInterval(()=>{ I.s.push([Date.now(),videoEl.paused?1:0,+videoEl.currentTime.toFixed(2),videoEl.playbackRate]);
      if(I.s.length>6000) I.s.shift(); },100);
    const sp=startStreamPlayback; startStreamPlayback=function(){ I.reload++; return sp.apply(this,arguments) };
    if(C.skips){ const f0=fetchStream; fetchStream=async function(){ const r=await f0.apply(this,arguments);
      return Object.assign({},r,{skips:C.skips}); } }
  })();
  })();`;
}

async function open(name, url, o = {}) {
  const run = ALS.getStore();
  if (run?.dead) throw new Error('прервано');
  const { browserContextId } = await browserCommand(P, 'Target.createBrowserContext', { disposeOnDetach: false });
  const X = { name, ctx: browserContextId, closed: false };
  run?.live.push(X);
  const { targetId } = await browserCommand(P, 'Target.createTarget', { url: 'about:blank', browserContextId, newWindow: true });
  X.targetId = targetId;
  let t = null;
  for (let i = 0; i < 30 && !t; i++) {
    t = (await (await fetch(`http://127.0.0.1:${P}/json/list`)).json()).find((x) => x.id === targetId);
    if (!t) await new Promise((r) => setTimeout(r, 100));
  }
  if (!t) throw new Error('вкладка не появилась в списке CDP');
  const s = new WebSocket(t.webSocketDebuggerUrl);
  await new Promise((r, j) => { s.onopen = r; s.onerror = () => j(new Error('ws не открылся')); });
  let n = 0; const w = new Map();
  s.onmessage = (e) => {
    const m = JSON.parse(e.data); const h = w.get(m.id); if (!h) return; w.delete(m.id);
    if (m.error) h.rej(new Error(h.method + ': ' + m.error.message)); else h.res(m.result);
  };
  s.onclose = () => { X.closed = true; for (const h of w.values()) h.rej(new Error('сокет закрыт')); w.clear(); };
  X.sock = s;
  X.cmd = (method, params = {}) => new Promise((res, rej) => {
    if (X.closed) return rej(new Error('сокет закрыт (' + X.name + ')'));
    const id = ++n; w.set(id, { res, rej, method }); s.send(JSON.stringify({ id, method, params }));
  });
  X.ev = async (expr) => {
    try {
      const m = await X.cmd('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
      return m.result?.value ?? ('ERR ' + (m.exceptionDetails?.exception?.description || m.exceptionDetails?.text || '').slice(0, 160));
    } catch (e) { if (run?.dead) throw e; return 'ERR ' + e.message; }
  };
  await X.cmd('Page.enable');
  await X.cmd('Network.enable');
  // Вкладка видимая и в фокусе, как у живого зрителя: иначе браузер сам ставит фоновое видео на паузу
  await X.cmd('Emulation.setFocusEmulationEnabled', { enabled: true });
  // Небольшое окно: в фоновом браузере картинку рисует процессор, и десяток больших вкладок его занимает целиком
  await X.cmd('Emulation.setDeviceMetricsOverride', { width: 800, height: 500, deviceScaleFactor: 1, mobile: false });
  await X.cmd('Page.addScriptToEvaluateOnNewDocument', { source: bootScript(name, o) });
  if (o.blocked) await block(X, o.blocked);
  await X.cmd('Page.navigate', { url });
  return X;
}
async function disposeX(X) {
  X.closed = true;
  try { X.sock?.close(); } catch {}
  try { await browserCommand(P, 'Target.disposeBrowserContext', { browserContextId: X.ctx }); } catch {}
}
async function closeTab(X) {
  try { await browserCommand(P, 'Target.closeTarget', { targetId: X.targetId }); } catch {}
  X.closed = true;
  try { X.sock?.close(); } catch {}
}

// ---------- сеть, процессор, отладчик ----------
const net = (X, o = {}) => X.cmd('Network.emulateNetworkConditions', { offline: !!o.offline, latency: o.latency || 0,
  downloadThroughput: o.down ?? -1, uploadThroughput: o.up ?? -1 });
async function block(X, urls) {
  try { await X.cmd('Network.setBlockedURLs', { urls }); }
  catch { await X.cmd('Network.setBlockedURLs', { urlPatterns: urls.map((urlPattern) => ({ urlPattern, block: true })) }); }
}
const unblock = (X) => block(X, []);
const cpu = (X, rate) => X.cmd('Emulation.setCPUThrottlingRate', { rate });
const dbgPause = async (X) => { await X.cmd('Debugger.enable'); await X.cmd('Debugger.pause'); };
const dbgResume = async (X) => { await X.cmd('Debugger.resume'); await X.cmd('Debugger.disable'); };
// Обрыв потока комнаты: сначала настоящий offline, если поток им не рвётся - закрыть EventSource
async function dropStream(X) {
  await net(X, { offline: true }); await sleep(600);
  const st = await X.ev('state.room && state.room.es ? state.room.es.readyState : -1');
  if (st === 1) await X.ev('state.room.es.close(); 1');
  return st;
}

// ---------- измерения ----------
async function waitFor(X, expr, ms = 60000) {
  const end = Date.now() + ms;
  while (Date.now() < end) { if ((await X.ev(expr)) === true) return true; await sleep(400); }
  return false;
}
async function J(X, expr) {
  const v = await X.ev(`JSON.stringify(${expr})`);
  try { return JSON.parse(v); } catch { throw new Error(`${X.name}: ${String(v).slice(0, 120)}`); }
}
const SNAP = `JSON.stringify({t:videoEl.currentTime,now:Date.now(),p:videoEl.paused,r:videoEl.playbackRate,ep:state.curEp,rd:videoEl.readyState,en:videoEl.ended})`;
// Δ = макс-мин позиции по всем участникам; позиции приводятся к одному моменту (поправка на время замера)
async function delta(parts) {
  const sn = await Promise.all(parts.map(async (X) => { const v = await X.ev(SNAP); try { return JSON.parse(v); } catch { throw new Error(`${X.name}: ${String(v).slice(0, 100)}`); } }));
  const ref = Math.max(...sn.map((x) => x.now));
  const pos = sn.map((x) => x.t + (x.p ? 0 : (ref - x.now) / 1000 * x.r));
  return { d: Math.max(...pos) - Math.min(...pos), pos, sn, playing: sn.every((x) => !x.p), anyPaused: sn.some((x) => x.p) };
}
async function sampleDelta(parts, seconds, all = false) {
  const ds = []; let paused = 0, n = 0;
  for (let i = 0; i < seconds * 2; i++) {
    const x = await delta(parts); n++;
    if (x.anyPaused) paused++;
    if (all || !x.anyPaused) ds.push(x.d);
    await sleep(500);
  }
  const tail = ds.slice(-6);
  return { ds, n, paused, max: ds.length ? Math.max(...ds) : NaN, tail: tail.length ? Math.max(...tail) : NaN,
    over1: ds.filter((x) => x > 1).length, over15: ds.filter((x) => x > 1.5).length };
}
async function convergeTime(parts, thr = 0.45, limit = 30) {
  const t0 = Date.now(); let first = null, ok = 0;
  while (Date.now() - t0 < limit * 1000) {
    const x = await delta(parts);
    if (!x.anyPaused && x.d < thr) { if (first === null) first = (Date.now() - t0) / 1000; if (++ok >= 3) return first; }
    else { ok = 0; first = null; }
    await sleep(400);
  }
  return null;
}
const waitPlaying = (parts, ms = 60000) => Promise.all(parts.map((X) => waitFor(X, `!!state.room && !videoEl.paused && videoEl.readyState>=3`, ms)));
const samples = (X, since = 0) => J(X, `__inst.s.filter(r=>r[0]>=${since})`);
const evlog = (X, since = 0) => J(X, `__inst.ev.filter(e=>e[0]>=${since})`);
const postlog = (X, since = 0) => J(X, `__postLog.filter(e=>e[0]>=${since})`);
const toasts = (X, since = 0) => J(X, `__toasts.filter(e=>e[0]>=${since})`);
const nk = (log, ...kinds) => log.filter((e) => kinds.includes(e[1])).length;
async function postsOf(parts, since, ...types) {
  let n = 0; const by = {};
  for (const X of parts) { const c = nk(await postlog(X, since), ...types); by[X.name] = c; n += c; }
  return { n, by };
}
function pauseRuns(s, minMs = 250) {
  const runs = []; let st = null;
  for (const r of s) { if (r[1]) { if (st === null) st = r[0]; } else if (st !== null) { runs.push(r[0] - st); st = null; } }
  if (st !== null && s.length) runs.push(s[s.length - 1][0] - st);
  const l = runs.filter((x) => x >= minMs);
  return { n: l.length, longest: l.length ? Math.max(...l) : 0, total: l.reduce((a, b) => a + b, 0), open: st !== null };
}
// Ноль на доли секунды при перезапуске потока (смена качества) - не откат
const rollbacks = (all, thr = 1.5) => { const s = all.filter((r) => r[2] > 0); let n = 0; for (let i = 1; i < s.length; i++) if (s[i][2] - s[i - 1][2] < -thr) n++; return n; };
const reloads = (X) => X.ev('__inst.reload');
const rate = (X) => X.ev('videoEl.playbackRate');
const V = (info, checks) => { const bad = checks.filter((c) => !c[1]).map((c) => c[0]); return { pass: bad.length === 0, info: info + (bad.length ? ` | не так: ${bad.join('; ')}` : '') }; };
const SKIP = (why) => ({ skip: true, info: why });
const setSkips = (X, arr, auto) => X.ev(`state.skips=${JSON.stringify(arr)}; renderSkipMarkers(); if(document.getElementById('chkAutoSkip').checked!==${!!auto}) autoSkipSet(${!!auto}); 1`);
const quietShift = (X, dt) => X.ev(`(()=>{ const t=videoEl.currentTime+(${dt}); state.roomQuietSeekTo=t; state.roomQuietSeekAt=Date.now(); videoEl.currentTime=t; return 1 })()`);
async function tickers(parts, since) { const r = []; for (const X of parts) if (nk(await postlog(X, since), 'tick') > 0) r.push(X.name); return r; }

// Состояние плеера для разбора, если видео не загрузилось
const PLAYER = `JSON.stringify({rs:videoEl.readyState,t:videoEl.currentTime,sk:videoEl.seeking,p:videoEl.paused,src:state.activeSource,ns:(state.streams||[]).length,rb:document.getElementById('routeBadge').textContent,anime:!!state.anime,b:[...Array(videoEl.buffered.length).keys()].map(i=>[videoEl.buffered.start(i),videoEl.buffered.end(i)]),hs:state.hls&&state.hls.streamController&&state.hls.streamController.state,fl:state.loadingFrag&&[state.loadingFrag.sn,state.loadingFrag.stats.loaded],toast:window.__toasts.slice(-3).map(x=>x[1])})`;

// ---------- сцена: A создаёт комнату на аниме 52991 серии 5 с позиции ~300 с, остальные входят по ссылке ----------
async function scene(withNames = ['B'], o = {}) {
  const sc = { o };
  const A = sc.A = await open('A', BASE, o.A || {});
  if (!await waitFor(A, `typeof openAnime==='function' && !!state.me && !!state.data`, 60000)) throw new Error('A: страница не загрузилась');
  await A.ev(`openAnime('${ANIME}','${EP}'); 1`);
  if (!await waitFor(A, `videoEl.readyState >= 3`, 90000)) throw new Error('A: видео не загрузилось за 90 с ' + await A.ev(PLAYER));
  await A.ev(`state.userActAt = Date.now(); videoEl.currentTime = 300; videoEl.play(); 1`);
  await sleep(2000);
  await A.ev(`navigator.clipboard.writeText = async () => {}; roomButton(); 1`);
  if (!await waitFor(A, `!!(state.room && state.room.id)`, 20000)) throw new Error('A: комната не создалась');
  sc.link = await A.ev('roomLink()');
  sc.join = async (name, oo = {}) => {
    const X = sc[name] = await open(name, sc.link, oo);
    if (!oo.noWait && !await waitFor(X, `!!(state.room && videoEl.readyState >= 3 && !videoEl.paused)`, 90000)) throw new Error(name + ': не вошёл и не заиграл за 90 с');
    return X;
  };
  sc.all = () => ['A', 'B', 'C'].map((k) => sc[k]).filter((x) => x && !x.closed);
  for (const nm of withNames) await sc.join(nm, o[nm] || {});
  await sleep(o.settle ?? 4000);
  return sc;
}
const dur = (A) => A.ev('videoEl.duration');

// ---------- кейсы ----------
const CASES = {};
const def = (n, name, fn, opt = {}) => { CASES[n] = { n, name, fn, t: opt.t || CASE_TIMEOUT }; };

// --- Вход, выход, переподключение ---
def(1, 'вход B посреди серии', async () => {
  const sc = await scene(['C']); const { A, C } = sc;
  const t0 = Date.now(); const B = await sc.join('B', { noWait: true });
  if (!await waitFor(B, `!!state.room && videoEl.readyState>=3`, 90000)) throw new Error('B не загрузился');
  const tc = Number(await B.ev('window.__canplayAt||0')) || Date.now(); const load = tc - t0;
  // Комната ждёт не canplay, а запас буфера 5 с у B (roomReadyEnough), пауза остальных меряется от него
  await waitFor(B, `roomReadyEnough()`, 30000); const ready = Date.now() - t0;
  await sleep(Math.max(0, tc + 5000 - Date.now()));
  const d = await delta([A, B, C]);
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0));
  return V(`Δ ${fx(d.d)} с через 5 с после canplay B; загрузка B ${sec(load)} с, запас 5 с к ${sec(ready)} с; пауза A ${sec(pa.longest)} с, C ${sec(pc.longest)} с`,
    [['Δ<1', d.d < 1], ['пауза A<=готовность B+1', pa.longest <= ready + 1000], ['пауза C<=готовность B+1', pc.longest <= ready + 1000]]);
});
def(2, 'вход B в опенинге с автопропуском у B', async () => {
  const OP = [{ type: 'op', start: 100, end: 190 }];
  const sc = await scene(['C'], { A: {}, C: {} }); const { A, C } = sc;
  await setSkips(A, OP, false); await setSkips(C, OP, false);
  await A.ev('state.userActAt = Date.now(); videoEl.currentTime = 120; 1'); await sleep(5000);
  const t0 = Date.now();
  const B = await sc.join('B', { autoSkip: true, skips: OP });
  await sleep(8000);
  const pb = await postsOf([B], t0, 'seek'), dd = await delta([A, B, C]);
  const sa = nk(await evlog(A, t0), 'seeking'), scn = nk(await evlog(C, t0), 'seeking');
  const ta = (await A.ev('videoEl.currentTime'));
  return V(`seek от B: ${pb.n}; seeking у A ${sa}, C ${scn}; A на ${fx(ta, 0)} с (опенинг 100-190); Δ ${fx(dd.d)} с`,
    [['seek от B=0', pb.n === 0], ['A не перемотан за опенинг', ta < 170], ['C не перемотан за опенинг', Number(dd.pos[2]) < 170], ['Δ<1.5', dd.d < 1.5]]);
});
def(3, 'хозяин входит в аниме с историей', async () => {
  const sc = await scene([], { settle: 1000 }); const { A } = sc;
  await A.ev('state.userActAt = Date.now(); videoEl.currentTime = 400; 1'); await sleep(1500);
  // Пока кусок на 400 с грузится, плеер стоит сам (ждёт запас), и pause() ничего не меняет - ждём, пока заиграет
  await waitFor(A, `!videoEl.paused && videoEl.readyState >= 3`, 30000);
  await A.ev('videoEl.pause(); 1'); await sleep(2500);
  await A.ev(`apiFetch('/data/progress',{method:'POST',body:JSON.stringify({id:'${ANIME}',title:'t',poster:'',ep:'${EP}',time:50,duration:1440,source:'x',mark_watched:false})}).then(()=>1)`);
  const idA = await A.ev('roomMemberId()'), link = sc.link;
  await closeTab(A); await sleep(500);
  const A2 = await open('A', link, { member: idA }); sc.A = A2;
  const ok = await waitFor(A2, `!!state.room && videoEl.readyState>=3`, 90000);
  await sleep(3000);
  const t = Number(await A2.ev('videoEl.currentTime'));
  return V(`позиция хозяина после входа ${fx(t, 1)} с (комната 400, история 50)`, [['загрузился', ok], ['позиция комнаты, не истории', Math.abs(t - 400) < 4]]);
});
def(4, 'F5 у B во время просмотра', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  const t0 = Date.now(); await B.cmd('Page.reload'); await sleep(2000);
  const ok = await waitFor(B, `!!(state.room && videoEl.readyState>=3 && !videoEl.paused)`, 90000);
  const load = Date.now() - t0; await sleep(6000);
  const d = await delta([A, B, C]);
  const ta = (await toasts(A, t0)).filter((e) => /вышел/.test(e[1])).length, tc = (await toasts(C, t0)).filter((e) => /вышел/.test(e[1])).length;
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0));
  return V(`Δ ${fx(d.d)} с через 6 с; загрузка B ${sec(load)} с; тосты "вышел" A ${ta}, C ${tc}; пауза A ${sec(pa.longest)} с, C ${sec(pc.longest)} с`,
    [['B заиграл', ok], ['Δ<1', d.d < 1], ['нет тоста "вышел"', ta + tc === 0], ['пауза A<=загрузка', pa.longest <= load], ['пауза C<=загрузка', pc.longest <= load]]);
});
def(5, 'закрытие вкладки B', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  const t0 = Date.now(); await closeTab(B); await sleep(26000);
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0));
  const bar = await A.ev(`document.getElementById('roomBar').innerText.replace(/\\s+/g,' ')`);
  const d = await delta([A, C]);
  return V(`пауза A ${sec(pa.longest)} с${pa.open ? ' (не снята)' : ''}, C ${sec(pc.longest)} с${pc.open ? ' (не снята)' : ''}; полоса A: ${bar}; Δ ${fx(d.d)} с`,
    [['пауза A<=6', pa.longest <= 6000], ['пауза C<=6', pc.longest <= 6000], ['нет "Ждём"', !/Ждём/.test(bar)], ['A и C играют', d.playing]]);
}, { t: 150000 });
def(6, 'кнопка "Выйти" у B', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  const t0 = Date.now(); await B.ev('leaveRoom(); 1'); await sleep(10000);
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0));
  const d = await delta([A, C]);
  return V(`паузы A ${pa.n}, C ${pc.n}; Δ A-C ${fx(d.d)} с`, [['A без пауз', pa.n === 0], ['C без пауз', pc.n === 0], ['A и C играют', d.playing]]);
});
async function hostCycle(sc, back) {
  const { A, B, C } = sc; const idA = await A.ev('roomMemberId()'), idB = await B.ev('roomMemberId()');
  await closeTab(A); const tc = Date.now(); await sleep(14000);
  const rest = [B, C]; const r = { idA, idB };
  r.leaders = await Promise.all(rest.map((X) => X.ev('roomLeaderId()')));
  r.tk1 = await tickers(rest, tc + 8000); r.d1 = (await delta(rest)).d;
  if (back) {
    const A2 = await open('A', sc.link, { member: idA }); sc.A = A2;
    r.ok = await waitFor(A2, `!!(state.room && videoEl.readyState>=3 && !videoEl.paused)`, 90000);
    const tb = Date.now(); await sleep(14000);
    const all = [A2, B, C];
    r.leaders2 = await Promise.all(all.map((X) => X.ev('roomLeaderId()')));
    r.tk2 = await tickers(all, tb + 8000); r.d2 = (await delta(all)).d;
  }
  return r;
}
def(8, 'хозяин закрыл вкладку и вернулся', async () => {
  const sc = await scene(['B', 'C']); const r = await hostCycle(sc, true);
  return V(`после ухода ведущие ${r.leaders.map((x) => x === r.idB ? 'B' : x === r.idA ? 'A' : x).join('/')}, tick от ${r.tk1.join(',') || '-'}; после возврата ведущие ${r.leaders2.map((x) => x === r.idA ? 'A' : '?').join('/')}, tick от ${r.tk2.join(',') || '-'}; Δ ${fx(r.d1)}/${fx(r.d2)} с`,
    [['ведущие B и C совпали', r.leaders[0] === r.leaders[1] && !!r.leaders[0]], ['ведущий сменился с A', r.leaders[0] !== r.idA], ['один tick после ухода', r.tk1.length === 1],
      ['A вернулся', r.ok], ['ведущий снова A', r.leaders2.every((x) => x === r.idA)], ['один tick после возврата', r.tk2.length === 1 && r.tk2[0] === 'A']]);
}, { t: 220000 });
def(11, '?room= несуществующий', async () => {
  // Каждый раз новый id: комнату, пересозданную прошлым прогоном, сервер хранит 6 ч
  const X = await open('A', BASE + '?room=zz' + Date.now().toString(36), {});
  await sleep(10000);
  const r = await J(X, `({toasts: __toasts.map(e=>e[1]), spinnerHidden: document.getElementById('cpSpinner').classList.contains('hidden'), data: !!state.data, bar: document.getElementById('roomBar').innerText.replace(/\\s+/g,' ')})`);
  return V(`тосты: ${r.toasts.join(' / ') || '-'}; полоса: ${r.bar || '-'}; спиннер скрыт: ${r.spinnerHidden}`,
    [['есть сообщение', r.toasts.length > 0], ['спиннер скрыт', r.spinnerHidden], ['страница загрузилась', r.data]]);
});

// --- Управление плеером ---
def(13, 'пауза A', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  const t0 = Date.now(); await A.ev('videoEl.pause(); 1'); const lat = {};
  await Promise.all([B, C].map(async (X) => { while (Date.now() - t0 < 6000) { if ((await X.ev('videoEl.paused')) === true) { lat[X.name] = Date.now() - t0; return; } await sleep(50); } }));
  await sleep(2500); const d = await delta([A, B, C]);
  return V(`пауза у B за ${lat.B ? sec(lat.B) : 'нет'} с, у C за ${lat.C ? sec(lat.C) : 'нет'} с; Δ позиции ${fx(d.d)} с`,
    [['B<1.5', lat.B < 1500], ['C<1.5', lat.C < 1500], ['Δ<1', d.d < 1]]);
});
def(14, 'play после паузы у B', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await B.ev('videoEl.pause(); 1'); await sleep(3500);
  const pausedAll = (await A.ev('videoEl.paused')) === true && (await C.ev('videoEl.paused')) === true;
  const t0 = Date.now(); await B.ev('videoEl.play(); 1'); const lat = {};
  await Promise.all([A, C].map(async (X) => { while (Date.now() - t0 < 8000) { if ((await X.ev('videoEl.paused')) === false) { lat[X.name] = Date.now() - t0; return; } await sleep(50); } }));
  await sleep(Math.max(0, t0 + 5000 - Date.now())); const d = await delta([A, B, C]);
  return V(`A и C стояли: ${pausedAll}; старт A за ${lat.A ? sec(lat.A) : 'нет'} с, C за ${lat.C ? sec(lat.C) : 'нет'} с; Δ через 5 с ${fx(d.d)} с`,
    [['A и C встали', pausedAll], ['A стартовал', !!lat.A], ['C стартовал', !!lat.C], ['Δ<1.5', d.d < 1.5]]);
});
def(15, 'перемотка A на 5 мин вне буфера при 1 Мбит/с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  for (const X of sc.all()) await net(X, { down: 125000 });
  await sleep(2000);
  const t0 = Date.now(); const target = Number(await A.ev('videoEl.currentTime')) + 300;
  await A.ev(`state.userActAt = Date.now(); videoEl.currentTime = ${target}; 1`);
  await sleep(15000); const d = await delta([A, B, C]);
  const rb = [];
  for (const X of sc.all()) rb.push(rollbacks(await samples(X, t0 + 1500), 5));
  const ta = Number(await A.ev('videoEl.currentTime'));
  return V(`Δ через 15 с ${fx(d.d)} с; A на ${fx(ta, 0)} (цель ${fx(target, 0)}); откаты ${rb.join('/')}; играют: ${d.playing}`,
    [['нет отката', rb.every((x) => x === 0) && ta > target - 2], ['Δ<1.5', d.d < 1.5]]);
}, { t: 150000 });
def(16, 'перемотка в буфер', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await A.ev('state.userActAt = Date.now(); videoEl.currentTime += 20; 1'); await sleep(3000); const d = await delta([A, B, C]);
  return V(`Δ через 3 с ${fx(d.d)} с`, [['Δ<1', d.d < 1]]);
});
def(17, 'перемотка назад в начало', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const r0 = [];
  for (const X of sc.all()) r0.push(Number(await reloads(X)));
  await A.ev('state.userActAt = Date.now(); videoEl.currentTime = 0; 1'); await sleep(3000); const d = await delta([A, B, C]);
  const r1 = []; for (const X of sc.all()) r1.push(Number(await reloads(X)));
  const rl = r1.map((x, i) => x - r0[i]);
  return V(`Δ через 3 с ${fx(d.d)} с; перезагрузок потока ${rl.join('/')}; позиции ${d.pos.map((p) => fx(p, 1)).join('/')}`,
    [['Δ<1', d.d < 1], ['без перезагрузки', rl.every((x) => x === 0)]]);
});
def(18, '10 быстрых перемоток стрелками у A', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  const keys = ['ArrowRight', 'ArrowRight', 'ArrowRight', 'ArrowLeft', 'ArrowRight', 'ArrowRight', 'ArrowLeft', 'ArrowRight', 'ArrowRight', 'ArrowLeft'];
  for (const k of keys) { await A.ev(`document.dispatchEvent(new KeyboardEvent('keydown',{key:'${k}',bubbles:true})); 1`); await sleep(120); }
  const tEnd = Date.now(), pEnd = Number(await A.ev('videoEl.currentTime'));
  await sleep(10000);
  const d = await delta([A, B, C]); const exp = pEnd + (Date.now() - tEnd) / 1000;
  const off = d.pos.map((p) => p - exp);
  return V(`итог A после клавиш ${fx(pEnd, 1)} с, ожидаемо сейчас ${fx(exp, 1)}; отклонения ${off.map((x) => fx(x, 1)).join('/')} с; Δ ${fx(d.d)} с`,
    [['все ±1.5 от последней позиции', off.every((x) => Math.abs(x) <= 1.5)], ['Δ<1', d.d < 1]]);
});
def(19, 'пауза + далёкая перемотка + play у B', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await B.ev('videoEl.pause(); 1'); await sleep(600); await B.ev('state.userActAt = Date.now(); videoEl.currentTime += 120; 1'); await sleep(600); await B.ev('videoEl.play(); 1');
  await sleep(10000); const d = await delta([A, B, C]);
  return V(`Δ через 10 с ${fx(d.d)} с; играют: ${d.playing}`, [['Δ<1.5', d.d < 1.5], ['все играют', d.playing]]);
});
def(20, 'скорость 1.5x у B и возврат 1x у A', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await B.ev('videoEl.playbackRate = 1.5; 1'); await sleep(7000);
  const r1 = await Promise.all(sc.all().map(rate)); const d1 = await delta([A, B, C]);
  await A.ev('videoEl.playbackRate = 1; 1'); await sleep(7000);
  const r2 = await Promise.all(sc.all().map(rate)); const d2 = await delta([A, B, C]);
  return V(`1.5x: скорости ${r1.map((x) => fx(x, 2)).join('/')}, Δ ${fx(d1.d)} с; назад: ${r2.map((x) => fx(x, 2)).join('/')}, Δ ${fx(d2.d)} с`,
    [['у всех ~1.5x', r1.every((x) => Math.abs(x - 1.5) < 0.13)], ['Δ<1 при 1.5x', d1.d < 1], ['у всех ~1x', r2.every((x) => Math.abs(x - 1) < 0.09)]]);
});
def(22, 'автоплей запрещён: без звука, звук после клика', async () => {
  const sc = await scene(['B'], { B: { unmuted: true, noWait: true } }); const { B } = sc;
  await waitFor(B, `!!state.room && videoEl.readyState>=3`, 90000);
  // Комната пускает B, когда у него набран запас 5 с: ждём старта, а не фиксированные 5 с
  await waitFor(B, `!videoEl.paused`, 20000); await sleep(1000);
  const s0 = await J(B, `({muted: videoEl.muted, paused: videoEl.paused, auto: !!state.autoMuted})`);
  if (!s0.muted && !s0.paused) return SKIP('браузер разрешает автоплей со звуком (политика автоплея не включена) - условие кейса не воспроизводится');
  await B.cmd('Input.dispatchMouseEvent', { type: 'mousePressed', x: 200, y: 200, button: 'left', clickCount: 1 });
  await B.cmd('Input.dispatchMouseEvent', { type: 'mouseReleased', x: 200, y: 200, button: 'left', clickCount: 1 });
  await sleep(1000);
  const s1 = await J(B, `({muted: videoEl.muted, paused: videoEl.paused})`);
  return V(`до клика: muted ${s0.muted}, на паузе ${s0.paused}, autoMuted ${s0.auto}; после клика: muted ${s1.muted}`,
    [['играет без звука', s0.muted && !s0.paused], ['звук после клика', !s1.muted]]);
});
def(23, 'клик по шкале одновременно у A и B', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await Promise.all([A.ev('state.userActAt = Date.now(); videoEl.currentTime = 500; 1'), B.ev('state.userActAt = Date.now(); videoEl.currentTime = 700; 1')]);
  await sleep(10000); const d = await delta([A, B, C]); const ps = await postsOf(sc.all(), t0, 'seek');
  return V(`Δ через 10 с ${fx(d.d)} с, позиции ${d.pos.map((p) => fx(p, 0)).join('/')}; POST seek ${ps.n}`,
    [['итог одинаков (Δ<1.5)', d.d < 1.5], ['нет петли seek (<=4)', ps.n <= 4]]);
});
def(24, 'эхо: нет POST от исполнителя команды комнаты', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await A.ev('videoEl.pause(); 1'); await sleep(3000); await A.ev('videoEl.play(); 1'); await sleep(3000);
  await A.ev('state.userActAt = Date.now(); videoEl.currentTime += 30; 1'); await sleep(3500);
  await A.ev('videoEl.playbackRate = 1.25; 1'); await sleep(3000); await A.ev('videoEl.playbackRate = 1; 1'); await sleep(3000);
  const ps = await postsOf([B, C], t0, 'seek', 'pause', 'play', 'rate');
  const types = {}; for (const X of [B, C]) for (const e of await postlog(X, t0)) types[e[1]] = (types[e[1]] || 0) + 1;
  return V(`POST seek/pause/play/rate от B и C за ~16 с: ${ps.n} (B ${ps.by.B}, C ${ps.by.C}); все POST B+C: ${JSON.stringify(types)}`, [['нет эха', ps.n === 0]]);
});

// --- Сеть ---
def(25, 'задержка B 300 и 700 мс', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await net(B, { latency: 300 }); await sleep(8000); const s1 = await sampleDelta([A, B, C], 15);
  await net(B, { latency: 700 }); await sleep(8000); const s2 = await sampleDelta([A, B, C], 15);
  return V(`300 мс: макс Δ ${fx(s1.max)} с (точек ${s1.ds.length}); 700 мс: макс Δ ${fx(s2.max)} с (точек ${s2.ds.length})`, [['300: Δ<1', s1.max < 1], ['700: Δ<1.5', s2.max < 1.5]]);
}, { t: 150000 });
def(26, 'джиттер и потери у B', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  while (Date.now() - t0 < 30000) {
    const loss = Math.random() < 0.08;
    await net(B, { latency: Math.floor(Math.random() * 1500), offline: loss }); await sleep(loss ? 400 : 500 + Math.random() * 500);
  }
  await net(B, {}); await sleep(1500);
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0));
  return V(`пауз за 30 с: A ${pa.n} (самая долгая ${sec(pa.longest)} с), C ${pc.n} (${sec(pc.longest)} с)`, [['A без флапа (<=2)', pa.n <= 2], ['C без флапа (<=2)', pc.n <= 2]]);
}, { t: 150000 });
def(27, 'скорость B 0,5 Мбит/с: B буферит, остальные ждут', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await net(B, { down: 62500 }); await sleep(1500);
  const t0 = Date.now(); await A.ev('state.userActAt = Date.now(); videoEl.currentTime += 300; 1'); await sleep(25000);
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0));
  const bBuf = await B.ev('!!state.room.buffering || videoEl.readyState<3');
  await net(B, {});
  const conv = await convergeTime([A, B, C], 1.5, 60); const d = await delta([A, B, C]);
  return V(`за 25 с на 0,5 Мбит/с: A ждал ${sec(pa.total)} с, C ${sec(pc.total)} с, B буферил: ${bBuf}; после снятия сошлись за ${conv === null ? 'нет' : fx(conv, 1) + ' с'}, играют: ${d.playing}`,
    [['сошлись', conv !== null], ['все играют', d.playing]]);
}, { t: 170000 });
def(28, 'offline B 3, 10, 30 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const out = []; const checks = [];
  for (const secs of [3, 10, 30]) {
    const r0 = Number(await reloads(B));
    await net(B, { offline: true }); await sleep(secs * 1000); await net(B, {});
    await sleep(10000); const d = await delta([A, B, C]); const rl = Number(await reloads(B)) - r0;
    out.push(`${secs} с: Δ через 10 с ${fx(d.d)}, перезагрузок ${rl}, играют ${d.playing}`);
    checks.push([`${secs} с: Δ<1.5`, d.d < 1.5]);
    if (secs === 3) checks.push(['3 с: без перезагрузки', rl === 0]);
    await convergeTime([A, B, C], 1.5, 25);
  }
  return V(out.join('; '), checks);
}, { t: 200000 });
def(29, 'offline ведущего A 10 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await net(A, { offline: true }); await sleep(10000); await net(A, {}); const t1 = Date.now();
  await sleep(15000); const d = await delta([A, B, C]);
  const rb = [await rollbacks(await samples(B, t0), 1.5), await rollbacks(await samples(C, t0), 1.5)];
  return V(`через 15 с после возврата Δ ${fx(d.d)} с; играют ${d.playing}; откаты B/C ${rb.join('/')}`,
    [['B и C не залипли', d.playing], ['A не откатил остальных', rb[0] === 0 && rb[1] === 0], ['Δ<1.5', d.d < 1.5]]);
});
def(30, 'блок /room/*/event у B на 20 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await block(B, ['*/room/*/event*']); await sleep(20000); await unblock(B);
  await sleep(10000); const d = await delta([A, B, C]);
  return V(`через 10 с после снятия Δ ${fx(d.d)} с; играют ${d.playing}`, [['Δ<1.5', d.d < 1.5], ['все играют', d.playing]]);
});
def(31, 'блок /room/*/stream у B: переподключение', async () => {
  const sc = await scene(['B', 'C']); const { A, B } = sc; const idB = await B.ev('roomMemberId()');
  const t0 = Date.now(); await block(B, ['*/room/*/stream*']); const was = await dropStream(B); await net(B, {});
  await sleep(8000); await unblock(B);
  let tBack = null;
  while (Date.now() - t0 < 60000) {
    const ok = await B.ev(`!!state.room && state.room.es && state.room.es.readyState===1 && state.room.lastMsg>${t0 + 1000}`);
    const inA = await A.ev(`(state.room.members||[]).some(m=>m.id==='${idB}')`);
    if (ok === true && inA === true) { tBack = Date.now() - t0; break; }
    await sleep(400);
  }
  return V(`поток до обрыва readyState ${was}; переподключился за ${tBack === null ? 'нет' : sec(tBack) + ' с'}`, [['переподключение <=25 с', tBack !== null && tBack <= 25000]]);
}, { t: 150000 });
def(32, 'блок /watch/stream у B при входе', async () => {
  const sc = await scene(['C']); const { A, C } = sc; const t0 = Date.now();
  const B = await sc.join('B', { blocked: ['*/watch/stream*'], noWait: true });
  await sleep(25000);
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0)); const d = await delta([A, C]);
  const badge = await B.ev(`document.getElementById('routeBadge').innerText`);
  return V(`B: "${badge}"; пауза A ${sec(pa.longest)} с${pa.open ? ' (не снята)' : ''}, C ${sec(pc.longest)} с${pc.open ? ' (не снята)' : ''}; A и C играют ${d.playing}`,
    [['A играет', !pa.open], ['C играет', !pc.open], ['пауза не вечная (<=15 с)', pa.longest <= 15000 && pc.longest <= 15000]]);
});
def(33, 'блок фрагментов HLS у B на 5 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  const r0 = Number(await reloads(B));
  await block(B, ['*/api/proxy*', '*.ts']); await A.ev('state.userActAt = Date.now(); videoEl.currentTime += 300; 1'); await sleep(5000); await unblock(B);
  const conv = await convergeTime([A, B, C], 1.5, 40); const rl = Number(await reloads(B)) - r0;
  const ps = await postsOf([B], t0 + 500, 'seek');
  return V(`сошлись за ${conv === null ? 'нет' : fx(conv, 1) + ' с'}; перезапусков потока у B ${rl}; POST seek от B ${ps.n}`, [['B вернулся в синхрон', conv !== null], ['нет seek от B в комнату', ps.n === 0]]);
}, { t: 150000 });

// --- Производительность ---
def(35, 'CPU x4, x6, x20 у B', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const out = [], checks = [];
  for (const k of [4, 6]) {
    await cpu(B, k); await sleep(5000); const s = await sampleDelta([A, B, C], 12);
    out.push(`x${k}: макс Δ ${fx(s.max)} с`); checks.push([`x${k}: Δ<1.5`, s.max < 1.5]);
  }
  const t0 = Date.now(); await cpu(B, 20); await sleep(20000);
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0));
  await cpu(B, 1); await sleep(15000); const d = await delta([A, B, C]);
  out.push(`x20: самая долгая пауза A ${sec(pa.longest)} с, C ${sec(pc.longest)} с; через 15 с после снятия играют ${d.playing}, Δ ${fx(d.d)}`);
  checks.push(['x20: потом все играют', d.playing]);
  return V(out.join('; '), checks);
}, { t: 170000 });
def(36, 'Debugger.pause у B на 3, 8, 20 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const out = [], checks = [];
  for (const secs of [3, 8, 20]) {
    let waited = false; const t0 = Date.now(); await dbgPause(B);
    while (Date.now() - t0 < secs * 1000) { const bar = await A.ev(`document.getElementById('roomBar').innerText`); if (/Ждём/.test(String(bar))) waited = true; await sleep(500); }
    await dbgResume(B); await sleep(10000); const d = await delta([A, B, C]);
    out.push(`${secs} с: "Ждём B" ${waited ? 'да' : 'нет'}, Δ через 10 с ${fx(d.d)}, играют ${d.playing}`);
    if (secs >= 8) checks.push([`${secs} с: A ждёт B`, waited]);
    checks.push([`${secs} с: Δ<1.5`, d.d < 1.5]);
    await convergeTime([A, B, C], 1.5, 20);
  }
  return V(out.join('; '), checks);
}, { t: 220000 });
def(37, 'Debugger.pause у B 8 с и закрытие A до resume', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await dbgPause(B); await sleep(4000); await closeTab(A); await sleep(4500); await dbgResume(B);
  await sleep(30000); const d = await delta([B, C]);
  const st = await J(C, `({paused: videoEl.paused, bar: document.getElementById('roomBar').innerText.replace(/\\s+/g,' ')})`);
  return V(`через 30 с после resume: B и C играют ${d.playing}, Δ ${fx(d.d)} с; полоса C: ${st.bar}`, [['нет вечной паузы', d.playing], ['Δ<1.5', d.d < 1.5]]);
}, { t: 170000 });
def(38, 'Debugger.pause у A (ведущего) 10 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await dbgPause(A); await sleep(10000); await dbgResume(A); const t1 = Date.now();
  await sleep(15000); const d = await delta([A, B, C]);
  const leaders = await Promise.all(sc.all().map((X) => X.ev('roomLeaderId()'))); const tk = await tickers(sc.all(), t1 + 6000);
  return V(`через 15 с Δ ${fx(d.d)} с; играют ${d.playing}; ведущие ${new Set(leaders).size} разных; tick от ${tk.join(',') || '-'}`,
    [['B и C не залипли', d.playing], ['Δ<1.5', d.d < 1.5], ['ведущий один', new Set(leaders).size === 1 && tk.length <= 1]]);
}, { t: 150000 });
def(41, 'постоянные waiting у B: паузы у остальных за минуту', async () => {
  const X_MAX = 6; const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await net(B, { down: 100000 }); await sleep(1000);
  const t0 = Date.now(); await A.ev('state.userActAt = Date.now(); videoEl.currentTime += 300; 1'); await sleep(60000);
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0)); const wb = nk(await evlog(B, t0), 'waiting');
  return V(`за 60 с: waiting у B ${wb}; пауз A ${pa.n} (на паузе ${sec(pa.total)} с), C ${pc.n} (${sec(pc.total)} с); допуск X=${X_MAX}`,
    [['пауз A <= X', pa.n <= X_MAX], ['пауз C <= X', pc.n <= X_MAX]]);
}, { t: 170000 });

// --- Источники и серии ---
const sameEp = async (parts) => (await Promise.all(parts.map((X) => J(X, `({ep: state.curEp, src: state.activeSource, voice: String(roomCurrentVoice())})`))));
def(42, 'A меняет серию', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await A.ev('stepEpisode(1); 1');
  const ok = await Promise.all(sc.all().map((X) => waitFor(X, `state.curEp==='${Number(EP) + 1}' && !!state.room && !videoEl.paused && videoEl.readyState>=3`, 90000)));
  const tAll = Date.now() - t0; await sleep(10000); const d = await delta([A, B, C]);
  return V(`все на серии ${Number(EP) + 1}: ${ok.every(Boolean)} за ${sec(tAll)} с; Δ через 10 с ${fx(d.d)} с`, [['все на новой серии', ok.every(Boolean)], ['Δ<1.5', d.d < 1.5]]);
}, { t: 160000 });
def(43, 'A меняет озвучку', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  const before = (await sameEp([A]))[0]; const pos0 = Number(await A.ev('videoEl.currentTime')); const t0 = Date.now();
  const pick = await A.ev(`(()=>{ const cur=(state.autoVoiceTitle||'').toLowerCase(); const v=getAvailableVoices().find(x=>x.type==='voice'&&x.title.toLowerCase()!==cur&&!/crunchyroll/i.test(x.title)); if(!v) return ''; selectVoice(v.key,v.title); return v.title })()`);
  if (!pick || String(pick).startsWith('ERR')) return SKIP('нет второй озвучки у аниме 52991 серии 5');
  await sleep(4000); await Promise.all(sc.all().map((X) => waitFor(X, `!videoEl.paused && videoEl.readyState>=3`, 90000)));
  await sleep(10000);
  const after = await sameEp(sc.all()); const d = await delta([A, B, C]); const el = (Date.now() - t0) / 1000;
  const same = after.every((x) => x.voice === after[0].voice && x.src === after[0].src); const ps = await postsOf(sc.all(), t0, 'source');
  const a = d.pos[0];
  return V(`озвучка "${pick}": ${before.voice} -> ${after.map((x) => x.voice).join('/')}; позиция A ${fx(pos0, 0)} -> ${fx(a, 0)} за ${fx(el, 0)} с; Δ ${fx(d.d)} с; POST source ${ps.n}`,
    [['все сменили одинаково', same && after[0].voice !== before.voice], ['позиция в пределах ±1 с от хода времени', a >= pos0 - 1 && a <= pos0 + el + 1], ['Δ<1.5', d.d < 1.5], ['source <=1', ps.n <= 1]]);
}, { t: 170000 });
def(45, 'все источники у A упали при смене серии', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await block(A, ['*/watch/stream*']); await A.ev(`playEpisode('7'); 1`); await sleep(30000);
  const st = await Promise.all([B, C].map((X) => J(X, `({paused: videoEl.paused, ep: state.curEp, buf: !!state.room.buffering, note: state.room.waitNote || ''})`)));
  const bar = await A.ev(`document.getElementById('routeBadge').innerText`);
  return V(`через 30 с: A "${bar}"; B на паузе ${st[0].paused} (серия ${st[0].ep}, ждёт ${st[0].buf}); C на паузе ${st[1].paused} (серия ${st[1].ep}, ждёт ${st[1].buf})`,
    [['B не стоит', !st[0].paused], ['C не стоит', !st[1].paused]]);
}, { t: 150000 });
def(46, 'A и B жмут "следующая серия" с разницей 100 мс', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const out = [], checks = [];
  const orders = [[A, B], [B, A]];
  for (let i = 0; i < 2; i++) {
    const [first, second] = orders[i];
    await Promise.all([first.ev('stepEpisode(1); 1'), sleep(100).then(() => second.ev('stepEpisode(1); 1'))]);
    await sleep(8000); await Promise.all(sc.all().map((X) => waitFor(X, `!!state.room && !videoEl.paused && videoEl.readyState>=3`, 60000))); await sleep(5000);
    const r = await sameEp(sc.all()); const same = r.every((x) => x.ep === r[0].ep && x.src === r[0].src && x.voice === r[0].voice);
    out.push(`${first.name}+100мс ${second.name}: серии ${r.map((x) => x.ep).join('/')}, src ${r.map((x) => x.src).join('/')}`); checks.push([`${first.name}->${second.name}: одна серия и src`, same]);
  }
  return V(out.join('; '), checks);
}, { t: 220000 });
def(48, 'смена качества у B не влияет на других', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  const n = Number(await B.ev(`document.getElementById('selQuality').options.length`));
  if (!(n >= 2)) return SKIP('у источника одно качество (selQuality: ' + n + ' вариант) - переключать нечего');
  const t0 = Date.now(); const r0 = Number(await reloads(A)) + Number(await reloads(C));
  await B.ev(`(()=>{ const s=document.getElementById('selQuality'); s.value=String((Number(s.value)+1)%s.options.length); onQualityChange(); return 1 })()`);
  await sleep(15000); const d = await delta([A, B, C]);
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0)); const rl = Number(await reloads(A)) + Number(await reloads(C)) - r0;
  const sk = nk(await evlog(A, t0), 'seeking') + nk(await evlog(C, t0), 'seeking');
  return V(`качеств ${n}; паузы A ${pa.n}, C ${pc.n}; seeking A+C ${sk}; перезапусков потока A+C ${rl}; Δ ${fx(d.d)} с`,
    [['у A и C нет пауз', pa.n + pc.n === 0], ['нет seek', sk === 0], ['нет перезапуска', rl === 0], ['Δ<1.5', d.d < 1.5]]);
});
def(51, 'B уходит на другую страницу (park) и возвращается', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await B.ev(`showTab('home'); 1`); await sleep(10000);
  const ps = await postsOf([B], t0, 'pause', 'play', 'seek', 'rate'); const bp = await B.ev('videoEl.paused');
  const pa = pauseRuns(await samples(A, t0)); const t1 = Date.now();
  await B.ev(`openAnime(state.anime.id, state.curEp); 1`); await sleep(6000);
  const d = await delta([A, B, C]);
  return V(`пока B на другой странице: POST pause/play/seek/rate ${ps.n}, видео B на паузе ${bp}, пауз у A ${pa.n}; после возврата через 6 с Δ ${fx(d.d)} с, играют ${d.playing}`,
    [['B не шлёт события', ps.n === 0], ['после возврата Δ<1', d.d < 1]]);
});

// --- Ведущий ---
def(53, 'A ушёл: ведущий B', async () => {
  const sc = await scene(['B', 'C']); const r = await hostCycle(sc, false);
  return V(`ведущие у B/C ${r.leaders.map((x) => x === r.idB ? 'B' : x === r.idA ? 'A' : '?').join('/')}; tick от ${r.tk1.join(',') || '-'}; Δ ${fx(r.d1)} с`,
    [['ведущие совпали', r.leaders[0] === r.leaders[1]], ['ровно один источник tick', r.tk1.length === 1], ['Δ<1', r.d1 < 1]]);
}, { t: 150000 });
def(54, 'A вернулся: нет двух ведущих', async () => {
  const sc = await scene(['B', 'C']); const r = await hostCycle(sc, true);
  return V(`после возврата ведущие ${r.leaders2.map((x) => x === r.idA ? 'A' : x === r.idB ? 'B' : '?').join('/')}; tick от ${r.tk2.join(',') || '-'}; Δ ${fx(r.d2)} с`,
    [['A вернулся', r.ok], ['ведущий у всех один', new Set(r.leaders2).size === 1], ['один источник tick', r.tk2.length === 1], ['Δ<1', r.d2 < 1]]);
}, { t: 220000 });
def(57, 'B отстал на 2 с без события', async () => {
  const sc = await scene(['B']); const { A, B } = sc;
  await quietShift(B, -2); const conv = await convergeTime([A, B], 0.4, 15);
  return V(`возврат в ±0,4 с за ${conv === null ? 'нет (за 15 с)' : fx(conv, 1) + ' с'}`, [['<=4 с', conv !== null && conv <= 4]]);
});
def(58, 'B отстал на 0,3 и 0,6 с: подгонка скоростью', async () => {
  const sc = await scene(['B']); const { A, B } = sc; const out = [], checks = [];
  for (const dt of [0.3, 0.6]) {
    const ts = Date.now(); await quietShift(B, -dt); const t0 = ts + 600; await sleep(12000);
    const log = await evlog(B, t0); const seeks = nk(log, 'seeking'), rates = nk(log, 'ratechange'); const d = await delta([A, B]);
    const when = log.filter((e) => e[1] === 'seeking').map((e) => `+${sec(e[0] - ts)}с`).join(',');
    out.push(`-${dt} с: перемоток ${seeks}${when ? ' (' + when + ')' : ''}, смен скорости ${rates}, Δ потом ${fx(d.d)} с`);
    checks.push([`-${dt}: перемоток 0`, seeks === 0]); checks.push([`-${dt}: Δ<0.45`, d.d < 0.45]);
  }
  return V(out.join('; '), checks);
}, { t: 150000 });

// --- Несколько участников ---
def(59, '3 участника 3 минуты', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now(); const ds = []; let paused = 0;
  while (Date.now() - t0 < 180000) { const x = await delta([A, B, C]); ds.push(x.d); if (x.anyPaused) paused++; await sleep(500); }
  const over = ds.filter((x) => x > 1).length / ds.length, mx = Math.max(...ds);
  return V(`точек ${ds.length}; доля Δ>1 с ${fx(over * 100, 1)}%; макс Δ ${fx(mx)} с; точек с паузой ${paused}`, [['доля Δ>1 <=5%', over <= 0.05], ['макс Δ<1.5', mx < 1.5]]);
}, { t: 330000 });
def(61, 'B с высоким пингом, C с низким', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await net(B, { latency: 700 }); await sleep(40000);
  const sC = await samples(C, t0), sA = await samples(A, t0); const d = await delta([A, C]);
  const rb = [rollbacks(sA, 1), rollbacks(sC, 1)]; const skC = nk(await evlog(C, t0), 'seeking');
  return V(`откаты A/C ${rb.join('/')}; seeking у C ${skC}; Δ A-C ${fx(d.d)} с`, [['A не откатывает C', rb[1] === 0 && skC === 0], ['A без откатов', rb[0] === 0], ['Δ A-C<1', d.d < 1]]);
}, { t: 150000 });

// --- Время серии ---
def(63, 'начало серии: нет seek в начало', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await A.ev('stepEpisode(1); 1');
  await Promise.all(sc.all().map((X) => waitFor(X, `state.curEp==='${Number(EP) + 1}' && !!state.room && !videoEl.paused && videoEl.readyState>=3`, 90000)));
  const tp = Date.now(); await sleep(10000); const d = await delta([A, B, C]); const ps = await postsOf(sc.all(), tp, 'seek');
  return V(`после старта новой серии: POST seek ${ps.n}; позиции ${d.pos.map((p) => fx(p, 1)).join('/')}; Δ ${fx(d.d)} с`, [['нет seek', ps.n === 0], ['позиции у начала (<60 с)', d.pos.every((p) => p < 60)], ['Δ<1.5', d.d < 1.5]]);
}, { t: 170000 });
async function openingCase(autos) {
  const OP = [{ type: 'op', start: 100, end: 190 }];
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await setSkips(A, OP, autos.A); await setSkips(B, OP, autos.B); await setSkips(C, OP, autos.C);
  await A.ev('state.userActAt = Date.now(); videoEl.currentTime = 90; 1'); await sleep(5000);
  // ждём, пока все дойдут до начала опенинга (после перемотки назад загрузка бывает долгой), потом 8 с
  const t1 = Date.now();
  await Promise.all(sc.all().map((X) => waitFor(X, 'videoEl.currentTime >= 101', 60000))); await sleep(8000);
  const d = await delta([A, B, C]); const ps = await postsOf(sc.all(), t1, 'seek');
  const sk = []; for (const X of sc.all()) sk.push(nk(await evlog(X, t1), 'seeking'));
  return { d, ps, sk };
}
def(64, 'опенинг у всех с автопропуском', async () => {
  const r = await openingCase({ A: true, B: true, C: true });
  return V(`позиции ${r.d.pos.map((p) => fx(p, 0)).join('/')} (опенинг до 190); POST seek ${r.ps.n}; seeking A/B/C ${r.sk.join('/')}; Δ ${fx(r.d.d)} с`,
    [['прыжок состоялся', r.d.pos.every((p) => p >= 185)], ['один общий прыжок (POST seek <=1)', r.ps.n <= 1], ['Δ<1.5', r.d.d < 1.5]]);
}, { t: 150000 });
def(65, 'опенинг: автопропуск только у B', async () => {
  const r = await openingCase({ A: false, B: true, C: false });
  return V(`позиции ${r.d.pos.map((p) => fx(p, 0)).join('/')}; POST seek ${r.ps.n}; seeking A/B/C ${r.sk.join('/')}; Δ ${fx(r.d.d)} с`,
    [['не растащило (Δ<1.5)', r.d.d < 1.5], ['A и C без метаний (seeking<=2)', r.sk[0] <= 2 && r.sk[2] <= 2]]);
}, { t: 150000 });
def(66, 'эндинг до конца: автопереход ровно 1 раз', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const D = Number(await dur(A));
  for (const X of sc.all()) await setSkips(X, [{ type: 'ed', start: D - 10, end: D + 30 }], true);
  const t0 = Date.now(); await A.ev(`state.userActAt = Date.now(); videoEl.currentTime = ${D - 25}; 1`);
  const ok = await waitFor(A, `state.curEp==='${Number(EP) + 1}'`, 70000);
  await sleep(25000); const r = await sameEp(sc.all()); const ps = await postsOf(sc.all(), t0, 'episode');
  return V(`серии у A/B/C ${r.map((x) => x.ep).join('/')}; POST episode ${ps.n} (${JSON.stringify(ps.by)})`,
    [['A перешёл', ok], ['все на следующей серии', r.every((x) => x.ep === String(Number(EP) + 1))], ['переход один (POST episode=1)', ps.n === 1]]);
}, { t: 170000 });
def(67, 'конец серии без автоперехода у ведущего', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const D = Number(await dur(A));
  await A.ev(`document.getElementById('chkAutoNext').checked=false; 1`); const t0 = Date.now();
  await A.ev(`state.userActAt = Date.now(); videoEl.currentTime = ${D - 12}; 1`); await sleep(30000);
  const r = await Promise.all(sc.all().map((X) => J(X, `({stop: videoEl.paused||videoEl.ended, ep: state.curEp, t: videoEl.currentTime})`)));
  const ps = await postsOf(sc.all(), t0, 'episode');
  return V(`стоят A/B/C ${r.map((x) => x.stop).join('/')}; серия ${r.map((x) => x.ep).join('/')}; позиции ${r.map((x) => fx(x.t, 0)).join('/')}; POST episode ${ps.n}`,
    [['пауза у всех', r.every((x) => x.stop)], ['серия не сменилась', r.every((x) => x.ep === EP) && ps.n === 0]]);
}, { t: 150000 });
def(69, 'ведомый дошёл до конца раньше ведущего', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const D = Number(await dur(A));
  await A.ev(`state.userActAt = Date.now(); videoEl.currentTime = ${D - 35}; 1`); await sleep(7000); const t0 = Date.now();
  await quietShift(B, 30); const ok = await waitFor(A, `state.curEp==='${Number(EP) + 1}'`, 70000);
  await sleep(25000); const r = await sameEp(sc.all()); const ps = await postsOf(sc.all(), t0, 'episode');
  return V(`серии у A/B/C ${r.map((x) => x.ep).join('/')}; POST episode ${ps.n} (${JSON.stringify(ps.by)})`,
    [['A перешёл', ok], ['все на одной следующей серии', r.every((x) => x.ep === String(Number(EP) + 1))], ['переход один', ps.n === 1]]);
}, { t: 170000 });

// --- Гонки ---
def(74, 'одновременные pause у A и play у B', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await Promise.all([A.ev('videoEl.pause(); 1'), B.ev('videoEl.pause(); videoEl.play(); 1')]);
  await sleep(8000);
  const r = await Promise.all(sc.all().map((X) => J(X, `({p: videoEl.paused, room: !!(state.room.state && state.room.state.playing)})`)));
  const d = await delta([A, B, C]); const same = r.every((x) => x.p === r[0].p);
  return V(`на паузе A/B/C ${r.map((x) => x.p).join('/')}; комната играет ${r.map((x) => x.room).join('/')}; Δ ${fx(d.d)} с`,
    [['итог одинаков', same], ['состояние комнаты совпадает с плеером', r.every((x) => x.room === !r[0].p)], ['Δ<1.5 если играют', r[0].p || d.d < 1.5]]);
});
def(75, 'seek у A и смена серии у B одновременно', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  await Promise.all([A.ev('state.userActAt = Date.now(); videoEl.currentTime += 100; 1'), B.ev('stepEpisode(1); 1')]);
  await sleep(8000); await Promise.all(sc.all().map((X) => waitFor(X, `!!state.room && !videoEl.paused && videoEl.readyState>=3`, 70000))); await sleep(5000);
  const r = await sameEp(sc.all()); const d = await delta([A, B, C]);
  return V(`серии A/B/C ${r.map((x) => x.ep).join('/')}; src ${r.map((x) => x.src).join('/')}; Δ ${fx(d.d)} с`,
    [['одна серия и источник', r.every((x) => x.ep === r[0].ep && x.src === r[0].src && x.voice === r[0].voice)], ['Δ<1.5', d.d < 1.5]]);
}, { t: 170000 });
def(78, 'hb/tick вперемешку с задержкой', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await net(A, { latency: 600 }); await net(B, { latency: 300 }); await sleep(40000);
  const rb = []; for (const X of sc.all()) rb.push(rollbacks(await samples(X, t0), 1));
  const d = await delta([A, B, C]);
  return V(`откаты (>1 с назад) A/B/C ${rb.join('/')}; Δ ${fx(d.d)} с`, [['нет отката позиции', rb.every((x) => x === 0)], ['Δ<1.5', d.d < 1.5]]);
}, { t: 150000 });

// --- Сервер ---
async function reconnectWait(sc, tUp, limit, need) {
  const end = Date.now() + limit;
  while (Date.now() < end) {
    let ok = true;
    for (const X of sc.all()) {
      const v = await X.ev(`!!state.room && !!state.room.es && state.room.es.readyState===1 && state.room.lastMsg>${tUp} && (state.room.members||[]).length>=${need}`);
      if (v !== true) { ok = false; break; }
    }
    if (ok) return Date.now() - tUp;
    await sleep(400);
  }
  return null;
}
def(79, 'рестарт сервера с тремя клиентами', async () => {
  if (EXTERNAL) return SKIP('BASE задан снаружи - сервером управлять нельзя');
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  const before = await delta([A, B, C]); const tSnap = Date.now();
  const tk = Date.now(); killServer(); await sleep(2000); await startServer(); const tUp = Date.now();
  const re = await reconnectWait(sc, tUp, 40000, 3); await sleep(8000);
  const d = await delta(sc.all()); const exp = before.pos[0] + (Date.now() - tSnap) / 1000;
  const tt = []; for (const X of sc.all()) tt.push((await toasts(X, tk)).length);
  return V(`переподключились за ${re === null ? 'нет (40 с)' : sec(re) + ' с'} после старта сервера; Δ ${fx(d.d)} с; позиции ${d.pos.map((p) => fx(p, 0)).join('/')} (ожидали ~${fx(exp, 0)}); тостов A/B/C ${tt.join('/')}`,
    [['<=10 с', re !== null && re <= 10000], ['Δ<1', d.d < 1], ['позиция ±1.5 от ожидаемой', d.pos.every((p) => Math.abs(p - exp) <= 1.5)], ['нет шторма тостов (<=5)', tt.every((x) => x <= 5)]]);
}, { t: 180000 });
def(80, 'рестарт с удалённым rooms.json', async () => {
  if (EXTERNAL) return SKIP('BASE задан снаружи - сервером управлять нельзя');
  const sc = await scene(['B', 'C']); const { A } = sc; const rid = await A.ev('state.room.id');
  killServer(); await sleep(1500);
  for (const f of ['rooms.json', 'rooms.json.tmp']) { try { fs.rmSync(path.join(DATA, f)); } catch {} }
  await startServer(); const tUp = Date.now();
  const re = await reconnectWait(sc, tUp, 70000, 3);
  const rid2 = await A.ev('state.room && state.room.id');
  const guests = await Promise.all([sc.B, sc.C].map((X) => X.ev(`!!state.room && state.room.es.readyState===1 && (state.room.members||[]).length>=3`)));
  return V(`хозяин пересоздал комнату ${rid2 === rid ? 'с тем же id' : 'с другим id (' + rid2 + ')'}; все трое в комнате за ${re === null ? 'нет (70 с)' : sec(re) + ' с'}; гости вернулись: ${guests.join('/')}`,
    [['id сохранён', rid2 === rid], ['гости вернулись сами', guests.every((x) => x === true)]]);
}, { t: 190000 });
def(84, 'мусор в POST /event', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  const bodies = ['not json', '{"type":null}', '[]', '{"type":"seek","position":"abc","member":"x"}', '{"type":"play","position":{"a":1},"rate":"fast","member":"y"}',
    '{"member":123,"name":{"x":1},"type":["a"]}', '{"type":"tick","position":1e999,"rate":0,"member":"z"}', JSON.stringify({ type: 'pause', text: 'A'.repeat(100000), member: 'q' })];
  const codes = [];
  for (const b of bodies) codes.push(await A.ev(`fetch(API+'/room/'+state.room.id+'/event',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:${JSON.stringify(b)}}).then(r=>r.status).catch(e=>'ERR')`));
  await sleep(3000);
  await A.ev('videoEl.pause(); 1'); await sleep(2500);
  const p1 = await Promise.all([B, C].map((X) => X.ev('videoEl.paused')));
  await A.ev('videoEl.play(); 1'); await sleep(4000);
  const p2 = await Promise.all([B, C].map((X) => X.ev('!videoEl.paused')));
  const mem = await A.ev('(state.room.members||[]).length'); const d = await delta([A, B, C]);
  return V(`коды ответов ${codes.join(',')}; пауза дошла до B/C ${p1.join('/')}, play дошёл ${p2.join('/')}; участников у A ${mem}; Δ ${fx(d.d)} с`,
    [['пауза доходит', p1.every(Boolean)], ['play доходит', p2.every(Boolean)], ['участники на месте (3)', mem === 3]]);
});
def(85, 'hb после leave: нет призрака', async () => {
  const sc = await scene(['B']); const { A, B } = sc; const idB = await B.ev('roomMemberId()');
  await B.ev('leaveRoom(true); 1'); let gone = null; const t0 = Date.now();
  while (Date.now() - t0 < 45000) { if ((await A.ev(`!(state.room.members||[]).some(m=>m.id==='${idB}')`)) === true) { gone = Date.now() - t0; break; } await sleep(500); }
  if (gone === null) return V('B не пропал из списка за 45 с после leaveRoom', [['B пропал из списка', false]]);
  await B.ev(`fetch(API+'/room/'+${JSON.stringify(sc.link.split('room=')[1])}+'/event',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({type:'hb',member:'${idB}',name:'B'})}).then(r=>r.status)`);
  await sleep(4000);
  const back = await A.ev(`(state.room.members||[]).some(m=>m.id==='${idB}')`);
  return V(`B пропал из списка за ${sec(gone)} с после выхода; после запоздавшего hb снова в списке: ${back}`, [['призрак не вернулся', back === false]]);
}, { t: 150000 });

// --- Добавлено 22.12: заморозка, скрытая вкладка, дрожание и задержка POST, SSE, смена ведущего ---
// Задержка исходящих POST /room/*/event в странице: {rand: мс} - случайная 0..rand, {ms, type} - фиксированная для типа
const delayPosts = (X, cfg) => X.ev(`(()=>{ window.__delay=${JSON.stringify(cfg)}; if(window.__dl) return 1; window.__dl=1; const F=window.fetch;
  window.fetch=function(u,op){ const c=window.__delay; try{ if(c&&op&&op.method==='POST'&&/\\/room\\/[^/]+\\/event/.test(String(u))){
    let ty='?'; try{ ty=JSON.parse(op.body).type }catch(e){} if(!c.type||c.type===ty){ const a=arguments, self=this;
    return new Promise(r=>setTimeout(r,c.rand?Math.random()*c.rand:c.ms)).then(()=>F.apply(self,a)); } } }catch(e){} return F.apply(this,arguments) };
  return 1 })()`);
const undelayPosts = (X) => X.ev('window.__delay=null; 1');
def(86, 'B заморожен (Debugger.pause) на 150 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await dbgPause(B); await sleep(150000);
  const dAC = await delta([A, C]); const tEnd = Date.now();
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0));
  await dbgResume(B); await sleep(15000); const d = await delta([A, B, C]);
  return V(`самая долгая пауза за 150 с: A ${sec(pa.longest)} с${pa.open ? ' (не снята)' : ''}, C ${sec(pc.longest)} с${pc.open ? ' (не снята)' : ''}; A и C играют к концу заморозки: ${dAC.playing}; через 15 с после resume Δ ${fx(d.d)} с, играют ${d.playing}`,
    [['пауза A<=35 с', pa.longest <= 35000], ['пауза C<=35 с', pc.longest <= 35000], ['A и C играют после заморозки', dAC.playing && !pa.open && !pc.open],
      ['B догнал: Δ<1.5', d.d < 1.5]]);
}, { t: 270000 });
def(87, 'B на другой странице 60 с и возврат', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const id = await B.ev('state.anime.id'), ep = await B.ev('state.curEp');
  const t0 = Date.now(); await B.ev(`showTab('home'); 1`); await sleep(60000);
  const pa = pauseRuns(await samples(A, t0)), pc = pauseRuns(await samples(C, t0));
  const tkB = nk(await postlog(B, t0), 'tick'), tk = await tickers([A, C], t0 + 5000);
  await B.ev(`openAnime(${JSON.stringify(id)}, ${JSON.stringify(ep)}); 1`); await sleep(10000);
  const d = await delta([A, B, C]);
  return V(`пока B на другой странице: пауза A ${sec(pa.total)} с, C ${sec(pc.total)} с суммарно; tick от B ${tkB}; tick от A/C ${tk.join(',') || '-'}; через 10 с после возврата Δ ${fx(d.d)} с, играют ${d.playing}`,
    [['пауза A<3 с', pa.total < 3000], ['пауза C<3 с', pc.total < 3000], ['B не ведущий (нет tick)', tkB === 0], ['tick только от A', tk.length === 1 && tk[0] === 'A'], ['Δ<1', d.d < 1]]);
}, { t: 200000 });
def(88, 'хозяин ушёл на другую страницу за 40 с до конца серии', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const D = Number(await dur(A)); const next = String(Number(EP) + 1);
  await A.ev(`state.userActAt = Date.now(); videoEl.currentTime = ${D - 46}; 1`);
  const ok = await Promise.all([B, C].map((X) => waitFor(X, `videoEl.currentTime>=${D - 40} && !videoEl.paused && videoEl.readyState>=3`, 60000)));
  const pos = Number(await B.ev('videoEl.currentTime')); const tShow = Date.now(); const tEnd = tShow + (D - pos) * 1000;
  await A.ev(`showTab('home'); 1`);
  const at = {};
  while (Date.now() - tShow < 90000 && !(at.B && at.C)) {
    for (const X of [B, C]) if (!at[X.name] && (await X.ev('state.curEp')) === next) at[X.name] = Date.now();
    await sleep(300);
  }
  const dt = (k) => (at[k] ? (at[k] - tEnd) / 1000 : null);
  const ps = await postsOf([B, C], tShow, 'episode');
  const fin = await Promise.all([B, C].map((X) => J(X, `({t: videoEl.currentTime, p: videoEl.paused, e: videoEl.ended, ep: state.curEp})`)));
  return V(`в конце B/C: ${fin.map((x) => `${fx(x.t, 0)} с${x.p ? ' пауза' : ''}${x.e ? ' ended' : ''} серия ${x.ep}`).join(' / ')}; до конца серии было ${fx(D - pos, 0)} с; серия ${next} у B ${dt('B') === null ? 'нет' : fx(dt('B'), 1) + ' с'}, у C ${dt('C') === null ? 'нет' : fx(dt('C'), 1) + ' с'} после конца; POST episode ${ps.n}`,
    [['B и C на позиции до ухода A', ok.every(Boolean)], ['B перешёл <=20 с после конца', dt('B') !== null && dt('B') <= 20], ['C перешёл <=20 с после конца', dt('C') !== null && dt('C') <= 20]]);
}, { t: 220000 });
def(89, 'канал 2 Мбит/с у всех и перемотка A на +300 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  for (const X of sc.all()) await net(X, { down: 250000 });
  await sleep(2000);
  const t0 = Date.now(); await A.ev('state.userActAt = Date.now(); videoEl.currentTime += 300; 1'); await sleep(60000);
  const pb = pauseRuns(await samples(B, t0 + 1500)), pc = pauseRuns(await samples(C, t0 + 1500)); const d = await delta([A, B, C]);
  return V(`за 60 с после перемотки: пауз B ${pb.n} (всего ${sec(pb.total)} с), C ${pc.n} (${sec(pc.total)} с); Δ в конце ${fx(d.d)} с, играют ${d.playing}`,
    [['пауз B<=2', pb.n <= 2], ['пауз C<=2', pc.n <= 2], ['Δ<1.5', d.d < 1.5]]);
}, { t: 170000 });
def(90, '10 перемоток стрелками у A при дрожании POST 0-400 мс', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; await delayPosts(A, { rand: 400 });
  const keys = ['ArrowRight', 'ArrowRight', 'ArrowRight', 'ArrowLeft', 'ArrowRight', 'ArrowRight', 'ArrowLeft', 'ArrowRight', 'ArrowRight', 'ArrowLeft'];
  for (const k of keys) { await A.ev(`document.dispatchEvent(new KeyboardEvent('keydown',{key:'${k}',bubbles:true})); 1`); await sleep(120); }
  const tEnd = Date.now(), pEnd = Number(await A.ev('videoEl.currentTime'));
  await sleep(10000);
  const d = await delta([A, B, C]); const exp = pEnd + (Date.now() - tEnd) / 1000; const off = d.pos.map((p) => p - exp);
  const rb = rollbacks(await samples(A, tEnd));
  return V(`итог A после клавиш ${fx(pEnd, 1)} с, ожидаемо сейчас ${fx(exp, 1)}; отклонения ${off.map((x) => fx(x, 1)).join('/')} с; откатов A ${rb}; Δ ${fx(d.d)} с`,
    [['все ±1.5 от последней позиции', off.every((x) => Math.abs(x) <= 1.5)], ['A не откатился', rb === 0]]);
});
def(91, 'задержка POST tick ведущего 3,5 с на 30 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; await delayPosts(A, { type: 'tick', ms: 3500 });
  const t0 = Date.now(); const s = await sampleDelta([A, B, C], 30); await undelayPosts(A);
  const rb = [rollbacks(await samples(B, t0), 1), rollbacks(await samples(C, t0), 1)];
  return V(`откаты >1 с у B/C ${rb.join('/')}; макс Δ за 30 с ${fx(s.max)} с (точек ${s.ds.length}, с паузой ${s.paused}), хвост ${fx(s.tail)} с`,
    [['у B нет откатов', rb[0] === 0], ['у C нет откатов', rb[1] === 0], ['Δ<1.5', s.max < 1.5]]);
}, { t: 150000 });
def(92, 'SSE хозяина заблокирован 15 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const idA = await A.ev('roomMemberId()'); const t0 = Date.now();
  await A.ev(`window.__ES0=window.EventSource; window.EventSource=class{ constructor(){ throw new Error('blocked') } }; state.room.es.close(); 1`);
  await sleep(15000); const tUn = Date.now();
  const pb = pauseRuns((await samples(B, t0)).filter((r) => r[0] <= tUn)), pc = pauseRuns((await samples(C, t0)).filter((r) => r[0] <= tUn));
  await A.ev('window.EventSource=window.__ES0; 1'); await sleep(25000);
  const inRoom = await A.ev(`!!state.room && !!state.room.es && state.room.es.readyState===1`);
  const seen = await B.ev(`(state.room.members||[]).some(m=>m.id==='${idA}')`); const d = await delta([A, B, C]);
  return V(`пока SSE закрыт: пауза B ${sec(pb.total)} с, C ${sec(pc.total)} с суммарно; через 25 с после разблокировки A в комнате ${inRoom}, виден у B ${seen}; Δ ${fx(d.d)} с`,
    [['пауза B<3 с', pb.total < 3000], ['пауза C<3 с', pc.total < 3000], ['A снова в комнате', inRoom === true && seen === true], ['Δ<1', d.d < 1]]);
}, { t: 150000 });
def(93, 'хозяин в новой вкладке: после ухода старой A2 ведущий', async () => {
  const sc = await scene([]); const { A } = sc; const A2 = await sc.join('A2'); await sleep(4000);
  const id2 = await A2.ev('roomMemberId()'), idA = await A.ev('roomMemberId()');
  const pA = Number(await A.ev('videoEl.currentTime')); const tc = Date.now(); await closeTab(A);
  let tTick = null;
  while (Date.now() - tc < 10000) { if (nk(await postlog(A2, tc), 'tick') > 0) { tTick = Date.now() - tc; break; } await sleep(300); }
  await sleep(Math.max(0, tc + 10000 - Date.now()));
  const leader = await A2.ev('roomLeaderId()'); const st = await J(A2, `({t: videoEl.currentTime, p: videoEl.paused})`);
  const off = st.t - (pA + (Date.now() - tc) / 1000);
  return V(`member A ${idA}, A2 ${id2}; первый tick от A2 через ${tTick === null ? 'нет (10 с)' : sec(tTick) + ' с'}; ведущий у A2 ${leader === id2 ? 'A2' : leader === idA ? 'A' : String(leader)}; A2 на паузе ${st.p}, отклонение от хода A ${fx(off, 1)} с`,
    [['member разные', !!id2 && id2 !== idA], ['tick от A2 за 10 с', tTick !== null], ['ведущий A2', leader === id2], ['A2 играет, |отклонение|<1', !st.p && Math.abs(off) < 1]]);
}, { t: 150000 });
// --- Ложные выходы: обрыв связи - не выход ---
const exits = async (X, since) => { const t = (await toasts(X, since)).map((e) => e[1]); return { out: t.filter((x) => /вышел/.test(x)).length, in: t.filter((x) => /в комнате/.test(x)).length }; };
def(94, 'поток комнаты у B рвётся 3 раза: никто не "вышел"', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now(); let seen = 0;
  for (let i = 0; i < 3; i++) {
    await B.ev('state.room.es.close(); 1');
    for (let k = 0; k < 14; k++) { await sleep(1000); if (await A.ev(`(state.room.members||[]).some(m=>m.offline)`) === true) seen++; }
  }
  const a = await exits(A, t0), c = await exits(C, t0), d = await delta([A, B, C]);
  const pa = pauseRuns(await samples(A, t0)), n = Number(await A.ev('state.room.members.length'));
  return V(`тосты "вышел" A ${a.out}, C ${c.out}; "в комнате" A ${a.in}, C ${c.in}; обрыв виден у A ${seen} с; участников ${n}; пауза A ${sec(pa.total)} с; Δ ${fx(d.d)} с`,
    [['нет "вышел"', a.out + c.out === 0], ['нет повторных "в комнате"', a.in + c.in === 0], ['трое в списке', n === 3], ['A не ждал', pa.total < 1500], ['Δ<1.5', d.d < 1.5]]);
}, { t: 180000 });
def(95, '"вышел" один раз: по кнопке сразу, после закрытия вкладки через ~25 с', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc; const t0 = Date.now();
  await B.ev('leaveRoom(); 1'); await sleep(3000); const btn = await exits(A, t0);
  const t1 = Date.now(); await closeTab(C); await sleep(12000); const early = await exits(A, t1);
  await sleep(24000); const late = await exits(A, t1);
  const n = Number(await A.ev('state.room.members.length')), p = pauseRuns(await samples(A, t0));
  return V(`кнопка: "вышел" ${btn.out} за 3 с; закрытая вкладка: ${early.out} за 12 с, ${late.out} за 36 с; в списке ${n}; пауза A ${sec(p.total)} с`,
    [['кнопка - 1', btn.out === 1], ['вкладка: не сразу', early.out === 0], ['вкладка: 1', late.out === 1], ['в списке один A', n === 1], ['A не ждал', p.total < 1500]]);
}, { t: 170000 });
def(96, 'друг молчит (свёрнутая вкладка): A не переподключается', async () => {
  const sc = await scene(['B']); const { A, B } = sc;
  await A.ev(`window.__rj = 0; joinRoom = ((f) => function () { window.__rj++; return f.apply(this, arguments); })(joinRoom); 1`);
  const t0 = Date.now(); await B.ev('roomSetAway(true); clearInterval(state.roomDriftTimer); 1'); await sleep(40000);
  const rj = Number(await A.ev('window.__rj')), a = await exits(A, t0), p = pauseRuns(await samples(A, t0));
  return V(`за 40 с тишины: переподключений A ${rj}; "вышел" ${a.out}; пауза A ${sec(p.total)} с`,
    [['A не переподключался', rj === 0], ['нет "вышел"', a.out === 0], ['A не ждал', p.total < 1500]]);
}, { t: 150000 });
def(101, 'ведущий меняется в момент конца серии: следующая всё равно включается', async () => {
  const sc = await scene(['B']); const { A, B } = sc;
  // В момент конца никто не считает себя ведущим 2 с - раньше комната так и оставалась на последнем кадре
  for (const X of [A, B]) await X.ev(`roomIsLeader = ((f) => () => { if (!videoEl.ended) return f(); window.__e = window.__e || Date.now(); return Date.now() - window.__e > 2000 && f(); })(roomIsLeader); 1`);
  await A.ev('state.userActAt = Date.now(); videoEl.currentTime = videoEl.duration - 12; 1');
  const end = await waitFor(A, 'videoEl.ended', 45000), t0 = Date.now(); const ok = await waitFor(A, `state.curEp === '6' && videoEl.readyState >= 3 && !videoEl.paused`, 30000);
  const t = (Date.now() - t0) / 1000; await sleep(3000); const eps = await Promise.all([A, B].map((X) => X.ev('state.curEp'))), d = await delta([A, B]);
  return V(`серия кончилась ${end}; следующая через ${fx(t, 1)} с; серии ${eps.join('/')}; Δ ${fx(d.d)} с`, [['перешли', ok], ['одна серия', eps.every((x) => x === '6')], ['Δ<1.5', d.d < 1.5]]);
}, { t: 170000 });

// --- Источники и плеер: находки итогового ревью ---
const slow = (src, ms) => `/watch\\/source\\?src=${src}&/.test(u)?'&delay=${ms}':''`;
def(102, 'источники: ранний клик по серии, поздний источник, встроенный плеер последним', async () => {
  const c = []; let A = await open('A', BASE, { media: slow('anime365', 4000) }); await waitFor(A, `typeof openAnime==='function' && !!state.me && !!state.data`, 30000);
  await A.ev(`openAnime('52991','2'); 1`); await waitFor(A, `Object.values(state.sourceData).filter(d=>!d.loading).length>=2`, 40000); await A.ev(`playEpisode('9'); 1`);
  await waitFor(A, `state.streamEp==='9' && !videoEl.paused && videoEl.readyState>=3`, 15000); const r0 = Number(await reloads(A)); await sleep(5500);
  const r1 = Number(await reloads(A)), pz = await A.ev('videoEl.paused'), se = await A.ev('state.streamEp'); c.push([`клик до ответа первого источника: серия ${se}, пауза ${pz}, запусков ${r0} -> ${r1}`, r1 === r0 && pz === false && se === '9']); await disposeX(A);
  A = await open('A', BASE, { media: `/watch\\/source\\?src=kodik&/.test(u)?'&delay=4000':/stream\\?src=anilibria&/.test(u)?'&fail=1':''` }); await waitFor(A, `typeof openAnime==='function' && !!state.me && !!state.data`, 30000);
  await A.ev(`openAnime('52991','5'); 1`); const late = await waitFor(A, `state.streamEp==='5' && state.activeSource==='kodik' && videoEl.readyState>=3`, 15000);
  c.push(['рабочий источник ответил последним - играет он', late]); await disposeX(A);
  A = await open('A', BASE, { media: `/stream\\?src=(anilibria|kodik)&/.test(u)?'&fail=1':''` }); await waitFor(A, `typeof openAnime==='function' && !!state.me && !!state.data`, 30000);
  await A.ev(`openAnime('52991','5'); 1`); const ifr = await waitFor(A, `!document.getElementById('iframeEl').classList.contains('hidden') && state.activeSource==='anime365'`, 15000);
  c.push(['свои источники сломались - открылся встроенный плеер', ifr]);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 150000 });
def(103, 'F5 у гостя, источники отвечают медленно: комната не отматывается', async () => {
  const sc = await scene([]); const { A } = sc; const B = await sc.join('B', { media: slow('(anime365|anilibria|kodik)', 1800) }); await sleep(4000);
  const p0 = Number(await A.ev('videoEl.currentTime')), t0 = Date.now(); await B.cmd('Page.reload'); await sleep(2000);
  const back = await waitFor(B, `!!(state.room && videoEl.readyState>=3 && !videoEl.paused)`, 40000); await sleep(5000);
  const ps = await postsOf([B], t0, 'episode', 'source', 'seek'), d = await delta([A, B]), min = Math.min(...(await samples(A, t0)).map((r) => r[2]));
  return V(`B вернулся ${back}; команд комнате от B ${ps.n}; A был на ${fx(p0, 0)}, ниже ${fx(min, 0)} не опускался; Δ ${fx(d.d)} с`, [['вернулся', back], ['B не командует', ps.n === 0], ['A не отмотан', min >= p0 - 1.5], ['Δ<1.5', d.d < 1.5]]);
}, { t: 150000 });
def(104, 'последняя серия кончилась при смене ведущего: общая пауза', async () => {
  const sc = await scene(['B']); const { A, B } = sc; await A.ev(`playEpisode('28'); 1`); await waitFor(B, `state.streamEp==='28' && videoEl.readyState>=3 && !videoEl.paused`, 30000); await sleep(1500);
  for (const X of [A, B]) await X.ev(`roomIsLeader = ((f) => () => { if (!videoEl.ended) return f(); window.__e = window.__e || Date.now(); return Date.now() - window.__e > 2000 && f(); })(roomIsLeader); 1`);
  await A.ev('state.userActAt = Date.now(); videoEl.currentTime = videoEl.duration - 10; 1'); await waitFor(A, 'videoEl.ended', 40000);
  const ok = await waitFor(A, 'state.room.state.playing === false', 15000); await sleep(1500);
  return V(`комната на паузе ${ok}; серия ${await A.ev('state.curEp')}, место ${fx(Number(await A.ev('state.room.state.position')), 0)} с`, [['на паузе', ok], ['серия та же', (await A.ev('state.curEp')) === '28']]);
}, { t: 150000 });
def(105, 'место при смене серии и на паузе, качество до смены тайтла, обрыв сети, выход из комнаты', async () => {
  const c = []; const A = await page(); await openEp(A, '52991', '5'); const hist = () => J(A, `state.data.history['52991']||{}`);
  await A.ev('videoEl.play(); videoEl.currentTime = 400; 1'); await sleep(4500); await A.ev(`stepEpisode(1); 1`); let h = await hist();
  c.push([`место серии 5 сохранено при переходе (${h.ep}: ${fx(h.time, 0)})`, h.ep === '5' && h.time > 401]);
  await waitFor(A, `state.streamEp==='6' && !videoEl.paused && videoEl.currentTime>1`, 15000); await sleep(1500); await A.ev('videoEl.pause(); 1'); await sleep(800); await A.ev('videoEl.currentTime = 900; 1'); await waitFor(A, '!videoEl.seeking && videoEl.readyState>=3', 15000); await A.ev(`showTab('home'); 1`); await sleep(1000); h = await hist();
  c.push([`перемотка на паузе сохранена (${fx(h.time, 0)})`, h.ep === '6' && Math.abs(h.time - 900) < 2]);
  await A.ev(`openAnime('52991','6'); 1`); await sleep(500); await A.ev('state.lowerAt = 0; lowerQuality(); 1'); await waitFor(A, `videoEl.readyState>=3`, 15000); const q1 = await A.ev('getSelectedStream().quality'); await A.ev('stepEpisode(1); 1'); await waitFor(A, `state.streamEp==='7' && videoEl.readyState>=3`, 15000);
  c.push([`сниженное качество держится (${q1} -> ${await A.ev('getSelectedStream().quality')}), выбор прежний`, q1 !== '1080p' && (await A.ev('getSelectedStream().quality')) === q1 && (await A.ev('state.quality')) === '1080p']);
  await A.ev(`onQualityChange(); videoEl.play(); 1`); await sleep(3000); const src = await A.ev('state.activeSource'); await net(A, { offline: true }); await A.ev('videoEl.currentTime = 1200; 1'); await sleep(21000); const qd = await A.ev(`state.autoQuality || 'нет'`); await net(A, {});
  const back = await waitFor(A, 'videoEl.readyState>=3 && videoEl.currentTime>=1198', 40000); const src2 = await A.ev('state.activeSource'); c.push([`обрыв 21 с: вернулось ${back}, снижение качества ${qd}, источник ${src} -> ${src2}, место ${fx(Number(await A.ev('videoEl.currentTime')), 0)}`, back && qd === 'нет' && src2 === src]);
  await disposeX(A); const sc = await scene(['B']); await sc.B.ev('state.roomFailed = true; leaveRoom(); 1');
  c.push(['после выхода в адресе нет комнаты, признаки сброшены', !(await sc.B.ev('location.search')).includes('room') && !(await sc.B.ev('!!state.roomFailed'))]);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 220000 });
def(106, 'серия есть только у позднего источника; немой выход; "Продолжить" у онгоингов; чужая перемотка', async () => {
  const c = []; let A = await open('A', BASE, { media: `/source\\?src=(anilibria|anime365)&/.test(u)?'&eps=5':/source\\?src=kodik&/.test(u)?'&delay=6000':''` }); await waitFor(A, `typeof openAnime==='function' && !!state.me && !!state.data`, 30000);
  await A.ev(`openAnime('52991','2'); 1`); await waitFor(A, `state.streamEp==='2' && videoEl.readyState>=3`, 40000); await A.ev(`playEpisode('9'); 1`); await sleep(300); const wait = await A.ev('String(state.waitSource)');
  const late = await waitFor(A, `state.streamEp==='9' && state.activeSource==='kodik' && !videoEl.paused && videoEl.readyState>=3`, 15000); c.push([`серия 9 есть только у позднего источника: ждали ${wait}, играет ${late}`, late]); await disposeX(A);
  A = await open('A', BASE, { media: `/watch\\/stream/.test(u)?'&mute=1':''` }); await waitFor(A, `typeof openAnime==='function' && !!state.me && !!state.data`, 30000); await A.ev(`openAnime('52991','5'); 1`); await waitFor(A, `state.streamEp==='5'`, 15000); await A.ev('videoEl.play(); 1'); const t0 = Date.now();
  const alt = await waitFor(A, `videoEl.readyState>=3 && state.activeRoute==='server'`, 45000); c.push([`прямой путь молчит - перешёл на сервер за ${((Date.now() - t0) / 1000).toFixed(0)} с: ${alt}`, alt]);
  const now = `Date.now()/1000`; await A.ev(`state.data.watched={'71':['11'],'72':['3'],'73':['3']}; state.data.history={'71':{id:'71',title:'a',ep:'11',episodes:12,aired:11,updated:${now}},'72':{id:'72',title:'b',ep:'3',episodes:0,aired:3,updated:${now}},'73':{id:'73',title:'c',ep:'3',episodes:0,aired:3,updated:${now}-7*86400}}; state.data.watched['74']=['24']; state.data.history['74']={id:'74',title:'d',ep:'24',episodes:0,aired:23,updated:${now}}; state.home={...(state.home||{}),latest:[{id:'71',status:'released',episodes:12,episodes_aired:12}]}; state.shikiList={on_hold:[{id:'74',status:'on_hold',aired_status:'released',episodes_total:24,episodes_aired:0}]}; 1`);
  const got = await A.ev(`JSON.stringify(continueItems().map(h=>h.id+':'+h.ep).sort())`); c.push([`"Продолжить": финал вышел, свежая серия скрыта, через неделю предложена ${got}`, got === '["71:12","73:4"]']);
  await A.ev(`state.playedEp='999:5'; state.progressDirty=false; videoEl.pause(); videoEl.currentTime=700; 1`); await waitFor(A, '!videoEl.seeking', 10000); await sleep(500); c.push(['перемотка без просмотра в историю не пишется', (await A.ev('state.progressDirty')) === false]);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 170000 });
def(107, 'источник выбран в комнате, когда плеер упал: все переходят, место прежнее', async () => {
  const sc = await scene(['B']); const { A, B } = sc; const t0 = Number(await A.ev('videoEl.currentTime')), at = Date.now();
  await B.ev(`stopPlayback(); pickSource('kodik'); 1`); const ok = await Promise.all([A, B].map((X) => waitFor(X, `state.activeSource==='kodik' && videoEl.readyState>=3 && !videoEl.paused`, 30000))); await sleep(4000);
  const d = await delta([A, B]); return V(`перешли ${ok.join('/')}; было ${fx(t0, 0)}, стало ${fx(d.pos[0], 0)} через ${((Date.now() - at) / 1000).toFixed(0)} с; Δ ${fx(d.d)} с`, [['оба на новом источнике', ok.every(Boolean)], ['не отмотало', d.pos[0] > t0 - 2], ['Δ<1.5', d.d < 1.5]]);
}, { t: 150000 });
def(108, 'в комнате открыли другое аниме, выбрали источник во время смены серии: время прошлой не переезжает', async () => {
  const sc = await scene(['B']); const { A, B } = sc; const c = [];
  await A.ev(`openAnime('5114','5'); 1`); const ok = await Promise.all([A, B].map((X) => waitFor(X, `String(state.anime?.id)==='5114' && state.streamEp==='5' && videoEl.readyState>=3 && !videoEl.paused`, 45000))); await sleep(3000); let d = await delta([A, B]);
  c.push([`другое аниме, та же серия 5: перешли ${ok.join('/')}, место ${d.pos.map((x) => fx(x, 0)).join('/')}`, ok.every(Boolean) && d.pos.every((x) => x < 30) && d.d < 1.5]);
  await A.ev('state.userActAt = Date.now(); videoEl.currentTime = 1200; 1'); await sleep(6000); await A.ev(`stepEpisode(1); pickSource('kodik'); 1`);
  const ok2 = await Promise.all([A, B].map((X) => waitFor(X, `state.streamEp==='6' && state.activeSource==='kodik' && videoEl.readyState>=3 && !videoEl.paused`, 40000))); await sleep(3000); d = await delta([A, B]);
  c.push([`источник во время смены серии: перешли ${ok2.join('/')}, место ${d.pos.map((x) => fx(x, 0)).join('/')}`, ok2.every(Boolean) && d.pos.every((x) => x < 40) && d.d < 1.5]);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 170000 });

def(109, 'маркер: рисунок виден другу на том же месте кадра и гаснет, просмотр не сбивается', async () => {
  const sc = await scene(['B']); const { A, B } = sc; const c = [];
  // У друга другое окно: место считается от кадра, а не от плеера
  await B.cmd('Emulation.setDeviceMetricsOverride', { width: 1200, height: 900, deviceScaleFactor: 1, mobile: false });
  await A.ev(`document.getElementById('videoWrap').scrollIntoView({block:'center'}); 1`); await sleep(500);
  const key = (X) => X.ev(`document.dispatchEvent(new KeyboardEvent('keydown',{key:'в',code:'KeyD',bubbles:true,cancelable:true})); 1`);
  const mouse = (type, x, y) => A.cmd('Input.dispatchMouseEvent', { type, x, y, button: 'left', buttons: type === 'mouseReleased' ? 0 : 1, clickCount: 1 });
  const line = async (hold = 0) => {
    const r = await J(A, `(()=>{const b=drawEl.getBoundingClientRect(),f=drawFrame();return {x:b.left+f.x,y:b.top+f.y,w:f.w,h:f.h}})()`);
    await mouse('mousePressed', r.x + r.w * 0.2, r.y + r.h * 0.3);
    for (let i = 1; i <= 20; i++) { await mouse('mouseMoved', r.x + r.w * (0.2 + 0.03 * i), r.y + r.h * 0.3); await sleep(15); }
    if (hold) await sleep(hold);
    const held = await B.ev('draw.people.size'); await mouse('mouseReleased', r.x + r.w * 0.8, r.y + r.h * 0.3); return held;
  };
  // Закрашенная область холста в долях кадра и цвет линии
  const seen = (X) => J(X, `(()=>{const f=drawFrame(),k=drawEl.width/(drawEl.clientWidth||1),d=drawEl.width?drawEl.getContext('2d').getImageData(0,0,drawEl.width,drawEl.height).data:[];
    let x0=1e9,x1=-1,y0=1e9,y1=-1,c='';for(let i=0;i<d.length;i+=4)if(d[i+3]>250){const x=(i/4)%drawEl.width,y=Math.floor(i/4/drawEl.width);x0=Math.min(x0,x);x1=Math.max(x1,x);y0=Math.min(y0,y);y1=Math.max(y1,y);c=[d[i],d[i+1],d[i+2]].join()}
    return {x0:(x0/k-f.x)/f.w,x1:(x1/k-f.x)/f.w,y:((y0+y1)/2/k-f.y)/f.h,c}})()`);
  await key(A); const t0 = Date.now(); await line(); await sleep(700);
  const a = await seen(A), b = await seen(B); const show = (s) => `${fx(s.x0)}-${fx(s.x1)} на ${fx(s.y)} (${s.c})`;
  c.push([`линия у A ${show(a)}, у B ${show(b)}`, [a, b].every((s) => Math.abs(s.x0 - 0.2) < 0.02 && Math.abs(s.x1 - 0.8) < 0.02 && Math.abs(s.y - 0.3) < 0.02) && a.c === b.c]);
  c.push(['держится 3 с', Number(await B.ev('draw.people.size')) === 1]); await sleep(4600);
  c.push(['гаснет у обоих', Number(await A.ev('draw.people.size')) + Number(await B.ev('draw.people.size')) === 0]);
  c.push(['маркер прижат 6 с - рисунок у друга не гаснет', Number(await line(6000)) === 1]);
  await A.ev('state.userActAt = Date.now(); videoEl.pause(); 1'); await sleep(1500); const p0 = Date.now(); await line(); await sleep(700);
  const bp = await seen(B); c.push([`на паузе видно у B ${show(bp)}, пауза на месте`, Math.abs(bp.x1 - 0.8) < 0.02 && (await A.ev('videoEl.paused')) && (await B.ev('videoEl.paused'))]);
  const n = await postsOf([A], p0, 'play', 'pause', 'seek'), n0 = await postsOf([A], t0, 'seek'); c.push(['рисование не шлёт пуск, паузу и перемотку', n.n + n0.n === 0]);
  await key(A); c.push(['выключился', (await A.ev(`draw.on===false && getComputedStyle(drawEl).pointerEvents==='none'`)) === true]);
  const d = await delta([A, B]); c.push([`Δ на паузе ${fx(d.d)} с`, d.d < 1]);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 150000 });

def(110, 'смена скорости: у нажавшего и у друга одна и та же, на кнопке и на самом деле', async () => {
  const sc = await scene(['B']); const { A, B } = sc; const c = [];
  // Настоящий клик по меню. log - что видел нажавший между кликом и ответом сервера
  const pick = (X, r) => X.ev(`(()=>{document.querySelector('#cpSpeedMenu button[data-rate="${r}"]').click();return 1})()`);
  const look = (X) => J(X, `[document.getElementById('cpSpeedBtn').textContent, videoEl.playbackRate, [...document.querySelectorAll('#cpSpeedMenu .active')].map(b=>b.dataset.rate).join(), state.room.state.rate||1]`);
  const all = async (r, where) => {
    const bad = [];
    for (const X of [A, B]) { const [text, real, menu, room] = await look(X); if (text !== r + 'x' || Math.abs(real - r) > r * 0.07 || menu !== String(r) || room !== r) bad.push(`${X.name}: кнопка ${text}, идёт ${real}, в меню ${menu || '-'}, комната ${room}`); }
    c.push([`${where} ${r}x${bad.length ? ' (' + bad.join('; ') + ')' : ''}`, !bad.length]);
  };
  // Медленный ответ сервера: раз в секунду сверка успевает сработать, пока новая скорость в пути
  const slow = (X, ms) => X.ev(`(()=>{const f=window.__f0=window.__f0||window.fetch;window.fetch=function(u,o){const b=String(o&&o.body||'');return (/"type":"rate"/.test(b)&&${ms}?new Promise(r=>setTimeout(r,${ms})):Promise.resolve()).then(()=>f.apply(window,[u,o]))};return 1})()`);
  for (const r of [1.25, 1.5, 1.75]) { await pick(A, r); await sleep(1500); await all(r, 'хозяин'); }
  for (const r of [1.5, 1.25]) { await pick(B, r); await sleep(1500); await all(r, 'гость'); }
  for (const X of [A, B]) {
    await slow(X, 1800); const t0 = Date.now(); await pick(X, X === A ? 1.75 : 1.5); const r = X === A ? 1.75 : 1.5;
    await sleep(1500); const [text, real] = await look(X); const back = (await evlog(X, t0)).filter((e) => e[1] === 'ratechange' && Math.abs(e[3] - r) > r * 0.07).length;
    c.push([`${X.name}, ответ через 1,8 с: до ответа ${text}, идёт ${real}, возвратов к старой ${back}`, text === r + 'x' && Math.abs(real - r) < r * 0.07 && back === 0]);
    await sleep(2000); await all(r, 'после ответа'); await slow(X, 0);
  }
  // Быстрые клики, первый запрос дошёл позже второго
  await slow(A, 900); await pick(A, 1.25); await sleep(150); await slow(A, 0); await pick(A, 2); await sleep(2500); await all(2, 'быстрые клики, запросы пришли не по порядку');
  // Новая серия: скорость комнаты прежняя
  await A.ev(`playEpisode('6'); 1`); await Promise.all([A, B].map((X) => waitFor(X, `state.streamEp==='6' && videoEl.readyState>=3 && !videoEl.paused`, 40000))); await sleep(3000); await all(2, 'следующая серия');
  await pick(A, 1); await sleep(4000); await all(1, 'обратно'); const d = await delta([A, B]); c.push([`Δ ${fx(d.d)} с`, d.d < 1]);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 150000 });

def(111, 'плашка комнаты: кто нажал паузу, пуск, скорость, перемотку, серию; скрыть и показать', async () => {
  const sc = await scene(['B']); const { A, B } = sc; const c = [];
  const bar = (X) => X.ev(`document.getElementById('roomBar').innerText.replace(/\\s+/g,' ')`), note = (X) => X.ev(`document.querySelector('#roomBar .room-act')?.textContent||''`);
  // Подпись живёт 4 с, на загруженном компьютере её можно проспать: записываем все
  const rec = (X) => X.ev(`(()=>{window.__notes=[];const f=roomNote;roomNote=function(){f.apply(this,arguments);__notes.push([Date.now(),state.room?.note||''])};return 1})()`);
  const seen = async (X, t0, re, ms = 6000) => { const end = Date.now() + ms; for (;;) { const got = (await J(X, `__notes.filter(n=>n[0]>=${t0}).map(n=>n[1])`)).filter((n) => re.test(n)); if (got.length || Date.now() > end) return got[0] || ''; await sleep(150); } };
  await rec(A); await rec(B);
  const host = await A.ev('roomName()'), guest = await B.ev('roomName()');  // без пароля гость - тоже хозяин с тем же ником
  const act = async (X, Y, who, code, want) => { const t0 = Date.now(); await X.ev(code + '; 1'); const mine = await seen(X, t0, new RegExp('Ты: ' + want)), other = await seen(Y, t0, new RegExp(who + ': ' + want)); c.push([`${want}: у себя "${mine}", у друга "${other}"`, !!mine && !!other]); await sleep(800); };
  await act(A, B, host, `videoEl.pause()`, 'пауза'); await act(B, A, guest, `videoEl.play()`, 'пуск');
  await act(A, B, host, `document.querySelector('#cpSpeedMenu button[data-rate="1.5"]').click()`, 'скорость 1.5x'); await act(B, A, guest, `document.querySelector('#cpSpeedMenu button[data-rate="1"]').click()`, 'скорость 1x');
  await act(B, A, guest, `state.userActAt=Date.now(); videoEl.currentTime=600`, 'перемотка на 10:00');
  await sleep(4000); c.push(['подпись пропадает', (await note(A)) + (await note(B)) === '']);
  // Настоящий клик мышью: плашка не должна быть накрыта зоной клика по видео
  const click = async (X, text) => { await X.ev(`window.scrollBy({ top: document.getElementById('videoWrap').getBoundingClientRect().top - 120, behavior: 'instant' }); 1`); await sleep(300);  // ниже шапки страницы
    const r = await J(X, `(()=>{showControlsTemporarily();const b=[...document.querySelectorAll('#roomBar button')].find(b=>b.textContent.includes('${text}')).getBoundingClientRect();return {x:b.left+b.width/2,y:b.top+b.height/2}})()`);
    for (const type of ['mouseMoved', 'mousePressed', 'mouseReleased']) await X.cmd('Input.dispatchMouseEvent', { type, ...r, button: type === 'mouseMoved' ? 'none' : 'left', clickCount: 1 }); await sleep(300); };
  await click(B, 'Скрыть'); c.push([`скрыта: "${await bar(B)}"`, /^\s*2$/.test(await bar(B)) && !(await B.ev('videoEl.paused'))]);
  await act(A, B, host, `videoEl.pause()`, 'пауза'); await act(A, B, host, `videoEl.play()`, 'пуск');
  await B.cmd('Page.reload'); await sleep(1500); await waitFor(B, `!!(state.room && videoEl.readyState>=3 && !videoEl.paused)`, 60000); await rec(B); c.push(['после F5 скрыта', (await B.ev(`document.getElementById('roomBar').classList.contains('compact')`)) === true]);
  await B.ev('showControlsTemporarily(); 1'); await click(B, '2'); c.push([`показана: "${await bar(B)}"`, /Выйти/.test(await bar(B))]);
  // Автоматика не приписывается человеку
  const t1 = Date.now(); await setSkips(A, [{ type: 'op', start: 700, end: 760 }], true); await A.ev('state.userActAt=Date.now(); videoEl.currentTime = 698; 1'); const skip = await seen(B, t1, /^Автопропуск/, 20000); c.push([`автопропуск: "${skip}"`, !!skip]);
  const t0 = Date.now(); await A.ev('state.userActAt=Date.now(); videoEl.currentTime = videoEl.duration - 6; 1'); const next = await seen(B, t0, /^Серия 6/, 30000); c.push([`автопереход: "${next}"`, !!next]);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 170000 });

// --- Плеер и страница ---
const page = async () => { const A = await open('A', BASE, {}); await waitFor(A, `typeof openAnime==='function' && !!state.me && !!state.data && !!state.home`, 30000); return A; };
const openEp = async (A, id, ep) => { await A.ev(`openAnime('${id}','${ep}'); 1`); return waitFor(A, `videoEl.readyState >= 3 && String(state.anime?.id)==='${id}' && state.streamEp==='${ep}'`, 40000); };
def(97, 'медленный интернет у троих: качество снижается, расхождения нет', async () => {
  const sc = await scene(['B', 'C'], { settle: 1000 }); const { A, B, C } = sc;
  for (const X of sc.all()) await net(X, { down: 250000 });
  const t0 = Date.now(); await A.ev('state.userActAt = Date.now(); videoEl.currentTime += 300; 1');
  let bad = 0, n = 0, max = 0; while (Date.now() - t0 < 45000) { const d = await delta([A, B, C]); n++; if (d.d > 1.5 && Date.now() - t0 > 1500) bad++; if (Date.now() - t0 > 1500) max = Math.max(max, d.d); await sleep(1000); }
  const q = []; for (const X of sc.all()) q.push(await X.ev('getSelectedStream().quality')); const d = await delta([A, B, C]);
  return V(`секунд с Δ>1.5: ${bad} из ${n}, макс ${fx(max)}; в конце Δ ${fx(d.d)}, играют ${d.playing}, качество ${q.join('/')}`, [['Δ>1.5 не дольше 3 с', bad <= 3], ['Δ в конце<1.5', d.d < 1.5]]);
}, { t: 170000 });
def(98, 'предзагрузка следующей серии', async () => {
  const A = await page(); const ok = await openEp(A, '52991', '5');
  await A.ev('state.userActAt=Date.now(); videoEl.play(); videoEl.currentTime = videoEl.duration - 200; 1');
  const got = await waitFor(A, 'segCache.size >= 2', 45000); const segs = await A.ev('segCache.size');
  const mb = await A.ev('+([...segCache.values()].reduce((a,b)=>a+b.byteLength,0)/1048576).toFixed(1)');
  await A.ev(`window.__t0=0; videoEl.addEventListener('playing',()=>{ if(!window.__t1 && state.curEp==='6') window.__t1=Date.now() }); window.__t0=Date.now(); stepEpisode(1); 1`);
  await waitFor(A, '!!window.__t1', 20000); const warm = Number(await A.ev('window.__t1-window.__t0')), left = await A.ev('segCache.size');
  await A.ev(`localStorage.setItem('anime_preload','0'); segCache.clear(); streamPrefetch.clear(); window.__t1=0; videoEl.addEventListener('playing',()=>{ if(!window.__t2 && state.curEp==='9') window.__t2=Date.now() }); window.__t0=Date.now(); playEpisode('9'); 1`);
  await waitFor(A, '!!window.__t2', 30000); const cold = Number(await A.ev('window.__t2-window.__t0'));
  return V(`серия открылась ${ok}; заранее ${segs} кусков, ${mb} МБ; старт следующей ${warm} мс, без предзагрузки ${cold} мс; осталось в кэше ${left}`, [['кусков >= 2', segs >= 2], ['взяты из кэша', left < segs], ['быстрее', warm < cold]]);
}, { t: 170000 });
def(99, 'медленный интернет: качество снижается само, позиция та же', async () => {
  const A = await page(); await openEp(A, '52991', '5'); const q0 = await A.ev('getSelectedStream().quality');
  await A.ev('videoEl.play(); 1'); await net(A, { down: 130000 }); await A.ev('videoEl.currentTime = 600; 1');
  const ok = await waitFor(A, `getSelectedStream().quality !== '${q0}'`, 75000); const q1 = await A.ev('getSelectedStream().quality'), t1 = await A.ev('videoEl.currentTime || state.pendingSeek');
  return V(`${q0} -> ${q1}, место ${fx(t1, 0)} с`, [['снизилось', ok], ['место сохранилось', t1 >= 595 && t1 < 660], ['выбор пользователя прежний', (await A.ev(`localStorage.getItem('anime_def_quality')`)) !== q1]]);
}, { t: 150000 });
def(100, 'источник, раскладка, кнопки, Продолжить', async () => {
  const A = await page(); await openEp(A, '52991', '5'); const c = [];
  await A.ev('videoEl.play(); videoEl.currentTime = 400; 1'); await waitFor(A, 'videoEl.readyState>=3 && !videoEl.seeking', 15000); await sleep(2500);
  await A.ev(`pickSource('anilibria'); 1`); await waitFor(A, `state.streamEp==='5' && videoEl.readyState>=3 && videoEl.currentTime>300`, 20000); const t = Number(await A.ev('videoEl.currentTime'));
  c.push(['смена источника с того же места (' + fx(t, 0) + ')', t > 399 && t < 415]);
  const key = (k, code, o = '') => A.ev(`document.dispatchEvent(new KeyboardEvent('keydown',{key:'${k}',code:'${code}',bubbles:true,cancelable:true${o}})); 1`);
  await A.ev('videoEl.pause(); 1'); await sleep(300); await key('л', 'KeyK'); await sleep(500); c.push(['K в русской раскладке', !(await A.ev('videoEl.paused'))]);
  const t1 = Number(await A.ev('videoEl.currentTime')); await key('s', 'KeyS', ',ctrlKey:true'); await sleep(400); c.push(['Ctrl+S не мотает', Number(await A.ev('videoEl.currentTime')) - t1 < 5]);
  await key('?', 'Slash', ',shiftKey:true'); c.push(['? открывает подсказки', !(await A.ev(`document.getElementById('helpModal').classList.contains('hidden')`))]);
  await key('Escape', 'Escape'); c.push(['Esc закрывает', await A.ev(`document.getElementById('helpModal').classList.contains('hidden')`)]);
  c.push(['источники ответили все', Number(await A.ev(`Object.values(state.sourceData).filter(d=>d.loading).length`)) === 0]);
  await A.ev(`showTab('home'); 1`); await sleep(1200); c.push(['есть в Продолжить', await A.ev(`continueItems().some(h=>String(h.id)==='52991')`)]);
  await A.ev(`document.querySelector('#row-continue .card-rm').click(); 1`); await sleep(1200);
  c.push(['убирается крестиком', !(await A.ev(`(async()=>Object.keys((await apiFetch('/data')).history).includes('52991'))()`)) && !(await A.ev(`!!document.querySelector('#row-continue')`))]);
  await A.ev(`state.data.watched['777']=['3']; state.data.history['777']={id:'777',title:'x',ep:'3',time:1400,duration:1440,episodes:12,updated:1}; state.data.watched['778']=['12']; state.data.history['778']={id:'778',title:'y',ep:'12',time:1400,duration:1440,episodes:12,updated:2}; 1`);
  c.push(['после 3-й предлагает 4-ю, досмотренное скрыто', (await A.ev(`JSON.stringify(continueItems().map(h=>[h.id,h.ep]))`)) === '[["777","4"]]']);
  c.push(['рейтинг', (await A.ev(`[formatScore('6.7300000001'),formatScore(8.06),formatScore('8.00'),formatScore(0)].join('|')`)) === '6.73|8.06|8|']);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 150000 });

def(112, 'новый опенинг показывается один раз; "Продолжить" без досмотренного; порядок озвучек', async () => {
  const c = [], OP = [{ type: 'op', start: 60, end: 150 }];
  const A = await open('A', BASE, { autoSkip: true, skips: OP, media: `/source\\?src=/.test(u)?'&eps=16':''` }); await waitFor(A, `typeof openAnime==='function' && !!state.me && !!state.data && !!state.home`, 30000);
  const go = async (ep, at = 57) => { await A.ev(`state.anime && String(state.anime.id)==='52991' ? playEpisode('${ep}') : openAnime('52991','${ep}'); 1`); await waitFor(A, `state.streamEp==='${ep}' && videoEl.readyState>=3`, 40000);
    await A.ev(`state.extra={id:'52991',voices:[],openings:[1,13]}; state.userActAt=Date.now(); videoEl.currentTime=${at}; videoEl.play(); 1`); await sleep(6000);
    return A.ev(`(videoEl.currentTime>=150?'пропущен':'идёт')+(document.getElementById('cpSkipBtn').classList.contains('hidden')?'':', кнопка')`); };
  const want = async (n, ep, w, at) => { const g = await go(ep, at); c.push([`${n}: ${g}`, g === w]); };
  await want('серия 1', 1, 'идёт, кнопка'); await A.ev(`document.getElementById('cpSkipBtn').click(); 1`); await sleep(700); c.push(['кнопка пропускает', Number(await A.ev('videoEl.currentTime')) >= 149]);
  await want('серия 2', 2, 'пропущен'); await want('серия 13, второй опенинг', 13, 'идёт, кнопка'); await want('серия 14', 14, 'пропущен');
  await A.ev(`localStorage.removeItem('anime_op_52991'); 1`); await want('серия 2, если в первой опенинга не было', 2, 'идёт, кнопка'); await want('серия 5, с середины', 5, 'пропущен');
  const now = `Date.now()/1000`; await A.ev(`state.data.watched={}; state.shikiWatchedMap={'81':12,'82':5,'83':14}; state.shikiList={completed:[{id:'83',status:'completed',episodes_watched:14}]}; state.data.history={'81':{id:'81',title:'a',ep:'11',episodes:12,updated:${now}},'82':{id:'82',title:'b',ep:'3',episodes:12,updated:${now}},'83':{id:'83',title:'c',ep:'9',episodes:0,updated:${now}},'84':{id:'84',title:'d',ep:'12',time:300,episodes:12,updated:${now}}}; 1`);
  const got = await A.ev(`JSON.stringify(continueItems().map(h=>h.id+':'+h.ep).sort())`); c.push([`"Продолжить": ${got}`, got === '["82:6","84:12"]']);
  const v = await A.ev(`state.extra={id:'52991',openings:[1],voices:[{title:'StudioBand',type:'voice',views:62000},{title:'AniLibria',type:'voice',views:249122}]}; sortVoices(['Abc','Studio Band','AniDUB','AniLibria.TV'].map(t=>({title:t,type:'voice',norm:normVoice(t)}))).map(v=>v.title+(v.views?' '+viewsText(v.views):'')).join()`); c.push([`озвучки: ${v}`, v === 'AniLibria.TV 249 тыс.,Studio Band 62 тыс.,AniDUB,Abc']);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 170000 });

def(113, 'рисунки: цвет, стереть у всех, скрыть у себя; пропуск опенингов общий на комнату', async () => {
  const sc = await scene(['B'], { A: { autoSkip: true }, B: { autoSkip: false } }); const { A, B } = sc; const c = [];
  const box = (X) => X.ev(`document.getElementById('chkAutoSkip').checked`), note = (X) => X.ev(`document.querySelector('#roomBar .room-act')?.textContent||''`), who = async (X) => X.ev('roomName()');
  c.push([`комната взяла настройку хозяина: ${await box(A)}/${await box(B)}`, await box(A) && await box(B)]);
  await B.ev(`document.getElementById('chkAutoSkip').click(); 1`); await sleep(700); c.push([`B выключил: ${await box(A)}/${await box(B)}, у A "${await note(A)}", у B "${await note(B)}"`, !(await box(A)) && !(await box(B)) && (await note(A)).includes(`${await who(B)}: пропуск опенингов выключен`) && /Ты: пропуск/.test(await note(B))]);
  await sleep(2500); c.push(['не возвращается', !(await box(A)) && !(await box(B))]);
  await A.ev(`document.getElementById('chkAutoSkip').click(); 1`); await sleep(700); c.push(['A включил у обоих', await box(A) && await box(B)]);
  const line = (X, k) => X.ev(`drawSet(true); draw.sid=Date.now()+${k}; draw.last=null; for(let i=0;i<20;i++) drawMove([[2000+i*200,3000+${k}*1000]]); 1`), cols = (X) => X.ev(`[...draw.people.values()].flatMap(m=>m.lines.filter(l=>l.pts.length).map(l=>l.color)).sort().join()`);
  await A.ev(`drawSet(true); document.querySelectorAll('#drawBar button')[3].click(); 1`); await line(A, 1); await A.ev(`document.querySelectorAll('#drawBar button')[7].click(); 1`); await line(A, 2); await B.ev(`localStorage.setItem('anime_draw_color',6)`); await line(B, 3); await sleep(900);
  const want = '#111111,#5cf08a,#ffffff', ca = await cols(A), cb = await cols(B); c.push([`цвета: A ${ca}, B ${cb}`, ca === want && cb === want]);
  const px = (X) => X.ev(`(()=>{if(!drawEl.width||getComputedStyle(drawEl).display==='none')return 0;const d=drawEl.getContext('2d').getImageData(0,0,drawEl.width,drawEl.height).data;let n=0;for(let i=3;i<d.length;i+=4)if(d[i]>200)n++;return n})()`);
  c.push(['видно у обоих', await px(A) > 50 && await px(B) > 50]);
  await B.ev(`drawSet(false); document.getElementById('cpDrawHide').click(); 1`); await sleep(200); c.push(['B скрыл у себя, у A осталось', await px(B) === 0 && await px(A) > 50]);
  await B.ev(`document.getElementById('cpDrawHide').click(); 1`); await line(A, 4); await line(B, 5); await sleep(700); c.push(['B вернул', await px(B) > 50]);
  await B.ev(`document.querySelector('#drawBar .wide').click(); 1`); await sleep(500); c.push([`B стёр всё: ${await px(A)}/${await px(B)}, у A "${await note(A)}"`, await px(A) === 0 && await px(B) === 0 && (await note(A)).includes('рисунки стёрты')]);
  await line(A, 6); await sleep(700); c.push(['после этого рисуется снова', await px(B) > 50]);
  await A.ev('drawSet(false); 1'); await B.ev(`leaveRoom(); 1`); await sleep(400); c.push(['B вышел - своя настройка вернулась', !(await box(B)) && await box(A)]);
  const d = await A.ev('!videoEl.paused'); c.push(['видео идёт', d]);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 130000 });

def(114, 'карточка "Сейчас играет": название, серия, постер, время, кнопки работают и на комнату', async () => {
  const sc = await scene(['B']); const { A, B } = sc; const c = [];
  await A.ev(`window.__h={}; { const s=MediaSession.prototype.setActionHandler; MediaSession.prototype.setActionHandler=function(n,f){ __h[n]=f; return s.call(this,n,f) }; const q=MediaSession.prototype.setPositionState; MediaSession.prototype.setPositionState=function(p){ window.__pos=p; return q.call(this,p) } } nowPlaying(); 1`);
  const m = await J(A, `({t:navigator.mediaSession.metadata.title,a:navigator.mediaSession.metadata.artist,i:navigator.mediaSession.metadata.artwork[0].src,name:state.anime.russian,doc:document.title,s:navigator.mediaSession.playbackState})`);
  c.push([`${m.t} | ${m.a} | ${m.i} | ${m.doc}`, m.t === m.name && /^Серия 5 из \d+ · ./.test(m.a) && /^https?:/.test(m.i) && m.doc.includes(m.name) && m.s === 'playing']);
  await A.ev(`__h.seekto({seekTime:700}); 1`); await sleep(5000); const d = await delta([A, B]); c.push([`перемотка из карточки у обоих: ${d.pos.map((x) => fx(x, 0)).join('/')}, карточка ${await A.ev('Math.round(__pos.position)')}`, d.pos.every((x) => x > 699 && x < 712) && Math.abs(Number(await A.ev('__pos.position')) - 700) < 12]);
  await A.ev(`__h.pause(); 1`); await sleep(1500); c.push(['пауза у обоих', await A.ev('videoEl.paused') && await B.ev('videoEl.paused') && await A.ev(`navigator.mediaSession.playbackState==='paused'`)]);
  await A.ev(`__h.play(); 1`); await waitPlaying([A, B], 15000); await A.ev(`__h.nexttrack(); 1`); const ok = await Promise.all([A, B].map((X) => waitFor(X, `state.streamEp==='6' && !videoEl.paused && videoEl.readyState>=3`, 40000))); await sleep(500);
  c.push([`следующая серия: ${ok.join('/')}, ${await A.ev('navigator.mediaSession.metadata.artist')}`, ok.every(Boolean) && /^Серия 6/.test(await A.ev('navigator.mediaSession.metadata.artist'))]);
  await A.ev(`showTab('home'); 1`); c.push(['на главной заголовок обычный', await A.ev('document.title') === 'AniMax']);
  return V(c.map((x) => (x[1] ? '+ ' : '- ') + x[0]).join('; '), c);
}, { t: 130000 });

// ---------- запуск ----------
async function runCase(c) {
  const run = { dead: false, live: [] };
  let timer; let res;
  try {
    res = await Promise.race([
      ALS.run(run, () => c.fn()),
      new Promise((_, rej) => { timer = setTimeout(() => rej(new Error(`таймаут ${c.t / 1000} с`)), c.t); }),
    ]);
  } catch (e) { res = { pass: false, info: 'ошибка: ' + String(e.message || e).slice(0, 250) }; }
  clearTimeout(timer); run.dead = true;
  for (const X of run.live) await disposeX(X);
  return res;
}

def(115, 'картинка в картинке: пауза из медиа-сессии при скрытой вкладке, пауза браузера не уходит, перемотка +10 с без клика', async () => {
  const sc = await scene(['B', 'C']); const { A, B, C } = sc;
  const hide = (X, on) => X.ev(`Object.defineProperty(document,'hidden',{configurable:true,get:()=>${on}}); Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>'${on ? 'hidden' : 'visible'}'}); document.dispatchEvent(new Event('visibilitychange')); 1`);
  const playing = async () => (await A.ev('videoEl.paused')) === false && (await C.ev('videoEl.paused')) === false;
  // Браузер ставит паузу в скрытой вкладке (сворачивание, звонок) - в комнату не уходит, ни сразу, ни через 3 с
  await hide(B, true); await B.ev('state.userActAt = 0; videoEl.pause(); 1'); await sleep(2500); const auto1 = await playing();
  await B.ev('videoEl.play().catch(()=>{}); 1'); await sleep(3000);
  await B.ev('state.userActAt = 0; videoEl.pause(); 1'); await sleep(2500); const auto2 = await playing();
  await B.ev('videoEl.play().catch(()=>{}); 1'); await sleep(3000);
  // Кнопка паузы картинки в картинке Chrome идёт через медиа-сессию - настоящая пауза
  const t0 = Date.now(); await B.ev('state.userActAt = state.mediaActAt = Date.now(); videoEl.pause(); 1'); const lat = {};
  await Promise.all([A, C].map(async (X) => { while (Date.now() - t0 < 6000) { if ((await X.ev('videoEl.paused')) === true) { lat[X.name] = Date.now() - t0; return; } await sleep(50); } }));
  await B.ev('state.userActAt = state.mediaActAt = Date.now(); videoEl.play().catch(()=>{}); 1'); await sleep(4000); const resumed = await playing();
  // Перемотка +10 с кнопкой картинки в картинке Firefox: прямо в видео, без клика по странице
  const target = Number(await B.ev('videoEl.currentTime')) + 10;
  await B.ev(`state.userActAt = 0; videoEl.currentTime = ${target}; 1`); await sleep(4000);
  await hide(B, false); const d = await delta([A, B, C]);
  return V(`пауза браузера не ушла: сразу ${auto1}, через 3 с ${auto2}; пауза из медиа-сессии у A за ${lat.A ? sec(lat.A) : 'нет'} с, C ${lat.C ? sec(lat.C) : 'нет'} с; play снова у всех: ${resumed}; после +10 с позиции ${d.pos.map((p) => fx(p, 1)).join('/')} (цель ${fx(target, 1)}), Δ ${fx(d.d)} с`,
    [['пауза браузера сразу не ушла', auto1], ['пауза браузера через 3 с не ушла', auto2], ['пауза A<2', lat.A < 2000], ['пауза C<2', lat.C < 2000], ['play у всех', resumed], ['все перемотаны', d.pos.every((p) => Number(p) > target - 2)], ['Δ<1.5', d.d < 1.5]]);
});

const results = [];
function cleanupAll() { killServer(); }
process.on('exit', cleanupAll);
process.on('SIGINT', () => { cleanupAll(); process.exit(130); });
process.on('unhandledRejection', () => {});

const want = process.argv[2] ? process.argv[2].split(',').map((x) => Number(x.trim())).filter(Boolean) : Object.keys(CASES).map(Number);
const list = want.filter((n) => CASES[n]).sort((a, b) => a - b);
const unknown = want.filter((n) => !CASES[n]);
if (unknown.length) console.log('нет такого кейса в run.mjs:', unknown.join(','));

try { await (await fetch(`http://127.0.0.1:${P}/json/version`)).json(); } catch { console.log(`Edge на порту ${P} недоступен`); process.exit(2); }
if (!EXTERNAL) {
  try { fs.rmSync(DATA, { recursive: true, force: true }); } catch {}
  await startServer();
  console.log('сервер поднят:', BASE);
}
for (const n of list) {
  const c = CASES[n]; const t0 = Date.now();
  const r = await runCase(c);
  const st = r.skip ? 'SKIP' : r.pass ? 'PASS' : 'FAIL';
  results.push({ n, name: c.name, st, info: r.info });
  console.log(`${n}. ${c.name}: ${st} - ${r.info} [${sec(Date.now() - t0)} с]`);
}
const cnt = (s) => results.filter((x) => x.st === s).length;
console.log(`\nИтого: PASS ${cnt('PASS')}, FAIL ${cnt('FAIL')}, SKIP ${cnt('SKIP')} из ${results.length}`);
if (cnt('FAIL')) console.log('FAIL:', results.filter((x) => x.st === 'FAIL').map((x) => `${x.n} (${x.name})`).join('; '));
if (cnt('SKIP')) console.log('SKIP:', results.filter((x) => x.st === 'SKIP').map((x) => `${x.n}: ${x.info}`).join('; '));
killServer();
process.exit(0);
