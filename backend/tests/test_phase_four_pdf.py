"""Executive PDF: audit synthesis, indicative simulation and frozen-invoice compatibility."""
import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import analytics, pdf
from app.engine import CASA, UTC
from app.main import app

AUDIT_FIELDS = ('baseload_audit', 'demand_analysis', 'tariff_simulation', 'production_sec', 'co2_kg',
                'co2_unattributed_kwh', 'co2_basis', 'audit_insights')
PHASE_ONE_FIELDS = ('energy_reconciliation', 'start_local', 'end_local', 'timezone', 'tzdata_version',
                    'invalid', 'unresolved_boundary_intervals')


def local_time(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=CASA).astimezone(UTC)


def sample(t, energy, *, p=0, q=0, s=0, reactive=None):
    iso = t.isoformat()
    return ('live', iso, iso, energy, None, p, q, s, None, 'ok', None, reactive)


def put(db, samples):
    with db.connect() as con:
        con.executemany(f'INSERT INTO readings ({db.READING_COLUMNS},reactive_imported) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                        samples)


def frozen(report):
    """Exactly what POST /api/invoices stores and the PDF later reads back."""
    return json.loads(json.dumps(report, default=str, ensure_ascii=False, sort_keys=True))


@pytest.fixture
def pdf_text(monkeypatch):
    """Plain text of every paragraph handed to the PDF, including tiles and kept-together blocks."""
    blocks = []
    original = pdf.SimpleDocTemplate.build

    def walk(item):
        if isinstance(item, (list, tuple)):
            for child in item:
                walk(child)
        elif hasattr(item, 'getPlainText'):
            blocks.append(item.getPlainText())
        elif hasattr(item, '_cellvalues'):
            walk(item._cellvalues)
        elif hasattr(item, '_content'):
            walk(item._content)

    def build(document, flowables, *args, **kwargs):
        walk(flowables)
        return original(document, flowables, *args, **kwargs)

    monkeypatch.setattr(pdf.SimpleDocTemplate, 'build', build)
    return blocks


def metered_report(db):
    start = local_time(2026, 11, 9, 10)
    db.save_tariff(dict(db.default_tariff(), effective_at=start.isoformat(), subscribed_kva='100',
                        annual_kva_premium='360', fixed_allocation='Quote-part départementale documentée',
                        pf_method='course', exceedance_method='course'))
    put(db, [sample(start + timedelta(minutes=i), 100 + 3 * i, p=180, q=240, s=300, reactive=200 + 4 * i)
             for i in range(11)])
    return analytics.report('live', start, start + timedelta(minutes=10))


def test_pdf_audit_section_shows_kpis_simulation_and_keeps_penalties_out_of_total(db, pdf_text):
    report = frozen(metered_report(db))
    assert report['tariff_simulation']['pf_penalty_mad'] == '23.26'
    report['audit_insights'].append({'id': 'custom', 'severity': 'info', 'category': 'demand',
                                     'title': 'Pointe ≈ 5 % au-dessus', 'detail': '-', 'basis': 'Test → glyphes',
                                     'estimated_annual_savings_mad': '1200', 'target_tab': 'optimization'})
    data = pdf.make_pdf(report, 'FE-AUDIT')
    text = '\n'.join(pdf_text)
    assert data.startswith(b'%PDF')
    for label in ('FACTEUR DE CHARGE', 'PIC 10 MIN', 'PART HORS EXPLOITATION', 'EMPREINTE CARBONE'):
        assert label in text
    assert '06 / Synthèse d’audit & recommandations' in text
    assert 'Talon énergétique et veille hors exploitation' in text
    assert 'Simulation tarifaire MT - indicative, hors total' in text
    assert '23,26 MAD HT' in text and '2,08 MAD HT' in text
    assert 'énergie réactive mesurée (kVARh)' in text
    # The simulated amounts are stated next to the unchanged calculated total, never added to it.
    assert 'Montants indicatifs, exclus du total calculé de 36,69 MAD.' in text
    assert any(block.startswith('36,69 MAD') for block in pdf_text)
    assert 'Contrôler le facteur de puissance' in text and 'Non chiffrée' in text
    assert '1 200 MAD/an' in text
    # Standard PDF fonts cannot draw these symbols: they are replaced, not dropped.
    assert 'Pointe ~ 5 % au-dessus' in text and 'Test -> glyphes' in text
    assert '≈' not in text and '→' not in text


@pytest.mark.parametrize('removed', [AUDIT_FIELDS, AUDIT_FIELDS + PHASE_ONE_FIELDS])
def test_pdf_renders_frozen_invoices_created_before_the_audit_fields(db, pdf_text, removed):
    report = frozen(metered_report(db))
    legacy = {key: value for key, value in report.items() if key not in removed}
    data = pdf.make_pdf(legacy, 'FE-ANCIENNE')
    text = '\n'.join(pdf_text)
    assert data.startswith(b'%PDF')
    assert 'Synthèse d’audit non disponible pour cette facture figée.' in text
    assert 'Ses montants et index restent inchangés.' in text
    assert '01 / Détail des charges' in text and '05 / Calcul et limites' in text
    assert 'n.d.' in text and 'Indisponible' in text
    assert 'Talon énergétique et veille hors exploitation' not in text


def test_pdf_tolerates_partial_audit_payloads(db, pdf_text):
    report = frozen(metered_report(db))
    report['demand_analysis'] = None
    report['audit_insights'] = []
    report['baseload_audit'] = {'standby_kw': None, 'off_hours_share_percent': None}
    assert pdf.make_pdf(report, 'FE-PARTIEL').startswith(b'%PDF')
    text = '\n'.join(pdf_text)
    assert 'Aucune piste prioritaire détectée sur cette période.' in text
    assert 'Demande et facteur de charge' not in text


def test_legacy_frozen_invoice_downloads_through_the_api(db):
    report = frozen(metered_report(db))
    legacy = {key: value for key, value in report.items() if key not in AUDIT_FIELDS + PHASE_ONE_FIELDS}
    with db.connect() as con:
        con.execute('INSERT INTO invoices VALUES(?,?,?)',
                    ('FE-LEGACY00001', datetime.now(UTC).isoformat(), json.dumps(legacy, ensure_ascii=False)))
    with TestClient(app) as client:
        response = client.get('/api/invoices/FE-LEGACY00001.pdf')
    assert response.status_code == 200
    assert response.content.startswith(b'%PDF')
