"""Resilient, subscribe-only MQTT 3.1.1 collector for the campus PV stream.

Pure standard library (no paho-mqtt dependency on the Pi). The client only
sends CONNECT, SUBSCRIBE, PINGREQ and DISCONNECT: it never publishes anything
to the campus broker. It runs in a daemon thread, reconnects with exponential
backoff, and never blocks the FastAPI event loop or PM5110 ingestion: when the
Internet or the broker is down, the PV status simply becomes « Hors ligne ».
"""
from __future__ import annotations

import logging
import os
import secrets
import socket
import struct
import threading
import time
from datetime import datetime

from . import pv, site_defaults
from .engine import CASA, UTC

LOGGER = logging.getLogger(__name__)
KEEPALIVE_S = 30
CONNECT_TIMEOUT_S = 10
MAX_BACKOFF_S = 60
STALE_AFTER_S = 15
OFFLINE_AFTER_S = 120
# A minute is written once its last trapezoid (max 15 s gap) can no longer change.
FLUSH_DELAY_S = 20


# ------------------------------------------------------------- protocol ----

def _utf8(text: str) -> bytes:
    data = text.encode('utf-8')
    return struct.pack('!H', len(data)) + data


def _remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        digit, length = length % 128, length // 128
        out.append(digit | (0x80 if length else 0))
        if not length:
            return bytes(out)


def connect_packet(client_id: str, keepalive: int = KEEPALIVE_S) -> bytes:
    body = _utf8('MQTT') + bytes([4, 0x02]) + struct.pack('!H', keepalive) + _utf8(client_id)
    return bytes([0x10]) + _remaining_length(len(body)) + body


def subscribe_packet(topic: str, packet_id: int = 1) -> bytes:
    body = struct.pack('!H', packet_id) + _utf8(topic) + b'\x00'  # QoS 0
    return bytes([0x82]) + _remaining_length(len(body)) + body


PINGREQ = b'\xc0\x00'
DISCONNECT = b'\xe0\x00'


class PacketReader:
    """Incremental MQTT frame decoder over a stream of bytes."""

    def __init__(self, max_packet=65536):
        self.buffer = bytearray()
        self.max_packet = max_packet

    def feed(self, data: bytes):
        self.buffer.extend(data)
        packets = []
        while True:
            if len(self.buffer) < 2:
                return packets
            multiplier, length, position = 1, 0, 1
            while True:
                if position >= len(self.buffer):
                    return packets
                digit = self.buffer[position]
                length += (digit & 0x7F) * multiplier
                multiplier *= 128
                position += 1
                if not digit & 0x80:
                    break
                if position > 4:
                    raise ValueError('longueur MQTT invalide')
            if length > self.max_packet:
                raise ValueError('paquet MQTT trop volumineux')
            if len(self.buffer) < position + length:
                return packets
            header = self.buffer[0]
            body = bytes(self.buffer[position:position + length])
            del self.buffer[:position + length]
            packets.append((header, body))


def parse_publish(header: int, body: bytes):
    qos = (header >> 1) & 0x03
    length = struct.unpack('!H', body[:2])[0]
    topic = body[2:2 + length].decode('utf-8', 'replace')
    offset = 2 + length + (2 if qos else 0)
    return topic, body[offset:], bool(header & 0x01)


# ------------------------------------------------------------ collector ----

class Collector:
    """Background subscriber, in-memory live snapshot and 60-s persistence."""

    def __init__(self):
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.sock = None
        self.settings = None
        self.aggregator = pv.MinuteAggregator()
        self.state = self._blank_state()
        self.anomaly_run = 0
        self.last_day = None

    @staticmethod
    def _blank_state():
        return {'connected': False, 'forge_pv_kw': None, 'campus_avg_pv_kw': None, 'campus_total_pv_kw': None,
                'active_inverters': None, 'fleet_delta_pct': None, 'last_rx_epoch': None, 'last_error': None,
                'messages': 0, 'parse_errors': 0, 'connected_since': None, 'rows_written': 0, 'reconnects': 0}

    # -- lifecycle --
    def start(self, settings: dict | None = None):
        settings = settings or pv.get_settings()
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.settings = settings
            self.stop_event = threading.Event()
            if not settings['pv_enabled']:
                self.state['last_error'] = 'Collecte PV désactivée dans les paramètres.'
                return
            if not settings.get('pv_mqtt_host'):   # Unconfigured: stay idle, no socket, no reconnect loop.
                self.state['last_error'] = site_defaults.UNCONFIGURED
                return
            self.thread = threading.Thread(target=self._run, name='forge-pv-mqtt', daemon=True)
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

    def reload(self, settings: dict):
        self.stop()
        with self.lock:
            self.aggregator = pv.MinuteAggregator()
            self.state = self._blank_state()
            self.anomaly_run = 0
        self.start(settings)

    # -- network loop --
    def _run(self):
        backoff = 1.0
        while not self.stop_event.is_set():
            settings = self.settings
            try:
                self._session(settings)
                backoff = 1.0
            except (OSError, ValueError, struct.error) as error:
                with self.lock:
                    self.state['connected'] = False
                    self.state['last_error'] = f'{type(error).__name__}: {error}'[:300]
                    self.state['reconnects'] += 1
                LOGGER.info('Flux PV MQTT interrompu (%s). Nouvelle tentative dans %.0f s.', error, backoff)
            except Exception:  # Never let the collector thread die silently.
                LOGGER.exception('Erreur inattendue du collecteur PV.')
                with self.lock:
                    self.state['connected'] = False
                    self.state['last_error'] = 'Erreur interne du collecteur'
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
        sock = socket.create_connection((settings['pv_mqtt_host'], settings['pv_mqtt_port']), timeout=CONNECT_TIMEOUT_S)
        self.sock = sock
        client_id = 'forge-energie-pv-' + secrets.token_hex(4)
        sock.sendall(connect_packet(client_id))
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
                if kind == 2:  # CONNACK
                    if len(body) < 2 or body[1] != 0:
                        raise OSError(f'connexion refusée (code {body[1] if len(body) > 1 else "?"})')
                    sock.sendall(subscribe_packet(settings['pv_mqtt_topic']))
                    last_sent = time.monotonic()
                elif kind == 9:  # SUBACK
                    if body[-1:] == b'\x80':
                        raise OSError('abonnement refusé par le broker')
                    subscribed = True
                    with self.lock:
                        self.state['connected'] = True
                        self.state['connected_since'] = time.time()
                        self.state['last_error'] = None
                elif kind == 3:  # PUBLISH
                    topic, payload, retained = parse_publish(header, body)
                    if topic == settings['pv_mqtt_topic']:
                        self.on_message(payload, time.time(), retained=retained)
            self._flush(force=False)

    # -- data path --
    def on_message(self, payload: bytes, epoch: float, *, retained=False):
        settings = self.settings or pv.DEFAULT_SETTINGS
        try:
            sample = pv.parse_payload(payload, settings['pv_parse_mode'], settings['pv_array_index'],
                                      settings['pv_json_key'])
        except (ValueError, UnicodeDecodeError, TypeError):
            with self.lock:
                self.state['parse_errors'] += 1
                self.state['last_error'] = 'Message PV illisible pour le mode de lecture configuré.'
            return
        with self.lock:
            self.state.update({
                'forge_pv_kw': sample['forge_pv_kw'], 'campus_avg_pv_kw': sample['campus_avg_pv_kw'],
                'campus_total_pv_kw': sample['campus_total_pv_kw'], 'active_inverters': sample['active_inverters'],
                'fleet_delta_pct': pv.fleet_delta_pct(sample['forge_pv_kw'], sample['campus_avg_pv_kw']),
                'last_rx_epoch': epoch, 'messages': self.state['messages'] + 1, 'connected': True})
            if not retained:  # A retained message may be old: shown, never integrated.
                self.aggregator.add(epoch, sample)

    def _flush(self, force=False):
        with self.lock:
            cutoff = time.time() + (120 if force else -FLUSH_DELAY_S)
            rows = self.aggregator.flush(cutoff)
        if not rows:
            return
        try:
            pv.write_rows(rows)
            for row in rows:
                self._track_anomaly(row)
            days = {datetime.fromisoformat(row['timestamp']).astimezone(CASA).date() for row in rows}
            if self.last_day is not None and self.last_day not in days and self.last_day < min(days):
                days.add(self.last_day)  # Close the previous civil day after midnight.
            tou, settings = pv.TouContext(), pv.get_settings()
            for day in sorted(days):
                pv.rebuild_day(day, tou, settings)
            self.last_day = max(days)
            with self.lock:
                self.state['rows_written'] += len(rows)
        except Exception:
            LOGGER.exception('Écriture PV impossible; la collecte continue en mémoire.')

    def _track_anomaly(self, row):
        campus = row.get('campus_avg_pv_kw')
        bad = (campus is not None and campus > pv.ANOMALY_MIN_CAMPUS_KW
               and row['forge_pv_kw'] < (1 - pv.ANOMALY_DEFICIT) * campus)
        self.anomaly_run = self.anomaly_run + 1 if bad else 0

    # -- snapshot --
    def snapshot(self):
        with self.lock:
            state = dict(self.state)
            settings = dict(self.settings or pv.DEFAULT_SETTINGS)
            pending = self.aggregator.pending_energy_kwh()
            alive = bool(self.thread and self.thread.is_alive())
        age = None if state['last_rx_epoch'] is None else max(0.0, time.time() - state['last_rx_epoch'])
        configured = bool(settings.get('pv_mqtt_host'))
        if not settings.get('pv_enabled', True) or not configured:
            status = 'disabled'
        elif age is not None and age <= STALE_AFTER_S:
            status = 'live'
        elif age is not None and age <= OFFLINE_AFTER_S and state['connected']:
            status = 'stale'
        else:
            status = 'offline'
        fresh = status in ('live', 'stale')
        return {
            'status': status, 'configured': configured,
            'status_label': ('Non configuré' if status == 'disabled' and settings.get('pv_enabled', True) else
                             {'live': 'MQTT Live', 'stale': 'Flux ralenti', 'offline': 'Hors ligne',
                              'disabled': 'Désactivé'}[status]),
            'connected': state['connected'] and alive, 'collector_running': alive,
            'forge_pv_kw': state['forge_pv_kw'] if fresh else None,
            'campus_avg_pv_kw': state['campus_avg_pv_kw'] if fresh else None,
            'campus_total_pv_kw': state['campus_total_pv_kw'] if fresh else None,
            'active_inverters': state['active_inverters'] if fresh else None,
            'fleet_delta_pct': state['fleet_delta_pct'] if fresh else None,
            'last_value_kw': state['forge_pv_kw'],
            'last_rx_utc': None if state['last_rx_epoch'] is None else datetime.fromtimestamp(state['last_rx_epoch'], UTC).isoformat(),
            'age_s': None if age is None else round(age, 1),
            'messages': state['messages'], 'parse_errors': state['parse_errors'], 'rows_written': state['rows_written'],
            'reconnects': state['reconnects'], 'last_error': state['last_error'],
            'pending_kwh': pending,
            'anomaly': {'consecutive_minutes': self.anomaly_run,
                        'alert': self.anomaly_run >= pv.ANOMALY_MIN_MINUTES,
                        'rule': f'Forge > {pv.ANOMALY_DEFICIT * 100:g} % sous la moyenne campus pendant >= {pv.ANOMALY_MIN_MINUTES} min'},
            'source': {'host': settings.get('pv_mqtt_host'), 'port': settings.get('pv_mqtt_port'),
                       'topic': settings.get('pv_mqtt_topic'), 'parse_mode': settings.get('pv_parse_mode'),
                       'array_index': settings.get('pv_array_index')},
        }


COLLECTOR = Collector()


def collector_enabled():
    """Tests and offline tools set ENERGY_PV_COLLECTOR=0: no network thread is started."""
    return os.environ.get('ENERGY_PV_COLLECTOR', '1') != '0'
