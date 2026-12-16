import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

async function loadSource(name) {
  const source = await readFile(new URL('../src/' + name + '.ts', import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  });
  return import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'));
}

test('BESS form validation mirrors the server bounds', async () => {
  const { bessError, defaultBessForm } = await loadSource('engineeringModel');
  assert.equal(bessError(defaultBessForm), '');
  for (const [key, value] of [['capacity_kwh', '0.5'], ['capacity_kwh', '101'], ['max_power_kw', '0.4'],
    ['roundtrip_efficiency', '0.99'], ['roundtrip_efficiency', '0.69'], ['soc_min_pct', '41'], ['soc_max_pct', '59'],
    ['shift_peak_pct', '61'], ['capacity_kwh', ''], ['capacity_kwh', 'abc'], ['capex_mad_per_kwh', '-1']]) {
    assert.notEqual(bessError({ ...defaultBessForm, [key]: value }), '', `${key}=${value} must be rejected`);
  }
  for (const [key, value] of [['capacity_kwh', '1'], ['capacity_kwh', '100'], ['roundtrip_efficiency', '0.7'],
    ['roundtrip_efficiency', '0.98'], ['soc_min_pct', '5'], ['soc_max_pct', '100'], ['shift_peak_pct', '60'], ['capex_mad_per_kwh', '0']]) {
    assert.equal(bessError({ ...defaultBessForm, [key]: value }), '', `${key}=${value} is inside the bounds`);
  }
});

test('BESS request body is numeric and leaves the capex to the settings when blank', async () => {
  const { bessBody, defaultBessForm } = await loadSource('engineeringModel');
  const body = bessBody(defaultBessForm, '2026-11-15', '2026-12-14', 'live');
  assert.deepEqual(body, { mode: 'live', start_date: '2026-11-15', end_date: '2026-12-14', strategy: 'autoconsommation_pv',
    include_estimated: true, capacity_kwh: 10, max_power_kw: 3, roundtrip_efficiency: 0.9, soc_min_pct: 10, soc_max_pct: 90,
    shift_peak_pct: 0 });
  assert.equal(bessBody({ ...defaultBessForm, capex_mad_per_kwh: '4200' }, 'a', 'b', 'demo').capex_mad_per_kwh, 4200);
});

test('the BESS period keeps the last 60 days of a longer selection', async () => {
  const { bessPeriod } = await loadSource('engineeringModel');
  assert.deepEqual(bessPeriod('2026-12-01', '2026-12-14'), { start: '2026-12-01', end: '2026-12-14', clipped: false });
  assert.deepEqual(bessPeriod('2026-10-16', '2026-12-14'), { start: '2026-10-16', end: '2026-12-14', clipped: false });
  assert.deepEqual(bessPeriod('2026-09-01', '2026-12-14'), { start: '2026-10-16', end: '2026-12-14', clipped: true });
});

test('health badges, durations and cos φ tones', async () => {
  const { badgeTone, duration, pfTone, monthLabel } = await loadSource('engineeringModel');
  assert.equal(badgeTone('ok'), 'green');
  assert.equal(badgeTone('warning'), 'amber');
  assert.equal(badgeTone('critical'), 'critical');
  assert.equal(badgeTone('unknown'), 'neutral');
  assert.equal(duration(null), '—');
  assert.equal(duration(42.4), '42 s');
  assert.equal(duration(125), '2 min');
  assert.equal(duration(3 * 3600 + 5 * 60), '3 h 05');
  assert.equal(duration(4 * 86400 + 2 * 3600 + 59), '4 j 2 h');
  assert.equal(pfTone(0.7, 0.8, 0.95), 'critical');
  assert.equal(pfTone(0.85, 0.8, 0.95), 'amber');
  assert.equal(pfTone(0.97, 0.8, 0.95), 'green');
  assert.equal(pfTone(null, 0.8, 0.95), 'neutral');
  assert.equal(monthLabel('2026-11'), 'nov. 2026');
});

test('chart paths break on missing values instead of drawing zeros', async () => {
  const { linePath, scale } = await loadSource('engineeringModel');
  assert.equal(linePath([{ x: 0, y: 1 }, { x: 1, y: null }, { x: 2, y: 3 }, { x: 3, y: 4 }]), 'M0.0,1.0 M2.0,3.0 L3.0,4.0');
  const y = scale(0, 10, 100, 0);
  assert.equal(y(0), 100);
  assert.equal(y(10), 0);
  assert.equal(y(2.5), 75);
});
