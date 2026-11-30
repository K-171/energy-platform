import {useCallback,useEffect,useRef,useState} from 'react';
import {Activity,ArrowDownToLine,ArrowRight,ArrowUpRight,Bell,CalendarDays,Check,CheckCircle2,ChevronDown,ChevronRight,Clock3,Database,Download,Factory,FileText,Gauge,Info,LayoutDashboard,Leaf,Menu,RefreshCw,Settings2,ShieldCheck,SlidersHorizontal,Sparkles,TrendingUp,Wallet,X,Zap,AlertTriangle,Wifi,WifiOff} from 'lucide-react';
import {api,cachedDashboard,loadDashboard,Dashboard,Mode,Tariff,Report,format,localDate,dateTime,periodName,periodColor,loadCalendar} from './api';
import {isPreview} from './offline';
import Chart from './Chart';
import Heatmap from './Heatmap';
import ElectricalHistory from './ElectricalHistory';
import Settings from './Settings';
import {tariffLabels} from './tariffPresentation';

const nav=[['overview',LayoutDashboard,'Vue d’ensemble'],['electrical',Activity,'Supervision électrique'],['consumption',Gauge,'Consommation'],['costs',Wallet,'Analyse des coûts'],['invoice',FileText,'Facture énergétique'],['optimization',Leaf,'Optimisation'],['settings',Settings2,'Paramètres & tarifs']] as const;
type Page=typeof nav[number][0];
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
const titles:Record<Page,[string,string]>={overview:['Chaque kilowatt compte.','Gardez une vue claire sur l’énergie de votre département.'],electrical:['Au cœur de l’installation.','Mesures électriques, état des phases et qualité de l’acquisition.'],consumption:['Comprendre pour mieux agir.','Explorez vos usages et identifiez les périodes de forte consommation.'],costs:['Donner un prix à l’énergie.','Suivez la dépense et la répartition entre plages tarifaires.'],invoice:['Une facture, en toute transparence.','Des index aux coûts, retrouvez le détail de chaque calcul.'],optimization:['Mieux consommer, simplement.','Explorez des économies compatibles avec votre activité.'],settings:['Un modèle fidèle à votre contrat.','Configurez les tarifs sans perdre la trace de leur historique.']};

function CardTitle({eyebrow,title,action}:{eyebrow?:string;title:string;action?:React.ReactNode}){return <div className="card-head"><div>{eyebrow&&<p className="eyebrow">{eyebrow}</p>}<h2>{title}</h2></div>{action}</div>;}
function Notice({children,warning=false}:{children:React.ReactNode;warning?:boolean}){return <div className={'notice '+(warning?'warning':'')}><Info size={16}/><span>{children}</span></div>;}
function Stat({label,value,unit,icon:Icon,detail,dark=false}:{label:string;value:number|null|undefined;unit:string;icon:typeof Zap;detail:string;dark?:boolean}){return <article className={'stat '+(dark?'stat-dark':'')}><div className="stat-top"><span>{label}</span><span className="stat-icon"><Icon size={18}/></span></div><div className="stat-value">{format(value,unit==='MAD'?2:1)} <small>{unit}</small></div><p>{detail}</p></article>;}
function Breakdown({report}:{report:Report}){
 const total=Number(report.allocated_energy_kwh)||1;let cursor=0;
 const slices=['HC','HPL','HP'].map(code=>{const from=cursor;cursor+=Number(report.periods[code])/total*100;return `${periodColor[code]} ${from}% ${cursor}%`;});
 return <div className="breakdown"><div className="donut" role="img" aria-label="Répartition de la consommation par plage tarifaire" style={{background:`conic-gradient(${slices.join(',')})`}}><div><strong>{format(report.allocated_energy_kwh,0)}</strong><span>kWh répartis</span></div></div><div className="legend">{['HC','HPL','HP'].map(c=><div key={c}><i style={{background:periodColor[c]}}/><span>{periodName[c]}<small>{c}</small></span><strong>{format(Number(report.periods[c])/total*100,0)}<small>%</small></strong></div>)}</div></div>;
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
 const [metric,setMetric]=useState<'power_kw'|'energy_kwh'>('power_kw');
 const [minuteView,setMinuteView]=useState(false);
 const canShowMinutes=!isPreview&&start!==''&&start===end;
 const mode:Mode=isPreview?'demo':'live';
 const query=`?mode=${mode}&start_date=${start}&end_date=${end}`;
 const heatmapQuery=page==='consumption'&&!isPreview?'&heatmap=true':'';
 const resolutionQuery=canShowMinutes&&minuteView?'&resolution=minute':'';
 const dashboardQuery=query+heatmapQuery+resolutionQuery+'&summary=false';
 const dashboardPath='/dashboard'+dashboardQuery;
 const data=result?.query===dashboardQuery?result.data:cachedDashboard(dashboardPath)??null;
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
 useEffect(()=>{api('/session',{}).catch(()=>{});},[]);
 useEffect(()=>{reload();if(isPreview)return;const timer=setInterval(reload,30000);return()=>clearInterval(timer);},[reload]);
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
 function navigate(p:Page){setPage(p);setMobile(false);window.scrollTo({top:0,behavior:'smooth'});}
 const snapshot=data?.snapshot,m=snapshot?.measurements??{},r=data?.selected;
 const tariffText=tariffLabels(data?.current_tariff);
 const measurement=(key:string):number|null=>typeof m[key]==='number'?m[key] as number:null;
 const isStale=!snapshot||(!isPreview&&Date.now()-new Date(snapshot.timestamp).getTime()>150000);
 const isReady=!!snapshot;
 const minuteSeries=data?.minute_series;
 const showingMinutes=Array.isArray(minuteSeries);
 let acquisitionStatus='Connexion au compteur…';
 if(isPreview)acquisitionStatus='Aperçu hors ligne';
 else if(error)acquisitionStatus='Service indisponible';
 else if(snapshot)acquisitionStatus=isStale?'Dernière mesure périmée':'Acquisition active';
 else if(data)acquisitionStatus='En attente de mesures';
 return <div className="app-shell">
 {mobile&&<button className="mobile-scrim" aria-label="Fermer la navigation" onClick={()=>setMobile(false)}/>}
 <aside className={'sidebar '+(mobile?'is-open':'')}><a className="brand" href="#" onClick={e=>{e.preventDefault();navigate('overview');}}><span className="brand-icon"><Zap size={24} fill="currentColor"/></span><div>forge<span>énergie</span><small>INTELLIGENCE ÉNERGÉTIQUE</small></div></a>
 <div className="site-switch"><span className="site-icon"><Factory size={18}/></span><div><strong>Forge & Fonderie</strong><small>ENSAM Meknès</small></div><span className="site-label">D</span></div>
 <p className="nav-label">ESPACE ÉNERGIE</p><nav aria-label="Navigation principale">{nav.slice(0,6).map(([id,Icon,label])=><button key={id} aria-current={page===id?'page':undefined} className={page===id?'active':''} onClick={()=>navigate(id)}><Icon size={19}/><span>{label}</span>{page===id&&<i/>}</button>)}</nav>
 <div className="sidebar-bottom"><button className={'settings-nav '+(page==='settings'?'active':'')} onClick={()=>navigate('settings')}><Settings2 size={19}/>Paramètres & tarifs</button><div className="project-note"><span><Leaf size={17}/> Une énergie mieux maîtrisée.</span><p>Mesurer. Comprendre.<br/>Agir durablement.</p><small>PROJET PROF. HAFIANE</small></div><div className="school"><span>EN</span><div><strong>ENSAM Meknès</strong><small>Département Forge & Fonderie</small></div></div></div></aside>
 <div className="main-shell"><header className="topbar"><div className="breadcrumb"><button className="icon-button mobile-menu" aria-label="Ouvrir la navigation" onClick={()=>setMobile(true)}><Menu size={21}/></button><span>Forge & Fonderie</span><ChevronRight size={14}/><strong>{nav.find(n=>n[0]===page)?.[2]}</strong></div><div className="topbar-right"><span className={'mode-pill '+(!isStale&&!error&&!isPreview?'live':'')} role="status"><span aria-hidden="true"/>{acquisitionStatus}</span><span className="top-separator"/><button className="icon-button notification" aria-label="Afficher la qualité des données" onClick={()=>setAlerts(!alerts)}><Bell size={19}/><i/></button><span className="avatar" title="Projet Professeur Hafiane">FH</span></div></header>
 <main><div className="page-heading"><div><div className="page-kicker"><span/> ENSAM MEKNÈS · FORGE & FONDERIE</div><h1>{titles[page][0]}</h1><p>{titles[page][1]}</p></div><button className="button secondary refresh" onClick={reload} disabled={busy}><RefreshCw size={15} className={busy?'spinning':''}/><span>Actualiser</span></button></div>
 {isPreview&&<div className="demo-banner"><span className="demo-banner-icon"><Sparkles size={17}/></span><p><strong>Aperçu autonome · données figées.</strong> 4 périodes disponibles. Lancez Start-Platform.cmd pour les dates libres, les réglages et les mises à jour.</p><button onClick={()=>navigate('settings')}>Voir les hypothèses <ArrowUpRight size={15}/></button></div>}
 {canShowMinutes&&minuteView&&data&&!showingMinutes&&<Notice warning>La vue à la minute nécessite la mise à jour du serveur Forge Énergie.</Notice>}
 {error&&<div className="error-banner" role="alert"><AlertTriangle size={19}/><span>{error}</span><button onClick={reload}>Réessayer</button></div>}
 <div className="filterbar"><div className="date-presets" aria-label="Période d’analyse">{datePresets.filter(([value])=>!isPreview||value!=='yesterday').map(([value,label])=><button key={value} className={preset===value?'selected':''} aria-pressed={preset===value} onClick={()=>dates(value)}>{label}</button>)}</div><div className="date-range"><CalendarDays size={15}/><input aria-label="Date de début" type="date" value={start} max={end} onChange={e=>{dateWasSelected.current=true;setStart(e.target.value);setPreset('custom');}}/><span>→</span><input aria-label="Date de fin" type="date" value={end} min={start} max={localDate()} onChange={e=>{dateWasSelected.current=true;setEnd(e.target.value);setPreset('custom');}}/></div><button className="button export" onClick={()=>{if(isPreview&&r){const csv='\uFEFFdate;energie_repartie_kWh;cout_estime_MAD\n'+r.series.map(p=>[p.timestamp,p.energy_kwh,p.cost_mad].join(';')).join('\n');const url=URL.createObjectURL(new Blob([csv],{type:'text/csv'}));const a=document.createElement('a');a.href=url;a.download='forge-apercu.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}else window.location.href='/api/export.csv'+query;}} disabled={!isReady}><Download size={15}/>Exporter CSV</button></div>
 {canShowMinutes&&<div className="segmented chart-resolution" role="group" aria-label="Résolution du graphique"><button className={!minuteView?'selected':''} aria-pressed={!minuteView} onClick={()=>setMinuteView(false)}>Par heure</button><button className={minuteView?'selected':''} aria-pressed={minuteView} onClick={()=>setMinuteView(true)}>Par minute</button></div>}
 {!data?<div className="loading-state"><span className="loader"/><h2>{error?'Connexion au service interrompue':'Chargement des mesures'}</h2><p>{error?'Vérifiez que Forge Énergie est accessible.':'Lecture des index et calcul des indicateurs…'}</p></div>:!snapshot&&page!=='settings'?<div className="empty-state"><span className="empty-icon"><WifiOff size={35}/></span><h2>Aucune mesure reçue</h2><p>Les mesures du PM5110 s’afficheront dès leur réception.</p><button className="text-button" onClick={()=>navigate('settings')}>Consulter les paramètres</button></div>:<>
 {page==='overview'&&r&&<><section className="stats-grid">
   <Stat label="Puissance actuelle" value={measurement('active_power_total_kw')} unit="kW" icon={Zap}
     detail={isStale?'Dernière mesure périmée':isPreview?'Mesure simulée · aperçu figé':'Dernière mesure du compteur'}/>
   <Stat label="Consommation de la période" value={r.coverage_percent>0||Number(r.energy_kwh)>0?r.energy_kwh:null} unit="kWh" icon={Activity}
     detail="Calculée à partir des index du compteur"/>
   <Stat label="Coût estimé de la période" value={r.lines.length?r.total_mad:null} unit="MAD" icon={Wallet}
     detail={costDetail(r)} dark/>
   <Stat label="Couverture de la période" value={r.coverage_percent} unit="%" icon={ShieldCheck}
     detail="Temps couvert par des relevés d’énergie"/>
 </section>
 <div className="dashboard-grid"><section className="card trend-card"><CardTitle eyebrow="LE POULS DE VOTRE ACTIVITÉ" title="Profil énergétique" action={<div className="segmented"><button className={metric==='power_kw'?'selected':''} onClick={()=>setMetric('power_kw')}>Puissance</button><button className={metric==='energy_kwh'?'selected':''} onClick={()=>setMetric('energy_kwh')}>Énergie</button></div>}/><div className="chart-meta"><span><i/>{metric==='power_kw'?'Puissance active moyenne':'Énergie répartie'}</span><small>Heure de Casablanca · {showingMinutes?'pas d’une minute':start===end?'moyennes horaires':'période sélectionnée'}</small></div><Chart points={minuteSeries??r.series} metric={metric} bars={metric==='energy_kwh'} minute={showingMinutes}/><div className="chart-footer"><ShieldCheck size={15}/><span>Consommation calculée à partir des index importés.</span><button onClick={()=>navigate('consumption')}>Explorer <ArrowRight size={14}/></button></div></section>
 <section className="card distribution-card"><CardTitle eyebrow="RÉPARTITION DE LA PÉRIODE" title="Quand consommez-vous ?"/><Breakdown report={r}/><div className="card-subnote"><Clock3 size={14}/> {tariffText.schedule}</div></section>
 <section className="card status-card"><CardTitle title="État de l’installation" action={<span className={'badge '+(isStale?'amber':'green')}><span/>{isStale?'Données périmées':mode==='demo'?'Simulation active':'Acquisition active'}</span>}/><div className="installation-grid"><div><span className="equipment-icon"><Gauge size={24}/></span><p><strong>PowerLogic PM5110</strong><small>{mode==='demo'?'Source simulée · aucun matériel interrogé':'Modbus RTU · USB–RS485'}</small></p></div><div><small>Dernière mesure</small><strong>{dateTime(snapshot?.timestamp)}</strong></div><div><small>Plage actuelle</small><strong><i className="period-dot" style={{background:periodColor[data.current_period??'HC']}}/>{periodName[data.current_period??'']??'Indisponible'}</strong></div><div><small>Qualité de la période</small><strong>{format(r.coverage_percent,1)} % <span className="muted">de couverture</span></strong></div></div><button className="text-button" onClick={()=>navigate('electrical')}>Voir toutes les mesures <ArrowRight size={14}/></button></section>
 <section className="insight-card"><span className="insight-icon"><Leaf size={22}/></span><div><span className="eyebrow">PASSER DE LA MESURE À L’ACTION</span><h2>Et si vous décaliez certains usages ?</h2><p>Testez l’effet d’un transfert des heures de pointe vers les heures creuses.</p><button onClick={()=>navigate('optimization')}>Simuler mes économies <ArrowUpRight size={16}/></button></div></section></div></>}
 {page==='electrical'&&r&&<><div className="stats-grid"><Stat label="Puissance active" value={measurement('active_power_total_kw')} unit="kW" icon={Zap} detail="Mesure directe P"/><Stat label="Puissance réactive" value={measurement('reactive_power_total_kvar')} unit="kvar" icon={Activity} detail="Mesure directe Q"/><Stat label="Puissance apparente" value={measurement('apparent_power_total_kva')} unit="kVA" icon={Gauge} detail="Mesure directe S"/><Stat label="Facteur de puissance" value={measurement('power_factor_total')} unit="PF" icon={TrendingUp} detail="PF instantané · ne sert pas à facturer"/></div><ElectricalHistory points={minuteSeries??r.series} minute={showingMinutes}/><div className="two-columns"><section className="card"><CardTitle title="Équilibre des trois phases" eyebrow="VALEURS INSTANTANÉES"/><div className="table-scroll"><table><thead><tr><th>Mesure</th><th>L1</th><th>L2</th><th>L3</th></tr></thead><tbody>{[['Courant','current_l','_a','A'],['Tension phase-neutre','voltage_l','_n_v','V'],['Puissance active','active_power_l','_kw','kW'],['Puissance apparente','apparent_power_l','_kva','kVA']].map(([label,prefix,suffix,unit])=><tr key={label}><td>{label}</td>{[1,2,3].map(i=><td key={i}>{format(measurement(prefix+i+suffix))} {unit}</td>)}</tr>)}</tbody></table></div><div className="voltage-row">{['1_l2','2_l3','3_l1'].map((key,i)=><div key={key}><small>U{i+1}{i===2?1:i+2}</small><strong>{format(measurement('voltage_l'+key+'_v'))} V</strong></div>)}<div><small>Fréquence</small><strong>{format(measurement('frequency_hz'),2)} Hz</strong></div></div></section><section className="card"><CardTitle title="Qualité & disponibilité"/><div className="quality-score"><ShieldCheck size={32}/><strong>{format(r.coverage_percent,1)}<small>%</small></strong><span>du temps couvert sans intervalle long</span></div><div className="quality-list"><p><span>Intervalles manquants</span><strong>{r.gaps}</strong></p><p><span>Index décroissants exclus</span><strong>{r.resets}</strong></p><p><span>Mesures sans PF</span><strong>{r.missing_pf}</strong></p><p><span>Énergie non répartie</span><strong>{format(r.unallocated_energy_kwh)} kWh</strong></p></div><Notice>Les valeurs absentes restent indisponibles. Les TC et le périmètre du compteur devront être vérifiés sur site.</Notice></section></div><section className="card mt"><CardTitle title="État des blocs d’acquisition"/><div className="blocks-grid">{Object.entries(snapshot!.block_status).map(([name,b])=><div key={name}><span className={'status-dot '+(b.status==='fresh'?'green':'amber')}/><strong>{name}</strong><small>{b.status==='fresh'?'Disponible':b.status==='stale'?'Périmé':'Manquant'}</small></div>)}</div></section><Notice warning>La demande maximale historique en kW ne remplace pas la demande contractuelle mensuelle en kVA. Les pénalités restent indisponibles.</Notice></>}
 {page==='consumption'&&r&&<><div className="stats-grid three"><Stat label="Consommation connue" value={r.energy_kwh} unit="kWh" icon={Activity} detail="Différences d’index importés"/><Stat label="Puissance moyenne de période" value={r.average_kw} unit="kW" icon={Gauge} detail={r.average_kw===null?'Indisponible : couverture insuffisante':'Énergie / durée de la période'}/><Stat label="Énergie non répartie" value={r.unallocated_energy_kwh} unit="kWh" icon={ShieldCheck} detail="Connue, mais non attribuable à une plage"/></div>{r.hourly_heatmap&&<Heatmap key={query} points={r.hourly_heatmap} mode={mode}/>}<section className="card"><CardTitle title="Historique de consommation" eyebrow="REPÉRER LES RYTHMES D’ACTIVITÉ"/><Chart points={minuteSeries??r.series} metric="energy_kwh" bars minute={showingMinutes}/><div className="chart-footer"><Info size={15}/>Le graphique présente l’énergie répartie; les intervalles inconnus sont exclus.</div></section><section className="card mt"><CardTitle title="Détail par période"/><div className="table-scroll"><table><thead><tr><th>Période · Casablanca</th><th>Énergie répartie</th><th>Puissance moyenne</th><th>Coût estimé</th></tr></thead><tbody>{r.series.slice(-90).map(p=><tr key={p.timestamp}><td>{p.timestamp.includes('T')?dateTime(p.timestamp):p.timestamp}</td><td>{format(p.energy_kwh)} kWh</td><td>{format(p.power_kw)} kW</td><td>{format(p.cost_mad,2)} MAD</td></tr>)}</tbody></table></div></section><Comparison/></>}
 {page==='costs'&&r&&<><div className="stats-grid three"><Stat label="Coût calculé sur la période" value={r.lines.length?r.total_mad:null} unit="MAD" icon={Wallet} detail={costDetail(r)} dark/><Stat label="Montant hors taxes" value={r.net_mad} unit="MAD" icon={FileText} detail="Arrondi au centime par ligne"/><Stat label="Taxes configurées" value={r.tax_mad} unit="MAD" icon={ShieldCheck} detail="Calculées avec les taux configurés"/></div><div className="two-columns"><section className="card"><CardTitle title="Évolution de la dépense"/><Chart points={minuteSeries??r.series} metric="cost_mad" bars minute={showingMinutes}/></section><section className="card"><CardTitle title="Répartition des usages"/><Breakdown report={r}/></section></div><section className="card mt"><CardTitle title="Chaque charge, expliquée" action={<span className="badge amber">{tariffText.badge}</span>}/><CostTable report={r}/><div className="total-row"><span>Total calculé {r.cost_complete?'':'(partiel)'}</span><strong>{format(r.total_mad,2)} MAD</strong></div></section><Notice>Les dépenses calculées concernent le périmètre du compteur. Elles ne constituent pas la facture officielle de l’école.</Notice></>}
 {page==='invoice'&&r&&<div className="invoice-layout"><section className="invoice-paper"><div className="invoice-top"><div className="invoice-brand"><Zap size={22}/> FORGE / ÉNERGIE</div><span className="badge amber">{r.status.startsWith('Simulation')?'SIMULATION':'ESTIMATION'}</span></div><h2>Facture énergétique</h2><p className="muted">ENSAM Meknès · Département Forge & Fonderie</p><div className="invoice-info"><div><small>PÉRIODE DE CALCUL</small><strong>{dateTime(r.start)} → {dateTime(r.end)}</strong><span>Fin exclusive · Africa/Casablanca</span></div><div><small>COMPTEUR</small><strong>Schneider PM5110</strong><span>{mode==='demo'?'Mesures simulées':'Acquisition Node-RED'}</span></div></div><div className="invoice-index"><div><small>Premier index disponible</small><strong>{format(r.initial_index,3)} <small>kWh</small></strong><span>{dateTime(r.initial_index_at)}</span></div><ArrowRight size={20}/><div><small>Dernier index disponible</small><strong>{format(r.final_index,3)} <small>kWh</small></strong><span>{dateTime(r.final_index_at)}</span></div></div><InvoiceReconciliation report={r}/><CostTable report={r}/><div className="invoice-totals"><p><span>Total HT</span><strong>{format(r.net_mad,2)} MAD</strong></p><p><span>TVA configurée</span><strong>{format(r.tax_mad,2)} MAD</strong></p><p className="grand-total"><span>Total {r.cost_complete?'calculé':'partiel'}</span><strong>{format(r.total_mad,2)} <small>MAD</small></strong></p></div><div className="invoice-disclaimer"><ShieldCheck size={18}/><p>{r.status}. {r.cost_complete?'':'Énergie non répartie et temps non couverts exclus du total. '}Périmètre et contrat à confirmer. Index exacts aux dates affichées; proratisation signalée aux limites.</p></div></section><aside className="invoice-side"><section className="card"><CardTitle title="Prête à être partagée"/><p>Un document traçable avec les index, tarifs appliqués, graphiques et limites de mesure.</p><button className="button primary full" disabled={busy} onClick={invoice}><ArrowDownToLine size={17}/>Télécharger le PDF</button><small>Le calcul est figé au moment de la génération.</small></section><section className="card"><CardTitle title="Ce qui est inclus"/><ul className="checklist">{['Index & horodatages','Détail par plage tarifaire','Taxes configurées','Sources & versions des tarifs','Qualité et limites des données'].map(t=><li key={t}><Check size={15}/>{t}</li>)}</ul></section><Notice warning>Les pénalités PF et dépassements sont indisponibles avec les seules mesures actuelles.</Notice></aside></div>}
 {page==='optimization'&&<Optimization tariff={data.current_tariff}/>}
 {page==='settings'&&<Settings tariff={data.current_tariff} versions={r?.tariff_versions??[]} onSaved={()=>{reload();setToast('Nouvelle version tarifaire enregistrée.');}}/>}
 </>}
 <footer className="page-footer"><span><span className={'status-dot '+(isStale?'amber':'green')}/>{isPreview?'Aperçu hors ligne':'Acquisition locale'} · Africa/Casablanca</span><span>Conçu pour comprendre. Pensé pour agir. <span className="footer-version">v0.1</span></span></footer>
 </main></div>
 {alerts&&<><button className="drawer-scrim" aria-label="Fermer les notifications" onClick={()=>setAlerts(false)}/><aside className="quality-drawer"><div className="card-head"><h2>Qualité des données</h2><button className="icon-button" aria-label="Fermer" onClick={()=>setAlerts(false)}><X size={20}/></button></div><p className="muted">Une estimation utile commence par des mesures fiables.</p>{r?<><div className="quality-score"><ShieldCheck size={30}/><strong>{format(r.coverage_percent,1)}<small>%</small></strong><span>Couverture de la période</span></div>{r.limitations.map((s,i)=><Notice key={i} warning={i>0}>{s}</Notice>)}</>:<p>Aucune mesure disponible.</p>}</aside></>}
 {toast&&<div className="toast" role="status"><CheckCircle2 size={18}/><span>{toast}</span><button className="icon-button" aria-label="Fermer le message" onClick={()=>setToast('')}><X size={16}/></button></div>}
 </div>;
}

function Optimization({tariff}:{tariff:Tariff|null}){
 const [energy,setEnergy]=useState('500'),[from,setFrom]=useState('HP'),[to,setTo]=useState('HC'),[result,setResult]=useState<{savings_total_mad:number;savings_net_mad:number;scope:string}|null>(null),[error,setError]=useState('');
 async function calculate(){try{setError('');setResult(await api('/optimize/shift',{energy_kwh:energy,from_period:from,to_period:to}));}catch(e){setError((e as Error).message);}}
 useEffect(()=>{setResult(null);},[energy,from,to,tariff]);
 return <><div className="optimization-hero"><span className="insight-icon"><Leaf size={27}/></span><div><p className="eyebrow">DÉCALER SANS CONSOMMER PLUS</p><h2>Le bon usage, au bon moment.</h2><p>Évaluez les économies sur l’énergie en déplaçant une quantité de consommation entre deux plages.</p></div></div><div className="two-columns"><section className="card"><CardTitle title="Simulateur de déplacement de charge"/><div className="form-grid"><label>Énergie à déplacer (kWh)<input type="number" min="0" max="1000000" value={energy} onChange={e=>setEnergy(e.target.value)}/></label><label>Depuis<select value={from} onChange={e=>setFrom(e.target.value)}>{['HP','HPL','HC'].map(c=><option key={c} value={c}>{periodName[c]}</option>)}</select></label><label>Vers<select value={to} onChange={e=>setTo(e.target.value)}>{['HC','HPL','HP'].map(c=><option key={c} value={c}>{periodName[c]}</option>)}</select></label></div><div className="formula-box">Économie = énergie déplacée × (tarif initial − tarif cible)</div><button className="button primary" onClick={calculate}>Calculer l’économie <ArrowRight size={16}/></button>{error&&<p className="form-error" role="alert">{error}</p>}</section><section className="saving-card"><span className="eyebrow">POTENTIEL ESTIMÉ</span><div className="saving-amount">{result?format(result.savings_total_mad,2):'—'}<small>MAD</small></div><h3>{result?Number(result.savings_total_mad)>=0?'d’économie sur l’énergie':'de surcoût sur l’énergie':'À vous de simuler.'}</h3><p>{result?.scope??'Renseignez une énergie et les plages tarifaires pour explorer un premier scénario.'}</p><span className="badge">{tariff?.synthetic?'Tarifs fictifs de démonstration':'Tarifs configurés'} · v{tariff?.id}</span></section></div><Notice warning>Validez les horaires de production, la disponibilité des machines et l’effet sur la demande maximale avant toute décision. Aucune économie d’énergie active n’est présumée.</Notice><div className="two-columns mt"><section className="card"><CardTitle title="Consommation spécifique"/><p className="muted">kWh / tonne ou kWh / pièce</p><div className="unavailable">Indisponible</div><p>À activer lorsque les quantités réelles de production seront connues.</p></section><section className="card"><CardTitle title="Compensation réactive"/><div className="unavailable">Étude complémentaire</div><p>Un dimensionnement exige le facteur de déplacement, les harmoniques et une étude de résonance. Aucune réduction automatique de kWh n’est annoncée.</p></section></div></>;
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
     <fieldset className="form-grid" disabled={busy}>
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
