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

const page = () => readFile(new URL('../src/Intelligence.tsx', import.meta.url), 'utf8');
const app = () => readFile(new URL('../src/App.tsx', import.meta.url), 'utf8');

test('peak-hour bands are contiguous index ranges', async () => {
  const { hpBands } = await loadSource('aiModel');
  const flags = [0, 0, 1, 1, 1, 0, 1, 0, 0, 1].map(Boolean).map(hp => ({ hp }));
  assert.deepEqual(hpBands(flags), [{ from: 2, to: 4 }, { from: 6, to: 6 }, { from: 9, to: 9 }]);
  assert.deepEqual(hpBands([]), []);
});

test('missing forecast values break the line instead of being drawn as zero', async () => {
  const { pathOf } = await loadSource('aiModel');
  assert.equal(pathOf([{ x: 0, y: 10 }, { x: 1, y: 20 }, { x: 2, y: null }, { x: 3, y: 5 }, { x: 4, y: 6 }]),
    'M0.0,10.0 L1.0,20.0 M3.0,5.0 L4.0,6.0');
  assert.equal(pathOf([{ x: 0, y: null }]), '');
});

test('stacked shares tile exactly 100 % and treat unknown shares as zero', async () => {
  const { stackSegments } = await loadSource('aiModel');
  const segments = stackSegments([20, null, 30, 50]);
  assert.deepEqual(segments.map(s => s.width), [20, 0, 30, 50]);
  assert.deepEqual(segments.map(s => s.left), [0, 20, 20, 50]);
  assert.deepEqual(stackSegments([null, 0]), [{ left: 0, width: 0 }, { left: 0, width: 0 }]);
});

test('anomaly filters combine category and acknowledgement', async () => {
  const { filterEvents } = await loadSource('aiModel');
  const events = [
    { id: 1, category: 'phantom_load', acknowledged: false },
    { id: 2, category: 'phantom_load', acknowledged: true },
    { id: 3, category: 'power_surge', acknowledged: false },
  ];
  assert.deepEqual(filterEvents(events, 'all', false).map(e => e.id), [1, 3]);
  assert.deepEqual(filterEvents(events, 'all', true).map(e => e.id), [1, 2, 3]);
  assert.deepEqual(filterEvents(events, 'phantom_load', true).map(e => e.id), [1, 2]);
  assert.deepEqual(filterEvents(events, 'power_quality_shift', true), []);
});

test('worker badge distinguishes pending, healthy, partial and stale runs', async () => {
  const { workerState } = await loadSource('aiModel');
  const worker = { enabled: true, running: true, busy: false, interval_s: 1800, next_run_utc: null };
  const now = Date.parse('2026-12-15T12:00:00Z');
  assert.equal(workerState(null).label, 'Premier calcul en attente');
  assert.equal(workerState({ last_run_utc: null, worker: { ...worker, enabled: false } }).label, 'Moteur désactivé');
  assert.deepEqual(workerState({ last_run_utc: '2026-12-15T11:45:00Z', last_error: null, worker }, now), { tone: 'green', label: 'Modèles à jour' });
  assert.equal(workerState({ last_run_utc: '2026-12-15T11:45:00Z', last_error: 'regimes: boom', worker }, now).tone, 'amber');
  assert.equal(workerState({ last_run_utc: '2026-12-15T09:00:00Z', last_error: null, worker }, now).label, 'Résultats anciens');
});

test('model badge never presents the physical fallback as a validated ridge', async () => {
  const { modelBadge, pvStatusTone, severityTone } = await loadSource('aiModel');
  assert.equal(modelBadge({ mode: 'ridge' }).tone, 'green');
  assert.deepEqual(modelBadge({ mode: 'provisional_physical' }), { tone: 'amber', label: 'Modèle physique (provisoire)' });
  assert.equal(pvStatusTone('insufficient_history'), 'neutral');
  assert.equal(pvStatusTone('soiling_probable'), 'amber');
  assert.equal(pvStatusTone('inverter_fault'), 'critical');
  assert.equal(severityTone('critical'), 'critical');
  assert.equal(severityTone('warning'), 'amber');
});

test('slot windows use the server local time text, never the browser time zone', async () => {
  const { slotWindow, hourLabel, historyProgress, niceMax } = await loadSource('aiModel');
  assert.equal(slotWindow('2026-12-17T13:00:00+00:00', '2026-12-17T15:00:00+00:00'), '17/12 13:00–15:00');
  assert.equal(slotWindow('2026-06-02T11:00:00+01:00', '2026-06-02T13:00:00+01:00'), '02/06 11:00–13:00');
  assert.equal(hourLabel('2026-12-17T07:00:00+00:00'), '7 h');
  assert.equal(historyProgress(10, 14), 10 / 14 * 100);
  assert.equal(historyProgress(20, 14), 100);
  assert.equal(niceMax(3.3), 4);
  assert.equal(niceMax(0), 1);
});

test('the anomaly list shows at most 6 events until expanded', async () => {
  const { capEvents, EVENT_LIST_CAP } = await loadSource('aiModel');
  const events = Array.from({ length: 9 }, (_, i) => i);
  assert.equal(EVENT_LIST_CAP, 6);
  assert.deepEqual(capEvents(events, false), { shown: [0, 1, 2, 3, 4, 5], hidden: 3 });
  assert.deepEqual(capEvents(events, true), { shown: events, hidden: 0 });
  assert.deepEqual(capEvents(events.slice(0, 6), false), { shown: [0, 1, 2, 3, 4, 5], hidden: 0 });
  assert.deepEqual(capEvents([], false), { shown: [], hidden: 0 });
  const source = await page();
  assert.ok(source.includes('Afficher les {hidden} autres anomalies') && source.includes('Réduire la liste'));
});

test('Intelligence IA opens the « Décision & IA » sidebar group, after the live and cost groups', async () => {
  const source = await app();
  // Wave 3.1 groups the sidebar (navModel.NAV_GROUPS): Intelligence IA leads « Décision & IA », with the BrainCircuit icon.
  const { NAV_GROUPS } = await loadSource('navModel');
  const order = NAV_GROUPS.flatMap(group => group.pages);
  assert.deepEqual(NAV_GROUPS.find(group => group.label === 'Décision & IA').pages, ['ai', 'optimization']);
  assert.ok(order.indexOf('solar') < order.indexOf('costs') && order.indexOf('costs') < order.indexOf('ai'));
  assert.ok(source.includes('ai:BrainCircuit'));
  assert.match(source, /page==='ai'&&<Intelligence canEdit=\{canAdmin\}\/>/);
  assert.match(source, /page!=='settings'&&page!=='ai'&&(page!=='water'&&)?<div className="filterbar">/);
});

test('the page reads precomputed results only and keeps admin actions behind the session', async () => {
  const source = await page();
  for (const path of ['/ai/brief', '/ai/forecast', '/ai/anomalies', '/ai/pv-health', '/ai/regimes', '/ai/status']) {
    assert.ok(source.includes(`'${path}'`), path);
  }
  assert.ok(source.includes("api<AiStatus>('/ai/recompute',{})"));
  assert.match(source, /canEdit&&<button className="button secondary ai-recompute"/);
  assert.match(source, /canEdit&&<button className="button secondary" onClick=\{\(\)=>acknowledge\(e\)\}/);
  assert.match(source, /canEdit&&<button className="icon-button ai-edit"/);
  assert.ok(!source.includes('setInterval'));
  assert.ok(source.includes('startPolling(refreshStatus,60000,lastPoll)'));
  assert.ok(source.includes('Recalculer les modèles') && source.includes('Synthèse IA d’audit'));
});

test('brief highlights keep valid tiles only and coerce unknown tones to neutral', async () => {
  const { briefHighlights, briefTone } = await loadSource('aiModel');
  assert.deepEqual(briefHighlights({}), []);                      // brief cached before the redesign
  assert.deepEqual(briefHighlights({ highlights: null }), []);
  const tiles = briefHighlights({ highlights: [
    { key: 'consumption', label: 'Consommation (30 j)', value: '122 kWh', detail: '≈ 125 MAD TTC · tarif fictif', tone: 'neutral' },
    { key: 'quality', label: 'Qualité & contrat', value: 'cos φ 0,983', detail: 'capacitif · opt. 5 kVA', tone: 'warn' },
    { key: 'pv', label: 'Production PV', value: '103,4 kWh', tone: 'danger' },
    { key: 'broken', label: '', value: '—', detail: 'x', tone: 'ok' },
  ] });
  assert.deepEqual(tiles.map(t => [t.key, t.tone, t.detail]), [
    ['consumption', 'neutral', '≈ 125 MAD TTC · tarif fictif'], ['quality', 'warn', 'capacitif · opt. 5 kVA'], ['pv', 'neutral', '']]);
  assert.deepEqual(['ok', 'warn', 'neutral', 'critical', undefined, 3].map(briefTone), ['ok', 'warn', 'neutral', 'neutral', 'neutral', 'neutral']);
});

test('brief takeaways fall back to the summary paragraph for older cached briefs', async () => {
  const { briefPoints } = await loadSource('aiModel');
  assert.equal(briefPoints({}), null);
  assert.equal(briefPoints({ summary_points: [] }), null);
  assert.equal(briefPoints({ summary_points: [{ label: 'Bilan', text: '' }] }), null);
  assert.deepEqual(briefPoints({ summary_points: [
    { label: 'Bilan', text: '122 kWh consommés sur 30 jours.', tone: 'neutral' },
    { label: 'Vigilance', text: 'Réactif à dominante capacitive (Q < 0).', tone: 'warn' },
  ] }).map(p => [p.label, p.tone]), [['Bilan', 'neutral'], ['Vigilance', 'warn']]);
  const source = await page();
  assert.ok(source.includes(':<p className="ai-summary">{brief.summary}</p>'), 'summary stays the fallback');
});

test('caution actions are flagged by the server tone, or by title for briefs cached before it', async () => {
  const { actionTone } = await loadSource('aiModel');
  assert.equal(actionTone({ title: 'Ne pas installer de condensateurs : vérifier le câblage TC/TP', tone: 'caution' }), 'caution');
  assert.equal(actionTone({ title: 'Ne pas installer de condensateurs : vérifier le câblage TC/TP' }), 'caution');
  assert.equal(actionTone({ title: 'Inspecter l’onduleur Forge et ses strings' }), 'caution');
  assert.equal(actionTone({ title: 'Couper les veilles anormales (nuit / repos)' }), 'routine');
  assert.equal(actionTone({ title: 'Compenser 12 kvar (condensateurs)', tone: 'routine' }), 'routine');   // server tone wins
  const source = await page();
  assert.ok(source.includes('ACTIONS PRIORITAIRES') && source.includes('className="ai-highlights"'));
  assert.ok(source.includes("className={caution?'caution':undefined}") && source.includes('À vérifier avant d’agir'));
  const css = await readFile(new URL('../src/ai.css', import.meta.url), 'utf8');
  assert.match(css, /\.ai-highlights \{ display: grid; grid-template-columns: repeat\(4, minmax\(0, 1fr\)\)/);
  assert.match(css, /@media \(max-width: 860px\) \{[^}]*\n[\s\S]*?\.ai-highlights \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\); \}/);
  assert.match(css, /\.ai-actions li\.caution, \.ai-actions li\.caution:first-child \{/);
});
