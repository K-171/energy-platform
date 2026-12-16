import os
import sys
# PV collector threads never connect to a real broker during tests.
os.environ.setdefault('ENERGY_PV_COLLECTOR', '0')
# The AI worker never starts on its own during tests (recompute is called explicitly).
os.environ.setdefault('ENERGY_AI_WORKER', '0')
# Wave 3: no water MQTT thread and no push dispatcher during tests (both are driven explicitly).
os.environ.setdefault('ENERGY_WATER_COLLECTOR', '0')
os.environ.setdefault('ENERGY_ALERT_DISPATCHER', '0')
# Site acquisition defaults are neutral in tests, whatever the developer's shell exports.
for _name in ('ENERGY_MQTT_HOST', 'ENERGY_MQTT_PORT', 'ENERGY_PV_TOPIC', 'ENERGY_PV_ARRAY_INDEX',
              'ENERGY_WATER_TOPIC', 'ENERGY_WATER_ARRAY_INDEX', 'ENERGY_WATER_JSON_KEYS'):
    os.environ.pop(_name, None)
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from app import store,analytics


@pytest.fixture
def db(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'DATA',tmp_path)
    monkeypatch.setattr(store,'DB',tmp_path/'test.sqlite3')
    analytics.CACHE.clear()
    store.init_db()
    return store
