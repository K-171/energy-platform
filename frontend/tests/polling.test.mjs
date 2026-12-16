import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

const source = name => readFile(new URL('../src/' + name, import.meta.url), 'utf8');

async function load() {
  const { outputText } = ts.transpileModule(await source('polling.ts'), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  });
  return import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'));
}

function fakeDocument() {
  const listeners = new Set();
  globalThis.document = {
    hidden: false,
    addEventListener: (_, f) => listeners.add(f),
    removeEventListener: (_, f) => listeners.delete(f),
  };
  return { listeners, show(visible) { document.hidden = !visible; listeners.forEach(f => f()); } };
}

test('polling runs at its interval, stops in a hidden tab and catches up once when shown', async t => {
  const { startPolling } = await load();
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  const page = fakeDocument();
  const last = { current: Date.now() };
  let runs = 0;
  const stop = startPolling(() => { runs++; }, 30000, last);
  t.mock.timers.tick(29999);
  assert.equal(runs, 0);
  t.mock.timers.tick(1);
  assert.equal(runs, 1);
  t.mock.timers.tick(30000);
  t.mock.timers.tick(30000);
  assert.equal(runs, 3);

  page.show(false);
  t.mock.timers.tick(600000);
  assert.equal(runs, 3, 'nothing runs while hidden');
  page.show(true);
  t.mock.timers.tick(1);
  assert.equal(runs, 4, 'one overdue refresh');
  page.show(false);
  t.mock.timers.tick(5000);
  page.show(true);
  t.mock.timers.tick(1);
  assert.equal(runs, 4, 'a short absence does not add a request');
  t.mock.timers.tick(24998);
  assert.equal(runs, 4);
  t.mock.timers.tick(1);
  assert.equal(runs, 5);

  stop();
  page.show(false);
  page.show(true);
  t.mock.timers.tick(300000);
  assert.equal(runs, 5);
  assert.equal(page.listeners.size, 0);
});

test('a restarted poller keeps its schedule', async t => {
  const { startPolling } = await load();
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  fakeDocument();
  const last = { current: Date.now() };
  let runs = 0;
  startPolling(() => { runs++; }, 120000, last)();
  t.mock.timers.tick(100000);
  startPolling(() => { runs++; }, 120000, last);
  t.mock.timers.tick(19999);
  assert.equal(runs, 0);
  t.mock.timers.tick(1);
  assert.equal(runs, 1);
});

test('the app polls telemetry every 30 s, multi-day reports every 2 min, and never on settings', async () => {
  const app = await source('App.tsx');
  assert.match(app, /polling=!isPreview&&page!=='settings',reportInterval=start===end\?30000:120000/);
  assert.match(app, /polling\?startPolling\(refreshLive,30000,lastLive\)/);
  assert.doesNotMatch(app, /setInterval/);
});
