import {useCallback,useEffect,useRef,useState} from 'react';
import type {ReactNode} from 'react';
import {ArrowRight,Bell,BellRing,BrainCircuit,CheckCircle2,ChevronDown,Cpu,Droplets,Save,Send,ShieldCheck,Sun,X} from 'lucide-react';
import {api,apiPut,ApiError,dateTime} from './api';
import {isPreview} from './offline';
import {startPolling} from './polling';
import {CardTitle,Notice,Pill} from './ui';
import {ackPath,bellBadge,DOMAIN_FILTERS,DOMAIN_LABELS,domainCount,filterAlerts,PAGE_LABELS,pushSummary,secretPayload,
  severityLabel,severityTone} from './alertsModel';
import {alertTarget,PUSH_SETTINGS_TARGET} from './navModel';
import type {Target} from './navModel';
import type {AlertItem,AlertSettings,AlertsFeed,Dispatch,DispatcherStatus,DomainFilter} from './alertsModel';

const domainIcon={water:Droplets,ai:BrainCircuit,pv:Sun,system:Cpu};

/** Unified alert feed, polled every 30 s (visible tab only) and on demand. */
export function useAlerts(enabled:boolean){
 const [feed,setFeed]=useState<AlertsFeed|null>(null),[error,setError]=useState('');
 const last=useRef(Date.now());
 const refresh=useCallback(async()=>{try{setFeed(await api<AlertsFeed>('/alerts'));setError('');}catch(e){setError((e as Error).message);}},[]);
 const active=enabled&&!isPreview;
 useEffect(()=>{if(active){last.current=Date.now();refresh();}},[active,refresh]);
 useEffect(()=>active?startPolling(refresh,30000,last):undefined,[active,refresh]);
 return {feed,error,refresh};
}
export type AlertsState=ReturnType<typeof useAlerts>;

export function AlertBell({feed,open,onClick}:{feed:AlertsFeed|null;open:boolean;onClick:()=>void}){
 const badge=bellBadge(feed);
 const Icon=badge.tone==='critical'?BellRing:Bell;
 return <button className={'icon-button notification'+(badge.tone?' has-alerts':'')} aria-label={badge.label} aria-expanded={open}
   aria-haspopup="dialog" onClick={onClick}><Icon size={19}/>
   {badge.tone&&<span className={'bell-badge bell-'+badge.tone} aria-hidden="true">{badge.text}</span>}</button>;
}

function AlertCard({item,canAdmin,onOpen,onAck,busy}:{item:AlertItem;canAdmin:boolean;onOpen:(item:AlertItem)=>void;onAck:(item:AlertItem)=>void;busy:boolean}){
 const Icon=domainIcon[item.domain];
 return <li className={'alert-item sev-'+item.severity+(item.acknowledged?' acked':'')}>
   <span className={'alert-icon tone-'+severityTone(item.severity)}><Icon size={15}/></span>
   <div className="alert-body">
     <div className="alert-top"><Pill tone={severityTone(item.severity)}>{severityLabel(item.severity)}</Pill><small>{DOMAIN_LABELS[item.domain]}</small>
       {item.started_at&&<small className="alert-time" title="Heure de Casablanca">{dateTime(item.started_at)}</small>}</div>
     <strong>{item.title}</strong>
     <p>{item.detail}</p>
     <div className="alert-actions">
       <button className="text-button" onClick={()=>onOpen(item)}>{PAGE_LABELS[item.page]} <ArrowRight size={13}/></button>
       {item.acknowledged?<span className="muted alert-acked"><CheckCircle2 size={13}/>Acquittée {item.acknowledged_at?dateTime(item.acknowledged_at):''}</span>
         :canAdmin?<button className="button secondary alert-ack" disabled={busy} onClick={()=>onAck(item)}><CheckCircle2 size={13}/>Acquitter</button>
         :<span className="muted alert-acked" title="Session administrateur locale requise">Acquittement : session locale</span>}
     </div>
   </div>
 </li>;
}

/** « Centre d’alertes » drawer opened by the header bell. ``quality`` keeps the former data-quality summary. */
export function AlertsDrawer({state,canAdmin,onClose,onNavigate,quality}:{state:AlertsState;canAdmin:boolean;onClose:()=>void;onNavigate:(target:Target)=>void;quality:ReactNode}){
 const [domain,setDomain]=useState<DomainFilter>('all'),[busy,setBusy]=useState(''),[error,setError]=useState('');
 const feed=state.feed;
 const closeButton=useRef<HTMLButtonElement>(null);
 useEffect(()=>{closeButton.current?.focus();const key=(e:KeyboardEvent)=>{if(e.key==='Escape')onClose();};document.addEventListener('keydown',key);return()=>document.removeEventListener('keydown',key);},[onClose]);
 async function acknowledge(item:AlertItem){
   setBusy(item.fingerprint);setError('');
   try{await api(ackPath(item.fingerprint),{});await state.refresh();}
   catch(e){setError(e instanceof ApiError&&e.status===403?'Session administrateur locale requise pour acquitter.':(e as Error).message);}
   finally{setBusy('');}
 }
 const alerts=filterAlerts(feed?.alerts??[],domain);
 return <><button className="drawer-scrim" aria-label="Fermer le centre d’alertes" onClick={onClose}/>
   <aside className="quality-drawer alerts-drawer" role="dialog" aria-modal="true" aria-labelledby="alerts-title">
     <div className="card-head"><div><p className="eyebrow">EAU · IA · SOLAIRE · SYSTÈME</p><h2 id="alerts-title">Centre d’alertes</h2></div>
       <button ref={closeButton} className="icon-button" aria-label="Fermer" onClick={onClose}><X size={20}/></button></div>
     {!feed?<p className="muted">{state.error||'Chargement des alertes…'}</p>:<>
       <div className="alerts-summary">
         <div><strong>{feed.active_count}</strong><span>active{feed.active_count>1?'s':''}</span></div>
         <div className={feed.critical_count?'crit':''}><strong>{feed.critical_count}</strong><span>critique{feed.critical_count>1?'s':''}</span></div>
         <div className={feed.warning_count?'warn':''}><strong>{feed.warning_count}</strong><span>avertissement{feed.warning_count>1?'s':''}</span></div>
       </div>
       <div className="alerts-filters" role="group" aria-label="Filtrer par domaine">{DOMAIN_FILTERS.map(([value,label])=>{const n=domainCount(feed,value);return <button key={value} className={domain===value?'selected':''} aria-pressed={domain===value} onClick={()=>setDomain(value)}>{label}{n>0&&<span>{n}</span>}</button>;})}</div>
       {error&&<div className="error-banner" role="alert">{error}</div>}
       {feed.errors.length>0&&<Notice warning>Domaine(s) momentanément indisponible(s) : {feed.errors.map(e=>e.domain).join(', ')}. Les autres alertes restent fiables.</Notice>}
       {alerts.length===0?<div className="alerts-empty"><CheckCircle2 size={26}/><strong>Aucune alerte {domain==='all'?'':DOMAIN_LABELS[domain as keyof typeof DOMAIN_LABELS].toLowerCase()+' '}active</strong><p>Fuites, anomalies IA, production solaire et matériel sont surveillés en continu.</p></div>
         :<ul className="alerts-list">{alerts.map(item=><AlertCard key={item.fingerprint} item={item} canAdmin={canAdmin} busy={busy===item.fingerprint}
           onAck={acknowledge} onOpen={item=>{onNavigate(alertTarget(item));onClose();}}/>)}</ul>}
       <button className="alerts-push" onClick={()=>{onNavigate(PUSH_SETTINGS_TARGET);onClose();}}>
         <Send size={14}/><span>{pushSummary(feed.dispatcher_status)}</span><ArrowRight size={13}/></button>
     </>}
     <details className="alerts-quality"><summary><ShieldCheck size={15}/> Qualité des données de la période <ChevronDown size={14}/></summary>{quality}</details>
   </aside></>;
}

type SecretField='telegram_bot_token'|'webhook_url'|'webhook_secret';

/** « Alertes & notifications push » card of Paramètres & tarifs. Secrets are write-only. */
export function AlertSettingsCard(){
 const [form,setForm]=useState<AlertSettings|null>(null),[status,setStatus]=useState<DispatcherStatus|null>(null);
 const [secrets,setSecrets]=useState<Record<SecretField,string>>({telegram_bot_token:'',webhook_url:'',webhook_secret:''});
 const [clear,setClear]=useState<Record<SecretField,boolean>>({telegram_bot_token:false,webhook_url:false,webhook_secret:false});
 const [log,setLog]=useState<Dispatch[]>([]),[message,setMessage]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState('');
 const load=useCallback(async()=>{try{const [s,d]=await Promise.all([api<{alerts:AlertSettings;dispatcher:DispatcherStatus}>('/alerts/settings'),api<{dispatches:Dispatch[]}>('/alerts/dispatches?limit=8')]);
   setForm(s.alerts);setStatus(s.dispatcher);setLog(d.dispatches);}catch(e){setError((e as Error).message);}},[]);
 useEffect(()=>{if(!isPreview)load();},[load]);
 if(isPreview)return null;
 if(!form)return <section className="card mt"><CardTitle title="Alertes & notifications push (Telegram / Webhook)"/>{error?<Notice warning>{error}</Notice>:<p className="muted">Chargement…</p>}</section>;
 const update=<K extends keyof AlertSettings>(key:K,value:AlertSettings[K])=>setForm({...form,[key]:value});
 const denied=(e:unknown)=>e instanceof ApiError&&e.status===403?'Session administrateur locale requise (ouvrez Forge Énergie sur la Pi ou via le tunnel SSH).':(e as Error).message;
 async function save(event:React.FormEvent){event.preventDefault();setBusy('save');setError('');setMessage('');
   try{const body={enabled:form!.enabled,min_severity:form!.min_severity,cooldown_minutes:form!.cooldown_minutes,
       telegram_enabled:form!.telegram_enabled,telegram_chat_id:form!.telegram_chat_id||null,webhook_enabled:form!.webhook_enabled,
       telegram_bot_token:secretPayload(secrets.telegram_bot_token,clear.telegram_bot_token),
       webhook_url:secretPayload(secrets.webhook_url,clear.webhook_url),webhook_secret:secretPayload(secrets.webhook_secret,clear.webhook_secret)};
     const r=await apiPut<{alerts:AlertSettings}>('/alerts/settings',{alerts:body});
     setForm(r.alerts);setSecrets({telegram_bot_token:'',webhook_url:'',webhook_secret:''});setClear({telegram_bot_token:false,webhook_url:false,webhook_secret:false});
     setMessage(r.alerts.enabled?'Notifications enregistrées et activées.':'Paramètres enregistrés. Notifications push désactivées : aucun trafic sortant.');load();}
   catch(e){setError(denied(e));}finally{setBusy('');}}
 async function test(){setBusy('test');setError('');setMessage('');
   try{const r=await api<{ok:boolean;results:{channel:string;ok:boolean;detail:string}[]}>('/alerts/test',{});
     const text=r.results.map(x=>`${x.channel==='telegram'?'Telegram':'Webhook'} : ${x.ok?'reçu':'échec'} (${x.detail})`).join(' · ');
     if(r.ok)setMessage('Message de test envoyé. '+text);else setError('Test incomplet. '+text);load();}
   catch(e){setError(denied(e));}finally{setBusy('');}}
 const secretInput=(name:SecretField,label:string,configured:boolean,preview:string|null,placeholder:string,type='password')=>
   <label>{label}<input type={type} autoComplete="off" spellCheck={false} value={secrets[name]} disabled={clear[name]}
     placeholder={configured?`Enregistré (${preview}) — laisser vide pour conserver`:placeholder} onChange={e=>setSecrets({...secrets,[name]:e.target.value})}/>
     {configured&&<span className="checkbox-label secret-clear"><input type="checkbox" checked={clear[name]} onChange={e=>setClear({...clear,[name]:e.target.checked})}/>Effacer la valeur enregistrée</span>}</label>;
 return <form className="card mt alert-settings" onSubmit={save}>
   <div className="card-head"><div><p className="eyebrow">DÉSACTIVÉ PAR DÉFAUT · SECRETS JAMAIS RÉAFFICHÉS</p><h2>Alertes & notifications push (Telegram / Webhook)</h2></div>
     <Pill tone={status?.enabled&&status.channels.length?'green':'neutral'}>{status?.enabled&&status.channels.length?'Push actif':'Push désactivé'}</Pill></div>
   <div className="two-columns pv-settings-grid">
     <div className="form-grid">
       <label className="checkbox-label"><input type="checkbox" checked={form.enabled} onChange={e=>update('enabled',e.target.checked)}/>Activer les notifications push (sinon : aucun trafic sortant)</label>
       <div className="input-pair"><label>Gravité minimale<select value={form.min_severity} onChange={e=>update('min_severity',e.target.value as AlertSettings['min_severity'])}>
           <option value="critical">Critiques uniquement (fuites, surdébit…)</option><option value="warning">Critiques et avertissements</option></select></label>
         <label>Rappel d’une même alerte<div className="input-unit"><input type="number" min={15} max={10080} required value={form.cooldown_minutes} onChange={e=>update('cooldown_minutes',Number(e.target.value))}/><span>min</span></div></label></div>
       <fieldset className="push-channel"><legend><label className="checkbox-label"><input type="checkbox" checked={form.telegram_enabled} onChange={e=>update('telegram_enabled',e.target.checked)}/>Telegram (Bot API)</label></legend>
         {secretInput('telegram_bot_token','Jeton du bot',form.telegram_bot_token_configured,form.telegram_bot_token_preview,'123456789:AA… (fourni par @BotFather)')}
         <label>Identifiant de discussion<input value={form.telegram_chat_id??''} placeholder="-1001234567890 ou @canal" onChange={e=>update('telegram_chat_id',e.target.value)}/></label></fieldset>
     </div>
     <div className="form-grid">
       <fieldset className="push-channel"><legend><label className="checkbox-label"><input type="checkbox" checked={form.webhook_enabled} onChange={e=>update('webhook_enabled',e.target.checked)}/>Webhook HTTPS (JSON signé HMAC-SHA256)</label></legend>
         {secretInput('webhook_url','URL https://',form.webhook_url_configured,form.webhook_url_preview,'https://exemple.org/forge','text')}
         {secretInput('webhook_secret','Secret HMAC (facultatif)',form.webhook_secret_configured,form.webhook_secret_preview,'8 caractères au moins')}
         <small className="field-hint">En-têtes X-Forge-Timestamp et X-Forge-Signature = sha256(secret, horodatage + « . » + corps). Adresses locales et privées refusées, redirections jamais suivies.</small></fieldset>
       <div className="push-log"><p className="eyebrow">DERNIERS ENVOIS</p>{log.length===0?<p className="muted">Aucun envoi pour le moment.</p>:
         <ul>{log.map(d=><li key={d.id}><span className={'status-dot '+(d.ok?'green':'amber')}/><span>{dateTime(d.sent_at)}</span><strong>{d.channel==='telegram'?'Telegram':'Webhook'}</strong><span className="push-log-title">{d.title}</span><small>{d.detail}</small></li>)}</ul>}</div>
     </div>
   </div>
   {message&&<Notice>{message}</Notice>}{error&&<div className="error-banner" role="alert">{error}</div>}
   <div className="save-row"><p><ShieldCheck size={16}/>Envoi toutes les 60 s au plus, délai réseau 6 s, une alerte acquittée n’est plus jamais relancée.</p>
     <div className="push-buttons"><button type="button" className="button secondary" disabled={!!busy} onClick={test}><Send size={15}/>{busy==='test'?'Envoi…':'Envoyer un test'}</button>
       <button className="button primary" disabled={!!busy} type="submit"><Save size={16}/>{busy==='save'?'Enregistrement…':'Enregistrer les notifications'}</button></div></div>
 </form>;
}
