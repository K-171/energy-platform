export function tariffLabels(tariff: { synthetic: boolean } | null | undefined) {
  if (!tariff) return { schedule: 'Aucun tarif actuel', badge: 'Aucun tarif actuel' };
  return tariff.synthetic
    ? { schedule: 'Horaires fictifs de démonstration', badge: 'Tarif actuel fictif' }
    : { schedule: 'Horaires du tarif actuel déclaré', badge: 'Tarif actuel déclaré' };
}

export function vatPercentage(rate: string) {
  return String(Number((Number(rate) * 100).toFixed(2)));
}

export function vatRate(percentage: string) {
  return String(Number((Number(percentage) / 100).toFixed(4)));
}
