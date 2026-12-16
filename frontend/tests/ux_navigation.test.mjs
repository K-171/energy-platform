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
const PAGES = ['overview', 'electrical', 'consumption', 'solar', 'water', 'ai', 'costs', 'invoice', 'optimization', 'settings'];

/** True when `text` appears in `source` and its first occurrence is not inside a <MethodNote>…</MethodNote>. */
function visible(source, text) {
  const at = source.indexOf(text);
  if (at < 0) return false;
  return source.lastIndexOf('<MethodNote', at) <= source.lastIndexOf('</MethodNote>', at);
}

test('the sidebar has 4 groups covering the 10 unchanged page keys exactly once', async () => {
  const { NAV_GROUPS, PAGE_LABEL } = await loadSource('navModel');
  assert.deepEqual(NAV_GROUPS.map(g => g.label), ['Temps réel', 'Énergie & coûts', 'Décision & IA', 'Configuration']);
  assert.deepEqual(NAV_GROUPS.map(g => [...g.pages]), [
    ['overview', 'electrical', 'solar', 'water'], ['consumption', 'costs', 'invoice'], ['ai', 'optimization'], ['settings']]);
  const all = NAV_GROUPS.flatMap(g => g.pages);
  assert.equal(all.length, 10);
  assert.equal(new Set(all).size, 10);
  assert.deepEqual([...all].sort(), [...PAGES].sort());
  assert.deepEqual(PAGES.map(p => PAGE_LABEL[p]), ['Vue d’ensemble', 'Supervision électrique', 'Consommation', 'Production solaire',
    'Eau & fuites', 'Intelligence IA', 'Analyse des coûts', 'Facture énergétique', 'Optimisation', 'Paramètres & tarifs']);
  const app = await read('App.tsx');
  for (const page of PAGES) assert.match(app, new RegExp(`[{,]${page}:[A-Z]`), `icon for ${page}`);
  assert.ok(app.includes('NAV_GROUPS.map(group=>') && app.includes('role="group"'));
  assert.ok(!app.includes('settings-nav'), 'Paramètres is now the « Configuration » group, not a separate bottom button');
});

test('the 4 long pages have the agreed tabs, defaults and a safe fallback for unknown tabs', async () => {
  const { PAGE_TABS, defaultTab, resolveTab, isTabbed } = await loadSource('navModel');
  const labels = page => PAGE_TABS[page].map(t => t.label);
  assert.deepEqual(labels('electrical'), ['Temps réel & phases', 'Qualité réseau (cos φ)', 'Acquisition & Pi']);
  assert.deepEqual(labels('optimization'), ['Contrat & puissance', 'Stockage (BESS) & décalage', 'Suivi ISO 50001']);
  assert.deepEqual(labels('ai'), ['Prévisions 48 h', 'Anomalies', 'Santé PV', 'Empreinte machines']);
  assert.deepEqual(labels('settings'), ['Contrat & tarifs', 'Sources (PV & Eau)', 'Alertes & push', 'Ingénierie & sauvegarde']);
  assert.deepEqual(['electrical', 'optimization', 'ai', 'settings'].map(defaultTab), ['live', 'contract', 'forecast', 'tariffs']);
  for (const page of Object.keys(PAGE_TABS)) {
    const ids = PAGE_TABS[page].map(t => t.id);
    assert.equal(new Set(ids).size, ids.length, page);
  }
  assert.equal(resolveTab('ai', 'anomalies'), 'anomalies');
  assert.equal(resolveTab('ai', 'nope'), 'forecast');
  assert.equal(resolveTab('settings', undefined), 'tariffs');
  assert.equal(isTabbed('electrical'), true);
  assert.equal(isTabbed('water'), false);
  assert.equal(isTabbed('toString'), false);
});

test('every tab id of each page has a matching TabPanel in the page source', async () => {
  const { PAGE_TABS } = await loadSource('navModel');
  const sources = { electrical: await read('App.tsx'), settings: await read('App.tsx'),
    optimization: await read('Optimization.tsx'), ai: await read('Intelligence.tsx') };
  for (const [page, tabs] of Object.entries(PAGE_TABS)) {
    for (const { id } of tabs) assert.ok(sources[page].includes(`<TabPanel base="${page}" id="${id}"`), `${page}/${id}`);
    assert.ok(sources[page].includes(`<PageTabs base="${page}"`), page);
  }
});

test('alert-center and insight links land on the exact tab', async () => {
  const { alertTarget, PUSH_SETTINGS_TARGET, TARIFF_SETTINGS_TARGET, insightTarget } = await loadSource('navModel');
  assert.deepEqual(alertTarget({ domain: 'system', page: 'electrical' }), { page: 'electrical', tab: 'acquisition' });
  assert.deepEqual(alertTarget({ domain: 'ai', page: 'ai' }), { page: 'ai', tab: 'anomalies' });
  assert.deepEqual(alertTarget({ domain: 'pv', page: 'solar' }), { page: 'solar' });
  assert.deepEqual(alertTarget({ domain: 'water', page: 'water' }), { page: 'water' });
  assert.deepEqual(alertTarget({ domain: 'unknown', page: 'bogus' }), { page: 'overview' });
  assert.deepEqual(PUSH_SETTINGS_TARGET, { page: 'settings', tab: 'alerts' });
  assert.deepEqual(TARIFF_SETTINGS_TARGET, { page: 'settings', tab: 'tariffs' });
  assert.deepEqual(insightTarget({ id: 'low_pf', target_tab: 'optimization' }).tab, 'quality');
  assert.equal(insightTarget({ id: 'low_pf', target_tab: 'optimization' }).page, 'electrical');
  assert.deepEqual(insightTarget({ id: 'shift_hp', target_tab: 'optimization' }).tab, 'storage');
  assert.deepEqual(insightTarget({ id: 'low_load_factor', target_tab: 'optimization' }).tab, 'contract');
  assert.equal(insightTarget({ id: 'off_hours', target_tab: 'consumption' }).page, 'consumption');
  assert.equal(insightTarget({ id: 'reversed_ct', target_tab: 'electrical' }).tab, 'live');
  const drawer = await read('AlertsDrawer.tsx');
  assert.ok(drawer.includes('onNavigate(alertTarget(item))') && drawer.includes('onNavigate(PUSH_SETTINGS_TARGET)'));
  const app = await read('App.tsx');
  assert.ok(app.includes('onNavigate={go}') && app.includes("go(TARIFF_SETTINGS_TARGET)"));
  assert.match(app, /function navigate\(p:Page,tab\?:string\)\{if\(tab&&isTabbed\(p\)\)setTab\(p,tab\)/);
});

test('keyboard helper follows the APG tabs pattern and badges stay quiet at zero', async () => {
  const { nextTabIndex, tabIds, tabBadge } = await loadSource('navModel');
  assert.equal(nextTabIndex('ArrowRight', 0, 3), 1);
  assert.equal(nextTabIndex('ArrowRight', 2, 3), 0);
  assert.equal(nextTabIndex('ArrowLeft', 0, 3), 2);
  assert.equal(nextTabIndex('Home', 2, 3), 0);
  assert.equal(nextTabIndex('End', 0, 4), 3);
  assert.equal(nextTabIndex('Enter', 1, 3), null);
  assert.equal(nextTabIndex('ArrowRight', 0, 0), null);
  assert.deepEqual(tabIds('ai', 'pv'), { tab: 'ai-tab-pv', panel: 'ai-panel-pv' });
  assert.deepEqual([tabBadge(0), tabBadge(null), tabBadge(2), tabBadge(14)], ['', '', '2', '9+']);
});

test('PageTabs, TabPanel and MethodNote use the accessible native patterns', async () => {
  const ui = await read('ui.tsx');
  assert.ok(ui.includes('role="tablist"') && ui.includes('role="tab"') && ui.includes('aria-selected={selected}'));
  assert.ok(ui.includes('tabIndex={selected?0:-1}') && ui.includes('aria-controls={ids.panel}'));
  assert.ok(ui.includes('role="tabpanel"') && ui.includes('aria-labelledby={ids.tab}') && ui.includes('hidden={id!==active}'));
  assert.ok(ui.includes('nextTabIndex(event.key,index,tabs.length)') && ui.includes('refs.current[next]?.focus()'));
  assert.ok(ui.includes('<details className="method-note"><summary>') && ui.includes("summary='Méthode & limites'"));
  assert.ok(!/<details className="method-note" open/.test(ui), 'collapsed by default');
  const css = await read('ux.css');
  assert.ok(css.includes('.tab-panel[hidden]{display:none!important}'));
});

test('critical notices stay visible outside the collapsed methodology', async () => {
  const app = await read('App.tsx');
  // Demo-tariff warning above the settings tabs (visible on every tab).
  assert.ok(app.indexOf('<TariffWarning/>') > 0 && app.indexOf('<TariffWarning/>') < app.indexOf('<PageTabs base="settings"'));
  const settings = await read('Settings.tsx');
  assert.ok(settings.includes('export function TariffWarning') && settings.includes('Les montants et horaires initiaux sont fictifs'));
  const engineering = await read('Engineering.tsx');
  // Capacitive load: the verdict hero and the sign-inversion warning are not collapsed.
  assert.ok(visible(engineering, '<p>{bank.verdict}</p>'));
  assert.ok(visible(engineering, 'capacitive&&bank.qc_if_sign_inverted_kvar!==null&&<Notice warning>'));
  assert.ok(visible(engineering, '{sp.assumptions.length>0&&<Notice warning>'));
  const ai = await read('Intelligence.tsx');
  assert.ok(visible(ai, '{h.measured_days} / {h.required_days} jours'));
  const water = await read('Water.tsx');
  assert.ok(visible(water, 'Collecte démarrée le ${dateTime(data.collection_started_utc)}'));
  assert.ok(visible(water, '{blind&&<p className="water-sentinel-warning">'));
  assert.ok(visible(water, '{episode?<p>{episode.label} depuis le'));
  // Real collapsed footnotes do exist on every page named in Wave 3.1.
  for (const [name, source] of [['App.tsx', app], ['Engineering.tsx', engineering], ['Intelligence.tsx', ai], ['Water.tsx', water],
    ['Optimization.tsx', await read('Optimization.tsx')], ['Solar.tsx', await read('Solar.tsx')]]) {
    assert.ok(source.includes('<MethodNote'), name);
  }
});

test('Optimisation keeps the measured contract view first and tucks the manual calculators away', async () => {
  const page = await read('Optimization.tsx');
  const contract = page.indexOf('<TabPanel base="optimization" id="contract"');
  const measured = page.indexOf('<DemandContractSection', contract);
  const manual = page.indexOf('<details className="manual-sims">', contract);
  assert.ok(contract > 0 && measured > contract && manual > measured);
  assert.ok(!/<details className="manual-sims" open/.test(page));
  assert.ok(page.includes('Simulateurs manuels indicatifs (P<sub>S</sub> / Q<sub>c</sub>)'));
  const end = page.indexOf('</details>', manual);
  for (const tool of ['<SubscribedPowerTool', '<CompensationTool']) {
    const at = page.indexOf(tool, manual);
    assert.ok(at > manual && at < end, tool);
  }
  assert.ok(page.includes('Compensation réactive Q<sub>c</sub> théorique') && page.includes('Optimisation manuelle de P<sub>S</sub>'));
  const storage = page.indexOf('<TabPanel base="optimization" id="storage"');
  assert.ok(page.indexOf('<ShiftSimulator', storage) > storage && page.indexOf('<BessSimulator', storage) > storage);
  const iso = page.indexOf('<TabPanel base="optimization" id="iso"');
  for (const card of ['<CusumCard', '<EnpiPanel', '<ActivityJournal']) assert.ok(page.indexOf(card, iso) > iso, card);
});

test('Vue d’ensemble shows electricity, solar, water and alerts in one entry strip', async () => {
  const app = await read('App.tsx');
  assert.ok(app.indexOf('<EntryStrip') > app.indexOf('<section className="stats-grid">'));
  assert.ok(app.indexOf('<EntryStrip') < app.indexOf('<PvLiveCard'));
  for (const text of ['Électricité · PM5110', 'Solaire · toit Forge', 'Eau · {water?.source.channel', 'Centre d’alertes']) assert.ok(app.includes(text), text);
  assert.ok(app.includes("onOpen({page:'electrical',tab:'live'})") && app.includes("onOpen({page:'water'})"));
});

test('minute detail is asked only on chart pages, for one day, when toggled, outside the preview', async () => {
  const { MINUTE_PAGES, wantsMinutes } = await loadSource('navModel');
  assert.deepEqual([...MINUTE_PAGES], ['overview', 'electrical', 'consumption', 'solar', 'costs']);
  const day = '2026-12-16';
  for (const page of PAGES) {
    assert.equal(wantsMinutes(page, day, day, true, false), MINUTE_PAGES.includes(page), page);
  }
  assert.equal(wantsMinutes('overview', '2026-12-10', day, true, false), false, 'multi-day range: never resolution=minute');
  assert.equal(wantsMinutes('overview', day, day, false, false), false, 'toggle off');
  assert.equal(wantsMinutes('overview', day, day, true, true), false, 'offline preview');
  assert.equal(wantsMinutes('overview', '', '', true, false), false, 'empty dates');
});

test('the first resolution button names the real step: hourly up to 2 days, daily beyond, server step first', async () => {
  const { chartStep, rangeDays, HOURLY_MAX_DAYS } = await loadSource('navModel');
  assert.equal(HOURLY_MAX_DAYS, 2);
  assert.deepEqual([['2026-12-16', '2026-12-16'], ['2026-12-15', '2026-12-16'], ['2026-12-14', '2026-12-16'],
    ['2026-12-10', '2026-12-16'], ['2026-12-17', '2026-12-16'], ['', '']].map(([a, b]) => rangeDays(a, b)), [1, 2, 3, 7, 0, 0]);
  assert.equal(chartStep('2026-12-16', '2026-12-16'), 'hour');
  assert.equal(chartStep('2026-12-15', '2026-12-16'), 'hour');
  assert.equal(chartStep('2026-12-14', '2026-12-16'), 'day');
  assert.equal(chartStep('2026-12-10', '2026-12-16'), 'day');
  // Once the server answered, its bucket format decides (backend analytics.py: hourly iff span <= 2 days).
  assert.equal(chartStep('2026-12-14', '2026-12-16', '2026-12-14T00:00:00+01:00'), 'hour');
  assert.equal(chartStep('2026-12-15', '2026-12-16', '2026-12-15'), 'day');
});

test('the resolution toggle stays on chart pages, only « Par minute » is disabled on long ranges, no stray minute fetch', async () => {
  const app = await read('App.tsx');
  assert.ok(app.includes('const minutePage=!isPreview&&MINUTE_PAGES.includes(page);'));
  assert.ok(app.includes('const minuteActive=wantsMinutes(page,start,end,minuteView,isPreview);'));
  assert.ok(app.includes("const resolutionQuery=minuteActive?'&resolution=minute':'';"));
  assert.ok(app.includes('usePv(start,end,minuteActive,'));
  assert.ok(!app.includes('canShowMinutes&&minuteView'), 'every minute request goes through wantsMinutes');
  const toggle = app.slice(app.indexOf('{minutePage&&<div className="segmented chart-resolution"'));
  const [first, second] = toggle.split('</button>');
  assert.ok(first.includes("{step==='day'?'Par jour':'Par heure'}") && !first.includes('disabled'), 'active step pill stays crisp');
  assert.ok(second.includes('disabled={!canShowMinutes}') && second.includes('Par minute'));
  assert.ok(second.includes("title={canShowMinutes?undefined:'Détail à la minute : sélectionnez une seule journée'}"));
  assert.ok(app.includes('const step=chartStep(start,end,r?.series[0]?.timestamp);'));
  const css = await read('styles.css');
  assert.ok(css.includes('.chart-resolution button:disabled{cursor:not-allowed}'));
});
