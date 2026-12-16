import {ArrowRight,CheckCircle2,Clock3,Gauge,Info,Moon,Sparkles,TrendingUp,Zap} from 'lucide-react';
import {format} from './api';
import type {AuditInsight} from './api';
import {insightSummary,num,severityMeta} from './auditPresentation';
import {insightTarget} from './navModel';
import type {Target} from './navModel';
import {Pill} from './ui';

const categories:Record<string,{label:string;icon:typeof Zap}>={
 load_shifting:{label:'Décalage de charge',icon:Clock3},
 baseload:{label:'Talon & veille',icon:Moon},
 demand:{label:'Pointes de puissance',icon:TrendingUp},
 power_factor:{label:'Facteur de puissance',icon:Gauge},
 electrical:{label:'Réseau & mesure',icon:Zap},
};

/** One metric strip per card (always rendered, so rows line up across columns). */
function Metrics({item}:{item:AuditInsight}){
 const savings=num(item.estimated_annual_savings_mad);
 const chips:string[]=[];
 const shifted=num(item.shifted_energy_kwh),period=num(item.estimated_period_savings_mad),qc=num(item.qc_kvar);
 if(qc!==null)chips.push(`Qc théorique ≈ ${format(qc,1)} kvar`);
 if(shifted!==null)chips.push(`≈ ${format(shifted,0)} kWh déplaçables`);
 if(period!==null)chips.push(`${format(period,2)} MAD sur la période`);
 return <div className="audit-metrics">
   {savings!==null&&savings>0?<span className="saving-badge" title="Économie annuelle estimée, indicative">≈ {format(savings,0)} MAD/an</span>
     :<span className="saving-badge muted-badge">Économie non chiffrée</span>}
   {chips.map(text=><span key={text} className="audit-chip">{text}</span>)}
 </div>;
}

export default function AuditInsights({insights,onNavigate}:{insights:AuditInsight[]|undefined;onNavigate:(target:Target)=>void}){
 if(!insights)return <section className="card audit-card"><p className="eyebrow">SYNTHÈSE D’AUDIT & PISTES D’ACTION</p><p className="muted">Synthèse d’audit indisponible pour ces données. Relancez le serveur Forge Énergie à jour.</p></section>;
 const summary=insightSummary(insights);
 const counts=(['critical','warning','info'] as const).filter(level=>summary.counts[level]);
 return <section className="card audit-card" aria-labelledby="audit-title">
   <div className="audit-head">
     <span className="audit-head-icon"><Sparkles size={20}/></span>
     <div className="audit-head-text">
       <p className="eyebrow">SYNTHÈSE D’AUDIT & PISTES D’ACTION</p>
       <h2 id="audit-title">{summary.total?`${summary.total} piste${summary.total>1?'s':''} d’action, classée${summary.total>1?'s':''} par priorité`:'Aucune piste prioritaire sur cette période'}</h2>
       {counts.length>0&&<div className="audit-counts">{counts.map(level=><Pill key={level} tone={severityMeta[level].tone}>
         {summary.counts[level]} {severityMeta[level].label.toLowerCase()}</Pill>)}</div>}
     </div>
     {summary.savings!==null&&<div className="audit-potential">
       <small>Potentiel chiffré</small>
       <strong>≈ {format(summary.savings,0)} <span>MAD/an</span></strong>
       <span>Somme de {summary.quantified} scénario{summary.quantified>1?'s':''} indicatif{summary.quantified>1?'s':''}, hors facture</span>
     </div>}
   </div>
   {summary.total===0?<p className="audit-clear"><CheckCircle2 size={18}/>Talon de veille, pointes, facteur de puissance et équilibre des phases restent dans les repères de l’audit.</p>:
   <ol className="audit-list">{insights.map(item=>{
     const meta=severityMeta[item.severity]??severityMeta.info;
     const category=categories[item.category]??{label:'Audit',icon:Info};
     const Icon=category.icon;
     return <li key={item.id} className={'audit-item audit-'+item.severity}>
       <div className="audit-item-top">
         <Pill tone={meta.tone}>{meta.label}</Pill>
         <span className="audit-category"><Icon size={13}/>{category.label}</span>
       </div>
       <h3>{item.title}</h3>
       <p className="audit-detail">{item.detail}</p>
       <Metrics item={item}/>
       <p className="audit-basis"><Info size={12}/>{item.basis}</p>
       <button type="button" className="audit-action" onClick={()=>onNavigate(insightTarget(item))}>
         {insightTarget(item).label}<ArrowRight size={14}/>
       </button>
     </li>;
   })}</ol>}
 </section>;
}
