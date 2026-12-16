import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

// Transpile one source file to an importable data URL. `salt` yields a fresh
// module instance (offline.ts reads window at import time); `links` rewrites
// relative imports to already transpiled modules.
async function sourceUrl(name, { salt = '', links = {} } = {}) {
  let source = await readFile(new URL('../src/' + name + '.ts', import.meta.url), 'utf8');
  for (const [specifier, url] of Object.entries(links)) source = source.replaceAll(`'${specifier}'`, `'${url}'`);
  const { outputText } = ts.transpileModule(source + `\n// ${salt}`, {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  });
  return 'data:text/javascript;base64,' + Buffer.from(outputText).toString('base64');
}
const load = async (name, options) => import(await sourceUrl(name, options));

test('numbers from the API or the captured preview are read safely', async () => {
  const { num, co2Display, pfInput, defaultShiftEnergy } = await load('auditPresentation');
  assert.equal(num('12.5'), 12.5);
  assert.equal(num(3), 3);
  for (const missing of [null, undefined, '', 'abc', NaN, Infinity, true]) assert.equal(num(missing), null);
  const tonnes = co2Display('2530.18');
  assert.ok(Math.abs(tonnes.value - 2.53018) < 1e-12);
  assert.deepEqual([tonnes.unit, tonnes.digits], ['t CO₂e', 2]);
  assert.deepEqual(co2Display(640), { value: 640, unit: 'kg CO₂e', digits: 0 });
  assert.equal(co2Display(null), null);
  assert.equal(pfInput('0.8538028098'), '0.854');
  assert.equal(pfInput(null), '0.85');
  assert.equal(pfInput(1.4), '0.85');
  // Load-shift default: measured HP energy, rounded cleanly, 500 kWh when nothing was measured.
  assert.equal(defaultShiftEnergy('278.85'), '279');
  assert.equal(defaultShiftEnergy(12345.6), '12350');
  assert.equal(defaultShiftEnergy(0), '500');
  assert.equal(defaultShiftEnergy(null), '500');
});

test('audit insight summary counts severities and sums only quantified savings', async () => {
  const { insightSummary, severityMeta, targetTabAction } = await load('auditPresentation');
  const summary = insightSummary([
    { severity: 'warning', estimated_annual_savings_mad: '8335.77' },
    { severity: 'warning', estimated_annual_savings_mad: null },
    { severity: 'info', estimated_annual_savings_mad: 3580.62 },
    { severity: 'critical', estimated_annual_savings_mad: '0' },
  ]);
  assert.deepEqual(summary, { counts: { critical: 1, warning: 2, info: 1 }, savings: 11916.39, quantified: 2, total: 4 });
  assert.equal(insightSummary([]).savings, null);
  assert.deepEqual(Object.keys(severityMeta), ['critical', 'warning', 'info']);
  assert.equal(severityMeta.critical.label, 'Critique');
  for (const tab of ['optimization', 'consumption', 'electrical']) assert.ok(targetTabAction[tab]);
});

test('diagnostic and power-factor labels stay honest about their basis', async () => {
  const { pfBasisMeta, statusMeta, screeningMeta, discrepancyMeta } = await load('auditPresentation');
  assert.equal(pfBasisMeta('metered_kvarh').label, 'Énergie réactive mesurée (kVARh)');
  assert.equal(pfBasisMeta('indicative_pq').label, 'Estimation indicative P/Q');
  assert.equal(pfBasisMeta(null).tone, 'neutral');
  assert.deepEqual([statusMeta('ok'), statusMeta('warning'), statusMeta('critical'), statusMeta(null)].map(s => s.tone),
    ['green', 'amber', 'critical', 'neutral']);
  assert.deepEqual([screeningMeta(true), screeningMeta(false), screeningMeta(null)].map(s => s.label),
    ['Dans la plage', 'Hors plage', 'Non évalué']);
  assert.deepEqual([5, 10, 10.01, null].map(v => discrepancyMeta(v).tone), ['green', 'amber', 'critical', 'neutral']);
});

test('operating schedule converts HH:MM, midnight and day ranges', async () => {
  const { minutesLabel, minutesToTimeInput, timeInputToMinutes, operatingSummary } = await load('auditPresentation');
  assert.equal(minutesLabel(1110), '18:30');
  assert.equal(minutesLabel(1440), '24:00');
  assert.equal(minutesToTimeInput(1440), '00:00');
  assert.equal(timeInputToMinutes('08:00'), 480);
  assert.equal(timeInputToMinutes('00:00'), 0);
  assert.equal(timeInputToMinutes('00:00', true), 1440);
  assert.equal(timeInputToMinutes('25:00'), null);
  assert.equal(timeInputToMinutes(''), null);
  assert.equal(operatingSummary([0, 1, 2, 3, 4], 480, 1110), 'Lun–Ven · 08:00–18:30');
  assert.equal(operatingSummary([4, 0, 2]), 'Lun, Mer, Ven · 08:00–18:30');
  assert.equal(operatingSummary([5, 6], 0, 1440), 'Sam, Dim · 00:00–24:00');
  assert.equal(operatingSummary([0, 1, 2, 3, 4, 5, 6], 360, 1320), '7 j/7 · 06:00–22:00');
  assert.equal(operatingSummary(undefined), 'Lun–Ven · 08:00–18:30');
});

test('meter-local demand time is shown as written and chart scales are rounded', async () => {
  const { meterLocalTime, niceScale, nearestIndex } = await load('auditPresentation');
  assert.equal(meterLocalTime('2026-11-27T15:46:12.500'), '27/11/2026 15:46');
  assert.equal(meterLocalTime(null), null);
  assert.equal(meterLocalTime('invalide'), null);
  assert.deepEqual(niceScale(142), { max: 150, ticks: [0, 50, 100, 150] });
  assert.deepEqual(niceScale(0).ticks, [0, 0.25, 0.5, 0.75, 1]);
  assert.equal(nearestIndex([0, 10, 20, 30], 14), 1);
  assert.equal(nearestIndex([0, 10, 20, 30], 99), 3);
});

test('offline preview keeps the activity journal read-only', async () => {
  globalThis.window = { __FORGE_PREVIEW__: { today: '2026-11-30', reports: {}, calendar: {}, pdfs: {} } };
  const { previewApi } = await load('offline', { salt: 'journal' });
  assert.deepEqual(await previewApi('/activities?start_date=2026-11-24&end_date=2026-11-30'), { activities: [] });
  await assert.rejects(previewApi('/activities', { activity_date: '2026-11-30', label: 'x', quantity: 1, unit: 'kg' }), /lecture seule/);
  await assert.rejects(previewApi('/activities/4', undefined, 'DELETE'), /lecture seule/);
});

test('offline compensation mirrors the backend formulas and validation', async () => {
  globalThis.window = { __FORGE_PREVIEW__: { today: '2026-11-30', reports: {}, calendar: {}, pdfs: {} } };
  const { previewApi } = await load('offline', { salt: 'compensation' });
  const result = await previewApi('/optimize/compensation',
    { p_kw: 100, initial_pf: 0.8, target_pf: 0.95, capex_mad_per_kvar: '300', annual_savings_mad: '2000' });
  const qc = 100 * (0.75 - Math.tan(Math.acos(0.95)));
  assert.ok(Math.abs(result.qc_kvar - qc) < 1e-9);
  assert.ok(Math.abs(result.s_before_kva - 125) < 1e-9);
  assert.ok(Math.abs(result.s_after_kva - 100 / 0.95) < 1e-9);
  assert.equal(result.capex_mad, Math.round(qc * 300 * 100) / 100);
  assert.ok(Math.abs(result.payback_years - qc * 300 / 2000) < 1e-9);
  assert.equal(result.indicative, true);
  const blank = await previewApi('/optimize/compensation', { p_kw: 100, initial_pf: 0.8, target_pf: 0.9, capex_mad_per_kvar: null, annual_savings_mad: '' });
  assert.equal(blank.capex_mad, null);
  assert.equal(blank.payback_years, null);
  await assert.rejects(previewApi('/optimize/compensation', { p_kw: 100, initial_pf: 0.95, target_pf: 0.9 }), /au moins la valeur initiale/);
  await assert.rejects(previewApi('/optimize/compensation', { p_kw: -1, initial_pf: 0.8 }), /hors limites/);
});

test('offline subscribed-power curve finds the course-formula optimum', async () => {
  globalThis.window = { __FORGE_PREVIEW__: { today: '2026-11-30', calendar: {}, pdfs: {},
    reports: { a: { current_tariff: { annual_kva_premium: null, subscribed_kva: null, prices_include_vat: false } } } } };
  const { previewApi } = await load('offline', { salt: 'subscribed-demo' });
  await assert.rejects(previewApi('/optimize/subscribed-power', { peak_kva: '140' }), /prime annuelle/);
  const supplied = await previewApi('/optimize/subscribed-power', { peak_kva: '140', annual_kva_premium: '360' });
  assert.equal(supplied.amount_basis, 'supplied_premium');
  assert.equal(supplied.curve.length, 21);
  assert.equal(supplied.optimal_kva, 140);
  const atPeak = supplied.curve.find(point => point.subscribed_kva === 140);
  assert.deepEqual(atPeak, { subscribed_kva: 140, monthly_subscription_mad: 4200, monthly_exceedance_mad: 0, total_monthly_mad: 4200 });
  const half = supplied.curve[0];
  assert.equal(half.monthly_exceedance_mad, 1.5 * 30 * 70);

  globalThis.window = { __FORGE_PREVIEW__: { today: '2026-11-30', calendar: {}, pdfs: {},
    reports: { a: { current_tariff: { annual_kva_premium: '480', subscribed_kva: '160', prices_include_vat: false } } } } };
  const { previewApi: declared } = await load('offline', { salt: 'subscribed-declared' });
  const fromTariff = await declared('/optimize/subscribed-power', { peak_kva: '100' });
  assert.equal(fromTariff.amount_basis, 'HT');
  assert.equal(fromTariff.annual_kva_premium, 480);
  assert.ok(fromTariff.curve.some(point => point.subscribed_kva === 160));
});

test('api() sends DELETE with the local header, handles 204 and reports 403 status', async () => {
  globalThis.window = {};
  const offline = await sourceUrl('offline', { salt: 'server' });
  const { api, apiDelete, ApiError, loadDashboard, cachedDashboard } = await load('api', { links: { './offline': offline } });
  const calls = [];
  const replies = [];
  globalThis.fetch = async (url, init) => { calls.push({ url, init }); return replies.shift(); };

  replies.push(new Response(JSON.stringify({ selected: {} }), { status: 200 }));
  await loadDashboard('/dashboard?mode=live');
  assert.ok(cachedDashboard('/dashboard?mode=live'));

  replies.push(new Response(null, { status: 204 }));
  assert.equal(await apiDelete('/activities/7'), undefined);
  assert.equal(calls[1].url, '/api/activities/7');
  assert.equal(calls[1].init.method, 'DELETE');
  assert.equal(calls[1].init.headers['X-Local-Client'], 'forge-energy');
  assert.equal(calls[1].init.headers['Content-Type'], undefined);
  assert.equal(cachedDashboard('/dashboard?mode=live'), undefined, 'activity writes invalidate cached dashboards');

  replies.push(new Response(JSON.stringify({ detail: 'Accès administrateur local requis.' }), { status: 403 }));
  await assert.rejects(api('/activities', { label: 'x' }), error =>
    error instanceof ApiError && error.status === 403 && error.message === 'Accès administrateur local requis.');
  assert.equal(calls[2].init.method, 'POST');
  assert.equal(calls[2].init.headers['Content-Type'], 'application/json');

  replies.push(new Response(JSON.stringify({ detail: [{ msg: 'Value error, Le facteur de puissance cible doit atteindre au moins la valeur initiale.' }] }), { status: 422 }));
  await assert.rejects(api('/optimize/compensation', {}), /^ApiError: Le facteur de puissance cible/);

  replies.push(new Response(JSON.stringify({ activities: [] }), { status: 200 }));
  assert.deepEqual(await api('/activities?start_date=2026-11-01&end_date=2026-11-30'), { activities: [] });
  assert.equal(calls[4].init.method, 'GET');
  assert.deepEqual(calls[4].init.headers, {});
});

test('chart axes use clean steps and donut shares always add up to 100 %', async () => {
  const { niceAxis, roundedShares } = await load('auditPresentation');
  assert.deepEqual(niceAxis(0, 732), { min: 0, max: 800, ticks: [0, 200, 400, 600, 800], step: 200, digits: 0 });
  assert.deepEqual(niceAxis(0, 33.1).ticks, [0, 10, 20, 30, 40]);
  assert.deepEqual(niceAxis(0, 9).ticks, [0, 2.5, 5, 7.5, 10]);
  assert.equal(niceAxis(0, 9).digits, 1);
  const signed = niceAxis(-8, 12);
  assert.ok(signed.min <= -8 && signed.max >= 12 && signed.ticks.includes(0));
  assert.deepEqual(niceAxis(0, 0, 1).ticks, [0, 0.25, 0.5, 0.75, 1]);
  assert.equal(niceAxis(0, 0.0003, 0.0004).digits, 4);
  assert.deepEqual(roundedShares([286.6, 3155, 281.9]), [8, 85, 7]);
  assert.equal(roundedShares([1, 1, 1]).reduce((a, b) => a + b), 100);
  assert.deepEqual(roundedShares([0, 0, 0]), [0, 0, 0]);
});
