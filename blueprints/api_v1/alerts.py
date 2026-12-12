"""植物の警告を判定する（GET /api/v1/alerts）。

判定はここに集め、アプリ（定期的な問い合わせ）からも、将来の通知の仕組みからも同じ結果を使えるようにする。
警告の ID は「植物 + 種類（+ センサー）」で決まるので、同じ状態が続くあいだは同じ ID になる。
アプリはこの ID で「もう通知したか」を判断する。
"""
from datetime import timedelta

from flask import current_app

from . import serializers as s

CRITICAL = 'critical'
WARNING = 'warning'

SOIL_SENSOR = 'soil_sensor'
ENVIRONMENT_SENSOR = 'environment_sensor'


def _fmt(value):
    """温度などを「12.3」の形にする（整数なら「12」）。"""
    return f"{value:.1f}".rstrip('0').rstrip('.')


def _alert(plant, alert_type, severity, message, *, value=None, threshold=None,
           measured_at=None, device_id=None):
    suffix = f":{device_id}" if device_id else ''
    return {
        'alert_id': f"{plant['managed_plant_id']}:{alert_type}{suffix}",
        'plant_id': plant['managed_plant_id'],
        'plant_name': plant.get('plant_name') or '',
        'type': alert_type,
        'severity': severity,
        'message': message,
        'value': value,
        'threshold': threshold,
        'measured_at': s.iso_datetime(measured_at),
        'device_id': device_id,
    }


def _assigned_devices(plant):
    for role, device_id in ((SOIL_SENSOR, plant.get('assigned_plant_sensor_id')),
                            (ENVIRONMENT_SENSOR, plant.get('assigned_switchbot_id'))):
        if device_id:
            yield role, device_id


def _latest_row(conn, device_id):
    return conn.execute(
        "SELECT * FROM sensor_data WHERE device_id = ? ORDER BY timestamp DESC LIMIT 1", (device_id,)
    ).fetchone()


def _display_name(plant):
    return plant.get('plant_name') or '（名前なし）'


def plant_alerts(conn, plant, now):
    """1 つの植物の警告を返す。plant は _PLANT_SELECT の行（dict）。"""
    stale_after = timedelta(hours=current_app.config.get('API_ALERT_SENSOR_STALE_HOURS', 3))
    battery_low = current_app.config.get('API_ALERT_BATTERY_LOW_PERCENT', 20)
    name = _display_name(plant)
    alerts = []
    fresh_temperatures = []  # (温度, 測定時刻) 新しいセンサーの値から順に

    for role, device_id in _assigned_devices(plant):
        device = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        device = dict(device) if device else {}
        device_label = device.get('device_name') or device_id
        row = _latest_row(conn, device_id)

        if row is not None:
            measured = s.parse_db_datetime(row['timestamp'])
            if measured is not None and now - measured > stale_after:
                hours = int((now - measured).total_seconds() // 3600)
                elapsed = f"{hours // 24} 日" if hours >= 48 else f"{hours} 時間"
                alerts.append(_alert(
                    plant, 'sensor_stale', WARNING,
                    f"「{name}」のセンサー（{device_label}）から {elapsed}、測定値が届いていません。",
                    measured_at=row['timestamp'], device_id=device_id,
                ))
            elif row['temperature'] is not None:
                fresh_temperatures.append((row['temperature'], row['timestamp']))

        battery = device.get('battery_level')
        if battery is not None and battery < battery_low:
            alerts.append(_alert(
                plant, 'battery_low', WARNING,
                f"「{name}」のセンサー（{device_label}）の電池が残り {battery}% です。",
                value=battery, threshold=battery_low, device_id=device_id,
            ))

    # 致死温度：今の気温で判定し、今は大丈夫でも今日の分析で超えていれば知らせる
    analysis = conn.execute("""
        SELECT * FROM daily_plant_analysis
        WHERE managed_plant_id = ? AND analysis_date >= ?
        ORDER BY analysis_date DESC LIMIT 1
    """, (plant['managed_plant_id'], (now.date() - timedelta(days=1)).isoformat())).fetchone()
    analysis = dict(analysis) if analysis else {}
    today_status = analysis.get('survival_limit_status') if analysis.get('analysis_date') == now.date().isoformat() else None

    for alert_type, limit_key, exceeded, word in (
        ('lethal_high', 'lethal_temp_high', lambda t, lim: t > lim, '上回って'),
        ('lethal_low', 'lethal_temp_low', lambda t, lim: t < lim, '下回って'),
    ):
        limit = plant.get(limit_key)
        if limit is None:
            continue
        current = next(((t, at) for t, at in fresh_temperatures if exceeded(t, limit)), None)
        if current is not None:
            temperature, measured_at = current
            alerts.append(_alert(
                plant, alert_type, CRITICAL,
                f"「{name}」の気温が {_fmt(temperature)}℃ で、致死温度（{_fmt(limit)}℃）を{word}います。",
                value=temperature, threshold=limit, measured_at=measured_at,
            ))
        elif today_status == alert_type:
            alerts.append(_alert(
                plant, alert_type, CRITICAL,
                f"「{name}」は今日、致死温度（{_fmt(limit)}℃）を{word}いた時間がありました。",
                threshold=limit,
            ))

    if analysis.get('watering_status') == 'dry':
        alerts.append(_alert(
            plant, 'soil_dry', WARNING,
            f"「{name}」の土が乾いています（{s.iso_date(analysis.get('analysis_date'))} の分析）。",
        ))
    return alerts


def sort_key(alert):
    """重大なものを先に、同じ重さなら植物名の順。"""
    return (0 if alert['severity'] == CRITICAL else 1, alert['plant_name'], alert['type'])
