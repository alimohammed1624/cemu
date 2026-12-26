// Drives a real headless Chromium against a cemu machine, with no npm packages.
// The address (which holds the access code) is read from the file named by
// CEMU_URL_FILE, so that it never shows up in a process list.
//
//   node browser.mjs [--shot FILE] [--click X,Y] [--type TEXT] [--keep SECONDS]
//
// X and Y are fractions of the picture (0..1). Prints one JSON object.
import { spawn } from 'node:child_process';
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const args = process.argv.slice(2);
const steps = [];
let shot = '', keep = 0;
for (let i = 0; i < args.length; i += 2) {
  const [k, v] = [args[i], args[i + 1]];
  if (k === '--shot') shot = v;
  else if (k === '--keep') keep = Number(v);
  else if (['--click', '--type', '--key', '--wait'].includes(k)) steps.push([k.slice(2), v]);
  else throw new Error(`unknown option ${k}`);
}
const url = readFileSync(process.env.CEMU_URL_FILE, 'utf8').trim();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const profile = mkdtempSync(join(tmpdir(), 'cemu-test-browser-'));
const browser = spawn(process.env.CHROMIUM || 'chromium', [
  '--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
  '--no-first-run', '--no-default-browser-check', '--disable-extensions',
  '--autoplay-policy=no-user-gesture-required', '--window-size=1920,1080',
  '--disable-background-networking', ...(process.env.CHROMIUM_FLAGS || '').split(' ').filter(Boolean), 'about:blank',
], { stdio: ['ignore', 'ignore', 'pipe'], detached: true });

let code = 1;
try {
  const ws = await new Promise((res, rej) => {
    let buf = '';
    browser.stderr.on('data', (d) => {
      buf += d;
      const m = buf.match(/DevTools listening on (ws:\S+)/);
      if (m) res(m[1]);
    });
    browser.on('exit', () => rej(new Error('browser exited: ' + buf.slice(-500))));
    setTimeout(() => rej(new Error('browser did not start')), 20000);
  });
  const sock = new WebSocket(ws);
  await new Promise((r, j) => { sock.onopen = r; sock.onerror = j; });
  let id = 0; const pending = new Map(); const logs = [];
  sock.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p[1](new Error(m.error.message)) : p[0](m.result); }
    else if (process.env.CEMU_TRACE && /^Network\.(requestWillBeSent$|responseReceived$|webSocket)/.test(m.method)) {
      const q = m.params; console.error(m.method, q.request ? [q.request.method, q.request.url, q.request.postData].join(' ') : q.response?.payloadData ?? [q.response?.status, q.response?.url || q.url].join(' '));
      if (/\/api\//.test(q.response?.url || '')) setTimeout(() => send('Network.getResponseBody', { requestId: q.requestId }).then((b) => console.error('BODY', b.body), (e) => console.error('BODY', e.message)), 500);
    } else if (m.method === 'Runtime.exceptionThrown') logs.push(m.params.exceptionDetails.text);
  };
  let session;
  const send = (method, params = {}) => new Promise((r, j) => {
    pending.set(++id, [r, j]);
    sock.send(JSON.stringify({ id, method, params, sessionId: session }));
  });
  const { targetInfos } = await send('Target.getTargets');
  const page = targetInfos.find((t) => t.type === 'page');
  session = (await send('Target.attachToTarget', { targetId: page.targetId, flatten: true })).sessionId;
  await send('Page.enable'); await send('Runtime.enable'); if (process.env.CEMU_TRACE) await send('Network.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
  // Remember the peer connections the page makes, to read their statistics.
  await send('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
    const O = window.RTCPeerConnection; window.__pcs = [];
    window.RTCPeerConnection = class extends O { constructor(...a) { super(...a); window.__pcs.push(this); } };
  })()` });
  const js = async (expression) => {
    const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result.value;
  };
  const stats = () => js(`(async () => {
    const out = { pcs: window.__pcs.length };
    for (const pc of window.__pcs) {
      out.state = pc.connectionState; out.ice = pc.iceConnectionState;
      const s = await pc.getStats(); const by = {}; s.forEach((v) => { by[v.id] = v; });
      s.forEach((v) => {
        if (v.type === 'inbound-rtp' && v.kind === 'video') { out.frames = v.framesDecoded; out.width = v.frameWidth; out.height = v.frameHeight; out.fps = v.framesPerSecond; out.codec = by[v.codecId]?.mimeType; out.decoder = v.decoderImplementation; out.videoBytes = v.bytesReceived; }
        if (v.type === 'inbound-rtp' && v.kind === 'audio') { out.audioBytes = v.bytesReceived; out.audioEnergy = v.totalAudioEnergy; out.audioLevel = v.audioLevel; }
        if (v.type === 'candidate-pair' && v.state === 'succeeded' && v.nominated) { const l = by[v.localCandidateId], r = by[v.remoteCandidateId]; out.pair = { protocol: r?.protocol, local: l?.candidateType, remote: r?.candidateType, remotePort: r?.port }; }
        if (v.type === 'local-candidate') (out.localCandidates ||= []).push(v.candidateType + '/' + v.protocol + '/' + v.networkType);
        if (v.type === 'remote-candidate') (out.remoteCandidates ||= []).push(v.candidateType + '/' + v.protocol + '/' + v.port);
      });
    }
    return out; })()`);
  // A small hash of the decoded picture: it proves that pixels change.
  const hash = () => js(`(() => { const v = [...document.querySelectorAll('video')].find((v) => v.videoWidth);
    if (!v) return null; const c = document.createElement('canvas'); c.width = 320; c.height = 180;
    const g = c.getContext('2d'); g.drawImage(v, 0, 0, 320, 180); const d = g.getImageData(0, 0, 320, 180).data;
    let h = 5381, sum = 0; for (let i = 0; i < d.length; i += 4) { h = (h * 33 + d[i] + d[i + 1] * 3 + d[i + 2] * 7) >>> 0; sum += d[i] + d[i + 1] + d[i + 2]; }
    return { h, mean: Math.round(sum / (320 * 180 * 3)) }; })()`);
  await send('Page.navigate', { url });
  const t0 = Date.now(); let s = {};
  while (Date.now() - t0 < Number(process.env.CONNECT_TIMEOUT || 25) * 1000) {
    await sleep(500);
    s = await stats().catch(() => ({}));
    if (s.frames > 5) break;
  }
  const result = { connectMs: Date.now() - t0 };
  const hashes = [];
  if (s.frames > 5) {
    for (let i = 0; i < 6; i++) { hashes.push(await hash()); await sleep(300); }
    const rect = await js(`(() => { const v = [...document.querySelectorAll('video')].find((v) => v.videoWidth); const r = v.getBoundingClientRect();
      const k = Math.min(r.width / v.videoWidth, r.height / v.videoHeight), w = v.videoWidth * k, h = v.videoHeight * k;
      return { x: r.x + (r.width - w) / 2, y: r.y + (r.height - h) / 2, w, h }; })()`);
    for (const [k, v] of steps) {
      if (k === 'wait') await sleep(Number(v) * 1000);
      if (k === 'click') {
        const [fx, fy] = v.split(',').map(Number); const x = rect.x + rect.w * fx, y = rect.y + rect.h * fy;
        await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: x - 9, y: y - 9 });
        await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y }); await sleep(150);
        await send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', buttons: 1, clickCount: 1 }); await sleep(60);
        await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
        await sleep(400);
      }
      if (k === 'type' || k === 'key') for (const ch of k === 'key' ? [v] : v) {
        const e = keyEvent(ch);
        await send('Input.dispatchKeyEvent', { type: 'keyDown', ...e }); await sleep(15);
        await send('Input.dispatchKeyEvent', { type: 'keyUp', ...e }); await sleep(15);
      }
    }
    await sleep(500 + keep * 1000);
    if (shot) writeFileSync(shot, Buffer.from((await send('Page.captureScreenshot', { format: 'png' })).data, 'base64'));
  }
  Object.assign(result, await stats());
  result.differentFrames = new Set(hashes.map((x) => x?.h)).size;
  result.brightness = hashes.at(-1)?.mean ?? null;
  if (!(s.frames > 5)) {
    result.pageText = (await js('document.body.innerText')).replace(/\s+/g, ' ').slice(0, 300);
    if (shot) writeFileSync(shot, Buffer.from((await send('Page.captureScreenshot', { format: 'png' })).data, 'base64'));
  }
  if (logs.length) result.exceptions = logs.slice(0, 5);
  console.log(JSON.stringify(result, null, 1));
  code = s.frames > 5 ? 0 : 2;
} catch (e) {
  console.error('browser.mjs: ' + e.message.replaceAll(url || '\0', '<address>'));
} finally {
  browser.removeAllListeners('exit');
  // Chromium's helper processes outlive it for a moment and still write to the
  // profile, so wait for the whole process group before deleting that.
  const signal = (s) => { try { return process.kill(-browser.pid, s); } catch { return false; } };
  signal('SIGTERM');
  for (let i = 0; i < 100 && signal(0); i++) { if (i === 60) signal('SIGKILL'); await sleep(50); }
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5 }); } catch (e) { console.error(`browser.mjs: ${profile} is left: ${e.code}`); }
}
process.exit(code);

function keyEvent(ch) {
  const named = { Enter: ['Enter', 13, '\r'], Escape: ['Escape', 27], '\n': ['Enter', 13, '\r'], ' ': ['Space', 32, ' '], '/': ['Slash', 191, '/'], '-': ['Minus', 189, '-'], '.': ['Period', 190, '.'] };
  if (named[ch]) { const [c, vk, text] = named[ch]; return { key: ch === '\n' ? 'Enter' : ch, code: c, windowsVirtualKeyCode: vk, text }; }
  if (/[a-z]/.test(ch)) return { key: ch, code: 'Key' + ch.toUpperCase(), windowsVirtualKeyCode: ch.toUpperCase().charCodeAt(0), text: ch };
  if (/[0-9]/.test(ch)) return { key: ch, code: 'Digit' + ch, windowsVirtualKeyCode: ch.charCodeAt(0), text: ch };
  throw new Error(`no key mapping for ${JSON.stringify(ch)}`);
}
