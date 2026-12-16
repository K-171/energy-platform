"""Site-specific acquisition defaults, read once from the environment (see ``.env.example``).

No broker address or campus topic is hardcoded in the repository. Precedence, highest first:
1. what an administrator saved in « Paramètres & tarifs → Sources » (SQLite ``app_settings``);
2. these environment variables (``ENERGY_MQTT_HOST``, ``ENERGY_PV_TOPIC``, ``ENERGY_WATER_TOPIC``…);
3. neutral placeholders: an empty broker host, which keeps both MQTT collectors idle
   (status « Non configuré », no socket, no reconnect loop, no alert) until one is configured.
Standard library only; invalid environment values are ignored with a warning, never fatal.
"""
import logging
import os
import re

LOGGER = logging.getLogger('forge.site')
HOST = re.compile(r'^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$')
KEY = re.compile(r'^[A-Za-z0-9_.\-]{1,64}$')
UNCONFIGURED = ('Broker MQTT non configuré : renseignez-le dans Paramètres & tarifs → Sources '
                '(ou la variable ENERGY_MQTT_HOST).')


def _raw(name):
    return os.environ.get(name, '').strip()


def host(name='ENERGY_MQTT_HOST'):
    value = _raw(name)
    if value and not HOST.match(value):
        LOGGER.warning('%s invalide : ignoré (collecteurs MQTT non configurés).', name)
        return ''
    return value


def topic(name, fallback):
    value = _raw(name)
    if value and (len(value) > 200 or any(c in value for c in '#+\x00')):
        LOGGER.warning('%s invalide (caractère générique ou trop long) : « %s » conservé.', name, fallback)
        return fallback
    return value or fallback


def integer(name, fallback, low, high):
    value = _raw(name)
    if not value:
        return fallback
    try:
        number = int(value)
    except ValueError:
        number = None
    if number is None or not low <= number <= high:
        LOGGER.warning('%s invalide : %s conservé.', name, fallback)
        return fallback
    return number


def keys(name, fallback):
    value = _raw(name)
    if not value:
        return list(fallback)
    parsed = [part.strip() for part in value.replace(';', ',').split(',') if part.strip()]
    if not parsed or len(parsed) > 16 or not all(KEY.match(part) for part in parsed):
        LOGGER.warning('%s invalide : %s conservé.', name, ', '.join(fallback))
        return list(fallback)
    return list(dict.fromkeys(parsed))


MQTT_HOST = host()
MQTT_PORT = integer('ENERGY_MQTT_PORT', 1883, 1, 65535)
PV_TOPIC = topic('ENERGY_PV_TOPIC', 'campus/pv')
PV_ARRAY_INDEX = integer('ENERGY_PV_ARRAY_INDEX', 9, 0, 63)
WATER_TOPIC = topic('ENERGY_WATER_TOPIC', 'campus/water')
WATER_ARRAY_INDEX = integer('ENERGY_WATER_ARRAY_INDEX', 4, 0, 63)
WATER_JSON_KEYS = keys('ENERGY_WATER_JSON_KEYS', ('flow_1', 'flow_2'))
