import {createContext,useContext,useRef} from 'react';
import type {KeyboardEvent,ReactNode} from 'react';
import {BookOpen,ChevronDown,Info,Zap} from 'lucide-react';
import {nextTabIndex,resolveTab,tabBadge,tabIds} from './navModel';
import type {TabDef,TabbedPage} from './navModel';
import {format} from './api';
import type {Tone} from './auditPresentation';

export function CardTitle({eyebrow,title,action}:{eyebrow?:string;title:string;action?:ReactNode}){return <div className="card-head"><div>{eyebrow&&<p className="eyebrow">{eyebrow}</p>}<h2>{title}</h2></div>{action}</div>;}
export function Notice({children,warning=false}:{children:ReactNode;warning?:boolean}){return <div className={'notice '+(warning?'warning':'')}><Info size={16}/><span>{children}</span></div>;}
export function Stat({label,value,unit,icon:Icon,detail,dark=false,chip,digits}:{label:string;value:number|null|undefined;unit:string;icon:typeof Zap;detail:string;dark?:boolean;chip?:ReactNode;digits?:number}){return <article className={'stat '+(dark?'stat-dark':'')}><div className="stat-top"><span>{label}</span><span className="stat-icon"><Icon size={18}/></span></div><div className="stat-value">{format(value,digits??(unit==='MAD'?2:1))} <small>{unit}</small></div><p>{detail}</p>{chip&&<div className="stat-chips">{chip}</div>}</article>;}

/** Small coloured status label. */
export function Pill({tone='neutral',children,title}:{tone?:Tone;children:ReactNode;title?:string}){
 return <span className={'pill pill-'+tone} title={title}><span aria-hidden="true"/>{children}</span>;
}

/** Compact secondary metric shown inside a KPI card. */
export function Chip({icon:Icon,children,title}:{icon?:typeof Zap;children:ReactNode;title?:string}){
 return <span className="stat-chip" title={title}>{Icon&&<Icon size={12}/>}{children}</span>;
}

/** Label / value / explanation tile used by the audit cards. */
export function Metric({label,value,unit,detail,tone}:{label:string;value:ReactNode;unit?:string;detail?:ReactNode;tone?:Tone}){
 return <div className={'metric'+(tone?' metric-'+tone:'')}><small>{label}</small><strong>{value}{unit&&<span className="metric-unit"> {unit}</span>}</strong>{detail&&<p>{detail}</p>}</div>;
}

/* ---------- Wave 3.1: tabs, tab context and collapsible methodology ---------- */

/** Current tab of each tabbed page, owned by App so that deep links (alert center, insights) can set it. */
export const TabContext=createContext<{tabs:Partial<Record<TabbedPage,string>>;setTab:(page:TabbedPage,tab:string)=>void}>({tabs:{},setTab:()=>{}});

export function usePageTab(page:TabbedPage):[string,(tab:string)=>void]{
 const {tabs,setTab}=useContext(TabContext);
 return [resolveTab(page,tabs[page]),(tab:string)=>setTab(page,tab)];
}

type TabItem=TabDef&{badge?:number|null;tone?:'critical'|'warning'};

/** WAI-ARIA APG tabs with automatic activation: roving tabindex, ← → Home End. Panels are rendered by TabPanel. */
export function PageTabs({base,label,tabs,active,onChange}:{base:string;label:string;tabs:readonly TabItem[];active:string;onChange:(id:string)=>void}){
 const refs=useRef<(HTMLButtonElement|null)[]>([]);
 const index=Math.max(0,tabs.findIndex(t=>t.id===active));
 function key(event:KeyboardEvent<HTMLDivElement>){
   const next=nextTabIndex(event.key,index,tabs.length);
   if(next===null)return;
   event.preventDefault();
   onChange(tabs[next].id);
   refs.current[next]?.focus();
 }
 return <div className="page-tabs" role="tablist" aria-label={label} onKeyDown={key}>
   {tabs.map((tab,i)=>{const ids=tabIds(base,tab.id),selected=i===index,badge=tabBadge(tab.badge);
     return <button key={tab.id} ref={el=>{refs.current[i]=el;}} type="button" role="tab" id={ids.tab} aria-controls={ids.panel}
       aria-selected={selected} tabIndex={selected?0:-1} className={selected?'selected':''} onClick={()=>onChange(tab.id)}>
       <span>{tab.label}</span>{badge&&<span className={'tab-badge'+(tab.tone?' tone-'+tab.tone:'')} aria-label={`${badge} active(s)`}>{badge}</span>}
     </button>;})}
 </div>;
}

/** Inactive panels stay mounted (state, inputs and polling are kept) but hidden. */
export function TabPanel({base,id,active,children}:{base:string;id:string;active:string;children:ReactNode}){
 const ids=tabIds(base,id);
 return <div className="tab-panel" role="tabpanel" id={ids.panel} aria-labelledby={ids.tab} hidden={id!==active} tabIndex={0}>{children}</div>;
}

/** Secondary formulas, data bases and caveats: collapsed by default. Real warnings never go in here. */
export function MethodNote({children,summary='Méthode & limites'}:{children:ReactNode;summary?:string}){
 return <details className="method-note"><summary><BookOpen size={13} aria-hidden="true"/>{summary}<ChevronDown size={13} className="method-chevron" aria-hidden="true"/></summary><div className="method-note-body">{children}</div></details>;
}
