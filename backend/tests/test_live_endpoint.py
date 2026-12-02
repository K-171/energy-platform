from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app import analytics
from app.engine import UTC
from app.main import app
from test_performance_parity import put, readings


def test_live_state_equals_the_dashboard_fields_without_computing_a_report(db, monkeypatch):
    now = datetime.now(UTC)
    put(db, readings(now - timedelta(minutes=30), now - timedelta(seconds=30)))
    with TestClient(app) as client:
        dashboard = client.get('/api/dashboard?mode=live&summary=false').json()
        monkeypatch.setattr(analytics, 'report', lambda *args, **kwargs: 1 / 0)
        live = client.get('/api/live').json()
        assert client.get('/api/live?mode=inconnu').status_code == 422
    assert set(live) == {'snapshot', 'diagnostics', 'current_period', 'server_time'}
    for key in ('snapshot', 'diagnostics', 'current_period'):
        assert live[key] == dashboard[key]
    assert live['snapshot']['timestamp']


def test_live_state_without_readings(db):
    with TestClient(app) as client:
        live = client.get('/api/live').json()
    assert live['snapshot'] is None and live['diagnostics'] is None
