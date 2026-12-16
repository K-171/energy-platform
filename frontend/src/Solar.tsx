import {useCallback,useEffect,useRef,useState} from 'react';
import {AlertTriangle,ArrowRight,CloudSun,Download,Gauge,Info,Leaf,RefreshCw,Save,ShieldCheck,Sun,Upload,Wallet,Wifi,WifiOff} from 'lucide-react';
import {api,apiPut,ApiError,dateTime,format,Point,PvLive,PvSettings,PvSummary} from './api';
import {isPreview} from './offline';
import {startPolling} from './polling';
import {PV_COLOR} from './Chart';
import PvChart from './PvChart';
import {CardTitle,MethodNote,Metric,Notice,Pill,Stat} from './ui';

export const PV_NOTE='Onduleur Huawei SUN2000 injecté en amont du PM5110 — facturation ONEE inchangée.';
const ESTIMATE_KEY='forge-pv-include-estimated';

function startLabel(day:string|undefined){return day?day.slice(8,10)+'/'+day.slice(5,7):'12/11';}

/** PV live snapshot (every 10 s, zero database work on the server) and period summary (every 2 min). */
export function usePv(start:string,end:string,minute:boolean,active:boolean){
 const [live,setLive]=useState<PvLive|null>(null),[summary,setSummary]=useState<PvSummary|null>(null),[error,setError]=useState('');
 const [includeEstimated,setIncludeEstimated]=useState<boolean|null>(()=>{const v=localStorage.getItem(ESTIMATE_KEY);return v===null?null:v==='1';});
 const lastLive=useRef(Date.now()),lastSummary=useRef(Date.now()),request=useRef(0);
 const query=`?start_date=${start}&end_date=${end}`+(includeEstimated===null?'':`&include_estimated=${includeEstimated}`)+(minute?'&resolution=minute':'');
 const refreshLive=useCallback(async()=>{try{setLive(await api<PvLive>('/pv/live'));}catch{setLive(null);}},[]);
 const refreshSummary=useCallback(async()=>{
   const id=++request.current;
   try{const data=await api<PvSummary>('/pv/summary'+query);if(id===request.current){setSummary(data);setError('');}}
   catch(e){if(id===request.current)setError((e as Error).message);}
 },[query]);
 const enabled=!isPreview&&active;
 useEffect(()=>{if(enabled){lastLive.current=Date.now();refreshLive();}},[enabled,refreshLive]);
 useEffect(()=>{if(enabled){lastSummary.current=Date.now();refreshSummary();}},[enabled,refreshSummary]);
 useEffect(()=>enabled?startPolling(refreshLive,10000,lastLive):undefined,[enabled,refreshLive]);
 useEffect(()=>enabled?startPolling(refreshSummary,120000,lastSummary):undefined,[enabled,refreshSummary]);
 function toggleEstimated(value:boolean){localStorage.setItem(ESTIMATE_KEY,value?'1':'0');setIncludeEstimated(value);}
 const effective=includeEstimated??summary?.include_estimated??true;
 return {live,summary,error,includeEstimated:effective,toggleEstimated,refresh:()=>{refreshLive();refreshSummary();}};
}
export type PvState=ReturnType<typeof usePv>;

/** Configured PV channel, from the backend (topic[index]); never a hardcoded site value. */
export function pvChannel(live:PvLive|null|undefined){
 const source=live?.source;if(!source?.topic)return 'flux PV';
 return source.parse_mode==='array_index'?`${source.topic}[${source.array_index}]`:source.topic;
}

export function PvStatusBadge({live}:{live:PvLive|null}){
 const status=live?.status??'offline';
 const tone=status==='live'?'green':status==='stale'?'amber':'neutral';
 return <span className={'pv-status pv-status-'+tone} title={live?.last_rx_utc?'Dernier message : '+dateTime(live.last_rx_utc):'Aucun message reçu'}>
   {status==='live'?<Wifi size={12}/>:<WifiOff size={12}/>}{live?.status_label??'Hors ligne'}</span>;
}

export function EstimatedToggle({pv}:{pv:PvState}){
 return <label className="pv-switch"><input type="checkbox" checked={pv.includeEstimated} onChange={e=>pv.toggleEstimated(e.target.checked)}/>
   <span aria-hidden="true"/>Inclure l’historique PV reconstitué (depuis le {startLabel(pv.summary?.backfill_start)})</label>;
}

export function PvLegend({estimated=true,consumption=true,bars=false,note}:{estimated?:boolean;consumption?:boolean;bars?:boolean;note?:string}){
 // Bar charts get rectangle swatches (solid / hatched) matching the bars; line charts get line swatches.
 return <div className="pv-legend">
   {consumption&&<span><i className="pv-key-consumption"/>Consommation PM5110</span>}
   <span>{bars?<svg width="14" height="10" aria-hidden="true"><rect x="0.5" y="0.5" width="13" height="9" rx="2" fill={PV_COLOR}/></svg>
     :<svg width="22" height="6" aria-hidden="true"><line x1="1" x2="21" y1="3" y2="3" stroke={PV_COLOR} strokeWidth="2.4" strokeLinecap="round"/></svg>}PV mesuré (MQTT)</span>
   {estimated&&<span>{bars?<svg width="14" height="10" aria-hidden="true"><defs><pattern id="pv-legend-hatch" width="4" height="4" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="4" height="4" fill="#fbefd6"/><line x1="0" y1="0" x2="0" y2="4" stroke={PV_COLOR} strokeWidth="1.6"/></pattern></defs>
       <rect x="0.5" y="0.5" width="13" height="9" rx="2" fill="url(#pv-legend-hatch)" stroke={PV_COLOR} strokeDasharray="2 1.5"/></svg>
     :<svg width="22" height="6" aria-hidden="true"><line x1="1" x2="21" y1="3" y2="3" stroke={PV_COLOR} strokeWidth="2.4" strokeDasharray="5 4"/></svg>}PV reconstitué (Open-Meteo calibré)</span>}
   {note&&<span className="pv-legend-note">{note}</span>}
 </div>;
}

/** « 0,68 kg CO₂/kWh · mix Maroc » (same factor as the PM5110 carbon footprint unless customised). */
export function co2FactorText(summary:PvSummary|null){
 if(!summary||summary.co2_factor_kg_kwh==null)return 'Facteur du tarif';
 return `${format(summary.co2_factor_kg_kwh,2)} kg CO₂/kWh · ${summary.co2_factor_source==='custom'?'facteur PV personnalisé':'mix Maroc'}`;
}

/** Coverage subtitle: net producer when PV exceeds the workshop consumption measured by the PM5110. */
export function coverageDetail(summary:PvSummary|null,fallback:string){
 if(summary?.net_producer&&summary.surplus_kwh!=null)return `Producteur net · +${format(summary.surplus_kwh,1)} kWh injectés vers le campus`;
 return fallback;
}

/** Overview card: live production and the selected period's solar indicators. */
export function PvLiveCard({pv,onOpen,todayInRange}:{pv:PvState;onOpen:()=>void;todayInRange:boolean}){
 if(isPreview)return null;
 const {live,summary}=pv;
 const estimatedShare=summary&&summary.pv_kwh>0?summary.estimated_kwh/summary.pv_kwh*100:0;
 return <section className="card pv-card">
   <CardTitle eyebrow="TOIT FORGE · HUAWEI SUN2000" title="Production solaire (toit Forge)" action={<PvStatusBadge live={live}/>}/>
   <div className="pv-metrics">
     <Metric label="Puissance PV" value={format(live?.forge_pv_kw,2)} unit="kW"
       detail={live?.status==='live'?'Flux MQTT temps réel':live?.last_rx_utc?'Dernier relevé '+dateTime(live.last_rx_utc):'En attente du flux MQTT'}/>
     <Metric label="Production PV (période)" value={format(summary?.pv_kwh,1)} unit="kWh"
       detail={todayInRange?`dont ${format(live?.today.pv_kwh,1)} kWh aujourd’hui`:summary?`Mesuré ${format(summary.measured_kwh,1)} · reconstitué ${format(summary.estimated_kwh,1)} kWh`:'Chargement…'}/>
     <Metric label="Couverture solaire du bâtiment" value={format(summary?.coverage_percent,1)} unit="%"
       detail={coverageDetail(summary,'PV ÷ consommation PM5110 de la période')} tone={summary?.coverage_percent!=null?'green':undefined}/>
     <Metric label="Coût ONEE évité (campus)" value={format(summary?.avoided_cost_mad,2)} unit="MAD"
       detail={summary?.tariff_synthetic?'Tarif ONEE fictif de démonstration':'Tarif ONEE par plage, TTC'}/>
     <Metric label="CO₂ évité (période)" value={format(summary?.avoided_co2_kg,0)} unit="kg" detail={co2FactorText(summary)}/>
   </div>
   {estimatedShare>0&&pv.includeEstimated&&<p className="pv-estimated-note"><Info size={13}/>{format(estimatedShare,1)} % de la production de la période est reconstituée (Open-Meteo calibré), le reste est mesuré.</p>}
   <div className="chart-footer"><ShieldCheck size={15}/><span>{PV_NOTE}</span><button onClick={onOpen}>Production solaire <ArrowRight size={14}/></button></div>
 </section>;
}

/** Forge inverter vs the other campus inverters of the same PV topic. */
export function FleetCard({pv}:{pv:PvState}){
 const {live,summary}=pv;
 const delta=live?.fleet_delta_pct??null;
 const alert=Boolean(live?.anomaly.alert)||(summary?.anomaly_count??0)>0&&summary?.anomalies[0]&&Date.now()-new Date(summary.anomalies[0].end).getTime()<3600_000;
 const health=summary?.fleet.health_pct??null;
 return <section className="card">
   <CardTitle eyebrow="BENCHMARK SANS PYRANOMÈTRE" title="Santé onduleur vs campus"
     action={alert?<Pill tone="critical">Maintenance à prévoir</Pill>:delta===null?<Pill>Indisponible</Pill>:<Pill tone="green">Fonctionnement normal</Pill>}/>
   <div className="metric-grid pv-fleet-grid">
     <Metric label={`Forge (${pvChannel(live)})`} value={format(live?.forge_pv_kw,2)} unit="kW"/>
     <Metric label="Moyenne des 9 autres" value={format(live?.campus_avg_pv_kw,2)} unit="kW" detail={live?.active_inverters!=null?`${live.active_inverters} / 10 onduleurs actifs`:undefined}/>
     <Metric label="Écart instantané" value={delta===null?'-':(delta>0?'+':'')+format(delta,1)} unit="%" tone={delta===null?undefined:delta<-15?'critical':delta<-5?'amber':'green'}/>
     <Metric label="Santé sur la période" value={format(health,1)} unit="%" detail="Énergie Forge ÷ moyenne campus" tone={health===null?undefined:health<85?'critical':health<95?'amber':'green'}/>
   </div>
   {live?.anomaly.consecutive_minutes?<Notice warning>Forge sous la moyenne campus depuis {live.anomaly.consecutive_minutes} min consécutive(s). Alerte à partir de 15 min.</Notice>:null}
   {summary&&summary.anomalies.length>0&&<div className="table-scroll mt"><table><thead><tr><th>Début</th><th>Durée</th><th>Déficit moyen</th><th>Forge / campus</th></tr></thead>
     <tbody>{summary.anomalies.slice(0,8).map(a=><tr key={a.start}><td>{dateTime(a.start)}</td><td>{a.minutes} min</td><td>{format(a.deficit_pct,1)} %</td><td>{format(a.forge_kw,2)} / {format(a.campus_avg_kw,2)} kW</td></tr>)}</tbody></table></div>}
   <p className="pv-footnote">{summary?.anomaly_rule??'Alerte si Forge > 15 % sous la moyenne campus (> 0,5 kW) pendant 15 minutes mesurées consécutives.'} Détecte un défaut, un déclenchement ou un encrassement des panneaux.</p>
 </section>;
}

const sourceText={live:'Mesuré',estimated:'Reconstitué',mixed:'Mixte'};

export function SolarPage({pv,points,minute,start,end}:{pv:PvState;points:Point[];minute:boolean;start:string;end:string}){
 const [metric,setMetric]=useState<'power_kw'|'energy_kwh'>('energy_kwh');
 if(isPreview)return <Notice>La production solaire nécessite le serveur Forge Énergie et le flux MQTT du campus.</Notice>;
 const {summary,live,error}=pv;
 const c=summary?.calibration;
 return <>
   {error&&<Notice warning>{error}</Notice>}
   <div className="pv-toolbar"><EstimatedToggle pv={pv}/><PvStatusBadge live={live}/>
     <a className="button secondary" href={`/api/pv/export.csv?start_date=${start}&end_date=${end}&include_estimated=${pv.includeEstimated}`}><Download size={15}/>CSV production PV</a></div>
   <section className="stats-grid pv-stats">
     <Stat label="Production PV de la période" value={summary?.pv_kwh} unit="kWh" icon={Sun}
       detail={summary?`Mesuré ${format(summary.measured_kwh,1)} · reconstitué ${format(summary.estimated_kwh,1)} kWh · Pic ${format(summary.peak_kw,2)} kW (${summary.peak_source==='estimated'?'reconstitué':'mesuré'})`:'Chargement…'}/>
     <Stat label="Couverture solaire du bâtiment" value={summary?.coverage_percent} unit="%" icon={Gauge}
       detail={coverageDetail(summary,summary?.pm5110_kwh!=null?`PV ÷ ${format(summary.pm5110_kwh,1)} kWh PM5110 (amont)`:'Consommation PM5110 indisponible')}/>
     <Stat label="Coût ONEE évité (campus)" value={summary?.avoided_cost_mad} unit="MAD" icon={Wallet} dark
       detail={summary?`dont mesuré ${format(summary.avoided_cost_measured_mad,2)} MAD · HC/HPL/HP`:'Tarifs de facturation'}/>
     <Stat label="CO₂ évité" value={summary?.avoided_co2_kg} unit="kg" icon={Leaf} digits={0} detail={co2FactorText(summary)}/>
   </section>
   <section className="card">
     <CardTitle eyebrow="PRODUCTION PV · ÉCHELLE PROPRE" title="Profil solaire" action={<div className="segmented"><button className={metric==='power_kw'?'selected':''} onClick={()=>setMetric('power_kw')}>Puissance</button><button className={metric==='energy_kwh'?'selected':''} onClick={()=>setMetric('energy_kwh')}>Énergie</button></div>}/>
     <PvLegend estimated={pv.includeEstimated} consumption={false} bars={metric==='energy_kwh'}
       note={metric==='power_kw'&&summary?.resolution==='day'?'Puissance moyenne 24 h (nuit incluse)':undefined}/>
     <PvChart points={points} pv={summary?.series??[]} metric={metric} minute={minute}/>
     <div className="chart-footer"><ShieldCheck size={15}/><span>{PV_NOTE} Superposition avec la consommation PM5110 : Vue d’ensemble › Profil énergétique.</span></div>
   </section>
   <div className="two-columns mt">
     <FleetCard pv={pv}/>
     <section className="card">
       <CardTitle eyebrow="PROVENANCE DES DONNÉES" title="Mesuré ou reconstitué ?"/>
       <div className="metric-grid pv-provenance-grid">
         <Metric label="Part mesurée" value={summary?.measured_ratio!=null?format(summary.measured_ratio*100,1):'-'} unit="%" detail="MQTT live ou import réel" tone="green"/>
         <Metric label="k_eff calibré" value={format(c?.k_eff_kwp,2)} unit="kWp" detail={c?(c.mode==='calibrated'?'Calibré':'Provisoire')+` · ${c.calibration_samples} échantillon(s)`:'Calibration en attente'} tone={c?.mode==='calibrated'?'green':'amber'}/>
       </div>
       <ul className="pv-provenance">
         <li><span className="pv-dot pv-dot-live"/><b>mqtt_live</b> : moyenne minute du flux MQTT de l’onduleur Forge (1 Hz), énergie par intégration trapézoïdale.</li>
         <li><span className="pv-dot pv-dot-imported"/><b>imported_real</b> : historique réel importé (CSV), prioritaire sur toute reconstitution.</li>
         <li><span className="pv-dot pv-dot-estimated"/><b>estimated_openmeteo</b> : irradiance Open-Meteo (plan 30° sud, Meknès) × k_eff calibré sur les mesures live, au quart d’heure. Jamais substitué à une mesure.</li>
       </ul>
       {summary?.backfill&&<p className="pv-footnote">Dernière reconstitution : {dateTime(summary.backfill.ran_at)} · {summary.backfill.days} jour(s) depuis le {startLabel(summary.backfill_start)}{summary.backfill.weather_error?' · '+summary.backfill.weather_error:''}.</p>}
     </section>
   </div>
   <section className="card mt">
     <CardTitle eyebrow="CHECKPOINTS QUOTIDIENS · AFRICA/CASABLANCA" title="Production jour par jour"/>
     <div className="table-scroll"><table><thead><tr><th>Jour</th><th>PV total</th><th>Mesuré</th><th>Reconstitué</th><th>Pic</th><th>Coût évité</th><th>Santé flotte</th><th>Provenance</th></tr></thead>
       <tbody>{[...(summary?.days??[])].reverse().map(d=><tr key={d.day}><td>{d.day.slice(8,10)}/{d.day.slice(5,7)}/{d.day.slice(0,4)}</td><td><strong>{format(d.pv_kwh,2)} kWh</strong></td><td>{format(d.measured_kwh,2)}</td><td>{format(d.estimated_kwh,2)}</td><td>{format(d.peak_kw,2)} kW</td><td>{format(d.avoided_cost_mad,2)} MAD</td><td>{d.fleet_ratio_pct==null?'-':format(d.fleet_ratio_pct,1)+' %'}</td>
         <td><span className={'pv-source pv-source-'+d.source_summary}>{sourceText[d.source_summary]}</span></td></tr>)}</tbody></table>
       {summary&&!summary.days.length&&<p className="empty-inline">Aucune production PV enregistrée sur cette période.</p>}</div>
   </section>
   <Notice>{summary?.coverage_basis??'La couverture solaire compare la production amont à la consommation brute mesurée par le PM5110.'} {summary?.avoided_cost_basis}</Notice>
 </>;
}

/** Paramètres : source MQTT, calibration et reconstitution de l’historique. */
export function PvSettingsCard(){
 const [form,setForm]=useState<PvSettings|null>(null),[live,setLive]=useState<PvLive|null>(null);
 const [message,setMessage]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState('');
 const load=useCallback(async()=>{try{const [s,l]=await Promise.all([api<{pv:PvSettings}>('/settings'),api<PvLive>('/pv/live')]);setForm(s.pv);setLive(l);}catch(e){setError((e as Error).message);}},[]);
 useEffect(()=>{if(!isPreview)load();},[load]);
 if(isPreview)return null;
 if(!form)return <section className="card mt"><CardTitle title="Source photovoltaïque (MQTT & historique)"/>{error?<Notice warning>{error}</Notice>:<p className="muted">Chargement…</p>}</section>;
 const update=<K extends keyof PvSettings>(key:K,value:PvSettings[K])=>setForm({...form,[key]:value});
 const denied=(e:unknown)=>e instanceof ApiError&&e.status===403?'Session administrateur locale requise (ouvrez Forge Énergie sur la Pi ou via le tunnel SSH).':(e as Error).message;
 async function save(event:React.FormEvent){event.preventDefault();setBusy('save');setError('');setMessage('');
   try{const r=await apiPut<{pv:PvSettings;collector_reloaded:boolean}>('/settings',{pv:form});setForm(r.pv);setMessage(r.collector_reloaded?'Paramètres PV enregistrés. Collecteur MQTT redémarré.':'Paramètres PV enregistrés.');setTimeout(load,1500);}
   catch(e){setError(denied(e));}finally{setBusy('');}}
 async function recalibrate(){setBusy('recal');setError('');setMessage('');
   try{const r=await api<{k_eff_kwp:number;days:number;slots_written:number;measured_kwh:number;estimated_kwh:number;weather_error:string|null}>('/pv/recalibrate',{});
     setMessage(`Recalibré : k_eff = ${format(r.k_eff_kwp,2)} kWp · ${r.days} jour(s) recalculé(s) · ${format(r.measured_kwh,1)} kWh mesurés, ${format(r.estimated_kwh,1)} kWh reconstitués.`+(r.weather_error?' '+r.weather_error:''));load();}
   catch(e){setError(denied(e));}finally{setBusy('');}}
 async function importCsv(file:File){setBusy('import');setError('');setMessage('');
   try{const response=await fetch('/api/pv/import-csv',{method:'POST',credentials:'same-origin',headers:{'X-Local-Client':'forge-energy','Content-Type':'text/csv'},body:await file.text()});
     const body=await response.json();if(!response.ok)throw new ApiError(typeof body.detail==='string'?body.detail:'Import refusé.',response.status);
     setMessage(`${body.written} ligne(s) réelle(s) importée(s) (${body.rows} lue(s)).`);}
   catch(e){setError(denied(e));}finally{setBusy('');}}
 const c=live?.calibration;
 return <form className="card mt pv-settings" onSubmit={save}>
   <div className="card-head"><div><p className="eyebrow">PRODUCTION SOLAIRE · DÉCOUPLÉE DE LA FACTURATION</p><h2>Source photovoltaïque (MQTT & historique)</h2></div><PvStatusBadge live={live}/></div>
   <div className="two-columns pv-settings-grid">
     <div className="form-grid">
       <label className="checkbox-label"><input type="checkbox" checked={form.pv_enabled} onChange={e=>update('pv_enabled',e.target.checked)}/>Collecte MQTT activée (lecture seule, aucun message publié)</label>
       <div className="input-pair"><label>Broker MQTT<input value={form.pv_mqtt_host} placeholder="mqtt.example.local" maxLength={253} onChange={e=>update('pv_mqtt_host',e.target.value)}/><small>Vide = collecte inactive (« Non configuré »).</small></label>
         <label>Port<input type="number" min={1} max={65535} required value={form.pv_mqtt_port} onChange={e=>update('pv_mqtt_port',Number(e.target.value))}/></label></div>
       <div className="input-pair"><label>Topic<input value={form.pv_mqtt_topic} required maxLength={200} onChange={e=>update('pv_mqtt_topic',e.target.value)}/></label>
         <label>Lecture du message<select value={form.pv_parse_mode} onChange={e=>update('pv_parse_mode',e.target.value as PvSettings['pv_parse_mode'])}>
           <option value="array_index">Tableau JSON (indice)</option><option value="float">Nombre seul (kW)</option><option value="json_key">Objet JSON (clé)</option></select></label></div>
       {form.pv_parse_mode==='array_index'&&<label>Indice de l’onduleur Forge<input type="number" min={0} max={63} value={form.pv_array_index} onChange={e=>update('pv_array_index',Number(e.target.value))}/><small>Position de l’onduleur Forge dans le tableau JSON du topic. La moyenne campus utilise tous les autres indices.</small></label>}
       {form.pv_parse_mode==='json_key'&&<label>Clé JSON<input value={form.pv_json_key} onChange={e=>update('pv_json_key',e.target.value)}/><small>Chemin pointé accepté, par exemple forge.kw.</small></label>}
       <div className="input-pair"><label>Facteur CO₂ évité<div className="input-unit"><input type="number" min={0} max={5} step="0.001" placeholder="Facteur du tarif" value={form.pv_co2_factor_kg_kwh??''} onChange={e=>update('pv_co2_factor_kg_kwh',e.target.value===''?null:Number(e.target.value))}/><span>kg/kWh</span></div>
         <small>Vide : même facteur que l’empreinte carbone PM5110 (Exploitation & empreinte carbone, ci-dessus).</small></label>
         <label>Historique reconstitué depuis<input type="date" value={form.pv_backfill_start} onChange={e=>update('pv_backfill_start',e.target.value)}/></label></div>
       <label className="checkbox-label"><input type="checkbox" checked={form.pv_include_estimated} onChange={e=>update('pv_include_estimated',e.target.checked)}/>Afficher l’historique reconstitué par défaut</label>
     </div>
     <div className="form-grid">
       <div className="metric-grid pv-calibration-grid">
         <Metric label="kWp estimé (k_eff)" value={format(c?.k_eff_kwp,2)} unit="kWp" tone={c?.mode==='calibrated'?'green':'amber'} detail={c?(c.mode==='calibrated'?'Calibration sur mesures live':c.method==='default'?'Valeur par défaut (nuit / hors ligne)':'Provisoire (démarrage)'):'Pas encore calibré'}/>
         <Metric label="Échantillons live" value={c?String(c.calibration_samples):'-'} detail={c?`${c.daylight_minutes} min de jour mesurées · ${dateTime(c.computed_at)}`:undefined}/>
       </div>
       <MethodNote summary="Modèle de reconstitution">Modèle : P = k_eff · G/1000 · (1 − 0,004 · max(0, T_cell − 25)), T_cell = T_amb + 0,025 · G. Irradiance Open-Meteo au plan 30° plein sud (ENSAM Meknès). Recalibration automatique dès 60 minutes de jour mesurées.</MethodNote>
       <button type="button" className="button secondary" disabled={!!busy} onClick={recalibrate}><RefreshCw size={15} className={busy==='recal'?'spinning':''}/>{busy==='recal'?'Calcul en cours…':`Recalibrer & mettre à jour l’historique (depuis le ${startLabel(form.pv_backfill_start)})`}</button>
       <label className="button secondary pv-upload"><Upload size={15}/>{busy==='import'?'Import…':'Importer un historique réel (CSV)'}<input type="file" accept=".csv,text/csv" disabled={!!busy} onChange={e=>{const f=e.target.files?.[0];if(f)importCsv(f);e.target.value='';}}/></label>
       <small className="field-hint">Colonnes : timestamp, forge_pv_kw (+ energy_kwh, interval_s, campus_avg_pv_kw facultatifs). Horodatage sans fuseau = heure de Casablanca. Les lignes importées sont marquées « imported_real ».</small>
     </div>
   </div>
   {live?.last_error&&live.status!=='live'&&<Notice warning><AlertTriangle size={13}/> Dernière erreur du collecteur : {live.last_error}</Notice>}
   {message&&<Notice>{message}</Notice>}{error&&<div className="error-banner" role="alert">{error}</div>}
   <div className="save-row"><p><CloudSun size={16}/>Un changement de broker, de topic ou d’indice redémarre le collecteur sans modifier le code. Hôtes du campus en lecture seule.</p>
     <button className="button primary" disabled={!!busy} type="submit"><Save size={16}/>{busy==='save'?'Enregistrement…':'Enregistrer la source PV'}</button></div>
 </form>;
}

