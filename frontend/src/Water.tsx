import {useCallback,useEffect,useRef,useState} from 'react';
import {AlertTriangle,CheckCircle2,Clock3,Droplets,Gauge,RefreshCw,Save,ShieldCheck,Siren,Wallet,Waves,Wifi,WifiOff} from 'lucide-react';
import {api,apiPut,ApiError,dateTime,format} from './api';
import {isPreview} from './offline';
import {startPolling} from './polling';
import {CardTitle,MethodNote,Metric,Notice,Pill,Stat} from './ui';
import {chartBars,channelText,collectionNotice,durationText,LEAK_COLOR,parseKeys,sharePct,streamTone,volumeParts,
  WATER_COLOR,WATER_PERIODS,WATER_STEP_LABEL,watchdogTone,waterStep} from './waterModel';
import type {LeakEpisode,WaterHistory,WaterLive,WaterMetric,WaterSettings} from './waterModel';

/** Live water state: in-memory collector snapshot, every 15 s while the overview or the water page is open. */
export function useWaterLive(active:boolean){
 const [live,setLive]=useState<WaterLive|null>(null),[error,setError]=useState('');
 const last=useRef(Date.now());
 const refresh=useCallback(async()=>{try{setLive(await api<WaterLive>('/water/live'));setError('');}catch(e){setError((e as Error).message);}},[]);
 const enabled=!isPreview&&active;
 useEffect(()=>{if(enabled){last.current=Date.now();refresh();}},[enabled,refresh]);
 useEffect(()=>enabled?startPolling(refresh,15000,last):undefined,[enabled,refresh]);
 return {live,error,refresh};
}
export type WaterState=ReturnType<typeof useWaterLive>;

function useWaterHistory(days:number){
 const [data,setData]=useState<WaterHistory|null>(null),[error,setError]=useState('');
 const last=useRef(Date.now()),request=useRef(0);
 const refresh=useCallback(async()=>{
   const id=++request.current;
   try{const value=await api<WaterHistory>('/water/history?days='+days);if(id===request.current){setData(value);setError('');}}
   catch(e){if(id===request.current)setError((e as Error).message);}
 },[days]);
 useEffect(()=>{if(!isPreview){last.current=Date.now();refresh();}},[refresh]);
 useEffect(()=>isPreview?undefined:startPolling(refresh,60000,last),[refresh]);
 return {data,error,refresh};
}

export function WaterStatusPill({live}:{live:WaterLive|null}){
 const tone=streamTone(live?.status);
 return <span className={'pv-status pv-status-'+(tone==='green'?'green':tone==='amber'?'amber':'neutral')}
   title={live?.last_rx_utc?'Dernier message : '+dateTime(live.last_rx_utc):'Aucun message reçu'}>
   {live?.status==='live'?<Wifi size={12}/>:<WifiOff size={12}/>}{live?.status_label??'Hors ligne'}</span>;
}

export function WatchdogPill({live}:{live:WaterLive|null}){
 const w=live?.leak_watchdog;
 return <Pill tone={watchdogTone(w?.status)}>{w?.label??'Indisponible'}</Pill>;
}

/** Compact row of the « État de l’installation » card (Vue d’ensemble). */
export function WaterInstallationRow({live,onOpen}:{live:WaterLive|null;onOpen:()=>void}){
 return <div className="installation-grid pv-installation water-installation">
   <div><span className="equipment-icon water-equipment"><Droplets size={22}/></span><p><strong>Débitmètre Forge ({live?.source.channel??'—'})</strong><small>MQTT · {live?.source.topic??'—'} · lecture seule</small></p></div>
   <div><small>Dernière mesure</small><strong>{dateTime(live?.last_rx_utc)}</strong></div>
   <div><small>Débit actuel</small><strong>{live?.flow_l_min!=null?format(live.flow_l_min,2)+' L/min':'Indisponible'}</strong></div>
   <div><small>Sentinelle fuites</small><strong><button className="water-row-link" onClick={onOpen}><WatchdogPill live={live}/></button></strong></div>
 </div>;
}

function EpisodeText({episode}:{episode:LeakEpisode}){
 return <>{format(episode.median_flow_l_min,2)} L/min depuis {durationText(episode.minutes)} · {format(episode.rate_l_h,1)} L/h ·
   perte projetée <strong>{format(episode.projected_m3_month,1)} m³/mois ≈ {format(episode.projected_mad_month,0)} MAD/mois</strong></>;
}

function Sentinel({live}:{live:WaterLive|null}){
 const w=live?.leak_watchdog;
 const tone=watchdogTone(w?.status);
 const episode=w?.burst??w?.night_leak??null;
 const Icon=tone==='critical'?Siren:tone==='amber'?AlertTriangle:ShieldCheck;
 const blind=live&&live.status!=='live'&&live.status!=='stale';
 return <section className={'card water-sentinel tone-'+tone} aria-live="polite" aria-label="Sentinelle fuites nocturnes">
   <span className="water-sentinel-icon"><Icon size={24}/></span>
   <div className="water-sentinel-body">
     <p className="eyebrow">SENTINELLE FUITES NOCTURNES · 20 H → 07 H ET JOURS NON OUVRÉS</p>
     <h2>{w?.label??'En attente du flux eau'}</h2>
     {episode?<p>{episode.label} depuis le {dateTime(episode.start_utc)} : <EpisodeText episode={episode}/>.</p>
       :w?.status==='watching'?<p>Débit au-dessus du seuil depuis {Math.max(w.running_minutes.night_leak,w.running_minutes.burst)} min : confirmation en cours (aucune alerte avant la durée minimale).</p>
       :<p>{w?.closed_hours_now?'Surveillance nocturne active : tout débit continu au-dessus du seuil sera signalé.':'Heures d’exploitation : seul le surdébit est surveillé, la veille nocturne reprend à 20 h.'}</p>}
     {blind&&<p className="water-sentinel-warning"><WifiOff size={13}/> Flux MQTT {live?.status_label.toLowerCase()} : la sentinelle ne voit plus le débit.</p>}
     {w&&<MethodNote summary="Règles de détection">{w.rules.night}. {w.rules.burst}. {w.rules.projection}</MethodNote>}
   </div>
   <WaterStatusPill live={live}/>
 </section>;
}

function xLabel(timestamp:string,resolution:'hour'|'day'){
 return resolution==='day'?timestamp.slice(8,10)+'/'+timestamp.slice(5,7):timestamp.slice(11,13)==='00'?timestamp.slice(8,10)+'/'+timestamp.slice(5,7):timestamp.slice(11,13)+' h';
}

function WaterChart({history,metric}:{history:WaterHistory;metric:WaterMetric}){
 const W=900,H=210,left=44,bottom=26,top=10;
 const plotW=W-left-6,plotH=H-top-bottom;
 const mnf=metric==='flow'?history.mnf_l_min:null;
 const values=history.series.map(p=>metric==='flow'?p.mean_flow_l_min??0:p.volume_l);
 const {bars,max}=chartBars(history.series,metric,plotW,plotH,undefined);
 const scale=mnf!=null&&mnf>max?chartBars(history.series,metric,plotW,plotH,mnf*1.2):{bars,max};
 const [hover,setHover]=useState<number|null>(null);
 const unit=metric==='flow'?'L/min':'L';
 const every=history.resolution==='day'?5:history.days<=1?3:24;
 const point=hover==null?null:history.series[hover];
 return <div className="water-chart">
   <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${metric==='flow'?'Débit moyen':'Volume'} par ${history.resolution==='day'?'jour':'heure'}`} onMouseLeave={()=>setHover(null)}>
     {[0,0.5,1].map(f=><g key={f}><line x1={left} x2={W-6} y1={top+plotH*(1-f)} y2={top+plotH*(1-f)} className="water-grid"/>
       <text x={left-6} y={top+plotH*(1-f)+3} textAnchor="end" className="axis-text">{format(scale.max*f,scale.max*f<10&&f>0?1:0)}</text></g>)}
     <g transform={`translate(${left},${top})`}>
       {scale.bars.map(b=><rect key={b.index} x={b.x} y={b.y} width={b.width} height={b.height} rx={Math.min(2,b.width/3)}
         fill={b.leak?LEAK_COLOR:WATER_COLOR} opacity={hover==null||hover===b.index?1:0.55} onMouseEnter={()=>setHover(b.index)}/>)}
       {scale.bars.map(b=><rect key={'h'+b.index} x={b.x} y={0} width={b.width} height={plotH} fill="transparent" onMouseEnter={()=>setHover(b.index)}/>)}
       {mnf!=null&&<g><line x1={0} x2={plotW} y1={plotH-mnf/scale.max*plotH} y2={plotH-mnf/scale.max*plotH} className="water-mnf"/>
         <text x={4} y={plotH-mnf/scale.max*plotH-5} className="water-mnf-label">MNF {format(mnf,2)} L/min</text></g>}
       {history.series.map((p,i)=>i%every===0||history.series.length<=12?<text key={'x'+i} x={i*plotW/history.series.length+plotW/history.series.length/2} y={plotH+16} textAnchor="middle" className="axis-text">{xLabel(p.timestamp,history.resolution)}</text>:null)}
     </g>
   </svg>
   {point&&<div className="chart-tooltip water-tooltip" style={{left:`min(calc(${(hover!+0.5)/history.series.length*100}% + 10px), calc(100% - 190px))`}}>
     {history.resolution==='day'?point.timestamp.split('-').reverse().join('/'):point.timestamp.slice(8,10)+'/'+point.timestamp.slice(5,7)+' '+point.timestamp.slice(11,16)}
     <strong>{format(values[hover!],metric==='flow'?2:0)} {unit}</strong>
     {format(point.volume_l,0)} L · pic {format(point.peak_flow_l_min,2)} L/min · {format(point.cost_mad,2)} MAD{point.leak?' · épisode de fuite':''}
   </div>}
 </div>;
}

function HistoryCard({topic}:{topic?:string|null}){
 const [days,setDays]=useState<number>(7),[metric,setMetric]=useState<WaterMetric>('flow');
 const {data,error}=useWaterHistory(days);
 const notice=data&&collectionNotice(data.collection_started_utc,data.start_utc);
 const lastNight=data?.nights.at(-1);
 const volume=volumeParts(data?.volume_l);
 return <section className="card mt water-history" aria-label="Historique débit et MNF">
   <CardTitle eyebrow="VOLUMES, PICS ET DÉBIT MINIMAL NOCTURNE" title="Historique débit & débit minimal nocturne (MNF)" action={<div className="water-controls">
     <div className="segmented" role="group" aria-label="Grandeur affichée">{([['flow','Débit'],['volume','Volume']] as const).map(([value,label])=><button key={value} className={metric===value?'selected':''} aria-pressed={metric===value} onClick={()=>setMetric(value)}>{label}</button>)}</div>
     <div className="segmented" role="group" aria-label="Période">{WATER_PERIODS.map(([value,label])=><button key={value} className={days===value?'selected':''} aria-pressed={days===value} onClick={()=>setDays(value)}>{label}</button>)}</div>
     <span className="water-step" aria-live="polite" title="Pas d’agrégation du graphique, tel que renvoyé par le serveur">{WATER_STEP_LABEL[waterStep(days,data)]}</span></div>}/>
   {error&&<Notice warning>{error}</Notice>}
   {!data?<p className="muted">Chargement…</p>:<>
     {notice&&<Notice>{data.collection_started_utc?`Collecte démarrée le ${dateTime(data.collection_started_utc)} : l’historique se construit minute après minute, les périodes antérieures restent vides (jamais comptées comme nulles).`:`Collecte en attente du premier message ${topic?'du topic '+topic:'du topic configuré'} : aucune donnée enregistrée pour le moment.`}</Notice>}
     <div className="metric-grid water-kpis">
       <Metric label="Volume de la période" value={volume.value==null?'—':format(volume.value,volume.digits)} unit={volume.unit} detail={`${format(data.measured_minutes/60,1)} h mesurées`}/>
       <Metric label="Coût indicatif" value={format(data.cost_mad,2)} unit="MAD" detail={`${format(data.tariff_mad_per_m3,2)} MAD/m³ · tarif configurable`}/>
       <Metric label="Pic de débit" value={data.peak_flow_l_min==null?'—':format(data.peak_flow_l_min,2)} unit="L/min" detail={data.peak_at_utc?dateTime(data.peak_at_utc):'Aucune mesure'}/>
       <Metric label="MNF dernière nuit" value={lastNight?format(lastNight.mnf_l_min,2):'—'} unit="L/min" tone={lastNight?(lastNight.above_threshold?'critical':'green'):undefined}
         detail={lastNight?`Nuit du ${lastNight.night.slice(8,10)}/${lastNight.night.slice(5,7)} · heure la plus calme ${lastNight.hour_local}`:'Il faut une nuit complète (heures ≥ 45 min mesurées)'}/>
     </div>
     {data.series.length?<WaterChart history={data} metric={metric}/>:<div className="chart-empty">Aucun débit enregistré sur cette période.</div>}
     <div className="pv-legend water-legend"><span><i style={{background:WATER_COLOR}}/>{metric==='flow'?'Débit moyen':'Volume'} par {data.resolution==='day'?'jour':'heure'}</span>
       <span><i style={{background:LEAK_COLOR}}/>{data.resolution==='day'?'Jours':'Heures'} avec épisode de fuite ou surdébit</span>
       {metric==='flow'&&data.mnf_l_min!=null&&<span><i className="water-key-mnf"/>MNF de la dernière nuit</span>}</div>
     <MethodNote summary="Méthode MNF">{data.mnf_basis}</MethodNote>
   </>}
 </section>;
}

function EpisodesCard(){
 const {data}=useWaterHistory(30);
 const episodes=[...(data?.episodes??[])].reverse().slice(0,8);
 return <section className="card" aria-label="Épisodes détectés">
   <CardTitle eyebrow="30 DERNIERS JOURS" title="Épisodes détectés & MNF par nuit"/>
   {!data?<p className="muted">Chargement…</p>:episodes.length===0?<div className="ai-empty"><CheckCircle2 size={22}/><p>Aucun épisode de fuite nocturne ni de surdébit sur les 30 derniers jours.</p></div>:
   <ul className="water-episodes">{episodes.map(e=><li key={e.kind+e.start_utc}>
     <Pill tone={e.kind==='burst'?'critical':'amber'}>{e.kind==='burst'?'Surdébit':'Fuite nocturne'}</Pill>
     <div><strong>{dateTime(e.start_utc)} · {durationText(e.minutes)}</strong>
       <small>{format(e.median_flow_l_min,2)} L/min médian (pic {format(e.peak_flow_l_min,2)}) · {format(e.volume_l,0)} L · projection {format(e.projected_m3_month,1)} m³/mois ≈ {format(e.projected_mad_month,0)} MAD/mois</small></div>
   </li>)}</ul>}
   {!!data?.nights.length&&<div className="table-scroll water-nights"><table><thead><tr><th>Nuit</th><th>MNF</th><th>Heure la plus calme</th><th>Verdict</th></tr></thead>
     <tbody>{data.nights.slice(-7).reverse().map(n=><tr key={n.night}><td>{n.night.slice(8,10)}/{n.night.slice(5,7)}</td><td><strong>{format(n.mnf_l_min,2)}</strong> L/min</td><td>{n.hour_local}</td>
       <td>{n.above_threshold?<Pill tone="critical">Débit nocturne permanent</Pill>:<Pill tone="green">Nuit propre</Pill>}</td></tr>)}</tbody></table></div>}
 </section>;
}

function CampusCard({live}:{live:WaterLive|null}){
 const share=sharePct(live?.flow_l_min,live?.campus_total_l_min);
 return <section className="card" aria-label="Répartition campus et source">
   <CardTitle eyebrow={`DÉBITMÈTRES DU CAMPUS · TOPIC ${live?.source.topic||'campus'}`} title="Répartition campus & source"/>
   <div className="water-share" role="img" aria-label={share==null?'Part Forge indisponible':`Forge ${format(share,1)} % du débit campus`}>
     <div className="water-share-bar"><span style={{width:`${share??0}%`}}/></div>
     <div className="water-share-legend"><span><i style={{background:WATER_COLOR}}/>Forge <strong>{live?.flow_l_min!=null?format(live.flow_l_min,2)+' L/min':'—'}</strong></span>
       <span><i className="water-key-campus"/>Campus <strong>{live?.campus_total_l_min!=null?format(live.campus_total_l_min,2)+' L/min':'—'}</strong></span>
       <span>Part Forge <strong>{share==null?'—':format(share,1)+' %'}</strong></span></div>
   </div>
   <div className="quality-list water-source">
     <p><span>Canal configuré</span><strong>{live?.source.label??'Source non chargée'}</strong></p>
     <p><span>Lecture</span><strong>{live?(live.source.parse_mode==='array_index'?'Tableau JSON, indice '+live.source.array_index:'Somme des clés '+channelText(live.source)):'—'}</strong></p>
     <p><span>Dernier message</span><strong>{dateTime(live?.last_rx_utc)}{live?.age_s!=null?` (il y a ${format(live.age_s,0)} s)`:''}</strong></p>
     <p><span>Messages reçus · erreurs de lecture</span><strong>{live?`${format(live.messages,0)} · ${format(live.parse_errors,0)}`:'—'}</strong></p>
     <p><span>Minutes enregistrées · reconnexions</span><strong>{live?`${format(live.rows_written,0)} · ${format(live.reconnects,0)}`:'—'}</strong></p>
     <p><span>Collecte démarrée le</span><strong>{live?.collection_started_utc?dateTime(live.collection_started_utc):'En attente'}</strong></p>
   </div>
   {live?.last_error&&live.status!=='live'&&<Notice warning>Dernière erreur du collecteur : {live.last_error}</Notice>}
   <p className="water-footnote"><ShieldCheck size={12}/> Abonnement seul (client MQTT distinct du PV) : aucun message n’est jamais publié sur le broker du campus.</p>
 </section>;
}

export function WaterPage({water}:{water:WaterState}){
 const live=water.live;
 const volume=volumeParts(live?.today_volume_l);
 const share=sharePct(live?.flow_l_min,live?.campus_total_l_min);
 return <>
   {water.error&&<Notice warning>{water.error}</Notice>}
   <h2 className="section-title water-first">Débit instantané & veille fuites <span>{live?.source.label??'lecture seule'}</span></h2>
   <section className="stats-grid">
     <Stat label="Débit Forge" value={live?.flow_l_min} unit="L/min" digits={2} icon={Droplets}
       detail={live?.status==='live'?`Dernier message ${live.age_s!=null?'il y a '+format(live.age_s,0)+' s':''}`:'Flux indisponible : valeur masquée'}/>
     <Stat label="Part du campus" value={share} unit="%" icon={Gauge}
       detail={live?.campus_total_l_min!=null?`Campus ${format(live.campus_total_l_min,2)} L/min · débitmètres du campus`:'Total campus indisponible'}/>
     <Stat label="Volume du jour" value={volume.value} unit={volume.unit} digits={volume.digits} icon={Waves}
       detail={`Depuis minuit (Casablanca) · ${format(live?.today_volume_m3,3)} m³`}/>
     <Stat label="Coût indicatif du jour" value={live?.today_cost_mad} unit="MAD" icon={Wallet} dark
       detail={`${format(live?.tariff_mad_per_m3,2)} MAD/m³ · tarif indicatif configurable`}/>
   </section>
   <Sentinel live={live}/>
   <HistoryCard topic={live?.source.topic}/>
   <div className="two-columns mt water-bottom"><CampusCard live={live}/><EpisodesCard/></div>
   <MethodNote summary="Périmètre & coûts">Données eau découplées de l’électricité : aucune incidence sur la facturation PM5110, le PV ou l’IA. Coûts indicatifs au tarif saisi dans Paramètres & tarifs.</MethodNote>
 </>;
}

export function WaterSettingsCard(){
 const [form,setForm]=useState<WaterSettings|null>(null),[keys,setKeys]=useState(''),[live,setLive]=useState<WaterLive|null>(null);
 const [message,setMessage]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const load=useCallback(async()=>{try{const [s,l]=await Promise.all([api<{water:WaterSettings}>('/water/settings'),api<WaterLive>('/water/live')]);setForm(s.water);setKeys(s.water.json_keys.join(', '));setLive(l);}catch(e){setError((e as Error).message);}},[]);
 useEffect(()=>{if(!isPreview)load();},[load]);
 if(isPreview)return null;
 if(!form)return <section className="card mt"><CardTitle title="Source eau (MQTT & sentinelle fuites)"/>{error?<Notice warning>{error}</Notice>:<p className="muted">Chargement…</p>}</section>;
 const update=<K extends keyof WaterSettings>(key:K,value:WaterSettings[K])=>setForm({...form,[key]:value});
 async function save(event:React.FormEvent){event.preventDefault();setBusy(true);setError('');setMessage('');
   try{const r=await apiPut<{water:WaterSettings;collector_reloaded:boolean}>('/water/settings',{water:{...form,json_keys:parseKeys(keys)}});
     setForm(r.water);setKeys(r.water.json_keys.join(', '));setMessage(r.collector_reloaded?'Source eau enregistrée. Collecteur MQTT redémarré proprement.':'Seuils et tarif eau enregistrés (appliqués immédiatement).');setTimeout(load,1500);}
   catch(e){setError(e instanceof ApiError&&e.status===403?'Session administrateur locale requise (ouvrez Forge Énergie sur la Pi ou via le tunnel SSH).':(e as Error).message);}
   finally{setBusy(false);}}
 return <form className="card mt water-settings" onSubmit={save}>
   <div className="card-head"><div><p className="eyebrow">EAU · DÉCOUPLÉE DE LA FACTURATION ÉLECTRIQUE</p><h2>Source eau (MQTT & sentinelle fuites)</h2></div><WaterStatusPill live={live}/></div>
   <div className="two-columns pv-settings-grid">
     <div className="form-grid">
       <label className="checkbox-label"><input type="checkbox" checked={form.enabled} onChange={e=>update('enabled',e.target.checked)}/>Collecte MQTT activée (abonnement seul, aucun message publié)</label>
       <div className="input-pair"><label>Broker MQTT<input value={form.host} placeholder="mqtt.example.local" maxLength={253} onChange={e=>update('host',e.target.value)}/><small>Vide = collecte inactive (« Non configuré »).</small></label>
         <label>Port<input type="number" min={1} max={65535} required value={form.port} onChange={e=>update('port',Number(e.target.value))}/></label></div>
       <div className="input-pair"><label>Topic<input value={form.topic} required maxLength={200} onChange={e=>update('topic',e.target.value)}/></label>
         <label>Lecture du message<select value={form.parse_mode} onChange={e=>update('parse_mode',e.target.value as WaterSettings['parse_mode'])}>
           <option value="array_index">Tableau JSON (indice)</option><option value="json_keys">Objet JSON (somme de clés)</option></select></label></div>
       {form.parse_mode==='array_index'?<label>Indice du débitmètre Forge<input type="number" min={0} max={63} value={form.array_index} onChange={e=>update('array_index',Number(e.target.value))}/><small>Position du débitmètre Forge dans le tableau JSON du topic (L/min). Le total campus somme tous les éléments valides.</small></label>
         :<label>Clés JSON de la Forge<input value={keys} required onChange={e=>setKeys(e.target.value)} placeholder="flow_1, flow_2"/><small>Débit Forge = somme des clés (séparées par des virgules), en L/min.</small></label>}
     </div>
     <div className="form-grid">
       <div className="input-pair"><label>Seuil fuite nocturne<div className="input-unit"><input type="number" min={0.01} max={100} step="0.01" required value={form.night_leak_threshold_l_min} onChange={e=>update('night_leak_threshold_l_min',Number(e.target.value))}/><span>L/min</span></div></label>
         <label>Durée minimale<div className="input-unit"><input type="number" min={2} max={600} required value={form.night_leak_min_minutes} onChange={e=>update('night_leak_min_minutes',Number(e.target.value))}/><span>min</span></div></label></div>
       <div className="input-pair"><label>Seuil surdébit<div className="input-unit"><input type="number" min={0.1} max={10000} step="0.1" required value={form.burst_threshold_l_min} onChange={e=>update('burst_threshold_l_min',Number(e.target.value))}/><span>L/min</span></div></label>
         <label>Durée minimale<div className="input-unit"><input type="number" min={1} max={120} required value={form.burst_min_minutes} onChange={e=>update('burst_min_minutes',Number(e.target.value))}/><span>min</span></div></label></div>
       <label>Tarif eau indicatif<div className="input-unit"><input type="number" min={0} max={1000} step="0.01" required value={form.water_tariff_mad_per_m3} onChange={e=>update('water_tariff_mad_per_m3',Number(e.target.value))}/><span>MAD/m³</span></div>
         <small>Valeur indicative, sans valeur contractuelle : sert aux coûts du jour, de la période et aux pertes projetées.</small></label>
       <small className="field-hint"><Clock3 size={11}/> Fuite nocturne : débit continu ≥ seuil, de 20 h à 07 h ou un jour non ouvré du tarif, pendant la durée minimale. Une chasse d’eau de 2 min ne déclenche rien.</small>
     </div>
   </div>
   {live?.last_error&&live.status!=='live'&&<Notice warning>Dernière erreur du collecteur : {live.last_error}</Notice>}
   {message&&<Notice>{message}</Notice>}{error&&<div className="error-banner" role="alert">{error}</div>}
   <div className="save-row"><p><Droplets size={16}/>Un changement de broker, de topic, d’indice ou de clés redémarre le collecteur eau sans toucher au PV. Hôtes du campus en lecture seule.</p>
     <button className="button primary" disabled={busy} type="submit">{busy?<RefreshCw size={16} className="spinning"/>:<Save size={16}/>}{busy?'Enregistrement…':'Enregistrer la source eau'}</button></div>
 </form>;
}
