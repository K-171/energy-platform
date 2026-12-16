import {ArrowRight,Scale} from 'lucide-react';
import {format} from './api';
import type {Tariff,TariffSimulation as Simulation} from './api';
import {num,pfBasisMeta} from './auditPresentation';
import {CardTitle,Pill} from './ui';

/** Why an amount is missing; `disabled` means the contractual rule is switched off in the tariff. */
function penaltyReason(tariff:Tariff|null){
 return tariff?.pf_method==='course'?{text:'Facteur de puissance ou base de calcul indisponible sur la période.',disabled:false}:{text:'Règle désactivée dans le tarif actuel.',disabled:true};
}
function exceedanceReason(tariff:Tariff|null){
 if(tariff?.exceedance_method!=='course')return {text:'Règle désactivée dans le tarif actuel.',disabled:true};
 return {text:tariff.subscribed_kva==null?'Puissance souscrite non configurée.':'Pointe apparente sur 10 min indisponible.',disabled:false};
}

function Missing({reason,onSettings}:{reason:{text:string;disabled:boolean};onSettings?:()=>void}){
 return <p>{reason.text}{reason.disabled&&onSettings&&<button type="button" className="settings-link" onClick={onSettings}>Activer dans Paramètres <ArrowRight size={12}/></button>}</p>;
}

function PfGauge({pf,threshold}:{pf:number|null;threshold:number}){
 const low=0.6,span=1-low;
 const at=(v:number)=>Math.min(100,Math.max(0,(v-low)/span*100));
 return <div className="pf-gauge" role="img" aria-label={`Facteur de puissance équivalent ${pf===null?'indisponible':format(pf,3)}, seuil contractuel ${format(threshold,2)}`}>
   <div className="pf-track"><span className="pf-below" style={{width:at(threshold)+'%'}}/><span className="pf-above"/>
     <b style={{left:at(threshold)+'%'}} title={`Seuil ${format(threshold,2)}`}/>
     {pf!==null&&<i style={{left:at(pf)+'%'}}/>}
   </div>
   <div className="pf-scale"><span>0,60</span><span style={{left:at(threshold)+'%'}}>seuil {format(threshold,2)}</span><span>1,00</span></div>
 </div>;
}

export default function TariffSimulationCard({simulation,tariff,invoiceTotal,onSettings}:{simulation:Simulation|undefined;tariff:Tariff|null;invoiceTotal:number;onSettings?:()=>void}){
 if(!simulation)return null;
 const pf=num(simulation.equivalent_pf),threshold=num(tariff?.pf_threshold)??0.9;
 const basis=pfBasisMeta(simulation.pf_basis);
 const penalty=num(simulation.pf_penalty_mad),exceedance=num(simulation.exceedance_mad);
 const active=num(simulation.metered_active_kwh)??0,reactive=num(simulation.metered_reactive_kvarh)??0;
 return <section className="card simulation-card" aria-labelledby="simulation-title">
   <div className="card-head">
     <div><p className="eyebrow">SIMULATION INDICATIVE · HORS FACTURE</p><h2 id="simulation-title">Simulation pénalités & facteur de puissance (MT)</h2></div>
     <span className="indicative-tag"><Scale size={13}/>Indicatif · {simulation.amount_basis}</span>
   </div>
   <div className="simulation-grid">
     <div className="simulation-pf">
       <small>Facteur de puissance équivalent</small>
       <div className="simulation-pf-value"><strong>{pf===null?'—':format(pf,3)}</strong>
         {pf!==null&&<Pill tone={pf>=threshold?'green':'amber'}>{pf>=threshold?'Au-dessus du seuil':'Sous le seuil contractuel'}</Pill>}</div>
       <PfGauge pf={pf} threshold={threshold}/>
       <div className="simulation-basis"><Pill tone={basis.tone}>{basis.label}</Pill><p>{basis.detail}</p></div>
       {simulation.pf_basis==='metered_kvarh'&&active>0&&<p className="simulation-metered">{format(active,1)} kWh actifs · {format(reactive,1)} kvarh réactifs · tan φ = {format(reactive/active,3)}</p>}
     </div>
     <div className="simulation-amount">
       <small>Pénalité PF simulée</small>
       <strong>{penalty===null?'Non simulée':<>{format(penalty,2)}<span> MAD {simulation.amount_basis}</span></>}</strong>
       {penalty===null?<Missing reason={penaltyReason(tariff)} onSettings={onSettings}/>:<p>{penalty===0?'PF équivalent au-dessus du seuil : aucune pénalité.':'Formule du cours : 2 × (seuil − PF) × base énergie et puissance HT.'}</p>}
     </div>
     <div className="simulation-amount">
       <small>Dépassement de puissance simulé</small>
       <strong>{exceedance===null?'Non simulé':<>{format(exceedance,2)}<span> MAD {simulation.amount_basis}</span></>}</strong>
       {exceedance===null?<Missing reason={exceedanceReason(tariff)} onSettings={onSettings}/>:<p>{exceedance===0?'Pointe 10 min sous la puissance souscrite.':'1,5 × prime mensuelle × kVA au-delà de la puissance souscrite.'}</p>}
     </div>
   </div>
   <div className="separation-banner"><Scale size={16}/><span>Ces montants sont <strong>indicatifs</strong> et ne sont <strong>jamais ajoutés</strong> au total calculé de {format(invoiceTotal,2)} MAD.</span></div>
   {simulation.spans.length>0&&<div className="table-scroll simulation-spans"><table>
     <thead><tr><th>Mois civil simulé</th><th>Version</th><th>Pointe 10 min</th><th>PF</th><th>Pénalité PF</th><th>Dépassement</th></tr></thead>
     <tbody>{simulation.spans.map(s=><tr key={s.start_local+s.version_id}>
       <td>{s.start_local.slice(8,10)}/{s.start_local.slice(5,7)} → {s.end_local.slice(8,10)}/{s.end_local.slice(5,7)}</td>
       <td>v{s.version_id}</td><td>{format(num(s.peak_10min_kva),1)} kVA</td><td>{format(num(s.equivalent_pf),3)}</td>
       <td>{s.pf_penalty_mad==null?'—':format(num(s.pf_penalty_mad),2)+' MAD'}</td><td>{s.exceedance_mad==null?'—':format(num(s.exceedance_mad),2)+' MAD'}</td>
     </tr>)}</tbody>
   </table></div>}
   <p className="simulation-note">{simulation.note}</p>
 </section>;
}

export function TariffSimulationNote({simulation,onOpen}:{simulation:Simulation|undefined;onOpen:()=>void}){
 if(!simulation)return null;
 const pf=num(simulation.equivalent_pf),basis=pfBasisMeta(simulation.pf_basis);
 const penalty=num(simulation.pf_penalty_mad),exceedance=num(simulation.exceedance_mad);
 return <section className="card simulation-note-card">
   <CardTitle eyebrow="INDICATIF · HORS TOTAL" title="Pénalités MT simulées"/>
   <dl>
     <div><dt>PF équivalent</dt><dd>{pf===null?'—':format(pf,3)}</dd></div>
     <div><dt>Base du PF</dt><dd><Pill tone={basis.tone}>{basis.tone==='green'?'kVARh mesurés':basis.tone==='amber'?'Estimation P/Q':'Indisponible'}</Pill></dd></div>
     <div><dt>Pénalité PF</dt><dd>{penalty===null?'Non simulée':format(penalty,2)+' MAD '+simulation.amount_basis}</dd></div>
     <div><dt>Dépassement</dt><dd>{exceedance===null?'Non simulé':format(exceedance,2)+' MAD '+simulation.amount_basis}</dd></div>
   </dl>
   <p>Montants indicatifs, exclus du total de cette facture.</p>
   <button type="button" className="text-button" onClick={onOpen}>Voir la simulation détaillée <ArrowRight size={14}/></button>
 </section>;
}
