import { useState } from 'react';
import type { Point } from './api';
import Chart from './Chart';

const metrics = [
  { key: 'power_kw', label: 'Active · kW', name: 'Puissance active' },
  { key: 'reactive_power_kvar', label: 'Réactive · kvar', name: 'Puissance réactive' },
  { key: 'apparent_power_kva', label: 'Apparente · kVA', name: 'Puissance apparente' },
  { key: 'pf', label: 'Facteur de puissance', name: 'Facteur de puissance' },
] as const;
type ElectricalMetric = typeof metrics[number]['key'];

export default function ElectricalHistory({ points, minute }: { points: Point[]; minute: boolean }) {
  const [metric, setMetric] = useState<ElectricalMetric>('power_kw');
  const selected = metrics.find(item => item.key === metric)!;
  const available = points.some(point => point[metric] != null);
  const resolution = minute ? 'Moyennes par minute'
    : points[0]?.timestamp.includes('T') ? 'Moyennes horaires' : 'Moyennes journalières';

  return <section className="card electrical-history" aria-label="Historique électrique">
    <div className="card-head">
      <h2>Évolution électrique</h2>
      <div className="segmented" role="group" aria-label="Mesure électrique à afficher">
        {metrics.map(item => <button key={item.key} type="button"
          aria-pressed={metric === item.key} className={metric === item.key ? 'selected' : ''}
          onClick={() => setMetric(item.key)}>{item.label}</button>)}
      </div>
    </div>
    <div className="chart-meta">
      <span>{selected.name}</span>
      <small>{resolution} · heure de Casablanca</small>
    </div>
    {available ? <Chart points={points} metric={metric} minute={minute}/>
      : <p className="chart-empty" role="status">Aucune mesure disponible sur cette période.</p>}
    {metric === 'pf' && available && <p className="muted">
      PF calculé à partir de P et Q ou, à défaut, à partir du PF relevé. Indicateur hors facturation.
    </p>}
  </section>;
}
