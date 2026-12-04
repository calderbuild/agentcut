const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const page = fs.readFileSync(path.join(__dirname, '../frontend/index.html'), 'utf8');
const jobsScript = fs.readFileSync(path.join(__dirname, '../frontend/jobs.js'), 'utf8');
const script = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1];

// Drive the same event handlers that the browser installs, with no network or clocks.
function monitor() {
  const timers = [];
  const rendered = [];
  const progress = [];
  const outputs = [];
  const errors = [];
  let finished = 0;
  let source;
  let response;
  let statusCode;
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
      return { ok: statusCode === 200, status: statusCode, json: async () => response };
    },
    setTimeout: (fn) => timers.push(fn),
  });
  vm.runInContext(jobsScript, context);
  vm.runInContext(script, context);
  Object.assign(context, {
    handleEvent: (event, displayProgress) => {
      rendered.push(event);
      progress.push(displayProgress);
    },
    showOutput: (id) => outputs.push(id),
    showError: (message) => errors.push(message),
    finishProduction: () => { finished++; },
  });
  context.pollEvents('local123');
  return {
    source, rendered, progress, outputs, errors,
    finished: () => finished,
    send: (event) => source.onmessage({data: JSON.stringify(event)}),
    async poll(snapshot, status = 200) {
      statusCode = status;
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

test('parallel progress can arrive out of order and the displayed percentage holds', () => {
  const m = monitor();
  m.send({stage: 'music', message: 'Skipped', progress: 0.78, data: {skipped: true}});
  m.send({stage: 'visual', message: 'Shot ready', progress: 0.5, data: {}});
  assert.deepEqual(m.progress, [0.78, 0.78]);
});

test('status polling retries temporary failures and releases the form for expired jobs', async () => {
  const m = monitor();
  m.source.onerror();
  await m.poll(null, 503);
  assert.equal(m.finished(), 0);
  await m.poll(null, 404);
  assert.deepEqual(m.errors, ['Job not found']);
  assert.equal(m.finished(), 1);
});

test('creating a job sends the selected form values and surfaces server validation details', async () => {
  const request = {prompt: 'Test', duration: 18, num_shots: 3, include_music: false};
  const context = vm.createContext({
    fetch: async (url, {method, body}) => {
      assert.equal(url, '/api/create');
      assert.equal(method, 'POST');
      assert.deepEqual(JSON.parse(body), request);
      return {ok: true, json: async () => ({job_id: 'local123'})};
    },
  });
  vm.runInContext(jobsScript, context);
  assert.equal(await context.createJob(request), 'local123');
  context.fetch = async () => ({ok: false, json: async () => ({detail: [{msg: 'Too long'}]})});
  await assert.rejects(context.createJob(request), /Too long/);
});

test('media cards stay active together until the editor joins them, preserving skipped and failed states', () => {
  function card() {
    const classes = new Set(['opacity-30']);
    const status = {classList: {remove() {}}};
    return {
      classes, querySelector: () => status,
      classList: {
        add: (name) => classes.add(name),
        remove: (...names) => names.forEach(name => classes.delete(name)),
      },
    };
  }
  const stages = new Map(['visual', 'voice', 'music', 'editor'].map(stage => ['stage-' + stage, card()]));
  const document = {
    getElementById: (id) => stages.get(id) || (id.startsWith('stage-') ? null : {style: {}}),
    querySelectorAll: (selector) => {
      assert.equal(selector, '.agent-card.glow');
      return [...stages.values()].filter(card => card.classes.has('glow'));
    },
  };
  const context = vm.createContext({document});
  vm.runInContext(script, context);
  context.addLog = () => {};
  function receive(stage, data = {}) {
    context.handleEvent({stage, message: stage, data}, 0.7);
  }
  receive('visual');
  receive('voice');
  receive('music', {skipped: true});
  assert.deepEqual([...stages.get('stage-visual').classes], ['glow']);
  assert.deepEqual([...stages.get('stage-voice').classes], ['glow']);
  receive('editor');
  assert.deepEqual([...stages.get('stage-visual').classes], ['completed']);
  assert.deepEqual([...stages.get('stage-voice').classes], ['completed']);
  assert.deepEqual([...stages.get('stage-music').classes], ['skipped']);
  receive('editor', {level: 'error'});
  receive('done', {status: 'failed'});
  assert.deepEqual([...stages.get('stage-editor').classes], ['failed']);
});

test('script preview and event log preserve literal text including angle brackets', () => {
  function element() {
    return {
      children: [], classList: {remove() {}},
      append(...children) { this.children.push(...children); },
      replaceChildren() { this.children = []; },
    };
  }
  const log = element();
  const preview = element();
  const document = {
    createElement: element,
    getElementById: id => id === 'event-log' ? log : preview,
  };
  const context = vm.createContext({document});
  vm.runInContext(script, context);
  const literal = 'Write <subtitle> & "voice"';
  context.showScriptPreview([{shot: 1, subtitle: literal, narration: literal}]);
  context.addLog('script', literal);
  assert.equal(preview.children[0].children[1].children[0].textContent, literal);
  assert.equal(preview.children[0].children[1].children[1].textContent, literal + '...');
  assert.equal(log.children[0].children[2].textContent, literal);
});

test('watchJob ignores onerror after done and stop cancels pending polls', async () => {
  let cleared = 0;
  let nextTimerId = 1;
  const timers = new Map();
  let source;
  const events = [];
  const context = vm.createContext({
    EventSource: class {
      constructor(url) { this.url = url; source = this; }
      close() { this.closed = true; }
    },
    fetch: async () => ({ok: true, status: 200, json: async () => ({status: 'running', events: [], progress: 0})}),
    setTimeout: (fn) => { const id = nextTimerId++; timers.set(id, fn); return id; },
    clearTimeout: (id) => { if (timers.delete(id)) cleared++; },
  });
  vm.runInContext(jobsScript, context);

  context.watchJob('jobA', (e) => events.push(e));
  source.onmessage({data: JSON.stringify({stage: 'done', message: 'Pipeline finished', progress: 1, data: {status: 'completed'}})});
  source.onerror();
  assert.equal(timers.size, 0);
  assert.equal(events.length, 1);

  const stop = context.watchJob('jobB', (e) => events.push(e));
  source.onerror();
  assert.equal(timers.size, 1);
  stop();
  assert.equal(cleared, 1);
  assert.equal(timers.size, 0);
  source.onmessage({data: JSON.stringify({stage: 'director', message: 'late', progress: 0.1, data: {}})});
  assert.equal(events.length, 1);
});

test('checkHealth reports backend availability and cost estimate tracks shots and music', async () => {
  let ok = true;
  const context = vm.createContext({
    fetch: async (url) => {
      assert.equal(url, '/api/health');
      return {ok, json: async () => ({status: ok ? 'ok' : 'down'})};
    },
  });
  vm.runInContext(jobsScript, context);
  vm.runInContext(script, context);
  assert.equal(await context.checkHealth(), true);
  ok = false;
  assert.equal(await context.checkHealth(), false);
  assert.equal(context.estimateCostUSD(3, true), '~$0.52');
  assert.equal(context.estimateCostUSD(3, false), '~$0.47');
  assert.equal(context.estimateCostUSD(5, true), '~$0.83');
});

test('addLog formats backend event timestamp when supplied', () => {
  function element() {
    return {
      children: [],
      append(...children) { this.children.push(...children); },
    };
  }
  const log = element();
  const context = vm.createContext({
    document: {createElement: element, getElementById: () => log},
  });
  vm.runInContext(script, context);
  const ts = 1700000000;
  context.addLog('director', 'Outline ready', null, ts);
  assert.equal(log.children[0].children[0].textContent, new Date(ts * 1000).toLocaleTimeString());
});
