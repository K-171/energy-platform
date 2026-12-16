import {useState} from 'react';
import type {PointerEvent} from 'react';
import {Point,PvPoint,format,localHour} from './api';
import {niceAxis} from './auditPresentation';
import {PV_COLOR} from './Chart';

const LEFT=58,RIGHT=846,WIDTH=RIGHT-LEFT;

type Bucket={timestamp:string;last:string;measured:number;estimated:number;power:number|null;covered:boolean;anyEstimated:boolean};

/** PV-only chart on its own scale: stacked measured / reconstructed energy, or mean power (dashed where reconstructed). */
export default function PvChart({points,pv,metric,minute}:{points:Point[];pv:PvPoint[];metric:'energy_kwh'|'power_kw';minute:boolean}){
 const [hover,setHover]=useState<number|null>(null);
 const byKey=new Map(pv.map(p=>[p.timestamp,p]));
 const keys=points.length?points.map(p=>p.timestamp):pv.map(p=>p.timestamp);
 const size=Math.max(1,Math.ceil(keys.length/(minute?240:100)));
 const buckets:Bucket[]=[];
 for(let i=0;i<keys.length;i+=size){
   const group=keys.slice(i,i+size);let measured=0,estimated=0,power=0,n=0,anyEstimated=false;
   for(const key of group){const p=byKey.get(key);if(!p)continue;measured+=p.measured_kwh;estimated+=p.estimated_kwh;power+=p.pv_kw;n++;anyEstimated||=p.source!=='live';}
   buckets.push({timestamp:group[0],last:group[group.length-1],measured,estimated,power:n?power/n:null,covered:n>0,anyEstimated});
 }
 if(!buckets.some(b=>b.covered))return <div className="chart-empty">Aucune production PV enregistrée sur cette période.</div>;
 const energy=metric==='energy_kwh';
 const values=buckets.map(b=>energy?(b.covered?b.measured+b.estimated:null):b.power);
 const axis=niceAxis(0,Math.max(0,...values.map(v=>v??0)),energy?.1:.5);
 const y=(v:number)=>207-(v-axis.min)/(axis.max-axis.min)*175;
 const slot=WIDTH/Math.max(1,buckets.length);
 const x=(i:number)=>energy?LEFT+slot*(i+.5):LEFT+i*WIDTH/Math.max(1,buckets.length-1);
 const bar=Math.max(1.5,Math.min(40,slot*.62));
 const label=(t:string)=>t.includes('T')?localHour(t):t.slice(8,10)+'/'+t.slice(5,7);
 const tickCount=Math.min(7,buckets.length);
 const ticks:number[]=Array.from({length:tickCount},(_,i)=>Math.round(i*(buckets.length-1)/Math.max(1,tickCount-1)));
 const segments:{d:string;dashed:boolean}[]=[];
 if(!energy)buckets.forEach((b,i)=>{
   if(b.power===null)return;const prev=i>0?buckets[i-1]:null;const pt=`${x(i)},${y(b.power)}`;
   if(!prev||prev.power===null){segments.push({d:'M'+pt,dashed:b.anyEstimated});return;}
   const dashed=b.anyEstimated||prev.anyEstimated,last=segments[segments.length-1];
   if(last.dashed===dashed)last.d+=' L'+pt;else segments.push({d:`M${x(i-1)},${y(prev.power)} L${pt}`,dashed});
 });
 const active=hover!==null&&hover<buckets.length?buckets[hover]:null;
 function track(e:PointerEvent<SVGSVGElement>){const r=e.currentTarget.getBoundingClientRect();const c=(e.clientX-r.left)*900/r.width;
   const i=energy?Math.floor((c-LEFT)/slot):Math.round((c-LEFT)*(buckets.length-1)/WIDTH);setHover(Math.max(0,Math.min(buckets.length-1,i)));}
 return <div className="chart-wrap">
   <svg viewBox="0 0 900 248" role="img" aria-label={energy?'Production photovoltaïque en kWh, mesurée et reconstituée':'Puissance photovoltaïque moyenne en kW'}
     onPointerMove={track} onPointerDown={track} onPointerLeave={()=>setHover(null)}>
     <defs><pattern id="pv-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
       <rect width="6" height="6" fill="#fbefd6"/><line x1="0" y1="0" x2="0" y2="6" stroke={PV_COLOR} strokeWidth="2.2"/></pattern></defs>
     {axis.ticks.map(t=><g key={t}><line x1={LEFT} x2={RIGHT} y1={y(t)} y2={y(t)} stroke="#e8ece7" strokeDasharray={t?'3 5':'0'}/>
       <text x={LEFT-8} y={y(t)+4} textAnchor="end" className="axis-text">{format(t,axis.digits)}</text></g>)}
     <text x="14" y="15" className="axis-text">{energy?'kWh':'kW'}</text>
     {energy?buckets.map((b,i)=>b.covered&&<g key={b.timestamp}>
       {b.measured>0&&<rect x={x(i)-bar/2} y={y(b.measured)} width={bar} height={y(0)-y(b.measured)} fill={PV_COLOR} rx="2"/>}
       {b.estimated>0&&<rect x={x(i)-bar/2} y={y(b.measured+b.estimated)} width={bar} height={y(b.measured)-y(b.measured+b.estimated)}
         fill="url(#pv-hatch)" stroke={PV_COLOR} strokeDasharray="3 2" strokeWidth="1" rx="2"/>}
     </g>):segments.map((s,i)=><path key={i} d={s.d} fill="none" stroke={PV_COLOR} strokeWidth={minute?1.6:2.6}
       strokeDasharray={s.dashed?'7 5':undefined} strokeLinejoin="round" strokeLinecap="round"/>)}
     {ticks.map(i=><text key={buckets[i].timestamp} x={x(i)} y="237" textAnchor="middle" className="axis-text">{label(buckets[i].timestamp)}</text>)}
     <rect x={LEFT} y="25" width={WIDTH} height="185" fill="transparent"/>
     {hover!==null&&<line x1={x(hover)} x2={x(hover)} y1="25" y2="207" stroke="#74887d" strokeDasharray="3 4"/>}
   </svg>
   {active&&<div className="chart-tooltip" style={{left:`${Math.max(8,Math.min(78,x(hover!)/9))}%`}}>
     {label(active.timestamp)}{active.last!==active.timestamp&&' – '+label(active.last)}
     {!active.covered?<strong>Aucune donnée PV</strong>:energy?<>
       <strong>{format(active.measured+active.estimated,2)} kWh</strong>
       <span>Mesuré {format(active.measured,2)} · reconstitué {format(active.estimated,2)}</span></>
       :<strong>{format(active.power,2)} kW {active.anyEstimated?'(reconstitué)':'(mesuré)'}</strong>}
   </div>}
 </div>;
}
