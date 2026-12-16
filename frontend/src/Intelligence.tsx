import {useCallback,useEffect,useRef,useState} from 'react';
import type {PointerEvent} from 'react';
import {Activity,AlertTriangle,BrainCircuit,CheckCircle2,ChevronDown,ChevronUp,Clock3,CloudSun,Cpu,Gauge,Moon,Pencil,RefreshCw,Save,ShieldCheck,Sparkles,Sun,TrendingDown,X,Zap} from 'lucide-react';
import {api,apiPut,ApiError,dateTime,format,periodColor,periodName} from './api';
import {CardTitle,MethodNote,Metric,Notice,PageTabs,Pill,TabPanel,usePageTab} from './ui';
import {PAGE_TABS} from './navModel';
import {isPreview} from './offline';
import {startPolling} from './polling';
import {EVENT_LIST_CAP,actionTone,briefHighlights,briefPoints,capEvents,categoryLabel,componentLabel,filterEvents,historyProgress,hourLabel,hpBands,modelBadge,niceMax,pathOf,pvStatusTone,scaleLinear,severityTone,slotWindow,stackSegments,workerState} from './aiModel';
import type {AiStatus,Anomalies,AnomalyEvent,Brief,Category,Forecast,Metrics,Pending,PvHealth,Regimes} from './aiModel';

type Loaded<T>={data:T|null;error:string;loading:boolean};
type Payload<T>=T|Pending;

function isPending<T>(value:Payload<T>|null):value is Pending{return Boolean(value&&(value as Pending).status==='pending');}

/** GET reloaded whenever `version` changes (a new model run); a late answer for an old version is dropped. */
function useAi<T>(path:string,version:number):Loaded<Payload<T>>{
 const [state,setState]=useState<Loaded<Payload<T>>>({data:null,error:'',loading:true});
 useEffect(()=>{
   if(isPreview)return;
   let active=true;
   api<Payload<T>>(path).then(data=>{if(active)setState({data,error:'',loading:false});})
     .catch((failure:Error)=>{if(active)setState(s=>({...s,error:failure.message,loading:false}));});
   return()=>{active=false;};
 },[path,version]);
 return state;
}

function Waiting({state,title}:{state:Loaded<unknown>;title:string}){
 if(state.error)return <Notice warning>{title} : {state.error}</Notice>;
 if(state.loading)return <p className="muted ai-loading"><RefreshCw size={13} className="spinning"/> Chargement des résultats précalculés…</p>;
 return <Notice>{(state.data as Pending|null)?.reason??'Résultat indisponible.'}</Notice>;
}

const pct=(v:number|null|undefined,d=1)=>v==null?'—':format(v,d)+' %';

/* ===================================================================== */
/* Page                                                                   */
/* ===================================================================== */

export default function Intelligence({canEdit}:{canEdit:boolean}){
 const [version,setVersion]=useState(0);
 const [tab,setTab]=usePageTab('ai');
 const [activeAnomalies,setActiveAnomalies]=useState<number|null>(null);
 const [status,setStatus]=useState<AiStatus|null>(null),[statusError,setStatusError]=useState('');
 const lastRun=useRef<string|null>(null),lastPoll=useRef(Date.now());
 const refreshStatus=useCallback(async()=>{
   try{
     const s=await api<AiStatus>('/ai/status');setStatus(s);setStatusError('');
     if(s.last_run_utc&&s.last_run_utc!==lastRun.current){if(lastRun.current!==null)setVersion(v=>v+1);lastRun.current=s.last_run_utc;}
   }catch(e){setStatusError((e as Error).message);}
 },[]);
 useEffect(()=>{if(isPreview)return;lastPoll.current=Date.now();refreshStatus();return startPolling(refreshStatus,60000,lastPoll);},[refreshStatus]);
 if(isPreview)return <section className="card ai-card"><CardTitle eyebrow="MOTEUR IA PHYSIQUE · RASPBERRY PI" title="Intelligence IA"/><Notice>Aperçu autonome : les modèles (prévision 48 h, anomalies, santé PV, régimes machines) sont calculés par le serveur Forge Énergie. Lancez la plateforme pour les afficher.</Notice></section>;
 const onRecomputed=(s:AiStatus)=>{setStatus(s);lastRun.current=s.last_run_utc;setVersion(v=>v+1);};
 const tabs=PAGE_TABS.ai.map(t=>t.id==='anomalies'?{...t,badge:activeAnomalies,tone:'warning' as const}:t);
 return <div className="ai-page">
   <BriefCard version={version} status={status} statusError={statusError} canEdit={canEdit} onRecomputed={onRecomputed}/>
   <PageTabs base="ai" label="Modules d’analyse IA" tabs={tabs} active={tab} onChange={setTab}/>
   <TabPanel base="ai" id="forecast" active={tab}><ForecastCard version={version}/></TabPanel>
   <TabPanel base="ai" id="anomalies" active={tab}><AnomaliesCard version={version} canEdit={canEdit} onCount={setActiveAnomalies}/></TabPanel>
   <TabPanel base="ai" id="pv" active={tab}><PvHealthCard version={version}/></TabPanel>
   <TabPanel base="ai" id="regimes" active={tab}><RegimesCard version={version} canEdit={canEdit}/></TabPanel>
 </div>;
}

/* ===================================================================== */
/* Status bar & Synthèse IA d’audit                                       */
/* ===================================================================== */

function BriefCard({version,status,statusError,canEdit,onRecomputed}:{version:number;status:AiStatus|null;statusError:string;canEdit:boolean;onRecomputed:(s:AiStatus)=>void}){
 const state=useAi<Brief>('/ai/brief',version);
 const [busy,setBusy]=useState(false),[error,setError]=useState('');
 const worker=workerState(status);
 async function recompute(){
   setBusy(true);setError('');
   try{const s=await api<AiStatus>('/ai/recompute',{});onRecomputed({...s,worker:status?.worker??{enabled:true,running:true,busy:false,interval_s:1800,next_run_utc:null}});}
   catch(e){setError(e instanceof ApiError&&e.status===409?'Un recalcul est déjà en cours : réessayez dans quelques secondes.':e instanceof ApiError&&e.status===403?'Session administrateur locale requise.':(e as Error).message);}
   finally{setBusy(false);}
 }
 const brief=state.data&&!isPending(state.data)?state.data:null;
 return <section className="card ai-card ai-brief" aria-labelledby="ai-brief-title">
   <div className="ai-statusbar" role="status">
     <span className="ai-status-main"><BrainCircuit size={16}/><Pill tone={worker.tone}>{worker.label}</Pill></span>
     <span><Clock3 size={13}/>Dernier calcul : {status?.last_run_utc?dateTime(status.last_run_utc):'—'}{status?.duration_ms!=null&&` · ${format(status.duration_ms/1000,1)} s`}{status?.write_ms!=null&&` · écriture ${format(status.write_ms,1)} ms`}</span>
     {status?.worker.next_run_utc&&<span><RefreshCw size={13}/>Prochain : {dateTime(status.worker.next_run_utc)}</span>}
     {status?.weather&&<span title={status.weather.error??undefined}><CloudSun size={13}/>Météo : {status.weather.source==='open-meteo'?'Open-Meteo à jour':status.weather.source==='cache'?'cache (hors ligne)':'indisponible'}</span>}
     {status?.components&&<span className="ai-components">{Object.entries(status.components).map(([name,c])=><i key={name} className={c.ok?'ok':'ko'} title={`${componentLabel[name]??name} : ${c.ok?format(c.ms,0)+' ms':c.error}`}>{componentLabel[name]??name}</i>)}</span>}
     {canEdit&&<button className="button secondary ai-recompute" onClick={recompute} disabled={busy||status?.worker.busy}><RefreshCw size={14} className={busy?'spinning':undefined}/>{busy?'Recalcul…':'Recalculer les modèles'}</button>}
   </div>
   {(error||statusError)&&<div className="error-banner" role="alert"><AlertTriangle size={17}/>{error||statusError}</div>}
   <div className="card-head ai-brief-head"><div><p className="eyebrow">SYNTHÈSE IA D’AUDIT · 30 DERNIERS JOURS</p><h2 id="ai-brief-title">Synthèse IA d’audit</h2></div>
     {brief&&<Pill tone="neutral" title="Aucun service externe : chaque chiffre provient des mesures et des modèles ci-dessous.">{brief.engine}</Pill>}</div>
   {!brief?<Waiting state={state} title="Synthèse"/>:<BriefBody brief={brief}/>}
 </section>;
}

/** Tiles + takeaways when the brief carries them; an older cached brief falls back to its `summary` paragraph. */
function BriefBody({brief}:{brief:Brief}){
 const highlights=briefHighlights(brief),points=briefPoints(brief);
 return <>
     {highlights.length>0&&<div className="ai-highlights" role="list" aria-label="Indicateurs clés sur 30 jours">
       {highlights.map(h=><div key={h.key} role="listitem" className={'ai-highlight '+h.tone}>
         <small>{h.label}</small><strong title={h.value}>{h.value}</strong>{h.detail&&<span>{h.detail}</span>}</div>)}</div>}
     {points?<ul className="ai-points">{points.map(p=><li key={p.label} className={p.tone}><strong>{p.label}</strong><span>{p.text}</span></li>)}</ul>
       :<p className="ai-summary">{brief.summary}</p>}
     {brief.llm.used&&brief.llm.narrative&&<blockquote className="ai-narrative"><Sparkles size={14}/>{brief.llm.narrative}<small>Reformulation par le service LLM configuré ; les chiffres ci-dessus font foi.</small></blockquote>}
     {brief.llm.enabled&&!brief.llm.used&&brief.llm.error&&<p className="ai-footnote">{brief.llm.error}</p>}
     <p className="eyebrow ai-actions-eyebrow" id="ai-actions-title">ACTIONS PRIORITAIRES</p>
     {brief.actions.length>0?<ol className="ai-actions" aria-labelledby="ai-actions-title">{brief.actions.map(a=>{const caution=actionTone(a)==='caution';
       return <li key={a.priority} className={caution?'caution':undefined}><span className="ai-rank">{a.priority}</span>
       <div><strong>{a.title}</strong>{caution&&<span className="ai-caution-badge"><AlertTriangle size={11}/>À vérifier avant d’agir</span>}<p>{a.detail}</p><small>{a.source}</small></div>
       {a.impact_mad_year!=null&&a.impact_mad_year>0?<span className="ai-impact">≈ {format(a.impact_mad_year,0)}<small>MAD/an</small></span>
         :a.impact_mad_batch!=null?<span className="ai-impact soft">{format(a.impact_mad_batch,2)}<small>MAD / 5 kWh</small></span>:null}
     </li>;})}</ol>:<Notice>Aucune action prioritaire : aucune anomalie ni économie chiffrable détectée sur 30 jours.</Notice>}
     <p className="ai-footnote"><ShieldCheck size={12}/> Sources : {brief.sources.join(' · ')}. Généré le {dateTime(brief.generated_at)}.</p>
   </>;
}

/* ===================================================================== */
/* Prévisions 48 h & créneaux solaires                                    */
/* ===================================================================== */

const FW=900,FH=300,FL=50,FR=884,FT=18,FB=250;

function ForecastChart({points}:{points:Forecast['points']}){
 const [hover,setHover]=useState<number|null>(null);
 const n=points.length;
 const max=niceMax(Math.max(0.5,...points.map(p=>Math.max(p.pv_kw??0,p.load_kw??0))));
 const x=scaleLinear(0,n,FL,FR),y=scaleLinear(0,max,FB,FT);
 const mid=(i:number)=>x(i+0.5);
 const pv=pathOf(points.map((p,i)=>({x:mid(i),y:p.pv_kw==null?null:y(p.pv_kw)})));
 const load=pathOf(points.map((p,i)=>({x:mid(i),y:p.load_kw==null?null:y(p.load_kw)})));
 const pvArea=points.every(p=>p.pv_kw!=null)?`${pv} L${mid(n-1).toFixed(1)},${FB} L${mid(0).toFixed(1)},${FB} Z`:'';
 const ticks=[0,max/2,max];
 function track(e:PointerEvent<SVGSVGElement>){const r=e.currentTarget.getBoundingClientRect();const px=(e.clientX-r.left)*FW/r.width;setHover(Math.max(0,Math.min(n-1,Math.floor((px-FL)/((FR-FL)/n)))));}
 const active=hover===null?null:points[hover];
 return <div className="chart-wrap ai-chart">
   <svg viewBox={`0 0 ${FW} ${FH}`} role="img" aria-label="Prévision sur 48 heures de la production PV et de la charge de l’atelier"
     onPointerMove={track} onPointerDown={track} onPointerLeave={()=>setHover(null)}>
     {hpBands(points).map(b=><rect key={b.from} x={x(b.from)} y={FT} width={x(b.to+1)-x(b.from)} height={FB-FT} className="ai-hp-band"/>)}
     {ticks.map(t=><g key={t}><line x1={FL} x2={FR} y1={y(t)} y2={y(t)} stroke="#e8ece7" strokeDasharray={t?'3 5':undefined}/><text x={FL-8} y={y(t)+4} textAnchor="end" className="axis-text">{format(t,max<4?1:0)}</text></g>)}
     <text x={4} y={11} className="axis-text">kW</text>
     {points.map((p,i)=>p.start_local.slice(11,13)==='00'?<g key={i}><line x1={x(i)} x2={x(i)} y1={FT} y2={FB+6} stroke="#cfd8cb"/><text x={x(i)+4} y={FH-28} className="axis-text">{p.start_local.slice(8,10)}/{p.start_local.slice(5,7)}</text></g>:null)}
     {points.map((p,i)=>i%6===0?<text key={'h'+i} x={mid(i)} y={FH-12} textAnchor="middle" className="axis-text">{hourLabel(p.start_local)}</text>:null)}
     {pvArea&&<path d={pvArea} className="ai-pv-area"/>}
     <path d={pv} fill="none" className="ai-pv-line"/>
     <path d={load} fill="none" className="ai-load-line"/>
     {active&&<g pointerEvents="none"><line x1={mid(hover!)} x2={mid(hover!)} y1={FT} y2={FB} stroke="#74887d" strokeDasharray="3 4"/>
       {active.pv_kw!=null&&<circle cx={mid(hover!)} cy={y(active.pv_kw)} r="4.5" className="ai-pv-dot"/>}
       {active.load_kw!=null&&<circle cx={mid(hover!)} cy={y(active.load_kw)} r="4.5" className="ai-load-dot"/>}</g>}
   </svg>
   {active&&<div className="chart-tooltip" style={{left:`${Math.max(3,Math.min(68,mid(hover!)/FW*100-10))}%`}}>
     {active.start_local.slice(8,10)}/{active.start_local.slice(5,7)} {active.start_local.slice(11,16)} · {periodName[active.period??'']??'—'}
     <strong>PV {active.pv_kw==null?'non prévu':format(active.pv_kw,2)+' kW'}</strong>
     <span>Atelier {active.load_kw==null?'—':format(active.load_kw,2)+' kW'} · G {active.irradiance_w_m2==null?'—':format(active.irradiance_w_m2,0)+' W/m²'}{active.temperature_c!=null&&` · ${format(active.temperature_c,0)} °C`}</span></div>}
 </div>;
}

function MetricsLine({label,m,unit='kW'}:{label:string;m:Metrics|null|undefined;unit?:string}){
 if(!m||!m.n)return <span className="ai-metric"><b>{label}</b> validation indisponible</span>;
 return <span className="ai-metric"><b>{label}</b> MAE {format(m.mae_kw,2)} {unit} · RMSE {format(m.rmse_kw,2)} {unit} · R² {m.r2==null?'—':format(m.r2,2)} · n = {m.n_hours??m.n}</span>;
}

function ForecastCard({version}:{version:number}){
 const state=useAi<Forecast>('/ai/forecast',version);
 const f=state.data&&!isPending(state.data)?state.data:null;
 const header=<CardTitle eyebrow="OPEN-METEO · MODÈLE CALIBRÉ SUR L’ONDULEUR FORGE · PROFIL ATELIER" title="Prévisions 48 h (PV & atelier)"
   action={f?<Pill tone={modelBadge(f.pv_model).tone}>{modelBadge(f.pv_model).label}</Pill>:undefined}/>;
 if(!f)return <section className="card ai-card">{header}<Waiting state={state} title="Prévision"/></section>;
 const pm=f.pv_model,lm=f.load_model;
 return <section className="card ai-card" aria-label="Prévisions 48 heures">
   {header}
   <ForecastChart points={f.points}/>
   <div className="ldc-legend"><span><i className="ai-swatch pv"/>PV Forge prévu</span><span><i className="ai-swatch load"/>Charge atelier attendue</span><span><i className="ai-swatch hp"/>Heures de pointe ONEE (HP)</span>
     {f.weather&&<span className="muted">Météo : {f.weather.source==='open-meteo'?'Open-Meteo, '+dateTime(f.weather.fetched_at):f.weather.source==='cache'?`cache du ${dateTime(f.weather.fetched_at)} (hors ligne)`:'indisponible'}</span>}</div>
   {f.missing_weather_hours>0&&<Notice warning>{f.missing_weather_hours} heure(s) sans prévision météo : la production PV n’y est pas prévue (aucune extrapolation).</Notice>}
   <div className="ai-accuracy" aria-label="Précision des modèles">
     <div><Pill tone={pm.status==='calibrated'?'green':'amber'}>{pm.mode==='ridge'?`Ridge λ = ${format(pm.ridge_lambda??0,1)}`:'Physique P_phys'}</Pill>
       <MetricsLine label="PV (validation)" m={pm.validation.model}/>
       {pm.mode==='ridge'&&<MetricsLine label="Physique seul" m={pm.validation.physical}/>}
       <MethodNote summary="Validation PV">{pm.validation.basis} {pm.reason} k_eff = {format(pm.k_eff_kwp,3)} kWp ({pm.calibration_mode}).</MethodNote></div>
     <div><Pill tone={lm.status==='calibrated'?'green':'amber'}>{lm.status==='calibrated'?'Atelier validé':'Atelier provisoire'}</Pill>
       <MetricsLine label="Charge (7 derniers jours)" m={lm.metrics}/>
       {lm.metrics&&lm.reference_zero?.rmse_kw!=null&&<span className="ai-metric"><b>Référence « 0 kW »</b> RMSE {format(lm.reference_zero.rmse_kw,2)} kW</span>}
       <MethodNote summary="Validation atelier">{lm.method}. {lm.holdout??lm.reason}</MethodNote></div>
   </div>
   <h3 className="ai-subtitle"><Sun size={15}/>Créneaux solaires recommandés <small>2 h, PV ≥ 0,8 kW, hors heures de pointe</small></h3>
   {f.slots.length===0?<Notice>Aucun créneau de 2 h avec au moins 0,8 kW de PV prévu hors heures de pointe sur les 48 prochaines heures.</Notice>:
   <div className="ai-slots">{f.slots.map(s=><article key={s.rank} className={'ai-slot'+(s.rank===1?' best':'')}>
     <span className="ai-slot-rank">#{s.rank}</span>
     <strong>{slotWindow(s.start_local,s.end_local)}</strong>
     <p>{s.periods.map(c=><span key={c} className="ai-period"><i className="period-dot" style={{background:periodColor[c]}}/>{periodName[c]??c}</span>)}{!s.operating_hours&&<span className="ai-period off">hors horaires d’atelier</span>}</p>
     <dl><div><dt>PV prévu</dt><dd>{format(s.pv_kw,2)} kW</dd></div><div><dt>Atelier</dt><dd>{format(s.load_kw,2)} kW</dd></div>
       <div><dt>Couvrable par le PV</dt><dd>{format(s.pv_coverable_kwh,1)} kWh</dd></div></dl>
     <div className="ai-slot-gain">{s.mad_saved_per_5kwh==null?'—':format(s.mad_saved_per_5kwh,2)}<small> MAD économisés / lot de 5 kWh sorti des HP</small></div>
   </article>)}</div>}
   {f.notes.map(n=><Notice key={n}>{n}</Notice>)}
   {f.synthetic_tariff&&<p className="ai-footnote">Tarif fictif de démonstration : montants indicatifs.</p>}
 </section>;
}

/* ===================================================================== */
/* Anomalies & charges fantômes                                           */
/* ===================================================================== */

const filters:[Category|'all',string][]=[['all','Toutes'],['phantom_load','Charges fantômes'],['power_surge','Pointes'],['power_quality_shift','Réactif / cos φ']];
const categoryIcon={phantom_load:Moon,power_surge:Zap,power_quality_shift:Activity};

function AnomaliesCard({version,canEdit,onCount}:{version:number;canEdit:boolean;onCount:(count:number|null)=>void}){
 const [tick,setTick]=useState(0);
 const state=useAi<Anomalies>('/ai/anomalies',version*1000+tick);
 const [category,setCategory]=useState<Category|'all'>('all'),[showAck,setShowAck]=useState(false),[error,setError]=useState('');
 const [expanded,setExpanded]=useState(false);
 const data=state.data&&!isPending(state.data)?state.data as Anomalies:null;
 const active=data?.summary.total_active??null;
 useEffect(()=>{onCount(active);},[active,onCount]);
 async function acknowledge(event:AnomalyEvent){
   setError('');
   try{await api(`/ai/anomalies/${event.id}/ack`,{});setTick(t=>t+1);}
   catch(e){setError(e instanceof ApiError&&e.status===403?'Session administrateur locale requise.':(e as Error).message);}
 }
 const header=<CardTitle eyebrow="MAD ROBUSTE · MAHALANOBIS DIAGONALE · CRÉNEAU (TYPE DE JOUR, HEURE)" title="Détection d’anomalies & charges fantômes"/>;
 if(!data)return <section className="card ai-card">{header}<Waiting state={state} title="Anomalies"/></section>;
 const s=data.summary;
 if(s.status==='pending'||s.available===false)return <section className="card ai-card">{header}<Notice>{s.reason}</Notice></section>;
 const events=filterEvents(data.events,category,showAck);
 const {shown,hidden}=capEvents(events,expanded);
 return <section className="card ai-card" aria-label="Détection d’anomalies">
   {header}
   <div className="metric-grid ai-kpis">
     <Metric label="Anomalies actives" value={format(s.total_active??0,0)} detail="Non acquittées, 30 derniers jours" tone={(s.total_active??0)>0?'amber':'green'}/>
     <Metric label="Charges fantômes" value={format(s.phantom_events??0,0)} detail={s.phantom?.threshold_kw!=null?`Seuil ${format(s.phantom.threshold_kw,2)} kW · veille de référence ${format(s.phantom.baseline_kw,2)} kW`:s.phantom?.reason}/>
     <Metric label="Gaspillage annualisé" value={format(s.estimated_annual_waste_mad??0,0)} unit="MAD/an" detail={s.annualization} tone={(s.estimated_annual_waste_mad??0)>0?'amber':'green'}/>
     <Metric label="Dernier balayage" value={s.last_scan_utc?dateTime(s.last_scan_utc):'—'} detail={`${format(s.covered_days,1)} j couverts · ${s.surge_events??0} pointe(s) · ${s.pq_events??0} dérive(s) réactive(s)`}/>
   </div>
   <div className="ai-filters">
     <div className="segmented" role="group" aria-label="Filtrer par catégorie">{filters.map(([value,label])=><button key={value} className={category===value?'selected':''} aria-pressed={category===value} onClick={()=>{setCategory(value);setExpanded(false);}}>{label}</button>)}</div>
     <label className="checkbox-label"><input type="checkbox" checked={showAck} onChange={e=>{setShowAck(e.target.checked);setExpanded(false);}}/>Afficher les anomalies acquittées</label>
   </div>
   {error&&<div className="error-banner" role="alert">{error}</div>}
   {events.length===0?<div className="ai-empty"><CheckCircle2 size={22}/><p>Aucune anomalie {category==='all'?'':categoryLabel[category].toLowerCase()+' '}{showAck?'':'active '}sur la période analysée.</p></div>:
   <><ul className="ai-events" id="ai-event-list">{shown.map(e=>{const Icon=categoryIcon[e.category];return <li key={e.id} className={e.acknowledged?'acked':''}>
     <span className={'ai-event-icon tone-'+severityTone(e.severity)}><Icon size={15}/></span>
     <div className="ai-event-body"><div className="ai-event-top"><strong>{e.title}</strong><Pill tone={severityTone(e.severity)}>{e.severity==='critical'?'Critique':e.severity==='warning'?'À surveiller':'Info'}</Pill>
       <small>{dateTime(e.start_utc)} → {dateTime(e.end_utc)}</small></div>
       <p>{e.detail}</p></div>
     <div className="ai-event-figures">{e.wasted_kwh!=null&&<span><b>{format(e.wasted_kwh,1)}</b> kWh gaspillés</span>}{e.annualized_mad!=null&&<span><b>{format(e.annualized_mad,0)}</b> MAD/an</span>}
       {e.acknowledged?<span className="muted">Acquittée</span>:canEdit&&<button className="button secondary" onClick={()=>acknowledge(e)}><CheckCircle2 size={13}/>Acquitter</button>}</div>
   </li>;})}</ul>
   {(hidden>0||expanded&&events.length>EVENT_LIST_CAP)&&<button className="button secondary ai-more" aria-expanded={expanded} aria-controls="ai-event-list" onClick={()=>setExpanded(v=>!v)}>
     {expanded?<><ChevronUp size={14}/>Réduire la liste</>:<><ChevronDown size={14}/>Afficher les {hidden} autres anomalies</>}</button>}</>}
   <MethodNote><Gauge size={12}/> {s.method} {s.phantom?.rule&&`Charge fantôme : ${s.phantom.rule}.`}</MethodNote>
 </section>;
}

/* ===================================================================== */
/* Santé PV flotte & encrassement                                         */
/* ===================================================================== */

function PeerChart({days,trend}:{days:PvHealth['days'];trend:PvHealth['trend']}){
 const W=900,H=220,L=40,R=890,T=12,B=190;
 const values=days.map(d=>d.peer_ratio_pct);
 const lo=Math.floor(Math.min(...values,trend?.current_ratio_pct??100)-3),hi=Math.ceil(Math.max(...values,trend?.baseline_ratio_pct??0)+3);
 const x=scaleLinear(0,Math.max(1,days.length-1),L+6,R-6),y=scaleLinear(lo,hi,B,T);
 const first=new Date(days[0]?.day??0).getTime();
 const dayIndex=(d:string)=>(new Date(d).getTime()-first)/86400000;
 const span=Math.max(1,dayIndex(days[days.length-1]?.day??days[0]?.day));
 const xt=scaleLinear(0,span,L+6,R-6);
 return <svg className="ai-peer" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Ratio journalier Forge sur moyenne du campus">
   {[lo,Math.round((lo+hi)/2),hi].map(t=><g key={t}><line x1={L} x2={R} y1={y(t)} y2={y(t)} stroke="#eef1ea"/><text x={L-6} y={y(t)+4} textAnchor="end" className="axis-text">{format(t,0)}</text></g>)}
   {trend&&<line x1={xt(0)} x2={xt(span)} y1={y(trend.intercept_pct)} y2={y(trend.intercept_pct+trend.slope_pct_per_week/7*span)} className="ai-trend"/>}
   <path d={pathOf(days.map((d,i)=>({x:x(i),y:y(d.peer_ratio_pct)})))} fill="none" stroke="#1d6a4c" strokeWidth="1.6"/>
   {days.map((d,i)=><circle key={d.day} cx={x(i)} cy={y(d.peer_ratio_pct)} r="3" fill="#1d6a4c"><title>{d.day.split('-').reverse().join('/')} : {format(d.peer_ratio_pct,1)} % ({d.peer_minutes} min){d.pr!=null?` · PR ${format(d.pr,2)}`:''}</title></circle>)}
   {days.length>0&&<><text x={L} y={H-6} className="axis-text">{days[0].day.split('-').reverse().slice(0,2).join('/')}</text><text x={R} y={H-6} textAnchor="end" className="axis-text">{days[days.length-1].day.split('-').reverse().slice(0,2).join('/')}</text></>}
   <text x={(L+R)/2} y={H-6} textAnchor="middle" className="axis-text">Forge ÷ moyenne campus (%)</text>
 </svg>;
}

function PvHealthCard({version}:{version:number}){
 const state=useAi<PvHealth>('/ai/pv-health',version);
 const h=state.data&&!isPending(state.data)?state.data:null;
 const header=<CardTitle eyebrow="10 ONDULEURS ENSAM MEKNÈS · MQTT MESURÉ UNIQUEMENT" title="Santé PV flotte & encrassement"
   action={h?.label?<Pill tone={pvStatusTone(h.status)}>{h.label}</Pill>:undefined}/>;
 if(!h)return <section className="card ai-card">{header}<Waiting state={state} title="Santé PV"/></section>;
 if(!h.available)return <section className="card ai-card">{header}<Notice>{h.reason}</Notice></section>;
 const t=h.trend;
 return <section className="card ai-card" aria-label="Santé PV et encrassement">
   {header}
   {h.status==='insufficient_history'&&<div className="ai-progress" aria-label={`${h.measured_days} jours mesurés sur ${h.required_days}`}>
     <div className="ai-progress-head"><span>Historique MQTT mesuré</span><strong>{h.measured_days} / {h.required_days} jours</strong></div>
     <div className="ai-progress-bar"><i style={{width:historyProgress(h.measured_days,h.required_days)+'%'}}/></div></div>}
   <p className={'ai-health-message tone-'+pvStatusTone(h.status)}>{h.message}</p>
   {h.days.length>0?<PeerChart days={h.days} trend={t}/>:<Notice>Aucune journée avec au moins 30 minutes de comparaison campus (moyenne ≥ 0,4 kW).</Notice>}
   <div className="ai-mini-grid">
     <Metric label="Pente Theil-Sen" value={t?format(t.slope_pct_per_week,2,):'—'} unit={t?'pt %/sem.':undefined} detail={t?`Seuil de bruit ±${format(t.noise_floor_pct_per_week,2)} · σ ${format(t.sigma_pct,2)} pt`:'Au moins 2 jours'} tone={h.status==='soiling_probable'?'amber':undefined}/>
     <Metric label="Ratio initial → actuel" value={t?<>{pct(t.baseline_ratio_pct)} <TrendingDown size={13}/> {pct(t.current_ratio_pct)}</>:'—'} detail="Médianes des premiers et derniers jours"/>
     <Metric label="Mesure instantanée" value={h.instant?.ratio_pct!=null?pct(h.instant.ratio_pct):h.instant?'Nuit':'—'} detail={h.instant?`Forge ${format(h.instant.forge_kw,2)} kW · campus ${format(h.instant.campus_avg_kw,2)} kW`:'Pas de minute MQTT récente'} tone={h.instant?.status==='fault'?'critical':undefined}/>
   </div>
   {h.soiling&&<div className="ai-roi"><TrendingDown size={18}/><div><strong>Nettoyage : retour en {h.soiling.payback_months==null?'—':format(h.soiling.payback_months,1)+' mois'}</strong>
     <p>Perte ≈ {format(h.soiling.loss_pct,1)} % · {format(h.soiling.lost_kwh_month,1)} kWh/mois{h.soiling.lost_mad_month!=null?` · ${format(h.soiling.lost_mad_month,2)} MAD/mois`:' · valeur MAD indisponible (pas de point de contrôle PV)'} · nettoyage {format(h.soiling.cleaning_cost_mad,0)} MAD.</p><small>{h.soiling.basis}</small></div></div>}
   {h.faults.length>0&&<div className="ai-faults"><strong><AlertTriangle size={14}/>Chutes &gt; 15 % sous le campus (7 derniers jours)</strong>
     <ul>{h.faults.slice(0,5).map(f=><li key={f.start_utc}>{dateTime(f.start_utc)} · {f.minutes} min · −{format(f.deficit_pct,0)} % ({format(f.forge_kw,2)} kW contre {format(f.campus_avg_kw,2)} kW)</li>)}</ul></div>}
   <MethodNote><Sun size={12}/> {h.method} Source : {h.source}.</MethodNote>
 </section>;
}

/* ===================================================================== */
/* Empreinte machines (NILM-lite)                                         */
/* ===================================================================== */

const regimeColors=['#c9d4c4','#9abf89','#2f7d5b','#c98a3d'];

function RegimesCard({version,canEdit}:{version:number;canEdit:boolean}){
 const [tick,setTick]=useState(0);
 const state=useAi<Regimes>('/ai/regimes',version*1000+tick);
 const [editing,setEditing]=useState<number|null>(null),[draft,setDraft]=useState(''),[error,setError]=useState('');
 const r=state.data&&!isPending(state.data)?state.data:null;
 async function rename(id:number){
   setError('');
   try{await apiPut('/ai/regimes/labels',{labels:{[String(id)]:draft}});setEditing(null);setTick(t=>t+1);}
   catch(e){setError(e instanceof ApiError&&e.status===403?'Session administrateur locale requise.':e instanceof ApiError&&e.status===422?'Nom : 1 à 40 caractères.':(e as Error).message);}
 }
 const header=<CardTitle eyebrow="K-MEANS++ DÉTERMINISTE · BLOCS 10 MIN (P, Q, S) · 30 JOURS" title="Empreinte machines (NILM-lite)"
   action={r?.available&&r.silhouette!=null?<Pill tone={r.silhouette>=0.5?'green':r.silhouette>=0.25?'amber':'critical'} title={r.silhouette_note}>Silhouette {format(r.silhouette,2)}</Pill>:undefined}/>;
 if(!r)return <section className="card ai-card">{header}<Waiting state={state} title="Régimes"/></section>;
 if(!r.available)return <section className="card ai-card">{header}<Notice>{r.reason}</Notice></section>;
 const rows:[string,(v:Regimes['regimes'][number])=>number|null][]=[['Temps',g=>g.time_pct],['Énergie',g=>g.energy_pct],['Coût TOU',g=>g.cost_pct]];
 return <section className="card ai-card" aria-label="Empreinte machines">
   {header}
   <div className="ai-stacks">{rows.map(([label,get])=>{const segments=stackSegments(r.regimes.map(get));return <div key={label} className="ai-stack-row"><span>{label}</span>
     <div className="ai-stack" role="img" aria-label={`${label} : `+r.regimes.map(g=>`${g.label} ${pct(get(g))}`).join(', ')}>{r.regimes.map((g,i)=>segments[i].width>0&&<i key={g.id} style={{left:segments[i].left+'%',width:segments[i].width+'%',background:regimeColors[g.id%regimeColors.length]}} title={`${g.label} : ${pct(get(g))}`}>{segments[i].width>=9?pct(get(g),0):''}</i>)}</div></div>;})}</div>
   {error&&<div className="error-banner" role="alert">{error}</div>}
   <div className="table-scroll"><table className="ai-regimes"><thead><tr><th>Régime</th><th>P</th><th>Q</th><th>S</th><th>cos φ</th><th>Temps</th><th>Énergie</th><th>Coût</th></tr></thead>
     <tbody>{r.regimes.map(g=><tr key={g.id}><td><i className="ai-regime-dot" style={{background:regimeColors[g.id%regimeColors.length]}}/>
       {editing===g.id?<span className="ai-rename"><input autoFocus maxLength={40} value={draft} aria-label="Nouveau nom du régime" onChange={e=>setDraft(e.target.value)} onKeyDown={e=>{if(e.key==='Enter')rename(g.id);if(e.key==='Escape')setEditing(null);}}/>
         <button className="icon-button" aria-label="Enregistrer le nom" onClick={()=>rename(g.id)}><Save size={14}/></button><button className="icon-button" aria-label="Annuler" onClick={()=>setEditing(null)}><X size={14}/></button></span>
       :<><strong>{g.label}</strong>{g.custom_label&&<small title={`Nom par défaut : ${g.default_label}`}> · renommé</small>}{canEdit&&<button className="icon-button ai-edit" aria-label={`Renommer ${g.label}`} onClick={()=>{setEditing(g.id);setDraft(g.label);}}><Pencil size={12}/></button>}</>}</td>
       <td>{format(g.centroid.p_kw,2)} kW</td><td>{format(g.centroid.q_kvar,2)} kvar</td><td>{format(g.centroid.s_kva,2)} kVA</td><td>{g.centroid.cos_phi==null?'—':format(g.centroid.cos_phi,2)}</td>
       <td>{format(g.hours,0)} h <small>{pct(g.time_pct)}</small></td><td>{format(g.energy_kwh,1)} kWh <small>{pct(g.energy_pct)}</small></td><td>{g.cost_mad==null?'—':format(g.cost_mad,0)+' MAD'} <small>{pct(g.cost_pct)}</small></td></tr>)}</tbody></table></div>
   <MethodNote><Cpu size={12}/> {r.n_blocks} blocs ({r.n_active} actifs, {r.n_idle} en veille) · {r.n_clusters} régime(s) · {r.silhouette_note}{r.merged_note?` ${r.merged_note}`:''} {r.method}{r.synthetic_tariff?' Tarif fictif.':''}</MethodNote>
 </section>;
}
