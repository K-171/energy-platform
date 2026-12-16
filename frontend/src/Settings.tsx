import {useEffect,useState} from 'react';
import {Save,ShieldCheck,Database,ChevronDown,Leaf,Clock3} from 'lucide-react';
import {isPreview} from './offline';
import {api,Tariff,dateTime,format,periodName} from './api';
import {vatPercentage,vatRate} from './tariffPresentation';
import {minutesLabel,minutesToTimeInput,operatingSummary,timeInputToMinutes,weekdayLong,weekdayShort} from './auditPresentation';

const DEFAULT_DAYS=[0,1,2,3,4],DEFAULT_START=480,DEFAULT_END=1110,DEFAULT_CO2='0.68';

/** Older captured tariffs may lack the audit fields: fill in the backend defaults. */
function withAuditDefaults(tariff:Tariff):Tariff{
 return {...structuredClone(tariff),operating_days:tariff.operating_days??DEFAULT_DAYS,operating_start_minute:tariff.operating_start_minute??DEFAULT_START,
   operating_end_minute:tariff.operating_end_minute??DEFAULT_END,co2_kg_per_kwh:tariff.co2_kg_per_kwh??DEFAULT_CO2};
}

function OperatingSchedule({form,update}:{form:Tariff;update:(key:string,value:unknown)=>void}){
 const days=form.operating_days??DEFAULT_DAYS,start=form.operating_start_minute??DEFAULT_START,end=form.operating_end_minute??DEFAULT_END;
 const toggle=(day:number)=>update('operating_days',days.includes(day)?days.filter(d=>d!==day):[...days,day].sort((a,b)=>a-b));
 const co2=Number(form.co2_kg_per_kwh);
 return <section className="card mt operating-card">
   <div className="card-head"><div><p className="eyebrow">AUDIT ÉNERGÉTIQUE · HEURE DE CASABLANCA</p><h2>Exploitation & empreinte carbone</h2></div><span className="badge green"><Clock3 size={12}/>{operatingSummary(days,start,end)}</span></div>
   <div className="operating-grid">
     <div className="form-grid">
       <div>
         <span className="field-label">Jours d’exploitation</span>
         <div className="day-pills" role="group" aria-label="Jours d’exploitation">{weekdayShort.map((label,day)=>
           <button type="button" key={label} title={weekdayLong[day]} aria-label={weekdayLong[day]} aria-pressed={days.includes(day)} className={days.includes(day)?'selected':''} onClick={()=>toggle(day)}>{label}</button>)}</div>
       </div>
       <div className="input-pair">
         <label>Début d’activité<input type="time" step={60} required value={minutesToTimeInput(start)} onChange={e=>{const v=timeInputToMinutes(e.target.value);if(v!==null)update('operating_start_minute',v);}}/></label>
         <label>Fin d’activité<input type="time" step={60} required value={minutesToTimeInput(end)} onChange={e=>{const v=timeInputToMinutes(e.target.value,true);if(v!==null)update('operating_end_minute',v);}}/></label>
       </div>
       <div className="operating-track" aria-hidden="true">
         <span style={{left:start/1440*100+'%',width:Math.max(0,end-start)/1440*100+'%'}}/>
         {[0,6,12,18,24].map(h=><small key={h} style={{left:h/24*100+'%'}}>{h} h</small>)}
       </div>
       <small className="field-hint">Une fin à 00:00 signifie minuit. En dehors de ces horaires, l’énergie est comptée comme veille hors exploitation dans l’audit du talon.</small>
     </div>
     <div className="form-grid">
       <label>Facteur d’émission du réseau<div className="input-unit"><input type="number" min="0" max="5" step="0.001" required value={form.co2_kg_per_kwh??DEFAULT_CO2} onChange={e=>update('co2_kg_per_kwh',e.target.value)}/><span>kg CO₂e/kWh</span></div>
         <small>0,68 kg CO₂e/kWh par défaut : ordre de grandeur indicatif du mix électrique marocain. Remplacez-le par le facteur officiel retenu par l’établissement (fournisseur, ONEE ou AMEE) et citez la source dans le champ « Source des tarifs ».</small></label>
       <div className="co2-example"><Leaf size={16}/><span>1 000 kWh ≈ <strong>{Number.isFinite(co2)?format(co2*1000,0):'—'} kg CO₂e</strong> avec ce facteur.</span></div>
     </div>
   </div>
 </section>;
}

export default function Settings({tariff,versions,onSaved}:{tariff:Tariff|null;versions:Tariff[];onSaved:()=>void}){
 const [form,setForm]=useState<Tariff|null>(null),[schedule,setSchedule]=useState(''),[effective,setEffective]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false),[advanced,setAdvanced]=useState(false);
 const [vatPercent,setVatPercent]=useState('');
 useEffect(()=>{if(tariff){setForm(withAuditDefaults(tariff));setVatPercent(vatPercentage(tariff.vat_rate));setSchedule(JSON.stringify(tariff.seasons,null,2));const now=new Date();now.setMinutes(now.getMinutes()-now.getTimezoneOffset());setEffective(now.toISOString().slice(0,16));}},[tariff?.id]);
 if(!form)return <div className="card">Aucune configuration tarifaire.</div>;
 const update=(key:string,value:unknown)=>setForm({...form,[key]:value});
 const days=form.operating_days??DEFAULT_DAYS,start=form.operating_start_minute??DEFAULT_START,end=form.operating_end_minute??DEFAULT_END;
 const scheduleError=!days.length?'Sélectionnez au moins un jour d’exploitation.':start>=end?`L’heure de fin (${minutesLabel(end)}) doit suivre l’heure de début (${minutesLabel(start)}).`:'';
 async function save(e:React.FormEvent){e.preventDefault();if(scheduleError){setError(scheduleError);return;}setError('');setBusy(true);try{const {id,created_at,...config}=form!;await api('/tariffs',{...config,seasons:JSON.parse(schedule),effective_at:new Date(effective).toISOString()});onSaved();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
 return <><form onSubmit={save}><div className="two-columns settings-columns"><section className="card"><div className="card-head"><div><p className="eyebrow">IDENTITÉ & TRAÇABILITÉ</p><h2>Contrat de fourniture</h2></div><span className="badge amber">v{form.id}</span></div><div className="form-grid"><label>Fournisseur<input value={form.provider} required maxLength={150} onChange={e=>update('provider',e.target.value)}/></label><label>Référence / catégorie du contrat<input value={form.contract} required maxLength={150} onChange={e=>update('contract',e.target.value)}/></label><label>Date d’effet de la nouvelle version<input type="datetime-local" value={effective} required onChange={e=>setEffective(e.target.value)}/><small>Fuseau du navigateur. Conversion en UTC à l’enregistrement.</small></label><label>Source des tarifs<textarea value={form.source} minLength={5} required rows={3} onChange={e=>update('source',e.target.value)}/></label><label className="checkbox-label"><input type="checkbox" checked={form.synthetic} onChange={e=>update('synthetic',e.target.checked)}/>Tarifs fictifs de démonstration</label></div></section><section className="card"><div className="card-head"><div><p className="eyebrow">MAD / kWh</p><h2>Prix de l’énergie</h2></div></div><div className="form-grid">{['HC','HPL','HP'].map(c=><label key={c}>{periodName[c]} ({c})<div className="input-unit"><input type="number" min="0" max="1000" step="0.0001" required value={form.rates[c]} onChange={e=>update('rates',{...form.rates,[c]:e.target.value})}/><span>MAD/kWh</span></div></label>)}<label className="checkbox-label"><input type="checkbox" checked={form.prices_include_vat} onChange={e=>update('prices_include_vat',e.target.checked)}/>Prix saisis toutes taxes comprises (TTC)</label><label>TVA applicable (%)<input type="number" min="0" max="100" step="0.01" value={vatPercent} onChange={e=>{setVatPercent(e.target.value);update('vat_rate',vatRate(e.target.value));}}/><small>0 % en démonstration : aucun taux réglementaire présumé.</small></label></div></section></div><section className="card mt"><div className="card-head"><div><p className="eyebrow">HORAIRES CIVILS · AFRICA/CASABLANCA</p><h2>Calendrier tarifaire</h2></div><button className="button secondary" type="button" onClick={()=>setAdvanced(!advanced)}>{advanced?'Masquer':'Éditer le calendrier'}<ChevronDown size={15}/></button></div>{form.seasons.map(s=><div className="season" key={s.name}><h3>{s.name}<small>{s.start} → {s.end}</small></h3><div className="schedule-track">{s.periods.map((p,i)=><div key={i} className={'schedule-block '+p.code.toLowerCase()} style={{flex:p.end_minute-p.start_minute}} title={`${p.code} : ${Math.floor(p.start_minute/60)}h${String(p.start_minute%60).padStart(2,'0')} – ${Math.floor(p.end_minute/60)}h${String(p.end_minute%60).padStart(2,'0')}`}><strong>{p.code}</strong><span>{String(Math.floor(p.start_minute/60)).padStart(2,'0')}h → {String(Math.floor(p.end_minute/60)).padStart(2,'0')}h</span></div>)}</div></div>)}{advanced&&<label className="code-label">Saisons et plages (JSON)<textarea spellCheck={false} rows={18} value={schedule} onChange={e=>setSchedule(e.target.value)}/><small>Minutes depuis minuit : 0–1440. Les saisons doivent couvrir toute l’année, et les plages toute la journée, sans chevauchement. Les horaires enregistrés sont civils; les changements de fuseau suivent Africa/Casablanca.</small></label>}</section><OperatingSchedule form={form} update={update}/><details className="card mt"><summary>Charges fixes, puissance souscrite & règles contractuelles</summary><div className="form-grid advanced-grid"><label>Autres charges mensuelles (MAD)<input type="number" min="0" step="0.01" value={form.fixed_monthly} onChange={e=>update('fixed_monthly',e.target.value)}/></label><label>Puissance souscrite (kVA)<input type="number" min="0.01" step="0.01" placeholder="Non configurée" value={form.subscribed_kva??''} onChange={e=>update('subscribed_kva',e.target.value||null)}/></label><label>Prime annuelle (MAD/kVA/an)<input type="number" min="0" step="0.01" placeholder="Non configurée" value={form.annual_kva_premium??''} onChange={e=>update('annual_kva_premium',e.target.value||null)}/></label><label>Politique d’imputation départementale<textarea rows={2} value={form.fixed_allocation} onChange={e=>update('fixed_allocation',e.target.value)}/></label><label>Règle de dépassement<select value={form.exceedance_method} onChange={e=>update('exceedance_method',e.target.value)}><option value="disabled">Désactivée</option><option value="course">Formule du cours, si contrat applicable</option></select></label><label>Règle de pénalité PF<select value={form.pf_method} onChange={e=>update('pf_method',e.target.value)}><option value="disabled">Désactivée</option><option value="course">Formule du cours, si contrat applicable</option></select></label><label>Seuil PF contractuel<input type="number" min="0.01" max="1" step="0.01" value={form.pf_threshold} onChange={e=>update('pf_threshold',e.target.value)}/></label></div><p className="muted">La prime annuelle est répartie sur 12 mois; les charges sont proratisées à la durée civile de chaque mois. Vérifiez cette méthode dans le contrat. Les dépassements et pénalités restent des simulations indicatives, jamais ajoutées au total calculé.</p></details>{(error||scheduleError)&&<div className="error-banner" role="alert">{error||scheduleError}</div>}<div className="save-row"><p><ShieldCheck size={16}/>Chaque enregistrement crée une version. Les versions précédentes restent conservées.</p><button className="button primary" disabled={busy||isPreview||!!scheduleError} type="submit"><Save size={16}/>{busy?'Enregistrement…':'Enregistrer une nouvelle version'}</button></div></form><section className="card mt"><div className="card-head"><h2>Historique des versions</h2></div><div className="table-scroll"><table><thead><tr><th>Version</th><th>Date d’effet · Casablanca</th><th>HC</th><th>HPL</th><th>HP</th><th>Exploitation</th><th>CO₂e</th><th>Statut</th></tr></thead><tbody>{[...versions].reverse().map(v=><tr key={v.id}><td>v{v.id}</td><td>{dateTime(v.effective_at)}</td>{['HC','HPL','HP'].map(c=><td key={c}>{format(v.rates[c],4)}</td>)}<td>{operatingSummary(v.operating_days,v.operating_start_minute,v.operating_end_minute)}</td><td>{v.co2_kg_per_kwh==null?'—':format(v.co2_kg_per_kwh,3)}</td><td><span className={'badge '+(v.synthetic?'amber':'green')}>{v.synthetic?'Démonstration':'Déclaré par utilisateur'}</span></td></tr>)}</tbody></table></div></section></>;
}

/** Always visible above the settings tabs: the initial tariffs are fictitious. */
export function TariffWarning(){
 return <div className="notice warning"><ShieldCheck size={18}/><span>La facture ou le contrat ENSAM doit déterminer les vrais tarifs. Les montants et horaires initiaux sont fictifs. Une configuration saisie reste une estimation jusqu’à vérification.</span></div>;
}

export function BackupCard(){
 return <section className="card mt backup-card"><span className="equipment-icon"><Database size={24}/></span><div><h2>Sauvegarder votre travail</h2><p>Copie SQLite cohérente : mesures, versions tarifaires et factures figées. La clé locale est exclue.</p></div>{isPreview?<span className="muted">Disponible avec le serveur local</span>:<a className="button secondary" href="/api/backup">Télécharger une sauvegarde</a>}</section>;
}
