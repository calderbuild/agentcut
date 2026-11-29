const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const page = fs.readFileSync(path.join(__dirname, '../frontend/index.html'), 'utf8');
const script = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1];

// Drive the same event handlers that the browser installs, with no network or clocks.
function monitor() {
  const timers = [];
  const rendered = [];
  const outputs = [];
  const errors = [];
  let finished = 0;
  let source;
  let response;
  const context = vm.createContext({
    EventSource: class {
      constructor(url) {
        this.url = url;
        source = this;
      }
      close() { this.closed = true; }
    },
    fetch: async (url) => {
      assert.equal(url, '/api/status/local123');
      return { ok: true, json: async () => response };
    },
    setTimeout: (fn) => timers.push(fn),
  });
  vm.runInContext(script, context);
  Object.assign(context, {
    handleEvent: (event) => rendered.push(event),
    showOutput: (id) => outputs.push(id),
    showError: (message) => errors.push(message),
    finishProduction: () => { finished++; },
  });
  context.pollEvents('local123');
  return {
    source, rendered, outputs, errors,
    finished: () => finished,
    send: (event) => source.onmessage({data: JSON.stringify(event)}),
    async poll(snapshot) {
      response = snapshot;
      await timers.shift()();
    },
  };
}

test('a successful stream renders events in order and exposes the selected job download', () => {
  const m = monitor();
  assert.equal(m.source.url, '/api/stream/local123');
  m.send({stage: 'director', message: 'Planning', progress: 0.05, data: {}});
  m.send({stage: 'done', message: 'Pipeline finished', progress: 1, data: {status: 'completed'}});
  assert.deepEqual(m.rendered.map(e => e.stage), ['director', 'done']);
  assert.deepEqual(m.outputs, ['local123']);
  assert.equal(m.source.closed, true);
  assert.equal(m.finished(), 1);
});

test('a failed stream reports the terminal error and unlocks the form', () => {
  const m = monitor();
  m.send({stage: 'done', message: 'Error: unavailable', progress: 0.05, data: {status: 'failed'}});
  assert.deepEqual(m.errors, ['Error: unavailable']);
  assert.deepEqual(m.outputs, []);
  assert.equal(m.finished(), 1);
});

test('after a disconnect a pending snapshot is polled again until a terminal snapshot', async () => {
  const m = monitor();
  m.source.onerror();
  await m.poll({status: 'running', events: [], progress: 0});
  assert.equal(m.finished(), 0);
  await m.poll({status: 'completed', events: [], progress: 1});
  assert.deepEqual(m.outputs, ['local123']);
  assert.equal(m.finished(), 1);
});

test('status polling replays only the unseen tail, including the final batch', async () => {
  const m = monitor();
  const events = ['director', 'script', 'visual'].map(stage => ({
    stage, message: stage, progress: 0.25, data: {},
  }));
  m.send(events[0]);
  m.source.onerror();
  await m.poll({status: 'running', events: events.slice(0, 2), progress: 0.25});
  await m.poll({status: 'completed', events, progress: 1});
  assert.deepEqual(m.rendered.map(e => e.stage), ['director', 'script', 'visual', 'done']);
  assert.equal(m.finished(), 1);
});
