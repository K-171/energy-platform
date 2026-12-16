"""Wave 3: subscribe-only water flow collector (campus water topic, ENERGY_WATER_TOPIC) and leak watchdog.

Pure standard library. The MQTT 3.1.1 framing is the battle-tested one of ``pv_mqtt`` (imported,
not modified): the client only sends CONNECT, SUBSCRIBE, PINGREQ and DISCONNECT, never PUBLISH.
It runs in its own daemon thread with its own client id and exponential reconnect backoff.

Data path: every message is parsed (JSON array of flowmeters in L/min, Forge at ``topic[4]``; or a sum of
named keys of a JSON object), integrated in memory with a bounded zero-order hold into
1-minute buckets, and each closed minute is written in ONE short transaction (``timeout=10``) to
``water_readings`` only. Nothing here reads or writes the electrical, PV, billing or AI tables.

Leak watchdog (water engineering):
- Fuite nocturne / hors exploitation: flow >= threshold (0,20 L/min) without interruption for
  >= 15 min between 20 h and 07 h (Africa/Casablanca) or on a non-operating day of the tariff.
- Surdébit / rupture potentielle: flow >= 15 L/min for >= 3 min, at any time.
The MNF (Minimum Night Flow) is the lowest hourly mean flow of each night (20 h → 07 h).
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import socket
import sqlite3
import struct
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import site_defaults, store
from .engine import CASA, UTC, parse_time
from .engineering import NoData, ro_connect, table_exists, tariff_versions
from .pv_mqtt import (CONNECT_TIMEOUT_S, DISCONNECT, KEEPALIVE_S, MAX_BACKOFF_S, PINGREQ, PacketReader,
                      connect_packet, parse_publish, subscribe_packet)

LOGGER = logging.getLogger(__name__)

SOURCE = 'mqtt_live'
HOLD_S = 75.0                 # A sample holds its value until the next one, 75 s at most,
HOLD_MIN_S = 10.0             # and 2 × the observed message interval (never less than 10 s).
FLUSH_DELAY_S = 5.0           # A minute is written 5 s after it closes.
STALE_AFTER_S = 120
OFFLINE_AFTER_S = 15 * 60     # The alert center raises « flux eau hors ligne » after 15 min of silence.
NIGHT_START_H = 20
NIGHT_END_H = 7
RECENT_MINUTES = 240          # In-memory window of the live watchdog (seeded from the database).
MNF_MIN_MINUTES = 45          # An hourly mean needs >= 45 measured minutes to enter the MNF.
DAYS_PER_MONTH = 30
MAX_PAYLOAD = 8192

SCHEMA = '''
CREATE TABLE IF NOT EXISTS water_readings (
  timestamp TEXT PRIMARY KEY,
  flow_l_min REAL NOT NULL,
  max_flow_l_min REAL NOT NULL,
  volume_l REAL NOT NULL,
  campus_total_l_min REAL,
  sample_count INTEGER NOT NULL,
  source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
'''


def init_db():
    """Additive migration: the water table only (existing tables untouched)."""
    with store.LOCK:
        store.DATA.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(store.DB, timeout=10)
        try:
            con.executescript(SCHEMA)
        finally:
            con.close()


# ------------------------------------------------------------ settings ----

HOST = re.compile(r'^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$')
KEY = re.compile(r'^[A-Za-z0-9_.\-]{1,64}$')


class WaterSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool = True
    # Broker and topic come from the environment (site_defaults); an empty host keeps the collector idle.
    host: str = Field(site_defaults.MQTT_HOST, max_length=253)
    port: int = Field(site_defaults.MQTT_PORT, ge=1, le=65535)
    topic: str = Field(site_defaults.WATER_TOPIC, min_length=1, max_length=200)
    parse_mode: Literal['array_index', 'json_keys'] = 'array_index'
    array_index: int = Field(site_defaults.WATER_ARRAY_INDEX, ge=0, le=63)
    json_keys: list[str] = Field(default_factory=lambda: list(site_defaults.WATER_JSON_KEYS), min_length=1, max_length=16)
    water_tariff_mad_per_m3: float = Field(12.0, ge=0, le=1000)
    night_leak_threshold_l_min: float = Field(0.20, gt=0, le=100)
    night_leak_min_minutes: int = Field(15, ge=2, le=600)
    burst_threshold_l_min: float = Field(15.0, gt=0, le=10000)
    burst_min_minutes: int = Field(3, ge=1, le=120)

    @field_validator('host')
    @classmethod
    def valid_host(cls, value):
        value = value.strip()
        if value and not HOST.match(value):
            raise ValueError('Nom d’hôte ou adresse IP du broker invalide.')
        return value

    @field_validator('topic')
    @classmethod
    def valid_topic(cls, value):
        value = value.strip()
        if not value or any(c in value for c in '#+\x00'):
            raise ValueError('Le topic doit être un nom exact, sans caractère générique (# ou +).')
        return value

    @field_validator('json_keys')
    @classmethod
    def valid_keys(cls, keys):
        clean = []
        for key in keys:
            key = key.strip()
            if not KEY.match(key):
                raise ValueError('Clés JSON : lettres, chiffres, « _ », « - » ou « . » (64 caractères au plus).')
            if key not in clean:
                clean.append(key)
        return clean


DEFAULT_SETTINGS = WaterSettings().model_dump()
RELOAD_KEYS = ('enabled', 'host', 'port', 'topic', 'parse_mode', 'array_index', 'json_keys')
SETTINGS_KEY = 'water_settings'


def settings_from(con):
    stored = {}
    if table_exists(con, 'app_settings'):
        row = con.execute('SELECT value FROM app_settings WHERE key=?', (SETTINGS_KEY,)).fetchone()
        if row:
            try:
                stored = json.loads(row[0])
            except ValueError:
                LOGGER.warning('Paramètres eau illisibles : valeurs par défaut utilisées.')
    values = {**DEFAULT_SETTINGS, **{k: v for k, v in (stored or {}).items() if k in DEFAULT_SETTINGS}}
    try:
        return WaterSettings.model_validate(values).model_dump()
    except ValueError:
        return dict(DEFAULT_SETTINGS)


def get_settings():
    try:
        with ro_connect() as con:
            return settings_from(con)
    except NoData:
        return dict(DEFAULT_SETTINGS)


def save_settings(new: WaterSettings):
    init_db()
    value = json.dumps(new.model_dump(), ensure_ascii=False)
    with store.LOCK:
        con = sqlite3.connect(store.DB, timeout=10, isolation_level=None)
        try:
            con.execute('BEGIN IMMEDIATE')
            con.execute('INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?) '
                        'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
                        (SETTINGS_KEY, value, datetime.now(UTC).isoformat()))
            con.execute('COMMIT')
        finally:
            con.close()
    clear_cache()
    return get_settings()


# ------------------------------------------------------------- parsing ----

def _number(value):
    """A finite, non-negative float, else ValueError (booleans and strings are not flows)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError('valeur non numérique')
    value = float(value)
    if not math.isfinite(value):
        raise ValueError('valeur non finie')
    if value < 0:
        raise ValueError('débit négatif')
    return value


def _valid_sum(values):
    total, found = 0.0, False
    for value in values:
        try:
            total += _number(value)
            found = True
        except ValueError:
            continue
    return total if found else None


def parse_payload(payload, mode='array_index', index=4, keys=('flow_1', 'flow_2')):
    """{'flow_l_min', 'campus_total_l_min'} in L/min, or ValueError.

    ``array_index``: JSON array of the campus flowmeters; Forge at ``index``.
    ``json_keys``: named JSON object (``ENSAM``); Forge = sum of ``keys`` (each must be valid).
    The campus total is the sum of every valid numeric element (invalid ones are skipped).
    """
    text = payload.decode('utf-8') if isinstance(payload, (bytes, bytearray)) else str(payload)
    text = text.strip()
    if not text or len(text) > MAX_PAYLOAD:
        raise ValueError('message vide ou trop long')
    data = json.loads(text)
    if mode == 'array_index':
        if not isinstance(data, list) or not 0 <= index < len(data):
            raise ValueError(f'tableau sans indice {index}')
        return {'flow_l_min': _number(data[index]), 'campus_total_l_min': _valid_sum(data)}
    if mode == 'json_keys':
        if not isinstance(data, dict):
            raise ValueError('objet JSON attendu')
        missing = [key for key in keys if key not in data]
        if missing:
            raise ValueError('clé absente : ' + ', '.join(missing))
        return {'flow_l_min': sum(_number(data[key]) for key in keys),
                'campus_total_l_min': _valid_sum(data.values())}
    raise ValueError('mode de lecture inconnu')


# --------------------------------------------------- minute integration ----

def minute_iso(epoch):
    return datetime.fromtimestamp(epoch, UTC).replace(second=0, microsecond=0).isoformat()


class WaterAggregator:
    """Zero-order hold integration of irregular samples into 1-minute buckets.

    Each sample holds its value until the next one, so the volume of a minute is exact whatever the
    publishing rate (1 s or 60 s). The hold is bounded by twice the last observed message interval
    (10 s to 75 s): when the stream stops, a silent broker never invents more than one interval of water.
    """

    def __init__(self, hold_s=HOLD_S):
        self.max_hold_s = hold_s
        self.hold_s = hold_s
        self.buckets = {}
        self.last = None        # (epoch, flow, campus)
        self.until = None       # Integrated up to this epoch.

    def _bucket(self, minute):
        bucket = self.buckets.get(minute)
        if bucket is None:
            bucket = self.buckets[minute] = {'flow_s': 0.0, 'covered': 0.0, 'max': 0.0, 'count': 0,
                                             'campus_s': 0.0, 'campus_cov': 0.0}
        return bucket

    def _integrate(self, upto):
        if self.last is None:
            return
        t0, flow, campus = self.last
        start, end = max(self.until, t0), min(upto, t0 + self.hold_s)
        while start < end:
            minute = math.floor(start / 60) * 60
            stop = min(end, minute + 60)
            bucket = self._bucket(minute)
            span = stop - start
            bucket['flow_s'] += flow * span
            bucket['covered'] += span
            bucket['max'] = max(bucket['max'], flow)
            if campus is not None:
                bucket['campus_s'] += campus * span
                bucket['campus_cov'] += span
            start = stop
        self.until = max(self.until, end)

    def add(self, epoch, flow, campus=None):
        if self.until is not None and epoch < self.until:
            epoch = self.until          # Clock step backwards: never integrate twice.
        self._integrate(epoch)
        if self.last is not None and epoch > self.last[0]:
            self.hold_s = min(self.max_hold_s, max(HOLD_MIN_S, 2 * (epoch - self.last[0])))
        bucket = self._bucket(math.floor(epoch / 60) * 60)
        bucket['count'] += 1
        bucket['max'] = max(bucket['max'], flow)
        self.last, self.until = (epoch, flow, campus), epoch

    def flush(self, now, delay=FLUSH_DELAY_S, force=False):
        """Rows of the closed minutes (all minutes when ``force``), oldest first."""
        self._integrate(now)
        limit = math.inf if force else now - delay
        rows = []
        for minute in sorted(self.buckets):
            if minute + 60 > limit:
                break
            bucket = self.buckets.pop(minute)
            if bucket['covered'] < 1.0:
                continue
            flow = bucket['flow_s'] / bucket['covered']
            rows.append({'timestamp': minute_iso(minute), 'flow_l_min': round(flow, 4),
                         'max_flow_l_min': round(max(bucket['max'], flow), 4),
                         'volume_l': round(bucket['flow_s'] / 60, 4),
                         'campus_total_l_min': round(bucket['campus_s'] / bucket['campus_cov'], 4)
                         if bucket['campus_cov'] >= 1.0 else None,
                         'sample_count': bucket['count'], 'source': SOURCE})
        return rows

    def pending_volume_l(self):
        return sum(bucket['flow_s'] for bucket in self.buckets.values()) / 60


FIELDS = ('timestamp', 'flow_l_min', 'max_flow_l_min', 'volume_l', 'campus_total_l_min', 'sample_count', 'source')


def write_rows(rows):
    """One brief immediate transaction on water_readings only. Returns (rows, milliseconds)."""
    if not rows:
        return 0, 0.0
    began = time.perf_counter()
    with store.LOCK:
        con = sqlite3.connect(store.DB, timeout=10, isolation_level=None)
        try:
            con.execute('BEGIN IMMEDIATE')
            # A restart inside a minute writes it twice: the more complete bucket wins.
            con.executemany(f'INSERT INTO water_readings ({",".join(FIELDS)}) VALUES (?,?,?,?,?,?,?) '
                            'ON CONFLICT(timestamp) DO UPDATE SET flow_l_min=excluded.flow_l_min, '
                            'max_flow_l_min=excluded.max_flow_l_min, volume_l=excluded.volume_l, '
                            'campus_total_l_min=excluded.campus_total_l_min, sample_count=excluded.sample_count '
                            'WHERE excluded.volume_l > water_readings.volume_l',
                            [tuple(row[f] for f in FIELDS) for row in rows])
            con.execute('COMMIT')
        except BaseException:
            if con.in_transaction:
                con.execute('ROLLBACK')
            raise
        finally:
            con.close()
    return len(rows), (time.perf_counter() - began) * 1000


# ------------------------------------------------------- leak watchdog ----

class Calendar:
    """Closed hours: 20 h → 07 h Casablanca, or a non-operating day of the applicable tariff."""

    def __init__(self, versions):
        self.versions = versions
        self.effective = [parse_time(v['effective_at']) for v in versions]

    def operating_days(self, instant):
        index = max(0, sum(1 for t in self.effective if t <= instant) - 1)
        if not self.versions:
            return set(range(5))
        return set(self.versions[index].get('operating_days') or range(5))

    def closed(self, instant):
        local = instant.astimezone(CASA)
        return (local.hour >= NIGHT_START_H or local.hour < NIGHT_END_H
                or local.weekday() not in self.operating_days(instant))


def load_calendar(con=None):
    try:
        if con is not None:
            return Calendar(tariff_versions(con))
        with ro_connect() as ro:
            return Calendar(tariff_versions(ro) if table_exists(ro, 'tariff_versions') else [])
    except (NoData, sqlite3.Error):
        return Calendar([])


def _runs(minutes, flag):
    """Maximal runs of consecutive minutes (no missing minute) where ``flag(t, flow)`` holds."""
    run, previous = [], None
    for t, flow in minutes:
        if flag(t, flow) and (not run or (t - previous) == timedelta(minutes=1)):
            run.append((t, flow))
        else:
            if run:
                yield run
            run = [(t, flow)] if flag(t, flow) else []
        previous = t
    if run:
        yield run


def _median(values):
    ordered = sorted(values)
    n = len(ordered)
    return ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def episodes(minutes, settings, calendar):
    """Leak and burst episodes over chronological (aware UTC datetime, flow L/min) minutes."""
    tariff = settings['water_tariff_mad_per_m3']
    out = []
    rules = (('night_leak', settings['night_leak_threshold_l_min'], settings['night_leak_min_minutes'], True),
             ('burst', settings['burst_threshold_l_min'], settings['burst_min_minutes'], False))
    for kind, threshold, minimum, closed_only in rules:
        flag = (lambda t, f, th=threshold: f >= th and calendar.closed(t)) if closed_only else \
               (lambda t, f, th=threshold: f >= th)
        for run in _runs(minutes, flag):
            if len(run) < minimum:
                continue
            flows = [flow for _, flow in run]
            rate = _median(flows)
            month_m3 = rate * 60 * 24 * DAYS_PER_MONTH / 1000
            out.append({'kind': kind, 'label': 'Fuite nocturne / hors exploitation' if kind == 'night_leak'
                        else 'Surdébit / rupture potentielle',
                        'start_utc': run[0][0].isoformat(), 'end_utc': (run[-1][0] + timedelta(minutes=1)).isoformat(),
                        'minutes': len(run), 'median_flow_l_min': round(rate, 3), 'peak_flow_l_min': round(max(flows), 3),
                        'rate_l_h': round(rate * 60, 1), 'volume_l': round(sum(flows), 1),
                        'projected_m3_month': round(month_m3, 2),
                        'projected_mad_month': round(month_m3 * tariff, 2)})
    return sorted(out, key=lambda e: e['start_utc'])


def watchdog(minutes, settings, calendar, now=None):
    """Live state: an episode is active when it reaches the latest measured minute (<= 3 min old)."""
    now = now or datetime.now(UTC)
    found = episodes(minutes, settings, calendar)
    last = minutes[-1][0] if minutes else None
    fresh = last is not None and now - (last + timedelta(minutes=1)) <= timedelta(minutes=3)
    active = [e for e in found if fresh and e['end_utc'] == (last + timedelta(minutes=1)).isoformat()]
    running = {'night_leak': 0, 'burst': 0}
    if fresh and minutes:   # Minutes already above threshold, even before the confirmation delay.
        for kind, threshold, closed_only in (('night_leak', settings['night_leak_threshold_l_min'], True),
                                             ('burst', settings['burst_threshold_l_min'], False)):
            count = 0
            for t, flow in reversed(minutes):
                if flow >= threshold and (not closed_only or calendar.closed(t)) and \
                        (count == 0 and t == last or count and t == expected):
                    count += 1
                    expected = t - timedelta(minutes=1)
                else:
                    break
            running[kind] = count
    leak = next((e for e in active if e['kind'] == 'night_leak'), None)
    burst = next((e for e in active if e['kind'] == 'burst'), None)
    status = 'burst' if burst else 'leak' if leak else 'watching' if running['night_leak'] or running['burst'] else 'ok'
    labels = {'burst': 'Surdébit / rupture potentielle', 'leak': 'Fuite nocturne détectée',
              'watching': 'Débit suspect en observation', 'ok': 'Aucune fuite détectée'}
    if not minutes:
        status, label = 'no_data', 'En attente de mesures'
    else:
        label = labels[status]
    return {'status': status, 'label': label, 'active': bool(leak or burst), 'night_leak': leak, 'burst': burst,
            'closed_hours_now': calendar.closed(now), 'running_minutes': running,
            'rules': {'night': f'Débit ≥ {fr(settings["night_leak_threshold_l_min"], 2)} L/min sans interruption '
                               f'pendant ≥ {settings["night_leak_min_minutes"]} min, de {NIGHT_START_H} h à '
                               f'{NIGHT_END_H:02d} h ou un jour non ouvré (Africa/Casablanca)',
                      'burst': f'Débit ≥ {fr(settings["burst_threshold_l_min"], 1)} L/min pendant '
                               f'≥ {settings["burst_min_minutes"]} min, à toute heure',
                      'projection': 'Projection : débit médian de l’épisode maintenu 24 h/24 pendant 30 jours '
                                    '(une fuite ne s’arrête pas le jour, elle y est masquée par l’usage).'}}


def fr(value, digits=1):
    return f'{value:,.{digits}f}'.replace(',', ' ').replace('.', ',')


# ----------------------------------------------------------- collector ----

class WaterCollector:
    """Background subscriber, in-memory live state, 1-minute persistence and live watchdog."""

    def __init__(self):
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.sock = None
        self.settings = None
        self.aggregator = WaterAggregator()
        self.recent = deque(maxlen=RECENT_MINUTES)
        self.seeded = False
        self.started_at = None
        self.state = self._blank_state()

    @staticmethod
    def _blank_state():
        return {'connected': False, 'flow_l_min': None, 'campus_total_l_min': None, 'last_rx_epoch': None,
                'last_error': None, 'messages': 0, 'parse_errors': 0, 'rows_written': 0, 'reconnects': 0,
                'connected_since': None, 'last_write_ms': None}

    # -- lifecycle --
    def start(self, settings=None):
        settings = settings or get_settings()
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.settings = settings
            self.stop_event = threading.Event()
            self.started_at = time.time()
            if not settings['enabled']:
                self.state['last_error'] = 'Collecte eau désactivée dans les paramètres.'
                return
            if not settings.get('host'):   # Unconfigured: stay idle, no socket, no reconnect loop.
                self.state['last_error'] = site_defaults.UNCONFIGURED
                return
            self.thread = threading.Thread(target=self._run, name='forge-water-mqtt', daemon=True)
            self.thread.start()

    def stop(self, timeout=5):
        self.stop_event.set()
        sock = self.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        thread = self.thread
        if thread and thread.is_alive():
            thread.join(timeout)
        self._flush(force=True)
        with self.lock:
            self.thread = None
            self.state['connected'] = False

    def reload(self, settings):
        self.stop()
        with self.lock:
            self.aggregator = WaterAggregator()
            self.state = self._blank_state()
        self.start(settings)

    def running(self):
        return bool(self.thread and self.thread.is_alive())

    # -- network loop --
    def _run(self):
        self._seed()
        backoff = 1.0
        while not self.stop_event.is_set():
            try:
                self._session(self.settings)
                backoff = 1.0
            except (OSError, ValueError, struct.error) as error:
                with self.lock:
                    self.state['connected'] = False
                    self.state['last_error'] = f'{type(error).__name__}: {error}'[:300]
                    self.state['reconnects'] += 1
                LOGGER.info('Flux eau MQTT interrompu (%s). Nouvelle tentative dans %.0f s.', error, backoff)
            except Exception:   # Never let the collector thread die silently.
                LOGGER.exception('Erreur inattendue du collecteur eau.')
                with self.lock:
                    self.state['connected'] = False
                    self.state['last_error'] = 'Erreur interne du collecteur eau'
            finally:
                self._close()
                self._flush(force=False)
            if self.stop_event.wait(backoff):
                break
            backoff = min(MAX_BACKOFF_S, backoff * 2)

    def _close(self):
        sock, self.sock = self.sock, None
        if sock is not None:
            try:
                sock.sendall(DISCONNECT)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def _session(self, settings):
        sock = socket.create_connection((settings['host'], settings['port']), timeout=CONNECT_TIMEOUT_S)
        self.sock = sock
        sock.sendall(connect_packet('forge-energie-eau-' + secrets.token_hex(4)))
        reader = PacketReader()
        sock.settimeout(1.0)
        deadline = time.monotonic() + CONNECT_TIMEOUT_S
        subscribed = False
        last_sent = last_seen = time.monotonic()
        while not self.stop_event.is_set():
            now = time.monotonic()
            if not subscribed and now > deadline:
                raise OSError('pas de CONNACK du broker')
            if now - last_seen > KEEPALIVE_S * 1.5:
                raise OSError('broker silencieux (keepalive dépassé)')
            if now - last_sent >= KEEPALIVE_S / 2:
                sock.sendall(PINGREQ)
                last_sent = now
            try:
                data = sock.recv(65536)
            except socket.timeout:
                self._flush(force=False)
                continue
            if not data:
                raise OSError('connexion fermée par le broker')
            last_seen = time.monotonic()
            for header, body in reader.feed(data):
                kind = header >> 4
                if kind == 2:   # CONNACK
                    if len(body) < 2 or body[1] != 0:
                        raise OSError(f'connexion refusée (code {body[1] if len(body) > 1 else "?"})')
                    sock.sendall(subscribe_packet(settings['topic']))
                    last_sent = time.monotonic()
                elif kind == 9:  # SUBACK
                    if body[-1:] == b'\x80':
                        raise OSError('abonnement refusé par le broker')
                    subscribed = True
                    with self.lock:
                        self.state['connected'] = True
                        self.state['connected_since'] = time.time()
                        self.state['last_error'] = None
                elif kind == 3:  # PUBLISH (received only: this client never publishes)
                    topic, payload, retained = parse_publish(header, body)
                    if topic == settings['topic']:
                        self.on_message(payload, time.time(), retained=retained)
            self._flush(force=False)

    # -- data path --
    def on_message(self, payload, epoch, *, retained=False):
        settings = self.settings or DEFAULT_SETTINGS
        try:
            sample = parse_payload(payload, settings['parse_mode'], settings['array_index'], settings['json_keys'])
        except (ValueError, UnicodeDecodeError, TypeError, RecursionError):
            with self.lock:
                self.state['parse_errors'] += 1
                self.state['last_error'] = 'Message eau illisible ou invalide (NaN, négatif, indice ou clé absente).'
            return False
        with self.lock:
            self.state.update(flow_l_min=sample['flow_l_min'], campus_total_l_min=sample['campus_total_l_min'],
                              last_rx_epoch=epoch, messages=self.state['messages'] + 1, connected=True)
            if not retained:   # A retained message may be old: shown, never integrated.
                self.aggregator.add(epoch, sample['flow_l_min'], sample['campus_total_l_min'])
        return True

    def _seed(self):
        try:
            rows = recent_rows(RECENT_MINUTES)
        except Exception:
            rows = []
        with self.lock:
            self.recent.clear()
            self.recent.extend(rows)
            self.seeded = True

    def _flush(self, force=False, now=None):
        with self.lock:
            rows = self.aggregator.flush(now or time.time(), force=force)
        if not rows:
            return 0
        try:
            written, elapsed = write_rows(rows)
            with self.lock:
                self.state['rows_written'] += written
                self.state['last_write_ms'] = round(elapsed, 2)
                for row in rows:
                    self.recent.append((parse_time(row['timestamp']), row['flow_l_min']))
            clear_cache()
            return written
        except Exception:
            LOGGER.exception('Écriture eau impossible ; la collecte continue en mémoire.')
            return 0

    # -- snapshot --
    def snapshot(self):
        with self.lock:
            state = dict(self.state)
            settings = dict(self.settings or get_settings())
            pending = self.aggregator.pending_volume_l()
            recent = list(self.recent) if self.seeded else None
            alive = self.running()
        age = None if state['last_rx_epoch'] is None else max(0.0, time.time() - state['last_rx_epoch'])
        if not settings.get('enabled', True) or not settings.get('host'):
            status = 'disabled'
        elif age is not None and age <= STALE_AFTER_S:
            status = 'live'
        elif age is not None and age <= OFFLINE_AFTER_S and state['connected']:
            status = 'stale'
        else:
            status = 'offline'
        return {'state': state, 'settings': settings, 'pending_l': pending, 'recent': recent, 'alive': alive,
                'age_s': age, 'status': status}


COLLECTOR = WaterCollector()


def collector_enabled():
    """Tests and offline tools set ENERGY_WATER_COLLECTOR=0: no network thread is started."""
    return os.environ.get('ENERGY_WATER_COLLECTOR', '1').strip().lower() not in ('0', 'false', 'no', 'off')


def start():
    """Startup hook: migration + collector. Any failure leaves the rest of Forge Énergie untouched."""
    try:
        init_db()
        if collector_enabled():
            COLLECTOR.start(get_settings())
            return True
    except Exception:
        LOGGER.exception('Collecteur eau non démarré ; le reste de Forge Énergie fonctionne normalement.')
    return False


# ------------------------------------------------------------ read API ----

_cache = {}
_cache_lock = threading.Lock()


def cached(key, ttl, function):
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get((str(store.DB), key))
        if entry and now - entry[0] < ttl:
            return entry[1]
    value = function()
    with _cache_lock:
        _cache[(str(store.DB), key)] = (now, value)
    return value


def clear_cache():
    with _cache_lock:
        _cache.clear()


def recent_rows(limit=RECENT_MINUTES):
    try:
        with ro_connect() as con:
            if not table_exists(con, 'water_readings'):
                return []
            rows = con.execute('SELECT timestamp, flow_l_min FROM water_readings ORDER BY timestamp DESC LIMIT ?',
                               (limit,)).fetchall()
    except NoData:
        return []
    return [(parse_time(t), flow) for t, flow in reversed(rows)]


def local_day_start(day):
    return datetime(day.year, day.month, day.day, tzinfo=CASA).astimezone(UTC)


def today_volume():
    today = datetime.now(CASA).date()
    try:
        with ro_connect() as con:
            if not table_exists(con, 'water_readings'):
                return {'volume_l': 0.0, 'minutes': 0}
            volume, minutes = con.execute('SELECT COALESCE(SUM(volume_l),0), COUNT(*) FROM water_readings '
                                          'WHERE timestamp>=?', (local_day_start(today).isoformat(),)).fetchone()
    except NoData:
        return {'volume_l': 0.0, 'minutes': 0}
    return {'volume_l': volume, 'minutes': minutes}


def first_timestamp():
    try:
        with ro_connect() as con:
            if not table_exists(con, 'water_readings'):
                return None
            return con.execute('SELECT MIN(timestamp) FROM water_readings').fetchone()[0]
    except NoData:
        return None


def live():
    snap = COLLECTOR.snapshot()
    state, settings = snap['state'], snap['settings']
    status = snap['status']
    if not collector_enabled() and settings.get('enabled', True) and settings.get('host'):
        status = 'offline'
    fresh = status in ('live', 'stale')
    flow = state['flow_l_min'] if fresh else None
    campus = state['campus_total_l_min'] if fresh else None
    recent = snap['recent'] if snap['recent'] is not None else cached('recent', 15, recent_rows)
    calendar = cached('calendar', 300, load_calendar)
    guard = watchdog(recent, settings, calendar)
    day = cached('today', 15, today_volume)
    volume = day['volume_l'] + snap['pending_l']
    tariff = settings['water_tariff_mad_per_m3']
    labels = {'live': 'MQTT Live', 'stale': 'Flux ralenti', 'offline': 'Hors ligne',
              'disabled': 'Désactivé' if not settings['enabled'] else 'Non configuré'}
    channel = (f'{settings["topic"]}[{settings["array_index"]}]' if settings['parse_mode'] == 'array_index'
               else ' + '.join(settings['json_keys']))
    return {
        'status': status, 'status_label': labels[status], 'configured': bool(settings['host']), 'connected': bool(state['connected'] and snap['alive']),
        'collector_running': snap['alive'], 'flow_l_min': flow, 'campus_total_l_min': campus,
        'forge_share_pct': round(flow / campus * 100, 1) if flow is not None and campus else None,
        'last_flow_l_min': state['flow_l_min'],
        'last_rx_utc': None if state['last_rx_epoch'] is None else
        datetime.fromtimestamp(state['last_rx_epoch'], UTC).isoformat(),
        'age_s': None if snap['age_s'] is None else round(snap['age_s'], 1),
        'messages': state['messages'], 'parse_errors': state['parse_errors'], 'rows_written': state['rows_written'],
        'reconnects': state['reconnects'], 'last_error': state['last_error'], 'last_write_ms': state['last_write_ms'],
        'today_volume_l': round(volume, 1), 'today_volume_m3': round(volume / 1000, 3),
        'today_cost_mad': round(volume / 1000 * tariff, 2), 'tariff_mad_per_m3': tariff,
        'tariff_note': 'Tarif indicatif configurable (Paramètres & tarifs), sans valeur contractuelle.',
        'leak_watchdog': guard, 'collection_started_utc': cached('first', 60, first_timestamp),
        'source': {'host': settings['host'], 'port': settings['port'], 'topic': settings['topic'],
                   'parse_mode': settings['parse_mode'], 'array_index': settings['array_index'],
                   'json_keys': settings['json_keys'], 'channel': channel,
                   'label': (f'{settings["topic"]} · {channel} · {settings["host"]}:{settings["port"]} · lecture seule'
                             if settings['host'] else f'{channel} · broker non configuré')},
        'server_time': datetime.now(UTC).isoformat(),
    }


def history(days=7, now=None):
    """Hourly (<= 7 days) or daily volumes, peaks, nightly MNF, cost and leak episodes."""
    now = now or datetime.now(UTC)
    settings = get_settings()
    today = now.astimezone(CASA).date()
    first_day = today - timedelta(days=days - 1)
    start = local_day_start(first_day) if days > 1 else now - timedelta(hours=24)
    start = start.replace(minute=0, second=0, microsecond=0)
    tariff = settings['water_tariff_mad_per_m3']
    base = {'days': days, 'start_utc': start.isoformat(), 'end_utc': now.isoformat(), 'tariff_mad_per_m3': tariff,
            'resolution': 'hour' if days <= 7 else 'day', 'series': [], 'nights': [], 'episodes': [],
            'collection_started_utc': None, 'volume_l': 0.0, 'volume_m3': 0.0, 'cost_mad': 0.0,
            'peak_flow_l_min': None, 'peak_at_utc': None, 'mnf_l_min': None, 'measured_minutes': 0,
            'mnf_basis': f'MNF : plus faible débit moyen horaire de chaque nuit ({NIGHT_START_H} h → {NIGHT_END_H:02d} h, '
                         f'heures avec ≥ {MNF_MIN_MINUTES} min mesurées). Un MNF durablement non nul signale une fuite.',
            'tariff_note': 'Coût indicatif : volume × tarif configurable (MAD/m³), sans valeur contractuelle.'}
    try:
        with ro_connect() as con:
            if not table_exists(con, 'water_readings'):
                return base
            calendar = load_calendar(con)
            first = con.execute('SELECT MIN(timestamp) FROM water_readings').fetchone()[0]
            hours = con.execute('SELECT substr(timestamp,1,13), SUM(volume_l), MAX(max_flow_l_min), AVG(flow_l_min), '
                                'COUNT(*) FROM water_readings WHERE timestamp>=? AND timestamp<? '
                                'GROUP BY substr(timestamp,1,13) ORDER BY 1', (start.isoformat(), now.isoformat())).fetchall()
            low = min(settings['night_leak_threshold_l_min'], settings['burst_threshold_l_min'])
            flagged = con.execute('SELECT timestamp, flow_l_min FROM water_readings WHERE timestamp>=? AND timestamp<? '
                                  'AND flow_l_min>=? ORDER BY timestamp', (start.isoformat(), now.isoformat(), low)).fetchall()
            peak = con.execute('SELECT timestamp, max_flow_l_min FROM water_readings WHERE timestamp>=? AND timestamp<? '
                               'ORDER BY max_flow_l_min DESC LIMIT 1', (start.isoformat(), now.isoformat())).fetchone()
    except NoData:
        return base
    base['collection_started_utc'] = first
    found = episodes([(parse_time(t), flow) for t, flow in flagged], settings, calendar)
    spans = [(parse_time(e['start_utc']), parse_time(e['end_utc'])) for e in found]
    series, nights = {}, {}
    total = minutes = 0
    for key, volume, peak_flow, mean_flow, count in hours:
        instant = datetime.strptime(key, '%Y-%m-%dT%H').replace(tzinfo=UTC)
        local = instant.astimezone(CASA)
        total += volume
        minutes += count
        bucket = local.strftime('%Y-%m-%dT%H:00') if base['resolution'] == 'hour' else local.date().isoformat()
        point = series.setdefault(bucket, {'timestamp': bucket, 'volume_l': 0.0, 'peak_flow_l_min': 0.0,
                                           'flow_sum': 0.0, 'minutes': 0, 'leak': False})
        point['leak'] = point['leak'] or any(a < instant + timedelta(hours=1) and instant < b for a, b in spans)
        point['volume_l'] += volume
        point['peak_flow_l_min'] = max(point['peak_flow_l_min'], peak_flow)
        point['flow_sum'] += mean_flow * count
        point['minutes'] += count
        if (local.hour >= NIGHT_START_H or local.hour < NIGHT_END_H) and count >= MNF_MIN_MINUTES:
            night = (local.date() if local.hour >= NIGHT_START_H else local.date() - timedelta(days=1)).isoformat()
            best = nights.get(night)
            if best is None or mean_flow < best['mnf_l_min']:
                nights[night] = {'night': night, 'mnf_l_min': round(mean_flow, 3), 'hour_local': local.strftime('%H:00'),
                                 'hour_utc': instant.isoformat()}
    out = []
    for point in series.values():
        out.append({'timestamp': point['timestamp'], 'volume_l': round(point['volume_l'], 1),
                    'volume_m3': round(point['volume_l'] / 1000, 4), 'peak_flow_l_min': round(point['peak_flow_l_min'], 3),
                    'mean_flow_l_min': round(point['flow_sum'] / point['minutes'], 3) if point['minutes'] else None,
                    'minutes': point['minutes'], 'cost_mad': round(point['volume_l'] / 1000 * tariff, 2),
                    'leak': point['leak']})
    for night in nights.values():
        night['above_threshold'] = night['mnf_l_min'] >= settings['night_leak_threshold_l_min']
    ordered_nights = [nights[k] for k in sorted(nights)]
    base.update(series=out, nights=ordered_nights, episodes=found,
                volume_l=round(total, 1), volume_m3=round(total / 1000, 3), cost_mad=round(total / 1000 * tariff, 2),
                measured_minutes=minutes, mnf_l_min=ordered_nights[-1]['mnf_l_min'] if ordered_nights else None,
                peak_flow_l_min=round(peak[1], 3) if peak else None, peak_at_utc=peak[0] if peak else None)
    return base
