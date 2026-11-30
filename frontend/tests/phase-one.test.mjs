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

test('downsampling conserves measured energy and cost and marks gaps', async () => {
  const { chartBuckets } = await loadSource('chartData');
  const points = Array.from({ length: 103 }, (_, i) => ({
    timestamp: String(i),
    energy_kwh: i < 2 || i === 3 ? null : i === 2 ? 0 : '2',
    cost_mad: i < 2 || i === 3 ? null : i === 2 ? 0 : '3.25',
  }));
  const energy = chartBuckets(points, 'energy_kwh');
  assert.equal(energy.length, 52);
  assert.deepEqual(energy[0], { timestamp: '0', lastTimestamp: '1', value: null, missing: 2, size: 2 });
  assert.equal(energy[1].value, 0);
  assert.equal(energy[1].missing, 1);
  assert.equal(energy.reduce((sum, b) => sum + (b.value ?? 0), 0), 198);
  assert.equal(chartBuckets(points, 'cost_mad').reduce((sum, b) => sum + (b.value ?? 0), 0), 321.75);
  const minutes = chartBuckets(points, 'energy_kwh', points.length);
  assert.equal(minutes.length, points.length);
  assert.equal(minutes[3].value, null);
});

test('downsampling averages nonadditive power and PF over known values', async () => {
  const { chartBuckets } = await loadSource('chartData');
  const points = [
    { timestamp: 'a', power_kw: 0, reactive_power_kvar: -8, apparent_power_kva: 12, pf: .8 },
    { timestamp: 'b', power_kw: 10, reactive_power_kvar: 2, apparent_power_kva: 8, pf: null },
  ];
  for (const [metric, expected] of Object.entries({
    power_kw: 5, reactive_power_kvar: -3, apparent_power_kva: 10, pf: .8,
  })) {
    const [group] = chartBuckets(points, metric, 1);
    assert.equal(group.value, expected);
    assert.equal(group.missing, metric === 'pf' ? 1 : 0);
  }
});

test('tariff labels identify demonstration, declared and unavailable tariffs', async () => {
  const { tariffLabels } = await loadSource('tariffPresentation');
  assert.match(tariffLabels({ synthetic: true }).schedule, /fictifs/);
  assert.match(tariffLabels({ synthetic: true }).badge, /fictif/);
  assert.match(tariffLabels({ synthetic: false }).schedule, /déclaré/);
  assert.match(tariffLabels({ synthetic: false }).badge, /déclaré/);
  assert.equal(tariffLabels(null).badge, 'Aucun tarif actuel');
});

test('VAT input displays at most two decimals and saves a clean fraction', async () => {
  const { vatPercentage, vatRate } = await loadSource('tariffPresentation');
  assert.equal(vatPercentage('0.14'), '14');
  assert.equal(vatPercentage('0.1456'), '14.56');
  assert.equal(vatRate('14.56'), '0.1456');
  assert.equal(vatRate('7.03'), '0.0703');
});

test('offline comparison uses production normalization and handles missing inputs', async () => {
  globalThis.window = {
    __FORGE_PREVIEW__: { today: '2026-11-30', reports: {}, calendar: {}, pdfs: {} },
  };
  const { isPreview, previewApi } = await loadSource('offline');
  assert.equal(isPreview, true);
  const body = { baseline_kwh: '100', after_kwh: '40', equivalent_conditions: false };
  assert.equal((await previewApi('/compare', body)).available, false);
  assert.deepEqual(await previewApi('/compare', { ...body, baseline_production: '20', after_production: '10' }),
    { available: true, energy_kwh: 10, percent: 20 });
  assert.deepEqual(await previewApi('/compare', { ...body, equivalent_conditions: true }),
    { available: true, energy_kwh: 60, percent: 60 });
  await assert.rejects(previewApi('/compare', { ...body, baseline_production: '0', after_production: '10' }),
    /strictement positifs/);
  await assert.rejects(previewApi('/compare', { ...body, after_kwh: '' }), /doit être positive/);
});
