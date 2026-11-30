import {AlertTriangle,CheckCircle2,MinusCircle,ShieldAlert,XCircle} from 'lucide-react';
import {dateTime,format} from './api';
import type {Diagnostics,Snapshot,Unbalance} from './api';
import {discrepancyMeta,meterLocalTime,num,screeningMeta,statusMeta} from './auditPresentation';
import {Notice,Pill} from './ui';

function UnbalanceGauge({label,detail,data,warning,critical}:{label:string;detail:string;data:Unbalance|undefined;warning:number;critical:number}){
 const value=num(data?.percent),meta=statusMeta(data?.status),max=critical*1.5;
 const position=value===null?null:Math.min(100,Math.max(0,value/max*100));
 return <div className="unbalance">
   <div className="unbalance-top">
     <div><strong>{label}</strong><small>{detail}</small></div>
     <div className="unbalance-value"><strong>{value===null?'—':format(value,value<10?2:1)}<small> %</small></strong><Pill tone={meta.tone}>{meta.label}</Pill></div>
   </div>
   <div className="gauge" role="img" aria-label={`${label} : ${value===null?'non évalué':format(value,2)+' %'}, vigilance dès ${warning} %, critique au-delà de ${critical} %`}>
     <span className="gauge-ok" style={{width:warning/max*100+'%'}}/>
     <span className="gauge-warn" style={{width:(critical-warning)/max*100+'%'}}/>
     <span className="gauge-crit"/>
     {position!==null&&<i style={{left:position+'%'}}/>}
   </div>
   <div className="gauge-scale"><span>0 %</span><span style={{left:warning/max*100+'%'}}>{warning} %</span><span style={{left:critical/max*100+'%'}}>{critical} %</span></div>
 </div>;
}

const screeningIcon={green:CheckCircle2,critical:XCircle,amber:AlertTriangle,neutral:MinusCircle};

function Screening({label,range,value}:{label:string;range:[string,string];value:boolean|null|undefined}){
 const meta=screeningMeta(value),Icon=screeningIcon[meta.tone];
 return <li className={'screening screening-'+meta.tone}><Icon size={17}/><div><strong>{label}</strong><small><span className="nowrap">{range[0]}</span> · <span className="nowrap">{range[1]}</span></small></div><Pill tone={meta.tone}>{meta.label}</Pill></li>;
}

export function DiagnosticsCard({diagnostics}:{diagnostics:Diagnostics|null|undefined}){
 if(!diagnostics)return <section className="card diagnostics-card"><p className="eyebrow">DIAGNOSTIC QUALITÉ & MISE EN SERVICE</p><p className="muted">Diagnostic indisponible : aucun relevé récent du compteur.</p></section>;
 const {commissioning:c,en50160:en}=diagnostics;
 const gap=num(c.discrepancy_percent),gapMeta=discrepancyMeta(gap);
 return <section className="card diagnostics-card" aria-labelledby="diagnostics-title">
   <div className="card-head">
     <div><p className="eyebrow">DERNIER RELEVÉ · {dateTime(diagnostics.timestamp)}</p><h2 id="diagnostics-title">Diagnostic qualité & mise en service</h2></div>
     <Pill tone={diagnostics.synthetic?'amber':'green'}>{diagnostics.synthetic?'Mesure simulée':'Relevé du compteur'}</Pill>
   </div>
   {c.reversed_ct_suspected&&<div className="critical-banner" role="alert"><ShieldAlert size={20}/><div>
     <strong>Polarité d’un transformateur de courant suspecte</strong>
     <p>Une phase affiche une puissance active négative alors que le total est positif. Faites vérifier le sens des TC et l’ordre des phases avant d’exploiter ces mesures.</p>
   </div></div>}
   <div className="diagnostics-grid">
     <div className="diag-panel">
       <h3>Équilibre des phases</h3>
       <UnbalanceGauge label="Tensions composées L-L" detail="Écart maximal à la moyenne" data={diagnostics.voltage_ll_unbalance} warning={2} critical={3}/>
       <UnbalanceGauge label="Courants de phase" detail="Écart maximal à la moyenne" data={diagnostics.current_unbalance} warning={10} critical={20}/>
     </div>
     <div className="diag-panel">
       <h3>Dépistage instantané EN 50160</h3>
       <ul className="screening-list">
         <Screening label="Tensions simples L-N" range={['207 – 253 V','230 V ± 10 %']} value={en.voltage_ln_ok}/>
         <Screening label="Tensions composées L-L" range={['360 – 440 V','400 V ± 10 %']} value={en.voltage_ll_ok}/>
         <Screening label="Fréquence" range={['49,5 – 50,5 Hz','50 Hz ± 1 %']} value={en.frequency_ok}/>
       </ul>
       <p className="diag-note"><strong>Dépistage sur un seul relevé, pas un certificat de conformité.</strong> {en.note}</p>
     </div>
     <div className="diag-panel commissioning-panel">
       <h3>Contrôle de mise en service</h3>
       <div className="commissioning">
         <div><small>P mesurée</small><strong>{format(num(c.measured_kw),1)}<span> kW</span></strong></div>
         <span className="commissioning-vs">vs</span>
         <div><small>P attendue √3·U·I·PF</small><strong>{format(num(c.expected_kw),1)}<span> kW</span></strong></div>
       </div>
       <div className="commissioning-gap"><span>Écart relatif</span><strong>{gap===null?'—':format(gap,gap<10?2:1)+' %'}</strong><Pill tone={gapMeta.tone}>{gapMeta.label}</Pill></div>
       <p className="diag-note">{c.note} Repères d’affichage : cohérent ≤ 5 %, à vérifier ≤ 10 %.</p>
       {!c.reversed_ct_suspected&&<p className="diag-ok"><CheckCircle2 size={14}/>Aucune inversion de TC détectée sur ce relevé.</p>}
     </div>
   </div>
 </section>;
}

export function MaxDemandCard({snapshot,peak10Kw,synthetic}:{snapshot:Snapshot;peak10Kw:unknown;synthetic:boolean}){
 const measurements=snapshot.measurements;
 const demand=num(measurements.maximum_demand_kw);
 const stamp=meterLocalTime(measurements.maximum_demand_meter_local_time);
 const block=snapshot.block_status?.demand?.status;
 const peak=num(peak10Kw);
 const missingReason=synthetic?'Registre non fourni par la source simulée.':block==='fresh'?'Valeur non transmise dans le dernier relevé.':'Bloc « demande » indisponible dans le dernier relevé.';
 return <section className="card max-demand-card" aria-labelledby="max-demand-title">
   <div className="card-head"><div><p className="eyebrow">REGISTRE DU PM5110</p><h2 id="max-demand-title">Demande maximale enregistrée</h2></div></div>
   <div className="max-demand-value">{demand===null?<span className="muted">Non disponible</span>:<>{format(demand,1)}<small> kW</small></>}</div>
   <p className="max-demand-time">{demand===null?missingReason:stamp?<>Le {stamp} · <strong>heure locale du compteur</strong> (horloge interne, décalage non vérifié)</>:'Horodatage du compteur indisponible.'}</p>
   {peak!==null&&<p className="max-demand-compare">Pic glissant sur 10 min calculé pour la période : <strong>{format(peak,1)} kW</strong></p>}
   <Notice warning>La demande maximale historique en kW ne remplace pas la demande contractuelle mensuelle en kVA. Les pénalités ne sont jamais facturées : elles restent simulées à titre indicatif dans l’Analyse des coûts.</Notice>
 </section>;
}
