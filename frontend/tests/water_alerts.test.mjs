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

test('the header bell is quiet at zero, red with a critical alert, amber otherwise, 9+ beyond nine', async () => {
  const { bellBadge } = await loadSource('alertsModel');
  assert.equal(bellBadge(null).tone, null);
  assert.deepEqual(bellBadge({ active_count: 0, critical_count: 0 }), { count: 0, text: '', tone: null, label: 'Centre d’alertes : aucune alerte active' });
  const critical = bellBadge({ active_count: 3, critical_count: 1 });
  assert.equal(critical.tone, 'critical');
  assert.equal(critical.text, '3');
  assert.match(critical.label, /3 alertes actives, dont 1 critique/);
  assert.equal(bellBadge({ active_count: 2, critical_count: 0 }).tone, 'warning');
  assert.equal(bellBadge({ active_count: 12, critical_count: 0 }).text, '9+');
});

test('domain pills filter the feed and count active alerts only', async () => {
  const { filterAlerts, domainCount, DOMAIN_FILTERS } = await loadSource('alertsModel');
  assert.deepEqual(DOMAIN_FILTERS.map(([, label]) => label), ['Toutes', 'Eau', 'IA', 'Solaire', 'Système']);
  const alerts = ['water', 'ai', 'ai', 'pv', 'system'].map((domain, i) => ({ fingerprint: String(i), domain }));
  assert.equal(filterAlerts(alerts, 'all').length, 5);
  assert.deepEqual(filterAlerts(alerts, 'ai').map(a => a.fingerprint), ['1', '2']);
  const feed = { active_count: 4, by_domain: { water: 1, ai: 2, pv: 1, system: 0 } };
  assert.equal(domainCount(feed, 'all'), 4);
  assert.equal(domainCount(feed, 'ai'), 2);
  assert.equal(domainCount(null, 'water'), 0);
});

test('acknowledgement paths percent-encode ISO fingerprints', async () => {
  const { ackPath } = await loadSource('alertsModel');
  assert.equal(ackPath('water:night_leak:2026-12-15T02:14:00+00:00'),
    '/alerts/water%3Anight_leak%3A2026-12-15T02%3A14%3A00%2B00%3A00/ack');
  assert.equal(ackPath('a'.repeat(24)), '/alerts/' + 'a'.repeat(24) + '/ack');
});

test('secret inputs are write-only: empty keeps, explicit clear erases', async () => {
  const { secretPayload } = await loadSource('alertsModel');
  assert.equal(secretPayload('', false), null);
  assert.equal(secretPayload(null, false), null);
  assert.equal(secretPayload('123:abc', false), '123:abc');
  assert.equal(secretPayload('ignored', true), '');
});

test('push summary says plainly when nothing leaves the Pi', async () => {
  const { pushSummary, severityLabel, PAGE_LABELS } = await loadSource('alertsModel');
  assert.match(pushSummary({ enabled: false, channels: [] }), /désactivées \(aucun trafic sortant\)/);
  assert.equal(pushSummary({ enabled: true, channels: ['telegram'], min_severity: 'critical', cooldown_minutes: 90 }),
    'Push actif · Telegram · alertes critiques · rappel toutes les 1,5 h');
  assert.equal(severityLabel('critical'), 'Critique');
  assert.deepEqual(Object.values(PAGE_LABELS), ['Eau & fuites', 'Intelligence IA', 'Production solaire', 'Supervision électrique']);
});

test('water history bars keep missing hours as gaps and colour leak hours', async () => {
  const { chartBars, niceMax } = await loadSource('waterModel');
  const series = [
    { mean_flow_l_min: 0.2, volume_l: 12, leak: true },
    { mean_flow_l_min: null, volume_l: 0, leak: false },
    { mean_flow_l_min: 1.6, volume_l: 96, leak: false },
  ];
  const { bars, max } = chartBars(series, 'flow', 300, 100);
  assert.equal(max, 2);
  assert.equal(bars[1].value, null);
  assert.equal(bars[1].height, 0);
  assert.equal(bars[0].leak, true);
  assert.equal(bars[2].height, 80);
  assert.equal(bars[2].y, 20);
  assert.equal(chartBars(series, 'volume', 300, 100).max, 100);
  assert.deepEqual([0, 0.7, 3, 12, 240, 4.6].map(niceMax), [1, 1, 5, 20, 250, 5]);
});

test('sentinel tones, durations, volumes and shares', async () => {
  const { watchdogTone, streamTone, durationText, volumeParts, sharePct, collectionNotice, parseKeys, channelText } = await loadSource('waterModel');
  assert.deepEqual(['ok', 'watching', 'leak', 'burst', 'no_data'].map(watchdogTone), ['green', 'amber', 'critical', 'critical', 'neutral']);
  assert.equal(streamTone('offline'), 'critical');
  assert.equal(durationText(45), '45 min');
  assert.equal(durationText(65), '1 h 05');
  assert.deepEqual(volumeParts(850), { value: 850, unit: 'L', digits: 0 });
  assert.deepEqual(volumeParts(2500), { value: 2.5, unit: 'm³', digits: 2 });
  assert.equal(volumeParts(null).value, null);
  assert.equal(sharePct(0.22, 7.45).toFixed(2), '2.95');
  assert.equal(sharePct(1, 0), null);
  assert.equal(sharePct(9, 3), 100);
  assert.equal(collectionNotice(null, '2026-12-08T00:00:00Z'), true);
  assert.equal(collectionNotice('2026-12-15T10:31:00Z', '2026-12-08T00:00:00Z'), true);
  assert.equal(collectionNotice('2026-11-01T00:00:00Z', '2026-12-08T00:00:00Z'), false);
  assert.deepEqual(parseKeys(' flow_1, flow_2 ;flow_1 '), ['flow_1', 'flow_2']);
  assert.equal(channelText({ parse_mode: 'array_index', array_index: 4, json_keys: [], topic: 'campus/water' }), 'campus/water[4]');
});

test('Eau & fuites sits right after Production solaire with the Droplets icon', async () => {
  const app = await read('App.tsx');
  // Wave 3.1: the « Temps réel » sidebar group lists solar then water; icons are mapped per page key.
  const { NAV_GROUPS, PAGE_LABEL } = await loadSource('navModel');
  const live = NAV_GROUPS.find(group => group.label === 'Temps réel').pages;
  assert.equal(live.indexOf('water'), live.indexOf('solar') + 1);
  assert.equal(PAGE_LABEL.water, 'Eau & fuites');
  assert.ok(app.includes('solar:Sun,water:Droplets'));
  assert.ok(app.includes("{page==='water'&&<WaterPage water={water}/>}"));
  assert.ok(app.includes('<WaterInstallationRow live={water.live}'));
  // The water row follows the Huawei SUN2000 row of « État de l’installation ».
  assert.ok(app.indexOf('<strong>Huawei SUN2000</strong>') < app.indexOf('<WaterInstallationRow'));
  assert.ok(app.includes('<WaterSettingsCard/>') && app.includes('<AlertSettingsCard/>'));
});

test('the bell opens the alert center, keeps the data-quality summary and never changes the dashboard query', async () => {
  const app = await read('App.tsx');
  assert.ok(app.includes('<AlertBell feed={alertFeed.feed}'));
  assert.ok(app.includes('<AlertsDrawer state={alertFeed}'));
  assert.ok(app.includes('Couverture de la période'));
  assert.ok(!/dashboardQuery=.*water/.test(app) && !/dashboardQuery=.*alert/.test(app));
  const drawer = await read('AlertsDrawer.tsx');
  assert.ok(drawer.includes("startPolling(refresh,30000,last)"));
  assert.ok(drawer.includes('Acquitter') && drawer.includes('ackPath(item.fingerprint)'));
  assert.ok(drawer.includes('canAdmin?') && drawer.includes('Envoyer un test'));
  // Secrets are never pre-filled: inputs start empty and show only the masked preview.
  assert.ok(drawer.includes("useState<Record<SecretField,string>>({telegram_bot_token:'',webhook_url:'',webhook_secret:''})"));
  assert.ok(!drawer.includes('form.telegram_bot_token}') && !drawer.includes('value={form.webhook_secret'));
});

test('the water page has its three sections, the period selector and the honest collection notice', async () => {
  const page = await read('Water.tsx');
  for (const text of ['Débit instantané & veille fuites', 'SENTINELLE FUITES NOCTURNES',
    'Historique débit & débit minimal nocturne (MNF)', 'Répartition campus & source', 'Collecte démarrée le', 'lecture seule']) {
    assert.ok(page.includes(text), text);
  }
  const model = await read('waterModel.ts');
  assert.ok(model.includes("[[1,'24 h'],[7,'7 j'],[30,'30 j']]"));
  assert.ok(page.includes("api<WaterLive>('/water/live')") && page.includes("'/water/history?days='+days"));
  assert.ok(page.includes('startPolling(refresh,15000,last)'));
});

test('the water history card shows the active step next to the period buttons', async () => {
  const { WATER_STEP_LABEL, waterStep } = await loadSource('waterModel');
  assert.deepEqual(WATER_STEP_LABEL, { hour: 'Pas : 1 h', day: 'Pas : 1 jour' });
  // Server rule (water_mqtt.history): hourly up to 7 days, daily beyond.
  assert.deepEqual([1, 7, 30].map(days => waterStep(days)), ['hour', 'hour', 'day']);
  assert.equal(waterStep(30, { days: 30, resolution: 'day' }), 'day');
  // While the 30 j request is in flight the card still holds the 7 j payload: never show its stale step.
  assert.equal(waterStep(30, { days: 7, resolution: 'hour' }), 'day');
  assert.equal(waterStep(1, { days: 30, resolution: 'day' }), 'hour');
  const page = await readFile(new URL('../src/Water.tsx', import.meta.url), 'utf8');
  const controls = page.slice(page.indexOf('aria-label="Période"'));
  assert.ok(controls.indexOf('className="water-step"') > 0 && controls.indexOf('className="water-step"') < controls.indexOf('}/>'),
    'step chip sits inside the card-header controls, after the period buttons');
  assert.ok(page.includes('{WATER_STEP_LABEL[waterStep(days,data)]}'));
  // The leak legend follows the bucket the server returned (30 j = daily bars), like the « par heure / jour » item.
  assert.ok(page.includes("{data.resolution==='day'?'Jours':'Heures'} avec épisode de fuite ou surdébit"));
  assert.ok(!page.includes('/>Heures avec épisode'), 'no hard-coded hourly wording left');
  const css = await readFile(new URL('../src/water.css', import.meta.url), 'utf8');
  assert.match(css, /\.water-step \{ display: inline-flex;/);
});
