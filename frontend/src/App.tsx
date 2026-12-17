import {useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {Activity,ArrowDownToLine,Bell,BrainCircuit,ArrowRight,ArrowUpRight,CalendarDays,Check,CheckCircle2,ChevronDown,ChevronRight,Clock3,Database,Download,Droplets,Factory,FileText,Gauge,Info,LayoutDashboard,Leaf,Menu,RefreshCw,Settings2,ShieldCheck,SlidersHorizontal,Sparkles,Sun,TrendingUp,Wallet,X,Zap,AlertTriangle,Wifi,WifiOff} from 'lucide-react';
import {api,cachedDashboard,loadDashboard,newestState,Dashboard,LiveState,Mode,Report,format,localDate,dateTime,periodName,periodColor,loadCalendar} from './api';
import {isPreview} from './offline';
import {startPolling} from './polling';
import Chart from './Chart';
import {thdRows} from './engineeringModel';
import Heatmap from './Heatmap';
import ElectricalHistory from './ElectricalHistory';
import Settings,{BackupCard,TariffWarning} from './Settings';
import {tariffLabels} from './tariffPresentation';
import {co2Display,num,roundedShares} from './auditPresentation';
import {CardTitle,Chip,MethodNote,Notice,PageTabs,Pill,Stat,TabContext,TabPanel} from './ui';
import {MINUTE_PAGES,NAV_GROUPS,PAGE_LABEL,PAGE_TABS,TARIFF_SETTINGS_TARGET,chartStep,isTabbed,resolveTab,wantsMinutes} from './navModel';
import type {Page,TabbedPage,Target} from './navModel';
import {bellBadge} from './alertsModel';
import type {AlertsFeed} from './alertsModel';
import {watchdogTone} from './waterModel';
import type {WaterLive} from './waterModel';
import type {PvLive} from './api';
import AuditInsights from './AuditInsights';
import {DiagnosticsCard,MaxDemandCard} from './Diagnostics';
import Baseload from './Baseload';
import LoadDurationChart from './LoadDurationChart';
import TariffSimulationCard,{TariffSimulationNote} from './TariffSimulation';
import Optimization from './Optimization';
import Intelligence from './Intelligence';
import {EngineeringSettingsCard,HardwareHealthCard,PowerQualitySection} from './Engineering';
import {PvLegend,PvLiveCard,PvSettingsCard,PvStatusBadge,SolarPage,pvChannel,usePv} from './Solar';
import {WaterInstallationRow,WaterPage,WaterSettingsCard,useWaterLive} from './Water';
import {AlertBell,AlertSettingsCard,AlertsDrawer,useAlerts} from './AlertsDrawer';

// Wave 3.1: the sidebar is grouped (navModel.NAV_GROUPS); page keys are unchanged.
const NAV_ICON:Record<Page,typeof Zap>={overview:LayoutDashboard,electrical:Activity,solar:Sun,water:Droplets,consumption:Gauge,costs:Wallet,invoice:FileText,ai:BrainCircuit,optimization:Leaf,settings:Settings2};
const datePresets=[
 ['today','Aujourd’hui'],['yesterday','Hier'],['week','7 jours'],['month','Ce mois'],['60days','60 jours'],
] as const;
type DatePreset=typeof datePresets[number][0];

function shiftDate(day:string,days:number){
 const date=new Date(day+'T12:00:00Z');
 date.setUTCDate(date.getUTCDate()+days);
 return date.toISOString().slice(0,10);
}

function costDetail(report:Report){
 if(!report.lines.length)return 'Aucune charge calculable';
 const completeness=report.cost_complete?'Énergie et charges calculées':'Total partiel';
 return report.status.startsWith('Simulation')?completeness+' · tarifs fictifs':completeness;
}
const titles:Record<Page,[string,string]>={overview:['Chaque kilowatt compte.','Gardez une vue claire sur l’énergie de votre département.'],electrical:['Au cœur de l’installation.','Mesures électriques, état des phases et qualité de l’acquisition.'],consumption:['Comprendre pour mieux agir.','Explorez vos usages et identifiez les périodes de forte consommation.'],solar:['Le soleil, mesuré en toute transparence.','Production photovoltaïque du toit Forge, mesurée en amont du PM5110 et distinguée de l’historique reconstitué.'],water:['L’eau, surveillée nuit et jour.','Débit du débitmètre Forge, sentinelle fuites nocturnes et débit minimal nocturne, en lecture seule sur le broker du campus.'],ai:['L’intelligence au service de l’atelier.','Prévisions, anomalies, santé PV et empreinte machines, calculées sur le Raspberry Pi à partir des mesures.'],costs:['Donner un prix à l’énergie.','Suivez la dépense et la répartition entre plages tarifaires.'],invoice:['Une facture, en toute transparence.','Des index aux coûts, retrouvez le détail de chaque calcul.'],optimization:['Mieux consommer, simplement.','Explorez des économies compatibles avec votre activité.'],settings:['Un modèle fidèle à votre contrat.','Configurez les tarifs sans perdre la trace de leur historique.']};

function Breakdown({report}:{report:Report}){
 const total=Number(report.allocated_energy_kwh)||1;let cursor=0;
 const shares=roundedShares(['HC','HPL','HP'].map(code=>Number(report.periods[code])||0));
 const slices=['HC','HPL','HP'].map(code=>{const from=cursor;cursor+=Number(report.periods[code])/total*100;return `${periodColor[code]} ${from}% ${cursor}%`;});
 return <div className="breakdown"><div className="donut" role="img" aria-label="Répartition de la consommation par plage tarifaire" style={{background:`conic-gradient(${slices.join(',')})`}}><div><strong>{format(report.allocated_energy_kwh,0)}</strong><span>kWh répartis</span></div></div><div className="legend">{['HC','HPL','HP'].map((c,i)=><div key={c}><i style={{background:periodColor[c]}}/><span>{periodName[c]}<small>{c}</small></span><strong>{shares[i]}<small>%</small></strong></div>)}</div></div>;
}
function CostTable({report}:{report:Report}){return <div className="table-scroll"><table><thead><tr><th>Plage / poste</th><th>Énergie</th><th>Tarif appliqué</th><th>HT</th><th>TVA</th><th>TTC</th></tr></thead><tbody>{report.lines.map((l,i)=><tr key={i}><td><span className="period-dot" style={{background:periodColor[l.period]??'#86968d'}}/>{periodName[l.period]} <small>v{l.version_id}</small></td><td>{format(l.energy_kwh)} {l.energy_kwh===null?'':'kWh'}</td><td>{l.rate===null?'—':format(l.rate,4)+' MAD '+(l.prices_include_vat?'TTC':'HT')}</td><td>{format(l.net,2)}</td><td>{format(l.tax,2)}</td><td><strong>{format(l.total,2)}</strong></td></tr>)}</tbody></table>{!report.lines.length&&<p className="empty-inline">Aucune charge calculable sur cette période.</p>}</div>;}

function InvoiceReconciliation({report}: {report: Report}) {
 const reconciliation = report.energy_reconciliation;
 const indicative = reconciliation?.indicative_cost_mad;
 return <section className="invoice-reconciliation" aria-label="Rapprochement des index">
   <h3>Rapprochement des index</h3>
   <dl>
     <div><dt>Total connu d’après les index</dt><dd>{format(reconciliation?.known_index_kwh ?? report.energy_kwh,3)} kWh</dd></div>
     <div><dt>Énergie répartie par plage tarifaire</dt><dd>{format(reconciliation?.allocated_kwh ?? report.allocated_energy_kwh,3)} kWh</dd></div>
     <div><dt>Énergie connue non répartie</dt><dd>{format(reconciliation?.unallocated_kwh ?? report.unallocated_energy_kwh,3)} kWh</dd></div>
     {reconciliation && <div><dt>Dont intervalles de plus de 120 s</dt><dd>{format(reconciliation.long_gap_kwh,3)} kWh</dd></div>}
     {reconciliation && Number(reconciliation.other_unallocated_kwh) > 0 &&
       <div><dt>Dont énergie sans tarif applicable</dt><dd>{format(reconciliation.other_unallocated_kwh,3)} kWh</dd></div>}
   </dl>
   <p>Le total connu est la somme de l’énergie répartie et de l’énergie connue non répartie.</p>
   {indicative && <p>Fourchette indicative non facturée de {format(indicative.minimum,2)} à {format(indicative.maximum,2)} MAD TTC, aux tarifs extrêmes de la période. Elle ne modifie pas le total calculé.</p>}
 </section>;
}

export default function App(){
 const [page,setPage]=useState<Page>('overview'),[result,setResult]=useState<{query:string;data:Dashboard}|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false),[mobile,setMobile]=useState(false),[alerts,setAlerts]=useState(false),[toast,setToast]=useState('');
 const [start,setStart]=useState(()=>shiftDate(window.__FORGE_PREVIEW__?.today??localDate(),-6));
 const [end,setEnd]=useState(window.__FORGE_PREVIEW__?.today??localDate());
 const [preset,setPreset]=useState<DatePreset|'custom'>('week');
 const [canAdmin,setCanAdmin]=useState(false);
 const [tabs,setTabs]=useState<Partial<Record<TabbedPage,string>>>({});
 const setTab=useCallback((p:TabbedPage,tab:string)=>setTabs(previous=>({...previous,[p]:tab})),[]);
 const tabContext=useMemo(()=>({tabs,setTab}),[tabs,setTab]);
 const [live,setLive]=useState<LiveState|null>(null),[liveError,setLiveError]=useState('');
 const [metric,setMetric]=useState<'power_kw'|'energy_kwh'>('power_kw');
 const [minuteView,setMinuteView]=useState(false);
 const [pvOverlay,setPvOverlay]=useState(true);
 const canShowMinutes=!isPreview&&start!==''&&start===end;
 // Minute detail only where a chart reads it, for one day: other pages and multi-day ranges never ask the server for it.
 const minutePage=!isPreview&&MINUTE_PAGES.includes(page);
 const minuteActive=wantsMinutes(page,start,end,minuteView,isPreview);
 const mode:Mode=isPreview?'demo':'live';
 const query=`?mode=${mode}&start_date=${start}&end_date=${end}`;
 const heatmapQuery=page==='consumption'&&!isPreview?'&heatmap=true':'';
 const resolutionQuery=minuteActive?'&resolution=minute':'';
 const dashboardQuery=query+heatmapQuery+resolutionQuery+'&summary=false';
 const dashboardPath='/dashboard'+dashboardQuery;
 const data=result?.query===dashboardQuery?result.data:cachedDashboard(dashboardPath)??null;
 // PV is fetched separately: the billing dashboard payload stays byte-for-byte unchanged.
 const pv=usePv(start,end,minuteActive,page==='overview'||page==='solar');
 // Water and alerts have their own light endpoints: the dashboard payload is unchanged.
 const water=useWaterLive(page==='overview'||page==='water');
 const alertFeed=useAlerts(true);
 const latestRequest=useRef(0);
 const dateWasSelected=useRef(false);
 const reload=useCallback(async()=>{
   const request=++latestRequest.current;
   setBusy(true);
   setError('');
   try{
     const data=await loadDashboard(dashboardPath);
     if(request===latestRequest.current)setResult({query:dashboardQuery,data});
   }catch(e){
     if(request===latestRequest.current)setError((e as Error).message);
   }finally{
     if(request===latestRequest.current)setBusy(false);
   }
 },[dashboardQuery,dashboardPath]);
 useEffect(()=>{
   let mounted=true;
   loadCalendar().then(()=>{
     if(!mounted||dateWasSelected.current)return;
     const today=window.__FORGE_PREVIEW__?.today??localDate();
     setStart(shiftDate(today,-6));
     setEnd(today);
   }).catch(()=>{});
   return()=>{mounted=false;};
 },[]);
 useEffect(()=>{api<{authenticated?:boolean}>('/session',{}).then(session=>setCanAdmin(Boolean(session?.authenticated))).catch(()=>setCanAdmin(false));},[]);
 const refreshLive=useCallback(async()=>{
   try{setLive(await api<LiveState>('/live?mode='+mode));setLiveError('');}
   catch(e){setLiveError((e as Error).message);}
 },[mode]);
 // Telemetry every 30 s, full multi-day report every 2 min; nothing on Paramètres or in a hidden tab.
 const lastReport=useRef(Date.now()),lastLive=useRef(Date.now());
 const polling=!isPreview&&page!=='settings',reportInterval=start===end?30000:120000;
 useEffect(()=>{lastReport.current=Date.now();reload();},[reload]);
 useEffect(()=>polling?startPolling(reload,reportInterval,lastReport):undefined,[polling,reload,reportInterval]);
 useEffect(()=>polling?startPolling(refreshLive,30000,lastLive):undefined,[polling,refreshLive]);
 useEffect(()=>{if(!toast)return;const timer=setTimeout(()=>setToast(''),6000);return()=>clearTimeout(timer);},[toast]);
 function dates(value:DatePreset){
   const today=window.__FORGE_PREVIEW__?.today??localDate();
   const last=value==='yesterday'?shiftDate(today,-1):today;
   dateWasSelected.current=true;
   setPreset(value);
   setEnd(last);
   if(value==='week')setStart(shiftDate(last,-6));
   else if(value==='month')setStart(last.slice(0,8)+'01');
   else if(value==='60days')setStart(shiftDate(last,-59));
   else setStart(last);
 }
 async function invoice(){try{setBusy(true);const r=await api<{url:string;id:string}>('/invoices'+query,{});const a=document.createElement('a');a.href=r.url;a.download=r.id+'.pdf';a.click();setToast('Facture figée et PDF téléchargé.');}catch(e){setToast((e as Error).message);}finally{setBusy(false);}}
 function navigate(p:Page,tab?:string){if(tab&&isTabbed(p))setTab(p,tab);setPage(p);setMobile(false);window.scrollTo({top:0,behavior:'smooth'});}
 const go=(target:Target)=>navigate(target.page,target.tab);
 const closeAlerts=useCallback(()=>setAlerts(false),[]);
 const state=newestState<LiveState>(data,live);
 const electricalTab=resolveTab('electrical',tabs.electrical),settingsTab=resolveTab('settings',tabs.settings);
 const systemAlerts=alertFeed.feed?.alerts.filter(a=>a.domain==='system'&&!a.acknowledged)??[];
 const electricalTabs=PAGE_TABS.electrical.map(t=>t.id==='acquisition'?{...t,badge:systemAlerts.length,tone:systemAlerts.some(a=>a.severity==='critical')?'critical' as const:'warning' as const}:t);
 const snapshot=state?.snapshot,m=snapshot?.measurements??{},r=data?.selected;
 const loadFactor=num(r?.demand_analysis?.load_factor),peak10=num(r?.demand_analysis?.peak_10min_kw),co2=co2Display(r?.co2_kg);
 const tariffText=tariffLabels(data?.current_tariff);
 const measurement=(key:string):number|null=>typeof m[key]==='number'?m[key] as number:null;
 const harmonics=state?.diagnostics?.harmonics;
 const thdNote=harmonics?.available&&thdRows(m).length?`THD en % du fondamental, valeurs instantanées (référence EN 50160 : THDu ≤ ${format(harmonics.reference_pct,0)} % en moyenne 10 min).${harmonics.current_significant?'':` THD courant non significatif à vide (P ≤ ${format(harmonics.current_min_kw,1)} kW).`}`:null;
 const isStale=!snapshot||(!isPreview&&Date.now()-new Date(snapshot.timestamp).getTime()>150000);
 const isReady=!!snapshot;
 const minuteSeries=data?.minute_series;
 const showingMinutes=Array.isArray(minuteSeries);
 // Step of the hour/day series as returned by the server (daily beyond 2 days), for the first toggle button.
 const step=chartStep(start,end,r?.series[0]?.timestamp);
 const today=window.__FORGE_PREVIEW__?.today??localDate();
 const todayInRange=start<=today&&today<=end;
 // Daily buckets (multi-day ranges): powers are 24 h means, night included; today is still incomplete.
 const dailyView=!showingMinutes&&!!r?.series.length&&!r.series[0].timestamp.includes('T');
 const powerDaily=dailyView&&metric==='power_kw';
 let acquisitionStatus='Connexion au compteur…';
 if(isPreview)acquisitionStatus='Aperçu hors ligne';
 else if(error||liveError)acquisitionStatus='Service indisponible';
 else if(snapshot)acquisitionStatus=isStale?'Dernière mesure périmée':'Acquisition active';
 else if(data)acquisitionStatus='En attente de mesures';
 return <TabContext.Provider value={tabContext}><div className="app-shell">
 {mobile&&<button className="mobile-scrim" aria-label="Fermer la navigation" onClick={()=>setMobile(false)}/>}
 <aside className={'sidebar '+(mobile?'is-open':'')}><a className="brand" href="#" onClick={e=>{e.preventDefault();navigate('overview');}}><span className="brand-icon"><Zap size={24} fill="currentColor"/></span><div>forge<span>énergie</span><small>INTELLIGENCE ÉNERGÉTIQUE</small></div></a>
 <div className="site-switch"><span className="site-icon"><Factory size={18}/></span><div><strong>Forge & Fonderie</strong><small>ENSAM Meknès</small></div><span className="site-label">D</span></div>
 <nav className="grouped-nav" aria-label="Navigation principale">{NAV_GROUPS.map(group=><div className="nav-group" key={group.label} role="group" aria-label={group.label}><p className="nav-label" aria-hidden="true">{group.label}</p>{group.pages.map(id=>{const Icon=NAV_ICON[id];return <button key={id} aria-current={page===id?'page':undefined} className={page===id?'active':''} onClick={()=>navigate(id)}><Icon size={18}/><span>{PAGE_LABEL[id]}</span>{page===id&&<i/>}</button>;})}</div>)}</nav>
 <div className="sidebar-bottom"><div className="project-note"><span><Leaf size={17}/> Une énergie mieux maîtrisée.</span><p>Mesurer. Comprendre.<br/>Agir durablement.</p><small>PROJET PROF. HAFIANE</small></div><div className="school"><span>EN</span><div><strong>ENSAM Meknès</strong><small>Département Forge & Fonderie</small></div></div></div></aside>
 <div className="main-shell"><header className="topbar"><div className="breadcrumb"><button className="icon-button mobile-menu" aria-label="Ouvrir la navigation" onClick={()=>setMobile(true)}><Menu size={21}/></button><span>Forge & Fonderie</span><ChevronRight size={14}/><strong>{PAGE_LABEL[page]}</strong></div><div className="topbar-right"><span className={'mode-pill '+(!isStale&&!error&&!liveError&&!isPreview?'live':'')} role="status"><span aria-hidden="true"/>{acquisitionStatus}</span><span className="top-separator"/><AlertBell feed={alertFeed.feed} open={alerts} onClick={()=>{if(!alerts)alertFeed.refresh();setAlerts(!alerts);}}/><span className="avatar" title="Projet Professeur Hafiane">FH</span></div></header>
 <main><div className="page-heading"><div><div className="page-kicker"><span/> ENSAM MEKNÈS · FORGE & FONDERIE</div><h1>{titles[page][0]}</h1><p>{titles[page][1]}</p></div><button className="button secondary refresh" onClick={reload} disabled={busy}><RefreshCw size={15} className={busy?'spinning':''}/><span>Actualiser</span></button></div>
 {isPreview&&<div className="demo-banner"><span className="demo-banner-icon"><Sparkles size={17}/></span><p><strong>Aperçu autonome · données figées.</strong> 4 périodes disponibles. Lancez Start-Platform.cmd pour les dates libres, les réglages et les mises à jour.</p><button onClick={()=>go(TARIFF_SETTINGS_TARGET)}>Voir les hypothèses <ArrowUpRight size={15}/></button></div>}
 {minuteActive&&data&&!showingMinutes&&<Notice warning>La vue à la minute nécessite la mise à jour du serveur Forge Énergie.</Notice>}
 {(error||liveError)&&<div className="error-banner" role="alert"><AlertTriangle size={19}/><span>{error||liveError}</span><button onClick={()=>{reload();if(!isPreview)refreshLive();}}>Réessayer</button></div>}
 {page!=='settings'&&page!=='ai'&&page!=='water'&&<div className="filterbar"><div className="date-presets" aria-label="Période d’analyse">{datePresets.filter(([value])=>!isPreview||value!=='yesterday').map(([value,label])=><button key={value} className={preset===value?'selected':''} aria-pressed={preset===value} onClick={()=>dates(value)}>{label}</button>)}</div><div className="date-range"><CalendarDays size={15}/><input aria-label="Date de début" type="date" value={start} max={end} onChange={e=>{dateWasSelected.current=true;setStart(e.target.value);setPreset('custom');}}/><span>→</span><input aria-label="Date de fin" type="date" value={end} min={start} max={localDate()} onChange={e=>{dateWasSelected.current=true;setEnd(e.target.value);setPreset('custom');}}/></div>{page!=='solar'&&<button className="button export" onClick={()=>{if(isPreview&&r){const csv='\uFEFFdate;energie_repartie_kWh;cout_estime_MAD\n'+r.series.map(p=>[p.timestamp,p.energy_kwh,p.cost_mad].join(';')).join('\n');const url=URL.createObjectURL(new Blob([csv],{type:'text/csv'}));const a=document.createElement('a');a.href=url;a.download='forge-apercu.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}else window.location.href='/api/export.csv'+query;}} disabled={!isReady}><Download size={15}/>Exporter CSV</button>}</div>}
 {minutePage&&<div className="segmented chart-resolution" role="group" aria-label="Résolution du graphique"><button className={!minuteActive?'selected':''} aria-pressed={!minuteActive} onClick={()=>setMinuteView(false)}>{step==='day'?'Par jour':'Par heure'}</button><button className={minuteActive?'selected':''} aria-pressed={minuteActive} disabled={!canShowMinutes} title={canShowMinutes?undefined:'Détail à la minute : sélectionnez une seule journée'} onClick={()=>setMinuteView(true)}>Par minute</button></div>}
 {!data?<div className="loading-state"><span className="loader"/><h2>{error?'Connexion au service interrompue':'Chargement des mesures'}</h2><p>{error?'Vérifiez que Forge Énergie est accessible.':'Lecture des index et calcul des indicateurs…'}</p></div>:!snapshot&&page!=='settings'&&page!=='water'?<div className="empty-state"><span className="empty-icon"><WifiOff size={35}/></span><h2>Aucune mesure reçue</h2><p>Les mesures du PM5110 s’afficheront dès leur réception.</p><button className="text-button" onClick={()=>go(TARIFF_SETTINGS_TARGET)}>Consulter les paramètres</button></div>:<>
 {page==='overview'&&r&&<><section className="stats-grid">
   <Stat label="Puissance actuelle" value={measurement('active_power_total_kw')} unit="kW" icon={Zap}
     detail={isStale?'Dernière mesure périmée':isPreview?'Mesure simulée · aperçu figé':'Dernière mesure du compteur'}
     chip={loadFactor!==null?<Chip icon={TrendingUp} title="Puissance moyenne de la période ÷ pic glissant sur 10 min">Facteur de charge {format(loadFactor,2)}</Chip>
       :peak10!==null?<Chip icon={TrendingUp} title="Pic glissant sur 10 min de la période">Pic 10 min · {format(peak10,1)} kW</Chip>:undefined}/>
   <Stat label="Consommation de la période" value={r.coverage_percent>0||Number(r.energy_kwh)>0?r.energy_kwh:null} unit="kWh" icon={Activity}
     detail="Calculée à partir des index du compteur"
     chip={co2&&<Chip icon={Leaf} title={r.co2_basis}>{format(co2.value,co2.digits)} {co2.unit}</Chip>}/>
   <Stat label="Coût estimé de la période" value={r.lines.length?r.total_mad:null} unit="MAD" icon={Wallet}
     detail={costDetail(r)} dark/>
   <Stat label="Couverture de la période" value={r.coverage_percent} unit="%" icon={ShieldCheck}
     detail="Temps couvert par des relevés d’énergie"/>
 </section>
 <EntryStrip power={measurement('active_power_total_kw')} powerLabel={acquisitionStatus} powerOk={!isStale&&!error&&!liveError} pv={isPreview?undefined:pv.live} water={isPreview?undefined:water.live}
   feed={alertFeed.feed} onOpen={go} onAlerts={()=>{alertFeed.refresh();setAlerts(true);}}/>
 <PvLiveCard pv={pv} onOpen={()=>navigate('solar')} todayInRange={todayInRange}/>
 <AuditInsights insights={r.audit_insights} onNavigate={go}/>
 <div className="dashboard-grid"><section className="card trend-card"><CardTitle eyebrow="LE POULS DE VOTRE ACTIVITÉ" title="Profil énergétique" action={<div className="segmented"><button className={metric==='power_kw'?'selected':''} onClick={()=>setMetric('power_kw')}>Puissance</button><button className={metric==='energy_kwh'?'selected':''} onClick={()=>setMetric('energy_kwh')}>Énergie</button></div>}/><div className="chart-meta"><span><i/>{metric==='power_kw'?(powerDaily?'Puissance moyenne 24 h (nuit incluse)':'Puissance active moyenne'):'Énergie répartie'}</span>{!isPreview&&<label className="pv-switch pv-switch-small"><input type="checkbox" checked={pvOverlay} onChange={e=>setPvOverlay(e.target.checked)}/><span aria-hidden="true"/>Superposer le PV</label>}<small>Heure de Casablanca · {showingMinutes?'pas d’une minute':start===end?'moyennes horaires':'période sélectionnée'}</small></div>{pvOverlay&&!!pv.summary?.series.length&&<PvLegend estimated={pv.includeEstimated} note={powerDaily?'PV : puissance moyenne 24 h (nuit incluse)':undefined}/>}<Chart points={minuteSeries??r.series} metric={metric} bars={metric==='energy_kwh'} minute={showingMinutes} overlay={pvOverlay?pv.summary?.series:null} overlayLabel={powerDaily?'PV moy. 24 h':'PV'} partialKey={dailyView&&todayInRange&&end===today?today:null}/><div className="chart-footer"><ShieldCheck size={15}/><span>Consommation calculée à partir des index importés.</span><button onClick={()=>navigate('consumption')}>Explorer <ArrowRight size={14}/></button></div></section>
 <section className="card distribution-card"><CardTitle eyebrow="RÉPARTITION DE LA PÉRIODE" title="Quand consommez-vous ?"/><Breakdown report={r}/><div className="card-subnote"><Clock3 size={14}/> {tariffText.schedule}</div></section>
 <section className="card status-card"><CardTitle title="État de l’installation" action={<span className={'badge '+(isStale?'amber':'green')}><span/>{isStale?'Données périmées':mode==='demo'?'Simulation active':'Acquisition active'}</span>}/><div className="installation-grid"><div><span className="equipment-icon"><Gauge size={24}/></span><p><strong>PowerLogic PM5110</strong><small>{mode==='demo'?'Source simulée · aucun matériel interrogé':'Modbus RTU · USB–RS485'}</small></p></div><div><small>Dernière mesure</small><strong>{dateTime(snapshot?.timestamp)}</strong></div><div><small>Plage actuelle</small><strong><i className="period-dot" style={{background:periodColor[state?.current_period??'HC']}}/>{periodName[state?.current_period??'']??'Indisponible'}</strong></div><div><small>Qualité de la période</small><strong>{format(r.coverage_percent,1)} % <span className="muted">de couverture</span></strong></div></div>{!isPreview&&<div className="installation-grid pv-installation"><div><span className="equipment-icon pv-equipment"><Sun size={22}/></span><p><strong>Huawei SUN2000</strong><small>MQTT · {pvChannel(pv.live)} · amont du PM5110</small></p></div><div><small>Dernière mesure</small><strong>{dateTime(pv.live?.last_rx_utc)}</strong></div><div><small>Puissance PV actuelle</small><strong>{pv.live?.forge_pv_kw!=null?format(pv.live.forge_pv_kw,2)+' kW':'Indisponible'}</strong></div><div><small>Flux de production</small><strong><PvStatusBadge live={pv.live}/></strong></div></div>}{!isPreview&&<WaterInstallationRow live={water.live} onOpen={()=>navigate('water')}/>}<button className="text-button" onClick={()=>navigate('electrical')}>Voir toutes les mesures <ArrowRight size={14}/></button></section>
 </div></>}
 {page==='electrical'&&r&&<><PageTabs base="electrical" label="Sections de la supervision électrique" tabs={electricalTabs} active={electricalTab} onChange={tab=>setTab('electrical',tab)}/><TabPanel base="electrical" id="live" active={electricalTab}><div className="stats-grid"><Stat label="Puissance active" value={measurement('active_power_total_kw')} unit="kW" icon={Zap} detail="Mesure directe P"/><Stat label="Puissance réactive" value={measurement('reactive_power_total_kvar')} unit="kvar" icon={Activity} detail="Mesure directe Q"/><Stat label="Puissance apparente" value={measurement('apparent_power_total_kva')} unit="kVA" icon={Gauge} detail="Mesure directe S"/><Stat label="Facteur de puissance" value={measurement('power_factor_total')} unit="PF" digits={3} icon={TrendingUp} detail="PF instantané · ne sert pas à facturer"/></div><DiagnosticsCard diagnostics={state?.diagnostics}/><ElectricalHistory points={minuteSeries??r.series} minute={showingMinutes}/><div className="two-columns"><section className="card"><CardTitle title="Détail par phase (L1 / L2 / L3)" eyebrow="VALEURS INSTANTANÉES"/><div className="table-scroll"><table><thead><tr><th>Mesure</th><th>L1</th><th>L2</th><th>L3</th></tr></thead><tbody>{[['Courant','current_l','_a','A'],['Tension phase-neutre','voltage_l','_n_v','V'],['Puissance active','active_power_l','_kw','kW'],['Puissance apparente','apparent_power_l','_kva','kVA'],...thdRows(m)].map(([label,prefix,suffix,unit])=><tr key={label}><td>{label}</td>{[1,2,3].map(i=><td key={i}>{format(measurement(prefix+i+suffix))} {unit}</td>)}</tr>)}</tbody></table></div>{thdNote&&<p className="thd-note">{thdNote}</p>}<div className="voltage-row">{['1_l2','2_l3','3_l1'].map((key,i)=><div key={key}><small>U{i+1}{i===2?1:i+2}</small><strong>{format(measurement('voltage_l'+key+'_v'))} V</strong></div>)}<div><small>Fréquence</small><strong>{format(measurement('frequency_hz'),2)} Hz</strong></div></div></section><section className="card"><CardTitle title="Qualité & disponibilité"/><div className="quality-score"><ShieldCheck size={32}/><strong>{format(r.coverage_percent,1)}<small>%</small></strong><span>du temps couvert sans intervalle long</span></div><div className="quality-list"><p><span>Intervalles manquants</span><strong>{r.gaps}</strong></p><p><span>Index décroissants exclus</span><strong>{r.resets}</strong></p><p><span>Mesures sans PF</span><strong>{r.missing_pf}</strong></p><p><span>Énergie non répartie</span><strong>{format(r.unallocated_energy_kwh)} kWh</strong></p></div><MethodNote summary="Limites">Les valeurs absentes restent indisponibles. Les TC et le périmètre du compteur devront être vérifiés sur site.</MethodNote></section></div></TabPanel><TabPanel base="electrical" id="quality" active={electricalTab}><PowerQualitySection start={start} end={end} mode={mode}/></TabPanel><TabPanel base="electrical" id="acquisition" active={electricalTab}><div className="two-columns electrical-bottom"><section className="card"><CardTitle title="État des blocs d’acquisition" eyebrow="FRAÎCHEUR DU DERNIER RELEVÉ"/><div className="blocks-grid">{Object.entries(snapshot!.block_status).map(([name,b])=><div key={name}><span className={'status-dot '+(b.status==='fresh'?'green':'amber')}/><strong>{name}</strong><small>{b.status==='fresh'?'Disponible':b.status==='stale'?'Périmé':'Manquant'}</small></div>)}</div></section><MaxDemandCard snapshot={snapshot!} peak10Kw={r.demand_analysis?.peak_10min_kw} synthetic={mode==='demo'}/></div><HardwareHealthCard/></TabPanel></>}
 {page==='consumption'&&r&&<><div className="stats-grid three"><Stat label="Consommation connue" value={r.energy_kwh} unit="kWh" icon={Activity} detail="Différences d’index importés"/><Stat label="Puissance moyenne de période" value={r.average_kw} unit="kW" icon={Gauge} detail={r.average_kw===null?'Indisponible : couverture insuffisante':'Énergie / durée de la période'}/><Stat label="Énergie non répartie" value={r.unallocated_energy_kwh} unit="kWh" icon={ShieldCheck} detail="Connue, mais non attribuable à une plage"/></div><Baseload audit={r.baseload_audit} co2Kg={r.co2_kg} co2Unattributed={r.co2_unattributed_kwh} co2Basis={r.co2_basis} tariff={data.current_tariff} onSettings={()=>go(TARIFF_SETTINGS_TARGET)}/><LoadDurationChart demand={r.demand_analysis} subscribedKva={data.current_tariff?.subscribed_kva} averageKw={r.average_kw}/>{r.hourly_heatmap&&<Heatmap key={query} points={r.hourly_heatmap} mode={mode}/>}<section className="card"><CardTitle title="Historique de consommation" eyebrow="REPÉRER LES RYTHMES D’ACTIVITÉ"/><Chart points={minuteSeries??r.series} metric="energy_kwh" bars minute={showingMinutes}/><div className="chart-footer"><Info size={15}/>Le graphique présente l’énergie répartie; les intervalles inconnus sont exclus.</div></section><section className="card mt"><CardTitle title="Détail par période"/><div className="table-scroll"><table><thead><tr><th>Période · Casablanca</th><th>Énergie répartie</th><th>Puissance moyenne</th><th>Coût estimé</th></tr></thead><tbody>{r.series.slice(-90).map(p=><tr key={p.timestamp}><td>{p.timestamp.includes('T')?dateTime(p.timestamp):p.timestamp}</td><td>{format(p.energy_kwh)} kWh</td><td>{format(p.power_kw)} kW</td><td>{format(p.cost_mad,2)} MAD</td></tr>)}</tbody></table></div></section><Comparison/></>}
 {page==='ai'&&<Intelligence canEdit={canAdmin}/>}
 {page==='water'&&<WaterPage water={water}/>}
 {page==='solar'&&r&&<SolarPage pv={pv} points={minuteSeries??r.series} minute={showingMinutes} start={start} end={end}/>}
 {page==='costs'&&r&&<><div className="stats-grid three"><Stat label="Coût calculé sur la période" value={r.lines.length?r.total_mad:null} unit="MAD" icon={Wallet} detail={costDetail(r)} dark/><Stat label="Montant hors taxes" value={r.net_mad} unit="MAD" icon={FileText} detail="Arrondi au centime par ligne"/><Stat label="Taxes configurées" value={r.tax_mad} unit="MAD" icon={ShieldCheck} detail="Calculées avec les taux configurés"/></div><div className="two-columns"><section className="card"><CardTitle title="Évolution de la dépense"/><Chart points={minuteSeries??r.series} metric="cost_mad" bars minute={showingMinutes}/></section><section className="card"><CardTitle title="Répartition des usages"/><Breakdown report={r}/></section></div><section className="card mt"><CardTitle title="Chaque charge, expliquée" action={<span className="badge amber">{tariffText.badge}</span>}/><CostTable report={r}/><div className="total-row"><span>Total calculé {r.cost_complete?'':'(partiel)'}</span><strong>{format(r.total_mad,2)} MAD</strong></div></section><TariffSimulationCard simulation={r.tariff_simulation} tariff={data.current_tariff} invoiceTotal={r.total_mad} onSettings={()=>go(TARIFF_SETTINGS_TARGET)}/><Notice>Les dépenses calculées concernent le périmètre du compteur. Elles ne constituent pas la facture officielle de l’école.</Notice></>}
 {page==='invoice'&&r&&<div className="invoice-layout"><section className="invoice-paper"><div className="invoice-top"><div className="invoice-brand"><Zap size={22}/> FORGE / ÉNERGIE</div><span className="badge amber">{r.status.startsWith('Simulation')?'SIMULATION':'ESTIMATION'}</span></div><h2>Facture énergétique</h2><p className="muted">ENSAM Meknès · Département Forge & Fonderie</p><div className="invoice-info"><div><small>PÉRIODE DE CALCUL</small><strong>{dateTime(r.start)} → {dateTime(r.end)}</strong><span>Fin exclusive · Africa/Casablanca</span></div><div><small>COMPTEUR</small><strong>Schneider PM5110</strong><span>{mode==='demo'?'Mesures simulées':'Acquisition Node-RED'}</span></div></div><div className="invoice-index"><div><small>Premier index disponible</small><strong>{format(r.initial_index,3)} <small>kWh</small></strong><span>{dateTime(r.initial_index_at)}</span></div><ArrowRight size={20}/><div><small>Dernier index disponible</small><strong>{format(r.final_index,3)} <small>kWh</small></strong><span>{dateTime(r.final_index_at)}</span></div></div><InvoiceReconciliation report={r}/><CostTable report={r}/><div className="invoice-totals"><p><span>Total HT</span><strong>{format(r.net_mad,2)} MAD</strong></p><p><span>TVA configurée</span><strong>{format(r.tax_mad,2)} MAD</strong></p><p className="grand-total"><span>Total {r.cost_complete?'calculé':'partiel'}</span><strong>{format(r.total_mad,2)} <small>MAD</small></strong></p></div><div className="invoice-disclaimer"><ShieldCheck size={18}/><p>{r.status}. {r.cost_complete?'':'Énergie non répartie et temps non couverts exclus du total. '}Périmètre et contrat à confirmer. Index exacts aux dates affichées; proratisation signalée aux limites.</p></div></section><aside className="invoice-side"><section className="card"><CardTitle title="Prête à être partagée"/><p>Un document traçable avec les index, tarifs appliqués, graphiques et limites de mesure.</p><button className="button primary full" disabled={busy} onClick={invoice}><ArrowDownToLine size={17}/>Télécharger le PDF</button><small>Le calcul est figé au moment de la génération.</small></section><section className="card"><CardTitle title="Ce qui est inclus"/><ul className="checklist">{['Index & horodatages','Détail par plage tarifaire','Taxes configurées','Sources & versions des tarifs','Synthèse d’audit & recommandations','Qualité et limites des données'].map(t=><li key={t}><Check size={15}/>{t}</li>)}</ul></section>{r.tariff_simulation?<TariffSimulationNote simulation={r.tariff_simulation} onOpen={()=>navigate('costs')}/>:<Notice warning>Les pénalités PF et dépassements ne sont pas simulés pour ces données.</Notice>}</aside></div>}
 {page==='optimization'&&r&&<Optimization tariff={data.current_tariff} report={r} start={start} end={end} canEdit={canAdmin} onActivitiesChanged={reload}/>}
 {page==='settings'&&<><TariffWarning/><PageTabs base="settings" label="Sections des paramètres" tabs={PAGE_TABS.settings} active={settingsTab} onChange={tab=>setTab('settings',tab)}/>
 <TabPanel base="settings" id="tariffs" active={settingsTab}><Settings tariff={data.current_tariff} versions={r?.tariff_versions??[]} onSaved={()=>{reload();setToast('Nouvelle version tarifaire enregistrée.');}}/></TabPanel>
 <TabPanel base="settings" id="sources" active={settingsTab}><PvSettingsCard/><WaterSettingsCard/></TabPanel>
 <TabPanel base="settings" id="alerts" active={settingsTab}><AlertSettingsCard/></TabPanel>
 <TabPanel base="settings" id="engineering" active={settingsTab}><EngineeringSettingsCard/><BackupCard/></TabPanel></>}
 </>}
 <footer className="page-footer"><span><span className={'status-dot '+(isStale?'amber':'green')}/>{isPreview?'Aperçu hors ligne':'Acquisition locale'} · Africa/Casablanca</span><span>Conçu pour comprendre. Pensé pour agir. <span className="footer-version">v0.1</span></span></footer>
 </main></div>
 {alerts&&<AlertsDrawer state={alertFeed} canAdmin={canAdmin} onClose={closeAlerts} onNavigate={go} quality={<><p className="muted">Une estimation utile commence par des mesures fiables.</p>{r?<><div className="quality-score"><ShieldCheck size={30}/><strong>{format(r.coverage_percent,1)}<small>%</small></strong><span>Couverture de la période</span></div>{r.limitations.map((s,i)=><Notice key={i} warning={i>0}>{s}</Notice>)}</>:<p>Aucune mesure disponible.</p>}</>}/>}
 {toast&&<div className="toast" role="status"><CheckCircle2 size={18}/><span>{toast}</span><button className="icon-button" aria-label="Fermer le message" onClick={()=>setToast('')}><X size={16}/></button></div>}
 </div></TabContext.Provider>;
}

/** Vue d’ensemble: one scannable row for the four live domains, each one click from its page. */
function EntryStrip({power,powerLabel,powerOk,pv,water,feed,onOpen,onAlerts}:{power:number|null;powerLabel:string;powerOk:boolean;pv?:PvLive|null;water?:WaterLive|null;feed:AlertsFeed|null;onOpen:(target:Target)=>void;onAlerts:()=>void}){
 const bell=bellBadge(feed);
 const leak=water?.leak_watchdog;
 return <nav className="entry-strip" aria-label="Accès rapide aux domaines">
   <button type="button" className="entry-tile" onClick={()=>onOpen({page:'electrical',tab:'live'})}>
     <span className="entry-icon tone-elec"><Zap size={17}/></span>
     <span className="entry-text"><small>Électricité · PM5110</small><strong>{power===null?'—':format(power,2)} <em>kW</em></strong><Pill tone={powerOk?'green':'amber'}>{powerLabel}</Pill></span><ArrowRight size={15} className="entry-arrow"/></button>
   {pv!==undefined&&<button type="button" className="entry-tile" onClick={()=>onOpen({page:'solar'})}>
     <span className="entry-icon tone-solar"><Sun size={17}/></span>
     <span className="entry-text"><small>Solaire · toit Forge</small><strong>{pv?.forge_pv_kw==null?'—':format(pv.forge_pv_kw,2)} <em>kW</em></strong><Pill tone={pv?.status==='live'?'green':pv?.status==='stale'?'amber':'neutral'}>{pv?.status_label??'Hors ligne'}</Pill></span><ArrowRight size={15} className="entry-arrow"/></button>}
   {water!==undefined&&<button type="button" className="entry-tile" onClick={()=>onOpen({page:'water'})}>
     <span className="entry-icon tone-water"><Droplets size={17}/></span>
     <span className="entry-text"><small>Eau · {water?.source.channel??'débitmètre'}</small><strong>{water?.flow_l_min==null?'—':format(water.flow_l_min,2)} <em>L/min</em></strong><Pill tone={watchdogTone(leak?.status)}>{leak?.label??'Indisponible'}</Pill></span><ArrowRight size={15} className="entry-arrow"/></button>}
   <button type="button" className="entry-tile" onClick={onAlerts} aria-haspopup="dialog">
     <span className={'entry-icon tone-'+(bell.tone??'calm')}><Bell size={17}/></span>
     <span className="entry-text"><small>Centre d’alertes</small><strong>{bell.count} <em>active{bell.count>1?'s':''}</em></strong><Pill tone={bell.tone==='critical'?'critical':bell.tone==='warning'?'amber':'green'}>{bell.count?`${feed?.critical_count??0} critique${(feed?.critical_count??0)>1?'s':''}`:'Rien à signaler'}</Pill></span><ArrowRight size={15} className="entry-arrow"/></button>
 </nav>;
}

function Comparison() {
 const [before, setBefore] = useState('1000');
 const [after, setAfter] = useState('900');
 const [beforeProduction, setBeforeProduction] = useState('');
 const [afterProduction, setAfterProduction] = useState('');
 const [equivalent, setEquivalent] = useState(false);
 const [result, setResult] = useState<{available:boolean;reason?:string;energy_kwh?:number;percent?:number}|null>(null);
 const [error, setError] = useState('');
 const [busy, setBusy] = useState(false);

 async function compare(event: React.FormEvent) {
   event.preventDefault();
   if (!equivalent && [beforeProduction, afterProduction].some(value => value && Number(value) <= 0)) {
     setError('Les volumes de production doivent être strictement positifs.');
     return;
   }
   setBusy(true);
   setError('');
   setResult(null);
   try {
     setResult(await api('/compare', {
       baseline_kwh: before,
       after_kwh: after,
       equivalent_conditions: equivalent,
       baseline_production: equivalent ? null : beforeProduction || null,
       after_production: equivalent ? null : afterProduction || null,
     }));
   } catch (e) {
     setError((e as Error).message);
   } finally {
     setBusy(false);
   }
 }

 const energy = Number(result?.energy_kwh);
 return <section className="card mt">
   <CardTitle title="Comparer deux situations" eyebrow="ÉCONOMIES SOUS CONDITIONS COMPARABLES"/>
   <form onSubmit={compare} onChange={() => { setResult(null); setError(''); }}>
     <fieldset className="form-grid comparison-grid" disabled={busy}>
       <label>Référence (kWh)<input type="number" value={before} min="0.01" step="any" required onChange={e => setBefore(e.target.value)}/></label>
       <label>Après action (kWh)<input type="number" value={after} min="0" step="any" required onChange={e => setAfter(e.target.value)}/></label>
       <label className="checkbox-label"><input type="checkbox" checked={equivalent} onChange={e => setEquivalent(e.target.checked)}/>
         Production et conditions équivalentes
       </label>
       {!equivalent && <>
         <label>Production de référence<input type="number" min="0" step="any" value={beforeProduction} onChange={e => setBeforeProduction(e.target.value)}/></label>
         <label>Production après action<input type="number" min="0" step="any" value={afterProduction} onChange={e => setAfterProduction(e.target.value)}/></label>
         <small>Utilisez la même unité pour les deux périodes, par exemple séances de TP, pièces ou kg.</small>
       </>}
       <div><button className="button secondary" type="submit">{busy ? 'Calcul…' : 'Comparer'}</button></div>
     </fieldset>
   </form>
   {error && <p className="form-error" role="alert">{error}</p>}
   {result && <Notice warning={!result.available}>
     {result.available
       ? `${format(Math.abs(energy))} kWh ${energy < 0 ? 'de surconsommation' : 'économisés'}, soit ${format(Math.abs(Number(result.percent)))} %. ${equivalent ? 'D’après les valeurs saisies.' : 'Estimation à production ramenée au même niveau, à conditions de fonctionnement comparables.'}`
       : result.reason}
   </Notice>}
 </section>;
}
