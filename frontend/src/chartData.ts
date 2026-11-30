import type { Point } from './api';

export type ChartMetric = Exclude<keyof Point, 'timestamp'>;

export function chartBuckets(points: Point[], metric: ChartMetric, limit = 100) {
  const size = Math.max(1, Math.ceil(points.length / limit));
  const additive = metric === 'energy_kwh' || metric === 'cost_mad';
  const buckets = [];
  for (let i = 0; i < points.length; i += size) {
    const group = points.slice(i, i + size);
    let sum = 0;
    let measured = 0;
    for (const point of group) {
      const value = point[metric];
      if (value != null) {
        sum += Number(value);
        measured++;
      }
    }
    buckets.push({
      timestamp: group[0].timestamp,
      lastTimestamp: group[group.length - 1].timestamp,
      value: measured ? (additive ? sum : sum / measured) : null,
      missing: group.length - measured,
      size: group.length,
    });
  }
  return buckets;
}
