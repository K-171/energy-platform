import os
import sys
# PV collector threads never connect to the campus broker during tests.
os.environ.setdefault('ENERGY_PV_COLLECTOR', '0')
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
