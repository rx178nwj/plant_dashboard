"""DB の行を API v1 の形に変換する。"""
import json
from datetime import date, datetime, timedelta, timezone

from flask import current_app

READING_FIELDS = (
    'temperature', 'humidity', 'light_lux', 'soil_moisture',
    'soil_temperature1', 'soil_temperature2', 'soil_temperature3', 'soil_temperature4',
    'capacitance_ch1', 'capacitance_ch2', 'capacitance_ch3', 'capacitance_ch4',
)

OBSERVATION_BOOL_FIELDS = (
    'event_new_bud', 'event_leaves_dropped', 'event_flower_stem',
    'event_flowering', 'event_offset_pup',
    'watered', 'fertilized', 'repotted', 'pruned',
)

THRESHOLD_FIELDS = (
    'growing_fast_temp_high', 'growing_fast_temp_low',
    'growing_slow_temp_high', 'growing_slow_temp_low',
    'hot_dormancy_temp_high', 'hot_dormancy_temp_low',
    'cold_dormancy_temp_high', 'cold_dormancy_temp_low',
    'lethal_temp_high', 'lethal_temp_low',
)


def api_tz():
    return timezone(timedelta(hours=current_app.config.get('API_UTC_OFFSET_HOURS', 9)))


def now_local():
    return datetime.now(api_tz())


def today_local():
    return now_local().date()


def parse_db_datetime(value):
    """DB の日時（タイムゾーンなしの現地時刻）を、ずれ付きの datetime にする。"""
    if value is None or value == '':
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip().replace('T', ' ')
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=api_tz())
    return dt


def iso_datetime(value):
    dt = parse_db_datetime(value)
    return dt.isoformat(timespec='seconds') if dt else None


def iso_date(value):
    """'YYYY-MM-DD' や 'YYYY-MM-DD HH:MM:SS' から日付部分だけを返す。"""
    if value is None or value == '':
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()[:10]
    return str(value)[:10]


def reading(row):
    """測定値の行を SensorReading の形にする（無い項目は None）。"""
    row = dict(row)
    out = {'timestamp': iso_datetime(row.get('timestamp'))}
    for field in READING_FIELDS:
        out[field] = row.get(field)
    return out


def thresholds(row):
    row = dict(row) if row else {}
    return {field: row.get(field) for field in THRESHOLD_FIELDS}


def analysis_snapshot(row):
    if not row:
        return None
    row = dict(row)
    return {
        'analysis_date': iso_date(row.get('analysis_date')),
        'growth_period': row.get('growth_period') or 'unknown',
        'survival_limit_status': row.get('survival_limit_status') or 'unknown',
        'soil_state': row.get('watering_status'),
        'watering_advice': row.get('watering_advice'),
    }


def device_role(device_type):
    """devices.device_type を API の役割にする。植物に割り当てられない種類なら None。"""
    if device_type == 'plant_sensor':
        return 'soil_sensor'
    if device_type and device_type.startswith('switchbot_'):
        return 'environment_sensor'
    return None


def library(row):
    row = dict(row)
    if not row.get('library_plant_id'):
        return None
    return {
        'library_plant_id': row['library_plant_id'],
        'genus': row.get('genus'),
        'species': row.get('species'),
        'variety': row.get('variety'),
        'origin_country': row.get('origin_country'),
        'origin_region': row.get('origin_region'),
        'image_url': row.get('library_image_url'),
    }


def observation(row):
    row = dict(row)
    try:
        images = json.loads(row.get('observation_images') or '[]')
    except (TypeError, ValueError):
        images = []
    out = {
        'id': row['id'],
        'plant_id': row['managed_plant_id'],
        'observed_on': iso_date(row.get('observed_at')),
        'images': images,
        'created_at': iso_datetime(row.get('created_at')),
        'client_request_id': row.get('client_request_id'),
    }
    for field in OBSERVATION_BOOL_FIELDS:
        out[field] = bool(row.get(field))
    out['pest_detected'] = row.get('pest_detected')
    out['notes'] = row.get('notes')
    return out
