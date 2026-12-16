// Wave 3.1 information architecture: sidebar groups, per-page tabs and deep links. Pure (no imports) so that it
// is unit-tested directly by tests/ux_navigation.test.mjs.

export type Page='overview'|'electrical'|'consumption'|'solar'|'water'|'ai'|'costs'|'invoice'|'optimization'|'settings';
export type TabbedPage='electrical'|'optimization'|'ai'|'settings';
export type TabDef={id:string;label:string};
export type Target={page:Page;tab?:string};

/** Pages whose charts read the dashboard's minute_series: the « Par minute » toggle lives only there. */
export const MINUTE_PAGES:readonly Page[]=['overview','electrical','consumption','solar','costs'];
/** Backend analytics.py keeps hourly buckets for ranges up to 2 days and switches to daily buckets beyond. */
export const HOURLY_MAX_DAYS=2;

/** Calendar days of an inclusive YYYY-MM-DD range (0 when incomplete or reversed). */
export function rangeDays(start:string,end:string):number{
 const a=Date.parse(start+'T00:00:00Z'),b=Date.parse(end+'T00:00:00Z');
 return Number.isFinite(a)&&Number.isFinite(b)&&b>=a?Math.round((b-a)/86400000)+1:0;
}

/** Step of the hour/day electricity series: the step the server returned wins; until it answers, the same 2-day rule. */
export function chartStep(start:string,end:string,firstTimestamp?:string|null):'hour'|'day'{
 if(firstTimestamp)return firstTimestamp.includes('T')?'hour':'day';
 return rangeDays(start,end)>HOURLY_MAX_DAYS?'day':'hour';
}

/** The minute series is requested only on a chart page, for a single day, when asked, outside the offline preview. */
export function wantsMinutes(page:Page,start:string,end:string,minuteView:boolean,preview:boolean):boolean{
 return !preview&&minuteView&&start!==''&&start===end&&MINUTE_PAGES.includes(page);
}

export const PAGE_LABEL:Record<Page,string>={
 overview:'Vue d’ensemble',electrical:'Supervision électrique',solar:'Production solaire',water:'Eau & fuites',
 consumption:'Consommation',costs:'Analyse des coûts',invoice:'Facture énergétique',
 ai:'Intelligence IA',optimization:'Optimisation',settings:'Paramètres & tarifs',
};

/** Four quiet sections: what happens now, what it costs, what to decide, how it is configured. */
export const NAV_GROUPS:readonly {label:string;pages:readonly Page[]}[]=[
 {label:'Temps réel',pages:['overview','electrical','solar','water']},
 {label:'Énergie & coûts',pages:['consumption','costs','invoice']},
 {label:'Décision & IA',pages:['ai','optimization']},
 {label:'Configuration',pages:['settings']},
];

export const PAGE_TABS:Record<TabbedPage,readonly TabDef[]>={
 electrical:[{id:'live',label:'Temps réel & phases'},{id:'quality',label:'Qualité réseau (cos φ)'},{id:'acquisition',label:'Acquisition & Pi'}],
 optimization:[{id:'contract',label:'Contrat & puissance'},{id:'storage',label:'Stockage (BESS) & décalage'},{id:'iso',label:'Suivi ISO 50001'}],
 ai:[{id:'forecast',label:'Prévisions 48 h'},{id:'anomalies',label:'Anomalies'},{id:'pv',label:'Santé PV'},{id:'regimes',label:'Empreinte machines'}],
 settings:[{id:'tariffs',label:'Contrat & tarifs'},{id:'sources',label:'Sources (PV & Eau)'},{id:'alerts',label:'Alertes & push'},{id:'engineering',label:'Ingénierie & sauvegarde'}],
};

export function isTabbed(page:string):page is TabbedPage{return Object.prototype.hasOwnProperty.call(PAGE_TABS,page);}

/** The first tab is the default one. */
export function defaultTab(page:TabbedPage){return PAGE_TABS[page][0].id;}

/** A requested tab if it exists on the page, else the default (never an unknown panel). */
export function resolveTab(page:TabbedPage,tab?:string|null){
 return tab&&PAGE_TABS[page].some(t=>t.id===tab)?tab:defaultTab(page);
}

/** Alert center: where « Voir … » lands for each alert. */
export function alertTarget(alert:{domain:string;page?:string}):Target{
 if(alert.domain==='system')return {page:'electrical',tab:'acquisition'};
 if(alert.domain==='ai')return {page:'ai',tab:'anomalies'};
 if(alert.domain==='pv')return {page:'solar'};
 if(alert.domain==='water')return {page:'water'};
 const page=alert.page==='solar'||alert.page==='water'||alert.page==='ai'||alert.page==='electrical'?alert.page:'overview';
 return {page};
}

/** The push-notification bar at the bottom of the alert center. */
export const PUSH_SETTINGS_TARGET:Target={page:'settings',tab:'alerts'};
/** « Consulter les paramètres », « Ajuster les horaires », « Activer dans Paramètres ». */
export const TARIFF_SETTINGS_TARGET:Target={page:'settings',tab:'tariffs'};
export const ENGINEERING_SETTINGS_TARGET:Target={page:'settings',tab:'engineering'};

/** Audit insights of « Vue d’ensemble »: each recommendation opens the tab holding its measured analysis. */
export function insightTarget(item:{id:string;target_tab:string}):Target&{label:string}{
 if(item.id==='low_pf')return {page:'electrical',tab:'quality',label:'Voir la qualité réseau (cos φ)'};
 if(item.id==='shift_hp')return {page:'optimization',tab:'storage',label:'Simuler le décalage'};
 if(item.id==='low_load_factor')return {page:'optimization',tab:'contract',label:'Voir la puissance souscrite'};
 if(item.target_tab==='consumption')return {page:'consumption',label:'Analyser la consommation'};
 if(item.target_tab==='electrical')return {page:'electrical',tab:'live',label:'Voir la supervision électrique'};
 return {page:'optimization',label:'Ouvrir l’optimisation'};
}

/** WAI-ARIA APG tabs: ArrowLeft / ArrowRight wrap around, Home / End jump; any other key is not handled. */
export function nextTabIndex(key:string,index:number,count:number):number|null{
 if(count<=0)return null;
 if(key==='ArrowRight')return (index+1)%count;
 if(key==='ArrowLeft')return (index-1+count)%count;
 if(key==='Home')return 0;
 if(key==='End')return count-1;
 return null;
}

/** Stable ids linking each tab to its panel (aria-controls / aria-labelledby). */
export function tabIds(base:string,id:string){return {tab:`${base}-tab-${id}`,panel:`${base}-panel-${id}`};}

/** Count badge text: hidden at zero, capped at 9+. */
export function tabBadge(count:number|null|undefined){return !count||count<=0?'':count>9?'9+':String(count);}
