// The portable HTML is a clearly labelled, captured preview of real backend
// calculations. The full application always uses the HTTP API instead.
export type CalendarRules={tzdata_version:string;transitions:{at:string;offset_seconds:number}[]};
declare global{interface Window{__FORGE_PREVIEW__?:{reports:Record<string,unknown>;calendar:CalendarRules;today:string;pdfs:Record<string,string>};__FORGE_CALENDAR__?:CalendarRules}}
export const isPreview=Boolean(window.__FORGE_PREVIEW__);
const READ_ONLY='Aperçu autonome : le journal d’activité est en lecture seule. Lancez Start-Platform.cmd pour enregistrer des activités.';
const money=(value:number)=>Math.round(value*100)/100;
/** Optional numeric input: blank or absent means "not supplied", never zero. */
function optional(value:unknown,label:string,max=Number.MAX_VALUE){
 if(value===null||value===undefined||String(value).trim()==='')return null;
 const number=Number(value);
 if(!Number.isFinite(number)||number<0||number>max)throw Error(label+' hors limites.');
 return number;
}
function previewTariff(p:NonNullable<Window['__FORGE_PREVIEW__']>){
 for(const report of Object.values(p.reports)){
   const tariff=(report as {current_tariff?:{annual_kva_premium?:string|null;subscribed_kva?:string|null;prices_include_vat?:boolean}|null}).current_tariff;
   if(tariff)return tariff;
 }
 return null;
}
export async function previewApi<T>(path:string,body?:unknown,method:'GET'|'POST'|'DELETE'=body===undefined?'GET':'POST'):Promise<T>{
 const p=window.__FORGE_PREVIEW__!;
 const [route,search]=path.split('?'),q=new URLSearchParams(search),key=(q.get('start_date')??p.today)+':'+(q.get('end_date')??p.today);
 if(route==='/session')return {authenticated:false} as T;
 if(route==='/calendar')return p.calendar as T;
 if(route==='/dashboard'){
   const report=p.reports[key] as Record<string,unknown>|undefined;
   if(!report)throw Error('Aperçu autonome : utilisez Aujourd’hui, 7 jours, Ce mois ou 60 jours. Les dates libres nécessitent le serveur.');
   return (q.get('mode')==='live'?{...report,snapshot:null,diagnostics:null}:report) as T;
 }
 if(route==='/invoices')return {id:'FE-APERÇU',url:'data:application/pdf;base64,'+p.pdfs[key]} as T;
 if(route==='/activities'&&method==='GET')return {activities:[]} as T;
 if(route==='/activities'||route.startsWith('/activities/'))throw Error(READ_ONLY);
 if(route==='/optimize/shift'){
   const v=body as {energy_kwh:string;from_period:string;to_period:string},rates:Record<string,number>={HC:80,HPL:120,HP:160};
   const energy=Number(v.energy_kwh);
   if(!Number.isFinite(energy)||energy<0||energy>1000000)throw Error('Énergie hors limites.');
   const amount=Math.round(energy*(rates[v.from_period]-rates[v.to_period]))/100;
   return {savings_total_mad:amount,savings_net_mad:amount,scope:'Aperçu : tarifs fictifs initiaux, charges d’énergie uniquement.'} as T;
 }
 if(route==='/optimize/compensation'){
   // Same formulas as engine.compensation and engine.payback.
   const v=body as {p_kw:unknown;initial_pf:unknown;target_pf?:unknown;capex_mad_per_kvar?:unknown;annual_savings_mad?:unknown};
   const power=Number(v.p_kw),initial=Number(v.initial_pf),target=v.target_pf==null?0.92:Number(v.target_pf);
   if(!(power>=0&&power<=100000)||!(initial>0&&initial<=1)||!(target>0&&target<=1))
     throw Error('Les paramètres électriques sont hors limites.');
   if(target<initial)throw Error('Le facteur de puissance cible doit atteindre au moins la valeur initiale.');
   const tangent=(pf:number)=>Math.tan(Math.acos(pf));
   const qc=power*(tangent(initial)-tangent(target)),q0=power*tangent(initial);
   const rate=optional(v.capex_mad_per_kvar,'Coût unitaire'),savings=optional(v.annual_savings_mad,'Économie annuelle');
   const capex=rate===null?null:qc*rate;
   return {qc_kvar:qc,s_before_kva:power/initial,s_after_kva:Math.hypot(power,q0-qc),theoretical:true,
     capex_mad:capex===null?null:money(capex),annual_savings_mad:savings,
     payback_years:capex!==null&&savings!==null&&savings>0?capex/savings:null,indicative:true,
     note:'Aperçu : estimation théorique à partir du facteur de déplacement. Vérifier les harmoniques et la résonance avant dimensionnement. Le retour simple repose sur l’économie annuelle saisie.'} as T;
 }
 if(route==='/optimize/subscribed-power'){
   // Same formula as engine.subscribed_power_curve with the course exceedance rule.
   const v=body as {peak_kva:unknown;annual_kva_premium?:unknown};
   const peak=Number(v.peak_kva);
   if(!(peak>0&&peak<=100000))throw Error('La pointe apparente doit être comprise entre 0 et 100 000 kVA.');
   const tariff=previewTariff(p);
   let premium=optional(v.annual_kva_premium,'Prime annuelle',100000);
   let basis:'HT'|'TTC'|'supplied_premium'='supplied_premium';
   if(premium===null){
     if(tariff?.annual_kva_premium==null)throw Error('Renseignez une prime annuelle en MAD par kVA et par an.');
     premium=Number(tariff.annual_kva_premium);
     basis=tariff.prices_include_vat?'TTC':'HT';
   }
   const candidates=new Set<number>();
   for(let percent=50;percent<=150;percent+=5)candidates.add(peak*percent/100);
   if(tariff?.subscribed_kva!=null)candidates.add(Number(tariff.subscribed_kva));
   const curve=[...candidates].sort((a,b)=>a-b).map(kva=>{
     const subscription=money(premium!/12*kva),exceedance=money(1.5*premium!/12*Math.max(0,peak-kva));
     return {subscribed_kva:kva,monthly_subscription_mad:subscription,monthly_exceedance_mad:exceedance,total_monthly_mad:money(subscription+exceedance)};
   });
   const optimal=curve.reduce((best,point)=>point.total_monthly_mad<best.total_monthly_mad||
     (point.total_monthly_mad===best.total_monthly_mad&&Math.abs(point.subscribed_kva-peak)<Math.abs(best.subscribed_kva-peak))?point:best);
   return {curve,optimal_kva:optimal.subscribed_kva,peak_kva:peak,annual_kva_premium:premium,indicative:true,amount_basis:basis,
     note:'Aperçu : scénario mensuel sur une pointe supposée constante. Vérifier les conditions du contrat avant de modifier la puissance souscrite.'} as T;
 }
 if(route==='/compare'){
   const v = body as {baseline_kwh:string;after_kwh:string;equivalent_conditions:boolean;
                     baseline_production?:string|null;after_production?:string|null};
   let reference = Number(v.baseline_kwh);
   const after = Number(v.after_kwh);
   if (!String(v.baseline_kwh ?? '').trim() || !String(v.after_kwh ?? '').trim() || !Number.isFinite(reference) ||
       !Number.isFinite(after) || reference <= 0 || after < 0)
     throw Error('La consommation de référence doit être positive et les deux consommations doivent être valides.');
   if (!v.equivalent_conditions) {
     const beforeProduction = Number(v.baseline_production);
     const afterProduction = Number(v.after_production);
     if (v.baseline_production == null || v.after_production == null)
       return {available:false,reason:'Renseignez les deux volumes de production pour comparer les consommations.'} as T;
     if (!Number.isFinite(beforeProduction) || !Number.isFinite(afterProduction) ||
         beforeProduction <= 0 || afterProduction <= 0)
       throw Error('Les deux volumes de production doivent être strictement positifs.');
     reference *= afterProduction / beforeProduction;
     if (!Number.isFinite(reference) || reference <= 0) throw Error('Les valeurs saisies sont hors limites.');
   }
   const delta = reference - after;
   return {available:true,energy_kwh:delta,percent:100*delta/reference} as T;
 }
 throw Error('Cette action nécessite le serveur local. Lancez Start-Platform.cmd pour enregistrer des tarifs ou accéder à la base.');
}
