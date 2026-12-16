/* Wave 3 "Centre d'alertes": payload types and pure presentation helpers (unit-tested, no imports). */

export type AlertDomain='water'|'ai'|'pv'|'system';
export type AlertSeverity='critical'|'warning'|'info';
export type AlertPage='water'|'ai'|'solar'|'electrical';
export type AlertItem={fingerprint:string;domain:AlertDomain;severity:AlertSeverity;title:string;detail:string;
  started_at:string|null;page:AlertPage;acknowledged:boolean;acknowledged_at?:string;ai_anomaly_id?:number;
  detected_at?:string;metric_value?:number|null;unit?:string};
export type Dispatch={id:number;sent_at:string;fingerprint:string;channel:'telegram'|'webhook';severity:AlertSeverity;
  title:string;ok:boolean;detail:string|null};
export type DispatcherStatus={enabled:boolean;running:boolean;env_enabled:boolean;channels:string[];
  min_severity:'critical'|'warning';cooldown_minutes:number;last_dispatch:Dispatch|null;
  last_pass:{at:string;sent:number;failed:number;skipped_cooldown:number;resolved:number}|null;last_error:string|null};
export type AlertsFeed={active_count:number;critical_count:number;warning_count:number;info_count:number;
  by_domain:Record<AlertDomain,number>;alerts:AlertItem[];errors:{domain:string;error:string}[];
  dispatcher_status:DispatcherStatus;server_time:string};
export type AlertSettings={enabled:boolean;min_severity:'critical'|'warning';cooldown_minutes:number;
  telegram_enabled:boolean;telegram_chat_id:string|null;webhook_enabled:boolean;
  telegram_bot_token_configured:boolean;telegram_bot_token_preview:string|null;
  webhook_url_configured:boolean;webhook_url_preview:string|null;
  webhook_secret_configured:boolean;webhook_secret_preview:string|null;telegram_ready:boolean;webhook_ready:boolean};

export const DOMAIN_FILTERS=[['all','Toutes'],['water','Eau'],['ai','IA'],['pv','Solaire'],['system','Système']] as const;
export type DomainFilter=typeof DOMAIN_FILTERS[number][0];
export const DOMAIN_LABELS:Record<AlertDomain,string>={water:'Eau',ai:'IA',pv:'Solaire',system:'Système'};
export const PAGE_LABELS:Record<AlertPage,string>={water:'Eau & fuites',ai:'Intelligence IA',solar:'Production solaire',
  electrical:'Supervision électrique'};

export function filterAlerts(alerts:AlertItem[],domain:DomainFilter){
 return domain==='all'?alerts:alerts.filter(a=>a.domain===domain);
}

/** Header bell: quiet at zero, red with a critical alert, amber otherwise; 9+ beyond nine. */
export function bellBadge(feed:Pick<AlertsFeed,'active_count'|'critical_count'>|null|undefined){
 const count=feed?.active_count??0;
 if(count<=0)return {count:0,text:'',tone:null as null,label:'Centre d’alertes : aucune alerte active'};
 const tone=(feed!.critical_count>0?'critical':'warning') as 'critical'|'warning';
 const label=`Centre d’alertes : ${count} alerte${count>1?'s':''} active${count>1?'s':''}`
   +(feed!.critical_count?`, dont ${feed!.critical_count} critique${feed!.critical_count>1?'s':''}`:'');
 return {count,text:count>9?'9+':String(count),tone,label};
}

export function severityLabel(severity:AlertSeverity){
 return severity==='critical'?'Critique':severity==='warning'?'Avertissement':'Info';
}

export function severityTone(severity:AlertSeverity):'critical'|'amber'|'neutral'{
 return severity==='critical'?'critical':severity==='warning'?'amber':'neutral';
}

/** Fingerprints carry ':' and '+' (ISO timestamps): always percent-encode the path segment. */
export function ackPath(fingerprint:string){
 return '/alerts/'+encodeURIComponent(fingerprint)+'/ack';
}

/** Counts shown on the filter pills (active, i.e. unacknowledged, alerts only). */
export function domainCount(feed:Pick<AlertsFeed,'active_count'|'by_domain'>|null|undefined,domain:DomainFilter){
 if(!feed)return 0;
 return domain==='all'?feed.active_count:feed.by_domain?.[domain]??0;
}

/** Secret inputs: an untouched field (null) keeps the stored secret; '' erases it explicitly. */
export function secretPayload(value:string|null,clear:boolean){
 if(clear)return '';
 return value===null||value===''?null:value;
}

export function pushSummary(status:DispatcherStatus|null|undefined){
 if(!status)return 'Notifications push : état inconnu';
 if(!status.enabled)return 'Notifications push désactivées (aucun trafic sortant)';
 if(!status.channels.length)return 'Notifications push activées, aucun canal prêt';
 const names=status.channels.map(c=>c==='telegram'?'Telegram':'Webhook').join(' + ');
 return `Push actif · ${names} · ${status.min_severity==='critical'?'alertes critiques':'critiques et avertissements'} · rappel toutes les ${String(Math.round(status.cooldown_minutes/60*10)/10).replace('.',',')} h`;
}
