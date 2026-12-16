/* Wave 3 "Eau & fuites": payload types and pure presentation helpers (unit-tested, no imports). */

export type Tone='green'|'amber'|'critical'|'neutral';
export type WaterStatus='live'|'stale'|'offline'|'disabled';
export type WatchdogStatus='ok'|'watching'|'leak'|'burst'|'no_data';

export type LeakEpisode={kind:'night_leak'|'burst';label:string;start_utc:string;end_utc:string;minutes:number;
  median_flow_l_min:number;peak_flow_l_min:number;rate_l_h:number;volume_l:number;projected_m3_month:number;projected_mad_month:number};
export type Watchdog={status:WatchdogStatus;label:string;active:boolean;night_leak:LeakEpisode|null;burst:LeakEpisode|null;
  closed_hours_now:boolean;running_minutes:{night_leak:number;burst:number};rules:{night:string;burst:string;projection:string}};
export type WaterSource={host:string;port:number;topic:string;parse_mode:'array_index'|'json_keys';array_index:number;
  json_keys:string[];channel:string;label:string};
export type WaterLive={status:WaterStatus;status_label:string;configured?:boolean;connected:boolean;collector_running:boolean;
  flow_l_min:number|null;campus_total_l_min:number|null;forge_share_pct:number|null;last_flow_l_min:number|null;
  last_rx_utc:string|null;age_s:number|null;messages:number;parse_errors:number;rows_written:number;reconnects:number;
  last_error:string|null;last_write_ms:number|null;today_volume_l:number;today_volume_m3:number;today_cost_mad:number;
  tariff_mad_per_m3:number;tariff_note:string;leak_watchdog:Watchdog;collection_started_utc:string|null;source:WaterSource;server_time:string};
export type WaterPoint={timestamp:string;volume_l:number;volume_m3:number;peak_flow_l_min:number;mean_flow_l_min:number|null;
  minutes:number;cost_mad:number;leak:boolean};
export type WaterNight={night:string;mnf_l_min:number;hour_local:string;hour_utc:string;above_threshold:boolean};
export type WaterHistory={days:number;start_utc:string;end_utc:string;resolution:'hour'|'day';series:WaterPoint[];
  nights:WaterNight[];episodes:LeakEpisode[];collection_started_utc:string|null;volume_l:number;volume_m3:number;cost_mad:number;
  peak_flow_l_min:number|null;peak_at_utc:string|null;mnf_l_min:number|null;measured_minutes:number;mnf_basis:string;
  tariff_mad_per_m3:number;tariff_note:string};
export type WaterSettings={enabled:boolean;host:string;port:number;topic:string;parse_mode:'array_index'|'json_keys';
  array_index:number;json_keys:string[];water_tariff_mad_per_m3:number;night_leak_threshold_l_min:number;
  night_leak_min_minutes:number;burst_threshold_l_min:number;burst_min_minutes:number};

export const WATER_PERIODS=[[1,'24 h'],[7,'7 j'],[30,'30 j']] as const;
export const WATER_STEP_LABEL={hour:'Pas : 1 h',day:'Pas : 1 jour'} as const;
/** Bucket of /api/water/history: the resolution the server returned for THIS period wins; until it answers, the
 *  server's own rule (hourly up to 7 days, daily beyond), so the label never shows the previous period's step. */
export function waterStep(days:number,history?:{days:number;resolution:'hour'|'day'}|null):'hour'|'day'{
 return history&&history.days===days?history.resolution:days<=7?'hour':'day';
}
export const WATER_COLOR='#2f7fa3';
export const LEAK_COLOR='#c4583c';

export function watchdogTone(status:WatchdogStatus|undefined):Tone{
 if(status==='ok')return 'green';
 if(status==='watching')return 'amber';
 if(status==='leak'||status==='burst')return 'critical';
 return 'neutral';
}

export function streamTone(status:WaterStatus|undefined):Tone{
 return status==='live'?'green':status==='stale'?'amber':status==='offline'?'critical':'neutral';
}

/** "45 min", "1 h 05", "26 h 00". */
export function durationText(minutes:number){
 if(minutes<60)return `${Math.round(minutes)} min`;
 const h=Math.floor(minutes/60),m=Math.round(minutes-h*60);
 return `${h} h ${String(m).padStart(2,'0')}`;
}

/** Volumes in litres below 1 m³, in m³ above (French decimal comma is applied by the caller's formatter). */
export function volumeParts(litres:number|null|undefined):{value:number|null;unit:'L'|'m³';digits:number}{
 if(litres==null||!Number.isFinite(litres))return {value:null,unit:'L',digits:0};
 return litres>=1000?{value:litres/1000,unit:'m³',digits:2}:{value:litres,unit:'L',digits:litres<10?1:0};
}

/** A round axis maximum (1, 2, 2.5, 5 × 10^k) at or above the largest value. */
export function niceMax(value:number){
 if(!(value>0))return 1;
 const exponent=Math.pow(10,Math.floor(Math.log10(value)));
 for(const step of [1,2,2.5,5,10]){if(step*exponent>=value-1e-9)return step*exponent;}
 return 10*exponent;
}

export type WaterMetric='flow'|'volume';
export type Bar={x:number;width:number;y:number;height:number;value:number|null;leak:boolean;index:number};

/** Bar geometry of the history chart: missing hours stay gaps (never drawn as zero). */
export function chartBars(series:WaterPoint[],metric:WaterMetric,width:number,height:number,max?:number):{bars:Bar[];max:number}{
 const values=series.map(p=>metric==='flow'?p.mean_flow_l_min:p.volume_l);
 const top=max??niceMax(Math.max(0,...values.filter((v):v is number=>v!=null)));
 const slot=series.length?width/series.length:0;
 const gap=Math.min(4,slot*0.25);
 const bars=series.map((p,i)=>{
   const value=values[i];
   const h=value==null?0:Math.max(value>0?1:0,value/top*height);
   return {x:i*slot+gap/2,width:Math.max(0.5,slot-gap),y:height-h,height:h,value,leak:p.leak,index:i};
 });
 return {bars,max:top};
}

/** "Collecte démarrée le …" notice: shown while the first measurement is newer than the window start. */
export function collectionNotice(startedUtc:string|null|undefined,windowStartUtc:string|null|undefined):boolean{
 if(!startedUtc)return true;
 if(!windowStartUtc)return false;
 return Date.parse(startedUtc)>Date.parse(windowStartUtc)+3600_000;
}

/** Forge share of the campus flow, bounded to [0, 100]; null when the campus total is unknown or zero. */
export function sharePct(flow:number|null|undefined,campus:number|null|undefined){
 if(flow==null||campus==null||!(campus>0))return null;
 return Math.max(0,Math.min(100,flow/campus*100));
}

export function channelText(source:Pick<WaterSource,'parse_mode'|'array_index'|'json_keys'|'topic'>){
 return source.parse_mode==='array_index'?`${source.topic}[${source.array_index}]`:`${source.topic} · ${source.json_keys.join(' + ')}`;
}

/** Comma-separated JSON keys typed in the settings form, trimmed and de-duplicated. */
export function parseKeys(text:string){
 return [...new Set(text.split(/[,;\s]+/).map(k=>k.trim()).filter(Boolean))];
}
