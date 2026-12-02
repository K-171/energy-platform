import {isPreview,previewApi,CalendarRules} from './offline';
export type Mode='demo'|'live';
/** Decimal fields arrive as JSON numbers from FastAPI and as strings in the captured preview. */
export type Num=number|string;
export type Point={timestamp:string;energy_kwh:number|null;cost_mad:number|null;power_kw:number|null;reactive_power_kvar?:number|null;apparent_power_kva?:number|null;pf:number|null};
export type HeatmapPoint={timestamp:string;energy_kwh:number|null;coverage_percent:number};
export type Tariff={id:number;created_at:string;effective_at:string;provider:string;contract:string;source:string;synthetic:boolean;rates:Record<string,string>;prices_include_vat:boolean;vat_rate:string;fixed_monthly:string;fixed_allocation:string;subscribed_kva:string|null;annual_kva_premium:string|null;exceedance_method:string;pf_method:string;pf_threshold:string;
  /** 0 = lundi … 6 = dimanche. Optional so that older captured previews still render. */
  operating_days?:number[];operating_start_minute?:number;operating_end_minute?:number;co2_kg_per_kwh?:string;
  seasons:{name:string;start:string;end:string;periods:{code:string;start_minute:number;end_minute:number}[]}[]};
export type BillLine={version_id:number;period:string;energy_kwh:number|null;rate:string|null;net:number;tax:number;total:number;vat_rate:string;prices_include_vat:boolean};
export type EnergyReconciliation={
  known_index_kwh:number;
  allocated_kwh:number;
  unallocated_kwh:number;
  long_gap_kwh:number;
  other_unallocated_kwh:number;
  indicative_cost_mad:{minimum:number;maximum:number}|null;
};
export type Severity='critical'|'warning'|'info';
export type InsightTab='optimization'|'consumption'|'electrical';
export type AuditInsight={
  id:string;severity:Severity;category:string;title:string;detail:string;
  estimated_annual_savings_mad:Num|null;basis:string;target_tab:InsightTab;
  shifted_energy_kwh?:Num|null;estimated_period_savings_mad?:Num|null;qc_kvar?:Num|null;
};
export type BaseloadAudit={
  standby_kw:Num|null;off_hours_samples:number;standby_anomalies_count:number|null;
  operating_energy_kwh:Num;off_hours_energy_kwh:Num;operating_cost_mad:Num;off_hours_cost_mad:Num;
  off_hours_share_percent:Num|null;annualized_off_hours_cost_mad:Num|null;annualization_note:string;
};
export type DemandPeak={timestamp_local:string;power_10min_kw:Num;apparent_10min_kva:Num|null;period:string|null};
export type DurationPoint={percent_time:Num;power_kw:Num|null;apparent_power_kva:Num|null};
export type DemandAnalysis={
  peak_10min_kw:Num|null;peak_10min_kva:Num|null;peak_instant_kw:Num|null;load_factor:Num|null;
  top_peaks:DemandPeak[];load_duration_curve:DurationPoint[];method:string;
};
export type PfBasis='metered_kvarh'|'indicative_pq'|null;
export type SimulationSpan={
  version_id:number;start_local:string;end_local:string;peak_10min_kva:Num|null;equivalent_pf:Num|null;
  pf_basis:PfBasis;pf_base_mad:Num;pf_penalty_mad:Num|null;exceedance_mad:Num|null;
};
export type TariffSimulation={
  equivalent_pf:Num|null;pf_basis:PfBasis;pf_penalty_mad:Num|null;exceedance_mad:Num|null;
  indicative:true;amount_basis:'HT';note:string;metered_active_kwh:Num;metered_reactive_kvarh:Num;spans:SimulationSpan[];
};
export type ProductionSec=null
  |{available:false;reason:string}
  |{available:true;energy_per_unit:Num|null;total_quantity:Num;unit:string;entries_count:number;coverage_percent:Num;basis:string};
export type DiagnosticStatus='ok'|'warning'|'critical'|null;
export type Unbalance={percent:Num|null;status:DiagnosticStatus};
export type Diagnostics={
  timestamp:string|null;synthetic:boolean;voltage_ll_unbalance:Unbalance;current_unbalance:Unbalance;
  en50160:{voltage_ln_ok:boolean|null;voltage_ll_ok:boolean|null;frequency_ok:boolean|null;instantaneous:true;note:string};
  commissioning:{measured_kw:Num|null;expected_kw:Num|null;discrepancy_percent:Num|null;reversed_ct_suspected:boolean;note:string};
};
export type Activity={id:number;activity_date:string;label:string;quantity:Num;unit:string;created_at:string};
export type CompensationResult={
  qc_kvar:number;s_before_kva:number;s_after_kva:number;theoretical:boolean;capex_mad:Num|null;
  annual_savings_mad:Num|null;payback_years:Num|null;indicative:true;note:string;
};
export type CostCurvePoint={subscribed_kva:Num;monthly_subscription_mad:Num;monthly_exceedance_mad:Num;total_monthly_mad:Num};
export type SubscribedPowerResult={
  optimal_kva:Num;peak_kva:Num;annual_kva_premium:Num;indicative:true;
  amount_basis:'HT'|'TTC'|'supplied_premium';note:string;curve:CostCurvePoint[];
};
export type Report={mode:Mode;status:string;start:string;end:string;energy_kwh:number;allocated_energy_kwh:number;unallocated_energy_kwh:number;energy_reconciliation?:EnergyReconciliation;estimated_boundary_kwh:number;periods:Record<string,number>;lines:BillLine[];net_mad:number;tax_mad:number;total_mad:number;cost_complete:boolean;coverage_percent:number;average_kw:number|null;initial_index:number|null;final_index:number|null;initial_index_at:string|null;final_index_at:string|null;gaps:number;resets:number;missing_pf:number;samples:number;series:Point[];hourly_heatmap?:HeatmapPoint[];limitations:string[];method:string;tariff_versions:Tariff[];
  // Audit fields, optional so that older captures and frozen reports degrade gracefully.
  baseload_audit?:BaseloadAudit;demand_analysis?:DemandAnalysis;tariff_simulation?:TariffSimulation;
  production_sec?:ProductionSec;co2_kg?:Num|null;co2_unattributed_kwh?:Num;co2_basis?:string;audit_insights?:AuditInsight[]};
export type Snapshot={timestamp:string;quality:string;measurements:Record<string,number|string|null>;source:{device:string;measurement_scope:string};block_status:Record<string,{status:string;age_seconds:number|null;last_read_at:string|null}>;missing_required_blocks:string[];unavailable_measurements:string[]};
export type Dashboard={minute_series?:Point[]|null;snapshot:Snapshot|null;selected:Report;diagnostics?:Diagnostics|null;today:Report|null;month:Report|null;current_period:string|null;current_tariff:Tariff|null;meta:{count:number;first:string|null;last:string|null};server_time:string};
/** Light telemetry payload of /api/live, polled between full dashboard refreshes. */
export type LiveState=Pick<Dashboard,'snapshot'|'diagnostics'|'current_period'|'server_time'>;
/** The most recent of two states, by measurement time. */
export function newestState<T extends {snapshot:Snapshot|null}>(a:T|null|undefined,b:T|null|undefined):T|null{
 if(!a?.snapshot||!b?.snapshot)return (a?.snapshot?a:b?.snapshot?b:a??b)??null;
 return Date.parse(b.snapshot.timestamp)>Date.parse(a.snapshot.timestamp)?b:a;
}
export type Method='GET'|'POST'|'DELETE';

/** Error carrying the HTTP status, so views can tell a read-only visitor (403) from a failure. */
export class ApiError extends Error{
 status:number;
 constructor(message:string,status:number){super(message);this.name='ApiError';this.status=status;}
}
const dashboards=new Map<string,Dashboard>();
const dashboardRequests=new Map<string,Promise<Dashboard>>();
let dataRevision=0;
function invalidateDashboards(){dataRevision++;dashboards.clear();dashboardRequests.clear();}
function errorMessage(detail:unknown){
 if(typeof detail==='string')return detail;
 if(Array.isArray(detail))return detail.map(item=>String(item?.msg??item).replace(/^Value error, /,'')).join(' · ');
 return JSON.stringify(detail);
}
export async function api<T>(path:string,body?:unknown,options:{method?:Method}={}):Promise<T>{
 const method:Method=options.method??(body===undefined?'GET':'POST');
 if(isPreview)return previewApi<T>(path,body,method);
 const headers:Record<string,string>=method==='GET'?{}:{'X-Local-Client':'forge-energy'};
 if(body!==undefined)headers['Content-Type']='application/json';
 const response=await fetch('/api'+path,{credentials:'same-origin',method,headers,body:body===undefined?undefined:JSON.stringify(body)});
 if(!response.ok){let msg='Le service est indisponible.';try{const error=await response.json();msg=errorMessage(error.detail);}catch{/* keep message */}throw new ApiError(msg,response.status);}
 const route=path.split('?')[0];
 // Writes that change a report invalidate every cached dashboard.
 if(method!=='GET'&&(route==='/tariffs'||route.startsWith('/activities')))invalidateDashboards();
 if(response.status===204||response.status===205||response.headers.get('content-length')==='0')return undefined as T;
 return await response.json() as T;
}
export function apiDelete(path:string):Promise<void>{return api<void>(path,undefined,{method:'DELETE'});}
export function cachedDashboard(path:string):Dashboard|undefined{
 const data=dashboards.get(path);
 if(data){dashboards.delete(path);dashboards.set(path,data);}
 return data;
}
export function loadDashboard(path:string):Promise<Dashboard>{
 const existing=dashboardRequests.get(path);
 if(existing)return existing;
 const revision=dataRevision;
 const request=api<Dashboard>(path).then(data=>{
   if(revision===dataRevision){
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
