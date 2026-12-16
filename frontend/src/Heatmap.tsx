import { useEffect, useId, useRef, useState } from 'react';
import { cachedDashboard, loadDashboard, format } from './api';
import type { HeatmapPoint, Mode, Point } from './api';
import Chart, { chartHourKey } from './Chart';

const hours = Array.from({ length: 24 }, (_, hour) => String(hour).padStart(2, '0'));
const swatches = ['#e5efdf', '#b6d1a8', '#76a686', '#428168', '#205a45'];

function calendarDay(timestamp: string) {
  return timestamp.slice(8, 10) + '/' + timestamp.slice(5, 7) + '/' + timestamp.slice(0, 4);
}

function MinuteDetail({ point, mode, close }: { point: HeatmapPoint; mode: Mode; close: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [error, setError] = useState('');
  const { timestamp, energy_kwh, coverage_percent } = point;
  const day = timestamp.slice(0, 10);
  const hour = timestamp.slice(11, 13);
  const path = `/dashboard?mode=${mode}&start_date=${day}&end_date=${day}&resolution=minute&summary=false`;
  const [points, setPoints] = useState<Point[] | null>(() => cachedDashboard(path)?.minute_series ?? null);

  useEffect(() => {
    heading.current?.focus();
    heading.current?.scrollIntoView({ block: 'nearest' });
  }, []);

  useEffect(() => {
    let active = true;
    loadDashboard(path)
      .then(data => {
        if (!active) return;
        if (!data.minute_series) throw Error('Le détail à la minute est indisponible.');
        setPoints(data.minute_series);
      })
      .catch((failure: Error) => { if (active) setError(failure.message); });
    return () => { active = false; };
  }, [path]);

  return <div className="heatmap-detail">
    <div className="card-head">
      <div>
        <h3 ref={heading} tabIndex={-1}>Puissance à la minute · {calendarDay(timestamp)} · {hour} h</h3>
        <p className="heatmap-note">{format(energy_kwh, 3)} kWh relevés · {format(coverage_percent, 1)} % de couverture horaire</p>
      </div>
      <button type="button" className="button secondary" onClick={close}>Fermer</button>
    </div>
    {error ? <p role="alert">{error}</p>
      : points ? <Chart points={points} minute initialHour={chartHourKey(timestamp)}/>
        : <p role="status">Chargement des mesures à la minute…</p>}
  </div>;
}

export default function Heatmap({ points, mode }: { points: HeatmapPoint[]; mode: Mode }) {
  const title = useId();
  const [selected, setSelected] = useState<string | null>(null);
  const lastCell = useRef<HTMLButtonElement | null>(null);
  const rows = new Map<string, Map<string, HeatmapPoint[]>>();
  let maximum = 0;
  for (const point of points) {
    const day = point.timestamp.slice(0, 10);
    const hour = point.timestamp.slice(11, 13);
    const row = rows.get(day) ?? new Map<string, HeatmapPoint[]>();
    const cells = row.get(hour) ?? [];
    cells.push(point);
    row.set(hour, cells);
    rows.set(day, row);
    maximum = Math.max(maximum, Number(point.energy_kwh));
  }
  const selectedPoint = points.find(point => point.timestamp === selected);

  return <section className="card heatmap-card" aria-labelledby={title}>
    <div className="card-head">
      <div>
        <h2 id={title}>Carte de chaleur de la consommation</h2>
        <p className="heatmap-note">Choisissez une heure pour voir la puissance à la minute.</p>
      </div>
      <span className="heatmap-note">Heure de Casablanca</span>
    </div>
    <div className="heatmap-scroll" tabIndex={0} role="region" aria-labelledby={title}>
      <table className="heatmap-table" aria-label="Consommation horaire en kWh">
        <thead><tr><th scope="col">Jour</th>{hours.map(hour => <th scope="col" key={hour}>{hour} h</th>)}</tr></thead>
        <tbody>{[...rows].map(([day, row]) => <tr key={day}>
          <th scope="row"><time dateTime={day}>{calendarDay(day).slice(0, 5)}</time></th>
          {hours.map(hour => {
            const cells = row.get(hour) ?? [];
            return <td key={hour}>
              <div className="heatmap-cells">
                {!cells.length && <span className="heatmap-cell heatmap-unavailable"
                  title="Heure hors période ou saut d’heure" aria-label="Heure hors période ou saut d’heure"/>}
                {cells.map(point => {
                  const energy = point.energy_kwh === null ? null : Number(point.energy_kwh);
                  const stamp = point.timestamp;
                  const time = `${calendarDay(stamp)} à ${hour} h${cells.length > 1 ? ` (UTC${stamp.slice(19)})` : ''}`;
                  const partial = point.coverage_percent < 99.999;
                  if (energy === null) return <span key={stamp} className="heatmap-cell heatmap-missing"
                    title={`${time} · aucune donnée exploitable`} aria-label={`${time} · aucune donnée exploitable`}>–</span>;
                  const level = maximum > 0 ? Math.min(swatches.length - 1, Math.floor(energy / maximum * swatches.length)) : 0;
                  const label = `${time} · ${format(energy, 3)} kWh · couverture ${format(point.coverage_percent, 1)} %`;
                  return <button key={stamp} type="button"
                    className={`heatmap-cell ${energy === 0 ? 'heatmap-zero' : ''} ${partial ? 'heatmap-partial' : ''}`}
                    style={energy > 0 ? { backgroundColor: swatches[level] } : undefined}
                    title={label} aria-label={label} aria-pressed={selected === stamp}
                    onClick={event => {
                      lastCell.current = event.currentTarget;
                      setSelected(stamp);
                    }}>{energy === 0 ? '0' : ''}</button>;
                })}
              </div>
            </td>;
          })}
        </tr>)}</tbody>
      </table>
    </div>
    <div className="heatmap-legend">
      {maximum > 0 && <span><span className="heatmap-scale" aria-hidden="true">{swatches.map(color =>
        <i key={color} style={{ backgroundColor: color }}/>)}</span> Jusqu’à {format(maximum, 3)} kWh</span>}
      <span><i className="heatmap-zero" aria-hidden="true">0</i> 0 kWh</span>
      <span><i className="heatmap-missing" aria-hidden="true">–</i> Aucune donnée exploitable</span>
      <span><i className="heatmap-partial" aria-hidden="true"/> Couverture partielle</span>
    </div>
    {selectedPoint && <MinuteDetail key={selectedPoint.timestamp} point={selectedPoint} mode={mode}
      close={() => { setSelected(null); lastCell.current?.focus(); }}/>}
  </section>;
}
