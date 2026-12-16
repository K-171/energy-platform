"""Wave 3: unified alert center (water, AI, PV, system) and optional push notifications.

Reads ``readings`` / ``pv_readings`` / ``ai_anomalies`` / ``ai_cache`` / ``water_readings`` only through
query_only connections (``timeout=10``) and the in-memory collector snapshots. Writes go to the
isolated ``alert_acks`` / ``alert_dispatches`` tables and the ``alert_settings`` key of ``app_settings``,
in brief transactions. AI anomalies keep ``ai_anomalies.acknowledged`` as their source of truth.

Push notifications (Telegram Bot API, HTTPS webhook) are DISABLED by default: no outbound traffic
unless an administrator enables them. Delivery runs in a daemon thread (35 s start-up grace, then
every 60 s), every request is capped at 6 s, a per-alert cooldown (6 h) applies, webhooks are
https:// only and refused when they resolve to a loopback / private / link-local address, redirects
are never followed, and secrets (bot token, webhook URL and secret) are never returned by the API.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import socket
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import engineering, ml_engine, pv_mqtt, store, water_mqtt
from .engine import CASA, UTC, parse_time
from .engineering import NoData, ro_connect, table_exists

LOGGER = logging.getLogger(__name__)

STARTUP_GRACE_S = 35
INTERVAL_S = 60
HTTP_TIMEOUT_S = 6
OFFLINE_ALERT_S = 15 * 60
AI_DAYS = 30
AI_FRESH_HOURS = 24          # Historical AI anomalies are pushed only when detected in the last 24 h.
FAILURE_RETRY_MIN = 15       # A failed delivery is retried after 15 min (never sooner than the cooldown allows).
MAX_PER_MESSAGE = 8
KEEP_DISPATCHES = 100
KEEP_ACK_DAYS = 90
RANK = {'critical': 2, 'warning': 1, 'info': 0}
PAGES = {'water': 'water', 'ai': 'ai', 'pv': 'solar', 'system': 'electrical'}
DOMAINS = ('water', 'ai', 'pv', 'system')
SETTINGS_KEY = 'alert_settings'
FINGERPRINT = re.compile(r'^[A-Za-z0-9:_.+\-]{1,160}$')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS alert_acks (
  fingerprint TEXT PRIMARY KEY, acknowledged_at TEXT NOT NULL, resolved_at TEXT);
CREATE TABLE IF NOT EXISTS alert_dispatches (
  id INTEGER PRIMARY KEY AUTOINCREMENT, sent_at TEXT NOT NULL, fingerprint TEXT NOT NULL, channel TEXT NOT NULL,
  severity TEXT NOT NULL, title TEXT NOT NULL, ok INTEGER NOT NULL, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_alert_dispatches_fp ON alert_dispatches(fingerprint, channel, sent_at);
CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
'''


def init_db():
    with store.LOCK:
        store.DATA.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(store.DB, timeout=10)
        try:
            con.executescript(SCHEMA)
        finally:
            con.close()


class write_tx:
    """Brief immediate write transaction on the alert tables (timeout 10 s)."""

    def __enter__(self):
        store.LOCK.acquire()
        self.con = sqlite3.connect(store.DB, timeout=10, isolation_level=None)
        self.con.execute('BEGIN IMMEDIATE')
        return self.con

    def __exit__(self, kind, value, trace):
        try:
            self.con.execute('COMMIT' if kind is None else 'ROLLBACK')
        finally:
            self.con.close()
            store.LOCK.release()
        return False


def now_iso():
    return datetime.now(UTC).isoformat()


def local_text(value):
    try:
        return parse_time(value).astimezone(CASA).strftime('%d/%m/%Y %H:%M')
    except (TypeError, ValueError):
        return '—'


def fr(value, digits=1):
    return water_mqtt.fr(value, digits)


# ------------------------------------------------------------ settings ----

TOKEN = re.compile(r'^\d{5,12}:[A-Za-z0-9_-]{30,64}$')
CHAT = re.compile(r'^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{4,31})$')
BLOCKED_HOSTS = ('localhost', 'localhost.localdomain', 'ip6-localhost', 'metadata.google.internal')
BLOCKED_SUFFIXES = ('.localhost', '.local', '.internal', '.lan', '.home.arpa', '.intranet')

DEFAULT_SETTINGS = {'enabled': False, 'min_severity': 'critical', 'cooldown_minutes': 360,
                    'telegram_enabled': False, 'telegram_bot_token': None, 'telegram_chat_id': None,
                    'webhook_enabled': False, 'webhook_url': None, 'webhook_secret': None}
SECRETS = ('telegram_bot_token', 'webhook_url', 'webhook_secret')


def public_address(ip):
    ip = ipaddress.ip_address(ip)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified or not ip.is_global)


def check_url_syntax(url):
    """https:// only, no credentials, no local names, no literal private address. Returns the host."""
    if not isinstance(url, str) or len(url) > 500 or any(c.isspace() for c in url):
        raise ValueError('URL du webhook invalide (500 caractères au plus, sans espace).')
    parts = urlsplit(url)
    if parts.scheme != 'https':
        raise ValueError('Le webhook doit utiliser https://.')
    if parts.username or parts.password or '@' in parts.netloc:
        raise ValueError('Identifiants interdits dans l’URL du webhook : utilisez le secret HMAC.')
    host = (parts.hostname or '').lower().rstrip('.')
    if not host:
        raise ValueError('Hôte du webhook manquant.')
    try:
        parts.port
    except ValueError:
        raise ValueError('Port du webhook invalide.') from None
    if host in BLOCKED_HOSTS or host.endswith(BLOCKED_SUFFIXES) or '.' not in host and ':' not in host:
        raise ValueError('Le webhook doit viser un hôte public (adresses locales et privées refusées).')
    try:
        literal = ipaddress.ip_address(host.strip('[]'))
    except ValueError:
        literal = None
    if literal is not None and not public_address(literal):
        raise ValueError('Le webhook doit viser un hôte public (adresses locales et privées refusées).')
    return host


def RESOLVER(host, port):  # noqa: N802 — module-level hook, replaced by tests.
    return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)


def check_url_target(url):
    """Send-time SSRF guard: every resolved address of the host must be public."""
    host = check_url_syntax(url)
    parts = urlsplit(url)
    try:
        infos = RESOLVER(host.strip('[]'), parts.port or 443)
    except OSError as error:
        raise ValueError(f'Résolution DNS impossible pour {host}.') from error
    addresses = {info[4][0] for info in infos}
    if not addresses or not all(public_address(address.split('%')[0]) for address in addresses):
        raise ValueError(f'{host} résout vers une adresse locale ou privée : envoi refusé.')
    return host


class AlertSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool = False
    min_severity: Literal['critical', 'warning'] = 'critical'
    cooldown_minutes: int = Field(360, ge=15, le=10080)
    telegram_enabled: bool = False
    telegram_bot_token: str | None = Field(None, max_length=100)
    telegram_chat_id: str | None = Field(None, max_length=40)
    webhook_enabled: bool = False
    webhook_url: str | None = Field(None, max_length=500)
    webhook_secret: str | None = Field(None, max_length=200)

    @field_validator('telegram_bot_token')
    @classmethod
    def token(cls, value):
        if value in (None, ''):
            return None
        value = value.strip()
        if not TOKEN.match(value):
            raise ValueError('Jeton du bot Telegram invalide (format 123456789:ABC…, fourni par @BotFather).')
        return value

    @field_validator('telegram_chat_id')
    @classmethod
    def chat(cls, value):
        if value in (None, ''):
            return None
        value = value.strip()
        if not CHAT.match(value):
            raise ValueError('Identifiant de discussion Telegram invalide (nombre, éventuellement négatif, ou @canal).')
        return value

    @field_validator('webhook_url')
    @classmethod
    def url(cls, value):
        if value in (None, ''):
            return None
        value = value.strip()
        check_url_syntax(value)
        return value

    @field_validator('webhook_secret')
    @classmethod
    def secret(cls, value):
        if value in (None, ''):
            return None
        if len(value) < 8:
            raise ValueError('Secret du webhook : 8 caractères au moins.')
        return value


def stored_settings():
    """Full settings, secrets included (server side only)."""
    try:
        with ro_connect() as con:
            row = con.execute('SELECT value FROM app_settings WHERE key=?', (SETTINGS_KEY,)).fetchone() \
                if table_exists(con, 'app_settings') else None
    except NoData:
        row = None
    values = dict(DEFAULT_SETTINGS)
    if row:
        try:
            values.update({k: v for k, v in json.loads(row[0]).items() if k in DEFAULT_SETTINGS})
        except (ValueError, AttributeError):
            LOGGER.warning('Paramètres de notification illisibles : valeurs par défaut (envoi désactivé).')
    try:
        return AlertSettings.model_validate(values).model_dump()
    except ValueError:
        return dict(DEFAULT_SETTINGS)


def mask(name, value):
    if not value:
        return None
    if name == 'telegram_bot_token':
        return '••••••' + value[-4:]
    if name == 'webhook_url':
        parts = urlsplit(value)
        return f'{parts.scheme}://{parts.hostname}/…'
    return '••••••••'


def public_settings(values=None):
    """Settings for GET responses: secrets replaced by ``*_configured`` and a masked preview."""
    values = values or stored_settings()
    out = {k: v for k, v in values.items() if k not in SECRETS}
    for name in SECRETS:
        out[name + '_configured'] = bool(values.get(name))
        out[name + '_preview'] = mask(name, values.get(name))
    out['telegram_ready'] = bool(values['telegram_bot_token'] and values['telegram_chat_id'])
    out['webhook_ready'] = bool(values['webhook_url'])
    return out


def update_settings(payload: dict):
    """Merge an update. Secrets: absent or null keeps the stored value, '' erases it."""
    if not isinstance(payload, dict):
        raise ValueError('Objet JSON attendu.')
    unknown = set(payload) - set(DEFAULT_SETTINGS)
    if unknown:
        raise ValueError('Paramètres inconnus : ' + ', '.join(sorted(unknown)))
    current = stored_settings()
    merged = dict(current)
    for key, value in payload.items():
        if key in SECRETS and value is None:
            continue
        merged[key] = value
    validated = AlertSettings.model_validate(merged).model_dump()
    if validated['telegram_enabled'] and not (validated['telegram_bot_token'] and validated['telegram_chat_id']):
        raise ValueError('Telegram : renseignez le jeton du bot et l’identifiant de discussion avant d’activer ce canal.')
    if validated['webhook_enabled'] and not validated['webhook_url']:
        raise ValueError('Webhook : renseignez une URL https:// avant d’activer ce canal.')
    init_db()
    with write_tx() as con:
        con.execute('INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE '
                    'SET value=excluded.value, updated_at=excluded.updated_at',
                    (SETTINGS_KEY, json.dumps(validated, ensure_ascii=False), now_iso()))
    return public_settings(validated)


# ---------------------------------------------------------- aggregation ----

_first_seen = {}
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


def first_seen(fingerprint, now):
    return _first_seen.setdefault(fingerprint, now.isoformat())


def alert(fingerprint, domain, severity, title, detail, started_at, **extra):
    return {'fingerprint': fingerprint, 'domain': domain, 'severity': severity, 'title': title, 'detail': detail,
            'started_at': started_at, 'page': PAGES[domain], 'acknowledged': False, **extra}


def offline_too_long(age_s, now):
    if age_s is not None:
        return age_s > OFFLINE_ALERT_S
    return now.timestamp() - engineering.PROCESS_STARTED > OFFLINE_ALERT_S


def water_alerts(now):
    live = water_mqtt.live()
    out = []
    guard = live['leak_watchdog']
    for kind, severity in (('night_leak', 'critical'), ('burst', 'critical')):
        episode = guard.get(kind)
        if not episode:
            continue
        detail = (f'{fr(episode["median_flow_l_min"], 2)} L/min depuis {episode["minutes"]} min '
                  f'({fr(episode["rate_l_h"], 1)} L/h, pic {fr(episode["peak_flow_l_min"], 2)} L/min). '
                  f'Perte projetée {fr(episode["projected_m3_month"], 1)} m³/mois ≈ '
                  f'{fr(episode["projected_mad_month"], 0)} MAD/mois (tarif indicatif).')
        title = 'Fuite nocturne / hors exploitation' if kind == 'night_leak' else 'Surdébit / rupture potentielle'
        out.append(alert(f'water:{kind}:{episode["start_utc"]}', 'water', severity, title, detail, episode['start_utc'],
                         metric_value=episode['median_flow_l_min'], unit='L/min'))
    if live['status'] == 'offline' and water_mqtt.collector_enabled() and offline_too_long(live['age_s'], now):
        since = live['last_rx_utc']
        detail = (f'Aucun message du topic « {live["source"]["topic"]} » depuis le {local_text(since)}.' if since else
                  f'Aucun message reçu du topic « {live["source"]["topic"]} » depuis le démarrage.')
        detail += ' La sentinelle fuites est aveugle tant que le flux est coupé.'
        if live.get('last_error'):
            detail += f' Dernière erreur : {live["last_error"]}'
        fingerprint = f'water:offline:{since or "boot-" + str(int(engineering.PROCESS_STARTED))}'
        out.append(alert(fingerprint, 'water', 'warning', 'Flux eau MQTT hors ligne', detail,
                         since or first_seen(fingerprint, now)))
    return out


def ai_alerts(now):
    try:
        with ro_connect() as con:
            if not table_exists(con, 'ai_anomalies'):
                return []
            rows = con.execute('SELECT id, fingerprint, detected_at, start_utc, end_utc, category, severity, title, detail, '
                               'metric_value, baseline_value FROM ai_anomalies WHERE acknowledged=0 AND start_utc>=? '
                               'ORDER BY start_utc DESC LIMIT 100',
                               ((now - timedelta(days=AI_DAYS)).isoformat(),)).fetchall()
    except NoData:
        return []
    out = []
    for ident, fingerprint, detected, start, end, category, severity, title, detail, value, baseline in rows:
        out.append(alert(fingerprint, 'ai', severity if severity in RANK else 'warning', title or 'Anomalie IA',
                         detail or '', start, ai_anomaly_id=ident, category=category, detected_at=detected,
                         ended_at=end, metric_value=value, baseline_value=baseline))
    return out


def pv_alerts(now):
    out = []
    snapshot = pv_mqtt.COLLECTOR.snapshot()
    anomaly = snapshot.get('anomaly') or {}
    if anomaly.get('alert'):
        minutes = anomaly.get('consecutive_minutes') or 0
        delta = snapshot.get('fleet_delta_pct')
        day = now.astimezone(CASA).date().isoformat()
        detail = (f'Production Forge {fr(abs(delta), 0)} % sous la moyenne du campus depuis {minutes} min. '
                  if delta is not None else f'Production Forge sous la moyenne du campus depuis {minutes} min. ')
        detail += f'Règle : {anomaly.get("rule")}. Vérifier string, disjoncteur DC et onduleur.'
        out.append(alert(f'pv:fleet_deficit:{day}', 'pv', 'warning', 'Décrochage de la production PV', detail,
                         (now - timedelta(minutes=minutes)).replace(second=0, microsecond=0).isoformat()))
    raw = ml_engine.cached_json('pv_soiling')
    if raw:
        health = json.loads(raw)
        if health.get('status') == 'soiling_probable':
            soiling = health.get('soiling') or {}
            detail = health.get('message') or 'Ratio de pairs en baisse progressive.'
            if soiling.get('lost_mad_month') is not None:
                detail += f' Perte estimée ≈ {fr(soiling["lost_mad_month"], 0)} MAD/mois.'
            month = now.astimezone(CASA).strftime('%Y-%m')
            fingerprint = f'pv:soiling:{month}'
            out.append(alert(fingerprint, 'pv', 'warning', 'Encrassement PV probable', detail,
                             first_seen(fingerprint, now)))
    if pv_mqtt.collector_enabled() and snapshot.get('status') == 'offline' and offline_too_long(snapshot.get('age_s'), now):
        since = snapshot.get('last_rx_utc')
        fingerprint = f'pv:offline:{since or "boot-" + str(int(engineering.PROCESS_STARTED))}'
        detail = (f'Aucun message MQTT PV depuis le {local_text(since)}.' if since
                  else 'Aucun message MQTT PV reçu depuis le démarrage.')
        detail += ' La facturation PM5110 n’est pas affectée.'
        out.append(alert(fingerprint, 'pv', 'warning', 'Flux PV MQTT hors ligne', detail,
                         since or first_seen(fingerprint, now)))
    return out


SYSTEM_TITLES = {'cpu_temp_c': ('Température CPU élevée', '°C'), 'ram_used_pct': ('Mémoire vive saturée', '%'),
                 'disk_used_pct': ('Carte SD / disque presque plein', '%'),
                 'pm5110_age_s': ('Acquisition PM5110 interrompue', 's')}


def system_alerts(now):
    health = cached('health', 15, engineering.system_health)
    out = []
    day = now.astimezone(CASA).date().isoformat()
    for name, (title, unit) in SYSTEM_TITLES.items():
        value = health.get(name)
        level = engineering.badge(name, value)
        if level not in ('warning', 'critical'):
            continue
        warn, crit = engineering.THRESHOLDS[name]
        if name == 'pm5110_age_s':
            last = health.get('pm5110_last_utc')
            fingerprint = f'system:pm5110_stale:{last}'
            detail = (f'Dernière mesure du compteur le {local_text(last)} (il y a {fr(value / 60, 0)} min ; '
                      f'seuils {warn // 60} / {crit // 60} min). Vérifier Node-RED, le câble RS485 et l’alimentation.')
            started = last
        else:
            fingerprint = f'system:{name}:{day}'
            detail = f'{fr(value, 1)} {unit} (seuils {warn} / {crit} {unit}) sur le Raspberry Pi.'
            started = first_seen(fingerprint, now)
        out.append(alert(fingerprint, 'system', level, title, detail, started, metric_value=value, unit=unit))
    return out


BUILDERS = (('water', water_alerts), ('ai', ai_alerts), ('pv', pv_alerts), ('system', system_alerts))


def read_acks():
    try:
        with ro_connect() as con:
            if not table_exists(con, 'alert_acks'):
                return {}
            return {fp: at for fp, at in con.execute('SELECT fingerprint, acknowledged_at FROM alert_acks')}
    except NoData:
        return {}


def collect(now=None):
    """Deduplicated, severity-sorted feed. A failing domain never hides the others."""
    now = now or datetime.now(UTC)
    found, errors = {}, []
    for domain, builder in BUILDERS:
        try:
            for item in builder(now):
                found.setdefault(item['fingerprint'], item)
        except Exception as error:   # Pragmatic isolation: report the domain, keep the feed.
            LOGGER.exception('Domaine d’alertes %s indisponible.', domain)
            errors.append({'domain': domain, 'error': f'{type(error).__name__}'})
    acks = read_acks()
    for item in found.values():
        if item['domain'] != 'ai' and item['fingerprint'] in acks:
            item['acknowledged'] = True
            item['acknowledged_at'] = acks[item['fingerprint']]
    alerts = sorted(found.values(), key=lambda a: (a['acknowledged'], -RANK[a['severity']],
                                                    -(parse_time(a['started_at']).timestamp() if a['started_at'] else 0)))
    active = [a for a in alerts if not a['acknowledged']]
    return {'active_count': len(active),
            'critical_count': sum(1 for a in active if a['severity'] == 'critical'),
            'warning_count': sum(1 for a in active if a['severity'] == 'warning'),
            'info_count': sum(1 for a in active if a['severity'] == 'info'),
            'by_domain': {d: sum(1 for a in active if a['domain'] == d) for d in DOMAINS},
            'alerts': alerts, 'errors': errors, 'server_time': now.isoformat()}


def feed():
    data = cached('feed', 5, collect)
    return {**data, 'dispatcher_status': DISPATCHER.status()}


def acknowledge(fingerprint):
    """AI anomalies: ``ai_anomalies.acknowledged``; other domains: ``alert_acks`` (current alerts only)."""
    if not FINGERPRINT.match(fingerprint or ''):
        return None
    try:
        with ro_connect() as con:
            row = con.execute('SELECT id FROM ai_anomalies WHERE fingerprint=?', (fingerprint,)).fetchone() \
                if table_exists(con, 'ai_anomalies') else None
    except NoData:
        row = None
    if row:
        ml_engine.acknowledge(row[0])
        clear_cache()
        return {'fingerprint': fingerprint, 'domain': 'ai', 'ai_anomaly_id': row[0], 'acknowledged': True}
    current = {a['fingerprint']: a for a in collect()['alerts']}
    if fingerprint not in current:
        return None
    init_db()
    with write_tx() as con:
        con.execute('INSERT INTO alert_acks(fingerprint, acknowledged_at) VALUES(?,?) '
                    'ON CONFLICT(fingerprint) DO NOTHING', (fingerprint, now_iso()))
    clear_cache()
    return {'fingerprint': fingerprint, 'domain': current[fingerprint]['domain'], 'acknowledged': True}


# ------------------------------------------------------------- delivery ----

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, 'redirection refusée', headers, fp)


_OPENER = build_opener(NoRedirect)


def TRANSPORT(url, body, headers, timeout):  # noqa: N802 — module-level hook, replaced by tests.
    """POST ``body`` and return the HTTP status. Raises on network errors (caught by the caller)."""
    request = Request(url, data=body, headers=headers, method='POST')
    with _OPENER.open(request, timeout=timeout) as response:
        response.read(2048)
        return response.status


def scrub(text, settings):
    text = str(text)
    for name in SECRETS:
        secret = settings.get(name)
        if secret:
            text = text.replace(secret, '•••')
    return text[:300]


def deliver(channel, settings, text, payload):
    """(ok, detail) for one request (<= 6 s). Never raises; secrets never appear in ``detail``."""
    try:
        if channel == 'telegram':
            url = f'https://api.telegram.org/bot{settings["telegram_bot_token"]}/sendMessage'
            body = json.dumps({'chat_id': settings['telegram_chat_id'], 'text': text,
                               'disable_web_page_preview': True}, ensure_ascii=False).encode()
            headers = {'Content-Type': 'application/json', 'User-Agent': 'ForgeEnergie/3'}
        else:
            url = settings['webhook_url']
            check_url_target(url)
            body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()
            headers = {'Content-Type': 'application/json', 'User-Agent': 'ForgeEnergie/3'}
            if settings.get('webhook_secret'):
                stamp = str(int(time.time()))
                digest = hmac.new(settings['webhook_secret'].encode(), stamp.encode() + b'.' + body, hashlib.sha256)
                headers.update({'X-Forge-Timestamp': stamp, 'X-Forge-Signature': 'sha256=' + digest.hexdigest()})
        status = TRANSPORT(url, body, headers, HTTP_TIMEOUT_S)
        ok = 200 <= int(status) < 300
        return ok, f'HTTP {status}'
    except HTTPError as error:
        return False, scrub(f'HTTP {error.code}', settings)
    except ValueError as error:
        return False, scrub(error, settings)
    except (URLError, OSError, TimeoutError) as error:
        reason = getattr(error, 'reason', error)
        return False, scrub(f'Réseau indisponible ({type(error).__name__}: {reason})', settings)
    except Exception as error:   # A notification must never take the dispatcher down.
        return False, scrub(f'Erreur {type(error).__name__}', settings)


LABELS = {'critical': 'CRITIQUE', 'warning': 'AVERTISSEMENT', 'info': 'INFO'}


def message_text(batch, total):
    lines = [f'Forge Énergie · {len(batch) if total == len(batch) else total} alerte(s) — ENSAM Meknès, Forge & Fonderie', '']
    for item in batch:
        lines.append(f'[{LABELS[item["severity"]]}] {item["title"]}')
        lines.append(item['detail'])
        if item.get('started_at'):
            lines.append(f'Depuis le {local_text(item["started_at"])} (heure de Casablanca).')
        lines.append('')
    if total > len(batch):
        lines.append(f'… et {total - len(batch)} autre(s) alerte(s) dans le Centre d’alertes.')
    lines.append('Acquittement : Forge Énergie › Centre d’alertes.')
    return '\n'.join(lines).strip()


def test_text():
    stamp = datetime.now(CASA).strftime('%d/%m/%Y à %H:%M')
    return ('Forge Énergie · message de test\n\nLes notifications push de Forge Énergie (ENSAM Meknès, Forge & Fonderie) '
            f'sont correctement configurées pour ce canal. Aucune alerte n’est associée à ce message.\nEnvoyé le {stamp} '
            '(heure de Casablanca).')


def channels(settings):
    out = []
    if settings['telegram_enabled'] and settings['telegram_bot_token'] and settings['telegram_chat_id']:
        out.append('telegram')
    if settings['webhook_enabled'] and settings['webhook_url']:
        out.append('webhook')
    return out


def log_dispatches(rows):
    if not rows:
        return
    init_db()
    with write_tx() as con:
        con.executemany('INSERT INTO alert_dispatches(sent_at, fingerprint, channel, severity, title, ok, detail) '
                        'VALUES (?,?,?,?,?,?,?)', rows)
        con.execute('DELETE FROM alert_dispatches WHERE id NOT IN '
                    '(SELECT id FROM alert_dispatches ORDER BY id DESC LIMIT ?)', (KEEP_DISPATCHES,))


def send_test():
    settings = stored_settings()
    targets = channels(settings)
    if not targets:
        raise ValueError('Aucun canal activé et configuré : renseignez Telegram ou le webhook, cochez-le, '
                         'enregistrez, puis relancez le test.')
    text, stamp = test_text(), now_iso()
    payload = {'source': 'forge-energie', 'event': 'test', 'sent_at': stamp, 'text': text, 'alerts': []}
    results, rows = [], []
    for channel in targets:
        ok, detail = deliver(channel, settings, text, payload)
        results.append({'channel': channel, 'ok': ok, 'detail': detail})
        rows.append((stamp, 'test', channel, 'info', 'Message de test', int(ok), detail))
    log_dispatches(rows)
    return {'ok': all(r['ok'] for r in results), 'results': results}


def dispatches(limit=50):
    try:
        with ro_connect() as con:
            if not table_exists(con, 'alert_dispatches'):
                return []
            columns = ('id', 'sent_at', 'fingerprint', 'channel', 'severity', 'title', 'ok', 'detail')
            rows = con.execute(f'SELECT {",".join(columns)} FROM alert_dispatches ORDER BY id DESC LIMIT ?',
                               (limit,)).fetchall()
    except NoData:
        return []
    return [{**dict(zip(columns, row)), 'ok': bool(row[6])} for row in rows]


def last_attempts(con):
    out = {}
    for fingerprint, channel, sent_at, ok in con.execute(
            'SELECT fingerprint, channel, sent_at, ok FROM alert_dispatches ORDER BY id'):
        out[(fingerprint, channel)] = (sent_at, ok)
    return out


def cooling(attempt, now, cooldown_minutes):
    if attempt is None:
        return False
    elapsed = now - parse_time(attempt[0])
    window = cooldown_minutes if attempt[1] else min(FAILURE_RETRY_MIN, cooldown_minutes)
    return elapsed < timedelta(minutes=window)


def eligible(item, now):
    if item['domain'] != 'ai':
        return True
    detected = item.get('detected_at')
    return bool(detected) and now - parse_time(detected) <= timedelta(hours=AI_FRESH_HOURS)


def mark_resolved(alerts, now):
    """Acknowledged non-AI alerts that are no longer active get ``resolved_at``; old rows are pruned."""
    current = {a['fingerprint'] for a in alerts}
    try:
        with ro_connect() as con:
            if not table_exists(con, 'alert_acks'):
                return 0
            pending = [fp for (fp,) in con.execute('SELECT fingerprint FROM alert_acks WHERE resolved_at IS NULL')
                       if fp not in current]
            old = con.execute('SELECT COUNT(*) FROM alert_acks WHERE resolved_at IS NOT NULL AND resolved_at<?',
                              ((now - timedelta(days=KEEP_ACK_DAYS)).isoformat(),)).fetchone()[0]
    except NoData:
        return 0
    if not pending and not old:
        return 0
    with write_tx() as con:
        con.executemany('UPDATE alert_acks SET resolved_at=? WHERE fingerprint=? AND resolved_at IS NULL',
                        [(now.isoformat(), fp) for fp in pending])
        con.execute('DELETE FROM alert_acks WHERE resolved_at IS NOT NULL AND resolved_at<?',
                    ((now - timedelta(days=KEEP_ACK_DAYS)).isoformat(),))
    return len(pending)


def tick(now=None):
    """One dispatcher pass. Returns a small report (used by tests and the status payload)."""
    now = now or datetime.now(UTC)
    data = collect(now)
    resolved = mark_resolved(data['alerts'], now)
    settings = stored_settings()
    report = {'at': now.isoformat(), 'resolved': resolved, 'sent': 0, 'failed': 0, 'skipped_cooldown': 0}
    targets = channels(settings) if settings['enabled'] else []
    if not targets:
        return report
    floor = RANK[settings['min_severity']]
    candidates = [a for a in data['alerts'] if not a['acknowledged'] and RANK[a['severity']] >= floor
                  and eligible(a, now)]
    if not candidates:
        return report
    try:
        with ro_connect() as con:
            attempts = last_attempts(con) if table_exists(con, 'alert_dispatches') else {}
    except NoData:
        attempts = {}
    rows = []
    for channel in targets:
        due = [a for a in candidates if not cooling(attempts.get((a['fingerprint'], channel)), now,
                                                     settings['cooldown_minutes'])]
        report['skipped_cooldown'] += len(candidates) - len(due)
        if not due:
            continue
        batch = due[:MAX_PER_MESSAGE]
        payload = {'source': 'forge-energie', 'event': 'alert', 'sent_at': now.isoformat(),
                   'alerts': [{k: a.get(k) for k in ('fingerprint', 'domain', 'severity', 'title', 'detail',
                                                      'started_at', 'page')} for a in batch]}
        ok, detail = deliver(channel, settings, message_text(batch, len(due)), payload)
        report['sent' if ok else 'failed'] += len(batch)
        rows += [(now.isoformat(), a['fingerprint'], channel, a['severity'], a['title'][:200], int(ok), detail)
                 for a in batch]
    log_dispatches(rows)
    return report


# ----------------------------------------------------------- dispatcher ----

def dispatcher_enabled():
    return os.environ.get('ENERGY_ALERT_DISPATCHER', '1').strip().lower() not in ('0', 'false', 'no', 'off')


class Dispatcher:
    def __init__(self):
        self.thread = None
        self.stopping = threading.Event()
        self.last_report = None
        self.last_error = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stopping.clear()
        self.thread = threading.Thread(target=self.run, name='forge-alert-dispatcher', daemon=True)
        self.thread.start()

    def run(self):
        try:   # Lower OS priority of this thread only (Linux): ingestion and the API come first.
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except (AttributeError, OSError):
            pass
        delay = STARTUP_GRACE_S
        while not self.stopping.wait(delay):
            try:
                self.last_report = tick()
                self.last_error = None
            except Exception as error:
                self.last_error = type(error).__name__
                LOGGER.exception('Passe du répartiteur d’alertes en échec ; nouvel essai dans 60 s.')
            delay = INTERVAL_S

    def stop(self):
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=5)

    def status(self):
        settings = stored_settings()
        last = dispatches(1)
        return {'enabled': settings['enabled'], 'running': bool(self.thread and self.thread.is_alive()),
                'env_enabled': dispatcher_enabled(), 'channels': channels(settings) if settings['enabled'] else [],
                'min_severity': settings['min_severity'], 'cooldown_minutes': settings['cooldown_minutes'],
                'last_dispatch': last[0] if last else None, 'last_pass': self.last_report, 'last_error': self.last_error}


DISPATCHER = Dispatcher()


def start():
    """Startup hook: migration + dispatcher. Any failure leaves the rest of Forge Énergie untouched."""
    try:
        init_db()
        if dispatcher_enabled():
            DISPATCHER.start()
            return True
    except Exception:
        LOGGER.exception('Répartiteur d’alertes non démarré ; le reste de Forge Énergie fonctionne normalement.')
    return False
