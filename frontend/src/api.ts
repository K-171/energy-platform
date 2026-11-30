import {isPreview,previewApi,CalendarRules} from './offline';
export type Mode='demo'|'live';
export type Point={timestamp:string;energy_kwh:number|null;cost_mad:number|null;power_kw:number|null;reactive_power_kvar?:number|null;apparent_power_kva?:number|null;pf:number|null};
export type HeatmapPoint={timestamp:string;energy_kwh:number|null;coverage_percent:number};
export type Tariff={id:number;created_at:string;effective_at:string;provider:string;contract:string;source:string;synthetic:boolean;rates:Record<string,string>;prices_include_vat:boolean;vat_rate:string;fixed_monthly:string;fixed_allocation:string;subscribed_kva:string|null;annual_kva_premium:string|null;exceedance_method:string;pf_method:string;pf_threshold:string;seasons:{name:string;start:string;end:string;periods:{code:string;start_minute:number;end_minute:number}[]}[]};
export type BillLine={version_id:number;period:string;energy_kwh:number|null;rate:string|null;net:number;tax:number;total:number;vat_rate:string;prices_include_vat:boolean};
export type EnergyReconciliation={
  known_index_kwh:number;
  allocated_kwh:number;
  unallocated_kwh:number;
  long_gap_kwh:number;
  other_unallocated_kwh:number;
  indicative_cost_mad:{minimum:number;maximum:number}|null;
};
export type Report={mode:Mode;status:string;start:string;end:string;energy_kwh:number;allocated_energy_kwh:number;unallocated_energy_kwh:number;energy_reconciliation?:EnergyReconciliation;estimated_boundary_kwh:number;periods:Record<string,number>;lines:BillLine[];net_mad:number;tax_mad:number;total_mad:number;cost_complete:boolean;coverage_percent:number;average_kw:number|null;initial_index:number|null;final_index:number|null;initial_index_at:string|null;final_index_at:string|null;gaps:number;resets:number;missing_pf:number;samples:number;series:Point[];hourly_heatmap?:HeatmapPoint[];limitations:string[];method:string;tariff_versions:Tariff[]};
export type Snapshot={timestamp:string;quality:string;measurements:Record<string,number|string|null>;source:{device:string;measurement_scope:string};block_status:Record<string,{status:string;age_seconds:number|null;last_read_at:string|null}>;missing_required_blocks:string[];unavailable_measurements:string[]};
export type Dashboard={minute_series?:Point[]|null;snapshot:Snapshot|null;selected:Report;today:Report|null;month:Report|null;current_period:string|null;current_tariff:Tariff|null;meta:{count:number;first:string|null;last:string|null};server_time:string};
const dashboards=new Map<string,Dashboard>();
const dashboardRequests=new Map<string,Promise<Dashboard>>();
let tariffRevision=0;
export async function api<T>(path:string,body?:unknown):Promise<T>{
 if(isPreview)return previewApi<T>(path,body);
 const response=await fetch('/api'+path,{credentials:'same-origin',method:body===undefined?'GET':'POST',headers:body===undefined?{}:{'Content-Type':'application/json','X-Local-Client':'forge-energy'},body:body===undefined?undefined:JSON.stringify(body)});
 if(!response.ok){let msg='Le service est indisponible.';try{const error=await response.json();msg=typeof error.detail==='string'?error.detail:JSON.stringify(error.detail);}catch{/* keep message */}throw Error(msg);}
 const data=await response.json();
 if(path==='/tariffs'&&body!==undefined){tariffRevision++;dashboards.clear();dashboardRequests.clear();}
 return data;
}
export function cachedDashboard(path:string):Dashboard|undefined{
 const data=dashboards.get(path);
 if(data){dashboards.delete(path);dashboards.set(path,data);}
 return data;
}
export function loadDashboard(path:string):Promise<Dashboard>{
 const existing=dashboardRequests.get(path);
 if(existing)return existing;
 const revision=tariffRevision;
 const request=api<Dashboard>(path).then(data=>{
   if(revision===tariffRevision){
     dashboards.delete(path);
     dashboards.set(path,data);
     while(dashboards.size>24)dashboards.delete(dashboards.keys().next().value!);
   }
   return data;
 }).finally(()=>{
   if(dashboardRequests.get(path)===request)dashboardRequests.delete(path);
 });
 dashboardRequests.set(path,request);
 return request;
}
const numberFormats=new Map<number,Intl.NumberFormat>();
export function format(v:number|string|null|undefined,digits=1){
 if(v===null||v===undefined)return '-';
 let formatter=numberFormats.get(digits);
 if(!formatter){
   formatter=new Intl.NumberFormat('fr-FR',{maximumFractionDigits:digits,minimumFractionDigits:digits});
   numberFormats.set(digits,formatter);
 }
 return formatter.format(Number(v));
}
function civil(d:Date){const rules=window.__FORGE_CALENDAR__??window.__FORGE_PREVIEW__?.calendar;if(!rules)return {date:d,zone:'Africa/Casablanca'};const epoch=d.getTime();let offset=0;for(const t of rules.transitions){if(new Date(t.at).getTime()<=epoch)offset=t.offset_seconds;else break;}return {date:new Date(epoch+offset*1000),zone:'UTC'};}
export function localDate(d=new Date()){const {date,zone}=civil(d);return new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'}).format(date);}
export function dateTime(v:string|null|undefined){if(!v)return 'Indisponible';const {date,zone}=civil(new Date(v));return new Intl.DateTimeFormat('fr-FR',{timeZone:zone,dateStyle:'short',timeStyle:'short'}).format(date);}
export function localHour(v:string){const {date,zone}=civil(new Date(v));return new Intl.DateTimeFormat('fr-FR',{timeZone:zone,hour:'2-digit',minute:'2-digit'}).format(date);}
export async function loadCalendar(){const rules=await api<CalendarRules>('/calendar');window.__FORGE_CALENDAR__=rules;}
export const periodName:Record<string,string>={HC:'Heures creuses',HPL:'Heures pleines',HP:'Heures de pointe',subscription:'Puissance souscrite',other:'Charges fixes'};
export const periodColor:Record<string,string>={HC:'#246d50',HPL:'#9abf89',HP:'#e9a45e'};
