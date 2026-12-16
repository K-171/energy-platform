import {useId,useMemo,useState} from 'react';
import type {PointerEvent} from 'react';
import {dateTime,format,periodColor,periodName} from './api';
import type {DemandAnalysis,Num} from './api';
import {nearestIndex,niceScale,num} from './auditPresentation';
import {CardTitle,Pill} from './ui';

type Series='kw'|'kva'|'both';
const W=900,H=320,LEFT=58,RIGHT=884,TOP=18,BOTTOM=280;
const plotW=RIGHT-LEFT,plotH=BOTTOM-TOP;

function linePath(points:{x:number;y:number|null}[]){
 let d='',open=false;
 for(const p of points){
   if(p.y===null){open=false;continue;}
   d+=(open?' L':' M')+p.x.toFixed(1)+','+p.y.toFixed(1);
   open=true;
 }
 return d.trim();
}

/** Share of time (in %) during which the apparent power stays above a reference, by linear interpolation. */
function timeAbove(points:{percent:number;kva:number|null}[],reference:number){
 const known=points.filter((p):p is {percent:number;kva:number}=>p.kva!==null);
 if(!known.length||known[0].kva<=reference)return 0;
 for(let i=1;i<known.length;i++){
   const a=known[i-1],b=known[i];
   if(b.kva<=reference)return a.percent+(b.percent-a.percent)*(a.kva-reference)/((a.kva-b.kva)||1);
 }
 return 100;
}

export default function LoadDurationChart({demand,subscribedKva,averageKw}:{demand:DemandAnalysis|undefined;subscribedKva:Num|null|undefined;averageKw:Num|null|undefined}){
 const gradient=useId().replace(/:/g,'');
 const subscribed=num(subscribedKva),average=num(averageKw);
 const [series,setSeries]=useState<Series>(subscribed!==null?'both':'kw');
 const [hover,setHover]=useState<number|null>(null);
 const points=useMemo(()=>(demand?.load_duration_curve??[]).map(p=>({percent:num(p.percent_time)??0,kw:num(p.power_kw),kva:num(p.apparent_power_kva)})),[demand]);
 const hasKva=points.some(p=>p.kva!==null);
 const mode:Series=hasKva?series:'kw';
 const showKw=mode!=='kva',showKva=mode!=='kw';
 const loadFactor=num(demand?.load_factor),peakKw=num(demand?.peak_10min_kw),peakKva=num(demand?.peak_10min_kva),instant=num(demand?.peak_instant_kw);
 const peaks=demand?.top_peaks??[];

 const header=<CardTitle eyebrow="PUISSANCE TRIÉE DU PLUS FORT AU PLUS FAIBLE" title="Monotone de puissance" action={hasKva?<div className="segmented" role="group" aria-label="Grandeur affichée">
   {([['kw','Active kW'],['kva','Apparente kVA'],['both','kW + kVA']] as const).map(([key,label])=><button key={key} type="button" aria-pressed={mode===key} className={mode===key?'selected':''} onClick={()=>setSeries(key)}>{label}</button>)}
 </div>:undefined}/>;
 const pills=<div className="ldc-pills">
   <Pill tone={loadFactor===null?'neutral':loadFactor<0.35?'amber':'green'} title="Puissance moyenne ÷ pic glissant sur 10 min">Facteur de charge {loadFactor===null?'indisponible':format(loadFactor,2)}</Pill>
   <Pill tone="neutral">Pic 10 min {format(peakKw,1)} kW</Pill>
   {peakKva!==null&&<Pill tone="neutral">Pic 10 min {format(peakKva,1)} kVA</Pill>}
   {instant!==null&&<Pill tone="neutral">Pointe instantanée {format(instant,1)} kW</Pill>}
 </div>;
 if(points.length<2)return <section className="card ldc-card">{header}{pills}<p className="chart-empty">Monotone indisponible : moins de deux relevés de puissance consécutifs sur la période.</p></section>;

 const visibleMax=Math.max(0,...points.flatMap(p=>[showKw?p.kw??0:0,showKva?p.kva??0:0]),showKva&&subscribed!==null?subscribed:0);
 const scale=niceScale(visibleMax*1.04,4);
 const x=(percent:number)=>LEFT+percent/100*plotW;
 const y=(value:number)=>BOTTOM-value/scale.max*plotH;
 const kwPath=linePath(points.map(p=>({x:x(p.percent),y:p.kw===null?null:y(p.kw)})));
 const kvaPath=linePath(points.map(p=>({x:x(p.percent),y:p.kva===null?null:y(p.kva)})));
 const firstKw=points.find(p=>p.kw!==null),lastKw=[...points].reverse().find(p=>p.kw!==null);
 const area=kwPath&&firstKw&&lastKw?`${kwPath} L${x(lastKw.percent)},${BOTTOM} L${x(firstKw.percent)},${BOTTOM}Z`:'';
 const above=showKva&&subscribed!==null?timeAbove(points,subscribed):null;
 const active=hover===null?null:points[hover];
 const xs=points.map(p=>x(p.percent));

 function track(event:PointerEvent<SVGSVGElement>){
   const bounds=event.currentTarget.getBoundingClientRect();
   setHover(nearestIndex(xs,(event.clientX-bounds.left)*W/bounds.width));
 }
 return <section className="card ldc-card" aria-label="Monotone de puissance">
   {header}{pills}
   <div className="ldc-layout">
     <div className="ldc-chart">
       <div className="chart-wrap">
         <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Monotone de puissance : puissance classée par ordre décroissant en fonction du pourcentage du temps"
           onPointerMove={track} onPointerDown={track} onPointerLeave={()=>setHover(null)} onPointerCancel={()=>setHover(null)}>
           <defs><linearGradient id={gradient} x1="0" x2="0" y1="0" y2="1"><stop offset="0%" stopColor="#246d50" stopOpacity=".28"/><stop offset="100%" stopColor="#246d50" stopOpacity=".02"/></linearGradient></defs>
           {scale.ticks.map(t=><g key={t}><line x1={LEFT} x2={RIGHT} y1={y(t)} y2={y(t)} stroke="#e8ece7" strokeDasharray={t?'3 5':undefined}/><text x={LEFT-8} y={y(t)+4} textAnchor="end" className="axis-text">{format(t,t<10&&scale.max<=10?1:0)}</text></g>)}
           {[0,25,50,75,100].map(t=><text key={t} x={x(t)} y={H-14} textAnchor={t===0?'start':t===100?'end':'middle'} className="axis-text">{t} %</text>)}
           <text x={6} y={12} className="axis-text">{mode==='kva'?'kVA':mode==='both'?'kW · kVA':'kW'}</text>
           {showKw&&area&&<path d={area} fill={`url(#${gradient})`}/>}
           {showKw&&<path d={kwPath} fill="none" stroke="#1d6a4c" strokeWidth="2.6" strokeLinejoin="round"/>}
           {showKva&&<path d={kvaPath} fill="none" stroke="#c98a3d" strokeWidth={mode==='kva'?2.6:2} strokeDasharray={mode==='both'?'7 5':undefined} strokeLinejoin="round"/>}
           {average!==null&&showKw&&average<=scale.max&&<g><line x1={LEFT} x2={RIGHT} y1={y(average)} y2={y(average)} stroke="#6f8a7a" strokeDasharray="2 4"/>
             <text x={RIGHT-4} y={y(average)-6} textAnchor="end" className="ldc-ref-label muted-ref">Moyenne {format(average,1)} kW</text></g>}
           {showKva&&subscribed!==null&&<g><line x1={LEFT} x2={RIGHT} y1={y(subscribed)} y2={y(subscribed)} stroke="#b4543a" strokeWidth="1.6" strokeDasharray="8 5"/>
             <text x={RIGHT-4} y={y(subscribed)-7} textAnchor="end" className="ldc-ref-label">Puissance souscrite {format(subscribed,0)} kVA</text></g>}
           <rect x={LEFT} y={TOP} width={plotW} height={plotH} fill="transparent"/>
           {active&&<g pointerEvents="none">
             <line x1={x(active.percent)} x2={x(active.percent)} y1={TOP} y2={BOTTOM} stroke="#74887d" strokeDasharray="3 4"/>
             {showKw&&active.kw!==null&&<circle cx={x(active.percent)} cy={y(active.kw)} r="5" fill="#1d6a4c" stroke="#fff" strokeWidth="2.5"/>}
             {showKva&&active.kva!==null&&<circle cx={x(active.percent)} cy={y(active.kva)} r="4.5" fill="#c98a3d" stroke="#fff" strokeWidth="2.5"/>}
           </g>}
         </svg>
         {active&&<div className="chart-tooltip" style={{left:`${Math.max(4,Math.min(70,x(active.percent)/W*100-8))}%`}}>
           Pendant {format(active.percent,0)} % du temps, au moins
           <strong>{format(active.kw,1)} kW</strong>
           {showKva&&<span>S aux mêmes instants : {format(active.kva,1)} kVA</span>}
         </div>}
       </div>
       <div className="ldc-legend">
         {showKw&&<span><i className="ldc-swatch kw"/>Puissance active</span>}
         {showKva&&<span><i className={'ldc-swatch kva'+(mode==='both'?' dashed':'')}/>Puissance apparente aux mêmes instants</span>}
         {average!==null&&showKw&&<span><i className="ldc-swatch avg"/>Moyenne de période</span>}
         {showKva&&subscribed!==null&&<span><i className="ldc-swatch sub"/>Souscrite{above!==null&&above>0?` · dépassée ≈ ${format(above,1)} % du temps`:''}</span>}
         {subscribed!==null&&!showKva&&<span className="muted">Affichez les kVA pour comparer à la puissance souscrite.</span>}
       </div>
     </div>
     <aside className="ldc-peaks" aria-label="Top 5 des pics de puissance sur 10 minutes">
       <h3>Top 5 pics de puissance <small>moyenne glissante 10 min</small></h3>
       {peaks.length?<table>
         <thead><tr><th>#</th><th>Fin de fenêtre</th><th>kW</th><th>kVA</th></tr></thead>
         <tbody>{peaks.map((p,i)=><tr key={p.timestamp_local}>
           <td><span className="rank">{i+1}</span></td>
           <td><span className="period-dot" style={{background:periodColor[p.period??'']??'#b6c0b9'}} title={periodName[p.period??'']??'Plage inconnue'}/>{dateTime(p.timestamp_local)}</td>
           <td><strong>{format(num(p.power_10min_kw),1)}</strong></td>
           <td>{format(num(p.apparent_10min_kva),1)}</td>
         </tr>)}</tbody>
       </table>:<p className="muted">Aucune fenêtre de 10 minutes complète.</p>}
       <div className="ldc-period-key">{['HC','HPL','HP'].map(code=><span key={code}><i className="period-dot" style={{background:periodColor[code]}}/>{code}</span>)}<small>Pics espacés d’au moins 30 min · heure de Casablanca</small></div>
     </aside>
   </div>
   <p className="ldc-method"><strong>Lecture :</strong> à x % du temps, la puissance a été au moins égale à la valeur de la courbe. Plus la courbe est plate, mieux la puissance appelée est utilisée. Le classement suit la puissance active ; la courbe kVA donne la puissance apparente relevée aux mêmes instants. {demand?.method}</p>
 </section>;
}
