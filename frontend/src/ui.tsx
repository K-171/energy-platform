import type {ReactNode} from 'react';
import {Info,Zap} from 'lucide-react';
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
