// Optional isolated Chrome test. Requires Node 22+, Python, cryptography and ffmpeg.
import {spawn} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'media-source-01-'));
const chrome = process.env.CHROME || 'chrome';
const python = process.env.PYTHON || 'python';
const env = {...process.env, PYTHONPATH:process.cwd(), PYTHONDONTWRITEBYTECODE:'1'};
const server = spawn(python, ['tests/fixtures/photokit_browser_server.py', root], {env, stdio:'ignore'});
let browser, socket;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(fn, label) {
  for (let n = 0; n < 200; n++) {
    try { const value = await fn(); if (value) return value; } catch (_) {}
    await sleep(100);
  }
  throw new Error('Timed out: ' + label);
}
try {
  const port = await until(() => fs.existsSync(path.join(root, 'port')) &&
    fs.readFileSync(path.join(root, 'port'), 'utf8'), 'synthetic server');
  browser = spawn(chrome, ['--headless=new', '--disable-background-networking', '--no-first-run',
    '--no-default-browser-check', '--ignore-certificate-errors', '--remote-debugging-port=0',
    '--user-data-dir=' + path.join(root, 'chrome'), 'about:blank'], {stdio:'ignore'});
  const debug = await until(() => {
    const file = path.join(root, 'chrome', 'DevToolsActivePort');
    return fs.existsSync(file) && fs.readFileSync(file, 'utf8').split('\n')[0];
  }, 'Chrome debugger');
  const targets = await until(async () => {
    const response = await fetch('http://127.0.0.1:' + debug + '/json/list');
    return (await response.json()).find(x => x.type === 'page');
  }, 'Chrome page');
  socket = new WebSocket(targets.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let id = 0;
  const pending = new Map();
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.id && pending.has(message.id)) {
      const {resolve, reject} = pending.get(message.id);
      pending.delete(message.id);
      if (message.error) reject(new Error(message.error.message)); else resolve(message.result);
    }
  };
  function send(method, params = {}) {
    const key = ++id;
    return new Promise((resolve, reject) => {
      pending.set(key, {resolve, reject});
      socket.send(JSON.stringify({id:key, method, params}));
      setTimeout(() => { if (pending.delete(key)) reject(new Error('CDP timeout')); }, 15000).unref();
    });
  }
  async function evaluate(expression) {
    const result = await send('Runtime.evaluate', {expression, awaitPromise:true, returnByValue:true});
    if (result.exceptionDetails) throw new Error('Browser evaluation failed');
    return result.result.value;
  }
  await send('Page.enable');
  await send('Page.navigate', {url:'https://127.0.0.1:' + port + '/'});
  await until(() => evaluate("document.querySelector('#photo-source-access') && !document.querySelector('#photo-source-access').hidden"), 'source control');
  await evaluate("document.querySelector('#photo-source-access').click(); document.querySelector('#photo-source-token').value='synthetic-explorer'; document.querySelector('#photo-source-form').requestSubmit(); true");
  await until(() => evaluate("document.querySelector('#photo-source-access').dataset.connected === '1'"), 'source session');
  await until(() => evaluate("[...document.querySelectorAll('#projects .pill')].some(x=>x.textContent.includes('Apple-Photos'))"), 'Apple project');
  await evaluate("[...document.querySelectorAll('#projects .pill')].find(x=>x.textContent.includes('Apple-Photos')).click(); true");
  await until(() => evaluate("document.querySelectorAll('#media-list .file-card').length === 18"), '18 synthetic cards');
  async function playFirst() {
    return evaluate(`(async()=>{const card=document.querySelector('#media-list .file-card');card.querySelector('button').click();
      const v=document.querySelector('#video-player');v.muted=true;
      const frame=new Promise((resolve,reject)=>{v.requestVideoFrameCallback(()=>resolve(true));setTimeout(()=>reject(Error('frame timeout')),8000)});
      await v.play();await frame;return {width:v.videoWidth,height:v.videoHeight};})()`);
  }
  const photo = await playFirst();
  const seek = await evaluate(`(async()=>{const v=document.querySelector('#video-player');v.currentTime=1;await new Promise(r=>v.addEventListener('seeked',r,{once:true}));return v.currentTime;})()`);
  await evaluate("[...document.querySelectorAll('#projects .pill')].find(x=>x.textContent.includes('Local')).click(); true");
  await until(() => evaluate("document.querySelectorAll('#media-list .file-card').length === 1"), 'local project');
  const local = await playFirst();
  console.log(JSON.stringify({evidence:'synthetic actual Chrome', photo_cards:18, photo_frame:photo,
    seek_seconds:seek, local_frame:local, production_verified:false}));
} finally {
  if (socket) socket.close();
  if (browser) browser.kill();
  server.kill();
  await sleep(500);
  if (path.dirname(root) === os.tmpdir() && path.basename(root).startsWith('media-source-01-')) {
    try { fs.rmSync(root, {recursive:true, force:true, maxRetries:3, retryDelay:200}); } catch (_) {}
  }
}
