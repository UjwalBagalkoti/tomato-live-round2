// Real Chrome checks against an isolated local server and temporary database.
const { chromium } = require('playwright');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const http = require('node:http');
const assert = require('node:assert/strict');

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
function probe(url) {
  return new Promise(resolve => {
    const request = http.get(url, response => {
      response.resume();
      response.on('end', () => resolve(response.statusCode === 200));
    });
    request.on('error', () => resolve(false));
    request.setTimeout(1000, () => request.destroy());
  });
}
async function freePort() {
  const server = net.createServer();
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  await new Promise(resolve => server.close(resolve));
  return port;
}

async function main() {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'tomato-browser-'));
  const port = await freePort();
  const base = 'http://127.0.0.1:' + port;
  const server = spawn(process.env.PYTHON || 'python', ['-m', 'tomato.server', '--demo'], {
    cwd: path.join(__dirname, '..'),
    env: { ...process.env, PORT: String(port), TOMATO_DB: path.join(directory, 'browser.sqlite3') },
    stdio: ['ignore', 'ignore', 'pipe']
  });
  let output = '', browser;
  server.stderr.on('data', chunk => { output = (output + chunk).slice(-8000); });
  try {
    let ready = false;
    for (let i = 0; i < 100; i++) {
      if (server.exitCode !== null) throw Error('Server exited: ' + output);
      ready = await probe(base + '/demo');
      if (ready) break;
      await sleep(100);
    }
    assert.ok(ready, 'Local server did not start: ' + output);
    const channel = process.env.BROWSER_CHANNEL || 'chrome';
    browser = await chromium.launch(channel === 'chromium' ? { headless: true } : { channel, headless: true });
    const desktop = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    const errors = [];
    desktop.on('pageerror', error => errors.push(error.message));
    await desktop.goto(base + '/demo');
    await desktop.locator('#start').click();
    await desktop.waitForFunction(() => document.querySelector('#orderInput').value.length > 0);
    const id = await desktop.locator('#orderInput').inputValue();
    await desktop.waitForFunction(() => document.querySelector('#status').textContent === 'DELIVERED', null, { timeout: 40000 });
    await desktop.locator('#loadReplay').click();
    await desktop.waitForFunction(() => !document.querySelector('#replayPosition').disabled);
    await desktop.locator('#playReplay').click();
    await desktop.locator('#playReplay').click();
    await desktop.locator('#supportForm input').fill('What is the ETA?');
    await desktop.locator('#supportForm button').click();
    await desktop.waitForFunction(() => document.querySelector('#answer').textContent.includes('estimate'));
    assert.equal(await desktop.locator('#connection').textContent(), 'Finished');
    assert.ok(await desktop.evaluate(() => document.documentElement.scrollWidth <= innerWidth));

    const mobileContext = await browser.newContext({
      viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2
    });
    const mobile = await mobileContext.newPage();
    mobile.on('pageerror', error => errors.push(error.message));
    await mobile.goto(base + '/demo?order=' + encodeURIComponent(id));
    await mobile.waitForFunction(() => document.querySelector('#status').textContent === 'DELIVERED');
    await mobile.locator('#loadReplay').click();
    await mobile.waitForFunction(() => !document.querySelector('#replayPosition').disabled);
    assert.ok(await mobile.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Mobile layout overflows');
    assert.match(await mobile.locator('#replayDetails').textContent(), /PLACED/);
    if (process.env.BROWSER_ARTIFACT_DIR) {
      const artifacts = path.resolve(process.env.BROWSER_ARTIFACT_DIR);
      fs.mkdirSync(artifacts, { recursive: true });
      await desktop.screenshot({ path: path.join(artifacts, 'desktop.png'), fullPage: true });
      await mobile.screenshot({ path: path.join(artifacts, 'mobile.png'), fullPage: true });
    }
    await desktop.locator('#start').click();
    await desktop.waitForFunction(old => document.querySelector('#orderInput').value !== old, id);
    await desktop.locator('#cancel').click();
    await desktop.locator('#confirmCancel').click();
    await desktop.waitForFunction(() => document.querySelector('#status').textContent === 'CANCELLED');
    assert.deepEqual(errors, []);
    await mobileContext.close();
    console.log('Chrome desktop and mobile workflows passed.');
  } finally {
    if (browser) await browser.close();
    if (server.exitCode === null) {
      const ended = new Promise(resolve => server.once('exit', resolve));
      server.kill();
      await Promise.race([ended, sleep(5000)]);
    }
    fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
