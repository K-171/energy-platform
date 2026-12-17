// Wave 1 engineering views: payload types and pure presentation helpers.
// No runtime imports, so the Node test runner can transpile and exercise this module alone.

export type Tone = 'green' | 'amber' | 'critical' | 'neutral';
type Num = number | string;

export type Capability = { available: boolean; samples?: number; source?: string; reason?: string };
export type UnbalanceStat =
  | { available: false; reason: string }
  | { available: true; p95_percent: number; max_percent: number; max_at_local: string; samples: number;
      limit_percent: number; flag: boolean; first_local: string; last_local: string; condition: string };
export type MonthlySurcharge = {
  month: string; active_kwh: number; inductive_kvarh: number; capacitive_kvarh: number; cos_phi_onee: number | null;
  tan_phi_onee: number | null; energy_base_ht_mad: Num; surcharge_mad: Num | null; covered_hours: number;
};
export type ThdPhase = { phase: string; p95_pct: number; max_pct: number; max_at_local: string; samples: number };
export type ThdStat =
  | { available: false; reason: string }
  | { available: true; phases: ThdPhase[]; p95_pct: number; p95_phase: string; max_pct: number; max_phase: string;
      max_at_local: string; samples: number; basis?: string; status?: 'ok' | 'warning' | 'critical' };
export type Harmonics =
  | { available: false; reason: string }
  | { available: true; reference_pct: number; warning_pct: number; current_high_pct: number; current_min_kw: number;
      voltage: ThdStat; current: ThdStat; idle_samples: number; samples: number; first_local: string; last_local: string;
      sampling: string; window_days: number };
export type PowerQuality = {
  available: boolean; reason?: string; capabilities: Record<string, Capability>;
  voltage_unbalance: UnbalanceStat; current_unbalance: UnbalanceStat; harmonics?: Harmonics;
  settings: { pf_threshold: number; target_pf: number; capex_mad_per_kvar: number };
  energy_weighted?: {
    active_kwh: number; inductive_kvarh: number; capacitive_kvarh: number; metered_reactive_kvarh: number | null;
    cos_phi_onee: number | null; tan_phi_onee: number | null; cos_phi_all_reactive: number | null;
    dominant_reactive: 'capacitive' | 'inductive'; basis: string;
  };
  operating_hours?: { active_hours: number; below_threshold_hours: number; below_threshold_any_sign_hours: number; active_threshold_kw: number };
  surcharge?: { monthly: MonthlySurcharge[]; period_mad: Num; annualized_mad: Num; covered_days: number; synthetic_tariff: boolean; formula: string };
  capacitor_bank?: {
    p_ref_kw: number | null; p_ref_basis: string; tan_phi_1: number | null; tan_phi_2: number; target_pf: number;
    qc_kvar: number | null; formula: string; capex_mad: Num | null; payback_years: number | null;
    qc_if_sign_inverted_kvar: number | null; verdict: string; harmonic_risk?: boolean | null;
    steps: { step_kvar: number; steps: number; installed_kvar: number; composition: string; note: string } | null;
  };
  note?: string;
};
export type DemandPeak10 = { start_local: string; end_local: string; p_10min_kw: number; s_10min_kva: number | null; period: string | null };
export type SweepRow = { subscribed_kva: number; fixed_mad: Num; overrun_mad: Num; total_mad: Num };
export type DemandContract = {
  available: boolean; reason?: string; windows: number; incomplete_windows_excluded: number; method: string;
  meter_max_demand: { kw: number; meter_local_time: string | null; read_at: string; note: string } | null;
  top_peaks?: DemandPeak10[]; load_duration_curve?: { percent_time: number; p_kw: number; s_kva: number | null }[];
  peak_10min_kw?: number; peak_10min_kva?: number | null; monthly_peaks?: { month: string; peak: number }[];
  subscribed_power?: {
    basis: 'kVA' | 'kW'; peak: number; premium_mad_per_kva_year: Num; premium_source: string; overrun_coefficient: Num;
    sweep: SweepRow[]; optimal_kva: number; optimal: SweepRow; assumptions: string[]; formula: string;
    current: (SweepRow & { savings_vs_optimal_mad: Num }) | null;
  };
};
export type Strategy = 'autoconsommation_pv' | 'ecretage_pointe' | 'arbitrage_hc_hp';
export type BessForm = {
  capacity_kwh: string; max_power_kw: string; roundtrip_efficiency: string; soc_min_pct: string; soc_max_pct: string;
  strategy: Strategy; shift_peak_pct: string; capex_mad_per_kwh: string; include_estimated: boolean;
};
export type BessResult = {
  available: boolean; reason?: string;
  parameters: Record<string, unknown> & { peak_threshold_kw: number | null; capex_mad_per_kwh: number };
  coverage: { measured_minutes: number; period_minutes: number; days: number; pv_measured_minutes: number;
              pv_estimated_minutes: number; include_estimated: boolean; pv_note: string };
  kpis: {
    pv_kwh: number; export_before_kwh: number; export_after_kwh: number; self_consumption_gain_kwh: number;
    self_consumption_before_pct: number | null; self_consumption_after_pct: number | null; self_consumption_gain_pct: number | null;
    peak_10min_before_kw: number; peak_10min_after_kw: number; peak_shaving_kw: number;
    grid_import_before_kwh: number; grid_import_after_kwh: number; cost_before_mad: Num; cost_after_mad: Num;
    shifted_kwh: number; shift_unplaced_kwh: number; annual_savings_mad: Num; annual_savings_battery_only_mad: Num;
    annual_savings_shift_only_mad: Num; capex_mad: Num; payback_years: number | null; npv_10y_mad: Num;
    discount_rate: number; cycles_equivalent: number;
  };
  physics: { charged_kwh: number; discharged_kwh: number; delta_stored_kwh: number; conservation_error_kwh: number;
             soc_min_observed_pct: number; soc_max_observed_pct: number; max_battery_power_kw: number; convention: string };
  series: { t: string; grid_before_kw: number; grid_after_kw: number; soc_pct: number | null }[];
  architecture_note: string; tariff_note: string;
};
export type CusumDay = {
  day: string; operating_day: boolean; energy_kwh: number | null; coverage: number; valid: boolean; reason: string | null;
  reference?: boolean; baseline_kwh?: number | null; residual_kwh?: number | null; cusum_kwh?: number;
};
export type Cusum = {
  available: boolean; reason?: string; days: CusumDay[]; valid_days: number; method: string;
  baseline?: { window: 'first_half' | 'explicit'; first_day: string; last_day: string; days: number; model: string;
               operating_day_kwh: number | null; rest_day_kwh: number | null; r2: number | null; residual_std_kwh: number | null };
  cusum_final_kwh?: number; drift_after_baseline_kwh?: number; verdict?: string; reading?: string;
};
export type Badge = 'ok' | 'warning' | 'critical' | 'unknown';
export type SystemHealth = {
  status: Badge; badges: Record<string, Badge>; thresholds: Record<string, [number, number]>;
  cpu_temp_c: number | null; ram_used_pct: number | null; ram_available_mb: number | null; disk_used_pct: number | null;
  disk_free_gb: number | null; db_size_mb: number | null; process_rss_mb: number | null; pm5110_last_utc: string | null;
  pm5110_age_s: number | null; pv_mqtt_connected: boolean | null; pv_mqtt_status: string; pv_mqtt_age_s: number | null;
  uptime_s: number | null; process_uptime_s: number; platform: string; server_time: string;
};
export type EngineeringSettings = {
  eng_target_pf: number; eng_pf_threshold: number; eng_kva_premium_mad: number | null; eng_overrun_coefficient: number;
  eng_subscribed_kva: number | null; eng_battery_capex_mad_per_kwh: number; eng_capacitor_capex_mad_per_kvar: number;
};

export const NOT_MEASURED = 'Non mesuré par l’acquisition actuelle';

export const strategyLabel: Record<Strategy, string> = {
  autoconsommation_pv: 'Autoconsommation PV',
  ecretage_pointe: 'Écrêtage de pointe',
  arbitrage_hc_hp: 'Arbitrage HC → HP',
};

export const defaultBessForm: BessForm = {
  capacity_kwh: '10', max_power_kw: '3', roundtrip_efficiency: '0.90', soc_min_pct: '10', soc_max_pct: '90',
  strategy: 'autoconsommation_pv', shift_peak_pct: '0', capex_mad_per_kwh: '', include_estimated: true,
};

/** Same safe bounds as engineering.BessRequest on the server. */
export const bessBounds: Record<Exclude<keyof BessForm, 'strategy' | 'include_estimated' | 'capex_mad_per_kwh'>, [number, number, string]> = {
  capacity_kwh: [1, 100, 'La capacité'],
  max_power_kw: [0.5, 50, 'La puissance maximale'],
  roundtrip_efficiency: [0.7, 0.98, 'Le rendement aller-retour'],
  soc_min_pct: [5, 40, 'Le SoC minimal'],
  soc_max_pct: [60, 100, 'Le SoC maximal'],
  shift_peak_pct: [0, 60, 'La part décalée'],
};

export function bessError(form: BessForm): string {
  for (const [key, [low, high, label]] of Object.entries(bessBounds)) {
    const text = String(form[key as keyof BessForm]).trim();
    const value = Number(text);
    if (!text || !Number.isFinite(value) || value < low || value > high)
      return `${label} doit être comprise entre ${String(low).replace('.', ',')} et ${String(high).replace('.', ',')}.`;
  }
  const capex = form.capex_mad_per_kwh.trim();
  if (capex && !(Number(capex) >= 0 && Number(capex) <= 100000)) return 'Le coût batterie doit être compris entre 0 et 100 000 MAD/kWh.';
  return '';
}

export function bessBody(form: BessForm, start: string, end: string, mode: string) {
  const body: Record<string, unknown> = { mode, start_date: start, end_date: end, strategy: form.strategy,
    include_estimated: form.include_estimated };
  for (const key of Object.keys(bessBounds)) body[key] = Number(form[key as keyof BessForm]);
  if (form.capex_mad_per_kwh.trim()) body.capex_mad_per_kwh = Number(form.capex_mad_per_kwh);
  return body;
}

/** The simulation is capped at 60 days: longer selections keep their last 60 days. */
export function bessPeriod(start: string, end: string): { start: string; end: string; clipped: boolean } {
  const first = Date.parse(start + 'T00:00:00Z'), last = Date.parse(end + 'T00:00:00Z');
  if (!Number.isFinite(first) || !Number.isFinite(last)) return { start, end, clipped: false };
  const days = Math.round((last - first) / 86400000) + 1;
  if (days <= 60) return { start, end, clipped: false };
  return { start: new Date(last - 59 * 86400000).toISOString().slice(0, 10), end, clipped: true };
}

export function badgeTone(badge: Badge | string | null | undefined): Tone {
  return badge === 'ok' ? 'green' : badge === 'warning' ? 'amber' : badge === 'critical' ? 'critical' : 'neutral';
}

export const badgeLabel: Record<Badge, string> = { ok: 'Normal', warning: 'À surveiller', critical: 'Critique', unknown: 'Non disponible' };

/** "45 s", "12 min", "3 h 05", "4 j 2 h". */
export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return '—';
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ${String(minutes % 60).padStart(2, '0')}`;
  return `${Math.floor(hours / 24)} j ${hours % 24} h`;
}

/** Linear map of a value range onto [pixelLow, pixelHigh]. */
export function scale(domainLow: number, domainHigh: number, pixelLow: number, pixelHigh: number) {
  const span = domainHigh - domainLow || 1;
  return (value: number) => pixelLow + (value - domainLow) / span * (pixelHigh - pixelLow);
}

/** SVG polyline path; null values break the line instead of being drawn as zero. */
export function linePath(points: { x: number; y: number | null }[]): string {
  let d = '', open = false;
  for (const p of points) {
    if (p.y === null || !Number.isFinite(p.y)) { open = false; continue; }
    d += (open ? ' L' : ' M') + p.x.toFixed(1) + ',' + p.y.toFixed(1);
    open = true;
  }
  return d.trim();
}

/** Colour of a cos φ against the ONEE threshold and the target. */
export function pfTone(pf: number | null | undefined, threshold: number, target: number): Tone {
  if (pf === null || pf === undefined) return 'neutral';
  return pf < threshold ? 'critical' : pf < target ? 'amber' : 'green';
}

/** Month label "2026-11" → "nov. 2026". */
export function monthLabel(month: string): string {
  const [year, value] = month.split('-').map(Number);
  const names = ['janv.', 'févr.', 'mars', 'avr.', 'mai', 'juin', 'juil.', 'août', 'sept.', 'oct.', 'nov.', 'déc.'];
  return names[value - 1] ? `${names[value - 1]} ${year}` : month;
}

/* ------------------------------------------------------------------ THD ---- */

type Measurements = Record<string, number | string | null | undefined> | null | undefined;

/** Per-phase THD rows of the live table: [label, key prefix, key suffix, unit]. */
export const THD_ROWS = [
  ['THD courant', 'thd_current_l', '_pct', '%'],
  ['THD tension phase-neutre', 'thd_voltage_l', '_n_pct', '%'],
] as const;

/** Only the THD rows the live snapshot actually carries (a number on at least one phase). */
export function thdRows(measurements: Measurements) {
  return THD_ROWS.filter(([, prefix, suffix]) =>
    [1, 2, 3].some(i => typeof measurements?.[prefix + i + suffix] === 'number'));
}

/** Tile tone from the voltage THD status (P95 vs 5 % / EN 50160 8 %). */
export function thdTone(harmonics: Harmonics | undefined): Tone {
  if (!harmonics?.available || !harmonics.voltage.available) return 'neutral';
  const status = harmonics.voltage.status;
  return status === 'critical' ? 'critical' : status === 'warning' ? 'amber' : 'green';
}

export function thdVerdict(harmonics: Harmonics | undefined): string | null {
  if (!harmonics?.available) return null;
  if (!harmonics.voltage.available) return 'THD tension non relevé';
  const status = harmonics.voltage.status;
  return status === 'critical' ? 'Au-delà de la référence EN 50160'
    : status === 'warning' ? 'Distorsion à surveiller' : 'Distorsion faible';
}

/** "V1 1,8 · V2 1,5 · V3 1,9 %" from the per-phase P95 values. */
export function thdPhases(stat: ThdStat, digits = 1): string {
  if (!stat.available) return '';
  return stat.phases.map(p => `${p.phase} ${p.p95_pct.toLocaleString('fr-FR', { maximumFractionDigits: digits })}`)
    .join(' · ') + ' %';
}
