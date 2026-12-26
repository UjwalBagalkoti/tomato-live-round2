// Dashboard interaction tests using Node's built-in test runner and a small DOM stub.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'tomato', 'dashboard.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
const flush = () => new Promise(resolve => setImmediate(resolve));

class Element {
  constructor() {
    this.children = [];
    this.style = {};
    this.dataset = {};
    this.classList = { add() {} };
    this.textContent = '';
  }
  append(...items) { this.children.push(...items); }
  prepend(...items) { this.children.unshift(...items); }
  replaceChildren(...items) { this.children = items; }
  setAttribute(name, value) { this[name] = value; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  get lastChild() { return { remove: () => this.children.pop() }; }
}

function setup() {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const sources = [], calls = [];
  let status = 'READY';
  class Source {
    constructor(url) { this.url = url; this.handlers = {}; sources.push(this); }
    addEventListener(kind, handler) { this.handlers[kind] = handler; }
    close() { this.closed = true; }
    emit(kind, data) { this.handlers[kind]({ data: JSON.stringify(data) }); }
  }
  const document = {
    getElementById: get, querySelectorAll: () => [],
    createElement: () => new Element(), createElementNS: () => new Element(),
    createTextNode: text => ({ textContent: text })
  };
  const location = { href: 'http://localhost/demo' };
  const history = { replaceState: (_, __, url) => { location.href = String(url); } };
  const fetch = async (url, options = {}) => {
    calls.push({ url, options });
    let data;
    if (url.includes('/history?')) {
      const later = url.includes('after=1&');
      data = { events: [{ seq: later ? 2 : 1, kind: 'status', at: 100,
        data: { status: later ? 'READY' : 'PLACED', location: null } }],
        next_after: later ? 2 : 1, has_more: !later, through: 2 };
    } else if (url.endsWith('/timeline')) {
      data = { milestones: [{ milestone: status, at: 100 }], dispatch_seconds: 1,
        delivery_seconds: null, location_updates: 2 };
    } else if (url.endsWith('/status')) {
      status = JSON.parse(options.body).status;
      data = { status };
    } else if (url === '/api/support/ask') {
      data = { answer: 'Recorded answer' };
    } else {
      data = { id: 'o1', status, rider_id: 'r1', pickup: { lat: 1, lng: 1 },
        dropoff: { lat: 1.01, lng: 1.01 } };
    }
    return { ok: true, json: async () => data };
  };
  const context = vm.createContext({ document, location, history, fetch, EventSource: Source,
    URL, Date, setInterval, clearInterval, setTimeout, clearTimeout });
  vm.runInContext(script, context);
  return { get, sources, calls, context, location };
}

test('follow renders tracking, summary and closes a finished stream', async () => {
  const app = setup();
  await vm.runInContext("follow('o1')", app.context);
  assert.match(app.location.href, /order=o1/);
  const source = app.sources[0];
  source.emit('snapshot', { status: 'READY', rider_id: 'r1', location: null, eta_minutes: 4 });
  await flush();
  assert.equal(app.get('eta').textContent, '4 min');
  assert.equal(app.get('locationCount').textContent, 2);
  assert.equal(app.get('cancel').disabled, false);
  source.emit('status', { status: 'DELIVERED', rider_id: 'r1', location: null, eta_minutes: null });
  await flush();
  assert.equal(source.closed, true);
  assert.equal(app.get('cancel').disabled, true);
  assert.equal(app.get('connection').textContent, 'Finished');
});

test('cancellation requires confirmation and support uses the active order', async () => {
  const app = setup();
  await vm.runInContext("follow('o1')", app.context);
  app.get('cancel').onclick();
  assert.equal(app.get('cancelDialog').open, true);
  assert.equal(app.calls.some(call => call.url.endsWith('/status')), false);
  await app.get('confirmCancel').onclick();
  assert.equal(app.calls.find(call => call.url.endsWith('/status')).options.method, 'POST');
  await vm.runInContext("askSupport('Is it paid?')", app.context);
  assert.equal(app.get('answer').textContent, 'Recorded answer');
  const request = app.calls.find(call => call.url === '/api/support/ask');
  assert.equal(JSON.parse(request.options.body).order_id, 'o1');
});

test('reconnection and stale location are visible and old streams are ignored', async () => {
  const app = setup();
  await vm.runInContext("follow('o1')", app.context);
  const first = app.sources[0];
  first.onerror();
  assert.match(app.get('connection').textContent, /Reconnecting/);
  first.emit('location', { status: 'READY', rider_id: 'r1',
    location: { lat: 1, lng: 1, seen_at: 100, online: false }, eta_minutes: null });
  assert.match(app.get('locationState').textContent, /stale/);
  await vm.runInContext("follow('o1')", app.context);
  first.emit('status', { status: 'DELIVERED', rider_id: 'r1', location: null, eta_minutes: null });
  assert.notEqual(app.get('status').textContent, 'DELIVERED');
});

test('replay loads pages independently of live tracking and supports scrubbing', async () => {
  const app = setup();
  await vm.runInContext("follow('o1')", app.context);
  await app.get('loadReplay').onclick();
  assert.equal(app.calls.filter(call => call.url.includes('/history?')).length, 2);
  assert.match(app.calls.filter(call => call.url.includes('/history?'))[1].url, /through=2/);
  assert.equal(app.get('replayPosition').max, 1);
  assert.match(app.get('replayDetails').textContent, /PLACED/);
  app.get('replayPosition').value = '1';
  app.get('replayPosition').oninput();
  assert.match(app.get('replayDetails').textContent, /READY/);
  assert.equal(app.get('status').textContent, 'READY');
  app.get('playReplay').onclick();
  assert.equal(app.get('playReplay').textContent, 'Pause');
  app.get('playReplay').onclick();
  assert.equal(app.get('playReplay').textContent, 'Play');
});

test('location bursts coalesce summary refreshes until a milestone arrives', async () => {
  const app = setup();
  await vm.runInContext("follow('o1')", app.context);
  const source = app.sources[0];
  const data = { status: 'READY', rider_id: 'r1', location: null, eta_minutes: null };
  for (let i = 0; i < 3; i++) source.emit('location', data);
  assert.equal(app.calls.filter(call => call.url.endsWith('/timeline')).length, 0);
  source.emit('status', { ...data, status: 'PICKED_UP' });
  await flush();
  assert.equal(app.calls.filter(call => call.url.endsWith('/timeline')).length, 1);
});
