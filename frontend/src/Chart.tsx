import { useId, useState } from 'react';
import type { PointerEvent } from 'react';
import { Point, format, localHour } from './api';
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

export default function Chart({ points, metric = 'power_kw', bars = false, minute = false, initialHour = '' }: {
  points: Point[];
  metric?: Metric;
  bars?: boolean;
  minute?: boolean;
  initialHour?: string;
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
  const data = chartBuckets(visiblePoints, metric, minute ? visiblePoints.length || 1 : 100);
  if (!data.length) return <div className="chart-empty">Aucune mesure sur cette période.</div>;

  const values = data.map(point => point.value);
  const measured = values.filter((value): value is number => value !== null);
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
