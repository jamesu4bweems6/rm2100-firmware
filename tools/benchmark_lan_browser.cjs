// Two independent Chromium pages. Time from acceptance until the verified Blob is ready.
// LAN_TRANSFER_URL=http://192.168.1.1:8080/ MIB=64 RUNS=3 node tools/benchmark_lan_browser.cjs
'use strict';
const { chromium } = require('playwright');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const crypto = require('node:crypto');
const assert = require('node:assert/strict');
const url = process.env.LAN_TRANSFER_URL || 'http://127.0.0.1:8765/';
const size = Number(process.env.MIB || 32) * 1048576;
const runs = Number(process.env.RUNS || 3);
const hash = bytes => crypto.createHash('sha256').update(bytes).digest('hex');

async function pageFor(browser, name, mode, script) {
  const page = await browser.newPage({ acceptDownloads: true });
  await page.addInitScript(([name, mode, forceRelay]) => {
    localStorage.setItem('lt-name', name);
    localStorage.setItem('lt-autosave', '0');
    localStorage.setItem('lt-stream', mode === 'stream' ? '1' : '0');
    if (mode === 'stream' && forceRelay) delete window.RTCPeerConnection;
  }, [name, mode, !!script]);
  if (script) await page.route('**/app.js*', route => route.fulfill({ path: script, contentType: 'text/javascript' }));
  await page.goto(url);
  return page;
}

async function measure(browser, file, digest, mode, script) {
  const id = crypto.randomBytes(4).toString('hex');
  const a = await pageFor(browser, 'send-' + id, mode, script);
  const b = await pageFor(browser, 'recv-' + id, mode, script);
  try {
    const target = a.locator('.peer', { hasText: 'recv-' + id });
    await b.locator('.peer', { hasText: 'send-' + id }).waitFor();
    if (mode === 'stream') await b.locator('#ls-receive').waitFor();
    const chooser = a.waitForEvent('filechooser');
    await target.locator('.btn.primary').click();
    await (await chooser).setFiles(file);
    const dialog = b.locator('.dialog', { hasText: 'send-' + id });
    await dialog.waitFor();
    const card = b.locator('.xfer[data-dir="in"]').first();
    assert.match(await card.locator('.xfer-meta').innerText(), mode === 'stream' ? /LocalSend/ : /直连/);
    const ms = await card.evaluate(el => new Promise((resolve, reject) => {
      const start = performance.now();
      const observer = new MutationObserver(() => {
        if (el.dataset.state === 'done') resolve(performance.now() - start);
        else if (el.dataset.state === 'active') return;
        else reject(new Error(el.innerText));
        observer.disconnect();
      });
      observer.observe(el, { attributes: true, attributeFilter: ['data-state'] });
      document.querySelector('.dialog .btn.primary').click();
    }));
    const download = b.waitForEvent('download');
    await card.locator('.xfer-files button').first().click();
    assert.equal(hash(await fs.readFile(await (await download).path())), digest);
    await a.locator('.xfer[data-dir="out"][data-state="done"]').waitFor();
    return +(size / ms / 1000).toFixed(2);
  } finally {
    await Promise.all([a.close(), b.close()]);
  }
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_BIN || undefined });
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'lt-perf-'));
  try {
    const file = path.join(dir, 'random.bin');
    const bytes = crypto.randomBytes(size);
    await fs.writeFile(file, bytes);
    const digest = hash(bytes);
    const versions = process.env.BASELINE_JS ? [process.env.BASELINE_JS, null] : [null];
    for (const mode of (process.env.MODES || 'p2p,stream').split(',')) {
      const results = new Map(versions.map(v => [v, []]));
      for (let i = 0; i < runs; i++) {
        for (const script of versions) {
          const speed = await measure(browser, file, digest, mode, script);
          results.get(script).push(speed);
          console.log(mode, script ? 'baseline' : 'current', i + 1, speed, 'MB/s SHA-256 OK');
        }
        versions.reverse();
      }
      for (const [script, values] of results) {
        values.sort((a,b) => a-b);
        console.log(mode, script ? 'baseline' : 'current', 'median', (values[Math.floor((runs-1)/2)]+values[Math.floor(runs/2)])/2, 'MB/s');
      }
    }
  } finally {
    await browser.close();
    await fs.rm(dir, { recursive: true, force: true });
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
