import {useCallback,useEffect,useId,useMemo,useRef,useState} from 'react';
import type {PointerEvent,ReactNode} from 'react';
import {Activity,Calculator,Cpu,Database,Gauge,HardDrive,MemoryStick,RefreshCw,Save,Server,ShieldCheck,Sun,Thermometer,TrendingDown,Wifi,Zap} from 'lucide-react';
import {api,apiPut,ApiError,dateTime,format,periodColor,periodName} from './api';
import type {Mode} from './api';
import {num,niceAxis,niceScale,nearestIndex} from './auditPresentation';
import {CardTitle,MethodNote,Metric,Notice,Pill} from './ui';
import {isPreview} from './offline';
import {startPolling} from './polling';
import {NOT_MEASURED,badgeLabel,badgeTone,bessBody,bessError,bessPeriod,defaultBessForm,duration,linePath,monthLabel,pfTone,scale,strategyLabel,thdPhases,thdTone,thdVerdict} from './engineeringModel';
import type {Badge,BessForm,BessResult,Capability,Cusum,DemandContract,EngineeringSettings,Harmonics,PowerQuality,Strategy,SystemHealth,UnbalanceStat} from './engineeringModel';

type Period={start:string;end:string;mode:Mode};

/** GET with stale-answer protection: a late response for an older period is dropped. */
function useGet<T>(path:string|null){
 const [state,setState]=useState<{path:string;data:T|null;error:string}>({path:'',data:null,error:''});
 const [tick,setTick]=useState(0);
 useEffect(()=>{
   if(!path)return;
   let active=true;
   api<T>(path).then(data=>{if(active)setState({path,data,error:''});})
     .catch((failure:Error)=>{if(active)setState({path,data:null,error:failure.message});});
   return()=>{active=false;};
 },[path,tick]);
 const fresh=state.path===path;
 return {data:fresh?state.data:null,error:fresh?state.error:'',loading:Boolean(path)&&!fresh,previous:state.data,reload:useCallback(()=>setTick(t=>t+1),[])};
}

function query({start,end,mode}:Period){return `?mode=${mode}&start_date=${start}&end_date=${end}`;}

export function EngineeringPreviewNotice({title}:{title:string}){
 return <section className="card eng-card"><CardTitle eyebrow="ANALYSE D’INGÉNIERIE" title={title}/><Notice>Aperçu autonome : cette analyse se calcule sur les mesures du serveur Forge Énergie (Raspberry Pi). Lancez la plateforme pour l’afficher.</Notice></section>;
}

function Loading({error,reason}:{error?:string;reason?:string}){
 if(error)return <Notice warning>{error}</Notice>;
 if(reason)return <Notice warning>{reason}</Notice>;
 return <p className="muted eng-loading"><RefreshCw size={13} className="spinning"/> Calcul en cours…</p>;
}

function NotMeasured({reason}:{reason?:string}){
 return <div className="eng-not-measured"><strong>{NOT_MEASURED}</strong>{reason&&<small>{reason.replace(NOT_MEASURED+' : ','')}</small>}</div>;
}

/* ===================================================================== */
/* Supervision électrique : qualité réseau & compensation cos φ           */
/* ===================================================================== */

const capabilityLabels:Record<string,string>={
 active_power_total:'Puissance active P',reactive_power_total:'Puissance réactive Q (signée)',apparent_power_total:'Puissance apparente S',
 power_factor_register:'Registre PF du PM5110',reactive_energy_counter:'Compteur kvarh importés',
 phase_voltage_unbalance:'Tensions par phase',phase_current_unbalance:'Courants par phase',harmonics_thd:'Harmoniques (THD)',
};

/** THD tile: 14-day P95 / max per phase, or the honest « Non mesuré » with its reason. */
export function ThdTile({harmonics,fallback}:{harmonics?:Harmonics;fallback?:string}){
 const title=<small>Harmoniques (THD tension / courant)</small>;
 if(!harmonics?.available)return <div className="eng-tile">{title}<NotMeasured reason={harmonics?.reason??fallback}/></div>;
 const {voltage:v,current:c}=harmonics,tone=thdTone(harmonics);
 return <div className={'eng-tile eng-thd'+(tone==='green'?' eng-tile-green':tone==='amber'?' eng-tile-amber':tone==='critical'?' eng-tile-critical':'')}>
   {title}
   {v.available?<>
     <strong>{format(v.p95_pct,2)}<span> % THDu (P95, {v.p95_phase})</span></strong>
     <p>{thdPhases(v)} · max {format(v.max_pct,2)} % ({v.max_phase}) le {dateTime(v.max_at_local)} · tension {v.basis} · référence EN 50160 {format(harmonics.reference_pct,0)} %</p>
   </>:<NotMeasured reason={v.reason}/>}
   <p>{c.available?<>THDi en charge (P &gt; {format(harmonics.current_min_kw,1)} kW) : {thdPhases(c)} · max {format(c.max_pct,1)} % ({c.max_phase})</>:c.reason.replace(NOT_MEASURED+' : ','THDi : ')}
     {harmonics.idle_samples>0&&<> · {harmonics.idle_samples} relevé(s) à vide exclus du THDi</>} · {harmonics.sampling}, {harmonics.window_days} derniers jours</p>
   <Pill tone={tone==='critical'?'critical':tone==='amber'?'amber':tone==='green'?'green':'neutral'}>{thdVerdict(harmonics)}</Pill>
 </div>;
}

function UnbalanceTile({title,stat,limit}:{title:string;stat:UnbalanceStat;limit:string}){
 if(!stat.available)return <div className="eng-tile"><small>{title}</small><NotMeasured reason={stat.reason}/></div>;
 return <div className={'eng-tile '+(stat.flag?'eng-tile-amber':'eng-tile-green')}>
   <small>{title}</small>
   <strong>{format(stat.p95_percent,2)}<span> % (P95)</span></strong>
   <p>Max {format(stat.max_percent,2)} % le {dateTime(stat.max_at_local)} · seuil {limit} · {stat.samples} relevé(s)</p>
   <Pill tone={stat.flag?'amber':'green'}>{stat.flag?'Déséquilibre au-delà du seuil':'Dans la tolérance'}</Pill>
 </div>;
}

export function PowerQualitySection(period:Period){
 const {data,error,loading}=useGet<PowerQuality>(isPreview?null:'/engineering/power-quality'+query(period));
 if(isPreview)return <EngineeringPreviewNotice title="Qualité réseau & compensation cos φ"/>;
 const header=<CardTitle eyebrow="ÉNERGIE RÉACTIVE · SEUIL ONEE · PÉRIODE SÉLECTIONNÉE" title="Qualité réseau & compensation cos φ"
   action={data?.available?<Pill tone={data.energy_weighted!.dominant_reactive==='capacitive'?'amber':'green'}>{data.energy_weighted!.dominant_reactive==='capacitive'?'Réactif capacitif dominant':'Réactif inductif'}</Pill>:undefined}/>;
 if(loading||error||!data)return <section className="card eng-card">{header}<Loading error={error}/></section>;
 const capabilities=<div className="eng-capabilities" aria-label="Grandeurs mesurées par l’acquisition">
   {Object.entries(data.capabilities).map(([key,c]:[string,Capability])=><span key={key} className={'eng-cap '+(c.available?'on':'off')} title={c.reason??c.source}>
     <i aria-hidden="true"/>{capabilityLabels[key]??key}<small>{c.available?'mesuré':'non mesuré'}</small></span>)}
 </div>;
 if(!data.available)return <section className="card eng-card">{header}<Notice warning>{data.reason}</Notice>{capabilities}</section>;
 const w=data.energy_weighted!,hours=data.operating_hours!,bank=data.capacitor_bank!,surcharge=data.surcharge!,s=data.settings;
 const capacitive=w.dominant_reactive==='capacitive';
 const annual=num(surcharge.annualized_mad)??0;
 return <section className="card eng-card" aria-labelledby="eng-pq">
   {header}
   <div className="metric-grid eng-metrics">
     <Metric label="cos φ pondéré (base ONEE)" value={format(w.cos_phi_onee,3)} tone={pfTone(w.cos_phi_onee,s.pf_threshold,s.target_pf)==='critical'?'critical':pfTone(w.cos_phi_onee,s.pf_threshold,s.target_pf)}
       detail={`tan φ = ${format(w.tan_phi_onee,3)} · seuil ${format(s.pf_threshold,2)} · cible ${format(s.target_pf,2)}`}/>
     <Metric label="Énergie réactive" value={format(w.inductive_kvarh,1)} unit="kvarh ind." detail={`${format(w.capacitive_kvarh,1)} kvarh capacitifs · ${format(w.active_kwh,0)} kWh actifs`+(w.metered_reactive_kvarh!==null?` · compteur ${format(w.metered_reactive_kvarh,1)} kvarh`:'')}/>
     <Metric label="Heures actives sous le seuil" value={format(hours.below_threshold_hours,1)} unit="h" tone={hours.below_threshold_hours>0?'amber':'green'}
       detail={`sur ${format(hours.active_hours,1)} h actives (P > ${format(hours.active_threshold_kw,1)} kW)`+(hours.below_threshold_any_sign_hours>hours.below_threshold_hours?` · ${format(hours.below_threshold_any_sign_hours,1)} h tous signes de Q`:'')}/>
     <Metric label="Exposition pénalité réactive" value={annual>0?format(annual,0):'0'} unit="MAD/an" tone={annual>0?'amber':'green'}
       detail={`${format(num(surcharge.period_mad),2)} MAD sur ${format(surcharge.covered_days,1)} j couverts`+(surcharge.synthetic_tariff?' · tarif fictif':'')}/>
   </div>
   <div className="eng-split">
     <div className="eng-bank">
       <div className={'result-hero'+(capacitive?' eng-hero-warn':'')}><small>Batterie de condensateurs Q<sub>c</sub></small>
         <strong>{format(bank.qc_kvar,1)}<span> kvar</span></strong><p>{bank.verdict}</p></div>
       <div className="result-grid eng-bank-grid">
         <Metric label="Charge de référence" value={format(bank.p_ref_kw,1)} unit="kW" detail={bank.p_ref_basis}/>
         <Metric label="tan φ₁ → tan φ₂" value={<>{format(bank.tan_phi_1,3)} → {format(bank.tan_phi_2,3)}</>} detail={bank.formula}/>
         <Metric label="Gradins standard" value={bank.steps?format(bank.steps.installed_kvar,1):'—'} unit={bank.steps?'kvar':undefined} detail={bank.steps?bank.steps.composition:'Aucune compensation à installer.'}/>
         <Metric label="Investissement / retour" value={bank.capex_mad!==null?format(num(bank.capex_mad),0):'—'} unit={bank.capex_mad!==null?'MAD':undefined}
           detail={bank.payback_years!==null?`Retour simple ${format(bank.payback_years,1)} an(s) sur la pénalité évitée`:`${format(s.capex_mad_per_kvar,0)} MAD/kvar · pas de pénalité à rembourser`} tone={bank.payback_years!==null&&bank.payback_years<=3?'green':undefined}/>
       </div>
       {capacitive&&bank.qc_if_sign_inverted_kvar!==null&&<Notice warning>Si la convention de signe du PM5110 était inversée (Q &gt; 0 lu négatif), le besoin serait de {format(bank.qc_if_sign_inverted_kvar,1)} kvar. Vérifiez le câblage TC/TP et le paramétrage du compteur avant toute commande.</Notice>}
     </div>
     <div className="eng-unbalance">
       <h3>Déséquilibre triphasé <small>NEMA : max|Xᵢ − X̄| / X̄</small></h3>
       <UnbalanceTile title="Tensions composées U12/U23/U31" stat={data.voltage_unbalance} limit="2 %"/>
       <UnbalanceTile title="Courants I1/I2/I3" stat={data.current_unbalance} limit="10 %"/>
       <ThdTile harmonics={data.harmonics} fallback={data.capabilities.harmonics_thd?.reason}/>
     </div>
   </div>
   {surcharge.monthly.length>0&&<div className="table-scroll eng-table"><table>
     <thead><tr><th>Mois</th><th>cos φ ONEE</th><th>kWh actifs</th><th>kvarh inductifs</th><th>kvarh capacitifs</th><th>Base énergie HT</th><th>Pénalité simulée</th></tr></thead>
     <tbody>{surcharge.monthly.map(m=><tr key={m.month}><td>{monthLabel(m.month)}<small className="muted"> · {format(m.covered_hours,0)} h</small></td>
       <td><span className={'eng-pf eng-pf-'+pfTone(m.cos_phi_onee,s.pf_threshold,s.target_pf)}>{format(m.cos_phi_onee,3)}</span></td>
       <td>{format(m.active_kwh,1)}</td><td>{format(m.inductive_kvarh,1)}</td><td>{format(m.capacitive_kvarh,1)}</td>
       <td>{format(num(m.energy_base_ht_mad),2)} MAD</td><td>{m.surcharge_mad===null?'—':format(num(m.surcharge_mad),2)+' MAD'}</td></tr>)}</tbody>
   </table></div>}
   {capabilities}
   <MethodNote>{surcharge.formula} {w.basis} {data.note}</MethodNote>
 </section>;
}

/* ===================================================================== */
/* Supervision électrique : santé matérielle Raspberry Pi & acquisition  */
/* ===================================================================== */

function HealthTile({icon:Icon,label,value,unit,detail,badge}:{icon:typeof Zap;label:string;value:ReactNode;unit?:string;detail?:ReactNode;badge?:Badge}){
 const tone=badgeTone(badge);
 return <div className={'eng-health-tile tone-'+tone}><span className="eng-health-icon"><Icon size={16}/></span>
   <div><small>{label}</small><strong>{value}{unit&&<span> {unit}</span>}</strong>{detail&&<p>{detail}</p>}</div></div>;
}

export function HardwareHealthCard(){
 const [health,setHealth]=useState<SystemHealth|null>(null),[error,setError]=useState('');
 const last=useRef(Date.now());
 const refresh=useCallback(async()=>{
   try{setHealth(await api<SystemHealth>('/system/health'));setError('');}catch(e){setError((e as Error).message);}
 },[]);
 useEffect(()=>{if(isPreview)return;last.current=Date.now();refresh();return startPolling(refresh,60000,last);},[refresh]);
 if(isPreview)return <EngineeringPreviewNotice title="Santé matérielle Raspberry Pi & acquisition"/>;
 const h=health,b=h?.badges??{};
 return <section className="card eng-card eng-health" aria-label="Santé matérielle Raspberry Pi et acquisition">
   <CardTitle eyebrow="SERVEUR FORGE ÉNERGIE · ACTUALISÉ CHAQUE MINUTE" title="Santé matérielle Raspberry Pi & acquisition"
     action={h?<Pill tone={badgeTone(h.status)}>{badgeLabel[h.status]}</Pill>:undefined}/>
   {!h?<Loading error={error}/>:<>
     <div className="eng-health-grid">
       <HealthTile icon={Thermometer} label="Température CPU" value={h.cpu_temp_c===null?'—':format(h.cpu_temp_c,1)} unit={h.cpu_temp_c===null?undefined:'°C'} badge={b.cpu_temp_c}
         detail={h.cpu_temp_c===null?'Capteur absent (hors Raspberry Pi)':`Seuil ${h.thresholds.cpu_temp_c[0]} °C`}/>
       <HealthTile icon={MemoryStick} label="Mémoire vive" value={h.ram_used_pct===null?'—':format(h.ram_used_pct,0)} unit={h.ram_used_pct===null?undefined:'%'} badge={b.ram_used_pct}
         detail={h.ram_available_mb===null?'Indisponible sur cet hôte':`${format(h.ram_available_mb/1024,2)} Gio disponibles`}/>
       <HealthTile icon={HardDrive} label="Disque" value={h.disk_used_pct===null?'—':format(h.disk_used_pct,0)} unit="%" badge={b.disk_used_pct}
         detail={h.disk_free_gb===null?undefined:`${format(h.disk_free_gb,1)} Go libres`}/>
       <HealthTile icon={Database} label="Base SQLite" value={h.db_size_mb===null?'—':format(h.db_size_mb,1)} unit="Mo"
         detail={h.process_rss_mb!==null?`Processus : ${format(h.process_rss_mb,0)} Mo RSS`:'Mode WAL'}/>
       <HealthTile icon={Activity} label="PM5110 (Modbus)" value={duration(h.pm5110_age_s)} badge={b.pm5110_age_s}
         detail={h.pm5110_last_utc?`Dernier relevé ${dateTime(h.pm5110_last_utc)}`:'Aucun relevé live'}/>
       <HealthTile icon={Wifi} label="PV MQTT" value={h.pv_mqtt_connected?'Connecté':h.pv_mqtt_status==='disabled'?'Désactivé':'Déconnecté'} badge={b.pv_mqtt}
         detail={h.pv_mqtt_age_s!==null?`Dernier message il y a ${duration(h.pv_mqtt_age_s)}`:'Aucun message reçu'}/>
       <HealthTile icon={Server} label="Disponibilité" value={duration(h.uptime_s??h.process_uptime_s)}
         detail={h.uptime_s!==null?`Service : ${duration(h.process_uptime_s)}`:'Durée du service (hôte non Linux)'}/>
     </div>
     <MethodNote summary="Seuils & méthode"><Cpu size={12}/> Seuils : CPU &gt; {h.thresholds.cpu_temp_c[0]} °C, RAM et disque &gt; {h.thresholds.disk_used_pct[0]} %, PM5110 sans relevé depuis plus de {h.thresholds.pm5110_age_s[0]} s. Mesures en lecture seule ; aucune action système.</MethodNote>
   </>}
 </section>;
}

/* ===================================================================== */
/* Optimisation : monotone de charge & puissance souscrite              */
/* ===================================================================== */

const CW=900,CH=300,CL=56,CR=884,CT=16,CB=262;

function DurationChart({result,current}:{result:DemandContract;current:number|null}){
 const gradient=useId().replace(/:/g,'');
 const [hover,setHover]=useState<number|null>(null);
 const curve=result.load_duration_curve??[];
 const optimal=result.subscribed_power?.optimal_kva??null;
 const maximum=Math.max(...curve.map(p=>Math.max(p.p_kw,p.s_kva??0)),optimal??0,current??0);
 const axis=niceScale(maximum*1.05,4);
 const x=scale(0,100,CL,CR),y=scale(0,axis.max,CB,CT);
 const pPath=linePath(curve.map(p=>({x:x(p.percent_time),y:y(p.p_kw)})));
 const sPath=linePath(curve.map(p=>({x:x(p.percent_time),y:p.s_kva===null?null:y(p.s_kva)})));
 const xs=curve.map(p=>x(p.percent_time));
 const active=hover===null?null:curve[hover];
 function track(event:PointerEvent<SVGSVGElement>){const r=event.currentTarget.getBoundingClientRect();setHover(nearestIndex(xs,(event.clientX-r.left)*CW/r.width));}
 return <div className="chart-wrap eng-chart">
   <svg viewBox={`0 0 ${CW} ${CH}`} role="img" aria-label="Courbe monotone des puissances moyennes sur 10 minutes"
     onPointerMove={track} onPointerDown={track} onPointerLeave={()=>setHover(null)}>
     <defs><linearGradient id={gradient} x1="0" x2="0" y1="0" y2="1"><stop offset="0%" stopColor="#246d50" stopOpacity=".26"/><stop offset="100%" stopColor="#246d50" stopOpacity=".02"/></linearGradient></defs>
     {axis.ticks.map(t=><g key={t}><line x1={CL} x2={CR} y1={y(t)} y2={y(t)} stroke="#e8ece7" strokeDasharray={t?'3 5':undefined}/><text x={CL-8} y={y(t)+4} textAnchor="end" className="axis-text">{format(t,axis.max<=10?1:0)}</text></g>)}
     {[0,25,50,75,100].map(t=><text key={t} x={x(t)} y={CH-12} textAnchor={t===0?'start':t===100?'end':'middle'} className="axis-text">{t} %</text>)}
     <text x={4} y={11} className="axis-text">kW · kVA</text>
     {pPath&&<path d={`${pPath} L${x(100)},${CB} L${x(0)},${CB}Z`} fill={`url(#${gradient})`}/>}
     <path d={pPath} fill="none" stroke="#1d6a4c" strokeWidth="2.6" strokeLinejoin="round"/>
     {sPath&&<path d={sPath} fill="none" stroke="#c98a3d" strokeWidth="2" strokeDasharray="7 5"/>}
     {optimal!==null&&<g><line x1={CL} x2={CR} y1={y(optimal)} y2={y(optimal)} stroke="#155e46" strokeWidth="1.4" strokeDasharray="2 4"/><text x={CR-4} y={y(optimal)-6} textAnchor="end" className="ldc-ref-label muted-ref">Optimum {format(optimal,0)} kVA</text></g>}
     {current!==null&&<g><line x1={CL} x2={CR} y1={y(current)} y2={y(current)} stroke="#b4543a" strokeWidth="1.6" strokeDasharray="8 5"/><text x={CR-4} y={y(current)-6} textAnchor="end" className="ldc-ref-label">Souscrite {format(current,0)} kVA</text></g>}
     {active&&<g pointerEvents="none"><line x1={x(active.percent_time)} x2={x(active.percent_time)} y1={CT} y2={CB} stroke="#74887d" strokeDasharray="3 4"/>
       <circle cx={x(active.percent_time)} cy={y(active.p_kw)} r="5" fill="#1d6a4c" stroke="#fff" strokeWidth="2.5"/>
       {active.s_kva!==null&&<circle cx={x(active.percent_time)} cy={y(active.s_kva)} r="4.5" fill="#c98a3d" stroke="#fff" strokeWidth="2.5"/>}</g>}
   </svg>
   {active&&<div className="chart-tooltip" style={{left:`${Math.max(4,Math.min(70,x(active.percent_time)/CW*100-8))}%`}}>
     Pendant {format(active.percent_time,0)} % du temps, au moins<strong>{format(active.p_kw,1)} kW</strong>{active.s_kva!==null&&<span>{format(active.s_kva,1)} kVA (monotone S)</span>}</div>}
 </div>;
}

function SweepChart({sweep,optimal,current}:{sweep:{subscribed_kva:number;total:number;fixed:number}[];optimal:number;current:number|null}){
 const W=420,H=170,L=48,R=410,T=12,B=140;
 if(sweep.length<2)return null;
 const lo=sweep[0].subscribed_kva,hi=sweep[sweep.length-1].subscribed_kva;
 const axis=niceScale(Math.max(...sweep.map(p=>p.total))*1.05,3);
 const x=scale(lo,hi,L,R),y=scale(0,axis.max,B,T);
 return <svg className="eng-sweep" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Coût annuel en fonction de la puissance souscrite">
   {axis.ticks.map(t=><g key={t}><line x1={L} x2={R} y1={y(t)} y2={y(t)} stroke="#eef1ea"/><text x={L-6} y={y(t)+4} textAnchor="end" className="axis-text">{format(t/1000,0)}k</text></g>)}
   <path d={linePath(sweep.map(p=>({x:x(p.subscribed_kva),y:y(p.fixed)})))} fill="none" stroke="#9abf89" strokeWidth="1.6" strokeDasharray="4 4"/>
   <path d={linePath(sweep.map(p=>({x:x(p.subscribed_kva),y:y(p.total)})))} fill="none" stroke="#155e46" strokeWidth="2.4"/>
   <circle cx={x(optimal)} cy={y(sweep.find(p=>p.subscribed_kva===optimal)?.total??0)} r="5.5" fill="#155e46" stroke="#fff" strokeWidth="2"/>
   {current!==null&&current>=lo&&current<=hi&&<line x1={x(current)} x2={x(current)} y1={T} y2={B} stroke="#b4543a" strokeDasharray="5 4"/>}
   <text x={L} y={H-8} className="axis-text">{lo} kVA</text><text x={R} y={H-8} textAnchor="end" className="axis-text">{hi} kVA</text>
   <text x={(L+R)/2} y={H-8} textAnchor="middle" className="axis-text">MAD/an — prime seule (pointillés) · total</text>
 </svg>;
}

export function DemandContractSection(period:Period){
 const {data,error,loading}=useGet<DemandContract>(isPreview?null:'/engineering/demand-contract'+query(period));
 if(isPreview)return <EngineeringPreviewNotice title="Courbe monotone de charge & puissance souscrite optimale"/>;
 const header=<CardTitle eyebrow="FENÊTRES DE 10 MIN · CONTRAT MT · PÉRIODE SÉLECTIONNÉE" title="Courbe monotone de charge & puissance souscrite optimale"
   action={data?.subscribed_power?<span className="eng-optimal-badge"><Gauge size={14}/>Optimum {format(data.subscribed_power.optimal_kva,0)} {data.subscribed_power.basis}</span>:undefined}/>;
 if(loading||error||!data)return <section className="card eng-card">{header}<Loading error={error}/></section>;
 if(!data.available)return <section className="card eng-card">{header}<Loading reason={data.reason}/></section>;
 const sp=data.subscribed_power!;
 const current=sp.current?.subscribed_kva??null;
 const savings=num(sp.current?.savings_vs_optimal_mad);
 const sweep=sp.sweep.map(r=>({subscribed_kva:r.subscribed_kva,total:num(r.total_mad)??0,fixed:num(r.fixed_mad)??0}));
 return <section className="card eng-card" aria-label="Courbe monotone de charge et puissance souscrite">
   {header}
   <div className="ldc-pills">
     <Pill tone="neutral">Pic 10 min {format(data.peak_10min_kw,1)} kW</Pill>
     {data.peak_10min_kva!=null&&<Pill tone="neutral">Pic 10 min {format(data.peak_10min_kva,1)} kVA</Pill>}
     <Pill tone="neutral">{data.windows} fenêtres complètes{data.incomplete_windows_excluded?` · ${data.incomplete_windows_excluded} incomplète(s) exclue(s)`:''}</Pill>
     {data.meter_max_demand&&<Pill tone="amber" title={data.meter_max_demand.note}>Registre demande max PM5110 : {format(data.meter_max_demand.kw,1)} kW</Pill>}
   </div>
   <div className="ldc-layout">
     <div className="ldc-chart"><DurationChart result={data} current={current}/>
       <div className="ldc-legend"><span><i className="ldc-swatch kw"/>P moyenne 10 min (triée)</span><span><i className="ldc-swatch kva dashed"/>S moyenne 10 min (triée)</span>{current!==null&&<span><i className="ldc-swatch sub"/>Puissance souscrite actuelle</span>}</div>
     </div>
     <aside className="ldc-peaks eng-peaks" aria-label="Top 10 des pointes sur 10 minutes">
       <h3>Top 10 pointes <small>fenêtres fixes de 10 min</small></h3>
       <table><thead><tr><th>#</th><th>Fenêtre</th><th>kW</th><th>kVA</th></tr></thead>
         <tbody>{data.top_peaks!.map((p,i)=><tr key={p.start_local}><td><span className="rank">{i+1}</span></td>
           <td><span className="period-dot" style={{background:periodColor[p.period??'']??'#b6c0b9'}} title={periodName[p.period??'']??'Plage inconnue'}/>{dateTime(p.start_local)}</td>
           <td><strong>{format(p.p_10min_kw,1)}</strong></td><td>{format(p.s_10min_kva,1)}</td></tr>)}</tbody></table>
       <div className="ldc-period-key">{['HC','HPL','HP'].map(code=><span key={code}><i className="period-dot" style={{background:periodColor[code]}}/>{code}</span>)}<small>Heure de Casablanca · pointes espacées d’au moins 30 min</small></div>
     </aside>
   </div>
   <div className="eng-split eng-contract">
     <div>
       <div className="result-hero compact"><small>Puissance souscrite optimale</small><strong>{format(sp.optimal_kva,0)}<span> {sp.basis}</span></strong>
         <p>Coût annuel minimal ≈ {format(num(sp.optimal.total_mad),0)} MAD (prime {format(num(sp.optimal.fixed_mad),0)} + dépassements {format(num(sp.optimal.overrun_mad),0)}).</p></div>
       <div className="result-grid eng-bank-grid">
         <Metric label="Pointe retenue" value={format(sp.peak,1)} unit={sp.basis} detail={`Prime ${format(num(sp.premium_mad_per_kva_year),2)} MAD/kVA/an · ${sp.premium_source}`}/>
         {sp.current?<Metric label={`Contrat actuel ${format(current,0)} kVA`} value={savings!==null&&savings>0.5?'≈ '+format(savings,0):'Optimal'} unit={savings!==null&&savings>0.5?'MAD/an':undefined}
           detail={savings!==null&&savings>0.5?'Économie annuelle à l’optimum':'Contrat déjà à l’optimum calculé'} tone={savings!==null&&savings>0.5?'green':undefined}/>
           :<Metric label="Contrat actuel" value="—" detail="Puissance souscrite non renseignée (tarif ou Hypothèses d’ingénierie)."/>}
       </div>
     </div>
     <div><SweepChart sweep={sweep} optimal={sp.optimal_kva} current={current}/></div>
   </div>
   {sp.assumptions.length>0&&<Notice warning>Hypothèses : {sp.assumptions.join(' ')}</Notice>}
   <MethodNote><p>{sp.formula} Coefficient de dépassement k = {format(num(sp.overrun_coefficient),2)}.</p><p>{data.method}</p></MethodNote>
 </section>;
}

/* ===================================================================== */
/* Optimisation : simulateur batterie (BESS) & décalage de charge        */
/* ===================================================================== */

function BessChart({result}:{result:BessResult}){
 const [hover,setHover]=useState<number|null>(null);
 const points=result.series;
 const values=points.flatMap(p=>[p.grid_before_kw,p.grid_after_kw]);
 const axis=niceAxis(Math.min(0,...values),Math.max(0,...values),1,4);
 const x=scale(0,Math.max(1,points.length-1),CL,CR-34),y=scale(axis.min,axis.max,CB,CT),ySoc=scale(0,100,CB,CT);
 const xs=points.map((_,i)=>x(i));
 const active=hover===null?null:points[hover];
 function track(event:PointerEvent<SVGSVGElement>){const r=event.currentTarget.getBoundingClientRect();setHover(nearestIndex(xs,(event.clientX-r.left)*CW/r.width));}
 return <div className="chart-wrap eng-chart">
   <svg viewBox={`0 0 ${CW} ${CH}`} role="img" aria-label="Puissance réseau avant et après batterie, et état de charge"
     onPointerMove={track} onPointerDown={track} onPointerLeave={()=>setHover(null)}>
     {axis.ticks.map(t=><g key={t}><line x1={CL} x2={CR-34} y1={y(t)} y2={y(t)} stroke={t===0?'#b9c5b4':'#e8ece7'} strokeDasharray={t?'3 5':undefined}/><text x={CL-8} y={y(t)+4} textAnchor="end" className="axis-text">{format(t,axis.digits)}</text></g>)}
     {[0,50,100].map(t=><text key={t} x={CR-28} y={ySoc(t)+4} className="axis-text eng-soc-axis">{t} %</text>)}
     <text x={4} y={11} className="axis-text">kW réseau</text>
     <path d={linePath(points.map((p,i)=>({x:x(i),y:p.soc_pct===null?null:ySoc(p.soc_pct)})))} fill="none" stroke="#8fb3d9" strokeWidth="1.6"/>
     <path d={linePath(points.map((p,i)=>({x:x(i),y:y(p.grid_before_kw)})))} fill="none" stroke="#c98a3d" strokeWidth="1.6" strokeDasharray="5 4"/>
     <path d={linePath(points.map((p,i)=>({x:x(i),y:y(p.grid_after_kw)})))} fill="none" stroke="#1d6a4c" strokeWidth="2.2"/>
     {points.length>1&&[0,Math.floor(points.length/2),points.length-1].map(i=><text key={i} x={x(i)} y={CH-12} textAnchor={i===0?'start':i===points.length-1?'end':'middle'} className="axis-text">{dateTime(points[i].t)}</text>)}
     {active&&<line x1={x(hover!)} x2={x(hover!)} y1={CT} y2={CB} stroke="#74887d" strokeDasharray="3 4" pointerEvents="none"/>}
   </svg>
   {active&&<div className="chart-tooltip" style={{left:`${Math.max(4,Math.min(70,x(hover!)/CW*100-8))}%`}}>{dateTime(active.t)}
     <strong>{format(active.grid_after_kw,2)} kW après</strong><span>{format(active.grid_before_kw,2)} kW avant · SoC {format(active.soc_pct,0)} %</span></div>}
 </div>;
}

function Slider({label,value,min,max,step,unit,onChange,hint}:{label:string;value:string;min:number;max:number;step:number;unit:string;onChange:(v:string)=>void;hint?:string}){
 return <label className="eng-slider">{label}
   <div><input type="range" min={min} max={max} step={step} value={value} onChange={e=>onChange(e.target.value)}/>
     <span className="input-unit"><input type="number" min={min} max={max} step={step} value={value} onChange={e=>onChange(e.target.value)}/><span>{unit}</span></span></div>
   {hint&&<small>{hint}</small>}</label>;
}

export function BessSimulator(period:Period){
 const [form,setForm]=useState<BessForm>(defaultBessForm);
 const [result,setResult]=useState<BessResult|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const range=bessPeriod(period.start,period.end);
 const invalid=bessError(form);
 const latest=useRef(0);
 const run=useCallback(async(values:BessForm)=>{
   const request=++latest.current;
   setBusy(true);setError('');
   try{const r=await api<BessResult>('/engineering/simulate-bess',bessBody(values,range.start,range.end,period.mode));if(request===latest.current)setResult(r);}
   catch(e){if(request===latest.current){setResult(null);setError((e as Error).message);}}
   finally{if(request===latest.current)setBusy(false);}
 },[range.start,range.end,period.mode]);
 // First result with the defaults; then the engineer recalculates explicitly.
 useEffect(()=>{if(!isPreview)run(defaultBessForm);},[run]);
 if(isPreview)return <EngineeringPreviewNotice title="Simulateur batterie (BESS) & décalage de charge"/>;
 const set=<K extends keyof BessForm>(key:K,value:BessForm[K])=>setForm(f=>({...f,[key]:value}));
 const k=result?.available?result.kpis:null;
 const annual=num(k?.annual_savings_mad);
 return <section className="card tool-card eng-card" aria-labelledby="bess-title">
   <div className="card-head"><div><p className="eyebrow">REJEU MINUTE PAR MINUTE · PM5110 + PV FORGE</p><h2 id="bess-title">Simulateur batterie (BESS) & décalage de charge</h2></div><Pill tone="amber">Scénario</Pill></div>
   <div className="tool-layout">
     <form className="tool-inputs form-grid" onSubmit={e=>{e.preventDefault();if(!invalid)run(form);}}>
       <label>Stratégie<select value={form.strategy} onChange={e=>set('strategy',e.target.value as Strategy)}>
         {(Object.keys(strategyLabel) as Strategy[]).map(s=><option key={s} value={s}>{strategyLabel[s]}</option>)}</select>
         <small>{form.strategy==='autoconsommation_pv'?'Stocke l’excédent PV, le restitue dès que la charge dépasse la production.':form.strategy==='ecretage_pointe'?'Décharge au-delà d’un seuil (pic 10 min − puissance batterie), recharge en heures creuses sous ce seuil.':'Charge en heures creuses, décharge en heures de pointe ; l’excédent PV est toujours stocké.'}</small></label>
       <Slider label="Capacité utile" value={form.capacity_kwh} min={1} max={100} step={1} unit="kWh" onChange={v=>set('capacity_kwh',v)}/>
       <Slider label="Puissance max (charge / décharge)" value={form.max_power_kw} min={0.5} max={50} step={0.5} unit="kW" onChange={v=>set('max_power_kw',v)}/>
       <Slider label="Rendement aller-retour" value={form.roundtrip_efficiency} min={0.7} max={0.98} step={0.01} unit="η" onChange={v=>set('roundtrip_efficiency',v)} hint="Réparti en √η à la charge et √η à la décharge."/>
       <div className="input-pair"><label>SoC min<div className="input-unit"><input type="number" min={5} max={40} value={form.soc_min_pct} onChange={e=>set('soc_min_pct',e.target.value)}/><span>%</span></div></label>
         <label>SoC max<div className="input-unit"><input type="number" min={60} max={100} value={form.soc_max_pct} onChange={e=>set('soc_max_pct',e.target.value)}/><span>%</span></div></label></div>
       <Slider label="Décalage de la charge de pointe" value={form.shift_peak_pct} min={0} max={60} step={5} unit="%" onChange={v=>set('shift_peak_pct',v)} hint="Part de la charge en heures de pointe déplacée vers l’excédent solaire de midi, puis les heures creuses du même jour."/>
       <label>Coût batterie installée<div className="input-unit"><input type="number" min={0} max={100000} step={50} placeholder="Hypothèse des paramètres" value={form.capex_mad_per_kwh} onChange={e=>set('capex_mad_per_kwh',e.target.value)}/><span>MAD/kWh</span></div>
         <small>Vide : valeur de Paramètres › Hypothèses d’ingénierie (3 500 MAD/kWh par défaut).</small></label>
       <label className="checkbox-label"><input type="checkbox" checked={form.include_estimated} onChange={e=>set('include_estimated',e.target.checked)}/>Inclure la PV reconstituée (Open-Meteo)</label>
       {invalid&&<p className="form-error" role="alert">{invalid}</p>}
       <button className="button primary" type="submit" disabled={busy||Boolean(invalid)}><Calculator size={15}/>{busy?'Simulation…':'Recalculer'}</button>
       <small className="field-hint">Période simulée : {range.start.split('-').reverse().join('/')} → {range.end.split('-').reverse().join('/')}{range.clipped?' (60 derniers jours de la sélection)':''}.</small>
     </form>
     <div className={'tool-results'+(busy?' is-busy':'')} aria-live="polite">
       {error?<p className="form-error" role="alert">{error}</p>:!result?<Loading/>:!result.available?<Notice warning>{result.reason}</Notice>:<>
         <div className="result-grid eng-bess-kpis">
           <Metric label="Économie annuelle" value={annual===null?'—':format(annual,0)} unit="MAD/an" tone={annual!==null&&annual>0?'green':'amber'}
             detail={`Batterie ${format(num(k!.annual_savings_battery_only_mad),0)} · décalage ${format(num(k!.annual_savings_shift_only_mad),0)} MAD/an`}/>
           <Metric label="Retour simple" value={k!.payback_years===null?'—':format(k!.payback_years,1)} unit={k!.payback_years===null?undefined:'ans'}
             detail={`Investissement ${format(num(k!.capex_mad),0)} MAD`} tone={k!.payback_years!==null&&k!.payback_years<=8?'green':'amber'}/>
           <Metric label="VAN 10 ans (5 %)" value={format(num(k!.npv_10y_mad),0)} unit="MAD" tone={(num(k!.npv_10y_mad)??0)>0?'green':'amber'} detail="Hors dégradation et remplacement"/>
           <Metric label="Écrêtage de pointe" value={format(k!.peak_shaving_kw,2)} unit="kW" detail={`Pic 10 min ${format(k!.peak_10min_before_kw,2)} → ${format(k!.peak_10min_after_kw,2)} kW`}/>
           <Metric label="Autoconsommation PV" value={k!.self_consumption_gain_kwh>0?'+'+format(k!.self_consumption_gain_kwh,1):format(k!.self_consumption_gain_kwh,1)} unit="kWh"
             detail={k!.self_consumption_before_pct===null?'Aucune production PV sur la période':`${format(k!.self_consumption_before_pct,1)} % → ${format(k!.self_consumption_after_pct,1)} % de la PV consommée`}/>
           <Metric label="Cycles équivalents" value={format(k!.cycles_equivalent,1)} detail={`${format(result.physics.discharged_kwh,1)} kWh restitués · ${format(k!.shifted_kwh,1)} kWh décalés`}/>
         </div>
         <BessChart result={result}/>
         <div className="ldc-legend"><span><i className="ldc-swatch kva dashed"/>Réseau avant (charge − PV)</span><span><i className="ldc-swatch kw"/>Réseau après batterie & décalage</span><span><i className="eng-swatch-soc"/>État de charge (axe droit)</span></div>
         <MethodNote summary="Contrôles physiques & couverture"><ShieldCheck size={12}/> Contrôles physiques : bilan énergétique {Math.abs(result.physics.conservation_error_kwh)<1e-6?'vérifié':'écart '+format(result.physics.conservation_error_kwh,6)+' kWh'} · SoC observé {format(result.physics.soc_min_observed_pct,1)}–{format(result.physics.soc_max_observed_pct,1)} % · |P| max {format(result.physics.max_battery_power_kw,2)} kW · {result.coverage.days.toLocaleString('fr-FR')} j mesurés · {result.coverage.pv_note}</MethodNote>
       </>}
     </div>
   </div>
   <Notice warning>{result?.architecture_note??'Simulation d’un couplage derrière le compteur : le câblage actuel injecte la PV en amont du PM5110.'} {result?.available?result.tariff_note:''}</Notice>
 </section>;
}

/* ===================================================================== */
/* Optimisation : suivi ISO 50001 (CUSUM)                                */
/* ===================================================================== */

function CusumChart({days}:{days:Cusum['days']}){
 const [hover,setHover]=useState<number|null>(null);
 const residuals=days.map(d=>d.residual_kwh??0),sums=days.map(d=>d.cusum_kwh??0);
 const axis=niceAxis(Math.min(0,...residuals,...sums),Math.max(0,...residuals,...sums),1,4);
 const x=scale(0,Math.max(1,days.length-1),CL+10,CR-10),y=scale(axis.min,axis.max,CB,CT);
 const bar=Math.max(2,Math.min(18,(CR-CL)/Math.max(1,days.length)*.6));
 const xs=days.map((_,i)=>x(i));
 const active=hover===null?null:days[hover];
 function track(event:PointerEvent<SVGSVGElement>){const r=event.currentTarget.getBoundingClientRect();setHover(nearestIndex(xs,(event.clientX-r.left)*CW/r.width));}
 const reference=days.map((d,i)=>d.reference?i:-1).filter(i=>i>=0);
 return <div className="chart-wrap eng-chart">
   <svg viewBox={`0 0 ${CW} ${CH}`} role="img" aria-label="CUSUM : écarts journaliers et somme cumulée par rapport à la référence"
     onPointerMove={track} onPointerDown={track} onPointerLeave={()=>setHover(null)}>
     {reference.length>0&&<rect x={x(reference[0])-bar} y={CT} width={x(reference[reference.length-1])-x(reference[0])+2*bar} height={CB-CT} fill="#f1f6ec"/>}
     {reference.length>0&&<text x={x(reference[0])-bar+6} y={CT+14} className="axis-text">Période de référence</text>}
     {axis.ticks.map(t=><g key={t}><line x1={CL} x2={CR} y1={y(t)} y2={y(t)} stroke={t===0?'#9fb19a':'#e8ece7'} strokeDasharray={t?'3 5':undefined}/><text x={CL-8} y={y(t)+4} textAnchor="end" className="axis-text">{format(t,axis.digits)}</text></g>)}
     <text x={4} y={11} className="axis-text">kWh</text>
     {days.map((d,i)=>d.residual_kwh==null?<circle key={d.day} cx={x(i)} cy={y(0)} r="2.5" fill="#c9d1c5"/>:
       <rect key={d.day} x={x(i)-bar/2} width={bar} y={Math.min(y(0),y(d.residual_kwh))} height={Math.max(1,Math.abs(y(d.residual_kwh)-y(0)))} rx="2"
         fill={d.residual_kwh>0?'#e9a45e':'#9abf89'} opacity={d.reference?.55:.9}/>)}
     <path d={linePath(days.map((d,i)=>({x:x(i),y:d.cusum_kwh==null?null:y(d.cusum_kwh)})))} fill="none" stroke="#155e46" strokeWidth="2.6" strokeLinejoin="round"/>
     {days.length>1&&[0,Math.floor(days.length/2),days.length-1].map(i=><text key={i} x={x(i)} y={CH-12} textAnchor={i===0?'start':i===days.length-1?'end':'middle'} className="axis-text">{days[i].day.split('-').reverse().slice(0,2).join('/')}</text>)}
   </svg>
   {active&&<div className="chart-tooltip" style={{left:`${Math.max(4,Math.min(70,x(hover!)/CW*100-8))}%`}}>{active.day.split('-').reverse().join('/')} · {active.operating_day?'jour d’activité':'jour de repos'}
     {active.valid?<><strong>{format(active.energy_kwh,1)} kWh (réf. {format(active.baseline_kwh,1)})</strong><span>Écart {format(active.residual_kwh,1)} · CUSUM {format(active.cusum_kwh,1)} kWh</span></>:<span>{active.reason}</span>}</div>}
 </div>;
}

export function CusumCard(period:Period){
 const {data,error,loading}=useGet<Cusum>(isPreview?null:'/engineering/cusum'+query(period));
 if(isPreview)return <EngineeringPreviewNotice title="Suivi ISO 50001 (CUSUM)"/>;
 const header=<CardTitle eyebrow="ISO 50001 · RÉFÉRENCE ÉNERGÉTIQUE & SOMME CUMULÉE DES ÉCARTS" title="Suivi ISO 50001 (CUSUM)"
   action={data?.available?<Pill tone={(data.drift_after_baseline_kwh??0)>0&&data.verdict?.startsWith('Dérive')?'amber':'green'}><TrendingDown size={12}/>{format(data.cusum_final_kwh,1)} kWh cumulés</Pill>:undefined}/>;
 if(loading||error||!data)return <section className="card eng-card">{header}<Loading error={error}/></section>;
 if(!data.available)return <section className="card eng-card">{header}<Notice warning>{data.reason} ({data.valid_days} jour(s) complet(s) sur la période.) Élargissez la période (30 ou 60 jours).</Notice><MethodNote>{data.method}</MethodNote></section>;
 const b=data.baseline!;
 return <section className="card eng-card" aria-label="Suivi ISO 50001 CUSUM">
   {header}
   <div className="metric-grid eng-metrics">
     <Metric label="Référence jour d’activité" value={format(b.operating_day_kwh,1)} unit="kWh/j" detail={`${b.days} jour(s) de référence : ${b.first_day.split('-').reverse().join('/')} → ${b.last_day.split('-').reverse().join('/')}`}/>
     <Metric label="Référence jour de repos" value={format(b.rest_day_kwh,1)} unit="kWh/j" detail={b.model}/>
     <Metric label="Qualité du modèle" value={b.r2===null?'—':format(b.r2,3)} unit="R²" detail={b.r2===null?`R² non défini (référence sans variation entre types de jour) · écart-type ${format(b.residual_std_kwh,1)} kWh/j`:`Écart-type résiduel ${format(b.residual_std_kwh,1)} kWh/j`} tone={b.r2===null?undefined:b.r2>=0.75?'green':'amber'}/>
     <Metric label="Écart depuis la référence" value={format(data.drift_after_baseline_kwh,1)} unit="kWh" detail={data.verdict} tone={data.verdict?.startsWith('Dérive')?((data.drift_after_baseline_kwh??0)>0?'amber':'green'):undefined}/>
   </div>
   <CusumChart days={data.days}/>
   <div className="ldc-legend"><span><i className="ldc-swatch kw"/>CUSUM (kWh cumulés)</span><span><i className="eng-swatch-bar over"/>Jour au-dessus de la référence</span><span><i className="eng-swatch-bar under"/>Jour en dessous</span><span><i className="eng-swatch-dot"/>Jour exclu (couverture, index)</span></div>
   <MethodNote summary="Lecture & méthode">{data.reading} La référence est la consommation moyenne d’un jour d’activité ou de repos sur la première moitié des jours complets ; chaque jour suivant est comparé à cette attente. {data.method}</MethodNote>
 </section>;
}

/* ===================================================================== */
/* Paramètres : hypothèses d’ingénierie                                  */
/* ===================================================================== */

type SettingsForm=Record<keyof EngineeringSettings,string>;
const settingsFields:[keyof EngineeringSettings,string,string,string,number,number,number][]=[
 ['eng_target_pf','cos φ cible','','Valeur visée par la batterie de condensateurs (0,95 usuel).',0.8,1,0.01],
 ['eng_pf_threshold','Seuil de pénalité cos φ ONEE','','En dessous, l’énergie réactive est pénalisée (0,80 ⇔ tan φ = 0,75).',0.5,0.99,0.01],
 ['eng_kva_premium_mad','Prime fixe','MAD/kVA/an','Vide : prime du tarif actif, sinon 450 MAD/kVA/an de démonstration.',0,100000,1],
 ['eng_overrun_coefficient','Coefficient de dépassement k','×','Dépassement mensuel = k × prime/12 × (pointe − Ps).',0,10,0.1],
 ['eng_subscribed_kva','Puissance souscrite actuelle','kVA','Vide : puissance souscrite du tarif actif.',0.1,100000,0.1],
 ['eng_capacitor_capex_mad_per_kvar','Coût batterie de condensateurs','MAD/kvar','Installé, régulateur compris. À remplacer par un devis.',0,100000,1],
 ['eng_battery_capex_mad_per_kwh','Coût batterie de stockage','MAD/kWh','Installé (onduleur et BMS compris). À remplacer par un devis.',0,100000,50],
];
const optional:(keyof EngineeringSettings)[]=['eng_kva_premium_mad','eng_subscribed_kva'];

function toForm(s:EngineeringSettings):SettingsForm{
 return Object.fromEntries(Object.entries(s).map(([k,v])=>[k,v===null?'':String(v)])) as SettingsForm;
}

export function EngineeringSettingsCard(){
 const [form,setForm]=useState<SettingsForm|null>(null),[message,setMessage]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 useEffect(()=>{if(isPreview)return;api<{engineering:EngineeringSettings}>('/engineering/settings').then(r=>setForm(toForm(r.engineering))).catch(e=>setError((e as Error).message));},[]);
 const invalid=useMemo(()=>{
   if(!form)return '';
   for(const [key,label,,,min,max] of settingsFields){
     const text=form[key].trim();
     if(!text&&optional.includes(key))continue;
     const value=Number(text);
     if(!text||!Number.isFinite(value)||value<min||value>max)return `${label} : valeur entre ${String(min).replace('.',',')} et ${String(max).replace('.',',')}.`;
   }
   return Number(form.eng_target_pf)<=Number(form.eng_pf_threshold)?'Le cos φ cible doit dépasser le seuil de pénalité.':'';
 },[form]);
 if(isPreview)return null;
 if(!form)return <section className="card mt"><CardTitle title="Hypothèses d’ingénierie"/>{error?<Notice warning>{error}</Notice>:<p className="muted">Chargement…</p>}</section>;
 async function save(event:React.FormEvent){
   event.preventDefault();if(invalid){setError(invalid);return;}
   setBusy(true);setError('');setMessage('');
   const payload=Object.fromEntries(settingsFields.map(([key])=>[key,form![key].trim()===''?null:Number(form![key])]));
   try{const r=await apiPut<{engineering:EngineeringSettings}>('/engineering/settings',{engineering:payload});setForm(toForm(r.engineering));setMessage('Hypothèses d’ingénierie enregistrées : les analyses en tiennent compte immédiatement.');}
   catch(e){setError(e instanceof ApiError&&e.status===403?'Session administrateur locale requise (ouvrez Forge Énergie sur la Pi ou via le tunnel SSH).':(e as Error).message);}
   finally{setBusy(false);}
 }
 return <form className="card mt eng-settings" onSubmit={save}>
   <div className="card-head"><div><p className="eyebrow">QUALITÉ RÉSEAU · CONTRAT · STOCKAGE</p><h2>Hypothèses d’ingénierie</h2></div><Pill tone="amber">Hypothèses déclarées</Pill></div>
   <div className="eng-settings-grid">{settingsFields.map(([key,label,unit,hint,min,max,step])=><label key={key}>{label}
     <div className="input-unit"><input type="number" min={min} max={max} step={step} placeholder={optional.includes(key)?'Valeur du tarif':undefined}
       value={form[key]} onChange={e=>setForm({...form,[key]:e.target.value})}/>{unit&&<span>{unit}</span>}</div><small>{hint}</small></label>)}</div>
   {message&&<Notice>{message}</Notice>}{error&&<div className="error-banner" role="alert">{error}</div>}
   <div className="save-row"><p><Sun size={16}/>Ces hypothèses alimentent les analyses d’ingénierie uniquement : la facturation PM5110 et les tarifs versionnés ne changent pas.</p>
     <button className="button primary" type="submit" disabled={busy}><Save size={16}/>{busy?'Enregistrement…':'Enregistrer les hypothèses'}</button></div>
 </form>;
}
