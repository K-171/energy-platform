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
const read = name => readFile(new URL('../src/' + name, import.meta.url), 'utf8');

const stat = (status, phases) => ({
  available: true, status, basis: 'phase-neutre V1/V2/V3', p95_pct: Math.max(...phases.map(p => p[1])),
  p95_phase: phases[0][0], max_pct: 9, max_phase: phases[0][0], max_at_local: '2026-12-16T10:00:00+01:00', samples: 10,
  phases: phases.map(([phase, p95]) => ({ phase, p95_pct: p95, max_pct: p95 + 1, max_at_local: '', samples: 10 })),
});
const harmonics = voltage => ({
  available: true, reference_pct: 8, warning_pct: 5, current_high_pct: 20, current_min_kw: 0.3, idle_samples: 0,
  samples: 10, first_local: '', last_local: '', sampling: 'tous les relevés bruts', window_days: 14,
  voltage, current: { available: false, reason: 'Non mesuré par l’acquisition actuelle : aucune valeur' },
});

test('live THD rows appear only when the snapshot carries THD numbers', async () => {
  const { thdRows } = await loadSource('engineeringModel');
  assert.deepEqual(thdRows(undefined), []);
  assert.deepEqual(thdRows({ current_l1_a: 5, voltage_l1_n_v: 230 }), []);                 // pre-THD snapshot
  assert.deepEqual(thdRows({ thd_current_l1_pct: null, thd_voltage_l1_n_pct: null }), []);  // NaN read -> null
  assert.deepEqual(thdRows({ thd_voltage_l2_n_pct: 'bad' }), []);
  assert.deepEqual(thdRows({ thd_current_l3_pct: 0 }).map(r => r[0]), ['THD courant']);   // 0 % is a value
  assert.deepEqual(thdRows({ thd_current_l1_pct: 12, thd_voltage_l2_n_pct: 1.6 }).map(r => r.slice(1)),
    [['thd_current_l', '_pct', '%'], ['thd_voltage_l', '_n_pct', '%']]);
});

test('THD tile tone and verdict follow the voltage status, never invent a value', async () => {
  const { thdTone, thdVerdict, thdPhases } = await loadSource('engineeringModel');
  assert.equal(thdTone(undefined), 'neutral');
  assert.equal(thdVerdict(undefined), null);
  assert.equal(thdTone({ available: false, reason: 'Non mesuré' }), 'neutral');
  assert.equal(thdTone(harmonics(stat('ok', [['V1', 1.8]]))), 'green');
  assert.equal(thdTone(harmonics(stat('warning', [['V1', 6.1]]))), 'amber');
  assert.equal(thdTone(harmonics(stat('critical', [['V1', 8.4]]))), 'critical');
  assert.equal(thdVerdict(harmonics(stat('critical', [['V1', 8.4]]))), 'Au-delà de la référence EN 50160');
  assert.equal(thdVerdict(harmonics({ available: false, reason: 'x' })), 'THD tension non relevé');
  assert.equal(thdTone(harmonics({ available: false, reason: 'x' })), 'neutral');
  assert.equal(thdPhases(stat('ok', [['V1', 1.76], ['V2', 1.45], ['V3', 1.86]])), 'V1 1,8 · V2 1,5 · V3 1,9 %');
  assert.equal(thdPhases({ available: false, reason: 'x' }), '');
});

test('live table and quality tile keep the « Non mesuré » fallback', async () => {
  const app = await read('App.tsx');
  assert.match(app, /\['Puissance apparente','apparent_power_l','_kva','kVA'\],\.\.\.thdRows\(m\)\]\.map/);
  assert.match(app, /const thdNote=harmonics\?\.available&&thdRows\(m\)\.length\?/);
  assert.match(app, /harmonics\.current_significant\?'':/);
  assert.match(app, /\{thdNote&&<p className="thd-note">\{thdNote\}<\/p>\}/);

  const engineering = await read('Engineering.tsx');
  assert.match(engineering, /if\(!harmonics\?\.available\)return <div className="eng-tile">\{title\}<NotMeasured reason=\{harmonics\?\.reason\?\?fallback\}\/><\/div>;/);
  assert.match(engineering, /<ThdTile harmonics=\{data\.harmonics\} fallback=\{data\.capabilities\.harmonics_thd\?\.reason\}\/>/);
  assert.doesNotMatch(engineering, /<NotMeasured reason=\{data\.capabilities\.harmonics_thd\?\.reason\}\/>/);
  assert.match(engineering, /:<NotMeasured reason=\{v\.reason\}\/>\}/);           // voltage block missing -> Non mesuré
  assert.match(await read('engineering.css'), /\.eng-tile-critical \{/);
  assert.match(await read('styles.css'), /\.thd-note\{/);
});
