// The portable HTML is a clearly labelled, captured preview of real backend
// calculations. The full application always uses the HTTP API instead.
export type CalendarRules={tzdata_version:string;transitions:{at:string;offset_seconds:number}[]};
declare global{interface Window{__FORGE_PREVIEW__?:{reports:Record<string,unknown>;calendar:CalendarRules;today:string;pdfs:Record<string,string>};__FORGE_CALENDAR__?:CalendarRules}}
export const isPreview=Boolean(window.__FORGE_PREVIEW__);
export async function previewApi<T>(path:string,body?:unknown):Promise<T>{
 const p=window.__FORGE_PREVIEW__!;
 const [route,search]=path.split('?'),q=new URLSearchParams(search),key=(q.get('start_date')??p.today)+':'+(q.get('end_date')??p.today);
 if(route==='/session')return {authenticated:false} as T;
 if(route==='/calendar')return p.calendar as T;
 if(route==='/dashboard'){
   const report=p.reports[key] as Record<string,unknown>|undefined;
   if(!report)throw Error('Aperçu autonome : utilisez Aujourd’hui, 7 jours, Ce mois ou 60 jours. Les dates libres nécessitent le serveur.');
   return (q.get('mode')==='live'?{...report,snapshot:null}:report) as T;
 }
 if(route==='/invoices')return {id:'FE-APERÇU',url:'data:application/pdf;base64,'+p.pdfs[key]} as T;
 if(route==='/optimize/shift'){
   const v=body as {energy_kwh:string;from_period:string;to_period:string},rates:Record<string,number>={HC:80,HPL:120,HP:160};
   const energy=Number(v.energy_kwh);
   if(!Number.isFinite(energy)||energy<0||energy>1000000)throw Error('Énergie hors limites.');
   const amount=Math.round(energy*(rates[v.from_period]-rates[v.to_period]))/100;
   return {savings_total_mad:amount,savings_net_mad:amount,scope:'Aperçu : tarifs fictifs initiaux, charges d’énergie uniquement.'} as T;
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
