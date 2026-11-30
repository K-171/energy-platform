import {useState} from 'react';
import type {PointerEvent} from 'react';
import {format} from './api';
import type {CostCurvePoint,Num} from './api';
import {nearestIndex,niceScale,num} from './auditPresentation';

// Same 900-unit coordinate width as the other charts, so text renders at the same size.
const W=900,H=330,LEFT=64,RIGHT=884,TOP=24,BOTTOM=276;
const plotW=RIGHT-LEFT,plotH=BOTTOM-TOP;

/** Monthly subscription, exceedance and total cost against the subscribed apparent power. */
export default function CostCurveChart({curve,optimalKva,peakKva,currentKva,basis}:{curve:CostCurvePoint[];optimalKva:Num;peakKva:Num;currentKva:number|null;basis:string}){
 const [hover,setHover]=useState<number|null>(null);
 const points=curve.map(p=>({kva:num(p.subscribed_kva)??0,subscription:num(p.monthly_subscription_mad)??0,exceedance:num(p.monthly_exceedance_mad)??0,total:num(p.total_monthly_mad)??0}));
 if(points.length<2)return <p className="chart-empty">Courbe indisponible.</p>;
 const minX=points[0].kva,maxX=points[points.length-1].kva,spanX=maxX-minX||1;
 const scale=niceScale(Math.max(...points.map(p=>p.total))*1.05,4);
 const x=(kva:number)=>LEFT+(kva-minX)/spanX*plotW;
 const y=(mad:number)=>BOTTOM-mad/scale.max*plotH;
 const path=(key:'subscription'|'exceedance'|'total')=>points.map((p,i)=>(i?'L':'M')+x(p.kva).toFixed(1)+','+y(p[key]).toFixed(1)).join(' ');
 const optimal=num(optimalKva)??minX,peak=num(peakKva)??minX;
 const best=points.reduce((a,b)=>Math.abs(b.kva-optimal)<Math.abs(a.kva-optimal)?b:a);
 const xs=points.map(p=>x(p.kva));
 // Optimum callout below the point, or above it when it would reach the X-axis ticks.
 const optimumLabelY=y(best.total)+30<=BOTTOM-8?y(best.total)+30:y(best.total)-18;
 const active=hover===null?null:points[hover];
 const ticks=[0,1,2,3,4].map(i=>minX+spanX*i/4);
 function track(event:PointerEvent<SVGSVGElement>){
   const bounds=event.currentTarget.getBoundingClientRect();
   setHover(nearestIndex(xs,(event.clientX-bounds.left)*W/bounds.width));
 }
 return <div className="cost-curve">
   <div className="chart-wrap">
     <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Coût mensuel selon la puissance souscrite, minimum à ${format(optimal,1)} kVA`}
       onPointerMove={track} onPointerDown={track} onPointerLeave={()=>setHover(null)} onPointerCancel={()=>setHover(null)}>
       {scale.ticks.map(t=><g key={t}><line x1={LEFT} x2={RIGHT} y1={y(t)} y2={y(t)} stroke="#e8ece7" strokeDasharray={t?'3 5':undefined}/>
         <text x={LEFT-8} y={y(t)+5} textAnchor="end" className="axis-text curve-axis">{format(t,0)}</text></g>)}
       {ticks.map(t=><text key={t} x={x(t)} y={H-26} textAnchor="middle" className="axis-text curve-axis">{format(t,0)}</text>)}
       <text x={RIGHT} y={H-4} textAnchor="end" className="axis-text curve-axis">Puissance souscrite (kVA)</text>
       <text x={6} y={14} className="axis-text curve-axis">MAD / mois</text>
       <line x1={x(peak)} x2={x(peak)} y1={TOP} y2={BOTTOM} stroke="#9aa79d" strokeDasharray="3 4"/>
       <text x={x(peak)+6} y={TOP+12} className="curve-label">Pointe {format(peak,0)} kVA</text>
       {currentKva!==null&&currentKva>=minX&&currentKva<=maxX&&<g><line x1={x(currentKva)} x2={x(currentKva)} y1={TOP} y2={BOTTOM} stroke="#b4543a" strokeDasharray="7 4"/>
         <text x={x(currentKva)-6} y={TOP+30} textAnchor="end" className="curve-label curve-current">Actuelle {format(currentKva,0)} kVA</text></g>}
       <path d={path('subscription')} fill="none" stroke="#5f9a74" strokeWidth="2"/>
       <path d={path('exceedance')} fill="none" stroke="#e0a057" strokeWidth="2"/>
       <path d={path('total')} fill="none" stroke="#173f30" strokeWidth="3.2" strokeLinejoin="round"/>
       <circle cx={x(best.kva)} cy={y(best.total)} r="7" fill="#fff" stroke="#155e46" strokeWidth="3"/>
       <text x={Math.min(RIGHT-90,Math.max(LEFT+90,x(best.kva)))} y={optimumLabelY} textAnchor="middle" className="curve-label curve-optimal">Optimum {format(best.kva,1)} kVA</text>
       <rect x={LEFT} y={TOP} width={plotW} height={plotH} fill="transparent"/>
       {active&&<g pointerEvents="none">
         <line x1={x(active.kva)} x2={x(active.kva)} y1={TOP} y2={BOTTOM} stroke="#74887d" strokeDasharray="3 4"/>
         <circle cx={x(active.kva)} cy={y(active.total)} r="4.5" fill="#173f30" stroke="#fff" strokeWidth="2"/>
       </g>}
     </svg>
     {active&&<div className="chart-tooltip" style={{left:`${Math.max(4,Math.min(64,x(active.kva)/W*100-10))}%`}}>
       Souscrire {format(active.kva,1)} kVA
       <strong>{format(active.total,2)} MAD/mois</strong>
       <span>Prime {format(active.subscription,2)} · dépassement {format(active.exceedance,2)}</span>
     </div>}
   </div>
   <div className="ldc-legend">
     <span><i className="ldc-swatch total"/>Coût total</span>
     <span><i className="ldc-swatch subscription"/>Prime de puissance</span>
     <span><i className="ldc-swatch exceedance"/>Dépassement (formule du cours)</span>
     <span className="muted">Montants {basis}</span>
   </div>
 </div>;
}
