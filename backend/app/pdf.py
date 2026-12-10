"""Downloadable, immutable, self-contained energy cost statement.

The PDF is rendered from a frozen report. Older frozen reports (before the
audit fields existed) must still render: every audit field is optional.
"""
from io import BytesIO
from datetime import datetime
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, CondPageBreak, KeepTogether
from reportlab.graphics.shapes import Drawing, Line, Rect, String
from .engine import parse_time, CASA

GREEN = colors.HexColor('#155e46')
FOREST = colors.HexColor('#246d50')
SAGE = colors.HexColor('#9abf89')
AMBER = colors.HexColor('#e9a45e')
AMBER_INK = colors.HexColor('#8a5a17')
AMBER_BG = colors.HexColor('#fcf5e7')
CRITICAL = colors.HexColor('#a3412a')
INK = colors.HexColor('#172924')
MUTED = colors.HexColor('#64746d')
PALE = colors.HexColor('#eef5ef')
PAPER = colors.HexColor('#f7f9f4')
LINE = colors.HexColor('#dfe7df')
PAGE_W, PAGE_H = A4
LEFT, RIGHT = 42, PAGE_W - 42
CONTENT_W = RIGHT - LEFT
PERIOD_COLORS = {'HC': FOREST, 'HPL': SAGE, 'HP': AMBER}
LABELS = {'HC': 'Heures creuses', 'HPL': 'Heures pleines', 'HP': 'Heures de pointe',
          'subscription': 'Puissance souscrite', 'other': 'Charges fixes'}
SEVERITY = {'critical': 'Critique', 'warning': 'Vigilance', 'info': 'Opportunité'}
# Standard PDF fonts only cover WinAnsi: replace the few symbols they cannot draw.
GLYPHS = str.maketrans({'≈': '~', '→': '->', '−': '-', '₂': '2', '≥': '>=', '≤': '<=', '√': 'racine ',
                        'ᵉ': 'e', ' ': ' ', ' ': ' '})


def number(v, digits=2):
    return 'Indisponible' if v is None else f'{float(v):,.{digits}f}'.replace(',',' ').replace('.',',')


def value(v, digits=1, unit='', missing='Indisponible'):
    """Number with unit, or an explicit missing label."""
    if v is None:
        return missing
    return number(v, digits) + (' ' + unit if unit else '')


def safe(text):
    return str(text).translate(GLYPHS)


def make_pdf(report, invoice_id, pv=None):
    out = BytesIO()
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name='BodyCustom', fontName='Helvetica', fontSize=9, leading=14, textColor=INK, spaceAfter=6))
    styles.add(ParagraphStyle(name='MutedCustom', fontName='Helvetica', fontSize=8, leading=12, textColor=MUTED, spaceAfter=5))
    styles.add(ParagraphStyle(name='CellCustom', fontName='Helvetica', fontSize=8.5, leading=12, textColor=INK))
    styles.add(ParagraphStyle(name='CellRight', parent=styles['CellCustom'], alignment=2))
    styles.add(ParagraphStyle(name='HeaderCell', fontName='Helvetica-Bold', fontSize=7, leading=10, textColor=MUTED))
    styles.add(ParagraphStyle(name='HeaderRight', parent=styles['HeaderCell'], alignment=2))
    styles.add(ParagraphStyle(name='HeadingCustom', fontName='Helvetica-Bold', fontSize=13.5, leading=18, textColor=GREEN,
                              spaceBefore=15, spaceAfter=8))
    styles.add(ParagraphStyle(name='SubHeading', fontName='Helvetica-Bold', fontSize=10, leading=14, textColor=INK,
                              spaceBefore=8, spaceAfter=5))
    styles.add(ParagraphStyle(name='BigCustom', fontName='Helvetica-Bold', fontSize=24, leading=29, textColor=INK, spaceAfter=4))
    # KPI tiles: separate label / figure / caption paragraphs so the large figure never overlaps its label.
    styles.add(ParagraphStyle(name='KpiLabel', fontName='Helvetica-Bold', fontSize=6.5, leading=9, textColor=MUTED, spaceAfter=4))
    styles.add(ParagraphStyle(name='KpiValue', fontName='Helvetica-Bold', fontSize=15, leading=18, textColor=INK))
    styles.add(ParagraphStyle(name='KpiDetail', fontName='Helvetica', fontSize=7, leading=9.5, textColor=MUTED, spaceBefore=2))

    def p(text, kind='BodyCustom'):
        return Paragraph(escape(safe(text)), styles[kind])

    def rich(markup, kind='BodyCustom'):
        # Trusted markup built in this module only; dynamic parts go through esc().
        return Paragraph(markup, styles[kind])

    def esc(text):
        return escape(safe(text))

    def table(rows, widths, header=True, numeric=(), zebra=False, compact=False):
        rendered = []
        for i, row in enumerate(rows):
            cells = []
            for j, c in enumerate(row):
                if i == 0 and header:
                    kind = 'HeaderRight' if j in numeric else 'HeaderCell'
                else:
                    kind = 'CellRight' if j in numeric else 'CellCustom'
                cells.append(p(c, kind))
            rendered.append(cells)
        t = Table(rendered, colWidths=widths, repeatRows=1 if header else 0, hAlign='LEFT')
        pad = 4 if compact else 6
        style = [('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                 ('TOPPADDING', (0, 0), (-1, -1), pad), ('BOTTOMPADDING', (0, 0), (-1, -1), pad),
                 ('LEFTPADDING', (0, 0), (-1, -1), 7), ('RIGHTPADDING', (0, 0), (-1, -1), 7),
                 ('LINEBELOW', (0, 0), (-1, -1), .4, LINE)]
        if header:
            style += [('BACKGROUND', (0, 0), (-1, 0), PALE), ('LINEBELOW', (0, 0), (-1, 0), .8, SAGE)]
        if zebra:
            style += [('BACKGROUND', (0, i), (-1, i), PAPER) for i in range(2 if header else 1, len(rows), 2)]
        t.setStyle(TableStyle(style))
        return t

    def tiles(items, dark_first=False, height=None):
        """One row of KPI tiles: (label, value, unit, detail)."""
        cells = []
        for i, (label, main, unit, detail) in enumerate(items):
            dark = dark_first and i == 0
            colour = '#ffffff' if dark else '#172924'
            soft = '#cfe3c4' if dark else '#64746d'
            cell = [Paragraph(f'<font color="{soft}">{esc(label.upper())}</font>', styles['KpiLabel']),
                    Paragraph(f'<font color="{colour}">{esc(main)}</font>'
                              + (f' <font name="Helvetica" size="8" color="{soft}">{esc(unit)}</font>' if unit else ''), styles['KpiValue'])]
            if detail:
                cell.append(Paragraph(f'<font color="{soft}">{esc(detail)}</font>', styles['KpiDetail']))
            cells.append(cell)
        width = CONTENT_W / len(items)
        t = Table([cells], colWidths=[width - 0.01] * len(items), rowHeights=height, hAlign='LEFT')
        style = [('VALIGN', (0, 0), (-1, -1), 'TOP'), ('BACKGROUND', (0, 0), (-1, -1), PAPER),
                 ('TOPPADDING', (0, 0), (-1, -1), 10), ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
                 ('LEFTPADDING', (0, 0), (-1, -1), 11), ('RIGHTPADDING', (0, 0), (-1, -1), 8),
                 ('LINEAFTER', (0, 0), (-2, -1), 3, colors.white), ('ROUNDEDCORNERS', [5, 5, 5, 5])]
        if dark_first:
            style.append(('BACKGROUND', (0, 0), (0, 0), GREEN))
        t.setStyle(TableStyle(style))
        return t

    def callout(markup, background=AMBER_BG, border=AMBER):
        t = Table([[Paragraph(markup, styles['BodyCustom'])]], colWidths=[CONTENT_W], hAlign='LEFT')
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), background), ('LINEBEFORE', (0, 0), (0, -1), 3, border),
                               ('TOPPADDING', (0, 0), (-1, -1), 8), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                               ('LEFTPADDING', (0, 0), (-1, -1), 11), ('RIGHTPADDING', (0, 0), (-1, -1), 10)]))
        return t

    start = datetime.fromisoformat(report['start_local']) if report.get('start_local') else parse_time(report['start']).astimezone(CASA)
    end = datetime.fromisoformat(report['end_local']) if report.get('end_local') else parse_time(report['end']).astimezone(CASA)
    status = report.get('status', 'Facture énergétique estimative')
    demo = report.get('mode') == 'demo'
    baseload = report.get('baseload_audit') or {}
    demand = report.get('demand_analysis') or {}
    simulation = report.get('tariff_simulation') or {}
    insights = report.get('audit_insights') or []
    has_audit = bool(baseload or demand or simulation)

    # ---------- Cover: identity, period and headline figures ----------
    co2 = report.get('co2_kg')
    co2_text, co2_unit = ('Indisponible', '') if co2 is None else (
        (number(float(co2) / 1000, 2), 't CO2e') if float(co2) >= 1000 else (number(co2, 0), 'kg CO2e'))
    share = baseload.get('off_hours_share_percent')
    story = [Spacer(1, 52),
             p('Facture énergétique', 'BigCustom'),
             rich(f'<font color="#155e46"><b>{esc(status)}</b></font> · ENSAM Meknès - Département Forge &amp; Fonderie'),
             p(f'Du {start:%d/%m/%Y %H:%M} au {end:%d/%m/%Y %H:%M} (fin exclusive) · Fuseau Africa/Casablanca · Devise MAD', 'MutedCustom'),
             p('Compteur : Schneider PowerLogic PM5110 | Périmètre réel à confirmer | '
               + ('Données entièrement simulées' if demo else 'Données issues du flux PM5110'), 'MutedCustom'),
             Spacer(1, 10),
             tiles([('Coût calculé', number(report['total_mad']), 'MAD', 'Total ' + ('calculé' if report.get('cost_complete') else 'partiel')),
                    ('Énergie connue', number(report['energy_kwh']), 'kWh', 'Différences d’index'),
                    ('Couverture temporelle', number(report['coverage_percent']), '%', 'Temps couvert par les relevés')],
                   dark_first=True),
             Spacer(1, 6),
             tiles([('Facteur de charge', value(demand.get('load_factor'), 2, missing='n.d.'), '',
                     'Moyenne / pic 10 min' if demand.get('load_factor') is not None else 'Période interrompue' if demand else 'Non calculé'),
                    ('Pic 10 min', value(demand.get('peak_10min_kw'), 1, missing='n.d.'), 'kW' if demand.get('peak_10min_kw') is not None else '',
                     value(demand.get('peak_10min_kva'), 1, 'kVA', missing='')),
                    ('Part hors exploitation', value(share, 1, missing='n.d.'), '%' if share is not None else '', 'Énergie hors horaires' if baseload else 'Non calculée'),
                    ('Empreinte carbone', co2_text, co2_unit, 'Facteur configuré' if co2 is not None else 'Non calculée')]),
             p('01 / Détail des charges', 'HeadingCustom')]
    rows = [['POSTE / VERSION', 'ÉNERGIE kWh', 'PRIX MAD/kWh', 'HT MAD', 'TVA MAD', 'TTC MAD']]
    for l in report['lines']:
        rows.append([LABELS.get(l['period'], l['period']) + ' / v' + str(l['version_id']),
                     number(l['energy_kwh']) if l['energy_kwh'] is not None else '-',
                     (number(l['rate'], 4) + (' TTC' if l.get('prices_include_vat') else ' HT')) if l['rate'] is not None else '-',
                     number(l['net']), number(l['tax']), number(l['total'])])
    story.append(table(rows, [138, 72, 92, 70, 66, 73], numeric=(1, 2, 3, 4, 5), zebra=True))
    totals = Table([[p('TOTAL HT', 'HeaderCell'), p('TVA', 'HeaderCell'), p('TOTAL ' + ('CALCULÉ' if report.get('cost_complete') else 'PARTIEL'), 'HeaderCell')],
                    [p(number(report['net_mad']) + ' MAD'), p(number(report['tax_mad']) + ' MAD'),
                     rich(f'<font name="Helvetica-Bold" size="12" color="#155e46">{number(report["total_mad"])} MAD</font>')]],
                   colWidths=[CONTENT_W / 3] * 3, hAlign='LEFT')
    totals.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), PAPER), ('LINEABOVE', (0, 0), (-1, 0), .8, GREEN),
                                ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                                ('LEFTPADDING', (0, 0), (-1, -1), 8)]))
    story.extend([Spacer(1, 8), totals])
    if not report.get('cost_complete'):
        story.append(p('TOTAL PARTIEL : les intervalles non répartis ou non couverts ne sont pas facturés. Ce total ne représente pas le coût complet de la période.', 'MutedCustom'))
    story.extend([p('02 / Index et consommation', 'HeadingCustom'),
                  p(f"Index initial disponible : {number(report.get('initial_index'), 3)} kWh - {report.get('initial_index_at') or '-'}"),
                  p(f"Index final disponible : {number(report.get('final_index'), 3)} kWh - {report.get('final_index_at') or '-'}"),
                  p('Les horodatages d’index ci-dessus sont en UTC. Les limites de période sans index exact sont estimées et signalées.', 'MutedCustom'),
                  p('Énergie proratisée aux limites : ' + number(report.get('estimated_boundary_kwh', 0), 3) + ' kWh.', 'MutedCustom')])
    reconciliation = report.get('energy_reconciliation')
    energy_rows = [
        ['Rapprochement des index', 'Énergie (kWh)'],
        ['Total connu d’après les index', number(report['energy_kwh'], 3)],
        ['Énergie répartie par plage tarifaire', number(report['allocated_energy_kwh'], 3)],
        ['Énergie connue non répartie', number(report['unallocated_energy_kwh'], 3)],
    ]
    if reconciliation:
        energy_rows.append(['Dont intervalles de plus de 120 s', number(reconciliation['long_gap_kwh'], 3)])
        if float(reconciliation['other_unallocated_kwh']):
            energy_rows.append(['Dont énergie sans tarif applicable', number(reconciliation['other_unallocated_kwh'], 3)])
    story.extend([
        table(energy_rows, [351, 160], numeric=(1,)),
        p('Le total connu est la somme de l’énergie répartie et de l’énergie connue non répartie.', 'MutedCustom'),
    ])
    indicative = reconciliation.get('indicative_cost_mad') if reconciliation else None
    if indicative:
        story.append(p(f"Fourchette indicative non facturée : {number(indicative['minimum'])} à "
                       f"{number(indicative['maximum'])} MAD TTC, aux tarifs extrêmes de la période. "
                       "Elle ne modifie pas le total calculé.", 'MutedCustom'))

    # ---------- Method & traceability ----------
    # Start the method part on a fresh page only when the remaining space is too short for its chart.
    story.extend([CondPageBreak(300), Spacer(1, 6), p('Méthode & traçabilité', 'BigCustom'), p('03 / Profil de consommation', 'HeadingCustom')])
    points = report.get('series') or []
    if points:
        # At most 60 labelled-independent bars, readable across long date ranges.
        stride = max(1, (len(points) + 59) // 60)
        vals = [sum(float(x['energy_kwh'] or 0) for x in points[i:i + stride]) for i in range(0, len(points), stride)]
        drawing = Drawing(CONTENT_W, 160)
        maximum = max(vals) or 1
        base, top = 22, 128
        for k in range(4):
            y = base + (top - base) * k / 3
            drawing.add(Line(30, y, CONTENT_W, y, strokeColor=LINE, strokeWidth=.5, strokeDashArray=None if k == 0 else [2, 3]))
            drawing.add(String(26, y - 3, number(maximum * k / 3, 0), fontName='Helvetica', fontSize=6.5, fillColor=MUTED, textAnchor='end'))
        span = (CONTENT_W - 34) / len(vals)
        for i, val in enumerate(vals):
            drawing.add(Rect(34 + i * span, base, max(1.5, span - 2.5), val / maximum * (top - base),
                             fillColor=FOREST, strokeColor=None))
        drawing.add(String(30, 146, 'Consommation répartie (kWh), agrégée sur la période', fontName='Helvetica-Bold', fontSize=8.5, fillColor=INK))
        drawing.add(String(34, 8, start.strftime('%d/%m/%Y'), fontName='Helvetica', fontSize=7, fillColor=MUTED))
        drawing.add(String(CONTENT_W, 8, end.strftime('%d/%m/%Y'), fontName='Helvetica', fontSize=7, fillColor=MUTED, textAnchor='end'))
        story.append(drawing)
    story.extend([p('04 / Sources tarifaires et contrat', 'HeadingCustom')])
    used_ids = {l['version_id'] for l in report['lines']}
    for v in report.get('tariff_versions', []):
        if v['id'] not in used_ids:
            continue
        story.extend([p(f"Version {v['id']} - effet UTC {v['effective_at']}"),
                      p(v['provider'] + ' | ' + v['contract'], 'MutedCustom'), p('Source : ' + v['source'], 'MutedCustom'),
                      p('Charges partagées : ' + v.get('fixed_allocation', '-'), 'MutedCustom')])
    story.extend([p('05 / Calcul et limites', 'HeadingCustom'), p(report.get('method', '-')),
                  p('Version des règles IANA : ' + report.get('tzdata_version', 'non enregistrée'), 'MutedCustom')])
    story.extend(p('- ' + s, 'MutedCustom') for s in report.get('limitations', []))
    story.append(p('Les moyennes de PF instantané ne constituent pas un PF de facturation. Les pénalités PF et dépassements de puissance '
                   'ne sont jamais ajoutés au total : ils figurent uniquement dans la simulation indicative de la section 06.', 'MutedCustom'))

    # ---------- 06 / Audit synthesis ----------
    # The audit synthesis reads as one block: start it on a new page unless most of it fits.
    story.extend([CondPageBreak(420), p('06 / Synthèse d’audit & recommandations', 'HeadingCustom')])
    if not has_audit:
        story.append(callout('<b>Synthèse d’audit non disponible pour cette facture figée.</b> Elle a été générée avant '
                             'l’introduction des indicateurs d’audit. Ses montants et index restent inchangés.',
                             background=PAPER, border=SAGE))
    else:
        story.append(p('Indicateurs calculés sur les mêmes mesures que la facture. Les économies et pénalités ci-dessous sont '
                       'des scénarios indicatifs : elles ne modifient jamais le total calculé.'
                       + (' Empreinte carbone : ' + report['co2_basis'] if report.get('co2_basis') else ''), 'MutedCustom'))
        if baseload:
            anomalies = baseload.get('standby_anomalies_count')
            story.append(KeepTogether([
                p('Talon énergétique et veille hors exploitation', 'SubHeading'),
                table([['Indicateur', 'Valeur', 'Lecture'],
                       ['Puissance de veille', value(baseload.get('standby_kw'), 1, 'kW'), '10e centile des puissances hors exploitation'],
                       ['Énergie hors exploitation', value(baseload.get('off_hours_energy_kwh'), 0, 'kWh')
                        + (f' ({number(share, 1)} %)' if share is not None else ''), 'Part de l’énergie répartie hors horaires'],
                       ['Coût de l’énergie hors exploitation', value(baseload.get('off_hours_cost_mad'), 2, 'MAD'), 'Lignes d’énergie TTC, charges fixes exclues'],
                       ['Projection annuelle', value(baseload.get('annualized_off_hours_cost_mad'), 0, 'MAD/an', missing='Non projetée'),
                        baseload.get('annualization_note') or '-'],
                       ['Relevés anormaux en veille', '-' if anomalies is None else f"{anomalies} / {baseload.get('off_hours_samples', 0)}",
                        'Puissance > 2 x veille et > veille + 5 kW']],
                      [150, 105, CONTENT_W - 255], numeric=(1,), zebra=True, compact=True)]))
        if demand:
            peaks = demand.get('top_peaks') or []
            peak_text = ' ; '.join(f"{datetime.fromisoformat(item['timestamp_local']):%d/%m %H:%M} : {number(item['power_10min_kw'], 1)} kW"
                                   for item in peaks[:3]) or 'Aucune fenêtre de 10 min complète'
            story.append(KeepTogether([
                p('Demande et facteur de charge', 'SubHeading'),
                table([['Indicateur', 'Valeur', 'Lecture'],
                       ['Pic glissant 10 min', value(demand.get('peak_10min_kw'), 1, 'kW') + ' / ' + value(demand.get('peak_10min_kva'), 1, 'kVA'),
                        'Moyenne glissante pondérée sur 10 min'],
                       ['Pointe instantanée', value(demand.get('peak_instant_kw'), 1, 'kW'), 'Plus forte mesure ponctuelle'],
                       ['Facteur de charge', value(demand.get('load_factor'), 2, missing='Indisponible'),
                        'Puissance moyenne / pic 10 min' if demand.get('load_factor') is not None else 'Période interrompue : moyenne non établie'],
                       ['Trois plus forts pics', '', peak_text]],
                      [150, 105, CONTENT_W - 255], numeric=(1,), zebra=True, compact=True)]))
        if simulation:
            pf = simulation.get('equivalent_pf')
            basis = {'metered_kvarh': 'énergie réactive mesurée (kVARh)', 'indicative_pq': 'estimation indicative P/Q'}.get(
                simulation.get('pf_basis'), 'base indisponible')
            amount_basis = simulation.get('amount_basis', 'HT')
            story.append(KeepTogether([
                p('Simulation tarifaire MT - indicative, hors total', 'SubHeading'),
                table([['Grandeur simulée', 'Valeur', 'Base'],
                       ['Facteur de puissance équivalent', value(pf, 3), basis],
                       ['Pénalité PF simulée', value(simulation.get('pf_penalty_mad'), 2, 'MAD ' + amount_basis, missing='Non simulée'),
                        'Formule du cours si activée dans le tarif'],
                       ['Dépassement de puissance simulé', value(simulation.get('exceedance_mad'), 2, 'MAD ' + amount_basis, missing='Non simulé'),
                        'Pointe 10 min kVA vs puissance souscrite']],
                      [150, 105, CONTENT_W - 255], numeric=(1,), compact=True),
                Spacer(1, 6),
                callout(f'<b>Montants indicatifs, exclus du total calculé de {number(report["total_mad"])} MAD.</b> '
                        + esc(simulation.get('note', '')))]))
        story.append(p('Pistes d’action prioritaires', 'SubHeading'))
        if insights:
            quantified = [float(item['estimated_annual_savings_mad']) for item in insights
                          if item.get('estimated_annual_savings_mad') is not None and float(item['estimated_annual_savings_mad']) > 0]
            rows = [['Priorité', 'Piste d’action', 'Économie annuelle estimée', 'Base du chiffrage']]
            for item in insights[:5]:
                saving = item.get('estimated_annual_savings_mad')
                rows.append([SEVERITY.get(item.get('severity'), '-'), item.get('title', '-'),
                             value(saving, 0, 'MAD/an', missing='Non chiffrée'), item.get('basis', '-')])
            story.append(table(rows, [62, 150, 92, CONTENT_W - 304], numeric=(2,), zebra=True, compact=True))
            if quantified:
                story.append(p(f'Somme indicative des {len(quantified)} piste(s) chiffrée(s) : {number(sum(quantified), 0)} MAD/an. '
                               'Les scénarios peuvent se recouper ; à confirmer par une étude de faisabilité.', 'MutedCustom'))
        else:
            story.append(p('Aucune piste prioritaire détectée sur cette période.', 'MutedCustom'))

    # ---------- 07 / Optional PV annex (upstream production, never part of the bill) ----------
    if pv:
        measured, estimated = pv.get('measured_kwh') or 0, pv.get('estimated_kwh') or 0
        story.extend([CondPageBreak(330), p('07 / Production photovoltaïque - annexe hors facture', 'HeadingCustom'),
                      callout('<b>Annexe informative.</b> ' + esc(pv.get('provenance', ''))
                              + ' Les montants ci-dessus et le total calculé ne sont pas modifiés.',
                              background=PAPER, border=SAGE),
                      Spacer(1, 8),
                      tiles([('Production PV', number(pv.get('pv_kwh')), 'kWh',
                              f'Mesuré {number(measured)} · reconstitué {number(estimated)}'),
                             ('Couverture solaire', value(pv.get('coverage_percent'), 1, missing='n.d.'),
                              '%' if pv.get('coverage_percent') is not None else '', 'PV amont ÷ conso. PM5110'),
                             ('Coût évité estimé', number(pv.get('avoided_cost_mad')), 'MAD', 'Tarif TTC par plage'),
                             ('CO2 évité', number(pv.get('avoided_co2_kg'), 0), 'kg',
                              f"{number(pv.get('co2_factor_kg_kwh'), 2)} kg/kWh")]),
                      Spacer(1, 6)])
        periods = pv.get('avoided_by_period_kwh') or {}
        rows = [['Indicateur PV', 'Valeur', 'Provenance / méthode'],
                ['Énergie PV mesurée (MQTT / import)', value(measured, 2, 'kWh'), 'Onduleur Huawei SUN2000, flux PvEnsam[9]'],
                ['Énergie PV reconstituée', value(estimated, 2, 'kWh'),
                 'Irradiance Open-Meteo calibrée' + (f" (k_eff {number((pv.get('calibration') or {}).get('k_eff_kwp'), 2)} kWp)"
                                                    if (pv.get('calibration') or {}).get('k_eff_kwp') else '')],
                ['Pic de production', value(pv.get('peak_kw'), 2, 'kW'),
                 {'measured': 'mesuré', 'estimated': 'reconstitué'}.get(pv.get('peak_source'), '-')],
                ['Répartition HC / HPL / HP', ' / '.join(number(periods.get(c), 1) for c in ('HC', 'HPL', 'HP')) + ' kWh',
                 'Mêmes plages horaires que la facture'],
                ['Santé onduleur vs campus', value((pv.get('fleet') or {}).get('health_pct'), 1, '%', missing='n.d.'),
                 'Forge ÷ moyenne des 9 autres onduleurs'],
                ['Alertes de sous-performance', str(pv.get('anomaly_count', 0)), pv.get('anomaly_rule', '-')]]
        story.append(table(rows, [170, 110, CONTENT_W - 280], numeric=(1,), zebra=True, compact=True))
        if estimated:
            story.append(p('Les kWh reconstitués proviennent d’un modèle d’irradiance calibré sur les mesures; ce ne sont pas '
                           'des mesures. Ils sont signalés séparément et ne servent à aucun calcul de facture.', 'MutedCustom'))

    def first_page(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(GREEN)
        canvas.rect(0, PAGE_H - 92, PAGE_W, 92, stroke=0, fill=1)
        canvas.setFillColor(AMBER)
        canvas.rect(0, PAGE_H - 95, PAGE_W, 3, stroke=0, fill=1)
        canvas.setFillColor(colors.white)
        canvas.setFont('Helvetica-Bold', 15)
        canvas.drawString(LEFT, PAGE_H - 44, 'FORGE / ÉNERGIE')
        canvas.setFillColor(colors.HexColor('#cfe3c4'))
        canvas.setFont('Helvetica', 8.5)
        canvas.drawString(LEFT, PAGE_H - 60, 'Intelligence énergétique · ENSAM Meknès · Département Forge & Fonderie')
        canvas.setFont('Helvetica-Bold', 8)
        canvas.setFillColor(colors.white)
        canvas.drawRightString(RIGHT, PAGE_H - 44, 'SIMULATION' if status.startswith('Simulation') else 'ESTIMATION')
        canvas.setFont('Helvetica', 8)
        canvas.setFillColor(colors.HexColor('#cfe3c4'))
        canvas.drawRightString(RIGHT, PAGE_H - 60, 'Référence ' + invoice_id)
        canvas.restoreState()
        footer(canvas, doc)

    def later_pages(canvas, doc):
        canvas.saveState()
        canvas.setFont('Helvetica-Bold', 7.5)
        canvas.setFillColor(GREEN)
        canvas.drawString(LEFT, PAGE_H - 30, 'FORGE / ÉNERGIE')
        canvas.setFont('Helvetica', 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawRightString(RIGHT, PAGE_H - 30, f'{status} · {start:%d/%m/%Y} - {end:%d/%m/%Y}')
        canvas.setStrokeColor(LINE)
        canvas.line(LEFT, PAGE_H - 37, RIGHT, PAGE_H - 37)
        canvas.restoreState()
        footer(canvas, doc)

    def footer(canvas, doc):
        canvas.setStrokeColor(LINE)
        canvas.line(LEFT, 38, RIGHT, 38)
        canvas.setFillColor(MUTED)
        canvas.setFont('Helvetica', 7.5)
        canvas.drawString(LEFT, 25, 'FORGE ÉNERGIE / ENSAM MEKNÈS / ' + invoice_id)
        canvas.drawRightString(RIGHT, 25, 'Page ' + str(doc.page))

    doc = SimpleDocTemplate(out, pagesize=A4, rightMargin=42, leftMargin=42, topMargin=50, bottomMargin=51,
                            title='Simulation de facture énergétique - Forge & Fonderie', author='Projet Prof Hafiane')
    doc.build(story, onFirstPage=first_page, onLaterPages=later_pages)
    return out.getvalue()
