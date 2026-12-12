"""モバイルアプリ向け API v1 のルート。仕様: docs/api/openapi.yaml"""
import json
import logging
import os
import sqlite3
import uuid
from datetime import date, datetime, timedelta

from flask import Blueprint, current_app, jsonify, request, url_for
from werkzeug.exceptions import HTTPException

import device_manager as dm

from . import ai
from . import alerts as alert_rules
from . import serializers as s
from .auth import check_bearer_token
from .errors import ApiError, bad_request, error_response, not_found

logger = logging.getLogger(__name__)

API_VERSION = '1.2.0'
FEATURES = ['observations', 'observation_parse', 'sensor_history', 'daily_analysis', 'alerts', 'plant_create']
MAX_OBSERVATION_IMAGES = 3
MAX_PLANT_NAME_LENGTH = 100
MAX_NOTES_LENGTH = 4000
MAX_PARSE_TEXT_LENGTH = 2000

api_v1_bp = Blueprint('api_v1', __name__, url_prefix='/api/v1')


# --- 共通処理 ---

@api_v1_bp.before_request
def _authenticate():
    check_bearer_token()


@api_v1_bp.errorhandler(ApiError)
def _handle_api_error(e):
    return error_response(e.status, e.code, e.message)


@api_v1_bp.errorhandler(HTTPException)
def _handle_http_error(e):
    code = {413: 'payload_too_large', 404: 'not_found', 400: 'bad_request'}.get(e.code, 'bad_request')
    return error_response(e.code, code, e.description or e.name)


@api_v1_bp.errorhandler(Exception)
def _handle_unexpected_error(e):
    logger.exception("Unhandled error in /api/v1")
    return error_response(500, 'internal', 'サーバー内部でエラーが発生しました。')


def _date_arg(name, default=None):
    value = request.args.get(name)
    if value is None or value == '':
        return default
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise bad_request(f"'{name}' は YYYY-MM-DD 形式で指定してください。")


def _int_arg(name, default, minimum, maximum):
    value = request.args.get(name)
    if value is None or value == '':
        return default
    try:
        number = int(value)
    except ValueError:
        raise bad_request(f"'{name}' は整数で指定してください。")
    if not minimum <= number <= maximum:
        raise bad_request(f"'{name}' は {minimum} 以上 {maximum} 以下で指定してください。")
    return number


def _date_range():
    to_date = _date_arg('to', s.today_local())
    from_date = _date_arg('from', to_date - timedelta(days=29))
    if from_date > to_date:
        raise bad_request("'from' は 'to' 以前の日付にしてください。")
    return from_date, to_date


_PLANT_SELECT = """
    SELECT mp.*, mp.image_url AS managed_image_url,
           p.genus, p.species, p.variety, p.origin_country, p.origin_region,
           p.image_url AS library_image_url, p.monthly_temps_json,
           p.growing_fast_temp_high, p.growing_fast_temp_low,
           p.growing_slow_temp_high, p.growing_slow_temp_low,
           p.hot_dormancy_temp_high, p.hot_dormancy_temp_low,
           p.cold_dormancy_temp_high, p.cold_dormancy_temp_low,
           p.lethal_temp_high, p.lethal_temp_low,
           p.watering_growing, p.watering_slow_growing,
           p.watering_hot_dormancy, p.watering_cold_dormancy
    FROM managed_plants mp
    LEFT JOIN plants p ON mp.library_plant_id = p.plant_id
"""


def _get_plant_row(conn, plant_id):
    row = conn.execute(_PLANT_SELECT + " WHERE mp.managed_plant_id = ?", (plant_id,)).fetchone()
    if not row:
        raise not_found(f"植物 '{plant_id}' が見つかりません。")
    return dict(row)


def _latest_reading(conn, plant, end_of_day):
    """基準日の終わりまでで最新の測定値。土壌センサーを優先し、無ければ環境センサー。"""
    candidates = (
        ('soil_sensor', plant.get('assigned_plant_sensor_id')),
        ('environment_sensor', plant.get('assigned_switchbot_id')),
    )
    for source, device_id in candidates:
        if not device_id:
            continue
        row = conn.execute("""
            SELECT s.*, d.battery_level
            FROM sensor_data s JOIN devices d ON s.device_id = d.device_id
            WHERE s.device_id = ? AND s.timestamp <= ?
            ORDER BY s.timestamp DESC LIMIT 1
        """, (device_id, end_of_day)).fetchone()
        if row:
            out = s.reading(row)
            out['source'] = source
            out['battery_level'] = row['battery_level']
            return out
    return None


def _latest_analysis(conn, plant_id, target_date):
    return conn.execute("""
        SELECT * FROM daily_plant_analysis
        WHERE managed_plant_id = ? AND analysis_date <= ?
        ORDER BY analysis_date DESC LIMIT 1
    """, (plant_id, target_date.isoformat())).fetchone()


def _plant_summary(conn, plant, target_date):
    end_of_day = f"{target_date.isoformat()} 23:59:59"
    return {
        'plant_id': plant['managed_plant_id'],
        'name': plant['plant_name'],
        'image_url': plant.get('managed_image_url') or plant.get('library_image_url'),
        'library': s.library(plant),
        'latest_reading': _latest_reading(conn, plant, end_of_day),
        'analysis': s.analysis_snapshot(_latest_analysis(conn, plant['managed_plant_id'], target_date)),
    }


# --- meta ---

@api_v1_bp.route('/meta', methods=['GET'])
def get_meta():
    return jsonify({
        'api_version': API_VERSION,
        'server_time': s.now_local().isoformat(timespec='seconds'),
        'timezone': current_app.config.get('API_TIMEZONE_NAME'),
        'features': FEATURES,
    })


# --- plants ---

@api_v1_bp.route('/plants', methods=['GET'])
def list_plants():
    target_date = _date_arg('date', s.today_local())
    conn = dm.get_db_connection()
    try:
        rows = conn.execute(_PLANT_SELECT + " ORDER BY mp.plant_name").fetchall()
        plants = [_plant_summary(conn, dict(r), target_date) for r in rows]
    finally:
        conn.close()
    return jsonify({'plants': plants})


@api_v1_bp.route('/alerts', methods=['GET'])
def list_alerts():
    """いま出ている警告。判定は alerts.py。"""
    now = s.now_local()
    conn = dm.get_db_connection()
    try:
        rows = conn.execute(_PLANT_SELECT + " ORDER BY mp.plant_name").fetchall()
        found = [a for r in rows for a in alert_rules.plant_alerts(conn, dict(r), now)]
    finally:
        conn.close()
    found.sort(key=alert_rules.sort_key)
    return jsonify({'generated_at': now.isoformat(timespec='seconds'), 'alerts': found})


@api_v1_bp.route('/plants/<plant_id>', methods=['GET'])
def get_plant(plant_id):
    conn = dm.get_db_connection()
    try:
        detail = _plant_detail(conn, plant_id)
    finally:
        conn.close()
    return jsonify(detail)


def _plant_detail(conn, plant_id):
    """PlantDetail の形。植物が無ければ 404。"""
    plant = _get_plant_row(conn, plant_id)
    detail = _plant_summary(conn, plant, s.today_local())

    devices = []
    for role, device_id in (('soil_sensor', plant.get('assigned_plant_sensor_id')),
                            ('environment_sensor', plant.get('assigned_switchbot_id'))):
        if not device_id:
            continue
        d = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        d = dict(d) if d else {}
        devices.append({
            'device_id': device_id,
            'role': role,
            'device_name': d.get('device_name'),
            'connection_status': d.get('connection_status'),
            'battery_level': d.get('battery_level'),
            'last_seen': s.iso_datetime(d.get('last_seen')),
        })

    try:
        monthly_temps = json.loads(plant['monthly_temps_json']) if plant.get('monthly_temps_json') else None
    except (TypeError, ValueError):
        monthly_temps = None
    if monthly_temps is not None and not isinstance(monthly_temps, dict):
        monthly_temps = {'values': monthly_temps}

    detail.update({
        'devices': devices,
        'thresholds': s.thresholds(plant),
        'watering': {
            'guidance_growing': plant.get('watering_growing'),
            'guidance_slow_growing': plant.get('watering_slow_growing'),
            'guidance_hot_dormancy': plant.get('watering_hot_dormancy'),
            'guidance_cold_dormancy': plant.get('watering_cold_dormancy'),
            'dry_days_fast_growth': plant.get('watering_days_fast_growth'),
            'dry_days_slow_growth': plant.get('watering_days_slow_growth'),
            'dry_days_hot_dormancy': plant.get('watering_days_hot_dormancy'),
            'dry_days_cold_dormancy': plant.get('watering_days_cold_dormancy'),
            'soil_moisture_dry_threshold_voltage': plant.get('soil_moisture_dry_threshold_voltage'),
            'soil_moisture_wet_threshold_voltage': plant.get('soil_moisture_wet_threshold_voltage'),
        },
        'monthly_temps': monthly_temps,
    })
    return detail


def _plant_id_for_request(client_request_id):
    """作る植物の ID。client_request_id から決めるので、再送しても同じ植物になる。"""
    return f"mp_{uuid.UUID(client_request_id).hex}"


def _optional_form_text(name):
    return (request.form.get(name) or '').strip() or None


def _check_device(conn, device_id, role, field):
    """割り当てるセンサーがあり、役割（土壌 / 環境）に合っているか確かめる。"""
    row = conn.execute("SELECT device_type FROM devices WHERE device_id = ?", (device_id,)).fetchone()
    if not row:
        raise bad_request(f"'{field}' のセンサー '{device_id}' が見つかりません。")
    if s.device_role(row['device_type']) != role:
        raise bad_request(f"'{field}' に指定したセンサー '{device_id}' は {role} ではありません。")


@api_v1_bp.route('/plants', methods=['POST'])
def create_plant():
    client_request_id = (request.form.get('client_request_id') or '').strip()
    try:
        client_request_id = str(uuid.UUID(client_request_id))
    except ValueError:
        raise bad_request("'client_request_id' に UUID を指定してください。")

    name = _optional_form_text('name')
    if not name:
        raise bad_request("'name' を入力してください。")
    if len(name) > MAX_PLANT_NAME_LENGTH:
        raise bad_request(f"'name' は {MAX_PLANT_NAME_LENGTH} 文字までです。")
    library_plant_id = _optional_form_text('library_plant_id')
    soil_sensor_id = _optional_form_text('soil_sensor_id')
    environment_sensor_id = _optional_form_text('environment_sensor_id')
    images = _validate_images(request.files.getlist('image'), max_count=1)

    plant_id = _plant_id_for_request(client_request_id)
    conn = dm.get_db_connection()
    try:
        if conn.execute("SELECT 1 FROM managed_plants WHERE managed_plant_id = ?", (plant_id,)).fetchone():
            return jsonify(_plant_detail(conn, plant_id)), 200

        if library_plant_id and not conn.execute(
                "SELECT 1 FROM plants WHERE plant_id = ?", (library_plant_id,)).fetchone():
            raise bad_request(f"ライブラリの植物 '{library_plant_id}' が見つかりません。")
        if soil_sensor_id:
            _check_device(conn, soil_sensor_id, 'soil_sensor', 'soil_sensor_id')
        if environment_sensor_id:
            _check_device(conn, environment_sensor_id, 'environment_sensor', 'environment_sensor_id')

        saved = _save_images(images, folder_key='UPLOAD_FOLDER', url_dir='uploads/plant_images', prefix='plant')
        image_url = saved[0][1] if saved else None
        try:
            conn.execute("""
                INSERT INTO managed_plants (managed_plant_id, plant_name, library_plant_id,
                    assigned_plant_sensor_id, assigned_switchbot_id, image_url)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (plant_id, name, library_plant_id, soil_sensor_id, environment_sensor_id, image_url))
            conn.commit()
        except sqlite3.IntegrityError:
            # 同じ client_request_id のリクエストが同時に届いた場合
            conn.rollback()
            _remove_files(saved)
            if conn.execute("SELECT 1 FROM managed_plants WHERE managed_plant_id = ?", (plant_id,)).fetchone():
                return jsonify(_plant_detail(conn, plant_id)), 200
            raise

        detail = _plant_detail(conn, plant_id)
    finally:
        conn.close()
    return jsonify(detail), 201


@api_v1_bp.route('/library-plants', methods=['GET'])
def list_library_plants():
    conn = dm.get_db_connection()
    try:
        rows = conn.execute("""
            SELECT plant_id AS library_plant_id, genus, species, variety,
                   origin_country, origin_region, image_url AS library_image_url
            FROM plants
            ORDER BY genus COLLATE NOCASE, species COLLATE NOCASE, variety COLLATE NOCASE, plant_id
        """).fetchall()
    finally:
        conn.close()
    return jsonify({'library_plants': [s.library(r) for r in rows]})


@api_v1_bp.route('/devices', methods=['GET'])
def list_devices():
    """植物に割り当てられるセンサーの一覧。"""
    conn = dm.get_db_connection()
    try:
        rows = conn.execute("SELECT * FROM devices ORDER BY device_name COLLATE NOCASE, device_id").fetchall()
        assignments = conn.execute("""
            SELECT managed_plant_id, assigned_plant_sensor_id, assigned_switchbot_id
            FROM managed_plants ORDER BY plant_name
        """).fetchall()
    finally:
        conn.close()

    devices = []
    for row in rows:
        row = dict(row)
        role = s.device_role(row.get('device_type'))
        if role is None:
            continue
        column = 'assigned_plant_sensor_id' if role == 'soil_sensor' else 'assigned_switchbot_id'
        devices.append({
            'device_id': row['device_id'],
            'role': role,
            'device_name': row.get('device_name'),
            'connection_status': row.get('connection_status'),
            'battery_level': row.get('battery_level'),
            'last_seen': s.iso_datetime(row.get('last_seen')),
            'assigned_plant_ids': [a['managed_plant_id'] for a in assignments if a[column] == row['device_id']],
        })
    return jsonify({'devices': devices})


@api_v1_bp.route('/plants/<plant_id>/summary', methods=['GET'])
def get_plant_summary(plant_id):
    today = s.today_local()
    target_date = _date_arg('date', today)
    conn = dm.get_db_connection()
    try:
        plant = _get_plant_row(conn, plant_id)
        summary = _plant_summary(conn, plant, target_date)

        day = conn.execute("""
            SELECT daily_temp_max, daily_temp_min, daily_humidity_ave,
                   daily_light_max, daily_soil_moisture_ave
            FROM daily_plant_analysis
            WHERE managed_plant_id = ? AND analysis_date = ?
        """, (plant_id, target_date.isoformat())).fetchone()
        day = dict(day) if day else {}

        last_watered = conn.execute("""
            SELECT MAX(substr(observed_at, 1, 10)) AS d FROM plant_observations
            WHERE managed_plant_id = ? AND watered = 1 AND substr(observed_at, 1, 10) <= ?
        """, (plant_id, target_date.isoformat())).fetchone()['d']

        recent_rows = conn.execute("""
            SELECT * FROM plant_observations
            WHERE managed_plant_id = ? AND substr(observed_at, 1, 10) BETWEEN ? AND ?
            ORDER BY observed_at DESC, created_at DESC LIMIT 10
        """, (plant_id, (target_date - timedelta(days=29)).isoformat(), target_date.isoformat())).fetchall()
    finally:
        conn.close()

    latest = summary['latest_reading']
    data_age_minutes = None
    if latest and latest.get('timestamp'):
        reference = s.now_local() if target_date >= today else \
            s.parse_db_datetime(f"{target_date.isoformat()} 23:59:59")
        data_age_minutes = max(0, int((reference - s.parse_db_datetime(latest['timestamp'])).total_seconds() // 60))

    return jsonify({
        'plant_id': summary['plant_id'],
        'name': summary['name'],
        'date': target_date.isoformat(),
        'analysis': summary['analysis'],
        'latest_reading': latest,
        'data_age_minutes': data_age_minutes,
        'today': {
            'temp_max': day.get('daily_temp_max'),
            'temp_min': day.get('daily_temp_min'),
            'humidity_ave': day.get('daily_humidity_ave'),
            'light_max': day.get('daily_light_max'),
            'soil_moisture_ave': day.get('daily_soil_moisture_ave'),
        },
        'thresholds': s.thresholds(plant),
        'last_watered_on': last_watered,
        'days_since_watered': (target_date - date.fromisoformat(last_watered)).days if last_watered else None,
        'recent_events': [s.observation(r) for r in recent_rows],
    })


# --- sensors ---

_AGGREGATES = {
    # period: (期間の SQLite 修飾子, まとめる単位の式)
    '7d': ("-7 days", "strftime('%Y-%m-%d %H:00:00', timestamp)"),
    '30d': ("-1 month", "strftime('%Y-%m-%d', timestamp) || ' ' || "
                        "printf('%02d:00:00', (CAST(strftime('%H', timestamp) AS INTEGER) / 6) * 6)"),
    '1y': ("-1 year", "strftime('%Y-%m-%d 00:00:00', timestamp)"),
}
_MINMAX_FIELDS = ('temperature', 'humidity', 'light_lux', 'soil_moisture',
                  'soil_temperature1', 'soil_temperature2')


@api_v1_bp.route('/plants/<plant_id>/sensor-history', methods=['GET'])
def get_sensor_history(plant_id):
    period = request.args.get('period', '24h')
    if period not in ('24h', '7d', '30d', '1y'):
        raise bad_request("'period' は 24h / 7d / 30d / 1y のいずれかです。")
    source_arg = request.args.get('source', 'auto')
    if source_arg not in ('auto', 'soil_sensor', 'environment_sensor'):
        raise bad_request("'source' は auto / soil_sensor / environment_sensor のいずれかです。")
    target_date = _date_arg('date', s.today_local())

    conn = dm.get_db_connection()
    try:
        plant = _get_plant_row(conn, plant_id)
        options = {'soil_sensor': plant.get('assigned_plant_sensor_id'),
                   'environment_sensor': plant.get('assigned_switchbot_id')}
        if source_arg == 'auto':
            source = 'soil_sensor' if options['soil_sensor'] else \
                ('environment_sensor' if options['environment_sensor'] else None)
        else:
            source = source_arg if options[source_arg] else None
        device_id = options.get(source) if source else None

        rows = []
        if device_id:
            if period == '24h':
                rows = conn.execute(f"""
                    SELECT timestamp, {', '.join(s.READING_FIELDS)}
                    FROM sensor_data
                    WHERE device_id = ? AND timestamp BETWEEN ? AND ?
                    ORDER BY timestamp ASC
                """, (device_id, f"{target_date.isoformat()} 00:00:00",
                      f"{target_date.isoformat()} 23:59:59")).fetchall()
            else:
                modifier, bucket = _AGGREGATES[period]
                columns = [f"AVG({f}) AS {f}" for f in s.READING_FIELDS]
                columns += [f"MAX({f}) AS {f}_max, MIN({f}) AS {f}_min" for f in _MINMAX_FIELDS]
                end_of_day = f"{target_date.isoformat()} 23:59:59"
                rows = conn.execute(f"""
                    SELECT {bucket} AS bucket, {', '.join(columns)}
                    FROM sensor_data
                    WHERE device_id = ? AND timestamp BETWEEN datetime(?, '{modifier}') AND ?
                    GROUP BY bucket
                    ORDER BY bucket ASC
                """, (device_id, end_of_day, end_of_day)).fetchall()
    finally:
        conn.close()

    points = []
    for row in rows:
        row = dict(row)
        if 'bucket' in row:
            row['timestamp'] = row.pop('bucket')
        point = s.reading(row)
        if period != '24h':
            for f in _MINMAX_FIELDS:
                point[f'{f}_max'] = row.get(f'{f}_max')
                point[f'{f}_min'] = row.get(f'{f}_min')
        points.append(point)

    return jsonify({
        'plant_id': plant_id,
        'period': period,
        'source': source,
        'device_id': device_id,
        'points': points,
        'thresholds': s.thresholds(plant),
    })


@api_v1_bp.route('/plants/<plant_id>/daily-analysis', methods=['GET'])
def list_daily_analysis(plant_id):
    from_date, to_date = _date_range()
    conn = dm.get_db_connection()
    try:
        plant = _get_plant_row(conn, plant_id)
        rows = conn.execute("""
            SELECT * FROM daily_plant_analysis
            WHERE managed_plant_id = ? AND analysis_date BETWEEN ? AND ?
            ORDER BY analysis_date ASC
        """, (plant_id, from_date.isoformat(), to_date.isoformat())).fetchall()
    finally:
        conn.close()

    def mma(row, prefix):
        return {k: row.get(f'daily_{prefix}_{k}') for k in ('max', 'min', 'ave')}

    days = []
    for row in rows:
        row = dict(row)
        snapshot = s.analysis_snapshot(row)
        days.append({
            'analysis_date': snapshot['analysis_date'],
            'temperature': mma(row, 'temp'),
            'humidity': mma(row, 'humidity'),
            'light_lux': mma(row, 'light'),
            'soil_moisture': mma(row, 'soil_moisture'),
            'soil_temperature1': mma(row, 'soil_temp1'),
            'soil_temperature2': mma(row, 'soil_temp2'),
            'growth_period': snapshot['growth_period'],
            'survival_limit_status': snapshot['survival_limit_status'],
            'soil_state': snapshot['soil_state'],
            'watering_advice': snapshot['watering_advice'],
        })
    return jsonify({'days': days, 'thresholds': s.thresholds(plant)})


# --- observations ---

@api_v1_bp.route('/plants/<plant_id>/observations', methods=['GET'])
def list_observations(plant_id):
    from_date, to_date = _date_range()
    limit = _int_arg('limit', 50, 1, 200)
    offset = _int_arg('offset', 0, 0, 1_000_000)
    params = (plant_id, from_date.isoformat(), to_date.isoformat())
    where = "WHERE managed_plant_id = ? AND substr(observed_at, 1, 10) BETWEEN ? AND ?"

    conn = dm.get_db_connection()
    try:
        _get_plant_row(conn, plant_id)
        total = conn.execute(f"SELECT COUNT(*) FROM plant_observations {where}", params).fetchone()[0]
        rows = conn.execute(f"""
            SELECT * FROM plant_observations {where}
            ORDER BY observed_at DESC, created_at DESC, id DESC
            LIMIT ? OFFSET ?
        """, params + (limit, offset)).fetchall()
    finally:
        conn.close()
    return jsonify({'observations': [s.observation(r) for r in rows], 'total': total})


def _form_bool(name):
    value = request.form.get(name)
    if value is None or value.strip() == '':
        return False
    lowered = value.strip().lower()
    if lowered in ('true', '1', 'on', 'yes'):
        return True
    if lowered in ('false', '0', 'off', 'no'):
        return False
    raise bad_request(f"'{name}' は true か false で指定してください。")


def _find_by_client_request_id(conn, client_request_id):
    return conn.execute("SELECT * FROM plant_observations WHERE client_request_id = ?",
                        (client_request_id,)).fetchone()


def _validate_images(files, max_count=MAX_OBSERVATION_IMAGES):
    files = [f for f in files if f and f.filename]
    if len(files) > max_count:
        raise bad_request(f"写真は {max_count} 枚までです。")
    allowed = current_app.config.get('ALLOWED_EXTENSIONS', {'png', 'jpg', 'jpeg', 'gif'})
    for f in files:
        ext = f.filename.rsplit('.', 1)[-1].lower() if '.' in f.filename else ''
        if ext not in allowed:
            raise bad_request(f"対応していない画像形式です: {f.filename}")
    return files


def _save_images(files, folder_key='OBSERVATION_IMAGE_FOLDER', url_dir='uploads/observation_images', prefix='obs'):
    """写真を static 配下に保存し、(ファイルのパス, URL) の一覧を返す。"""
    folder = current_app.config[folder_key]
    os.makedirs(folder, exist_ok=True)
    saved = []
    for f in files:
        ext = f.filename.rsplit('.', 1)[-1].lower()
        filename = f"{prefix}_{uuid.uuid4().hex[:12]}.{ext}"
        path = os.path.join(folder, filename)
        f.save(path)
        saved.append((path, url_for('static', filename=f'{url_dir}/{filename}')))
    return saved


def _remove_files(saved):
    for path, _ in saved:
        try:
            os.remove(path)
        except OSError:
            pass


@api_v1_bp.route('/plants/<plant_id>/observations', methods=['POST'])
def create_observation(plant_id):
    client_request_id = (request.form.get('client_request_id') or '').strip()
    try:
        client_request_id = str(uuid.UUID(client_request_id))
    except ValueError:
        raise bad_request("'client_request_id' に UUID を指定してください。")

    observed_on = (request.form.get('observed_on') or '').strip()
    if observed_on:
        try:
            observed_on = date.fromisoformat(observed_on).isoformat()
        except ValueError:
            raise bad_request("'observed_on' は YYYY-MM-DD 形式で指定してください。")
    else:
        observed_on = s.today_local().isoformat()

    flags = {name: _form_bool(name) for name in s.OBSERVATION_BOOL_FIELDS}
    pest = (request.form.get('pest_detected') or '').strip() or None
    notes = (request.form.get('notes') or '').strip() or None
    if notes and len(notes) > MAX_NOTES_LENGTH:
        raise bad_request(f"'notes' は {MAX_NOTES_LENGTH} 文字までです。")
    images = _validate_images(request.files.getlist('images'))

    conn = dm.get_db_connection()
    try:
        _get_plant_row(conn, plant_id)
        existing = _find_by_client_request_id(conn, client_request_id)
        if existing:
            return jsonify(s.observation(existing)), 200

        saved = _save_images(images)
        try:
            cursor = conn.execute(f"""
                INSERT INTO plant_observations
                    (managed_plant_id, observed_at, {', '.join(s.OBSERVATION_BOOL_FIELDS)},
                     pest_detected, notes, observation_images, client_request_id)
                VALUES (?, ?, {', '.join('?' for _ in s.OBSERVATION_BOOL_FIELDS)}, ?, ?, ?, ?)
            """, (plant_id, observed_on, *(int(flags[n]) for n in s.OBSERVATION_BOOL_FIELDS),
                  pest, notes, json.dumps([u for _, u in saved], ensure_ascii=False), client_request_id))
            conn.commit()
        except sqlite3.IntegrityError:
            # 同じ client_request_id のリクエストが同時に届いた場合
            conn.rollback()
            _remove_files(saved)
            existing = _find_by_client_request_id(conn, client_request_id)
            if existing:
                return jsonify(s.observation(existing)), 200
            raise

        row = conn.execute("SELECT * FROM plant_observations WHERE id = ?", (cursor.lastrowid,)).fetchone()
    finally:
        conn.close()
    return jsonify(s.observation(row)), 201


@api_v1_bp.route('/plants/<plant_id>/observation-months', methods=['GET'])
def list_observation_months(plant_id):
    conn = dm.get_db_connection()
    try:
        _get_plant_row(conn, plant_id)
        rows = conn.execute("""
            SELECT DISTINCT substr(observed_at, 1, 7) AS ym FROM plant_observations
            WHERE managed_plant_id = ? ORDER BY ym DESC
        """, (plant_id,)).fetchall()
    finally:
        conn.close()
    return jsonify({'months': [r['ym'] for r in rows]})


# --- ai ---

@api_v1_bp.route('/observations/parse', methods=['POST'])
def parse_observation():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise bad_request("JSON の本文が必要です。")
    text = body.get('text')
    if not isinstance(text, str) or not text.strip():
        raise bad_request("'text' を入力してください。")
    text = text.strip()
    if len(text) > MAX_PARSE_TEXT_LENGTH:
        raise bad_request(f"'text' は {MAX_PARSE_TEXT_LENGTH} 文字までです。")

    plant_label = None
    plant_id = body.get('plant_id')
    if plant_id is not None:
        if not isinstance(plant_id, str):
            raise bad_request("'plant_id' は文字列で指定してください。")
        conn = dm.get_db_connection()
        try:
            plant = _get_plant_row(conn, plant_id)
        finally:
            conn.close()
        names = [plant.get('genus'), plant.get('species'), plant.get('variety')]
        scientific = ' '.join(n for n in names if n)
        plant_label = f"{plant['plant_name']}（{scientific}）" if scientific else plant['plant_name']

    draft = ai.parse_observation_text(
        text,
        api_key=current_app.config.get('ANTHROPIC_API_KEY'),
        model=current_app.config.get('ANTHROPIC_OBSERVATION_MODEL'),
        today=s.today_local(),
        plant_label=plant_label,
    )
    draft['source_text'] = text
    return jsonify(draft)
