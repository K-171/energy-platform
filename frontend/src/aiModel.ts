/* Wave 2 "Intelligence IA": payload types and pure presentation helpers (unit-tested, no imports). */

export type Tone='green'|'amber'|'critical'|'neutral';

export type Pending={available:false;status:'pending';reason:string};
export type Metrics={mae_kw:number|null;rmse_kw:number|null;r2:number|null;n:number;n_hours?:number};

export type ForecastPoint={start_utc:string;start_local:string;pv_kw:number|null;pv_phys_kw:number|null;load_kw:number|null;
 net_kw:number|null;irradiance_w_m2:number|null;temperature_c:number|null;period:string|null;hp:boolean;operating:boolean};
export type SolarSlot={rank:number;start_utc:string;end_utc:string;start_local:string;end_local:string;periods:string[];
 operating_hours:boolean;pv_kw:number;load_kw:number;pv_surplus_kw:number;pv_coverable_kwh:number;mad_saved_per_5kwh:number|null;basis:string};
export type PvModel={mode:'ridge'|'provisional_physical';status:'calibrated'|'provisional';k_eff_kwp:number;calibration_mode:string;
 n_samples:number;n_train:number;n_val:number;ridge_lambda?:number;reason?:string;clamp:string;features:string[];
 validation:{model:Metrics;physical:Metrics;basis:string};train_end_utc?:string;val_start_utc?:string};
export type LoadModel={status:'calibrated'|'provisional'|'unavailable';method:string;metrics:Metrics|null;days_history:number;
 n_hours_history:number;holdout?:string;reason?:string;reference_zero?:{mae_kw:number|null;rmse_kw:number|null}};
export type WeatherInfo={source:'open-meteo'|'cache'|'none';fetched_at:string|null;error:string|null;age_h?:number};
export type Forecast={available:true;generated_at:string;points:ForecastPoint[];pv_model:PvModel;load_model:LoadModel;
 slots:SolarSlot[];notes:string[];synthetic_tariff:boolean;missing_weather_hours:number;weather?:WeatherInfo};

export type Category='phantom_load'|'power_surge'|'power_quality_shift';
export type Severity='critical'|'warning'|'info';
export type AnomalyEvent={id:number;start_utc:string;end_utc:string;category:Category;severity:Severity;title:string;detail:string;
 metric_value:number|null;baseline_value:number|null;wasted_kwh:number|null;annualized_mad:number|null;acknowledged:boolean};
export type AnomalySummary={available?:boolean;status?:string;reason?:string;last_scan_utc?:string;events?:number;phantom_events?:number;
 surge_events?:number;pq_events?:number;estimated_annual_waste_mad?:number;total_active?:number;covered_days?:number;method?:string;
 annualization?:string;phantom?:{baseline_kw?:number;threshold_kw?:number;ceiling_kw?:number|null;rule?:string;reason?:string}};
export type Anomalies={summary:AnomalySummary;events:AnomalyEvent[]};

export type PvDay={day:string;peer_ratio_pct:number;peer_minutes:number;energy_kwh:number|null;pr:number|null};
export type PvHealth={available:boolean;status:'insufficient_history'|'normal'|'soiling_probable'|'inverter_fault'|'no_data';
 label?:string;message?:string;measured_days:number;required_days:number;days:PvDay[];method:string;source:string;
 trend:{slope_pct_per_week:number;noise_floor_pct_per_week:number|null;sigma_pct:number;baseline_ratio_pct:number;
  current_ratio_pct:number;intercept_pct:number;n_days:number}|null;
 soiling:{loss_pct:number;lost_kwh_month:number|null;rate_mad_kwh:number|null;lost_mad_month:number|null;cleaning_cost_mad:number;
  payback_months:number|null;basis:string}|null;
 faults:{start_utc:string;end_utc:string;minutes:number;deficit_pct:number;forge_kw:number;campus_avg_kw:number}[];
 instant:{at_utc:string;forge_kw:number;campus_avg_kw:number;ratio_pct:number|null;status:string}|null;cleaning_cost_mad:number;reason?:string};

export type Regime={id:number;label:string;default_label:string;custom_label:boolean;blocks:number;hours:number;time_pct:number;
 energy_kwh:number;energy_pct:number|null;cost_mad:number|null;cost_pct:number|null;
 centroid:{p_kw:number;q_kvar:number;s_kva:number;cos_phi:number|null}};
export type Regimes={available:boolean;reason?:string;status?:string;n_blocks:number;n_active:number;n_idle:number;k_active:number;
 n_clusters:number;silhouette:number|null;silhouette_sample:number;silhouette_note:string;merged_note:string|null;regimes:Regime[];
 totals:{hours:number;energy_kwh:number;cost_mad:number|null};method:string;synthetic_tariff:boolean};

export type BriefAction={priority:number;title:string;detail:string;impact_mad_year:number|null;impact_mad_batch?:number|null;source:string;
 tone?:'routine'|'caution'};
export type BriefTone='ok'|'warn'|'neutral';
export type BriefHighlight={key:string;label:string;value:string;detail:string;tone:BriefTone};
export type BriefPoint={label:string;text:string;tone?:BriefTone};
/** `highlights` / `summary_points` are absent from briefs cached before the redesign: the UI then shows `summary`. */
export type Brief={available:boolean;status?:string;reason?:string;generated_at:string;engine:string;summary:string;actions:BriefAction[];
 highlights?:BriefHighlight[];summary_points?:BriefPoint[];
 kpis:Record<string,unknown>;sources:string[];llm:{enabled:boolean;used:boolean;narrative?:string;error?:string}};

const BRIEF_TONES:readonly string[]=['ok','warn','neutral'];
export function briefTone(tone:unknown):BriefTone{return typeof tone==='string'&&BRIEF_TONES.includes(tone)?tone as BriefTone:'neutral';}
const filled=(v:unknown)=>typeof v==='string'&&v.trim()!=='';
/** Valid tiles only (older or partial payloads degrade to none rather than to broken tiles). */
export function briefHighlights(brief:Pick<Brief,'highlights'>):BriefHighlight[]{
 if(!Array.isArray(brief.highlights))return [];
 return brief.highlights.filter(h=>h&&filled(h.label)&&filled(h.value)).map(h=>({key:String(h.key??h.label),label:h.label,value:h.value,
   detail:typeof h.detail==='string'?h.detail:'',tone:briefTone(h.tone)}));
}
/** Takeaway bullets, or null when the brief predates them: the caller falls back to `summary`. */
export function briefPoints(brief:Pick<Brief,'summary_points'>):BriefPoint[]|null{
 const points=Array.isArray(brief.summary_points)?brief.summary_points.filter(p=>p&&filled(p.label)&&filled(p.text)):[];
 return points.length?points.map(p=>({label:p.label,text:p.text,tone:briefTone(p.tone)})):null;
}
/** 'caution' = verify before acting. Briefs cached before the `tone` field are recognised by their title. */
export function actionTone(action:Pick<BriefAction,'title'|'tone'>):'routine'|'caution'{
 if(action.tone==='caution'||action.tone==='routine')return action.tone;
 return /condensateurs|câblage|onduleur/i.test(action.title)?'caution':'routine';
}

export type ComponentState={ok:boolean;ms:number;error?:string};
export type AiStatus={last_run_utc:string|null;last_success_utc?:string|null;trigger?:string;duration_ms?:number;write_ms?:number;
 last_error?:string|null;components?:Record<string,ComponentState>;weather?:WeatherInfo;runs?:number;
 worker:{enabled:boolean;running:boolean;busy:boolean;interval_s:number;next_run_utc:string|null}};

export const categoryLabel:Record<Category,string>={phantom_load:'Charge fantôme',power_surge:'Pointe inhabituelle',power_quality_shift:'Dérive réactive / cos φ'};
export const componentLabel:Record<string,string>={forecast:'Prévision',anomalies:'Anomalies',pv_health:'Santé PV',regimes:'Régimes',brief:'Synthèse'};

export function severityTone(severity:Severity):Tone{return severity==='critical'?'critical':severity==='warning'?'amber':'neutral';}

export function pvStatusTone(status:PvHealth['status']):Tone{
 return status==='normal'?'green':status==='soiling_probable'?'amber':status==='inverter_fault'?'critical':'neutral';
}

/** Worker badge: never run, healthy, partial failure, or stale (no run for more than two intervals). */
export function workerState(status:AiStatus|null,now=Date.now()):{tone:Tone;label:string}{
 if(!status||!status.last_run_utc)return {tone:'neutral',label:status?.worker.enabled===false?'Moteur désactivé':'Premier calcul en attente'};
 const age=(now-new Date(status.last_run_utc).getTime())/1000;
 if(status.last_error)return {tone:'amber',label:'Calcul partiel'};
 if(age>2*(status.worker.interval_s||1800)+120)return {tone:'amber',label:'Résultats anciens'};
 return {tone:'green',label:'Modèles à jour'};
}

export function modelBadge(model:PvModel):{tone:Tone;label:string}{
 return model.mode==='ridge'?{tone:'green',label:'Ridge validé hors échantillon'}:{tone:'amber',label:'Modèle physique (provisoire)'};
}

/** Contiguous index ranges [from, to] of the points that fall in ONEE peak hours. */
export function hpBands(points:{hp:boolean}[]):{from:number;to:number}[]{
 const bands:{from:number;to:number}[]=[];
 points.forEach((p,i)=>{if(!p.hp)return;const last=bands[bands.length-1];if(last&&last.to===i-1)last.to=i;else bands.push({from:i,to:i});});
 return bands;
}

export const EVENT_LIST_CAP=6;

/** At most `cap` events unless expanded; `hidden` is how many the toggle reveals. */
export function capEvents<T>(events:T[],expanded:boolean,cap=EVENT_LIST_CAP):{shown:T[];hidden:number}{
 if(expanded||events.length<=cap)return {shown:events,hidden:0};
 return {shown:events.slice(0,cap),hidden:events.length-cap};
}

export function filterEvents(events:AnomalyEvent[],category:Category|'all',showAcknowledged:boolean){
 return events.filter(e=>(category==='all'||e.category===category)&&(showAcknowledged||!e.acknowledged));
}

/** Left offsets and widths (%) of a 100 % stacked bar; null shares count as 0. */
export function stackSegments(values:(number|null)[]):{left:number;width:number}[]{
 const total=values.reduce<number>((sum,v)=>sum+Math.max(0,v??0),0);
 let left=0;
 return values.map(v=>{const width=total>0?Math.max(0,v??0)/total*100:0;const segment={left,width};left+=width;return segment;});
}

export function historyProgress(measured:number,required:number){return Math.max(0,Math.min(100,required>0?measured/required*100:0));}

/** "17/12 13:00–15:00" from two local ISO texts (the server's Casablanca offset, never the browser's). */
export function slotWindow(startLocal:string,endLocal:string){
 const [date,time]=startLocal.split('T');const [,month,day]=date.split('-');
 return `${day}/${month} ${time.slice(0,5)}–${endLocal.split('T')[1].slice(0,5)}`;
}

/** Hour label "13 h" from a local ISO text. */
export function hourLabel(local:string){return `${Number(local.split('T')[1].slice(0,2))} h`;}

export function scaleLinear(d0:number,d1:number,r0:number,r1:number){const span=d1-d0||1;return (v:number)=>r0+(v-d0)/span*(r1-r0);}

/** SVG path that breaks on null values instead of drawing them as zero. */
export function pathOf(points:{x:number;y:number|null}[]){
 let d='',open=false;
 for(const p of points){if(p.y===null||!Number.isFinite(p.y)){open=false;continue;}d+=`${open?'L':'M'}${p.x.toFixed(1)},${p.y.toFixed(1)} `;open=true;}
 return d.trim();
}

export function niceMax(value:number){
 if(!(value>0))return 1;
 const step=10**Math.floor(Math.log10(value));
 for(const m of [1,1.5,2,2.5,3,4,5,6,8,10])if(m*step>=value)return m*step;
 return 10*step;
}
