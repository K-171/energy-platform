import {useCallback,useEffect,useState} from 'react';
import type {FormEvent} from 'react';
import {ArrowRight,BatteryCharging,Calculator,ChevronDown,ClipboardList,Factory,Gauge,Leaf,Lock,Plus,RotateCcw,Trash2} from 'lucide-react';
import {api,apiDelete,ApiError,format,periodName} from './api';
import type {Activity,CompensationResult,Report,SubscribedPowerResult,Tariff} from './api';
import {defaultShiftEnergy,num,pfInput} from './auditPresentation';
import CostCurveChart from './CostCurveChart';
import {CardTitle,MethodNote,Metric,Notice,PageTabs,Pill,TabPanel,usePageTab} from './ui';
import {PAGE_TABS} from './navModel';
import {isPreview} from './offline';
import {BessSimulator,CusumCard,DemandContractSection} from './Engineering';

/** Debounced POST simulation: one request per settled input, stale answers ignored. */
function useSimulation<T>(path:string,body:Record<string,unknown>|null,delay=380){
 const key=body?JSON.stringify(body):'';
 const [state,setState]=useState<{key:string;result:T|null;error:string}>({key:'',result:null,error:''});
 const [busy,setBusy]=useState(false);
 useEffect(()=>{
   if(!key){setBusy(false);return;}
   let active=true;
   setBusy(true);
   const timer=setTimeout(()=>{
     api<T>(path,JSON.parse(key))
       .then(result=>{if(active)setState({key,result,error:''});})
       .catch((failure:Error)=>{if(active)setState({key,result:null,error:failure.message});})
       .finally(()=>{if(active)setBusy(false);});
   },delay);
   return()=>{active=false;clearTimeout(timer);};
 },[path,key,delay]);
 return {result:state.key===key?state.result:null,error:state.key===key?state.error:'',busy,previous:state.result};
}

function blankOr(value:string){return value.trim()===''?null:value.trim();}
function inRange(value:string,min:number,max:number,exclusiveMin=false){const n=Number(value);return value.trim()!==''&&Number.isFinite(n)&&(exclusiveMin?n>min:n>=min)&&n<=max;}

/* ---------- Load shifting (existing simulator, now pre-filled from measured HP energy) ---------- */
function ShiftSimulator({tariff,report}:{tariff:Tariff|null;report:Report}){
 const suggested=defaultShiftEnergy(report.periods?.HP);
 const [energy,setEnergy]=useState(suggested),[edited,setEdited]=useState(false),[from,setFrom]=useState('HP'),[to,setTo]=useState('HC');
 useEffect(()=>{if(!edited)setEnergy(suggested);},[suggested,edited]);
 // Recalculated automatically (debounced), like the compensation and subscribed-power tools.
 const invalid=inRange(energy,0,1000000)?'':'L’énergie à déplacer doit être comprise entre 0 et 1 000 000 kWh.';
 const simulation=useSimulation<{savings_total_mad:number;savings_net_mad:number;scope:string}>('/optimize/shift',
   invalid?null:{energy_kwh:energy.trim(),from_period:from,to_period:to});
 const result=simulation.result??(simulation.busy?simulation.previous:null);
 const error=invalid||simulation.error;
 const measured=num(report.periods?.HP)??0;
 return <div className="two-columns">
   <section className="card"><CardTitle eyebrow="DÉCALER SANS CONSOMMER PLUS" title="Simulateur de déplacement de charge"/>
     <div className="form-grid">
       <label>Énergie à déplacer (kWh)<input type="number" min="0" max="1000000" value={energy} onChange={e=>{setEdited(true);setEnergy(e.target.value);}}/>
         <small>{measured>=0.5?<>Pré-rempli avec les {format(measured,0)} kWh mesurés en heures de pointe sur la période. Ramenez-le à la part réellement déplaçable.</>:'Aucune énergie mesurée en heures de pointe : valeur d’exemple de 500 kWh.'}
           {edited&&energy!==suggested&&<button type="button" className="inline-reset" onClick={()=>{setEdited(false);setEnergy(suggested);}}><RotateCcw size={11}/>Rétablir la mesure</button>}</small></label>
       <label>Depuis<select value={from} onChange={e=>setFrom(e.target.value)}>{['HP','HPL','HC'].map(c=><option key={c} value={c}>{periodName[c]}</option>)}</select></label>
       <label>Vers<select value={to} onChange={e=>setTo(e.target.value)}>{['HC','HPL','HP'].map(c=><option key={c} value={c}>{periodName[c]}</option>)}</select></label>
     </div>
     <MethodNote summary="Formule">Économie = énergie déplacée × (tarif initial − tarif cible). Seule l’énergie est valorisée : la demande maximale et les primes ne changent pas dans ce calcul.</MethodNote>
     {error?<p className="form-error" role="alert">{error}</p>:<p className="auto-note"><ArrowRight size={13}/>Résultat recalculé à chaque saisie.</p>}
   </section>
   <section className={'saving-card'+(simulation.busy?' is-busy':'')} aria-live="polite"><span className="eyebrow">POTENTIEL ESTIMÉ</span><div className="saving-amount">{result?format(result.savings_total_mad,2):'—'}<small>MAD</small></div><h3>{result?Number(result.savings_total_mad)>=0?'d’économie sur l’énergie':'de surcoût sur l’énergie':'À vous de simuler.'}</h3><p>{result?.scope??'Renseignez une énergie et les plages tarifaires pour explorer un premier scénario.'}</p><span className="badge">{tariff?.synthetic?'Tarifs fictifs de démonstration':'Tarifs configurés'} · v{tariff?.id}</span></section>
 </div>;
}

/* ---------- Reactive compensation ---------- */
function PowerTriangle({p,pf0,qc}:{p:number;pf0:number;qc:number}){
 const q0=p*Math.tan(Math.acos(pf0)),q1=Math.max(0,q0-qc);
 if(!(p>0)||!Number.isFinite(q0))return null;
 const k=Math.min(196/p,116/Math.max(q0,1e-9)),ox=28,oy=142,px=ox+p*k,y0=oy-q0*k,y1=oy-q1*k;
 return <svg className="power-triangle" viewBox="0 0 270 172" role="img" aria-label={`Triangle des puissances : Q passe de ${format(q0,1)} à ${format(q1,1)} kvar pour ${format(p,1)} kW`}>
   <line x1={ox} y1={oy} x2={px} y2={y0} stroke="#d39b57" strokeWidth="2" strokeDasharray="6 4"/>
   <line x1={ox} y1={oy} x2={px} y2={y1} stroke="#155e46" strokeWidth="2.6"/>
   <line x1={ox} y1={oy} x2={px} y2={oy} stroke="#33473c" strokeWidth="2.6"/>
   <line x1={px} y1={oy} x2={px} y2={y0} stroke="#d39b57" strokeWidth="2"/>
   <line x1={px} y1={oy} x2={px} y2={y1} stroke="#155e46" strokeWidth="4"/>
   {qc>0&&<><line x1={px+12} y1={y0} x2={px+12} y2={y1} stroke="#b4543a" strokeWidth="1.6"/>
     <line x1={px+8} y1={y0} x2={px+16} y2={y0} stroke="#b4543a"/><line x1={px+8} y1={y1} x2={px+16} y2={y1} stroke="#b4543a"/>
     <text x={px+20} y={(y0+y1)/2+4} className="triangle-label qc">Qc</text></>}
   <text x={(ox+px)/2} y={oy+18} textAnchor="middle" className="triangle-label">P = {format(p,1)} kW</text>
   <text x={(ox+px)/2-18} y={(oy+y0)/2-8} textAnchor="middle" className="triangle-label before">S avant</text>
   <text x={(ox+px)/2+14} y={(oy+y1)/2+18} textAnchor="middle" className="triangle-label after">S après</text>
 </svg>;
}

function CompensationTool({report,premium}:{report:Report;premium:number|null}){
 const peak=num(report.demand_analysis?.peak_10min_kw),average=num(report.average_kw);
 const suggestedP=peak??average;
 const insight=report.audit_insights?.find(item=>item.id==='low_pf');
 const initialSuggestion=pfInput(report.tariff_simulation?.equivalent_pf);
 const [p,setP]=useState(suggestedP===null?'100':String(Math.round(suggestedP*10)/10));
 const [pf0,setPf0]=useState(initialSuggestion);
 const [pf1,setPf1]=useState(String(Math.max(0.95,Number(initialSuggestion))));
 const [capex,setCapex]=useState('300');
 const [savings,setSavings]=useState(()=>{const v=num(insight?.estimated_annual_savings_mad);return v===null?'':String(Math.round(v));});
 let invalid='';
 if(!inRange(p,0,100000))invalid='La puissance active doit être comprise entre 0 et 100 000 kW.';
 else if(!inRange(pf0,0,1,true)||!inRange(pf1,0,1,true))invalid='Les facteurs de puissance doivent être compris entre 0 et 1.';
 else if(Number(pf1)<Number(pf0))invalid='Le facteur de puissance cible doit atteindre au moins la valeur initiale.';
 else if(capex.trim()&&!inRange(capex,0,1e9))invalid='Le coût unitaire doit être positif.';
 else if(savings.trim()&&!inRange(savings,0,1e12))invalid='L’économie annuelle doit être positive.';
 const {result,error,busy,previous}=useSimulation<CompensationResult>('/optimize/compensation',invalid?null:{
   p_kw:Number(p),initial_pf:Number(pf0),target_pf:Number(pf1),capex_mad_per_kvar:blankOr(capex),annual_savings_mad:blankOr(savings)});
 const shown=result??(busy?previous:null);
 const before=num(shown?.s_before_kva),after=num(shown?.s_after_kva),reduction=before&&after!==null?(before-after)/before*100:null;
 const deltaS=before!==null&&after!==null?before-after:null;
 const premiumSavings=premium!==null&&deltaS!==null&&deltaS>0?Math.round(deltaS*premium):null;
 const payback=num(shown?.payback_years);
 return <section className="card tool-card" aria-labelledby="compensation-title">
   <div className="card-head"><div><p className="eyebrow">BATTERIE DE CONDENSATEURS · DIMENSIONNEMENT THÉORIQUE</p><h2 id="compensation-title">Compensation réactive Q<sub>c</sub> théorique</h2></div><Pill tone="amber">Indicatif</Pill></div>
   <div className="tool-layout">
     <div className="tool-inputs form-grid">
       <label>Puissance active P (kW)<input type="number" min="0" max="100000" step="0.1" value={p} onChange={e=>setP(e.target.value)}/>
         <small>{peak!==null?'Pré-rempli avec le pic glissant 10 min de la période.':average!==null?'Pré-rempli avec la puissance moyenne de la période.':'Valeur d’exemple : aucune puissance mesurée.'}</small></label>
       <div className="input-pair">
         <label>PF initial<input type="number" min="0.01" max="1" step="0.001" value={pf0} onChange={e=>setPf0(e.target.value)}/></label>
         <label>PF cible<input type="number" min="0.01" max="1" step="0.01" value={pf1} onChange={e=>setPf1(e.target.value)}/></label>
       </div>
       <small className="field-hint">{num(report.tariff_simulation?.equivalent_pf)!==null?'PF initial : PF équivalent de la période ('+(report.tariff_simulation?.pf_basis==='metered_kvarh'?'kVARh mesurés':'estimation P/Q')+'). Cible usuelle 0,95, avec marge sur le seuil contractuel.':'PF équivalent indisponible : valeur d’exemple.'}</small>
       <div className="input-pair">
         <label>Coût installé (MAD/kvar)<input type="number" min="0" step="1" value={capex} onChange={e=>setCapex(e.target.value)}/></label>
         <label>Économie annuelle (MAD/an)<input type="number" min="0" step="1" placeholder="À renseigner" value={savings} onChange={e=>setSavings(e.target.value)}/></label>
       </div>
       <small className="field-hint">300 MAD/kvar est une valeur d’exemple à remplacer par un devis. L’économie annuelle couvre les pénalités évitées ou la baisse de puissance souscrite{insight&&num(insight.estimated_annual_savings_mad)!==null?' ; pré-remplie avec la pénalité PF simulée annualisée':''}.</small>
       {premiumSavings!==null&&String(premiumSavings)!==savings&&<button type="button" className="suggestion" title="Baisse de puissance souscrite permise par la compensation, valorisée à la prime de l’outil « puissance souscrite »" onClick={()=>setSavings(String(premiumSavings))}>
         <BatteryCharging size={14}/>Utiliser ΔS × prime : {format(deltaS,1)} kVA × {format(premium,0)} MAD ≈ {format(premiumSavings,0)} MAD/an</button>}
     </div>
     <div className={'tool-results'+(busy?' is-busy':'')} aria-live="polite">
       {invalid||error?<p className="form-error" role="alert">{invalid||error}</p>:!shown?<p className="muted">Calcul en cours…</p>:<>
         <div className="result-hero"><small>Puissance réactive à installer</small><strong>{format(shown.qc_kvar,1)}<span> kvar</span></strong>
           <p>{shown.qc_kvar>0?`Pour passer de cos φ = ${format(Number(pf0),3)} à ${format(Number(pf1),2)}.`:'Le PF initial atteint déjà la cible : aucune compensation nécessaire.'}</p></div>
         <div className="result-grid">
           <Metric label="Puissance apparente (kVA)" value={<>{format(before,1)} → {format(after,1)}</>} detail={reduction!==null&&reduction>0?`−${format(reduction,1)} % de kVA et de courant appelé`:'Inchangée'} tone={reduction&&reduction>0?'green':undefined}/>
           <Metric label="Investissement estimé" value={shown.capex_mad==null?'—':format(num(shown.capex_mad),0)} unit={shown.capex_mad==null?undefined:'MAD'} detail="Qc × coût installé"/>
           <Metric label="Retour simple" value={payback===null?'—':format(payback,1)} unit={payback===null?undefined:payback<2?'an':'ans'} detail={payback===null?'Renseignez une économie annuelle positive.':'Investissement ÷ économie annuelle'} tone={payback!==null?payback<=3?'green':'amber':undefined}/>
         </div>
         <PowerTriangle p={Number(p)} pf0={Number(pf0)} qc={shown.qc_kvar}/>
       </>}
     </div>
   </div>
   <Notice warning>{shown?.note??'Estimation théorique à partir du facteur de déplacement.'} Le dimensionnement réel exige une mesure du facteur de déplacement, des harmoniques et une étude de résonance.</Notice>
 </section>;
}

/* ---------- Subscribed power ---------- */
function SubscribedPowerTool({report,tariff,premium,setPremium,tariffPremium}:{report:Report;tariff:Tariff|null;premium:string;setPremium:(v:string)=>void;tariffPremium:string|null}){
 const suggestedPeak=num(report.demand_analysis?.peak_10min_kva);
 const [peak,setPeak]=useState(suggestedPeak===null?'':String(Math.round(suggestedPeak*10)/10));
 let invalid='';
 if(!inRange(peak,0,100000,true))invalid='Renseignez une pointe apparente positive (kVA).';
 else if(premium.trim()===''&&tariffPremium===null)invalid='Renseignez la prime annuelle de votre contrat (MAD/kVA/an).';
 else if(premium.trim()!==''&&!inRange(premium,0,100000))invalid='La prime annuelle doit être comprise entre 0 et 100 000 MAD/kVA/an.';
 const usesTariff=tariffPremium!==null&&(premium.trim()===''||Number(premium)===Number(tariffPremium));
 const {result,error,busy,previous}=useSimulation<SubscribedPowerResult>('/optimize/subscribed-power',invalid?null:
   usesTariff?{peak_kva:peak}:{peak_kva:peak,annual_kva_premium:premium.trim()});
 const shown=result??(busy?previous:null);
 const current=num(tariff?.subscribed_kva);
 const optimal=num(shown?.optimal_kva);
 const points=shown?.curve.map(p=>({kva:num(p.subscribed_kva)??0,total:num(p.total_monthly_mad)??0}))??[];
 const best=optimal===null||!points.length?null:points.reduce((a,b)=>Math.abs(b.kva-optimal)<Math.abs(a.kva-optimal)?b:a);
 const now=current===null||!points.length?null:points.reduce((a,b)=>Math.abs(b.kva-current)<Math.abs(a.kva-current)?b:a);
 const monthlyGain=best&&now?now.total-best.total:null;
 const basis=shown?.amount_basis==='supplied_premium'?'selon la prime saisie':shown?.amount_basis??'';
 return <section className="card tool-card" aria-labelledby="subscribed-title">
   <div className="card-head"><div><p className="eyebrow">CONTRAT MT · PRIME ET DÉPASSEMENTS</p><h2 id="subscribed-title">Optimisation manuelle de P<sub>S</sub></h2></div><Pill tone="amber">Indicatif</Pill></div>
   <div className="tool-layout">
     <div className="tool-inputs form-grid">
       <label>Pointe apparente retenue (kVA)<input type="number" min="0.1" max="100000" step="0.1" value={peak} onChange={e=>setPeak(e.target.value)}/>
         <small>{suggestedPeak!==null?'Pré-remplie avec le pic glissant 10 min de la période, en kVA.':'Pic 10 min indisponible : saisissez la pointe du contrat.'}</small></label>
       <label>Prime annuelle (MAD/kVA/an)<input type="number" min="0" max="100000" step="0.01" placeholder="Prime du contrat" value={premium} onChange={e=>setPremium(e.target.value)}/>
         <small>{tariffPremium!==null?`Prime du tarif actuel : ${format(Number(tariffPremium),2)} MAD/kVA/an.`:tariff?.synthetic?'Valeur fictive de démonstration : le tarif actuel ne comporte pas de prime.':'Aucune prime dans le tarif actuel : saisissez celle du contrat.'}</small></label>
       {shown&&<div className="result-hero compact"><small>Puissance souscrite optimale</small><strong>{format(optimal,1)}<span> kVA</span></strong>
         <p>{best?`Coût mensuel minimal ≈ ${format(best.total,2)} MAD (${basis}).`:''}</p></div>}
       {shown&&current!==null&&monthlyGain!==null&&<Metric label={`Par rapport aux ${format(current,0)} kVA souscrits`} value={monthlyGain>0.005?'≈ '+format(monthlyGain,2):'Déjà optimal'} unit={monthlyGain>0.005?'MAD/mois':undefined}
         detail={monthlyGain>0.005?`Soit ≈ ${format(monthlyGain*12,0)} MAD/an à pointe constante.`:'La puissance actuelle est proche de l’optimum.'} tone={monthlyGain>0.005?'green':undefined}/>}
     </div>
     <div className={'tool-results'+(busy?' is-busy':'')} aria-live="polite">
       {invalid||error?<p className="form-error" role="alert">{invalid||error}</p>:!shown?<p className="muted">Calcul en cours…</p>:
         <CostCurveChart curve={shown.curve} optimalKva={shown.optimal_kva} peakKva={shown.peak_kva} currentKva={current} basis={basis}/>}
     </div>
   </div>
   <Notice warning>{shown?.note??'Scénario mensuel sur une pointe supposée constante.'} Sous-souscrire expose à des dépassements dès que la pointe réelle augmente.</Notice>
 </section>;
}

/* ---------- EnPI and activity journal ---------- */
function EnpiPanel({report}:{report:Report}){
 const sec=report.production_sec;
 return <section className="card enpi-card">
   <CardTitle eyebrow="ISO 50001 · INDICATEUR DE PERFORMANCE ÉNERGÉTIQUE" title="Consommation spécifique (EnPI)" action={<span className="equipment-icon small"><Factory size={18}/></span>}/>
   {sec&&sec.available?<>
     <div className="enpi-value">{format(num(sec.energy_per_unit),num(sec.energy_per_unit)!==null&&Number(sec.energy_per_unit)<10?3:1)}<small> kWh / {sec.unit}</small></div>
     <div className="enpi-facts">
       <Metric label="Production enregistrée" value={format(num(sec.total_quantity),num(sec.total_quantity)!==null&&Number(sec.total_quantity)%1?2:0)} unit={sec.unit}/>
       <Metric label="Saisies" value={format(sec.entries_count,0)}/>
       <Metric label="Couverture énergie" value={format(num(sec.coverage_percent),1)} unit="%" tone={Number(sec.coverage_percent)>=80?'green':'amber'}/>
     </div>
     <p className="muted">{sec.basis}</p>
   </>:sec&&!sec.available?<Notice warning>{sec.reason}</Notice>:<div className="enpi-empty">
     <Gauge size={26}/>
     <p><strong>Aucune production enregistrée sur la période.</strong> {report.mode==='demo'?'En démonstration, l’indicateur reste vide : il se calcule sur les mesures réelles et le journal d’activité.':'Saisissez les quantités produites (pièces, kg, coulées…) dans le journal pour suivre les kWh par unité.'}</p>
   </div>}
   <MethodNote summary="Formule">EnPI = énergie connue de la période ÷ quantités produites aux mêmes dates civiles.</MethodNote>
 </section>;
}

function ActivityJournal({start,end,canEdit,onChanged}:{start:string;end:string;canEdit:boolean;onChanged:()=>void}){
 const [rows,setRows]=useState<Activity[]|null>(null),[error,setError]=useState(''),[readOnly,setReadOnly]=useState(''),[busy,setBusy]=useState(false);
 const [form,setForm]=useState({activity_date:end,label:'',quantity:'',unit:'pièces'});
 const load=useCallback(async()=>{
   try{const data=await api<{activities:Activity[]}>(`/activities?start_date=${start}&end_date=${end}`);setRows(data.activities);setError('');}
   catch(e){setError((e as Error).message);}
 },[start,end]);
 useEffect(()=>{setRows(null);load();},[load]);
 useEffect(()=>{setForm(f=>({...f,activity_date:end}));},[end]);
 function denied(e:unknown){
   if(e instanceof ApiError&&e.status===403){setReadOnly('Lecture seule : l’ajout et la suppression d’activités sont réservés au poste administrateur local.');return true;}
   return false;
 }
 async function add(event:FormEvent){
   event.preventDefault();setError('');
   if(!form.label.trim()||!form.unit.trim()||!inRange(form.quantity,0,1e12,true)){setError('Renseignez une date, un libellé, une quantité positive et une unité.');return;}
   setBusy(true);
   try{
     await api<Activity>('/activities',{activity_date:form.activity_date,label:form.label.trim(),quantity:Number(form.quantity),unit:form.unit.trim()});
     setForm(f=>({...f,label:'',quantity:''}));await load();onChanged();
   }catch(e){if(!denied(e))setError((e as Error).message);}finally{setBusy(false);}
 }
 async function remove(id:number){
   setBusy(true);setError('');
   try{await apiDelete(`/activities/${id}`);await load();onChanged();}
   catch(e){if(!denied(e))setError((e as Error).message);}finally{setBusy(false);}
 }
 const editable=canEdit&&!readOnly&&!isPreview;
 return <section className="card journal-card">
   <CardTitle eyebrow={`DU ${start.split('-').reverse().join('/')} AU ${end.split('-').reverse().join('/')}`} title="Journal d’activité" action={<ClipboardList size={18} className="muted"/>}/>
   {editable?<form className="journal-form" onSubmit={add}>
     <input aria-label="Date de l’activité" type="date" required value={form.activity_date} min={start} max={end} onChange={e=>setForm({...form,activity_date:e.target.value})}/>
     <input aria-label="Libellé" placeholder="Libellé (ex. coulée bronze)" maxLength={150} required value={form.label} onChange={e=>setForm({...form,label:e.target.value})}/>
     <input aria-label="Quantité" type="number" min="0" step="any" placeholder="Qté" required value={form.quantity} onChange={e=>setForm({...form,quantity:e.target.value})}/>
     <input aria-label="Unité" list="activity-units" maxLength={40} required value={form.unit} onChange={e=>setForm({...form,unit:e.target.value})}/>
     <datalist id="activity-units">{['pièces','kg','tonnes','coulées','séances de TP'].map(u=><option key={u} value={u}/>)}</datalist>
     <button className="button primary" type="submit" disabled={busy}><Plus size={15}/>Ajouter</button>
   </form>:<p className="journal-readonly"><Lock size={14}/>{readOnly||(isPreview?'Aperçu autonome : journal en lecture seule.':'Lecture seule : l’enregistrement est réservé au poste administrateur local.')}</p>}
   {error&&<p className="form-error" role="alert">{error}</p>}
   <div className="table-scroll"><table className="journal-table">
     <thead><tr><th>Date</th><th>Activité</th><th>Quantité</th>{editable&&<th><span className="sr-only">Supprimer</span></th>}</tr></thead>
     <tbody>{rows===null?<tr><td colSpan={4} className="empty-inline">Chargement…</td></tr>:rows.length===0?<tr><td colSpan={4} className="empty-inline">Aucune activité saisie sur cette période.</td></tr>:
       rows.map(row=><tr key={row.id}><td>{row.activity_date.split('-').reverse().join('/')}</td><td>{row.label}</td><td><strong>{format(num(row.quantity),Number(row.quantity)%1?2:0)}</strong> {row.unit}</td>
         {editable&&<td><button type="button" className="icon-button danger" aria-label={`Supprimer ${row.label}`} disabled={busy} onClick={()=>remove(row.id)}><Trash2 size={15}/></button></td>}</tr>)}</tbody>
   </table></div>
 </section>;
}

export default function Optimization({tariff,report,start,end,canEdit,onActivitiesChanged}:{tariff:Tariff|null;report:Report;start:string;end:string;canEdit:boolean;onActivitiesChanged:()=>void}){
 const tariffPremium=tariff?.annual_kva_premium??null;
 // Shared between the two contract tools so that ΔS × prime can feed the payback.
 const [premium,setPremium]=useState(tariffPremium??(tariff?.synthetic?'450':''));
 useEffect(()=>{setPremium(tariffPremium??(tariff?.synthetic?'450':''));},[tariff?.id,tariffPremium,tariff?.synthetic]);
 const premiumValue=inRange(premium,0,100000)?Number(premium):tariffPremium!==null?Number(tariffPremium):null;
 const [tab,setTab]=usePageTab('optimization');
 return <>
   <div className="optimization-hero"><span className="insight-icon"><Leaf size={27}/></span><div><p className="eyebrow">DIMENSIONNER, STOCKER, SUIVRE</p><h2>Le bon usage, au bon moment.</h2><p>Chaque onglet part des mesures PM5110 et PV de la période sélectionnée : contrat de puissance, stockage et décalage de charge, suivi de la performance énergétique.</p></div></div>
   <PageTabs base="optimization" label="Sections de l’optimisation" tabs={PAGE_TABS.optimization} active={tab} onChange={setTab}/>
   <TabPanel base="optimization" id="contract" active={tab}>
     <DemandContractSection start={start} end={end} mode={report.mode}/>
     <details className="manual-sims">
       <summary><Calculator size={16} aria-hidden="true"/><span><strong>Simulateurs manuels indicatifs (P<sub>S</sub> / Q<sub>c</sub>)</strong><small>Calculs « et si » à partir de valeurs saisies. La vue principale ci-dessus s’appuie sur les fenêtres de 10 min réellement mesurées par le PM5110 ; pour le cos φ mesuré, voir Supervision électrique › Qualité réseau.</small></span><ChevronDown size={16} className="method-chevron" aria-hidden="true"/></summary>
       <div className="manual-sims-body">
         <SubscribedPowerTool key={'ps-'+start+end} report={report} tariff={tariff} premium={premium} setPremium={setPremium} tariffPremium={tariffPremium}/>
         <CompensationTool key={'comp-'+start+end} report={report} premium={premiumValue}/>
       </div>
     </details>
   </TabPanel>
   <TabPanel base="optimization" id="storage" active={tab}>
     <ShiftSimulator key={'shift-'+(tariff?.id??0)} tariff={tariff} report={report}/>
     <Notice warning>Validez les horaires de production, la disponibilité des machines et l’effet sur la demande maximale avant toute décision. Aucune économie d’énergie active n’est présumée.</Notice>
     <BessSimulator start={start} end={end} mode={report.mode}/>
   </TabPanel>
   <TabPanel base="optimization" id="iso" active={tab}>
     <CusumCard start={start} end={end} mode={report.mode}/>
     <div className="two-columns enpi-columns">
       <EnpiPanel report={report}/>
       <ActivityJournal start={start} end={end} canEdit={canEdit} onChanged={onActivitiesChanged}/>
     </div>
   </TabPanel>
 </>;
}
