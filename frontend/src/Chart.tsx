import { useId, useState } from 'react';
import type { PointerEvent } from 'react';
import { Point, PvPoint, format, localHour } from './api';
import { chartBuckets } from './chartData';
import { niceAxis } from './auditPresentation';

const metrics = {
  power_kw: { label: 'la puissance active', unit: 'kW', digits: 1, minuteDigits: 2 },
  reactive_power_kvar: { label: 'la puissance réactive', unit: 'kvar', digits: 1, minuteDigits: 2 },
  apparent_power_kva: { label: 'la puissance apparente', unit: 'kVA', digits: 1, minuteDigits: 2 },
  pf: { label: 'le facteur de puissance', unit: 'PF', digits: 3, minuteDigits: 3 },
  energy_kwh: { label: 'la consommation répartie', unit: 'kWh', digits: 1, minuteDigits: 4 },
  cost_mad: { label: 'la dépense estimée', unit: 'MAD', digits: 2, minuteDigits: 4 },
} as const;
type Metric = keyof typeof metrics;

const PLOT_LEFT = 58, PLOT_RIGHT = 846, PLOT_WIDTH = PLOT_RIGHT - PLOT_LEFT;

export const chartHourKey = (timestamp: string) => timestamp.slice(0, 13) + timestamp.slice(19);

export const PV_COLOR = '#c98a1b';

/** PV values per chart bucket: sums for energy, means for power; dashed where reconstructed. */
function pvBuckets(visible: Point[], overlay: PvPoint[], metric: Metric, size: number) {
  if (metric !== 'energy_kwh' && metric !== 'power_kw') return null;
  const byKey = new Map(overlay.map(point => [point.timestamp, point]));
  const result: { value: number | null; estimated: boolean }[] = [];
  for (let i = 0; i < visible.length; i += size) {
    let sum = 0, count = 0, estimated = false;
    for (const point of visible.slice(i, i + size)) {
      const pv = byKey.get(point.timestamp);
      if (!pv) continue;
      sum += metric === 'energy_kwh' ? pv.pv_kwh : pv.pv_kw;
      count++;
      estimated ||= pv.source !== 'live';
    }
    result.push({ value: count ? (metric === 'energy_kwh' ? sum : sum / count) : null, estimated });
  }
  return result.some(item => item.value !== null) ? result : null;
}

export default function Chart({ points, metric = 'power_kw', bars = false, minute = false, initialHour = '', overlay, overlayLabel = 'PV', partialKey }: {
  points: Point[];
  metric?: Metric;
  bars?: boolean;
  minute?: boolean;
  initialHour?: string;
  /** Optional PV production drawn in amber over the PM5110 series (never summed with it). */
  overlay?: PvPoint[] | null;
  /** Tooltip prefix of the PV value, e.g. « PV moy. 24 h ». */
  overlayLabel?: string;
  /** Daily key of the current, incomplete day: shaded and labelled « aujourd’hui — partiel ». */
  partialKey?: string | null;
}) {
  const id = useId().replace(/:/g, '');
  const [hover, setHover] = useState<number | null>(null);
  const [hour, setHour] = useState(initialHour);
  const hourKeys = minute ? [...new Set(points.map(point => chartHourKey(point.timestamp)))] : [];
  const currentHour = hourKeys.includes(hour) ? hour : '';
  const visiblePoints = minute
    ? points.filter(point => !currentHour || chartHourKey(point.timestamp) === currentHour)
    : points;
  const grouped = !minute && points.length > 100;
  const limit = minute ? visiblePoints.length || 1 : 100;
  const data = chartBuckets(visiblePoints, metric, limit);
  if (!data.length) return <div className="chart-empty">Aucune mesure sur cette période.</div>;
  const pv = overlay?.length ? pvBuckets(visiblePoints, overlay, metric, Math.max(1, Math.ceil(visiblePoints.length / limit))) : null;

  const values = data.map(point => point.value);
  const measured = values.filter((value): value is number => value !== null)
    .concat(pv ? pv.flatMap(item => item.value === null ? [] : [item.value]) : []);
  const selectedMetric = metrics[metric];
  const digits = minute ? selectedMetric.minuteDigits : selectedMetric.digits;
  const axis = niceAxis(Math.min(0, ...measured), Math.max(0, ...measured), minute ? 4 * 10 ** -digits : 1);
  const { min, max } = axis;
  // Bars sit centred in equal slots inside the plot area, so none touches the Y labels.
  const slot = PLOT_WIDTH / Math.max(1, data.length);
  const x = (i: number) => bars ? PLOT_LEFT + slot * (i + 0.5) : PLOT_LEFT + i * PLOT_WIDTH / Math.max(1, data.length - 1);
  const barWidth = Math.max(1.5, Math.min(40, slot * 0.62));
  const y = (value: number) => 207 - (value - min) / (max - min) * 175;
  const baseline = y(0);
  const paths: { start: number; end: number; line: string }[] = [];
  values.forEach((value, index) => {
    if (value === null) return;
    const previous = paths.at(-1);
    if (previous && previous.end === index - 1 && !data[index].missing && !data[index - 1].missing) {
      previous.line += ` L${x(index)},${y(value)}`;
      previous.end = index;
    } else {
      paths.push({ start: index, end: index, line: `M${x(index)},${y(value)}` });
    }
  });
  // PV segments: one polyline per run of identical provenance (solid measured, dashed reconstructed).
  const pvPaths: { line: string; dashed: boolean; key: number }[] = [];
  pv?.forEach((item, index) => {
    if (item.value === null) return;
    const previous = index > 0 ? pv[index - 1] : null;
    const point = `${x(index)},${y(item.value)}`;
    if (!previous || previous.value === null) {
      pvPaths.push({ line: `M${point}`, dashed: item.estimated, key: index });
      return;
    }
    const dashed = item.estimated || previous.estimated;
    const last = pvPaths.at(-1)!;
    if (last.dashed === dashed) last.line += ` L${point}`;
    else pvPaths.push({ line: `M${x(index - 1)},${y(previous.value)} L${point}`, dashed, key: index });
  });
  const partialIndex = partialKey ? data.findIndex(point => point.lastTimestamp === partialKey) : -1;
  const partialLeft = partialIndex < 0 ? 0 : bars ? x(partialIndex) - slot / 2
    : partialIndex > 0 ? (x(partialIndex - 1) + x(partialIndex)) / 2 : x(partialIndex);
  const partialRight = partialIndex < 0 ? 0 : bars ? x(partialIndex) + slot / 2 : PLOT_RIGHT;
  const activeIndex = hover !== null && hover < data.length ? hover : null;
  const activeValue = activeIndex === null ? null : values[activeIndex];
  const unit = selectedMetric.unit;
  const tickCount = Math.min(7, data.length);
  const ticks = Array.from({ length: tickCount }, (_, i) =>
    Math.round(i * (data.length - 1) / Math.max(1, tickCount - 1)));
  function label(timestamp: string) {
    return timestamp.includes('T') ? localHour(timestamp) : timestamp.slice(8, 10) + '/' + timestamp.slice(5, 7);
  }
  function trackPointer(event: PointerEvent<SVGSVGElement>) {
    const bounds = event.currentTarget.getBoundingClientRect();
    const coordinate = (event.clientX - bounds.left) * 900 / bounds.width;
    const index = bars ? Math.floor((coordinate - PLOT_LEFT) / slot) : Math.round((coordinate - PLOT_LEFT) * (data.length - 1) / PLOT_WIDTH);
    setHover(Math.max(0, Math.min(data.length - 1, index)));
  }

  return <>
    {minute && <label className="chart-hour">Heure à examiner
      <select value={currentHour} onChange={event => { setHour(event.target.value); setHover(null); }}>
        <option value="">Toute la journée</option>
        {hourKeys.map(key => {
          const timestamp = key.slice(0, 13) + ':00:00' + key.slice(13);
          const repeated = hourKeys.filter(item => item.slice(0, 13) === key.slice(0, 13)).length > 1;
          return <option key={key} value={key}>{label(timestamp)}{repeated ? ' (UTC' + key.slice(13) + ')' : ''}</option>;
        })}
      </select>
    </label>}
    <div className="chart-wrap">
      <svg viewBox="0 0 900 248" role="img"
        aria-label={`${metric === 'pf' ? 'Évolution du facteur de puissance' : 'Évolution de ' + selectedMetric.label} en ${unit}`}
        onPointerMove={trackPointer} onPointerDown={trackPointer}
        onPointerLeave={() => setHover(null)} onPointerCancel={() => setHover(null)}>
        <defs><linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0%" stopColor="#1c7253" stopOpacity=".17"/>
          <stop offset="100%" stopColor="#1c7253" stopOpacity="0"/>
        </linearGradient></defs>
        {axis.ticks.map(tick => <g key={tick}>
          <line x1={PLOT_LEFT} x2={PLOT_RIGHT} y1={y(tick)} y2={y(tick)} stroke="#e8ece7" strokeDasharray={tick ? '3 5' : '0'}/>
          <text x={PLOT_LEFT - 8} y={y(tick) + 4} textAnchor="end" className="axis-text">
            {format(tick, axis.digits)}
          </text>
        </g>)}
        <text x="14" y="15" className="axis-text">{unit}</text>
        {partialIndex >= 0 && <g className="chart-partial">
          <rect x={partialLeft} y="25" width={Math.max(4, partialRight - partialLeft)} height="182" fill="#f4efe2" opacity=".75"/>
          <line x1={partialLeft} x2={partialLeft} y1="25" y2="207" stroke="#c9b98f" strokeDasharray="2 3"/>
          <text x={partialRight - 4} y="21" textAnchor="end" className="axis-text chart-partial-label">aujourd’hui — partiel</text>
        </g>}
        {bars ? values.map((value, i) => value === null ? null :
          <rect key={data[i].timestamp} x={x(i) - barWidth / 2} y={Math.min(y(value), baseline)}
            width={barWidth} height={Math.abs(baseline - y(value))}
            fill={data[i].missing ? '#b9823f' : activeIndex === i ? '#90b67d' : '#246d50'} rx="3"/>
        ) : paths.map(({ start, end, line }) => <g key={data[start].timestamp}>
          {start === end ? <circle cx={x(start)} cy={y(values[start]!)} r="2.5" fill={data[start].missing ? '#b9823f' : '#246d50'}/> : <>
            <path d={`${line} L${x(end)},${baseline} L${x(start)},${baseline}Z`} fill={`url(#${id})`}/>
            <path d={line} fill="none" stroke="#246d50" strokeWidth={minute ? '1.6' : '2.8'} strokeLinejoin="round"/>
          </>}
        </g>)}
        {ticks.map(i => <text key={data[i].timestamp} x={x(i)} y="237" textAnchor="middle" className="axis-text">{label(data[i].timestamp)}</text>)}
        {pvPaths.map(path => <path key={'pv' + path.key} d={path.line} fill="none" stroke={PV_COLOR}
          strokeWidth={minute ? 1.8 : 2.4} strokeDasharray={path.dashed ? '7 5' : undefined} strokeLinejoin="round" strokeLinecap="round"/>)}
        {pv?.map((item, i) => item.value !== null && (i === 0 || pv[i - 1].value === null) && (i === pv.length - 1 || pv[i + 1].value === null)
          ? <circle key={'pvdot' + i} cx={x(i)} cy={y(item.value)} r="2.5" fill={PV_COLOR}/> : null)}
        <rect x={PLOT_LEFT} y="25" width={PLOT_WIDTH} height="185" fill="transparent"/>
        {activeIndex !== null && <>
          <line x1={x(activeIndex)} x2={x(activeIndex)} y1="25" y2="207" stroke="#74887d" strokeDasharray="3 4"/>
          {activeValue !== null && <circle cx={x(activeIndex)} cy={y(activeValue)} r="5" fill="#246d50" stroke="white" strokeWidth="3"/>}
        </>}
      </svg>
      {activeIndex !== null && <div className="chart-tooltip" style={{ left: `${Math.max(8, Math.min(78, x(activeIndex) / 9))}%` }}>
        {label(data[activeIndex].timestamp)}
        {data[activeIndex].size > 1 && ' – ' + label(data[activeIndex].lastTimestamp)}
        <strong>{activeValue === null ? 'Indisponible' : `${format(activeValue, digits)} ${unit}`}</strong>
        {pv && pv[activeIndex]?.value != null && <span className="pv-tooltip">
          {overlayLabel} {pv[activeIndex].estimated ? 'reconstitué' : 'mesuré'} : {format(pv[activeIndex].value, digits)} {unit}</span>}
        {activeIndex === partialIndex && <span className="chart-partial-note">Journée en cours : moyenne partielle</span>}
        {data[activeIndex].size > 1 && data[activeIndex].missing > 0 &&
          <span>{data[activeIndex].missing} sur {data[activeIndex].size} sans donnée</span>}
      </div>}
    </div>
    {grouped && <small className="muted">
      {metric === 'energy_kwh' || metric === 'cost_mad' ? 'Sommes' : 'Moyennes'} par groupe de périodes.
      {data.some(point => point.missing && point.value !== null) && ' Les points et barres ocre indiquent un groupe partiellement couvert.'}
    </small>}
  </>;
}
