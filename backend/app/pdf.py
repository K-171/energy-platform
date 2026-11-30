"""Downloadable, immutable, self-contained energy cost statement."""
from io import BytesIO
from datetime import datetime
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_RIGHT
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, KeepTogether
from reportlab.graphics.shapes import Drawing, Rect, String
from .engine import parse_time, CASA

GREEN=colors.HexColor('#155e46')
INK=colors.HexColor('#172924')
MUTED=colors.HexColor('#64746d')
PALE=colors.HexColor('#eef5ef')


def number(v, digits=2):
    return 'Indisponible' if v is None else f'{float(v):,.{digits}f}'.replace(',',' ').replace('.',',')


def make_pdf(report, invoice_id):
    out=BytesIO()
    styles=getSampleStyleSheet()
    styles.add(ParagraphStyle(name='BodyCustom',fontName='Helvetica',fontSize=9,leading=14,textColor=INK,spaceAfter=6))
    styles.add(ParagraphStyle(name='MutedCustom',fontName='Helvetica',fontSize=8,leading=12,textColor=MUTED,spaceAfter=5))
    styles.add(ParagraphStyle(name='HeadingCustom',fontName='Helvetica-Bold',fontSize=15,leading=20,textColor=GREEN,spaceBefore=15,spaceAfter=10))
    styles.add(ParagraphStyle(name='BigCustom',fontName='Helvetica-Bold',fontSize=25,leading=30,textColor=INK,spaceAfter=8))
    def p(text,kind='BodyCustom'):
        return Paragraph(escape(str(text)),styles[kind])
    def table(rows,widths,header=True):
        rendered=[[p(c,'MutedCustom' if i==0 and header else 'BodyCustom') for c in row] for i,row in enumerate(rows)]
        t=Table(rendered,colWidths=widths,repeatRows=1 if header else 0,hAlign='LEFT')
        t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),PALE if header else colors.white),('VALIGN',(0,0),(-1,-1),'TOP'),
                              ('TOPPADDING',(0,0),(-1,-1),9),('BOTTOMPADDING',(0,0),(-1,-1),7),
                              ('LINEBELOW',(0,0),(-1,-1),.4,colors.HexColor('#dfe7df'))]))
        return t
    start=datetime.fromisoformat(report['start_local']) if report.get('start_local') else parse_time(report['start']).astimezone(CASA)
    end=datetime.fromisoformat(report['end_local']) if report.get('end_local') else parse_time(report['end']).astimezone(CASA)
    story=[p('FORGE / ÉNERGIE','HeadingCustom'),p('Facture énergétique','BigCustom'),p(report['status'],'HeadingCustom'),
           p('ENSAM Meknès - Département Forge & Fonderie'),p('Compteur : Schneider PowerLogic PM5110 | Périmètre réel à confirmer','MutedCustom'),
           p(f'Référence : {invoice_id} | Du {start:%d/%m/%Y %H:%M} au {end:%d/%m/%Y %H:%M} (fin exclusive)','MutedCustom'),
           p('Fuseau : Africa/Casablanca | Devise : MAD | '+('Données entièrement simulées' if report['mode']=='demo' else 'Données issues du flux PM5110'),'MutedCustom'),Spacer(1,12),
           table([['ÉNERGIE CONNUE','COÛT CALCULÉ','COUVERTURE TEMPORELLE'],
                  [number(report['energy_kwh'])+' kWh',number(report['total_mad'])+' MAD',number(report['coverage_percent'])+' %']],[175,175,161]),
           p('01 / Détail des charges','HeadingCustom')]
    labels={'HC':'Heures creuses','HPL':'Heures pleines','HP':'Heures de pointe','subscription':'Puissance souscrite','other':'Charges fixes'}
    rows=[['POSTE / VERSION','ÉNERGIE kWh','PRIX MAD/kWh','HT MAD','TVA MAD','TTC MAD']]
    for l in report['lines']:
        rows.append([labels.get(l['period'],l['period'])+' / v'+str(l['version_id']),number(l['energy_kwh']) if l['energy_kwh'] is not None else '-',
                     (number(l['rate'],4)+(' TTC' if l.get('prices_include_vat') else ' HT')) if l['rate'] is not None else '-',
                     number(l['net']),number(l['tax']),number(l['total'])])
    story.append(table(rows,[130,73,91,73,69,75]))
    story.extend([Spacer(1,12),table([['TOTAL HT','TVA','TOTAL CALCULÉ'],[number(report['net_mad'])+' MAD',number(report['tax_mad'])+' MAD',number(report['total_mad'])+' MAD']],[175,175,161])])
    if not report['cost_complete']:
        story.append(p('TOTAL PARTIEL : les intervalles non répartis ou non couverts ne sont pas facturés. Ce total ne représente pas le coût complet de la période.'))
    story.extend([p('02 / Index et consommation','HeadingCustom'),
                  p(f"Index initial disponible : {number(report['initial_index'],3)} kWh - {report['initial_index_at'] or '-'}"),
                  p(f"Index final disponible : {number(report['final_index'],3)} kWh - {report['final_index_at'] or '-'}"),
                  p('Les horodatages d’index ci-dessus sont en UTC. Les limites de période sans index exact sont estimées et signalées.','MutedCustom'),
                  p('Énergie proratisée aux limites : '+number(report['estimated_boundary_kwh'],3)+' kWh.','MutedCustom')])
    reconciliation = report.get('energy_reconciliation')
    energy_rows = [
        ['Rapprochement des index', 'Énergie (kWh)'],
        ['Total connu d’après les index', number(report['energy_kwh'],3)],
        ['Énergie répartie par plage tarifaire', number(report['allocated_energy_kwh'],3)],
        ['Énergie connue non répartie', number(report['unallocated_energy_kwh'],3)],
    ]
    if reconciliation:
        energy_rows.append(['Dont intervalles de plus de 120 s', number(reconciliation['long_gap_kwh'],3)])
        if float(reconciliation['other_unallocated_kwh']):
            energy_rows.append(['Dont énergie sans tarif applicable', number(reconciliation['other_unallocated_kwh'],3)])
    story.extend([
        table(energy_rows,[351,160]),
        p('Le total connu est la somme de l’énergie répartie et de l’énergie connue non répartie.', 'MutedCustom'),
    ])
    indicative = reconciliation.get('indicative_cost_mad') if reconciliation else None
    if indicative:
        story.append(p(f"Fourchette indicative non facturée : {number(indicative['minimum'])} à "
                       f"{number(indicative['maximum'])} MAD TTC, aux tarifs extrêmes de la période. "
                       "Elle ne modifie pas le total calculé.", 'MutedCustom'))
    story.extend([PageBreak(),p('Méthode & traçabilité','BigCustom'),p('03 / Profil de consommation','HeadingCustom')])
    points=report['series']
    if points:
        # At most 60 labelled-independent bars, readable across long date ranges.
        stride=max(1,(len(points)+59)//60)
        vals=[sum(float(x['energy_kwh'] or 0) for x in points[i:i+stride]) for i in range(0,len(points),stride)]
        drawing=Drawing(511,145)
        maximum=max(vals) or 1
        for i,val in enumerate(vals):
            drawing.add(Rect(12+i*487/len(vals),20,max(2,487/len(vals)-3),val/maximum*100,fillColor=GREEN,strokeColor=None))
        drawing.add(String(12,132,'Consommation répartie (kWh), agrégée sur la période',fontName='Helvetica',fontSize=9,fillColor=MUTED))
        drawing.add(String(12,5,start.strftime('%d/%m/%Y'),fontSize=8,fillColor=MUTED))
        drawing.add(String(445,5,end.strftime('%d/%m/%Y'),fontSize=8,fillColor=MUTED))
        story.append(drawing)
    story.extend([p('04 / Sources tarifaires et contrat','HeadingCustom')])
    used_ids={l['version_id'] for l in report['lines']}
    for v in report['tariff_versions']:
        if v['id'] not in used_ids:continue
        story.extend([p(f"Version {v['id']} - effet UTC {v['effective_at']}"),
                      p(v['provider']+' | '+v['contract'],'MutedCustom'),p('Source : '+v['source'],'MutedCustom'),
                      p('Charges partagées : '+v['fixed_allocation'],'MutedCustom')])
    story.extend([p('05 / Calcul et limites','HeadingCustom'),p(report['method']),p('Version des règles IANA : '+report.get('tzdata_version','non enregistrée'),'MutedCustom')])
    story.extend(p('- '+s,'MutedCustom') for s in report['limitations'])
    story.append(p('Les moyennes de PF instantané ne constituent pas un PF de facturation. Aucun dépassement de puissance ni pénalité PF n’est ajouté sans les mesures contractuelles nécessaires.','MutedCustom'))
    def footer(canvas,doc):
        canvas.setStrokeColor(colors.HexColor('#dfe7df'));canvas.line(42,38,553,38)
        canvas.setFillColor(MUTED);canvas.setFont('Helvetica',8)
        canvas.drawString(42,25,'FORGE ÉNERGIE / ENSAM MEKNÈS / '+invoice_id)
        canvas.drawRightString(553,25,str(doc.page))
    doc=SimpleDocTemplate(out,pagesize=A4,rightMargin=42,leftMargin=42,topMargin=32,bottomMargin=51,
                          title='Simulation de facture énergétique - Forge & Fonderie',author='Projet Prof Hafiane')
    doc.build(story,onFirstPage=footer,onLaterPages=footer)
    return out.getvalue()
