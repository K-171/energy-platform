// Pure presentation helpers for the audit views. No runtime imports, so the
// Node test runner can transpile and exercise this module on its own.

export type Tone = 'green' | 'amber' | 'critical' | 'neutral';
type Severity = 'critical' | 'warning' | 'info';
type Status = 'ok' | 'warning' | 'critical' | null | undefined;
type InsightLike = { severity: Severity; estimated_annual_savings_mad: number | string | null };

/** Finite number from a JSON number or a captured Decimal string; anything else is unavailable. */
export function num(value: unknown): number | null {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return null;
  const parsed = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export const severityMeta: Record<Severity, { label: string; tone: Tone; rank: number }> = {
  critical: { label: 'Critique', tone: 'critical', rank: 0 },
  warning: { label: 'Vigilance', tone: 'amber', rank: 1 },
  info: { label: 'Opportunité', tone: 'green', rank: 2 },
};

export const targetTabAction: Record<string, string> = {
  optimization: 'Ouvrir l’optimisation',
  consumption: 'Analyser la consommation',
  electrical: 'Voir la supervision électrique',
};

/** Counts per severity and the sum of the quantified, independent savings scenarios. */
export function insightSummary(insights: InsightLike[]) {
  const counts: Record<Severity, number> = { critical: 0, warning: 0, info: 0 };
  let savings = 0;
  let quantified = 0;
  for (const item of insights) {
    counts[item.severity] = (counts[item.severity] ?? 0) + 1;
    const value = num(item.estimated_annual_savings_mad);
    if (value !== null && value > 0) {
      savings += value;
      quantified++;
    }
  }
  return { counts, savings: quantified ? Math.round(savings * 100) / 100 : null, quantified, total: insights.length };
}

export function pfBasisMeta(basis: string | null | undefined): { label: string; tone: Tone; detail: string } {
  if (basis === 'metered_kvarh') return {
    label: 'Énergie réactive mesurée (kVARh)', tone: 'green',
    detail: 'PF équivalent tiré des index actif et réactif synchronisés du compteur.',
  };
  if (basis === 'indicative_pq') return {
    label: 'Estimation indicative P/Q', tone: 'amber',
    detail: 'Index réactif absent : PF estimé à partir des mesures instantanées de P et Q.',
  };
  return { label: 'PF indisponible', tone: 'neutral', detail: 'Aucune mesure exploitable de P et Q sur la période.' };
}

export function statusMeta(status: Status): { label: string; tone: Tone } {
  if (status === 'ok') return { label: 'Normal', tone: 'green' };
  if (status === 'warning') return { label: 'Vigilance', tone: 'amber' };
  if (status === 'critical') return { label: 'Critique', tone: 'critical' };
  return { label: 'Non évalué', tone: 'neutral' };
}

export function screeningMeta(value: boolean | null | undefined): { label: string; tone: Tone } {
  if (value === true) return { label: 'Dans la plage', tone: 'green' };
  if (value === false) return { label: 'Hors plage', tone: 'critical' };
  return { label: 'Non évalué', tone: 'neutral' };
}

/**
 * Indicative reading of the commissioning gap between measured P and √3·U·I·PF.
 * Display thresholds only; the backend reports the raw percentage.
 */
export function discrepancyMeta(percent: number | null): { label: string; tone: Tone } {
  if (percent === null) return { label: 'Non évalué', tone: 'neutral' };
  if (percent <= 5) return { label: 'Cohérent', tone: 'green' };
  if (percent <= 10) return { label: 'À vérifier', tone: 'amber' };
  return { label: 'Incohérent', tone: 'critical' };
}

export const weekdayShort = ['Lun', 'Mar', 'Mer', 'Jeu', 'Ven', 'Sam', 'Dim'];
export const weekdayInitial = ['L', 'M', 'M', 'J', 'V', 'S', 'D'];
export const weekdayLong = ['lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi', 'dimanche'];

export function minutesLabel(minutes: number) {
  const bounded = Math.max(0, Math.min(1440, Math.round(minutes)));
  return String(Math.floor(bounded / 60)).padStart(2, '0') + ':' + String(bounded % 60).padStart(2, '0');
}

/** `<input type="time">` cannot show 24:00: midnight at the end of the day is entered as 00:00. */
export function minutesToTimeInput(minutes: number) {
  return minutes >= 1440 ? '00:00' : minutesLabel(minutes);
}

export function timeInputToMinutes(value: string, isEnd = false): number | null {
  const match = /^(\d{2}):(\d{2})/.exec(value);
  if (!match) return null;
  const hours = Number(match[1]);
  const minutes = Number(match[2]);
  if (hours > 23 || minutes > 59) return null;
  const total = hours * 60 + minutes;
  return isEnd && total === 0 ? 1440 : total;
}

/** "Lun–Ven · 08:00–18:30", compressing consecutive weekdays into ranges. */
export function operatingSummary(days: number[] | undefined, start = 480, end = 1110) {
  const sorted = [...new Set(days ?? [0, 1, 2, 3, 4])].filter(day => day >= 0 && day <= 6).sort((a, b) => a - b);
  const hours = `${minutesLabel(start)}–${minutesLabel(end)}`;
  if (!sorted.length) return 'Aucun jour · ' + hours;
  if (sorted.length === 7) return '7 j/7 · ' + hours;
  const ranges: string[] = [];
  let first = sorted[0];
  let previous = sorted[0];
  for (const day of [...sorted.slice(1), Infinity]) {
    if (day === previous + 1) { previous = day; continue; }
    ranges.push(first === previous ? weekdayShort[first]
      : previous === first + 1 ? `${weekdayShort[first]}, ${weekdayShort[previous]}`
        : `${weekdayShort[first]}–${weekdayShort[previous]}`);
    first = previous = day;
  }
  return ranges.join(', ') + ' · ' + hours;
}

/** Load-shift default: measured HP kWh rounded to a clean whole number, 500 kWh when nothing was measured. */
export function defaultShiftEnergy(hpKwh: unknown) {
  const value = num(hpKwh);
  if (value === null || value < 0.5) return '500';
  return String(Math.min(1000000, value >= 1000 ? Math.round(value / 10) * 10 : Math.round(value)));
}

export function co2Display(kg: unknown): { value: number; unit: string; digits: number } | null {
  const value = num(kg);
  if (value === null) return null;
  return Math.abs(value) >= 1000 ? { value: value / 1000, unit: 't CO₂e', digits: 2 } : { value, unit: 'kg CO₂e', digits: 0 };
}

/** The PM5110 maximum-demand time is meter-local without offset: shown as written, never converted. */
export function meterLocalTime(value: unknown) {
  if (typeof value !== 'string') return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value);
  return match ? `${match[3]}/${match[2]}/${match[1]} ${match[4]}:${match[5]}` : null;
}

/** Compact a power factor for a form field: three decimals inside (0, 1]. */
export function pfInput(value: unknown, fallback = '0.85') {
  const parsed = num(value);
  if (parsed === null || parsed <= 0 || parsed > 1) return fallback;
  return String(Math.round(parsed * 1000) / 1000);
}

/** A rounded axis maximum and its evenly spaced ticks, for the custom SVG charts. */
export function niceScale(maximum: number, count = 4) {
  if (!(maximum > 0)) return { max: 1, ticks: Array.from({ length: count + 1 }, (_, i) => i / count) };
  const raw = maximum / count;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(f => f * magnitude).find(candidate => candidate >= raw) ?? 10 * magnitude;
  const max = step * Math.ceil(maximum / step - 1e-9);
  const ticks = [];
  for (let value = 0; value <= max + step / 2; value += step) ticks.push(Math.round(value * 1e6) / 1e6);
  return { max, ticks };
}

/**
 * Clean axis for a signed range: step of 1, 2, 2.5 or 5 × 10ⁿ, bounds on whole steps,
 * and the decimals needed to print every tick. `floor` is the smallest visible span.
 */
export function niceAxis(lower: number, upper: number, floor = 1, count = 4) {
  const low = Math.min(0, lower);
  const high = Math.max(0, upper, low + floor);
  const raw = (high - low) / count;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(f => f * magnitude).find(candidate => candidate >= raw * (1 - 1e-9)) ?? 10 * magnitude;
  const min = step * Math.floor(low / step + 1e-9);
  const max = step * Math.ceil(high / step - 1e-9);
  const ticks: number[] = [];
  for (let i = 0; min + i * step <= max + step / 2; i++) ticks.push(Number((min + i * step).toPrecision(12)));
  const digits = Math.max(0, -Math.floor(Math.log10(step) + 1e-9) + (Number((step / magnitude).toPrecision(6)) === 2.5 ? 1 : 0));
  return { min, max, ticks, step, digits };
}

/** Whole-number percentages that always add up to 100 (largest-remainder method). */
export function roundedShares(values: number[]) {
  const total = values.reduce((sum, v) => sum + (v > 0 ? v : 0), 0);
  if (!(total > 0)) return values.map(() => 0);
  const exact = values.map(v => (v > 0 ? v : 0) / total * 100);
  const shares = exact.map(Math.floor);
  let rest = 100 - shares.reduce((a, b) => a + b, 0);
  const order = exact.map((v, i) => [v - Math.floor(v), i] as const).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
  for (const [, i] of order) { if (rest <= 0) break; shares[i]++; rest--; }
  return shares;
}

/** Index of the point closest to an x position, for pointer-driven tooltips. */
export function nearestIndex(xs: number[], target: number) {
  let best = 0;
  for (let i = 1; i < xs.length; i++) if (Math.abs(xs[i] - target) < Math.abs(xs[best] - target)) best = i;
  return best;
}
