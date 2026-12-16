"""Prepare compatible rollback code and verify the upgraded local API."""

import argparse
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from time import sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from backup_sqlite import backup


LEGACY_COLUMNS = 'mode,timestamp,energy_at,imported,exported,p,q,s,pf,quality,raw'
POSITIONAL_INSERT = re.compile(r'\b(INSERT\s+(?:OR\s+IGNORE\s+)?INTO\s+readings)(\s+VALUES\s*\(\s*\?(?:\s*,\s*\?){10}\s*\))', re.I)
UNQUALIFIED_INSERT = re.compile(r'\bINSERT\s+(?:OR\s+\w+\s+)?INTO\s+readings\s+VALUES\b', re.I)
API = 'http://127.0.0.1:8088/api/'
AUDIT_FIELDS = {'baseload_audit', 'demand_analysis', 'tariff_simulation', 'audit_insights'}


def prepare_rollback_store(original, destination):
    source = original.read_text(encoding='utf-8')
    compatible = POSITIONAL_INSERT.sub(r'\1 (' + LEGACY_COLUMNS + r')\2', source)
    if UNQUALIFIED_INSERT.search(compatible):
        raise ValueError('Écriture SQLite historique non reconnue dans store.py. Mise à jour interrompue.')
    compile(compatible, str(original), 'exec')
    destination.write_text(compatible, encoding='utf-8', newline='\n')


def verify_dashboard(data, minimum_readings):
    selected = data['selected']
    if not AUDIT_FIELDS <= selected.keys() or 'diagnostics' not in data:
        raise ValueError('Des champs de l’audit énergétique sont absents du tableau de bord.')
    if not (isinstance(selected['audit_insights'], list)
            and all(isinstance(selected[key], dict) for key in AUDIT_FIELDS - {'audit_insights'})):
        raise ValueError('Le format des résultats d’audit est invalide.')
    diagnostics = data['diagnostics']
    if (data['snapshot'] is None and diagnostics is not None
            or data['snapshot'] is not None and not isinstance(diagnostics, dict)):
        raise ValueError('Le diagnostic ne correspond pas au dernier relevé.')
    count = data['meta']['count']
    if type(count) is not int or count < minimum_readings:
        raise ValueError(f'Nombre de relevés invalide après la mise à jour : {count}, minimum {minimum_readings}.')
    return count


def verify(minimum_readings):
    from app.engine import CASA

    client = build_opener(ProxyHandler({}))
    for _ in range(15):
        try:
            with client.open(API + 'health', timeout=3) as response:
                if json.load(response).get('status') == 'ok':
                    break
        except (URLError, TimeoutError, ValueError):
            pass
        sleep(1)
    else:
        raise RuntimeError('Le service Forge Énergie ne répond pas après son redémarrage.')

    day = (datetime.now(CASA).date() - timedelta(days=1)).isoformat()
    query = f'dashboard?mode=live&summary=false&start_date={day}&end_date={day}'
    with client.open(API + query, timeout=120) as response:
        count = verify_dashboard(json.load(response), minimum_readings)
    print(f'Audit vérifié. Relevés en acquisition avant : {minimum_readings}, après : {count}.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    copy = actions.add_parser('backup')
    copy.add_argument('source', type=Path)
    copy.add_argument('destination', type=Path)
    rollback = actions.add_parser('prepare-rollback')
    rollback.add_argument('original', type=Path)
    rollback.add_argument('destination', type=Path)
    check = actions.add_parser('verify')
    check.add_argument('minimum_readings', type=int)
    args = parser.parse_args()
    if args.action == 'backup':
        print(backup(args.source, args.destination))
    elif args.action == 'prepare-rollback':
        prepare_rollback_store(args.original, args.destination)
    else:
        verify(args.minimum_readings)
