import {ArrowRight,Leaf,Moon,Sun} from 'lucide-react';
import {format} from './api';
import type {BaseloadAudit,Num,Tariff} from './api';
import {co2Display,num,operatingSummary} from './auditPresentation';
import {Metric,Pill} from './ui';

export default function Baseload({audit,co2Kg,co2Unattributed,co2Basis,tariff,onSettings}:{
 audit:BaseloadAudit|undefined;co2Kg:Num|null|undefined;co2Unattributed:Num|undefined;co2Basis:string|undefined;tariff:Tariff|null;onSettings:()=>void;
}){
 if(!audit)return null;
 const operating=num(audit.operating_energy_kwh)??0,off=num(audit.off_hours_energy_kwh)??0;
 const share=num(audit.off_hours_share_percent);
 const total=operating+off;
 const offWidth=total>0?Math.min(100,Math.max(0,off/total*100)):0;
 const standby=num(audit.standby_kw),anomalies=audit.standby_anomalies_count,annual=num(audit.annualized_off_hours_cost_mad);
 const co2=co2Display(co2Kg),unattributed=num(co2Unattributed);
 const tone=share===null?'neutral':share>25?'critical':share>15?'amber':'green';
 return <section className="card baseload-card" aria-labelledby="baseload-title">
   <div className="card-head">
     <div><p className="eyebrow">CE QUI TOURNE QUAND L’ATELIER EST À L’ARRÊT</p><h2 id="baseload-title">Talon énergétique & veille hors exploitation</h2></div>
     {share!==null&&<Pill tone={tone} title="Part de l’énergie répartie consommée hors des horaires d’exploitation">{format(share,1)} % hors exploitation</Pill>}
   </div>
   {total>0?<>
     <div className="split-bar" role="img" aria-label={`Heures ouvrées ${format(100-offWidth,0)} %, hors exploitation ${format(offWidth,0)} %`}>
       <span className="split-on" style={{width:100-offWidth+'%'}}>{100-offWidth>=12&&format(100-offWidth,0)+' %'}</span>
       <span className="split-off" style={{width:offWidth+'%'}}>{offWidth>=8&&format(offWidth,0)+' %'}</span>
     </div>
     <div className="split-legend">
       <div><span className="split-dot on"/><Sun size={14}/><div><strong>Heures ouvrées</strong><small>{format(operating,0)} kWh · {format(num(audit.operating_cost_mad),2)} MAD</small></div></div>
       <div><span className="split-dot off"/><Moon size={14}/><div><strong>Hors exploitation</strong><small>{format(off,0)} kWh · {format(num(audit.off_hours_cost_mad),2)} MAD</small></div></div>
     </div>
   </>:<p className="muted">Aucune énergie répartie sur la période : le partage ouvré / hors exploitation est indisponible.</p>}
   <div className="metric-grid">
     <Metric label="Puissance de veille" value={standby===null?'—':format(standby,1)} unit={standby===null?undefined:'kW'}
       detail={standby===null?'Moins de 10 relevés hors exploitation.':`10ᵉ centile de ${format(audit.off_hours_samples,0)} relevés hors exploitation.`}/>
     <Metric label="Relevés anormaux en veille" value={anomalies===null?'—':format(anomalies,0)} tone={anomalies?'amber':undefined}
       detail={anomalies===null?'Talon non déterminé.':'Puissance supérieure à 2 × la veille (et à veille + 5 kW) hors exploitation.'}/>
     <Metric label="Coût annualisé hors exploitation" value={annual===null?'—':'≈ '+format(annual,0)} unit={annual===null?undefined:'MAD/an'}
       detail={annual===null?'Projection indisponible : moins d’un jour ou couverture inférieure à 80 %.':audit.annualization_note}/>
     <Metric label="Empreinte carbone de la période" value={co2?format(co2.value,co2.digits):'—'} unit={co2?.unit}
       detail={<>{co2Basis??'Facteur d’émission configuré par version tarifaire.'}{unattributed!==null&&unattributed>0&&` ${format(unattributed,1)} kWh sans facteur unique, non comptés.`}</>}/>
   </div>
   <div className="card-subnote baseload-foot"><Leaf size={14}/><span>Horaires d’exploitation : <strong>{operatingSummary(tariff?.operating_days,tariff?.operating_start_minute,tariff?.operating_end_minute)}</strong> · coûts d’énergie TTC, charges fixes exclues.</span>
     <button type="button" onClick={onSettings}>Ajuster les horaires <ArrowRight size={13}/></button></div>
 </section>;
}
